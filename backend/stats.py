import hmac
import re
import secrets
from datetime import datetime, timedelta
from html import escape
from http.cookies import CookieError, SimpleCookie

from .analytics import COUNT_TIMEZONE, analytics_report, traffic_summary
from .store import now, stamp

COOKIE = "icarus_stats"
SESSION_LIFETIME = 8 * 60 * 60
PERIODS = {"7", "14", "30"}
SIGNUPS_PATH = "/stats/signups"
SIGNUPS_PAGE_SIZE = 25


def token_hash(password, token):
    return hmac.digest(password.encode(), f"icarus-stats-session:{token}".encode(), "sha256").hex()


def session_hash(password, header):
    try:
        cookie = SimpleCookie(header).get(COOKIE)
    except CookieError:
        return None
    if password and cookie and re.fullmatch(r"[a-f0-9]{64}", cookie.value):
        return token_hash(password, cookie.value)
    return None


def create_session(db, password):
    token = secrets.token_hex(32)
    clock = now()
    db.execute("DELETE FROM stats_sessions WHERE expires_at<=?", (stamp(clock),))
    db.execute("INSERT INTO stats_sessions VALUES (?, ?)",
               (token_hash(password, token), stamp(clock + timedelta(seconds=SESSION_LIFETIME))))
    return token


def cookie_header(token, *, secure):
    age = SESSION_LIFETIME if token else 0
    return f"{COOKIE}={token}; Path=/stats; Max-Age={age}; HttpOnly; SameSite=Strict" + ("; Secure" if secure else "")


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<link rel="icon" href="/favicon.svg?v=2"><title>Visitor statistics | Icarus</title>
<link rel="stylesheet" href="/stats.css"></head><body><main><!-- content --></main></body></html>"""


def login_page(error=False, unavailable=False, signups=False):
    form = """<form action="/stats/login" method="post"><label for="password">Admin password</label>
    <input id="password" name="password" type="password" autocomplete="current-password" maxlength="256" required>
    <button type="submit">Sign in</button></form>"""
    if signups:
        form = form.replace('<label', '<input type="hidden" name="view" value="signups"><label', 1)
    message = '<p class="error" role="alert">The password was incorrect.</p>' if error else ''
    if unavailable:
        message = '<p class="error" role="alert">Statistics are temporarily unavailable.</p>'
        form = ''
    return PAGE.replace("<!-- content -->", f'<section class="login"><a class="brand" href="/">Icarus</a><h1>Visitor statistics</h1>{message}{form}</section>')


def admin_header(active):
    links = []
    for slug, label, href in (("visitors", "Visitors", "/stats"), ("signups", "Launch signups", SIGNUPS_PATH)):
        current = ' aria-current="page"' if slug == active else ''
        links.append(f'<a href="{href}"{current}>{label}</a>')
    return f"""<header class="masthead"><a class="brand" href="/"><img src="/favicon.svg?v=2" alt="">Icarus</a>
      <form action="/stats/logout" method="post"><button type="submit">Sign out</button></form></header>
      <nav class="stats-tabs" aria-label="Admin views">{''.join(links)}</nav>"""


def signup_list(db, requested_page):
    total = db.execute("SELECT count(*) AS total FROM launch_alert_signups").fetchone()["total"]
    pages = max(1, (total + SIGNUPS_PAGE_SIZE - 1) // SIGNUPS_PAGE_SIZE)
    page = min(requested_page, pages)
    offset = (page - 1) * SIGNUPS_PAGE_SIZE
    rows = []
    for row in db.execute("""
        SELECT email, signed_up_at FROM launch_alert_signups ORDER BY signed_up_at DESC, email
        LIMIT ? OFFSET ?
    """, (SIGNUPS_PAGE_SIZE, offset)):
        signed_up = datetime.fromisoformat(row["signed_up_at"]).astimezone(COUNT_TIMEZONE)
        rows.append(f'<tr><th scope="row">{escape(row["email"])}</th><td>'
                    f'<time datetime="{signed_up.isoformat()}">{signed_up:%d %b %Y, %H:%M}</time></td></tr>')
    content = '<p>No launch signups yet.</p>'
    if rows:
        content = ('<table class="signups-table"><thead><tr><th scope="col">Email address</th>'
                   f'<th scope="col">Signed up (IST)</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')
    if pages > 1:
        previous = f'<a href="{SIGNUPS_PATH}?page={page - 1}">Previous</a>' if page > 1 else '<span></span>'
        next_page = f'<a href="{SIGNUPS_PATH}?page={page + 1}">Next</a>' if page < pages else '<span></span>'
        content += (f'<nav class="signups-pagination" aria-label="Signup pages">{previous}'
                    f'<span>Showing {offset + 1:,}–{offset + len(rows):,} of {total:,}</span>{next_page}</nav>')
    label = "signup" if total == 1 else "signups"
    body = f"""{admin_header('signups')}
      <section class="hero signup-hero" aria-labelledby="stats-heading">
        <h1 id="stats-heading">Launch signups</h1><p class="signup-total"><strong>{total:,}</strong> {label}</p>
      </section>
      <section class="breakdown signup-list" aria-label="Launch email signups">{content}</section>"""
    return PAGE.replace("<!-- content -->", body)


def count_panel(title, values, *, show_shares=False):
    pairs = list(values.items())
    total = sum(values.values()) or 1
    rendered = []
    for label, value in pairs[:12]:
        label = label.replace("_", " ") or "Unknown"
        if title == "Clicks and changes":
            label = label.capitalize()
        label = escape(label)
        share = f'<span class="row-share">{value/total:.0%}</span>' if show_shares else ''
        bar = f'<span class="row-bar" aria-hidden="true" style="--share:{value/total:.2%}"></span>' if show_shares else ''
        rendered.append(f'<tr><th scope="row">{label}{bar}</th><td>{value:,}{share}</td></tr>')
    rows = ''.join(rendered)
    content = f'<table aria-label="{title}"><tbody>{rows}</tbody></table>' if rows else '<p>No data for this period.</p>'
    return f'<section class="breakdown"><h2>{title}</h2>{content}</section>'


def daily_chart(dates, counts):
    maximum = max([0, *counts.values()])
    scale = max(4, (maximum + 3) // 4 * 4)
    columns, rows = [], []
    for index, day in enumerate(dates):
        value = counts.get(day.isoformat(), 0)
        label = f"{day.day} {day:%b}"
        percent = value / scale
        tick = (index in {0, len(dates) - 1} or len(dates) <= 7
                or index < len(dates) - 3 and index % (4 if len(dates) == 14 else 7) == 0)
        date_label = f'<span class="axis-date">{label}</span>' if tick else ''
        columns.append(f'<div class="chart-day" title="{label} · {value:,}" style="--height:{percent:.2%}">'
                       f'<span class="chart-bar"></span>{date_label}</div>')
        rows.append(f'<tr><th scope="row"><time datetime="{day.isoformat()}">{label}</time></th><td>{value:,}</td></tr>')
    ticks = ''.join(f'<span>{value:,}</span>' for value in range(scale, -1, -(scale // 4)))
    peak_label = f'Peak day <strong>{maximum:,}</strong>' if maximum else 'No visits yet'
    chart_class = "chart chart-compact" if len(dates) > 7 else "chart"
    return f"""<section class="timeline">
      <div class="chart-heading"><div><h2>Daily unique browsers</h2><p>Dates use UTC.</p></div><p class="chart-peak">{peak_label}</p></div>
      <div class="{chart_class}" aria-hidden="true"><div class="chart-axis">{ticks}</div>
        <div class="chart-plot" style="--days:{len(dates)}">{''.join(columns)}</div></div>
      <details class="chart-values"><summary>View daily counts</summary>
        <table aria-label="Daily unique browsers"><tbody>{''.join(rows)}</tbody></table>
      </details>
    </section>"""


def dashboard(db, days):
    report = analytics_report(db, days)
    traffic = traffic_summary(db)
    clock = now()
    dates = [(clock.date() - timedelta(days=offset)) for offset in reversed(range(days))]
    counts = {row["day"]: row["total"] for row in db.execute("""
        SELECT day, count(*) AS total FROM analytics_browser_counts WHERE day BETWEEN ? AND ? GROUP BY day
    """, (dates[0].isoformat(), dates[-1].isoformat()))}
    average_seconds = report["average_visible_seconds_per_visit"]
    metrics = (
        ("Unique browsers", f'{report["unique_browsers"]:,}'), ("Visits", f'{report["visits"]:,}'),
        ("Page loads", f'{report["page_loads"]:,}'), ("Avg. visible time", f'{average_seconds//60}m {average_seconds%60:02d}s'),
    )
    cards = ''.join(f'<div class="stat"><dt>{label}</dt><dd>{value}</dd></div>' for label, value in metrics)
    periods = ' '.join(f'<a href="/stats?days={period}"' + (' aria-current="page"' if int(period) == days else '')
                       + f'>{period} days</a>' for period in sorted(PERIODS, key=int))
    profiles = ''.join(count_panel(title, values) for title, values in (
        ("Languages", report["languages"]), ("Time zones", report["timezones"]),
        ("Viewport sizes", report["viewport_sizes"]),
    ))
    preferences = ''.join(count_panel(title, values) for title, values in (
        ("Languages", report["required_only_preferences"]["languages"]),
        ("Time zones", report["required_only_preferences"]["timezones"]),
    ))
    body = f"""{admin_header('visitors')}
    <section class="hero" aria-labelledby="stats-heading">
      <div class="hero-copy"><h1 id="stats-heading">Visitor<br> statistics</h1>
      <nav class="periods" aria-label="Reporting period">{periods}</nav></div>
      <dl class="hero-numbers">
        <div><dt>Visitors today <span>(IST)</span></dt><dd>{traffic['today']:,}</dd></div>
        <div class="lifetime"><dt>Lifetime browsers (est.)</dt><dd>{traffic['lifetime']:,}</dd></div>
      </dl>
    </section>
    <dl class="metrics">{cards}</dl>
    <div class="overview">{daily_chart(dates, counts)}
      {count_panel("Traffic sources", report["referrers"], show_shares=True)}</div>
    <div class="details">
      {count_panel("Clicks and changes", report["clicks_and_changes"], show_shares=True)}
      <div class="profiles">{profiles}
        <details class="preferences"><summary>Required-only preferences</summary>
          <div class="preference-grid">{preferences}</div></details>
      </div>
    </div>
    <p class="measurement-note">Browser counts include Required Only. Engagement and traffic breakdowns use optional analytics.</p>"""
    return PAGE.replace("<!-- content -->", body)

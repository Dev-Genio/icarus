import hmac
import re
import secrets
from datetime import timedelta
from html import escape
from http.cookies import CookieError, SimpleCookie

from .analytics import analytics_report, traffic_summary
from .store import now, stamp

COOKIE = "icarus_stats"
SESSION_LIFETIME = 8 * 60 * 60
PERIODS = {"7", "14", "30"}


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
<style>
:root{color-scheme:dark;--canvas:#16130f;--panel:#201a14;--ink:#f6e7ce;--muted:#c4b396;--gold:#e4b966;--rule:#7d6546;--bar:#b88948}
*{box-sizing:border-box} body{margin:0;background:var(--canvas);color:var(--ink);font:1rem/1.45 system-ui,sans-serif}
main{width:min(1100px,calc(100% - 32px));margin:36px auto 48px} a{color:var(--gold);text-underline-offset:4px}
header,.toolbar{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
header{padding-bottom:12px;border-bottom:2px solid var(--gold)} .brand{font:bold 1.45rem Georgia,serif;text-decoration:none}
h1,h2{margin:0;font-family:Georgia,serif} h1{font-size:clamp(2rem,5vw,3.5rem);line-height:1.1} h2{font-size:1.25rem}
p{color:var(--muted);margin:8px 0 0} .toolbar{margin:20px 0 14px} .periods{display:flex;gap:6px;flex-wrap:wrap}
button,.periods a,input{color:var(--ink);background:var(--panel);border:1px solid var(--rule);padding:9px 12px;font:inherit}
button,.periods a{cursor:pointer} .periods a{text-decoration:none} .periods a[aria-current]{background:var(--gold);color:var(--canvas);border-color:var(--gold)}
:focus-visible{outline:2px solid var(--gold);outline-offset:3px} .metrics,.grid{display:grid;gap:10px;margin:0 0 12px}
.metrics{grid-template-columns:repeat(auto-fit,minmax(145px,1fr))} .grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,275px),1fr))}
section,.stat{border:1px solid var(--rule);padding:14px;background:var(--panel);min-width:0} .stat dt{color:var(--muted);font-size:.84rem}
.stat dd{margin:2px 0 0;color:var(--gold);font:bold 1.8rem Georgia,serif;font-variant-numeric:tabular-nums}
.timeline{margin-bottom:12px} .timeline ol{display:grid;gap:5px;list-style:none;margin:14px 0 0;padding:0}
.timeline li{display:grid;grid-template-columns:3.6rem minmax(0,1fr) 3rem;gap:8px;align-items:center;font-size:.8rem}
.timeline .track{height:8px;background:#3c3125} .fill{display:block;height:100%;background:var(--bar)} .count{text-align:right;font-variant-numeric:tabular-nums}
table{border-collapse:collapse;width:100%;margin-top:8px;font-size:.9rem} th,td{padding:5px 0;border-bottom:1px solid #73563863}
th{text-align:left;font-weight:500;overflow-wrap:anywhere} td{text-align:right;white-space:nowrap;padding-left:10px;font-variant-numeric:tabular-nums}
.login{max-width:460px;margin:44px auto} .login form{display:grid;gap:9px;margin-top:16px} .login button{justify-self:start;color:var(--canvas);background:var(--gold)}
.login input{width:100%} .error{color:#ffb99e}
</style></head><body><main><!-- content --></main></body></html>"""


def login_page(error=False, unavailable=False):
    form = """<form action="/stats/login" method="post"><label for="password">Admin password</label>
    <input id="password" name="password" type="password" autocomplete="current-password" maxlength="256" required>
    <button type="submit">Sign in</button></form>"""
    message = '<p class="error" role="alert">The password was incorrect.</p>' if error else ''
    if unavailable:
        message = '<p class="error" role="alert">Statistics are temporarily unavailable.</p>'
        form = ''
    return PAGE.replace("<!-- content -->", f'<section class="login"><h1>Visitor statistics</h1>{message}{form}</section>')


def count_panel(title, values):
    rendered = []
    for label, value in list(values.items())[:12]:
        text = escape(label.replace("_", " ") or "Unknown")
        rendered.append(f'<tr><th scope="row">{text}</th><td>{value:,}</td></tr>')
    rows = ''.join(rendered)
    content = f'<table aria-label="{title}"><tbody>{rows}</tbody></table>' if rows else '<p>No data for this period.</p>'
    return f'<section><h2>{title}</h2>{content}</section>'


def dashboard(db, days):
    report = analytics_report(db, days)
    traffic = traffic_summary(db)
    clock = now()
    dates = [(clock.date() - timedelta(days=offset)) for offset in reversed(range(days))]
    counts = {row["day"]: row["total"] for row in db.execute("""
        SELECT day, count(*) AS total FROM analytics_browser_counts WHERE day BETWEEN ? AND ? GROUP BY day
    """, (dates[0].isoformat(), dates[-1].isoformat()))}
    maximum = max([1, *counts.values()])
    bars = []
    for day in dates:
        count = counts.get(day.isoformat(), 0)
        bars.append(f'<li><time datetime="{day.isoformat()}">{day:%d %b}</time>'
                    f'<span class="track" aria-hidden="true"><span class="fill" style="width:{count/maximum:.2%}"></span></span>'
                    f'<span class="count">{count:,}</span></li>')
    average_seconds = report["average_visible_seconds_per_visit"]
    metrics = (
        ("Visitors today (IST)", f'{traffic["today"]:,}'), ("Lifetime browsers (est.)", f'{traffic["lifetime"]:,}'),
        ("Unique browsers", f'{report["unique_browsers"]:,}'), ("Visits", f'{report["visits"]:,}'),
        ("Page loads", f'{report["page_loads"]:,}'), ("Avg. visible time", f'{average_seconds//60}m {average_seconds%60:02d}s'),
    )
    cards = ''.join(f'<div class="stat"><dt>{label}</dt><dd>{value}</dd></div>' for label, value in metrics)
    periods = ' '.join(f'<a href="/stats?days={period}"' + (' aria-current="page"' if int(period) == days else '')
                       + f'>{period} days</a>' for period in sorted(PERIODS, key=int))
    panels = ''.join(count_panel(title, values) for title, values in (
        ("Traffic sources", report["referrers"]), ("Clicks and changes", report["clicks_and_changes"]),
        ("Languages", report["languages"]), ("Time zones", report["timezones"]),
        ("Viewport sizes", report["viewport_sizes"]),
        ("Required-only language preferences", report["required_only_preferences"]["languages"]),
        ("Required-only time zones", report["required_only_preferences"]["timezones"]),
    ))
    body = f"""<header><a class="brand" href="/">Icarus</a><form action="/stats/logout" method="post">
    <button type="submit">Sign out</button></form></header>
    <div class="toolbar"><h1>Visitor statistics</h1><nav class="periods" aria-label="Reporting period">{periods}</nav></div>
    <dl class="metrics">{cards}</dl>
    <section class="timeline"><h2>Daily unique browsers</h2><p>Dates use UTC.</p><ol>{''.join(bars)}</ol></section>
    <div class="grid">{panels}</div><p>Browser counts include Required Only. Engagement and traffic breakdowns use optional analytics.</p>"""
    return PAGE.replace("<!-- content -->", body)

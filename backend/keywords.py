import re
from collections import Counter, defaultdict
from datetime import timedelta
from unicodedata import category, normalize

from .topics import event_topics

REGIONS = {
    "IN": "India", "IN-DL": "Delhi", "IN-MH": "Maharashtra", "IN-KA": "Karnataka",
    "IN-TN": "Tamil Nadu", "IN-TG": "Telangana", "IN-KL": "Kerala", "IN-WB": "West Bengal",
    "US": "United States", "CA": "Canada", "MX": "Mexico",
    "BR": "Brazil", "AR": "Argentina", "CO": "Colombia", "CL": "Chile",
    "GB": "United Kingdom", "FR": "France", "DE": "Germany", "ES": "Spain", "IT": "Italy",
    "UA": "Ukraine", "TR": "Türkiye", "SA": "Saudi Arabia", "AE": "United Arab Emirates",
    "IL": "Israel", "EG": "Egypt", "NG": "Nigeria", "KE": "Kenya", "ZA": "South Africa",
    "JP": "Japan", "KR": "South Korea", "TW": "Taiwan", "HK": "Hong Kong",
    "ID": "Indonesia", "SG": "Singapore", "MY": "Malaysia", "VN": "Vietnam",
    "PH": "Philippines", "TH": "Thailand", "AU": "Australia", "NZ": "New Zealand",
}
STOP = set("""a an about after against amid and are as at be been before but by can could did for
from had has have he her here him his how in into is it its latest live more new news now of on
one or our out over said say says she should so than that the their them then there these they
this those to today two up updates us was we were what when where which while who why will
with would you your de la el en le les des du et sur dans un une 的 是 和 在 में से की के का पर ने को""".split())
ASCII_WORDS = re.compile(r"[a-zA-Z0-9]+")


def words(text):
    if text.isascii():
        return ASCII_WORDS.findall(text)
    normalized = normalize("NFC", text)
    cleaned = "".join(char if category(char)[0] in "LMN" else " " for char in normalized)
    return cleaned.split()


def key(text):
    return " ".join(word.casefold() for word in words(text))


def article_keywords(title, summary="", preferred=()):
    tokens = words(title)
    context = {word.casefold() for word in words(summary)}
    candidates = []
    phrase = []
    for token in [*tokens, ""]:
        term = token.casefold()
        if term and term not in STOP and not term.isdecimal():
            if token[0].isupper():
                phrase.append(token)
            else:
                if phrase:
                    candidates.append(" ".join(phrase[:4]))
                    phrase = []
                candidates.append(token)
        elif phrase:
            candidates.append(" ".join(phrase[:4]))
            phrase = []
    ranked = sorted(candidates, key=lambda label: (
        -(len(label.split()) > 1), -(label.casefold() in context)
    ))
    tags = {}
    for label in (*preferred, *ranked, *tokens):
        identity = key(label)
        if identity and identity not in STOP and not identity.isdecimal():
            tags.setdefault(identity, label)
            if len(tags) == 6:
                break
    return list(tags.values())


def initialize_keywords(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS regional_trends (
            region TEXT NOT NULL, keyword TEXT NOT NULL, label TEXT NOT NULL,
            started_at TEXT NOT NULL, observed_at TEXT NOT NULL, volume TEXT,
            previous_volume TEXT, previous_at TEXT,
            PRIMARY KEY (region, keyword, started_at)
        );
        CREATE INDEX IF NOT EXISTS regional_trends_observed ON regional_trends(observed_at);
        CREATE INDEX IF NOT EXISTS regional_trends_started ON regional_trends(started_at);
        CREATE TABLE IF NOT EXISTS trend_articles (
            region TEXT NOT NULL, keyword TEXT NOT NULL, started_at TEXT NOT NULL, url TEXT NOT NULL,
            PRIMARY KEY (region, keyword, started_at, url),
            FOREIGN KEY (region, keyword, started_at) REFERENCES regional_trends ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS trend_articles_url_idx ON trend_articles(url);
        CREATE TABLE IF NOT EXISTS trend_article_dates (
            url TEXT PRIMARY KEY
        );
    """)


def topic_trend_keys(db, region, topic, since, until):
    rows = db.execute("""
        WITH linked AS (
            SELECT keyword, url FROM trend_articles WHERE (? = 'WW' OR region = ?) AND started_at BETWEEN ? AND ?
        ), matches AS (
            SELECT linked.keyword, e.id AS event_id FROM linked JOIN events e ON e.url = linked.url
            UNION
            SELECT linked.keyword, r.event_id FROM linked JOIN event_reports r ON r.url = linked.url
        )
        SELECT matches.keyword, e.title, e.summary, COALESCE(q.topic, e.category) AS category
        FROM matches JOIN events e ON e.id = matches.event_id
        LEFT JOIN news_topics q ON q.event_id = e.id
    """, (region, region, since, until))
    return {row["keyword"] for row in rows
            if topic in event_topics(row["title"], row["summary"], row["category"])}


def keyword_context(db, events, clock, stamp, region, selected_keyword, topic="", *, hours=24, selected_region=None, extra_reports=None):
    since = stamp(clock - timedelta(hours=hours))
    until = stamp(clock)
    trends = {}
    terms = defaultdict(list)
    regional = []
    seen = set()
    for row in db.execute("""
        SELECT * FROM regional_trends WHERE started_at BETWEEN ? AND ?
        ORDER BY started_at DESC, observed_at DESC, label
    """, (since, until)):
        identity = (row["region"], row["keyword"], row["started_at"])
        trend = {**dict(row), "region_name": REGIONS.get(row["region"], row["region"])}
        trends[identity] = trend
        tokens = tuple(row["keyword"].split())
        if tokens and (len(tokens) > 1 or len(tokens[0]) >= 4 and tokens[0] not in STOP):
            terms[tokens[0]].append((tokens, identity))
        trend_key = identity[:2]
        if (region == "WW" or row["region"] == region) and trend_key not in seen:
            seen.add(trend_key)
            regional.append(trend)
    related = defaultdict(list)
    postgres = getattr(db, "postgres", False)
    urls = list({url for event in events.values() for url in (
        event["url"], *(report["url"] for report in event["reports"]),
    ) if url}) if postgres else None
    article_filter = "AND a.url=ANY(?)" if postgres else ""
    for row in db.execute(f"""
        SELECT a.* FROM trend_articles a JOIN regional_trends r USING (region, keyword, started_at)
        WHERE r.started_at BETWEEN ? AND ? {article_filter}
    """, (since, until, urls) if postgres else (since, until)):
        identity = (row["region"], row["keyword"], row["started_at"])
        if identity in trends:
            related[row["url"]].append(identity)
    selected_pair = (selected_region or region, selected_keyword)
    selected_urls = set()
    latest_selected = None
    if selected_keyword:
        for row in db.execute("""
            SELECT a.url,a.started_at FROM trend_articles a
            WHERE a.region=? AND a.keyword=? AND a.started_at BETWEEN ? AND ?
        """, (*selected_pair, since, until)):
            selected_urls.add(row["url"])
        latest_selected = max((item for identity, item in trends.items() if identity[:2] == selected_pair),
                              key=lambda item: item["started_at"], default=None)
    selected_phrase = f" {selected_keyword} "
    extra_reports = extra_reports or {}
    dates = (db.execute("SELECT url FROM trend_article_dates WHERE url=ANY(?)", (urls,)) if postgres
             else db.execute("SELECT url FROM trend_article_dates"))
    first_seen = {row["url"] for row in dates}
    for event in list(events.values()):
        matches = {}
        report_matches = []
        for report in event["reports"]:
            tokens = key(report["title"]).split()
            ids = set(related.get(report["url"], ()))
            for index, token in enumerate(tokens):
                for phrase, identity in terms.get(token, ()):
                    if tuple(tokens[index:index + len(phrase)]) == phrase:
                        ids.add(identity)
            for identity in sorted(ids, key=lambda item: (item[0] != region, item[0], item[1], item[2]), reverse=False):
                trend = trends[identity]
                match_id = identity[:2]
                if match_id not in matches or matches[match_id]["started_at"] < trend["started_at"]:
                    matches[match_id] = trend
            report_matches.append((report, ids))
        if latest_selected and selected_pair not in matches and any(
            url in selected_urls or selected_phrase in f" {key(title)} "
            for url, title in extra_reports.get(event["id"], ())
        ):
            matches[selected_pair] = latest_selected
        if selected_keyword and selected_pair not in matches:
            del events[event["id"]]
            continue
        for report, ids in report_matches:
            labels = [trends[identity]["label"] for identity in sorted(ids, key=lambda item: (item[0] != region, item))]
            report["keywords"] = article_keywords(report["title"], preferred=labels)
            report["time_basis"] = "first_seen" if report["url"] in first_seen else "published"
        ranked = sorted(matches.values(), key=lambda trend: (
            trend["region"] == region, trend["started_at"], trend["region"]
        ), reverse=True)
        event["keyword_interest"] = ranked[:12]
        event["keywords"] = article_keywords(event["title"], event["summary"],
                                             (trend["label"] for trend in ranked))
        event["time_basis"] = "first_seen" if event["url"] in first_seen else "published"
    if topic:
        relevant = topic_trend_keys(db, region, topic, since, until)
        regional = [trend for trend in regional if trend["keyword"] in relevant]
    if region != "WW":
        return regional[:16]
    per_region = Counter()
    def rank(trend):
        per_region[trend["region"]] += 1
        return per_region[trend["region"]]
    return sorted(regional, key=rank)[:72]

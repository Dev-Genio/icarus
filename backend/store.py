import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from .emotions import expressed_emotion
from .hashtags import extract_hashtags
from .keywords import initialize_keywords, keyword_context
from .reaction_ownership import source_owned
from .search_index import initialize_search, postgres_search_expression, search_expression
from .topics import event_topics


class Person(StrEnum):
    UNKNOWN = "unknown"
    AFFECTED = "affected_participant"
    JOURNALIST = "journalist"
    OFFICIAL = "public_official"
    PROFESSIONAL = "industry_professional"
    RESEARCHER = "researcher"
    PUBLIC = "member_of_public"


class Sentiment(StrEnum):
    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"


def now():
    return datetime.now(UTC)


def stamp(value):
    return value.isoformat(timespec="seconds")


@contextmanager
def database(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.create_function("expressed_emotion", 1, expressed_emotion, deterministic=True)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            yield db
    finally:
        db.close()


def initialize(path):
    with database(path) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL,
                location TEXT, lat REAL, lon REAL, summary TEXT NOT NULL,
                url TEXT, publisher TEXT NOT NULL, occurred_at TEXT NOT NULL, query TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_by_time ON events(occurred_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS events_by_url ON events(url) WHERE url IS NOT NULL;
            CREATE TABLE IF NOT EXISTS news_topics (
                event_id TEXT PRIMARY KEY REFERENCES events(id), topic TEXT NOT NULL, model TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 2
            );
            CREATE TABLE IF NOT EXISTS discussion_checks (
                event_id TEXT PRIMARY KEY REFERENCES events(id), checked_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS decisions_usage (
                hour TEXT PRIMARY KEY, calls INTEGER NOT NULL, news_calls INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS news_location_checks (
                event_id TEXT PRIMARY KEY REFERENCES events(id)
            );
            CREATE TABLE IF NOT EXISTS event_reports (
                url TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id),
                title TEXT NOT NULL, publisher TEXT NOT NULL, reported_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS event_reports_by_time ON event_reports(reported_at DESC);
            CREATE INDEX IF NOT EXISTS event_reports_by_event_time ON event_reports(event_id, reported_at DESC);
            CREATE TABLE IF NOT EXISTS event_stories (
                event_id TEXT PRIMARY KEY REFERENCES events(id), story_id TEXT NOT NULL REFERENCES events(id)
            );
            CREATE INDEX IF NOT EXISTS event_stories_by_story ON event_stories(story_id);
            CREATE TABLE IF NOT EXISTS event_story_tags (
                event_id TEXT NOT NULL REFERENCES events(id), tag TEXT NOT NULL COLLATE NOCASE,
                PRIMARY KEY(event_id,tag)
            );
            CREATE INDEX IF NOT EXISTS event_story_tags_lookup ON event_story_tags(tag);
            CREATE TABLE IF NOT EXISTS nmt_title_translations (
                language TEXT NOT NULL, original TEXT NOT NULL, translated TEXT NOT NULL,
                PRIMARY KEY (language, original)
            );
            CREATE TABLE IF NOT EXISTS event_discussion_links (
                event_id TEXT NOT NULL REFERENCES events(id), platform TEXT NOT NULL,
                source_id TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL,
                PRIMARY KEY (event_id, platform, source_id)
            );
            CREATE TABLE IF NOT EXISTS public_social_checks (
                event_id TEXT PRIMARY KEY REFERENCES events(id),
                next_check_at TEXT NOT NULL, report_count INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS public_social_reviews (
                event_id TEXT NOT NULL REFERENCES events(id), platform TEXT NOT NULL,
                source_id TEXT NOT NULL, PRIMARY KEY (event_id, platform, source_id)
            );
            CREATE TABLE IF NOT EXISTS public_reddit_pending (
                event_id TEXT NOT NULL REFERENCES events(id), source_id TEXT NOT NULL,
                url TEXT NOT NULL, discovered_at TEXT NOT NULL, PRIMARY KEY (event_id, source_id)
            );
            CREATE TABLE IF NOT EXISTS public_reddit_thread_checks (
                event_id TEXT NOT NULL REFERENCES events(id), source_id TEXT NOT NULL, checked_at TEXT NOT NULL,
                PRIMARY KEY (event_id, source_id)
            );
            CREATE TABLE IF NOT EXISTS public_social_backoff (
                source TEXT PRIMARY KEY, retry_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bluesky_thread_checks (
                uri TEXT PRIMARY KEY, reply_count INTEGER NOT NULL,
                quote_count INTEGER NOT NULL, checked_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reactions (
                platform TEXT NOT NULL, source_id TEXT NOT NULL,
                event_id TEXT NOT NULL REFERENCES events(id), person_category TEXT NOT NULL,
                sentiment TEXT NOT NULL, reaction TEXT NOT NULL, url TEXT, posted_at TEXT NOT NULL,
                analysis_method TEXT NOT NULL DEFAULT 'muse_glimmer',
                PRIMARY KEY (platform, source_id, event_id)
            );
            CREATE INDEX IF NOT EXISTS reactions_by_event ON reactions(event_id, posted_at);
            CREATE TABLE IF NOT EXISTS enriched (event_id TEXT PRIMARY KEY REFERENCES events(id));
            CREATE TABLE IF NOT EXISTS examined (
                platform TEXT NOT NULL, source_id TEXT NOT NULL,
                event_id TEXT NOT NULL REFERENCES events(id),
                PRIMARY KEY (platform, source_id, event_id)
            );
            CREATE TABLE IF NOT EXISTS feed_validators (
                url TEXT PRIMARY KEY, etag TEXT, modified TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS federated_reaction
                ON reactions(event_id, source_id) WHERE platform IN ('lemmy', 'piefed', 'mastodon');
            CREATE TABLE IF NOT EXISTS source_state (
                source TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS analytics_visits (
                id TEXT PRIMARY KEY, visitor_id TEXT NOT NULL, started_at TEXT NOT NULL, last_seen TEXT NOT NULL,
                language TEXT NOT NULL, timezone TEXT NOT NULL, device TEXT NOT NULL, referrer TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS analytics_visits_last_seen ON analytics_visits(last_seen);
            CREATE TABLE IF NOT EXISTS analytics_browser_counts (
                browser_id TEXT NOT NULL, day TEXT NOT NULL, last_seen TEXT,
                PRIMARY KEY (browser_id, day)
            );
            CREATE INDEX IF NOT EXISTS analytics_browser_counts_day ON analytics_browser_counts(day);
            CREATE TABLE IF NOT EXISTS analytics_lifetime (
                singleton INTEGER PRIMARY KEY CHECK (singleton=1), registers BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS analytics_browser_preferences (
                browser_id TEXT PRIMARY KEY, language TEXT NOT NULL, timezone TEXT NOT NULL, day TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS analytics_pages (
                id TEXT PRIMARY KEY, visit_id TEXT NOT NULL REFERENCES analytics_visits(id) ON DELETE CASCADE,
                visible_seconds INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS analytics_pages_by_visit ON analytics_pages(visit_id);
            CREATE TABLE IF NOT EXISTS analytics_clicks (
                page_id TEXT NOT NULL REFERENCES analytics_pages(id) ON DELETE CASCADE,
                action TEXT NOT NULL, count INTEGER NOT NULL, PRIMARY KEY(page_id, action)
            );
            CREATE TABLE IF NOT EXISTS stats_sessions (token_hash TEXT PRIMARY KEY, expires_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS launch_alert_signups (email TEXT PRIMARY KEY NOT NULL, signed_up_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS launch_signups_recent_idx ON launch_alert_signups(signed_up_at DESC, email);
        """)
        if "last_seen" not in {row["name"] for row in db.execute("PRAGMA table_info(analytics_browser_counts)")}:
            db.execute("ALTER TABLE analytics_browser_counts ADD COLUMN last_seen TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS analytics_browser_counts_seen ON analytics_browser_counts(last_seen)")
        if "analysis_method" not in {row["name"] for row in db.execute("PRAGMA table_info(reactions)")}:
            db.execute("ALTER TABLE reactions ADD COLUMN analysis_method TEXT NOT NULL DEFAULT 'muse_glimmer'")
        db.execute("""
            CREATE INDEX IF NOT EXISTS reactions_by_recent_time ON reactions(posted_at, event_id)
            WHERE analysis_method != 'excluded'
        """)
        reaction_columns = {row["name"] for row in db.execute("PRAGMA table_info(reactions)")}
        for name, kind in (
            ("source_text", "TEXT"), ("discussion_context", "TEXT"),
            ("sentiment_target", "TEXT"), ("sentiment_reason", "TEXT"),
            ("emotion", "TEXT"), ("emotion_method", "TEXT"),
            ("context_reviewed", "INTEGER NOT NULL DEFAULT 0"),
            ("author_name", "TEXT"), ("parent_text", "TEXT"), ("decision_context", "TEXT"),
        ):
            if name not in reaction_columns:
                db.execute(f"ALTER TABLE reactions ADD COLUMN {name} {kind}")
        if "revision" not in {row["name"] for row in db.execute("PRAGMA table_info(news_topics)")}:
            db.execute("ALTER TABLE news_topics ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
        if "revision" not in {row["name"] for row in db.execute("PRAGMA table_info(news_location_checks)")}:
            db.execute("ALTER TABLE news_location_checks ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
        exclude_source_posts(db)
        db.execute("DELETE FROM source_state WHERE source IN (?, ?)", ("Nex", "Muse Glimmer"))
        initialize_search(db)
        initialize_keywords(db)
        db.execute("PRAGMA optimize")


def save_event(db, event):
    db.execute("""
        INSERT INTO events VALUES (:id,:title,:category,:location,:lat,:lon,:summary,:url,:publisher,:occurred_at,:query)
        ON CONFLICT(id) DO UPDATE SET title=excluded.title, category=excluded.category,
            location=excluded.location, lat=excluded.lat, lon=excluded.lon, summary=excluded.summary,
            url=excluded.url, publisher=excluded.publisher, query=excluded.query
    """, event)


def exclude_source_posts(db):
    rows = db.execute("""
        SELECT r.platform,r.source_id,r.event_id,r.url AS reaction_url,r.author_name,
               e.title,e.publisher,e.url
        FROM reactions r JOIN events e ON e.id=r.event_id
        WHERE r.analysis_method NOT IN ('excluded','sample') AND (r.author_name IS NOT NULL OR r.platform='x')
    """)
    owned = [(row["platform"], row["source_id"], row["event_id"]) for row in rows
             if source_owned(row, {"url": row["reaction_url"], "author_name": row["author_name"]})]
    db.executemany("""
        UPDATE reactions SET analysis_method='excluded', context_reviewed=1
        WHERE platform=? AND source_id=? AND event_id=?
    """, owned)


def save_reaction(db, reaction):
    if reaction.get("author_name") or reaction["platform"] in {"x", "bluesky"}:
        event = db.execute("SELECT title,publisher,url FROM events WHERE id=?", (reaction["event_id"],)).fetchone()
        if event and source_owned(event, reaction):
            return
    db.execute("""
        INSERT OR IGNORE INTO reactions
        (platform,source_id,event_id,person_category,sentiment,reaction,url,posted_at,analysis_method,
         source_text,discussion_context,sentiment_target,sentiment_reason,context_reviewed,emotion,
         author_name,parent_text,decision_context)
        VALUES (:platform,:source_id,:event_id,:person_category,:sentiment,:reaction,:url,:posted_at,:analysis_method,
                :source_text,:discussion_context,:sentiment_target,:sentiment_reason,:context_reviewed,:emotion,
                :author_name,:parent_text,:decision_context)
    """, {"analysis_method": "muse_glimmer", "source_text": None, "discussion_context": None,
          "sentiment_target": None, "sentiment_reason": None, "context_reviewed": 0, "emotion": None,
          "author_name": None, "parent_text": None, **reaction,
          "decision_context": json.dumps(reaction["decision_context"]) if reaction.get("decision_context") else None})


def source_state(db, source, state, detail=""):
    db.execute("INSERT OR REPLACE INTO source_state VALUES (?, ?, ?, ?)", (source, state, detail, stamp(now())))


def story_id(db, event_id):
    row = db.execute("SELECT story_id FROM event_stories WHERE event_id=?", (event_id,)).fetchone()
    return row["story_id"] if row else event_id


def reaction_window(hours, cutoff):
    if hours < 24:
        return "(r.posted_at >= ? AND r.analysis_method != 'curated_sample')", [cutoff]
    # Curated records have a published date without a reliable time of day.
    return "(r.posted_at >= ? AND (r.posted_at >= ? OR r.analysis_method = 'curated_sample'))", [
        cutoff[:10] + "T00:00:00+00:00", cutoff,
    ]


EMOTION_LABEL = "COALESCE(r.emotion, expressed_emotion(COALESCE(r.source_text, r.reaction)))"


def snapshot(db, mode, hours, platform, person, selected_id=None, search="", region="IN", trend="", topic="",
             require_detailed=False, tag="", reacted_only=False, trend_hours=None, paginate=None, story_ids=None, trend_region=None):
    db.execute("BEGIN")
    postgres = getattr(db, "postgres", False)
    emotion_label = "r.emotion" if postgres else EMOTION_LABEL
    stored_stance = "r.decision_context::jsonb ->> 'stance'" if postgres else "json_extract(r.decision_context,'$.stance')"
    stance_version = ("r.decision_context::jsonb ->> 'stance_version'" if postgres
                      else "CAST(json_extract(r.decision_context,'$.stance_version') AS TEXT)")
    stance = f"CASE WHEN {stance_version}='2' THEN {stored_stance} END"
    stance_target = ("r.decision_context::jsonb ->> 'stance_target'" if postgres
                     else "json_extract(r.decision_context,'$.stance_target')")
    selected_id = story_id(db, selected_id) if selected_id else None
    clock = now()
    cutoff = stamp(clock - timedelta(hours=hours))
    time_filter, time_params = reaction_window(hours, cutoff)
    filters = ["reaction_rank=1"]
    params = []
    if platform:
        filters.append("r.platform = ?")
        params.append(platform)
    if person:
        filters.append("r.person_category = ?")
        params.append(person)
    where = " AND ".join(filters)
    events = {}
    event_filter = f"""e.occurred_at >= ? OR e.id = ? OR e.id IN (
        SELECT r.event_id FROM reactions r WHERE {time_filter} AND r.analysis_method != 'excluded'
    )"""
    event_params = [cutoff, selected_id, *time_params]
    if search:
        expression = (postgres_search_expression if postgres else search_expression)(search)
        event_filter = "e.id = ?"
        event_params = [selected_id]
        if expression:
            if postgres:
                event_filter += """ OR e.id IN (
                    SELECT id FROM events WHERE search_document @@ to_tsquery('simple', ?)
                    UNION SELECT event_id FROM event_reports WHERE search_document @@ to_tsquery('simple', ?)
                )"""
                event_params.extend((expression, expression))
            else:
                event_filter += " OR e.id IN (SELECT event_id FROM event_search WHERE event_search MATCH ?)"
                event_params.append(expression)
    if tag:
        tag_filter = "lower(tag)=lower(?)" if postgres else "tag=?"
        event_filter = f"({event_filter}) AND (e.id = ? OR e.id IN (SELECT event_id FROM event_story_tags WHERE {tag_filter}))"
        event_params.extend((selected_id, tag))
    selection = f"""
            SELECT DISTINCT COALESCE(s.story_id,e.id) AS story_id
            FROM events e LEFT JOIN event_stories s ON e.id=s.event_id WHERE {event_filter}
    """
    event_scope = "e.id IN (SELECT story_id FROM selected)"
    projected_count = ""
    query_params = event_params
    if story_ids is not None:
        if story_ids:
            event_scope += " AND e.id IN (" + ",".join("?" for _ in story_ids) + ")"
            query_params = [*query_params, *story_ids]
        else:
            event_scope += " AND 1=0"
    if postgres and reacted_only and not trend:
        projected_count = ", (SELECT count(*) FROM selected) AS tracked_count"
        event_scope += f""" AND (e.id=? OR e.id IN (
            SELECT COALESCE(s.story_id,r.event_id) FROM reactions r
            LEFT JOIN event_stories s ON s.event_id=r.event_id
            WHERE {time_filter} AND r.analysis_method!='excluded'
        ))"""
        query_params = [*query_params, selected_id, *time_params]
    tracked_count = None
    for row in db.execute(f"""
        WITH selected AS ({selection})
        SELECT e.id,e.title,e.category,e.location,e.lat,e.lon,e.summary,e.url,e.publisher,e.occurred_at,
               q.topic AS model_topic {projected_count}
        FROM events e LEFT JOIN news_topics q ON q.event_id = e.id
        WHERE {event_scope}
        ORDER BY e.occurred_at DESC, e.id DESC
    """, query_params):
        event = dict(row)
        tracked_count = event.pop("tracked_count", None)
        event["category"] = event.pop("model_topic") or event["category"]
        event["topics"] = event_topics(event["title"], event["summary"], event["category"])
        event.update(counts={key.value: 0 for key in Sentiment}, emotions={}, total=0, pending=0,
                     platforms={}, stances={}, tags=[], reports=[], discussion_links=[],
                     latest_report_at=event["occurred_at"], report_count=0)
        if event["url"]:
            event["reports"].append({key: event[key] for key in ("url", "title", "publisher")}
                                    | {"reported_at": event["occurred_at"]})
        events[row["id"]] = event
    extra_trend_reports = {}
    for report in db.execute("""
        WITH reports AS (
            SELECT COALESCE(s.story_id,r.event_id) AS story_id,r.title,r.url,r.publisher,r.reported_at
            FROM event_reports r LEFT JOIN event_stories s ON s.event_id=r.event_id
            UNION
            SELECT s.story_id,e.title,e.url,e.publisher,e.occurred_at
            FROM event_stories s JOIN events e ON s.event_id=e.id WHERE s.story_id!=e.id AND e.url IS NOT NULL
        ) SELECT * FROM reports ORDER BY reported_at DESC
    """):
        event = events.get(report["story_id"])
        if event:
            event["report_count"] += 1
            event["latest_report_at"] = max(event["latest_report_at"], report["reported_at"])
            if len(event["reports"]) < 12:
                event["reports"].append({key: report[key] for key in ("url", "title", "publisher", "reported_at")})
            elif trend:
                extra_trend_reports.setdefault(event["id"], []).append((report["url"], report["title"]))
    tag_query = """
        SELECT DISTINCT COALESCE(s.story_id,t.event_id) AS story_id,t.tag
        FROM event_story_tags t LEFT JOIN event_stories s ON s.event_id=t.event_id
        ORDER BY t.tag COLLATE NOCASE
    """
    if postgres:
        tag_query = """
            SELECT COALESCE(s.story_id,t.event_id) AS story_id,min(t.tag) AS tag
            FROM event_story_tags t LEFT JOIN event_stories s ON s.event_id=t.event_id
            GROUP BY COALESCE(s.story_id,t.event_id),lower(t.tag) ORDER BY lower(min(t.tag))
        """
    for row in db.execute(tag_query):
        event = events.get(row["story_id"])
        if event and len(event["tags"]) < 12:
            event["tags"].append(row["tag"])
    for row in db.execute("""
        SELECT s.story_id,e.location,e.lat,e.lon,e.title,e.summary,COALESCE(q.topic,e.category) AS category
        FROM event_stories s JOIN events e ON e.id=s.event_id LEFT JOIN news_topics q ON q.event_id=e.id
        WHERE s.event_id!=s.story_id ORDER BY e.occurred_at DESC
    """):
        event = events.get(row["story_id"])
        if event:
            event["topics"] = list(dict.fromkeys([
                *event["topics"], *event_topics(row["title"], row["summary"], row["category"]),
            ]))
            if event["lat"] is None and row["lat"] is not None:
                event.update({key: row[key] for key in ("location", "lat", "lon")})
    for link in db.execute("""
        SELECT DISTINCT COALESCE(s.story_id,d.event_id) AS story_id,d.platform,d.title,d.url
        FROM event_discussion_links d LEFT JOIN event_stories s ON d.event_id=s.event_id ORDER BY d.platform,d.title
    """):
        event = events.get(link["story_id"])
        if event and not any(item["url"] == link["url"] for item in event["discussion_links"]):
            event["discussion_links"].append({field: link[field] for field in ("platform", "title", "url")})
    scored = ("r.decision_context IS NOT NULL OR r.analysis_method='sample'" if require_detailed
              else "r.context_reviewed=1 OR r.analysis_method IN ('sample','curated_sample')")
    for row in db.execute(f"""
        WITH ranked AS (
            SELECT r.*, COALESCE(s.story_id,r.event_id) AS story_id,
                   row_number() OVER (
                       PARTITION BY COALESCE(s.story_id,r.event_id),r.platform,r.source_id
                       ORDER BY r.decision_context IS NOT NULL DESC,r.context_reviewed DESC,
                                COALESCE(s.story_id,r.event_id)=r.event_id DESC,r.event_id
                   ) AS reaction_rank
            FROM reactions r LEFT JOIN event_stories s ON s.event_id=r.event_id
            WHERE {time_filter} AND r.analysis_method!='excluded'
        )
        SELECT r.story_id, r.platform, r.sentiment, {emotion_label} AS emotion_label, COUNT(*) AS total,
               {stance} AS stance, {stance_target} AS stance_target,
               SUM(CASE WHEN {scored} THEN 1 ELSE 0 END) AS scored
        FROM ranked r WHERE {where}
        GROUP BY r.story_id, r.platform, r.sentiment, emotion_label, stance, stance_target
    """, [*time_params, *params]):
        event = events.get(row["story_id"])
        if event is None:
            continue
        event["counts"][row["sentiment"]] += row["scored"]
        event["pending"] += row["total"] - row["scored"]
        event["total"] += row["total"]
        emotion = row["emotion_label"]
        if emotion:
            event["emotions"][emotion] = event["emotions"].get(emotion, 0) + row["total"]
        if row["stance_target"] == "event" and row["stance"]:
            stance = row["stance"]
            event["stances"][stance] = event["stances"].get(stance, 0) + row["total"]
        p = row["platform"]
        event["platforms"][p] = event["platforms"].get(p, 0) + row["total"]
    for event in events.values():
        event["report_count"] += bool(event["url"])
    regional = []
    if trend:
        regional = keyword_context(db, events, clock, stamp, region, trend, topic, hours=trend_hours or hours,
                                  selected_region=trend_region, extra_reports=extra_trend_reports)
    visible = sorted(
        (event for event in events.values() if not reacted_only or event["total"] or event["id"] == selected_id),
        key=lambda event: (event["latest_report_at"], event["id"]), reverse=True,
    )
    page = paginate(visible) if paginate else None
    if not trend:
        returned = page["events"] if page is not None else visible
        regional = keyword_context(db, {event["id"]: event for event in returned}, clock, stamp, region, "",
                                   "" if page is not None else topic, hours=trend_hours or hours)
    if page is not None:
        return page
    states = [dict(row) for row in db.execute("SELECT * FROM source_state ORDER BY source")]
    if projected_count and tracked_count is None:
        tracked_count = db.execute(f"SELECT count(*) AS total FROM ({selection}) AS selected", event_params).fetchone()["total"]
    return {"mode": mode, "as_of": stamp(now()), "events": visible,
            "tracked_event_count": len(events) if tracked_count is None else tracked_count,
            "selected_event_id": selected_id, "sources": states, "regional_trends": regional}


def trend_reaction_summary(db, story_ids, hours, platform=None, person=None, *, require_detailed=False):
    result = {"total": 0, "pending": 0, "counts": {}, "emotions": {}}
    if not story_ids:
        return result
    window, time_params = reaction_window(hours, stamp(now() - timedelta(hours=hours)))
    postgres = getattr(db, "postgres", False)
    if postgres:
        scope = "id=ANY(?)"
        params = [list(story_ids), *time_params]
    else:
        scope = "id IN (" + ",".join("?" for _ in story_ids) + ")"
        params = [*story_ids, *time_params]
    filters = []
    for field, value in (("platform", platform), ("person_category", person)):
        if value:
            filters.append(f"AND r.{field}=?")
            params.append(value)
    reviewed = ("r.decision_context IS NOT NULL OR r.analysis_method='sample'" if require_detailed
                else "r.context_reviewed=1 OR r.analysis_method IN ('sample','curated_sample')")
    emotion = "r.emotion" if postgres else EMOTION_LABEL
    for row in db.execute(f"""
        WITH selected_stories AS (
            SELECT id FROM events WHERE {scope}
        ), members AS (
            SELECT id AS event_id FROM selected_stories
            UNION
            SELECT s.event_id FROM selected_stories chosen JOIN event_stories s ON s.story_id=chosen.id
        ), distinct_reactions AS (
            SELECT r.*, row_number() OVER (
                PARTITION BY r.platform,r.source_id
                ORDER BY r.decision_context IS NOT NULL DESC,r.context_reviewed DESC,r.posted_at DESC,r.event_id
            ) AS reaction_rank
            FROM members m JOIN reactions r ON r.event_id=m.event_id
            WHERE {window} AND r.analysis_method!='excluded' {" ".join(filters)}
        )
        SELECT r.sentiment,{emotion} AS emotion,CASE WHEN {reviewed} THEN 1 ELSE 0 END AS reviewed,
               count(*) AS n
        FROM distinct_reactions r WHERE reaction_rank=1 GROUP BY 1,2,3
    """, params):
        n = row["n"]
        result["total"] += n
        if row["reviewed"]:
            label = row["sentiment"]
            result["counts"][label] = result["counts"].get(label, 0) + n
        else:
            result["pending"] += n
        if label := row["emotion"]:
            result["emotions"][label] = result["emotions"].get(label, 0) + n
    return result


def event_reactions(db, event_id, hours, platform, person, limit=20, require_detailed=False):
    event_id = story_id(db, event_id)
    time_filter, time_params = reaction_window(hours, stamp(now() - timedelta(hours=hours)))
    postgres = getattr(db, "postgres", False)
    emotion_label = "r.emotion" if postgres else EMOTION_LABEL
    emotion_method = ("CASE WHEN r.emotion IS NOT NULL THEN COALESCE(r.emotion_method, analysis_method) END"
                      if postgres else f"""CASE WHEN r.emotion IS NULL THEN
                          CASE WHEN {EMOTION_LABEL} IS NOT NULL THEN 'explicit' END
                          ELSE COALESCE(r.emotion_method, analysis_method) END""")
    tag_source = "to_jsonb(r)->>'hashtags'" if postgres else "r.source_text"
    filters = []
    params = []
    for field, value in (("platform", platform), ("person_category", person)):
        if value is not None:
            filters.append(f"AND {field}=?")
            params.append(value)
    reaction_filter = " ".join(filters)
    rows = db.execute(f"""
        WITH ranked AS (
            SELECT r.*, row_number() OVER (
                PARTITION BY platform,source_id ORDER BY decision_context IS NOT NULL DESC,
                context_reviewed DESC,event_id=? DESC,event_id) AS reaction_rank
            FROM reactions r WHERE (event_id=? OR event_id IN (SELECT event_id FROM event_stories WHERE story_id=?))
                AND {time_filter} AND analysis_method!='excluded'
        )
        SELECT platform, CAST(? AS TEXT) AS event_id, person_category, sentiment, reaction, url, posted_at, analysis_method,
               sentiment_target, sentiment_reason, context_reviewed, author_name, decision_context,
               {emotion_label} AS emotion, {emotion_method} AS emotion_method, {tag_source} AS tag_source
        FROM ranked r WHERE reaction_rank=1 {reaction_filter}
        ORDER BY posted_at DESC, source_id LIMIT ?
    """, [event_id, event_id, event_id, *time_params, event_id, *params, limit])
    result = []
    for row in rows:
        row = dict(row)
        tag_value = row.pop("tag_source")
        row["hashtags"] = (json.loads(tag_value) if postgres and tag_value is not None
                           else extract_hashtags((None if postgres else tag_value) or row["reaction"]))
        result.append(row)
    return [row | {"decision_context": json.loads(row["decision_context"]) if row["decision_context"] else None,
                         "analysis_pending": row["analysis_method"] != "sample" and (
                             row["decision_context"] is None if require_detailed else
                             row["context_reviewed"] == 0 and row["analysis_method"] != "curated_sample")}
            for row in result]

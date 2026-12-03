import argparse
import hashlib
import json
import math
import re
from datetime import UTC, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .store import database, initialize, now, stamp
from .translation import LANGUAGES

CONSENT_COOKIE = "icarus_consent"
VISITOR_COOKIE = "icarus_visitor"
MAX_BODY = 4096
RETENTION_DAYS = 30
COUNT_TIMEZONE = ZoneInfo("Asia/Kolkata")
REGISTER_BITS = 12
REGISTER_COUNT = 1 << REGISTER_BITS
ID = re.compile(r"[0-9a-f]{32}\Z")
LANGUAGE = re.compile(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,4}\Z")
TIMEZONE = re.compile(r"[A-Za-z0-9_+\-]+(?:/[A-Za-z0-9_+\-]+){0,3}\Z")
ACTIONS = frozenset({
    "story_marker", "story_list", "story_tab", "publisher_link", "reaction_source",
    "map_view", "map_zoom", "map_reset", "map_sentiment", "view_filters",
    "time_range", "topic_filter", "language", "platform_status", "theme", "privacy_policy",
})


def referrer_origin(value):
    if not isinstance(value, str) or len(value) > 300:
        return ""
    try:
        ref = urlsplit(value)
        if ref.scheme in {"http", "https"} and ref.hostname and not ref.username and not ref.password:
            if re.fullmatch(r"[a-zA-Z0-9.-]+", ref.hostname):
                return f"{ref.scheme}://{ref.hostname.lower()}"
    except ValueError:
        return ""
    return ""


def label(payload, field, pattern, max_length):
    value = payload.get(field)
    return value if isinstance(value, str) and len(value) <= max_length and pattern.fullmatch(value) else ""


def purge(db, clock):
    db.execute("DELETE FROM analytics_visits WHERE last_seen<?", (stamp(clock - timedelta(days=RETENTION_DAYS)),))
    oldest_day = (clock.date() - timedelta(days=RETENTION_DAYS - 1)).isoformat()
    db.execute("DELETE FROM analytics_browser_counts WHERE day<?", (oldest_day,))
    db.execute("DELETE FROM analytics_browser_preferences WHERE day<?", (oldest_day,))


def remember_browser(db, visitor, clock):
    db.execute("""
        INSERT INTO analytics_browser_counts (browser_id,day,last_seen) VALUES (?, ?, ?)
        ON CONFLICT(browser_id,day) DO UPDATE SET last_seen=excluded.last_seen
    """, (visitor, clock.date().isoformat(), stamp(clock)))
    row = db.execute("SELECT registers FROM analytics_lifetime WHERE singleton=1").fetchone()
    if row:
        registers = bytearray(row["registers"])
        if add_browser(registers, visitor):
            db.execute("UPDATE analytics_lifetime SET registers=? WHERE singleton=1", (bytes(registers),))
    else:
        seed_lifetime(db)


def add_browser(registers, browser_id):
    # Keep HyperLogLog registers rather than a permanent record of browser identifiers.
    digest = int.from_bytes(hashlib.blake2b(browser_id.encode(), digest_size=8).digest(), "big")
    bucket = digest >> (64 - REGISTER_BITS)
    remaining = digest & ((1 << (64 - REGISTER_BITS)) - 1)
    rank = 65 - REGISTER_BITS - remaining.bit_length()
    if rank <= registers[bucket]:
        return False
    registers[bucket] = rank
    return True


def seed_lifetime(db):
    registers = bytearray(REGISTER_COUNT)
    for row in db.execute("SELECT browser_id FROM analytics_browser_counts UNION SELECT visitor_id FROM analytics_visits"):
        add_browser(registers, row["browser_id"])
    db.execute("INSERT INTO analytics_lifetime VALUES (1, ?) ON CONFLICT DO NOTHING", (bytes(registers),))


def initialize_lifetime(path):
    with database(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM analytics_lifetime WHERE singleton=1").fetchone():
            seed_lifetime(db)


def traffic_summary(db):
    clock = now().astimezone(COUNT_TIMEZONE)
    midnight = stamp(clock.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC))
    today = db.execute("""
        SELECT count(*) AS total FROM (
            SELECT browser_id FROM analytics_browser_counts WHERE last_seen>=?
            UNION SELECT visitor_id FROM analytics_visits WHERE last_seen>=?
        ) AS active_browsers
    """, (midnight, midnight)).fetchone()["total"]
    row = db.execute("SELECT registers FROM analytics_lifetime WHERE singleton=1").fetchone()
    if not row:
        return {"today": today, "lifetime": today}
    registers = bytes(row["registers"])
    empty = registers.count(0)
    estimate = 0.7213 / (1 + 1.079 / REGISTER_COUNT) * REGISTER_COUNT**2 / sum(2.0**-value for value in registers)
    if empty and estimate <= 2.5 * REGISTER_COUNT:
        estimate = REGISTER_COUNT * math.log(REGISTER_COUNT / empty)
    return {"today": today, "lifetime": max(today, round(estimate))}


def count_browser(path, visitor, preferences=None, *, open_db=database):
    if not ID.fullmatch(visitor):
        return False
    if preferences is not None:
        if not isinstance(preferences, dict) or set(preferences) - {"language", "timezone"}:
            return False
        language = label(preferences, "language", LANGUAGE, 48)
        timezone = label(preferences, "timezone", TIMEZONE, 64)
        if language not in LANGUAGES or (language == "en" and "timezone" in preferences) or (language != "en" and not timezone):
            return False
    clock = now()
    with open_db(path) as db:
        purge(db, clock)
        remember_browser(db, visitor, clock)
        if preferences is not None:
            if language == "en":
                db.execute("DELETE FROM analytics_browser_preferences WHERE browser_id=?", (visitor,))
            else:
                db.execute("""
                    INSERT INTO analytics_browser_preferences VALUES (?, ?, ?, ?)
                    ON CONFLICT(browser_id) DO UPDATE SET language=excluded.language,
                        timezone=excluded.timezone, day=excluded.day
                """, (visitor, language, timezone, clock.date().isoformat()))
    return True


def record(path, visitor, payload, *, open_db=database):
    if not ID.fullmatch(visitor) or not isinstance(payload, dict):
        return False
    visit = label(payload, "visit", ID, 32)
    page = label(payload, "page", ID, 32)
    seconds = payload.get("visible_seconds")
    clicks = payload.get("clicks", {})
    if (not visit or not page or type(seconds) is not int or not 0 <= seconds <= 86_400
            or not isinstance(clicks, dict) or any(
                action not in ACTIONS or type(count) is not int or not 1 <= count <= 10_000
                for action, count in clicks.items())):
        return False
    language = label(payload, "language", LANGUAGE, 48)
    timezone = label(payload, "timezone", TIMEZONE, 64)
    device = payload.get("device")
    device = device if device in ("compact", "wide") else ""
    clock = now()
    timestamp = stamp(clock)
    with open_db(path) as db:
        if not getattr(db, "postgres", False):
            db.execute("BEGIN IMMEDIATE")
        greatest = "greatest" if getattr(db, "postgres", False) else "max"
        purge(db, clock)
        page_owner = db.execute("SELECT visit_id FROM analytics_pages WHERE id=?", (page,)).fetchone()
        if page_owner and page_owner["visit_id"] != visit:
            return False
        db.execute("INSERT INTO analytics_visits VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                   (visit, visitor, timestamp, timestamp, language, timezone, device,
                    referrer_origin(payload.get("referrer"))))
        if not db.execute("SELECT 1 FROM analytics_visits WHERE id=? AND visitor_id=?", (visit, visitor)).fetchone():
            return False
        remember_browser(db, visitor, clock)
        db.execute("INSERT INTO analytics_pages VALUES (?, ?, 0) ON CONFLICT DO NOTHING", (page, visit))
        db.execute("UPDATE analytics_visits SET last_seen=? WHERE id=?", (timestamp, visit))
        db.execute(f"UPDATE analytics_pages SET visible_seconds={greatest}(visible_seconds,?) WHERE id=?", (seconds, page))
        db.executemany(f"""
            INSERT INTO analytics_clicks VALUES (?, ?, ?)
            ON CONFLICT(page_id,action) DO UPDATE SET count={greatest}(analytics_clicks.count,excluded.count)
        """, ((page, action, count) for action, count in clicks.items()))
    return True


def analytics_report(db, days):
    clock = now()
    cutoff = stamp(clock - timedelta(days=days))
    browser_cutoff = (clock.date() - timedelta(days=days - 1)).isoformat()
    totals = dict(db.execute("""
        SELECT count(*) AS visits FROM analytics_visits WHERE started_at>=?
    """, (cutoff,)).fetchone())
    totals["unique_browsers"] = db.execute("""
        SELECT count(*) AS total FROM (
            SELECT browser_id FROM analytics_browser_counts WHERE day>=?
            UNION SELECT visitor_id FROM analytics_visits WHERE started_at>=?
        ) AS active_browsers
    """, (browser_cutoff, browser_cutoff)).fetchone()["total"]
    totals.update(dict(db.execute("""
        SELECT count(*) AS page_loads,coalesce(sum(p.visible_seconds),0) AS visible_seconds
        FROM analytics_pages p JOIN analytics_visits v ON v.id=p.visit_id WHERE v.started_at>=?
    """, (cutoff,)).fetchone()))
    totals["average_visible_seconds_per_visit"] = round(totals["visible_seconds"] / max(totals["visits"], 1))
    totals["clicks_and_changes"] = {row["action"]: row["total"] for row in db.execute("""
        SELECT c.action,sum(c.count) AS total FROM analytics_clicks c
        JOIN analytics_pages p ON p.id=c.page_id JOIN analytics_visits v ON v.id=p.visit_id
        WHERE v.started_at>=? GROUP BY c.action ORDER BY total DESC, c.action
    """, (cutoff,))}
    dimensions = {"referrers": "referrer", "languages": "language", "timezones": "timezone", "viewport_sizes": "device"}
    for dimension, column in dimensions.items():
        fallback = "direct_or_unknown" if dimension == "referrers" else "unknown"
        totals[dimension] = {row["label"]: row["total"] for row in db.execute(f"""
            SELECT coalesce(nullif({column},''),?) AS label,count(*) AS total FROM analytics_visits
            WHERE started_at>=? GROUP BY {column} ORDER BY total DESC, label
        """, (fallback, cutoff))}
    totals["required_only_preferences"] = {
        dimension: {row["label"]: row["total"] for row in db.execute(f"""
            SELECT {column} AS label,count(*) AS total FROM analytics_browser_preferences WHERE day>=?
            GROUP BY {column} ORDER BY total DESC, label
        """, (browser_cutoff,))}
        for dimension, column in (("languages", "language"), ("timezones", "timezone"))
    }
    return totals


def report(path, days):
    with database(path) as db:
        purge(db, now())
        return analytics_report(db, days)


def main():
    parser = argparse.ArgumentParser(description="Report Icarus browser counts and optional site analytics.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    if not 1 <= args.days <= RETENTION_DAYS:
        parser.error(f"--days must be between 1 and {RETENTION_DAYS}.")
    initialize(args.db)
    print(json.dumps(report(args.db, args.days), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

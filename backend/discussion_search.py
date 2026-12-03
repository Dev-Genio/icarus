import argparse
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from .decisions import Decisions
from .model import DEFAULT_MODEL_URL, Qwen
from .news import INDIA_FEEDS
from .public_reactions import (
    BLUESKY_API, INDIA_BLUESKY, article_key, bluesky_links, bluesky_replies, classify, forum_replies,
)
from .sources import clean, request
from .store import database, initialize, now, save_reaction, source_state, stamp

FORUM = "https://lemmy.world/api/v3/"
SOURCE = "Public discussion search"
INDIA_PUBLISHERS = {feed[0] for feed in INDIA_FEEDS}


def matched_bluesky(event, model, query, links, since, upper):
    terms = {word for word in re.findall(r"[^\W\d_]+", query.casefold()) if len(word) >= 4}
    if not terms:
        return []

    def author_feed(actor):
        try:
            return request(BLUESKY_API + "getAuthorFeed", {"actor": actor, "limit": 100,
                           "filter": "posts_no_replies"}, timeout=5).get("feed", [])
        except OSError as exc:
            logging.warning("Bluesky discussion search for %s failed: %s", actor, type(exc).__name__)
            return []

    exact, candidates, seen = [], [], set()
    with ThreadPoolExecutor(max_workers=len(INDIA_BLUESKY)) as pool:
        for feed in pool.map(author_feed, INDIA_BLUESKY):
            for entry in feed:
                post = entry["post"]
                record = post.get("record", {})
                date = record.get("createdAt")
                if (entry.get("reason") or post["uri"] in seen or not date
                        or not since <= stamp(datetime.fromisoformat(date)) <= upper
                        or not (post.get("replyCount") or post.get("quoteCount"))):
                    continue
                seen.add(post["uri"])
                if any(article_key(url) in links for url, _ in bluesky_links(post)):
                    exact.append(post)
                    continue
                body = clean(record.get("text"))
                if sum(term in body.casefold() for term in terms) >= min(2, len(terms)):
                    candidates.append((post, {"headline": body[:400], "context": ""}))
    candidates = candidates[:12]
    if candidates:
        decisions = model.discussion_matches(event, [evidence for _, evidence in candidates])
        exact.extend(post for (post, _), relevant in zip(candidates, decisions, strict=True) if relevant)
    return exact


def search_discussions(path, model, event_id=None, query=None):
    clock = now()
    earliest = stamp(clock - timedelta(days=7))
    with database(path) as db:
        if event_id:
            event = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            if event is None:
                raise ValueError("No event with that ID.")
        else:
            event = db.execute("""
                SELECT e.* FROM events e LEFT JOIN discussion_checks d ON d.event_id = e.id
                WHERE e.id LIKE 'news-%' AND e.category != 'Earthquakes' AND e.occurred_at >= ?
                  AND (d.checked_at IS NULL OR d.checked_at < ?)
                  AND NOT EXISTS (SELECT 1 FROM reactions r
                    WHERE r.event_id = e.id AND r.analysis_method != 'excluded' AND r.posted_at >= ?)
                ORDER BY d.checked_at, e.occurred_at DESC LIMIT 1
            """, (earliest, stamp(clock - timedelta(hours=4)), earliest)).fetchone()
        if event is None:
            return 0
        links = {article_key(event["url"])}
        links.update(article_key(row[0]) for row in db.execute(
            "SELECT url FROM event_reports WHERE event_id = ?", (event["id"],)))
        links.discard(("", ""))

    since = max(earliest, stamp(datetime.fromisoformat(event["occurred_at"]) - timedelta(days=3)))
    upper = stamp(clock + timedelta(minutes=5))
    query = query or model.discussion_query(event)
    data = request(FORUM + "search", {"q": query, "type_": "Posts",
                                     "sort": "New", "limit": 20}, timeout=7)
    exact, candidates = [], []
    for entry in data.get("posts", []):
        post = entry["post"]
        date = post.get("published")
        if (not date or not since <= stamp(datetime.fromisoformat(date)) <= upper
                or post.get("removed") or post.get("deleted") or not entry.get("counts", {}).get("comments")):
            continue
        if article_key(post.get("url")) in links:
            exact.append(post)
        else:
            candidates.append(post)
    if candidates:
        evidence = [{"headline": clean(post.get("name"))[:240], "context": clean(post.get("body"))[:550]}
                    for post in candidates]
        exact.extend(post for post, match in zip(candidates, model.discussion_matches(event, evidence), strict=True)
                     if match)

    india = event["publisher"] in INDIA_PUBLISHERS or "India" in (event["location"] or "").split(", ")
    bluesky = matched_bluesky(event, model, query, links, since, upper) if india else []
    saved = 0
    if exact or bluesky:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

        analyzer = SentimentIntensityAnalyzer()
        threads = [forum_replies(("lemmy", FORUM, post["id"])) for post in exact]
        threads.extend(bluesky_replies(post) for post in bluesky)
        for replies in threads:
            rows = [classify(analyzer, event, reply) for reply in replies if since <= reply["posted_at"] <= upper]
            with database(path) as db:
                for row in rows:
                    save_reaction(db, row)
                saved += db.total_changes
    with database(path) as db:
        db.execute("INSERT OR REPLACE INTO discussion_checks VALUES (?, ?)", (event["id"], stamp(clock)))
        source_state(db, SOURCE, "connected",
                     f"Last event search found {len(exact) + len(bluesky)} matching threads and added {saved} replies.")
    return saved


def collect_discussions(path, model):
    try:
        search_discussions(path, model)
    except (OSError, ValueError, KeyError) as exc:
        logging.warning("Public discussion search: %s", type(exc).__name__)
        with database(path) as db:
            source_state(db, SOURCE, "degraded", "Last event search failed. The event remains eligible for retry.")


def main():
    parser = argparse.ArgumentParser(description="Search public discussions for an event and collect source-linked replies.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--event", required=True)
    parser.add_argument("--query")
    args = parser.parse_args()
    openai_key = os.environ.get("OPENAI_API_KEY")
    model_url = os.environ.get("PPI_MODEL_BASE_URL", DEFAULT_MODEL_URL)
    if not openai_key and not model_url:
        parser.error("Configure OPENAI_API_KEY or PPI_MODEL_BASE_URL.")
    initialize(args.db)
    model = Decisions(openai_key, args.db) if openai_key else Qwen(model_url)
    count = search_discussions(args.db, model, args.event, args.query)
    print(f"Added {count} public replies.")


if __name__ == "__main__":
    main()

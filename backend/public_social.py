import argparse
import fcntl
import json
import logging
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin
from xml.etree import ElementTree

from .decisions import decision_config, decision_model
from .public_links import post_link, reddit_thread_id
from .reddit_backfill import TIMEOUT_SOURCE, comment_link, gather, review_and_save
from .reddit_discovery import thread_searches
from .social_backfill import discover_articles, verify_and_save
from .sources import open_response, request
from .store import database, initialize, now, source_state, stamp

SOURCE = "Public Reddit and X collection"
REDDIT = "https://www.reddit.com"
MAX_PAGE_BYTES = 2 * 1024 * 1024


class RedditLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = {}

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        value = attrs.get("permalink") or (attrs.get("href") if tag == "a" else None)
        if value:
            url = urljoin(REDDIT, value)
            if parsed := post_link(url):
                if parsed[0] == "reddit":
                    self.links.setdefault(parsed[1], parsed[2])


def reddit_links(url, params=None):
    with open_response(url, params, headers={"Accept": "text/html", "User-Agent": "Icarus/1.0"}, timeout=6) as response:
        parser = RedditLinks()
        parser.feed(response.read(MAX_PAGE_BYTES).decode("utf-8", "replace"))
    return list(parser.links.values())


def indexed_links(query, platform):
    site = "reddit.com/r/" if platform == "reddit" else "x.com"
    query = f"site:{site} {query}"[:250]
    searx = os.environ.get("PPI_SEARXNG_URL", "").rstrip("/")
    brave = os.environ.get("BRAVE_API_KEY")
    if searx:
        result = request(searx + "/search", {"q": query, "format": "json", "time_range": "week"}, timeout=6)
        urls = [item.get("url", "") for item in result.get("results", [])]
    elif brave:
        result = request("https://api.search.brave.com/res/v1/web/search",
                         {"q": query, "freshness": "pw", "count": 10},
                         {"X-Subscription-Token": brave}, timeout=6)
        urls = [item.get("url", "") for item in result.get("web", {}).get("results", [])]
    else:
        with open_response("https://www.bing.com/search", {"q": query, "format": "rss"}, timeout=6) as response:
            root = ElementTree.fromstring(response.read(128 * 1024))
        urls = [item.findtext("link", "") for item in root.findall("./channel/item")]
    return [parsed[2] for url in urls if (parsed := post_link(url)) and parsed[0] == platform][:10]


def thread_location(url):
    if comment := comment_link(url):
        return REDDIT + comment[2].split("/comment/")[0] + "/"
    return url


def collect_event(path, model, event, links, clock, days, extra):
    event_id = event["id"]
    cutoff = clock - timedelta(days=days)
    stats = Counter(events=1)
    embedded = {}
    reddit = {}
    comments = {link: None for link in extra.get("comments", []) if comment_link(link)}
    with database(path) as db:
        pending = db.execute("""
            SELECT url FROM public_reddit_pending WHERE event_id=? ORDER BY discovered_at, source_id LIMIT 24
        """, (event_id,)).fetchall()
        comments.update(dict.fromkeys(row[0] for row in pending))

    def add(url, context):
        if parsed := post_link(url):
            platform, identity, canonical = parsed
            if platform == "x":
                embedded.setdefault(identity, (canonical, context))
            else:
                if comment_link(canonical):
                    comments.setdefault(canonical, None)
                thread = thread_location(canonical)
                reddit.setdefault(reddit_thread_id(thread), {"url": thread})

    for url, context in links.values():
        add(url, context)
    for url in extra.get("links", []):
        add(url, "Public search result")
    if not extra.get("skip_search"):
        query = model.discussion_query(event)
        searches = (("reddit", lambda: reddit_links(REDDIT + "/search/", {"q": query, "t": "week", "sort": "new"})),
                    ("reddit", lambda: indexed_links(query, "reddit")),
                    ("x", lambda: indexed_links(query, "x")))
        for platform, search in (*thread_searches(event, cutoff, clock), *searches):
            try:
                results = search()
            except (OSError, ValueError, ElementTree.ParseError):
                stats[f"{platform}_search_failures"] += 1
                continue
            stats[f"{platform}_search_links"] += len(results)
            if platform.startswith("reddit_"):
                stats["reddit_search_links"] += len(results)
            for url in results[:10]:
                add(url, "Public search result")

    stats.update(verify_and_save(path, model, event, embedded, list(reddit.values()),
                                 stamp(cutoff), stamp(clock), x_limit=12, reddit_limit=8))
    with database(path) as db:
        threads = db.execute("""
            SELECT d.source_id, d.url
            FROM event_discussion_links d
            LEFT JOIN public_reddit_thread_checks c
                ON c.event_id=d.event_id AND c.source_id=d.source_id
            WHERE d.event_id=? AND d.platform='reddit'
            ORDER BY c.checked_at IS NOT NULL, c.checked_at, d.source_id
            LIMIT 12
        """, (event_id,)).fetchall()
    for source_id, url in threads:
        url = thread_location(url)
        thread_id = reddit_thread_id(url)
        with database(path) as db:
            db.execute("INSERT OR REPLACE INTO public_reddit_thread_checks VALUES (?, ?, ?)",
                       (event_id, source_id, stamp(clock)))
        try:
            results = reddit_links(url)
        except (OSError, ValueError):
            stats["reddit_thread_failures"] += 1
            continue
        matches = [link for link in results if (parsed := comment_link(link)) and parsed[0] == thread_id]
        stats["reddit_public_threads_with_comments" if matches else "reddit_threads_without_visible_comments"] += 1
        for link in matches[:40]:
            comments.setdefault(link, None)
    if comments:
        _, verified, checks = gather(path, {event_id: list(comments)}, cutoff, clock, jobs=3)
        stats.update({f"reddit_comments_{name}": count for name, count in checks.items()})
        stats["reddit_reactions_added"] = review_and_save(path, model, event, verified.get(event_id, []))
    return stats


def collect_public_social(path, days=7, limit=8, manifest=None):
    token, url = decision_config()
    if not token and not url:
        with database(path) as db:
            source_state(db, SOURCE, "unconfigured", "Configure OpenAI Decisions or Qwen to verify event relevance.")
        return Counter()
    with Path(path).with_suffix(".public-social.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if manifest is None else 0))
        except BlockingIOError:
            logging.info("Public social collection is already running.")
            return Counter()
        return collect_batch(path, decision_model(path, token, url), days, limit, manifest)


def collect_batch(path, model, days, limit, manifest):
    clock = now()
    with database(path) as db:
        if manifest is None:
            db.execute("DELETE FROM public_reddit_pending WHERE discovered_at<? OR event_id IN "
                       "(SELECT id FROM events WHERE occurred_at<?)",
                       (stamp(clock - timedelta(days=days)), stamp(clock - timedelta(days=days))))
            rows = db.execute("""
                WITH reports AS (SELECT event_id, count(*) AS n FROM event_reports GROUP BY event_id),
                     pending AS (SELECT DISTINCT event_id FROM public_reddit_pending
                                 WHERE NOT EXISTS (SELECT 1 FROM public_social_backoff WHERE source=? AND retry_at>?)),
                     eligible AS (
                         SELECT e.*, coalesce(r.n,0) AS report_count, p.event_id IS NOT NULL AS pending_comments,
                                EXISTS (SELECT 1 FROM event_discussion_links d
                                        WHERE d.event_id=e.id AND d.platform='reddit') AS known_thread,
                                c.next_check_at
                         FROM events e LEFT JOIN reports r ON r.event_id=e.id
                         LEFT JOIN pending p ON p.event_id=e.id
                         LEFT JOIN public_social_checks c ON c.event_id=e.id
                         WHERE e.id LIKE 'news-%' AND e.occurred_at BETWEEN ? AND ?
                           AND (c.event_id IS NULL OR c.next_check_at<=? OR c.report_count < coalesce(r.n,0))
                     ), revisits AS (
                         SELECT id FROM eligible WHERE next_check_at<=?
                         ORDER BY next_check_at, id LIMIT ?
                     ), backlog AS (
                         SELECT id FROM eligible WHERE NOT pending_comments AND next_check_at IS NULL
                         ORDER BY occurred_at, id LIMIT ?
                     )
                SELECT * FROM eligible
                ORDER BY id IN (SELECT id FROM revisits) DESC, pending_comments DESC,
                         id IN (SELECT id FROM backlog) DESC,
                         known_thread DESC, next_check_at IS NOT NULL, occurred_at DESC, id
                LIMIT ?
            """, (TIMEOUT_SOURCE, stamp(clock), stamp(clock - timedelta(days=days)), stamp(clock), stamp(clock),
                  stamp(clock), max(1, limit // 4) if limit > 1 else 0, limit // 4, limit)).fetchall()
        else:
            rows = []
            for event_id in manifest:
                row = db.execute("""
                    SELECT e.*, (SELECT count(*) FROM event_reports r WHERE r.event_id=e.id) AS report_count
                    FROM events e WHERE e.id=? AND e.occurred_at BETWEEN ? AND ?
                """, (event_id, stamp(clock - timedelta(days=days)), stamp(clock))).fetchone()
                if row:
                    rows.append(row)
        articles = {}
        for event in rows:
            event_id = event["id"]
            articles[event_id] = {row["url"]: row["title"] for row in db.execute("""
                SELECT url,title FROM event_reports WHERE event_id=? ORDER BY reported_at DESC LIMIT 8
            """, (event_id,))}
            if event["url"]:
                articles[event_id][event["url"]] = event["title"]
    found, stats = discover_articles(articles, jobs=8, include_reddit=True)

    def process(event):
        event_id = event["id"]
        retry = timedelta(hours=2)
        try:
            result = collect_event(path, model, dict(event), found.get(event_id, {}), clock, days,
                                   (manifest or {}).get(event_id, {}))
            if any(result[key] for key in ("reddit_comments_rate_limited", "reddit_comments_deferred")):
                with database(path) as db:
                    pause = db.execute("SELECT retry_at FROM public_social_backoff WHERE source=?", (TIMEOUT_SOURCE,)).fetchone()
                if pause:
                    retry = max(timedelta(minutes=1), datetime.fromisoformat(pause[0]) - now())
            elif not any(count for key, count in result.items() if key.endswith(("_failures", "_unavailable"))):
                if manifest is None and event["pending_comments"]:
                    retry = timedelta(minutes=1)
                else:
                    age = clock - datetime.fromisoformat(event["occurred_at"])
                    retry = timedelta(hours=2 if age < timedelta(days=2) else 6)
        except (OSError, ValueError, KeyError) as exc:
            logging.warning("Public social verification for %s: %s", event_id, type(exc).__name__)
            result = Counter(event_failures=1)
        if manifest is None or result["reddit_comments_deferred"] or result["reddit_comments_rate_limited"]:
            with database(path) as db:
                db.execute("INSERT OR REPLACE INTO public_social_checks VALUES (?, ?, ?)",
                           (event_id, stamp(now() + retry), event["report_count"]))
        return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        for result in pool.map(process, rows):
            stats.update(result)
    with database(path) as db:
        state = "degraded" if any(count for key, count in stats.items() if key.endswith(
            ("_failures", "_unavailable", "_without_visible_comments", "_deferred", "_rate_limited"))) else "connected"
        source_state(db, SOURCE if manifest is None else "Public social verification backfill", state,
                     f"Checked {len(rows)} events and {stats['articles']} articles. "
                     f"Added {stats['reddit_links_added']} Reddit threads, {stats['reddit_reactions_added']} Reddit comments and {stats['x_reactions_added']} X posts. "
                     f"Search surfaced {stats['reddit_search_links']} Reddit links and {stats['x_search_links']} X links. "
                     f"Reddit returned no visible comments on {stats['reddit_threads_without_visible_comments']} thread pages. "
                     f"Deferred {stats['reddit_comments_deferred'] + stats['reddit_comments_rate_limited']} comments for retry.")
    logging.info("%s: %s", SOURCE, dict(stats))
    return stats


def main():
    parser = argparse.ArgumentParser(description="Discover and verify public Reddit comments and X reactions.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--manifest", type=Path, help="Event IDs mapped to public links and comment permalinks.")
    args = parser.parse_args()
    if min(args.days, args.limit) < 1:
        parser.error("--days and --limit must be positive.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    initialize(args.db)
    manifest = json.loads(args.manifest.read_text()) if args.manifest else None
    print(json.dumps(collect_public_social(args.db, args.days, args.limit, manifest), sort_keys=True))


if __name__ == "__main__":
    main()

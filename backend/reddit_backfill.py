import argparse
import json
import logging
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from threading import Event
from urllib.error import HTTPError
from urllib.parse import urlsplit

from .decisions import decision_config, decision_model
from .public_reactions import candidate
from .sources import open_response
from .store import database, initialize, now, save_reaction, source_state, stamp

SOURCE = "Verified Reddit comment backfill"
PREFIX = "Verified Reddit comment: "
COMMENT_PATH = re.compile(r"/r/([A-Za-z0-9_]+)/comments/([a-z0-9]+)/[A-Za-z0-9_]+/([a-z0-9]+)/?$")
THREAD_PATH = re.compile(r"/r/[A-Za-z0-9_]+/comments/([a-z0-9]+)(?:/|$)")
MAX_EMBED_BYTES = 1024 * 1024
REVIEW_BATCH_SIZE = 12
TIMEOUT_SOURCE = "Reddit comment embeds"


def comment_link(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in {"reddit.com", "www.reddit.com", "old.reddit.com"}:
        return None
    if matches := COMMENT_PATH.fullmatch(parts.path):
        subreddit, thread, comment = matches.groups()
        return thread, comment, f"/r/{subreddit}/comments/{thread}/comment/{comment}/"
    return None


class CommentEmbed(HTMLParser):
    def __init__(self, thread, comment):
        super().__init__()
        self.thread = f"t3_{thread}"
        self.comment = f"t1_{comment}"
        self.timestamp = None
        self.authors = set()
        self.body_depth = 0
        self.body = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "a" and attrs.get("data-testid") == "user-name":
            profile = urlsplit(attrs.get("href") or "")
            if profile.hostname in {None, "www.reddit.com", "reddit.com"} and (
                    match := re.fullmatch(r"/(?:user|u)/([A-Za-z0-9_-]+)/?", profile.path)):
                self.authors.add(match[1])
        if tag == "shreddit-screenview-data" and attrs.get("data"):
            data = json.loads(attrs["data"])
            info = data.get("comment") if isinstance(data, dict) else None
            if isinstance(info, dict) and info.get("id") == self.comment and info.get("post_id") == self.thread:
                self.timestamp = info.get("created_timestamp")
        if tag == "div":
            if self.body_depth:
                self.body_depth += 1
            elif attrs.get("id") == f"{self.comment}-post-rtjson-content":
                self.body_depth = 1
        elif self.body_depth and tag in {"br", "li", "p", "blockquote"}:
            self.body.append(" ")

    def handle_endtag(self, tag):
        if self.body_depth and tag == "div":
            self.body_depth -= 1

    def handle_data(self, data):
        if self.body_depth:
            self.body.append(data)


def verify_comment(link, cutoff, until):
    thread, comment, path = link
    with open_response(f"https://embed.reddit.com{path}", headers={"Accept": "text/html", "User-Agent": "Icarus/1.0"}, timeout=8) as response:
        if response.headers.get_content_type() != "text/html":
            return None
        html = response.read(MAX_EMBED_BYTES + 1)
    if len(html) > MAX_EMBED_BYTES:
        return None
    parser = CommentEmbed(thread, comment)
    parser.feed(html.decode("utf-8", "replace"))
    text = " ".join("".join(parser.body).split())
    if (parser.timestamp is None or text.casefold() in {"", "[removed]", "[deleted]"}
            or "this action was performed automatically" in text.casefold()):
        return None
    posted = datetime.fromtimestamp(int(parser.timestamp) / 1000, UTC)
    if not cutoff <= posted <= until:
        return None
    author = next(iter(parser.authors)) if len(parser.authors) == 1 else None
    return candidate("reddit", comment, f"https://www.reddit.com{path}", text, stamp(posted), author_name=author)


def gather(path, manifest, cutoff, until, jobs):
    events, candidates = {}, defaultdict(dict)
    with database(path) as db:
        for event_id, urls in manifest.items():
            event = db.execute("SELECT * FROM events WHERE id=? AND occurred_at<=?", (event_id, stamp(until))).fetchone()
            if not event:
                continue
            events[event_id] = dict(event)
            existing = {row[0] for row in db.execute("""
                SELECT source_id FROM reactions WHERE event_id=? AND platform='reddit'
                UNION SELECT source_id FROM public_social_reviews WHERE event_id=? AND platform='reddit'
            """, (event_id, event_id))}
            for url in urls:
                link = comment_link(url)
                if link and link[1] not in existing:
                    candidates[event_id].setdefault(link[1], link)
                    db.execute("INSERT OR IGNORE INTO public_reddit_pending VALUES (?, ?, ?, ?)",
                               (event_id, link[1], f"https://www.reddit.com{link[2]}", stamp(now())))
        pause = db.execute("SELECT retry_at FROM public_social_backoff WHERE source=?", (TIMEOUT_SOURCE,)).fetchone()
    found = defaultdict(list)
    origins = defaultdict(list)
    for event_id, links in candidates.items():
        for link in links.values():
            origins[link].append(event_id)
    stats = Counter(checked=0)
    if pause and pause[0] > stamp(now()):
        stats["deferred"] = len(origins)
        return events, found, stats
    paused = Event()
    deferred = object()

    def read(link):
        if paused.is_set():
            return deferred
        try:
            return verify_comment(link, cutoff, until)
        except HTTPError as error:
            if error.code in {404, 410}:
                return None
            if error.code == 429:
                paused.set()
            raise

    expired = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        tasks = {pool.submit(read, link): link for link in origins}
        for task in as_completed(tasks):
            link = tasks[task]
            try:
                verified = task.result()
            except HTTPError as exc:
                stats["checked"] += 1
                if exc.code == 429:
                    stats["rate_limited"] += 1
                    retry = (exc.headers or {}).get("Retry-After", "").strip()
                    try:
                        until_retry = now() + timedelta(seconds=int(retry)) if retry.isdecimal() else parsedate_to_datetime(retry)
                        until_retry = max(now() + timedelta(minutes=1), until_retry.astimezone(UTC))
                    except (ValueError, OverflowError, TypeError):
                        until_retry = now() + timedelta(minutes=15)
                    with database(path) as db:
                        db.execute("""INSERT INTO public_social_backoff VALUES (?, ?)
                                      ON CONFLICT(source) DO UPDATE SET retry_at=max(excluded.retry_at,retry_at)""",
                                   (TIMEOUT_SOURCE, stamp(until_retry)))
                else:
                    stats["unavailable"] += 1
                continue
            except (OSError, ValueError, OverflowError):
                stats["checked"] += 1
                stats["unavailable"] += 1
                continue
            if verified is deferred:
                stats["deferred"] += 1
                continue
            stats["checked"] += 1
            if not verified:
                stats["unverified"] += 1
                expired.extend((event_id, link[1]) for event_id in origins[link])
                continue
            stats["verified"] += 1
            for event_id in origins[link]:
                found[event_id].append(verified | {"thread": link[0]})
    if expired:
        with database(path) as db:
            db.executemany("DELETE FROM public_reddit_pending WHERE event_id=? AND source_id=?", expired)
    return events, found, stats


def review_and_save(path, model, event, posts):
    with database(path) as db:
        threads = {match[1]: row["title"] for row in db.execute(
            "SELECT title,url FROM event_discussion_links WHERE event_id=? AND platform='reddit'", (event["id"],))
            if (match := THREAD_PATH.match(urlsplit(row["url"]).path))}
    rows = [post | {"discussion_context": PREFIX + threads.get(post["thread"], "public Reddit discussion")} for post in posts]
    by_id = {row["source_id"]: row for row in rows}
    added = 0
    for offset in range(0, len(rows), REVIEW_BATCH_SIZE):
        labels = model.reactions(event, rows[offset:offset + REVIEW_BATCH_SIZE])
        with database(path) as db:
            before = db.total_changes
            for label in labels:
                post = by_id[label["source_id"]]
                save_reaction(db, dict(platform="reddit", source_id=post["source_id"], event_id=event["id"],
                                       url=post["url"], posted_at=post["posted_at"], reaction=post["text"],
                                       source_text=post["text"], discussion_context=post["discussion_context"],
                                       person_category=label["person_category"], sentiment=label["sentiment"],
                                       emotion=label["emotion"], context_reviewed=1, analysis_method=model.method,
                                       author_name=post.get("author_name"), parent_text=post.get("parent_text"),
                                       decision_context=label.get("decision_context")))
            added += db.total_changes - before
            db.executemany("INSERT OR IGNORE INTO public_social_reviews VALUES (?, 'reddit', ?)",
                           ((event["id"], post["source_id"]) for post in rows[offset:offset + REVIEW_BATCH_SIZE]))
            db.executemany("DELETE FROM public_reddit_pending WHERE event_id=? AND source_id=?",
                           ((event["id"], post["source_id"]) for post in rows[offset:offset + REVIEW_BATCH_SIZE]))
    return added


def main():
    parser = argparse.ArgumentParser(description="Verify public Reddit comment embeds and backfill relevant reactions.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--manifest", type=Path, required=True, help="JSON object mapping event IDs to public comment URLs.")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--jobs", type=int, default=6)
    args = parser.parse_args()
    token, url = decision_config()
    if not token and not url:
        parser.error("Configure OPENAI_API_KEY or PPI_MODEL_BASE_URL to verify event relevance.")
    if args.days < 1 or not 1 <= args.jobs <= 12:
        parser.error("Use positive days and 1–12 jobs.")
    manifest = json.loads(args.manifest.read_text())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    initialize(args.db)
    clock = now()
    events, found, stats = gather(args.db, manifest, clock - timedelta(days=args.days), clock, args.jobs)
    print(f"Checked {stats['checked']} public comment embeds, verified {stats['verified']} in the date window.", flush=True)
    model = decision_model(args.db, token, url)
    for event_id, posts in found.items():
        try:
            stats["reactions_added"] += review_and_save(args.db, model, events[event_id], posts)
        except (OSError, ValueError, KeyError) as exc:
            stats["review_failures"] += 1
            logging.warning("Could not complete relevance review for %s: %s", event_id, type(exc).__name__)
    with database(args.db) as db:
        source_state(db, SOURCE, "degraded" if any(stats[key] for key in ("review_failures", "rate_limited", "deferred")) else "connected",
                     f"Added {stats['reactions_added']} Reddit reactions. Verified {stats['verified']} dated comments"
                     f" from {stats['checked']} public embeds without a Reddit login.")
    print(json.dumps(dict(stats), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()

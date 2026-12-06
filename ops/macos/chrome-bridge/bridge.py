"""Loopback bridge between the Chrome capture extension and Icarus."""
import hashlib
import hmac
import json
import os
import logging
import re
import sqlite3
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

APP = Path(os.environ.get("ICARUS_APP_DIR", "/Library/Application Support/Icarus"))
DB = APP / "data/live.sqlite3"
BACKFILL_UNTIL = APP / "data/chrome-backfill-until"
sys.path.insert(0, str(APP))

from backend.local_metrics import record
from backend.decisions import decision_config, decision_model
from backend.public_links import post_link, reddit_thread_id
from backend.public_reactions import candidate
from backend.reddit_backfill import comment_link
from backend.reaction_coverage import uncovered_browser_targets
from backend.resurfacing import older_hashtag_targets, trend_signals
from backend.reddit_relevance import relevant_browser_posts
from backend.store import database, save_reaction, stamp
from backend.sources import cooldown_deadline, reddit_cooldown
from dashboard import console_status
from tag_explorer import explore

PORT = 18746
TOKEN = (Path(__file__).resolve().parent / "token").read_text().strip()
CAPTURE_QUEUE = DB.with_name("chrome-capture.sqlite3")
CAPTURE_READY = threading.Event()
CAPTURE_LIMIT = 240
trend_lock = threading.Lock()
last_tags = (None, 0)
thread_review_cache = {}
thread_review_window = None


STOP_WORDS = set("after with from about will have says over into amid this what when where latest breaking live updates report more today".split())


def search_terms(title):
    terms = re.findall(r"[^\W_]+(?:['’-][^\W_]+)*", title.split("|")[0], re.UNICODE)
    useful = [word for word in terms if len(word) >= 3 and word.casefold() not in STOP_WORDS]
    proper = [word for word in useful if word[:1].isupper() or word.isdigit()]
    return " ".join(list(dict.fromkeys(proper + useful))[:4])


def matching_hashtag(tags, headlines):
    for tag in tags:
        folded = tag.casefold().replace("_", "")
        if len(folded) < 6:
            continue
        for headline in headlines:
            terms = re.findall(r"[^\W_]+", headline.casefold())
            phrases = {"".join(terms[i:i + n]) for i in range(len(terms)) for n in range(2, 6)}
            if folded in phrases or re.search(r"(?<!\w)#" + re.escape(tag) + r"(?!\w)", headline, re.I):
                return tag
    return None


def search_urls(terms, *, require_all=False):
    reddit_query = " AND ".join(f'"{word}"' for word in terms.split()) if require_all else terms
    return [
        "https://www.reddit.com/search/?" + urlencode({"q": reddit_query, "sort": "new", "t": "week"}),
        "https://x.com/search?" + urlencode({"q": terms, "f": "live"}),
    ]


def backfill_active(clock):
    try:
        return clock.timestamp() < int(BACKFILL_UNTIL.read_text().strip())
    except (FileNotFoundError, ValueError):
        return False


def active_discussions(db, clock):
    """Revisit verified discussions with new comments or a recent headline."""
    rows = db.execute("""
        WITH recent_reactions AS (
            SELECT event_id, platform, max(posted_at) AS last_reaction
            FROM reactions WHERE posted_at>=? AND analysis_method!='excluded'
            GROUP BY event_id, platform
        ), candidates AS (
            SELECT d.event_id,d.url,d.platform,
                   row_number() OVER (PARTITION BY d.platform,d.event_id
                                      ORDER BY d.source_id DESC) AS event_rank,
                   coalesce(r.last_reaction,e.occurred_at) AS activity
            FROM event_discussion_links d JOIN events e ON e.id=d.event_id
            LEFT JOIN recent_reactions r ON r.event_id=d.event_id AND r.platform=d.platform
            WHERE d.platform IN ('reddit','x') AND (r.event_id IS NOT NULL OR e.occurred_at>=?)
        ), ranked AS (
            SELECT event_id,url,platform,
                   row_number() OVER (PARTITION BY platform ORDER BY activity DESC,event_id) AS rank
            FROM candidates WHERE event_rank=1
        )
        SELECT event_id,url FROM ranked WHERE rank<=6 ORDER BY rank,platform
    """, (stamp(clock - timedelta(hours=24)), stamp(clock - timedelta(hours=12))))
    jobs = []
    for row in rows:
        link = post_link(row["url"])
        if link:
            jobs.append({"event": row["event_id"], "url": link[2]})
    return jobs


def targets(hashtags=()):
    clock = datetime.now(UTC)
    backfilling = backfill_active(clock)
    with database(DB) as db:
        keywords = trend_signals(db, clock)
        older_tags = older_hashtag_targets(db, hashtags, clock)
        events = db.execute("""
            WITH recent AS (
                SELECT id, title, occurred_at, category,
                       row_number() OVER (PARTITION BY category ORDER BY occurred_at DESC, id) AS category_rank
                FROM events
                WHERE id LIKE 'news-%' AND occurred_at BETWEEN ? AND ?
            )
            SELECT id, title FROM recent
            ORDER BY category_rank > 2, occurred_at DESC, id LIMIT 12
        """, (stamp(clock - timedelta(days=2)), stamp(clock))).fetchall()
        coverage = uncovered_browser_targets(db, clock, limit=48 if backfilling else 12)
        coverage_ids = {row["id"] for row in coverage}
        events = coverage if backfilling else coverage + [row for row in events if row["id"] not in coverage_ids]
        jobs = [] if backfilling else active_discussions(db, clock)
        signal_ids = list(dict.fromkeys([*older_tags, *keywords]))
        if signal_ids:
            slots = ",".join("?" for _ in signal_ids)
            older = db.execute(f"""
                SELECT id,title FROM events WHERE id IN ({slots}) AND occurred_at<=?
                ORDER BY occurred_at DESC,id
            """, (*signal_ids, stamp(clock - timedelta(days=2)))).fetchall()
            if older:
                offset = int(clock.timestamp()) // 300 * 8 % len(older)
                older = (older[offset:] + older[:offset])[:8]
            older_ids = {row["id"] for row in older}
            events = older + [row for row in events if row["id"] not in older_ids]
        remaining = {row["id"] for row in events}
        extra = [event_id for event_id in keywords if event_id not in remaining][:8] if not backfilling else []
        if extra:
            slots = ",".join("?" for _ in extra)
            events += db.execute(f"SELECT id,title FROM events WHERE id IN ({slots}) ORDER BY occurred_at DESC,id",
                                 extra).fetchall()
        for event in events:
            event_id = event["id"]
            thread_links = db.execute("""
                SELECT url FROM event_discussion_links WHERE event_id=? AND platform='reddit'
                ORDER BY rowid DESC LIMIT 2
            """, (event_id,)).fetchall()
            reports = db.execute("""
                SELECT title FROM event_reports WHERE event_id=? ORDER BY reported_at DESC LIMIT 6
            """, (event_id,)).fetchall()
            terms = search_terms(event["title"])
            tag = older_tags.get(event_id) or matching_hashtag(hashtags, [event["title"], *(row["title"] for row in reports)])
            urls = [row["url"] for row in thread_links]
            if trend := keywords.get(event_id):
                urls.extend(search_urls(f'"{trend}"' if " " in trend else trend))
            if tag:
                urls.append("https://x.com/search?" + urlencode({"q": "#" + tag, "f": "live"}))
                spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", tag.replace("_", " "))
                if " " in spaced:
                    urls.extend(search_urls(f'"{spaced}"')[:1])
                elif tag == older_tags.get(event_id):
                    urls.extend(search_urls(tag)[:1])
            if terms:
                urls.extend(search_urls(terms, require_all=True))
            jobs.extend({"event": event_id, "url": url} for url in dict.fromkeys(urls))
    return list({(job["event"], job["url"]): job for job in jobs}.values())


def review_capture(event_id, rows):
    global thread_review_window
    with database(DB) as db:
        event = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        known = {(row[0], row[1]) for row in db.execute(
            "SELECT platform,source_id FROM public_social_reviews WHERE event_id=?", (event_id,))}
        verified_threads = {reddit_thread_id(row[0]): row[1] for row in db.execute(
            "SELECT url,title FROM event_discussion_links WHERE event_id=? AND platform='reddit'", (event_id,))}
    if not event:
        return
    clock = datetime.now(UTC)
    posts = {}
    for item in rows[:80]:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        link = post_link(item["url"])
        if not link:
            continue
        platform, identity, url = link
        context = None
        if platform == "reddit":
            comment = comment_link(url)
            if not comment:
                continue
            identity = comment[1]
            context = str(item.get("threadTitle") or "")[:240]
        try:
            date = datetime.fromisoformat(item.get("timestamp", ""))
        except (TypeError, ValueError):
            continue
        body = item.get("text")
        if ((platform, identity) in known or not date.tzinfo or
                not clock - timedelta(days=7) <= date <= clock or not isinstance(body, str)):
            continue
        row = candidate(platform, identity, url, body[:4000], date.isoformat(), context,
                        author_name=item.get("author"))
        if row:
            posts[platform, identity] = row
    record("chrome_capture_filter", received=min(len(rows), 80), eligible=len(posts))
    if not posts:
        return
    _, model_url = decision_config()
    if not model_url:
        raise ValueError("Local Qwen is required.")
    model = decision_model(DB, None, model_url)
    window = int(clock.timestamp()) // 1800
    if thread_review_window != window:
        thread_review_cache.clear()
        thread_review_window = window
    samples = relevant_browser_posts(dict(event), posts.values(), model, thread_review_cache, verified_threads)
    record("chrome_thread_filter", eligible=len(posts), passed=len(samples))
    samples.sort(key=lambda row: row["posted_at"], reverse=True)
    sample = samples[:4]
    if not sample:
        return False
    # X and Reddit IDs occupy separate namespaces in the database.
    by_id = {str(index): row for index, row in enumerate(sample)}
    labels = model.reactions(dict(event), [row | {"source_id": key} for key, row in by_id.items()])
    with database(DB) as db:
        before = db.total_changes
        for label in labels:
            row = by_id[label["source_id"]]
            save_reaction(db, dict(
                platform=row["platform"], source_id=row["source_id"], event_id=event_id,
                url=row["url"], posted_at=row["posted_at"], reaction=row["text"],
                source_text=row["text"], author_name=row.get("author_name"),
                discussion_context=row.get("discussion_context"), context_reviewed=1,
                person_category=label["person_category"], sentiment=label["sentiment"],
                emotion=label["emotion"], analysis_method=model.method,
                decision_context=label.get("decision_context")))
        saved = db.total_changes - before
        db.executemany("INSERT OR IGNORE INTO public_social_reviews VALUES (?, ?, ?)",
                       ((event_id, row["platform"], row["source_id"]) for row in sample))
    record("chrome_review", reviewed=len(sample), accepted=len(labels), saved=saved)
    logging.info("Reviewed %s Chrome reactions for %s; accepted %s", len(sample), event_id, len(labels))
    return len(samples) > len(sample)


def enqueue_capture(event_id, rows):
    payload = json.dumps(rows[:80], sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode()).hexdigest()
    now = datetime.now(UTC)
    with database(CAPTURE_QUEUE) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM captures WHERE queued_at < ?", (stamp(now - timedelta(days=7)),))
        if db.execute("SELECT 1 FROM captures WHERE event_id=? AND digest=?", (event_id, digest)).fetchone():
            return True
        if db.execute("SELECT count(*) FROM captures").fetchone()[0] >= CAPTURE_LIMIT:
            return False
        db.execute("INSERT INTO captures VALUES (?, ?, ?, ?, ?)",
                   (event_id, digest, payload, stamp(now), stamp(now)))
    CAPTURE_READY.set()
    return True


def process_captures():
    while True:
        CAPTURE_READY.clear()
        if (APP / "model.paused").is_file():
            CAPTURE_READY.wait(15)
            continue
        with database(CAPTURE_QUEUE) as db:
            row = db.execute("""
                SELECT * FROM captures WHERE retry_at<=? ORDER BY queued_at, rowid LIMIT 1
            """, (stamp(datetime.now(UTC)),)).fetchone()
        if row is None:
            CAPTURE_READY.wait(10)
            continue
        identity = (row["event_id"], row["digest"])
        try:
            more = review_capture(row["event_id"], json.loads(row["payload"]))
        except Exception:
            logging.exception("Chrome capture import failed for %s; it will be retried", row["event_id"])
            retry = stamp(datetime.now(UTC) + timedelta(minutes=5))
            with database(CAPTURE_QUEUE) as db:
                db.execute("UPDATE captures SET retry_at=? WHERE event_id=? AND digest=?", (retry, *identity))
        else:
            with database(CAPTURE_QUEUE) as db:
                if more:
                    # Reviewed IDs are committed before rotation, so resuming after
                    # a restart skips completed work while keeping the original batch.
                    db.execute("UPDATE captures SET queued_at=? WHERE event_id=? AND digest=?",
                               (stamp(datetime.now(UTC)), *identity))
                else:
                    db.execute("DELETE FROM captures WHERE event_id=? AND digest=?", identity)


class Bridge(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def respond(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        return (self.headers.get("Host") == f"127.0.0.1:{PORT}" and
                hmac.compare_digest(self.headers.get("Authorization", "").encode(), ("Bearer " + TOKEN).encode()))

    def console_get(self, path):
        top_level = path == "/console" and self.headers.get("Sec-Fetch-Mode") == "navigate"
        if (self.headers.get("Host") != f"127.0.0.1:{PORT}"
                or not top_level and self.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}):
            self.respond(403, {})
            return
        if path == "/console/tags":
            params = parse_qs(urlsplit(self.path).query)
            kind = params.get("kind", ["hashtag"])[0]
            if kind not in {"hashtag", "keyword"}:
                self.respond(400, {})
                return
            try:
                self.respond(200, explore(kind, params.get("tag", [""])[0][:80],
                                          params.get("q", [""])[0][:80]))
            except sqlite3.Error:
                self.respond(503, {"error": "Collector database is temporarily unavailable."})
            return
        if path == "/console/status":
            try:
                self.respond(200, console_status())
            except sqlite3.Error:
                self.respond(503, {"error": "Collector database is temporarily unavailable."})
            return
        filename, content_type = {
            "/console": ("dashboard.html", "text/html"),
            "/console.css": ("dashboard.css", "text/css"),
            "/console.js": ("dashboard.js", "text/javascript"),
            "/console/cormorant.woff2": ("cormorant-garamond.woff2", "font/woff2"),
            "/console/source-sans.woff2": ("source-sans-3.woff2", "font/woff2"),
            "/console/engraving.jpg": ("icarus-engraving.jpg", "image/jpeg"),
        }[path]
        body = Path(__file__).with_name(filename).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in {"/console", "/console/status", "/console/tags", "/console.css", "/console.js",
                    "/console/cormorant.woff2", "/console/source-sans.woff2", "/console/engraving.jpg"}:
            self.console_get(path)
        elif not self.authorized():
            self.respond(403, {})
        elif urlsplit(self.path).path == "/targets":
            values = parse_qs(urlsplit(self.path).query).get("tag", [])[:24]
            tags = [value for value in values if re.fullmatch(r"[^\W]{3,48}", value)]
            global last_tags
            with trend_lock:
                now = datetime.now(UTC).timestamp()
                if tags and (tags != last_tags[0] or now - last_tags[1] >= 300):
                    record("chrome_hashtags", tags=tags)
                    last_tags = (tags, now)
            if cooldown_deadline(reddit_cooldown(APP)) > datetime.now(UTC).timestamp():
                self.respond(503, {"error": "Chrome collection is cooling down after an HTTP 429."})
                return
            self.respond(200, targets(tags))
        else:
            self.respond(404, {})

    def do_POST(self):
        if not self.authorized():
            self.respond(403, {})
            return
        if self.path not in {"/capture", "/scan"}:
            self.respond(404, {})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 512_000 or self.headers.get_content_type() != "application/json":
                raise ValueError()
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError()
            if self.path == "/scan":
                names = ("pages_opened", "pages_read", "pages_blocked", "reaction_candidates", "hashtags")
                counts = {name: payload.get(name, 0) for name in names}
                if any(type(value) is not int or not 0 <= value <= (6000 if name == "reaction_candidates" else 200)
                       for name, value in counts.items()):
                    raise ValueError()
                record("chrome_scan", **counts)
                self.respond(200, {})
                return
            event, rows = payload["event"], payload["rows"]
            if not isinstance(event, str) or not re.fullmatch(r"news-[0-9a-f]+", event) or not isinstance(rows, list):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            self.respond(400, {})
            return
        if not enqueue_capture(event, rows):
            record("chrome_queue_busy")
            self.respond(429, {})
            return
        self.respond(202, {})


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with database(CAPTURE_QUEUE) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS captures (
            event_id TEXT, digest TEXT, payload TEXT, queued_at TEXT, retry_at TEXT,
            PRIMARY KEY (event_id, digest)
        )""")
    threading.Thread(target=process_captures, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Bridge).serve_forever()

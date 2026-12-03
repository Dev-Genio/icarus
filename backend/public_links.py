import argparse
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from .public_reactions import candidate, classify
from .sources import clean, request
from .store import database, initialize, now, save_reaction, stamp

X = re.compile(r"/(?:[A-Za-z0-9_]+/status|i/(?:web/)?status)/([0-9]{8,22})(?:/|$)")
REDDIT = re.compile(r"/r/[A-Za-z0-9_]+/comments/[a-z0-9]+(?:/[A-Za-z0-9_]+){0,2}/?$")
REDDIT_EMBED_LINK = re.compile(r'<a\s+[^>]*href=["\']([^"\']+)', re.IGNORECASE)


def post_link(value):
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme != "https" or url.netloc != url.hostname:
        return None
    if url.hostname in {"x.com", "www.x.com", "twitter.com", "www.twitter.com"} and (match := X.match(url.path)):
        return "x", match[1], "https://x.com" + match[0].rstrip("/")
    if url.hostname in {"reddit.com", "www.reddit.com", "old.reddit.com"} and REDDIT.fullmatch(url.path):
        return "reddit", url.path.rstrip("/").lower(), f"https://www.reddit.com{url.path.rstrip('/')}/"
    return None


def reddit_thread_id(url):
    return urlsplit(url).path.split("/")[4]


def read_post(platform, identity, url):
    if platform == "reddit":
        data = request("https://www.reddit.com/oembed", {"url": url}, timeout=5)
        if data.get("provider_name", "").lower() != "reddit" or not data.get("html"):
            return None
        expected = urlsplit(url).path.lower().split("/")[:5]
        if not any((resolved := post_link(link)) and resolved[0] == "reddit"
                   and urlsplit(resolved[2]).path.lower().split("/")[:5] == expected
                   for link in REDDIT_EMBED_LINK.findall(data["html"])):
            return None
        title = clean(data.get("title"))
        return title or "Reddit discussion", None
    data = request("https://publish.x.com/oembed", {"url": url, "omit_script": "true"}, timeout=5)
    resolved = post_link(data.get("url", ""))
    if resolved is None or resolved[:2] != ("x", identity):
        return None
    paragraph = re.search(r"<p\b[^>]*>(.*?)</p>", data.get("html", ""), re.IGNORECASE | re.DOTALL)
    if not paragraph:
        return None
    try:
        posted = datetime.fromtimestamp(((int(identity) >> 22) + 1288834974657) / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None
    if not datetime(2011, 1, 1, tzinfo=UTC) <= posted <= now() + timedelta(minutes=5):
        return None
    text = clean(paragraph[1])
    return text, candidate("x", identity, resolved[2], text, stamp(posted), author_name=data.get("author_name"))


def collect_public_links(path, event, links, model=None):
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

    unique = {}
    for link in links:
        if parsed := post_link(link):
            unique.setdefault(parsed[:2], parsed)
    with database(path) as db:
        known = {(row[0], row[1]) for row in db.execute(
            "SELECT platform, source_id FROM event_discussion_links WHERE event_id = ?", (event["id"],))}
    evidence = []
    for platform, identity, url in [value for key, value in unique.items() if key not in known][:8]:
        try:
            result = read_post(platform, identity, url)
        except (OSError, ValueError) as exc:
            logging.info("Public %s permalink %s: %s", platform, identity, type(exc).__name__)
            continue
        if result is not None:
            title, reaction = result
            evidence.append((platform, identity, url, title, reaction))
    if not evidence:
        return 0, 0
    analyzer = SentimentIntensityAnalyzer()
    # Links in article body can be incidental. Check the text against the event before counting it.
    scoring = [item for item in evidence if item[4] is not None]
    approved = model.discussion_matches(event, [{"headline": item[3][:400], "context": ""} for item in scoring]) \
        if model and scoring else [True] * len(scoring)
    reactions = [item[4] for item, match in zip(scoring, approved, strict=True) if match]
    with database(path) as db:
        for platform, identity, url, title, _ in evidence:
            db.execute("INSERT OR IGNORE INTO event_discussion_links VALUES (?, ?, ?, ?, ?)",
                       (event["id"], platform, identity, url, title[:180]))
        before = db.total_changes
        for reaction in reactions:
            save_reaction(db, classify(analyzer, event, reaction))
        return len(evidence), db.total_changes - before


def main():
    parser = argparse.ArgumentParser(description="Import public Reddit and X permalinks for a known event.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--event", required=True)
    parser.add_argument("urls", nargs="+")
    args = parser.parse_args()
    initialize(args.db)
    with database(args.db) as db:
        event = db.execute("SELECT * FROM events WHERE id = ?", (args.event,)).fetchone()
    if event is None:
        parser.error("No event with that ID.")
    links, reactions = collect_public_links(args.db, dict(event), args.urls)
    print(f"Verified {links} discussion links and added {reactions} public reactions.")


if __name__ == "__main__":
    main()

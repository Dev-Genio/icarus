import argparse
import json
import logging
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
from threading import Semaphore
from urllib.error import HTTPError
from urllib.parse import parse_qs, urljoin, urlsplit

from .decisions import decision_config, decision_model
from .public_links import post_link, read_post, reddit_thread_id
from .sources import open_response, public_url
from .store import database, initialize, now, save_reaction, source_state, stamp

MAX_ARTICLE_BYTES = 2 * 1024 * 1024
REVIEW_BATCH_SIZE = 12
SOURCE = "Public social backfill"


class ArticleEmbeds(HTMLParser):
    def __init__(self, include_direct=False):
        super().__init__()
        self.include_direct = include_direct
        self.in_article = 0
        self.in_quote = []
        self.links = {}
        self.reddit = {}

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        is_tweet = "twitter-tweet" in (attrs.get("class") or "").split()
        if tag in {"article", "main"}:
            self.in_article += 1
        if tag == "blockquote":
            self.in_quote.append(is_tweet)
        if tag == "a" and (any(self.in_quote) or (self.include_direct and self.in_article)):
            self.add(attrs.get("href") or "")
        if tag == "a":
            parsed = post_link(attrs.get("href") or "")
            if parsed and parsed[0] == "reddit":
                self.reddit.setdefault(parsed[1], parsed[2])
        if is_tweet:
            self.add_id(attrs.get("data-tweet-id") or "")
        if tag == "iframe":
            url = urlsplit(attrs.get("src") or "")
            if url.scheme == "https" and url.netloc in {"platform.twitter.com", "platform.x.com"}:
                self.add_id(parse_qs(url.query).get("id", [""])[0])

    def handle_endtag(self, tag):
        if tag == "blockquote" and self.in_quote:
            self.in_quote.pop()
        if tag in {"article", "main"} and self.in_article:
            self.in_article -= 1

    def add(self, url):
        parsed = post_link(url)
        if parsed and parsed[0] == "x":
            self.links.setdefault(parsed[1], parsed[2])

    def add_id(self, post_id):
        if post_id.isascii() and post_id.isdigit():
            self.add(f"https://x.com/i/status/{post_id}")


def article_social_links(url, include_reddit=False):
    for attempt in range(3):
        if urlsplit(url).scheme != "https" or not public_url(url):
            raise ValueError("Article URL is not public HTTPS.")
        try:
            with open_response(url, headers={"Accept": "text/html", "User-Agent": "Icarus/1.0"}, timeout=6) as response:
                if response.headers.get_content_type() not in {"text/html", "application/xhtml+xml"}:
                    return []
                html = response.read(MAX_ARTICLE_BYTES).decode("utf-8", "replace")
            parser = ArticleEmbeds(include_direct=include_reddit)
            parser.feed(html)
            return list(parser.links.values()) + (list(parser.reddit.values()) if include_reddit else [])
        except HTTPError as error:
            location = error.headers.get("Location")
            if error.code not in {301, 302, 303, 307, 308} or not location or attempt == 2:
                raise
            url = urljoin(url, location)
    return []


def load_targets(db, cutoff, per_day, skip_per_day, manifest, manifest_only):
    ranked = db.execute("""
        WITH activity AS (
            SELECT event_id, sum(platform IN ('reddit','x')) AS social, count(*) AS reactions
            FROM reactions WHERE posted_at >= ? AND analysis_method != 'excluded' GROUP BY event_id
        ), ranked AS (
            SELECT e.*, row_number() OVER (PARTITION BY substr(e.occurred_at, 1, 10)
                ORDER BY coalesce(a.social, 0), coalesce(a.reactions, 0) DESC, e.occurred_at DESC, e.id) AS daily_rank
            FROM events e LEFT JOIN activity a ON a.event_id=e.id
            WHERE e.occurred_at >= ? AND e.id LIKE 'news-%' AND e.url IS NOT NULL
        ) SELECT * FROM ranked WHERE daily_rank > ? AND daily_rank <= ? ORDER BY occurred_at DESC
    """, (cutoff, cutoff, skip_per_day, per_day + skip_per_day))
    targets = {row["id"]: dict(row) for row in ranked}
    articles = defaultdict(dict)
    if not manifest_only and not skip_per_day:
        for row in db.execute("SELECT event_id, title, url FROM event_reports WHERE reported_at >= ?", (cutoff,)):
            articles[row["event_id"]][row["url"]] = row["title"]
    for event_id in articles.keys() | manifest.keys():
        if event_id not in targets:
            row = db.execute("SELECT * FROM events WHERE id=? AND occurred_at>=?", (event_id, cutoff)).fetchone()
            if row:
                targets[event_id] = dict(row)
    for event_id, event in targets.items():
        if event["url"] and not manifest_only:
            articles[event_id][event["url"]] = event["title"]
        for report in manifest.get(event_id, {}).get("articles", []):
            articles[event_id][report["url"]] = report["title"]
    return targets, articles


def discover_articles(articles, jobs, include_reddit=False):
    by_url = defaultdict(dict)
    for event_id, reports in articles.items():
        for url, title in reports.items():
            by_url[url][event_id] = title
    limits = {urlsplit(url).hostname: Semaphore(2) for url in by_url}

    def read(url):
        with limits[urlsplit(url).hostname]:
            return article_social_links(url, include_reddit)

    found = defaultdict(dict)
    stats = Counter(articles=len(by_url))
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        tasks = {pool.submit(read, url): url for url in by_url}
        for task in as_completed(tasks):
            url = tasks[task]
            try:
                links = task.result()
            except (OSError, ValueError):
                stats["article_failures"] += 1
                continue
            if links:
                stats["articles_with_embeds"] += 1
            for event_id, title in by_url[url].items():
                for link in links:
                    context = f"Linked or embedded in publisher report: {title}"
                    found[event_id].setdefault(post_link(link)[1], (link, context))
    return found, stats


def verify_and_save(path, model, event, embedded, threads, cutoff, until, *, x_limit=None, reddit_limit=None):
    event_id = event["id"]
    with database(path) as db:
        existing = {row[0] for row in db.execute("""
            SELECT source_id FROM reactions WHERE event_id=? AND platform='x'
            UNION SELECT source_id FROM public_social_reviews WHERE event_id=? AND platform='x'
        """, (event_id, event_id))}
        known_threads = {reddit_thread_id(row[0]) for row in db.execute("""
            SELECT url FROM event_discussion_links WHERE event_id=? AND platform='reddit'
        """, (event_id,)) if post_link(row[0])}
        known_threads.update(row[0] for row in db.execute("""
            SELECT source_id FROM public_social_reviews WHERE event_id=? AND platform='reddit_thread'
        """, (event_id,)))
    stats = Counter()
    evidence = []
    unchecked = [(identity, evidence) for identity, evidence in embedded.items() if identity not in existing]
    for identity, (url, context) in unchecked[:x_limit]:
        try:
            result = read_post("x", identity, url)
        except (OSError, ValueError):
            stats["embed_failures"] += 1
            continue
        if not result or not result[1]:
            stats["embed_failures"] += 1
            continue
        _, post = result
        if cutoff <= post["posted_at"] <= until:
            evidence.append(post | {"discussion_context": context})
    stats["x_verified_candidates"] = len(evidence)
    for offset in range(0, len(evidence), REVIEW_BATCH_SIZE):
        batch = evidence[offset:offset + REVIEW_BATCH_SIZE]
        by_id = {post["source_id"]: post for post in batch}
        reactions = []
        for label in model.reactions(event, batch):
            post = by_id[label["source_id"]]
            reactions.append(dict(platform="x", source_id=post["source_id"], event_id=event_id,
                                  person_category=label["person_category"], sentiment=label["sentiment"],
                                  emotion=label["emotion"], source_text=post["text"], reaction=post["text"],
                                  discussion_context=post["discussion_context"], url=post["url"], posted_at=post["posted_at"],
                                  context_reviewed=1, analysis_method=model.method, author_name=post.get("author_name"),
                                  parent_text=post.get("parent_text"), decision_context=label.get("decision_context")))
        with database(path) as db:
            before = db.total_changes
            for reaction in reactions:
                save_reaction(db, reaction)
            stats["x_reactions_added"] += db.total_changes - before
            db.executemany("INSERT OR IGNORE INTO public_social_reviews VALUES (?, 'x', ?)",
                           ((event_id, identity) for identity in by_id))
            db.executemany("INSERT OR IGNORE INTO event_discussion_links VALUES (?, 'x', ?, ?, ?)",
                           ((event_id, row["source_id"], row["url"], row["reaction"][:180]) for row in reactions))
    reddit = {}
    for result in threads:
        parsed = post_link(result["url"])
        date = result.get("date")
        if parsed and parsed[0] == "reddit" and (not date or cutoff[:10] <= date <= until[:10]):
            thread_id = reddit_thread_id(parsed[2])
            if thread_id not in known_threads:
                reddit.setdefault(thread_id, (parsed[1], parsed[2], result.get("title") or "Reddit discussion"))
    checked = []
    for identity, url, title in list(reddit.values())[:reddit_limit]:
        try:
            result = read_post("reddit", identity, url)
        except (OSError, ValueError):
            stats["reddit_embed_failures"] += 1
            continue
        if result:
            checked.append((identity, url, title if result[0] == "Reddit discussion" else result[0]))
        else:
            stats["reddit_embed_failures"] += 1
    matches = model.discussion_matches(event, [{"headline": title, "context": ""} for _, _, title in checked])
    with database(path) as db:
        links = [(event_id, "reddit", identity, url, title[:180])
                 for (identity, url, title), match in zip(checked, matches, strict=True) if match]
        db.executemany("INSERT OR IGNORE INTO public_social_reviews VALUES (?, 'reddit_thread', ?)",
                       ((event_id, reddit_thread_id(url)) for _, url, _ in checked))
        for link in links:
            stats["reddit_links_added"] += db.execute(
                "INSERT OR IGNORE INTO event_discussion_links VALUES (?, ?, ?, ?, ?)", link).rowcount
    return stats


def main():
    parser = argparse.ArgumentParser(description="Backfill verified X embeds and public Reddit thread links.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--per-day", type=int, default=28, help="Priority articles per day, in addition to related reports.")
    parser.add_argument("--skip-per-day", type=int, default=0, help="Skip that many ranked articles per day and omit related reports.")
    parser.add_argument("--jobs", type=int, default=12)
    parser.add_argument("--manifest", type=Path, help="Additional related articles and dated public Reddit search results by event ID.")
    parser.add_argument("--manifest-only", action="store_true", help="Process only links supplied in the manifest.")
    args = parser.parse_args()
    token, url = decision_config()
    if not token and not url:
        parser.error("Configure OPENAI_API_KEY or PPI_MODEL_BASE_URL to verify reaction and discussion relevance.")
    if args.days < 1 or min(args.per_day, args.skip_per_day) < 0 or not 1 <= args.jobs <= 24:
        parser.error("Use positive days, nonnegative daily limits, and 1–24 jobs.")
    if args.manifest_only and not args.manifest:
        parser.error("--manifest-only requires --manifest.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    manifest = json.loads(args.manifest.read_text()) if args.manifest else {}
    clock = now()
    cutoff, until = stamp(clock - timedelta(days=args.days)), stamp(clock)
    initialize(args.db)
    with database(args.db) as db:
        events, articles = load_targets(db, cutoff, 0 if args.manifest_only else args.per_day,
                                        args.skip_per_day, manifest, args.manifest_only)
    print(f"Scanning {len({url for reports in articles.values() for url in reports})} articles for {len(events)} events from {cutoff}.", flush=True)
    embedded, stats = discover_articles(articles, args.jobs)
    model = decision_model(args.db, token, url)
    relevant = [event_id for event_id in events if embedded.get(event_id) or manifest.get(event_id, {}).get("reddit")]
    with ThreadPoolExecutor(max_workers=min(4, args.jobs)) as pool:
        tasks = {pool.submit(verify_and_save, args.db, model, events[event_id], embedded[event_id],
                             manifest.get(event_id, {}).get("reddit", []), cutoff, until): event_id for event_id in relevant}
        for task in as_completed(tasks):
            try:
                stats.update(task.result())
            except (OSError, ValueError, KeyError) as exc:
                stats["verification_failures"] += 1
                logging.warning("Verification for %s: %s", tasks[task], type(exc).__name__)
    with database(args.db) as db:
        source_state(db, SOURCE, "degraded" if stats["verification_failures"] else "connected",
                     f"Added {stats['x_reactions_added']} verified X reactions and {stats['reddit_links_added']} Reddit discussion links."
                     f" Scanned {stats['articles']} articles.")
    print(json.dumps(dict(stats), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()

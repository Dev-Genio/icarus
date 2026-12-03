import argparse
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from pathlib import Path

from .collector import headlines
from .news import FEEDS, INDIA_FEEDS, earthquakes, geotag, read_feed
from .news_search import search_news
from .store import database, initialize, now, source_state, stamp

REGIONAL_FEEDS = (
    *(("BBC News", "Other", f"https://feeds.bbci.co.uk/news/world/{section}/rss.xml") for section in (
        "africa", "asia", "asia/india", "asia/china", "europe", "latin_america", "middle_east", "us_and_canada")),
    *(("The Guardian", "Other", f"https://www.theguardian.com/{section}/rss") for section in (
        "world/africa", "world/asia", "world/europe-news", "world/middleeast", "world/americas", "us-news",
        "australia-news", "uk-news", "world/ukraine")),
    *(("The Guardian", topic, f"https://www.theguardian.com/{section}/rss") for topic, section in (
        ("Politics", "politics"), ("Markets", "business"), ("Climate", "environment"),
        ("Technology", "technology"), ("Pop Culture", "film"), ("Pop Culture", "music"), ("Sports", "sport"))),
    *(("Le Monde", "Other", f"https://www.lemonde.fr/en/{section}/rss_full.xml") for section in (
        "americas", "united-states", "united-kingdom", "le-monde-africa", "asia-and-pacific", "middle-east", "europe")),
    ("Le Monde", "Climate", "https://www.lemonde.fr/en/environment/rss_full.xml"),
    ("NPR", "Other", "https://feeds.npr.org/1004/rss.xml"),
    ("NPR", "Politics", "https://feeds.npr.org/1014/rss.xml"),
    ("NPR", "Pop Culture", "https://feeds.npr.org/1008/rss.xml"),
    ("ABC Australia", "Other", "https://www.abc.net.au/news/feed/45910/rss.xml"),
    ("RNZ", "Other", "https://www.rnz.co.nz/rss/world.xml"),
    ("RNZ", "Other", "https://www.rnz.co.nz/rss/national.xml"),
    ("Indian Express", "Other", "https://indianexpress.com/section/world/feed/"),
    ("Indian Express", "Markets", "https://indianexpress.com/section/business/feed/"),
    ("CNA", "Other", "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml"),
    ("CBC News", "Other", "https://www.cbc.ca/webfeed/rss/rss-world"),
    ("CBC News", "Other", "https://www.cbc.ca/webfeed/rss/rss-canada"),
    ("France 24", "Other", "https://www.france24.com/en/rss"),
    ("Africanews", "Other", "https://www.africanews.com/feed/rss"),
    ("Buenos Aires Herald", "Other", "https://buenosairesherald.com/feed"),
    ("The Conversation", "Other", "https://theconversation.com/global/articles.atom"),
    ("ABC News", "Other", "https://abcnews.com/abcnews/internationalheadlines"),
    ("TechCrunch", "Technology", "https://techcrunch.com/feed/"),
    ("ESPN", "Sports", "https://www.espn.com/espn/rss/news"),
)


def backfill_headlines(path, cutoff, *, india=False):
    feeds = INDIA_FEEDS if india else (*FEEDS, *REGIONAL_FEEDS)
    total_entries = 0
    failures = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        checks = {pool.submit(read_feed, feed, cutoff=cutoff, limit=200): feed for feed in feeds}
        quakes = None if india else pool.submit(earthquakes, "week")
        for task in as_completed(checks):
            publisher, _, url = checks[task]
            try:
                entries, _, _ = task.result()
                headlines(path, entries)
                total_entries += len(entries)
            except Exception as exc:
                failures.append(url)
                logging.warning("%s backfill feed %s failed: %s", publisher, url, exc)
        if quakes:
            try:
                entries, _, _ = quakes.result()
                entries = [entry for entry in entries if entry["page_age"] >= stamp(cutoff)]
                headlines(path, entries)
                total_entries += len(entries)
            except Exception as exc:
                failures.append("USGS")
                logging.warning("USGS historical feed failed: %s", exc)
    name = "India news backfill" if india else "News backfill"
    feed_count = len(feeds) + (not india)
    with database(path) as db:
        source_state(db, name, "degraded" if failures else "connected",
                     f"Read {total_entries} entries from {feed_count - len(failures)} feeds. {len(failures)} unavailable.")
    return failures


def backfill_locations(path, cutoff):
    with database(path) as db:
        rows = db.execute("""
            SELECT e.id, e.title, e.summary FROM events e
            LEFT JOIN enriched g ON g.event_id = e.id
            WHERE e.occurred_at >= ? AND e.lat IS NULL AND g.event_id IS NULL
        """, (stamp(cutoff),)).fetchall()
    places = [place | {"id": row["id"]} for row in rows
              if (place := geotag(row["title"], row["summary"]))]
    with database(path) as db:
        db.executemany("UPDATE events SET location=:location, lat=:lat, lon=:lon WHERE id=:id AND lat IS NULL", places)
        source_state(db, "Location backfill", "connected",
                     f"Located {db.total_changes} additional events using named places.")
    return len(places)


def main():
    parser = argparse.ArgumentParser(description="Backfill public events and their linked reactions.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--india", action="store_true", help="Scope the backfill to India-focused sources.")
    parser.add_argument("--query", action="append", default=[], help="Additional SearXNG news query. Can be repeated.")
    parser.add_argument("--news-only", action="store_true")
    parser.add_argument("--reactions-only", action="store_true")
    args = parser.parse_args()
    if args.days < 1 or args.reactions_only and (args.news_only or args.query):
        parser.error("Set a positive number of days and select at most one source mode.")
    initialize(args.db)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cutoff = now() - timedelta(days=args.days)
    if not args.reactions_only:
        backfill_headlines(args.db, cutoff, india=args.india)
        for query in args.query:
            try:
                headlines(args.db, (item for item in search_news(query, days=args.days, limit=50) if item["page_age"]))
            except (OSError, ValueError) as exc:
                logging.warning("Search query %r failed: %s", query, exc)
        print(f"Geotagged {backfill_locations(args.db, cutoff)} existing unmapped events.", flush=True)
    if not args.news_only:
        from .reaction_history import backfill_reactions
        backfill_reactions(args.db, cutoff, india=args.india)


if __name__ == "__main__":
    main()

import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from .collector import headlines
from .keywords import REGIONS, key
from .news import canonical_article, feed_fields, feed_text
from .sources import clean
from .store import database, now, source_state, stamp

FEED = "https://trends.google.com/trending/rss?geo="


def parse_trends(data, clock):
    document = ElementTree.fromstring(data)
    channel = document.find("channel")
    if channel is None:
        raise ValueError("Expected a Google Trends RSS channel.")
    trends = []
    for item in channel.findall("item"):
        fields = feed_fields(item)
        label = clean(feed_text(fields, "title"))[:160]
        keyword = key(label)
        try:
            started = parsedate_to_datetime(feed_text(fields, "pubDate"))
            started = started.astimezone(UTC) if started.tzinfo else started.replace(tzinfo=UTC)
        except (ValueError, TypeError, OverflowError):
            continue
        if not keyword or not clock - timedelta(hours=24) <= started <= clock + timedelta(minutes=5):
            continue
        traffic = feed_text(fields, "approx_traffic")
        volume = traffic if re.fullmatch(r"[\d,]+\+?", traffic) else None
        reports = []
        for entry in item:
            if entry.tag.rsplit("}", 1)[-1] != "news_item":
                continue
            report = feed_fields(entry)
            try:
                url = canonical_article(feed_text(report, "news_item_url"))
            except ValueError:
                continue
            title = clean(feed_text(report, "news_item_title"))
            if not title or not url:
                continue
            reports.append(dict(url=url, title=title[:240],
                                description=clean(feed_text(report, "news_item_snippet")),
                                publisher=clean(feed_text(report, "news_item_source")) or urlsplit(url).hostname,
                                category="Other", first_seen=True, page_age=stamp(clock)))
        trends.append((keyword, label, stamp(started), volume, reports[:2]))
    return sorted(trends, key=lambda item: item[2], reverse=True)[:16]


def fetch_region(region, clock):
    req = Request(FEED + region, headers={"User-Agent": "PerceptionAtlas/0.1", "Accept": "application/rss+xml"})
    with urlopen(req, timeout=8) as response:
        return parse_trends(response.read(1_500_000), clock)


def collect_trends(path):
    regions = tuple(dict.fromkeys(
        region.strip().upper() for region in os.getenv("PPI_TREND_REGIONS", ",".join(REGIONS)).split(",")
        if re.fullmatch(r"[A-Z]{2}(?:-[A-Z0-9]{1,3})?", region.strip().upper())
    ))
    clock = now()
    bundles = []
    failures = []
    with ThreadPoolExecutor(max_workers=12) as pool:
        jobs = {region: pool.submit(fetch_region, region, clock) for region in regions}
        for region, future in jobs.items():
            try:
                bundles.append((region, future.result()))
            except (OSError, ValueError, ElementTree.ParseError) as exc:
                logging.info("Trends %s: %s", region, exc)
                failures.append(region)
    articles = {}
    with database(path) as db:
        db.execute("DELETE FROM regional_trends WHERE observed_at < ?", (stamp(clock - timedelta(days=7)),))
        for region, trends in bundles:
            for keyword, label, started, volume, reports in trends:
                db.execute("""
                    INSERT INTO regional_trends (region, keyword, label, started_at, observed_at, volume)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (region, keyword, started_at) DO UPDATE SET
                        label=excluded.label, observed_at=excluded.observed_at,
                        previous_volume=CASE WHEN excluded.volume IS NOT NULL AND volume IS NOT excluded.volume
                                             THEN volume ELSE previous_volume END,
                        previous_at=CASE WHEN excluded.volume IS NOT NULL AND volume IS NOT excluded.volume
                                         THEN observed_at ELSE previous_at END,
                        volume=COALESCE(excluded.volume, volume)
                """, (region, keyword, label, started, stamp(clock), volume))
                for report in reports:
                    url = report["url"]
                    articles.setdefault(url, report)
                    db.execute("INSERT OR IGNORE INTO trend_articles VALUES (?, ?, ?, ?)",
                               (region, keyword, started, url))
    headlines(path, articles.values())
    with database(path) as db:
        detail = f"{len(bundles)} regional feeds checked. {len(articles)} unique related reports."
        if failures:
            detail += " Unavailable regions: " + ", ".join(failures) + "."
        source_state(db, "Google Trends", "degraded" if bundles and failures else
                     "connected" if bundles else "error" if regions else "disabled", detail)

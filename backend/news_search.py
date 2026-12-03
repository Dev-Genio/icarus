import argparse
import json
import os
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from .news import canonical_article
from .sources import clean, request
from .store import now, stamp


def search_news(query, *, base_url=None, days=7, limit=20):
    """Return normalized SearXNG news results for a Python or agent caller."""
    endpoint = (base_url or os.environ.get("PPI_SEARXNG_URL", "")).rstrip("/")
    if not endpoint:
        raise ValueError("PPI_SEARXNG_URL must point to a SearXNG instance with JSON output enabled.")
    if not query.strip() or not 1 <= days <= 30 or not 1 <= limit <= 100:
        raise ValueError("Provide a query, a window of 1–30 days, and a limit of 1–100.")
    time_range = "day" if days == 1 else "week" if days <= 7 else "month"
    result = request(endpoint + "/search", {
        "q": query, "format": "json", "categories": "news", "time_range": time_range,
    }, timeout=15)
    clock = now()
    seen = set()
    articles = []
    for item in result.get("results", []):
        url = canonical_article(item.get("url", ""))
        title = clean(item.get("title"))
        if not url or url in seen or not title:
            continue
        date = None
        text = item.get("publishedDate") or item.get("pubdate") or ""
        if isinstance(text, str):
            try:
                date = datetime.fromisoformat(text)
            except ValueError:
                try:
                    date = parsedate_to_datetime(text)
                except (ValueError, TypeError, OverflowError):
                    pass
        if date is not None:
            date = date.astimezone(UTC) if date.tzinfo else date.replace(tzinfo=UTC)
            if not clock - timedelta(days=days) <= date <= clock + timedelta(minutes=5):
                continue
        seen.add(url)
        articles.append(dict(url=url, title=title[:240], description=clean(item.get("content"))[:700],
                             publisher=urlsplit(url).hostname, category="Other",
                             page_age=stamp(date) if date else None))
        if len(articles) >= limit:
            break
    return articles


def main():
    parser = argparse.ArgumentParser(description="Return SearXNG news results as JSON.")
    parser.add_argument("query")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    try:
        articles = search_news(args.query, days=args.days, limit=args.limit)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"News search failed: {exc}\n")
    print(json.dumps(articles, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

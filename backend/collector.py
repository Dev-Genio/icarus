import hashlib
import json
import logging
import os
import re
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from .decisions import Decisions, QwenDecisions
from .discussion_search import collect_discussions
from .news import (
    article_key, article_summary, canonical_article, geotag, is_country_location, location_mentioned,
    named_location, news_event_id, publisher_feeds, reaction_query,
)
from .model import DEFAULT_MODEL_URL, MODEL_SOURCE, Qwen
from .public_links import collect_public_links
from .sources import article_document, brave, clean, media_clip, published, reddit_posts, x_posts
from .store import database, now, save_event, save_reaction, source_state, stamp
from .topics import TOPICS, event_topic


def identify(prefix, value):
    return prefix + "-" + hashlib.sha256(value.encode()).hexdigest()[:16]


def state(path, source, status, detail=""):
    with database(path) as db:
        source_state(db, source, status, detail)


def feature_error(exc):
    if getattr(exc, "code", None):
        return f"Provider returned HTTP {exc.code}."
    return f"{type(exc).__name__}. See the collector log for the affected stage."


def record_failure(path, source, exc):
    detail = feature_error(exc)
    logging.warning("%s: %s", source, detail)
    state(path, source, "error", detail)


def confirm_publication(db, table, column, url, occurred_at):
    if db.execute("DELETE FROM trend_article_dates WHERE url = ?", (url,)).rowcount:
        db.execute(f"UPDATE {table} SET {column} = ? WHERE url = ?", (occurred_at, url))


def insert_headline(path, event, *, first_seen=False):
    with database(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if event["category"] != "Earthquakes":
            if db.execute("SELECT 1 FROM event_reports WHERE url = ?", (event["url"],)).fetchone():
                if not first_seen:
                    confirm_publication(db, "event_reports", "reported_at", event["url"], event["occurred_at"])
                return
        existing = db.execute("SELECT 1 FROM events WHERE id = ?", (event["id"],)).fetchone()
        if existing and first_seen:
            return
        save_event(db, event)
        if first_seen:
            db.execute("INSERT OR IGNORE INTO trend_article_dates VALUES (?)", (event["url"],))


def headline_candidates(path):
    for publisher, category, feed_url, future in publisher_feeds(path):
        name = f"{publisher} · {category if category != 'Other' else 'World'}"
        try:
            items, etag, modified = future.result()
        except Exception as exc:
            record_failure(path, name, exc)
            continue
        if items is None:
            state(path, name, "connected", "Feed checked. No changes.")
            continue
        yield from items
        with database(path) as db:
            if feed_url:
                db.execute("INSERT OR REPLACE INTO feed_validators VALUES (?, ?, ?)", (feed_url, etag, modified))
            source_state(db, name, "connected", f"{len(items)} recent entries.")
    if not os.environ.get("BRAVE_API_KEY"):
        return
    failures = 0
    for query, category in (("top headlines today", "Other"), ("politics news today", "Politics"),
                            ("financial markets news today", "Markets")):
        try:
            results = brave(query, news=True)
        except Exception as exc:
            failures += 1
            logging.warning("Brave News Search query failed: %s", feature_error(exc))
            continue
        for item in results[:3]:
            yield {**item, "category": category}
    state(path, "Brave News Search", "degraded" if failures else "connected",
          f"{failures} searches failed." if failures else "")


def headlines(path, items=None):
    with database(path) as db:
        prior_events = {}
        for row in db.execute("SELECT id,url FROM events WHERE id LIKE 'news-%' ORDER BY occurred_at,id"):
            if identity := article_key(row["url"]):
                prior_events.setdefault(identity, row["id"])
        prior_reports = {identity: row["url"] for row in db.execute("SELECT url FROM event_reports")
                         if (identity := article_key(row["url"]))}
    for item in headline_candidates(path) if items is None else items:
        url, title = canonical_article(item.get("url", "")), clean(item.get("title"))
        if not url or not title:
            continue
        identity = article_key(url)
        first_seen = item.get("first_seen", False)
        if identity in prior_reports:
            if not first_seen and item.get("page_age"):
                with database(path) as db:
                    confirm_publication(db, "event_reports", "reported_at", prior_reports[identity],
                                        published(item["page_age"]))
            continue
        key = prior_events.get(identity) or news_event_id(identity)
        description = article_summary(item.get("description"))
        explicit = geotag(title, description)
        resolved_place = explicit if explicit and not is_country_location(explicit["location"]) else (
            item.get("place") or explicit)
        place = dict(location=None, lat=None, lon=None) | (resolved_place or item.get("fallback_place") or {})
        with database(path) as db:
            existing = db.execute(
                "SELECT url, location, lat FROM events WHERE id = ?",
                (key,),
            ).fetchone()
            if existing is not None:
                if not first_seen and item.get("page_age"):
                    confirm_publication(db, "events", "occurred_at", existing["url"], published(item["page_age"]))
                upgrade = is_country_location(existing["location"]) and not is_country_location(place["location"])
                if place["lat"] is not None and (existing["lat"] is None or upgrade):
                    db.execute("""
                        UPDATE events SET location = :location, lat = :lat, lon = :lon WHERE id = :id
                        AND (lat IS NULL OR location IS :previous_location)
                    """, dict(id=key, previous_location=existing["location"], **place))
                continue
        insert_headline(path, dict(id=key, category=event_topic(title, item["category"]), url=url,
                                   publisher=item.get("publisher", urlsplit(url).hostname),
                                   occurred_at=published(item.get("page_age")), title=title,
                                   summary=description[:700], query=reaction_query(title) or title, **place),
                        first_seen=first_seen)
        prior_events.setdefault(identity, key)


def article_location(title, description, model_location):
    place = geotag(title, description)
    if place and not is_country_location(place["location"]):
        return place
    name, separator, country = (model_location or "").rpartition(",")
    if separator and location_mentioned(name, f"{title} {description}"):
        resolved = named_location(country, name)
        if resolved and not is_country_location(resolved["location"]):
            return resolved
    return place


def enrich_headlines(path, model):
    cutoff = stamp(now() - timedelta(days=7))
    with database(path) as db:
        rows = db.execute("""
            SELECT e.* FROM events e LEFT JOIN enriched g ON g.event_id = e.id
            WHERE e.id LIKE 'news-%' AND e.category != 'Earthquakes' AND e.occurred_at >= ? AND g.event_id IS NULL
            ORDER BY e.occurred_at DESC LIMIT 3
        """, (cutoff,)).fetchall()
    if not rows:
        return
    browser_enabled = os.environ.get("PPI_PLAYWRIGHT", "1") == "1"
    article_failures = 0
    model_failures = 0
    with ExitStack() as stack:
        browser = None
        if browser_enabled:
            try:
                from playwright.sync_api import sync_playwright
                browser = stack.enter_context(sync_playwright()).chromium.launch()
                stack.callback(browser.close)
            except Exception as exc:
                record_failure(path, "Playwright", exc)
        else:
            state(path, "Playwright", "disabled", "Using publisher and search descriptions.")
        for row in rows:
            event = dict(row)
            description = event["summary"]
            if browser:
                try:
                    paragraphs, links = article_document(browser, event["url"])
                    body = clean(" ".join(paragraphs))[:3500]
                    try:
                        collect_public_links(path, event, links, model)
                    except (OSError, ValueError, KeyError) as exc:
                        logging.info("Article discussion links for %s: %s", event["id"], feature_error(exc))
                    if body:
                        description += "\n" + body
                    else:
                        article_failures += 1
                except Exception:
                    article_failures += 1
            try:
                details = model.event(event["title"], description, event["category"])
                with database(path) as db:
                    db.execute("UPDATE events SET query = :query, summary = :summary WHERE id = :id",
                               details | {"id": event["id"]})
                    place = article_location(event["title"], description, details["location"])
                    unlocated = not event["location"]
                    upgrading = place and is_country_location(event["location"]) and not is_country_location(place["location"])
                    if place and (unlocated or upgrading):
                        db.execute("""
                            UPDATE events SET location=:location, lat=:lat, lon=:lon
                            WHERE id=:id AND location IS :previous_location
                        """, dict(id=event["id"], previous_location=event["location"], **place))
                    db.execute("INSERT OR IGNORE INTO enriched VALUES (?)", (event["id"],))
                state(path, MODEL_SOURCE, "connected", f"LM Studio · {model.model}")
            except Exception as exc:
                logging.warning("Qwen event extraction failed: %s", feature_error(exc))
                model_failures += 1
                break
    if browser:
        state(path, "Playwright", "degraded" if article_failures else "connected",
              f"{article_failures} article pages fell back to descriptions." if article_failures else "")
    if model_failures:
        state(path, MODEL_SOURCE, "degraded", "Headline enrichment failed. Publisher data is still available.")


def streams(path, model):
    configured = os.environ.get("PPI_STREAMS")
    if not configured or not model:
        state(path, "Live video", "unconfigured", "Set PPI_STREAMS and connect Qwen to analyze stream clips.")
        return
    settings = json.loads(Path(configured).read_text())
    seconds = max(8, min(60, int(os.environ.get("PPI_CLIP_SECONDS", "20"))))
    import whisper
    whisper_model = whisper.load_model(os.environ.get("PPI_WHISPER_MODEL", "base"))
    failures = 0
    for item in settings:
        try:
            transcript, frames = media_clip(item["url"], whisper_model, seconds)
            category = item.get("category", "Other")
            if category not in TOPICS:
                raise ValueError("Invalid stream category.")
            title = item["title"]
            evidence = "\n".join(filter(None, (item.get("context"), transcript)))
            details = model.event(title, evidence, category, frames)
            key = identify("stream", item["id"])
            with database(path) as db:
                save_event(db, dict(id=key, category=category, url=item.get("source_url"),
                                    publisher="Live video", occurred_at=stamp(now()), **details))
        except Exception as exc:
            failures += 1
            logging.warning("Stream clip failed: %s", feature_error(exc))
    state(path, "Live video", "degraded" if failures else "connected",
          f"{failures} clips could not be analyzed." if failures else "")


def social(path, model, platform, token, search):
    if not os.environ.get(token):
        state(path, platform, "unconfigured", "Optional authenticated API. See Public Reddit and X collection for public coverage.")
        return
    if not model:
        state(path, platform, "unconfigured", "Connect Qwen to classify reactions.")
        return
    cutoff = stamp(now() - timedelta(days=7))
    with database(path) as db:
        events = db.execute("SELECT * FROM events WHERE occurred_at >= ? ORDER BY occurred_at DESC LIMIT 10",
                            (cutoff,)).fetchall()
    failures = 0
    for event in events:
        try:
            with database(path) as db:
                examined = {row[0] for row in db.execute(
                    "SELECT source_id FROM examined WHERE platform = ? AND event_id = ?",
                    (platform.lower(), event["id"]))}
            candidates = {}
            for item in search(event["query"]):
                if item["source_id"] not in examined and item["posted_at"] >= cutoff:
                    candidates[item["source_id"]] = item
                if len(candidates) >= 25:
                    break
            posts = list(candidates.values())
            for offset in range(0, len(posts), 6):
                batch = posts[offset:offset + 6]
                results = model.reactions(event, batch)
                with database(path) as db:
                    for reaction in results:
                        save_reaction(db, reaction)
                    db.executemany("INSERT OR IGNORE INTO examined VALUES (?, ?, ?)",
                                   [(item["platform"], item["source_id"], event["id"]) for item in batch])
        except Exception as exc:
            failures += 1
            logging.warning("%s event %s failed: %s", platform, event["id"], feature_error(exc))
    state(path, platform, "degraded" if failures else "connected",
          f"{failures} event searches or classifications failed." if failures else "")


def collect_headlines(path):
    try:
        headlines(path)
    except Exception as exc:
        record_failure(path, "Headlines", exc)
    else:
        state(path, "Collector", "connected", "Last headline collection cycle finished.")


def analyze(path):
    model = None
    model_url = os.environ.get("PPI_MODEL_BASE_URL", DEFAULT_MODEL_URL)
    if model_url:
        try:
            model = Qwen(model_url)
            with database(path) as db:
                previous = db.execute("SELECT state FROM source_state WHERE source = ?", (MODEL_SOURCE,)).fetchone()
            if previous is None or previous["state"] != "connected":
                state(path, MODEL_SOURCE, "configured", f"LM Studio lists {model.model}.")
        except (OSError, ValueError, KeyError) as exc:
            logging.info("Qwen connection: %s", feature_error(exc))
            state(path, MODEL_SOURCE, "unconfigured", "Start the LM Studio server with Qwen loaded.")
    else:
        state(path, MODEL_SOURCE, "disabled", "Local model disabled in the collector environment.")
    openai_key = os.environ.get("OPENAI_API_KEY")
    discussion_model = Decisions(openai_key, path) if openai_key else (QwenDecisions(model) if model else None)
    if discussion_model:
        collect_discussions(path, discussion_model)
    if model:
        try:
            enrich_headlines(path, model)
        except Exception as exc:
            record_failure(path, MODEL_SOURCE, exc)
    try:
        streams(path, model)
    except Exception as exc:
        record_failure(path, "Live video", exc)
    social(path, model, "Reddit", "REDDIT_ACCESS_TOKEN", reddit_posts)
    social(path, model, "X", "X_BEARER_TOKEN", x_posts)


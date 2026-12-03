"""Hashtag mentions and related story terms for recent local reactions."""

import re
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from backend.keywords import article_keywords, key
from operator_console import APP, read_metrics

HASHTAG = re.compile(r"(?<![\w/])#([^\W][\w]{1,63})", re.UNICODE)
URL = re.compile(r"https?://\S+", re.IGNORECASE)
CACHE_LOCK = threading.Lock()
cache = None


def hashtags(text):
    return dict.fromkeys(match.group(1).casefold() for match in HASHTAG.finditer(URL.sub("", text)))


def read_rows():
    uri = (APP / "data/live.sqlite3").as_uri() + "?mode=ro"
    cutoff = (datetime.now(UTC) - timedelta(days=7)).isoformat(timespec="seconds")
    for mode in ("", "&immutable=1"):
        try:
            with sqlite3.connect(uri + mode, uri=True, timeout=.5) as db:
                db.row_factory = sqlite3.Row
                rows = db.execute("""
                    SELECT r.platform,r.source_id,r.event_id,r.url,r.posted_at,r.reaction,r.source_text,
                           r.emotion,e.title,e.summary
                    FROM reactions r JOIN events e ON e.id=r.event_id
                    WHERE r.posted_at>=? AND r.analysis_method!='excluded'
                    ORDER BY r.posted_at DESC
                """, (cutoff,)).fetchall()
                story_tags = defaultdict(list)
                for event, tag in db.execute("SELECT event_id,tag FROM event_story_tags"):
                    story_tags[event].append(tag)
                return rows, story_tags
        except sqlite3.Error as error:
            last_error = error
    raise last_error


def build_index(rows, tags):
    index = defaultdict(dict)
    labels = {}
    terms_by_event = {}
    for row in rows:
        identity = (row["platform"], row["source_id"])
        text = row["source_text"] or row["reaction"] or ""
        explicit = hashtags(text)
        event = row["event_id"]
        if event not in terms_by_event:
            headline_terms = article_keywords(row["title"], row["summary"], tags[event])
            terms_by_event[event] = [term for term in headline_terms if len(key(term)) >= 3][:4]
        terms = terms_by_event[event]
        emotion = row["emotion"] or "unrated"
        link = row["url"] or ""
        try:
            if urlsplit(link).scheme not in {"https", "http"}:
                link = ""
        except ValueError:
            link = ""
        sample = dict(platform=identity[0], at=row["posted_at"], url=link, emotion=emotion,
                      text=text[:480], title=row["title"], hashtags=list(explicit)[:12], keywords=[dict(id=key(term), label=term) for term in terms])
        for tag in explicit:
            index["hashtag", tag].setdefault(identity, sample)
        for term in terms:
            normalized = key(term)
            if normalized:
                labels.setdefault(normalized, term)
                index["keyword", normalized].setdefault(identity, sample)
    return index, labels


def cached_index():
    global cache
    with CACHE_LOCK:
        if cache is None or time.monotonic() - cache[0] > 30:
            cache = (time.monotonic(), *build_index(*read_rows()))
        return cache[1:]


def explore(kind, selected="", query=""):
    index, labels = cached_index()
    trend_rows = [row for row in read_metrics(datetime.now(UTC)) if row.get("kind") == "chrome_hashtags"]
    trending = {tag.casefold(): tag for tag in trend_rows[-1]["tags"]} if trend_rows else {}
    def describe(tag, samples):
        return dict(id=tag, label=("#" + trending.get(tag, tag)) if kind == "hashtag" else labels.get(tag, tag),
                    count=len(samples), trending=kind == "hashtag" and tag in trending)

    choices = {tag: values for (group, tag), values in index.items() if group == kind}
    if kind == "hashtag":
        for tag in trending:
            choices.setdefault(tag, {})
    query = query.casefold().lstrip("#").strip()
    visible = [(tag, rows) for tag, rows in choices.items() if not query or query in tag]
    visible.sort(key=lambda item: (not (kind == "hashtag" and item[0] in trending), -len(item[1]), item[0]))
    if selected not in choices or (query and query not in selected):
        selected = visible[0][0] if visible else ""
    rows = choices.get(selected, {})
    return dict(tags=[describe(tag, items) for tag, items in visible[:24]],
                selected=describe(selected, rows) if selected else None,
                emotions=Counter(row["emotion"] for row in rows.values()).most_common(),
                reactions=list(rows.values())[:20])

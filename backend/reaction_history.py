import logging
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from difflib import SequenceMatcher

from .news import INDIA_FEEDS
from .public_reactions import (
    BLUESKY_API, BLUESKY_PUBLISHERS, HN_API, INDIA_BLUESKY, INDIA_MASTODON, MASTODON_API,
    article_key, bluesky_links, bluesky_replies, collect_provider, discourse_sources,
    forum_replies, hn_replies, linked_events, lobsters_replies, mastodon_replies, OutboundLinks,
)
from .sources import published, request
from .store import database, now, stamp

FORUM_HISTORY = (
    ("lemmy", "https://lemmy.world/api/v3/", ("world", "politics", "news", "technology", "entertainment", "sports")),
    ("lemmy", "https://beehaw.org/api/v3/", ("technology", "news")),
    ("lemmy", "https://lemmy.ca/api/v3/", ("canada",)),
    ("lemmy", "https://lemmy.nz/api/v3/", ("newzealand",)),
    ("piefed", "https://piefed.social/api/alpha/", ("technology", "world", "news")),
)
TOKEN = re.compile(r"[^\W_]+")
COMMON = {"the", "a", "to", "in", "on", "of", "and", "for", "from", "as", "by", "says", "is", "with"}


def title_tokens(text):
    return tuple(word for word in TOKEN.findall((text or "").casefold()) if len(word) > 2 and word not in COMMON)


class EventIndex:
    def __init__(self, events):
        self.by_url = linked_events(events)
        self.tokens = {}
        self.by_word = defaultdict(list)
        for event in events:
            tokens = title_tokens(event["title"])
            self.tokens[event["id"]] = tokens
            for word in set(tokens):
                self.by_word[word].append(event)

    def match(self, url, title=None, date=None):
        if url:
            by_url = self.by_url.get(article_key(url))
            if by_url:
                return by_url
        words = title_tokens(title)
        if not url or not date or len(set(words)) < 5:
            return None
        clock = datetime.fromisoformat(published(date))
        shortlist = {}
        for word in set(words):
            for event in self.by_word.get(word, []):
                shortlist[event["id"]] = event
        best = None
        best_ratio = .88
        for event_id, event in shortlist.items():
            if abs(datetime.fromisoformat(event["occurred_at"]) - clock) > timedelta(hours=36):
                continue
            other = self.tokens[event_id]
            if len(set(other) & set(words)) < 5:
                continue
            ratio = SequenceMatcher(None, words, other, autojunk=False).ratio()
            if ratio > best_ratio:
                best, best_ratio = event, ratio
        return best


def fetch(url, params):
    try:
        return request(url, params, timeout=8)
    except (OSError, ValueError) as exc:
        logging.warning("Historical source %s failed: %s", url, exc)
        return None


def hn_history(index, cutoff, query=None):
    seen = set()
    since = cutoff
    while since < now():
        until = min(now(), since + timedelta(days=1))
        params = {"tags": "story", "hitsPerPage": 100,
                  "numericFilters": f"created_at_i>={int(since.timestamp())},created_at_i<{int(until.timestamp())},num_comments>0"}
        if query:
            params["query"] = query
        for page in range(2):
            response = fetch(HN_API + "search", {**params, "page": page})
            if not response:
                break
            for post in response.get("hits", []):
                root_id = post["objectID"]
                if root_id in seen:
                    continue
                event = index.match(post.get("url"), post.get("title"), post.get("created_at_i"))
                if event:
                    seen.add(root_id)
                    yield event, post
            if page + 1 >= response.get("nbPages", 1):
                break
        since += timedelta(days=1)


def bluesky_history(index, cutoff, actors=BLUESKY_PUBLISHERS):
    seen = set()
    for actor in actors:
        params = {"actor": actor, "limit": 100, "filter": "posts_no_replies"}
        for _ in range(16):
            data = fetch(BLUESKY_API + "getAuthorFeed", params)
            if not data:
                break
            oldest = now()
            for entry in data.get("feed", []):
                if entry.get("reason"):
                    continue
                post = entry["post"]
                record = post.get("record", {})
                date = record.get("createdAt")
                oldest = min(oldest, datetime.fromisoformat(published(date)))
                if not (post.get("replyCount") or post.get("quoteCount")) or post["uri"] in seen:
                    continue
                event = next((match for url, title in bluesky_links(post)
                              if (match := index.match(url, title, date))), None)
                if event:
                    seen.add(post["uri"])
                    yield event, post
            if not data.get("cursor") or oldest < cutoff:
                break
            params["cursor"] = data["cursor"]


def forum_history(index, platform):
    seen = set()
    for service, api, communities in FORUM_HISTORY:
        if service != platform:
            continue
        for community in communities:
            for page in range(1, 4):
                payload = fetch(api + "post/list", {"community_name": community, "sort": "TopWeek",
                                                  "page": page, "limit": 50})
                if not payload or not payload.get("posts"):
                    break
                for entry in payload["posts"]:
                    post = entry["post"]
                    key = api, post["id"]
                    if key in seen or not entry.get("counts", {}).get("comments"):
                        continue
                    event = index.match(post.get("url"), post.get("name") or post.get("title"),
                                        post.get("published") or post.get("created_at"))
                    if event:
                        seen.add(key)
                        yield event, (platform, api, post["id"])


def lobsters_history(index, cutoff):
    seen = set()
    for page in range(1, 8):
        items = fetch("https://lobste.rs/newest.json", {"page": page})
        if not items:
            break
        new_items = [post for post in items if post["short_id"] not in seen]
        if not new_items:
            break
        for post in new_items:
            seen.add(post["short_id"])
            if post.get("comment_count"):
                event = index.match(post.get("url"), post.get("title"), post.get("created_at"))
                if event:
                    yield event, post
        if datetime.fromisoformat(published(new_items[-1].get("created_at"))) < cutoff:
            break


def mastodon_history(index, tags=("news", "politics", "ukraine", "technology", "ai", "economy")):
    seen = set()
    for tag in tags:
        params = {"limit": 40}
        for _ in range(3):
            posts = fetch(MASTODON_API + f"timelines/tag/{tag}", params)
            if not posts:
                break
            for post in posts:
                if not post.get("replies_count") or post["id"] in seen or post.get("reblog"):
                    continue
                card = post.get("card") or {}
                event = index.match(card.get("url"), card.get("title"), post.get("created_at"))
                if not event:
                    parser = OutboundLinks()
                    parser.feed(post.get("content", ""))
                    event = next((event for url in parser.urls if (event := index.match(url))), None)
                if event:
                    seen.add(post["id"])
                    yield event, post
            params["max_id"] = posts[-1]["id"]


def backfill_reactions(path, cutoff, *, india=False):
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

    with database(path) as db:
        query = "SELECT * FROM events WHERE occurred_at >= ? AND url IS NOT NULL"
        params = [stamp(cutoff)]
        if india:
            publishers = sorted({feed[0] for feed in INDIA_FEEDS})
            slots = ", ".join("?" for _ in publishers)
            query += f" AND (publisher IN ({slots}) OR location = 'India' OR location LIKE '%, India')"
            params.extend(publishers)
        events = {row["id"]: dict(row) for row in db.execute(query, params)}
        for row in db.execute("SELECT event_id, url FROM event_reports WHERE reported_at >= ?", (stamp(cutoff),)):
            if row["event_id"] in events:
                events[row["event_id"]].setdefault("additional_links", []).append(row["url"])
    index = EventIndex(list(events.values()))
    analyzer = SentimentIntensityAnalyzer()
    india_sources = (
        *((f"Bluesky · {actor} history", lambda _, actor=actor: bluesky_history(index, cutoff, (actor,)),
           bluesky_replies) for actor in INDIA_BLUESKY),
        ("Mastodon · India history", lambda _: mastodon_history(index, INDIA_MASTODON), mastodon_replies),
    )
    sources = (
        ("Bluesky history", lambda _: bluesky_history(index, cutoff), bluesky_replies),
        ("Hacker News history", lambda _: hn_history(index, cutoff), lambda story: hn_replies(story, depth=2)),
        ("Lemmy history", lambda _: forum_history(index, "lemmy"), forum_replies),
        ("PieFed history", lambda _: forum_history(index, "piefed"), forum_replies),
        ("Lobsters history", lambda _: lobsters_history(index, cutoff), lobsters_replies),
        ("Mastodon history", lambda _: mastodon_history(index), mastodon_replies),
        *((name + " history", lambda _, find=find: find(events.values()), replies)
          for name, find, replies in discourse_sources()),
        *india_sources,
    )
    if india:
        sources = (
            *india_sources,
            *((name + " history", lambda _, find=find: find(events.values()), replies)
              for name, find, replies in discourse_sources() if name == "Discourse · TradingQ&A"),
            ("Hacker News · India history", lambda _: hn_history(index, cutoff, "India"),
             lambda story: hn_replies(story, depth=2)),
            ("Lemmy · India history", lambda _: forum_history(index, "lemmy"), forum_replies),
        )
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        jobs = [pool.submit(collect_provider, path, (), analyzer, stamp(cutoff),
                            stamp(now() + timedelta(minutes=5)), source) for source in sources]
        for source, job in zip(sources, jobs):
            job.result()
            with database(path) as db:
                row = db.execute("SELECT detail FROM source_state WHERE source = ?", (source[0],)).fetchone()
            if row:
                print(source[0], row["detail"], flush=True)

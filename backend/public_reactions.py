import logging
import re
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from xml.etree import ElementTree
from urllib.parse import quote, urlsplit

from .sources import clean, open_response, published, request
from .store import Person, Sentiment, database, now, save_reaction, source_state, stamp

BLUESKY_API = "https://public.api.bsky.app/xrpc/app.bsky.feed."
HN_API = "https://hn.algolia.com/api/v1/"
MASTODON_API = "https://mastodon.social/api/v1/"
BLUESKY_PUBLISHERS = ("theguardian.com", "lemonde.fr")
INDIA_BLUESKY = ("indianexpress.com", "thehindu.com", "ndtv.com", "scroll.in", "thewire.in")
INDIA_MASTODON = ("india", "indianpolitics", "cricket", "bollywood")
FORUMS = (
    ("lemmy", "https://lemmy.world", "v3", ("world", "politics")),
    ("lemmy", "https://beehaw.org", "v3", ("technology",)),
    ("lemmy", "https://lemmy.ca", "v3", ("canada",)),
    ("lemmy", "https://lemmy.nz", "v3", ("newzealand",)),
    ("piefed", "https://piefed.social", "alpha", ("technology", "world")),
)
DISCOURSE_FORUMS = {
    "TradingQ&A": "https://tradingqna.com",
    "Privacy Guides": "https://discuss.privacyguides.net",
    "Ubuntu": "https://discourse.ubuntu.com",
    "Mozilla": "https://discourse.mozilla.org",
    "OpenStreetMap": "https://community.openstreetmap.org",
}
REAL_PLATFORMS = {"reddit", "x", "bluesky", "hacker_news", "lemmy", "piefed", "mastodon", "lobsters", "bogleheads", "discourse"}
ROLES = {
    Person.JOURNALIST: r"journalist|reporter|correspondent",
    Person.OFFICIAL: r"mayor|city councill?or|elected official",
    Person.PROFESSIONAL: r"engineer|developer|physician|nurse|teacher|industry professional",
    Person.RESEARCHER: r"researcher|scientist|academic",
    Person.AFFECTED: r"nearby resident|local resident|resident of\b|affected resident|affected worker",
}


def article_key(url):
    parts = urlsplit(url or "")
    host = (parts.hostname or "").removeprefix("www.")
    if host == "bbc.com":
        host = "bbc.co.uk"
    return host, parts.path.rstrip("/")


def candidate(platform, source_id, url, text, timestamp, discussion_context=None, *, author_name=None, parent_text=None):
    body = re.sub(r"https?://\S+", "", text or "")
    body = " ".join(body.split())
    if not timestamp or len(re.findall(r"[a-zA-Z]+", body)) < 3:
        return None
    return dict(platform=platform, source_id=source_id, url=url, text=body, posted_at=published(timestamp),
                discussion_context=clean(discussion_context)[:600] or None,
                author_name=clean(author_name)[:100] or None if isinstance(author_name, str) else None,
                parent_text=clean(parent_text)[:600] or None)


def classify(analyzer, event, post):
    score = analyzer.polarity_scores(post["text"])["compound"]
    sentiment = Sentiment.POSITIVE if score >= .05 else Sentiment.NEGATIVE if score <= -.05 else Sentiment.NEUTRAL
    role = next((kind for kind, roles in ROLES.items() if re.search(
        rf"\b(?:as|i am|i['’]m)\s+an?\s+(?:{roles})\b", post["text"], re.IGNORECASE)), Person.UNKNOWN)
    body = post["text"]
    excerpt = body if len(body) <= 280 else body[:277].rstrip() + "…"
    return dict(platform=post["platform"], source_id=post["source_id"], event_id=event["id"],
                person_category=role.value, sentiment=sentiment.value, reaction=excerpt,
                url=post["url"], posted_at=post["posted_at"], analysis_method="vader",
                source_text=body[:1800], discussion_context=post.get("discussion_context"),
                author_name=post.get("author_name"), parent_text=post.get("parent_text"))


def bluesky_links(post):
    embed = post.get("embed", {}).get("external", {})
    if embed.get("uri"):
        yield embed["uri"], embed.get("title")
    for facet in post.get("record", {}).get("facets", []):
        for feature in facet.get("features", []):
            if feature.get("uri"):
                yield feature["uri"], None


def bluesky_threads(events, actors=BLUESKY_PUBLISHERS, pages=3, max_matches=None):
    by_link = linked_events(events)
    seen = set()
    for actor in actors:
        params = {"actor": actor, "limit": 75, "filter": "posts_no_replies"}
        matches = 0
        for _ in range(pages):
            response = request(BLUESKY_API + "getAuthorFeed", params, timeout=5)
            for entry in response.get("feed", []):
                if entry.get("reason"):
                    continue
                post = entry["post"]
                uri = post["uri"]
                if uri in seen or not (post.get("replyCount") or post.get("quoteCount")):
                    continue
                event = next((match for link, _ in bluesky_links(post) if (match := by_link.get(article_key(link)))), None)
                if event:
                    seen.add(uri)
                    yield event, post
                    matches += 1
                    if max_matches is not None and matches >= max_matches:
                        return
            cursor = response.get("cursor")
            if not cursor:
                break
            params["cursor"] = cursor


def bluesky_replies(root):
    uri = root["uri"]
    root_did = root.get("author", {}).get("did")
    posts = []
    if root.get("replyCount"):
        thread = request(BLUESKY_API + "getPostThread", {"uri": uri, "depth": 1, "parentHeight": 0}, timeout=5)
        posts.extend(r["post"] for r in thread.get("thread", {}).get("replies", []) if "post" in r)
    if root.get("quoteCount"):
        quotes = request(BLUESKY_API + "getQuotes", {"uri": uri, "limit": 30}, timeout=5)
        posts.extend(quotes.get("posts", []))
    for post in posts:
        author = post.get("author", {}).get("did")
        record = post.get("record", {})
        langs = record.get("langs") or []
        post_id = post.get("uri", "").rsplit("/", 1)[-1]
        if not author or author == root_did or not post_id or (langs and "en" not in langs):
            continue
        url = f"https://bsky.app/profile/{quote(author, safe=':')}/post/{quote(post_id, safe='')}"
        row = candidate("bluesky", post["uri"], url, record.get("text"), record.get("createdAt"),
                        root.get("record", {}).get("text"), author_name=post["author"].get("handle"),
                        parent_text=root.get("record", {}).get("text"))
        if row and (langs or re.search(r"\b(?:the|this|that|is|and|you|are|of|we|i)\b", row["text"], re.I)):
            yield row


def hn_threads(events):
    by_link = linked_events(events)
    since = int((now() - timedelta(days=2)).timestamp())
    data = request(HN_API + "search_by_date", {
        "tags": "story", "numericFilters": f"created_at_i>{since},num_comments>0",
        "hitsPerPage": 100,
    }, timeout=3)
    matches = 0
    for story in data.get("hits", []):
        event = by_link.get(article_key(story.get("url")))
        if event and story.get("num_comments"):
            yield event, story
            matches += 1
            if matches == 2:
                break


def hn_replies(story, depth=1):
    thread = request(HN_API + "items/" + quote(str(story["objectID"]), safe=""), timeout=3)
    def comments(children, remaining, parent):
        for comment in children:
            if comment.get("text") and comment.get("author"):
                source_id = str(comment["id"])
                row = candidate("hacker_news", source_id, f"https://news.ycombinator.com/item?id={source_id}",
                                clean(comment["text"]), comment.get("created_at_i") or comment.get("created_at"), parent,
                                author_name=comment["author"], parent_text=parent)
                if row:
                    yield row
            if remaining > 1:
                yield from comments(comment.get("children", []), remaining - 1, comment.get("text") or parent)

    yield from comments(thread.get("children", []), depth, thread.get("title") or story.get("title"))


class OutboundLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.urls.append(href)


def linked_events(events):
    by_link = {article_key(event["url"]): event for event in events}
    for event in events:
        for link in event.get("additional_links", []):
            by_link.setdefault(article_key(link), event)
    return by_link


def forum_threads(events, platform, only_host=None):
    by_link = linked_events(events)
    seen = set()
    for service, host, version, communities in FORUMS:
        if service != platform or (only_host and host != only_host):
            continue
        api = f"{host}/api/{version}/"
        for community in communities:
            response = request(api + "post/list", {"community_name": community, "sort": "Hot", "limit": 35}, timeout=5)
            for entry in response.get("posts", []):
                post = entry["post"]
                post_id = post["id"]
                key = host, post_id
                event = by_link.get(article_key(post.get("url")))
                if event and key not in seen and entry.get("counts", {}).get("comments"):
                    seen.add(key)
                    yield event, (platform, api, post_id)


def forum_replies(thread):
    platform, api, post_id = thread
    data = request(api + "comment/list", {"post_id": post_id, "limit": 35}, timeout=5)
    for entry in data.get("comments", []):
        comment = entry["comment"]
        uri = comment.get("ap_id") or comment.get("activitypub_id")
        if not uri or comment.get("removed") or comment.get("deleted"):
            continue
        row = candidate(platform, uri, uri, clean(comment.get("content") or comment.get("body")),
                        comment.get("published") or comment.get("created_at"), (entry.get("post") or {}).get("name"),
                        author_name=(entry.get("creator") or {}).get("name"))
        if row:
            yield row


def mastodon_threads(events, tags=("politics", "ukraine", "tech", "economy")):
    by_link = linked_events(events)
    seen = set()
    for tag in tags:
        for post in request(MASTODON_API + f"timelines/tag/{tag}", {"limit": 20}, timeout=5):
            if not post.get("replies_count") or post["id"] in seen or post.get("reblog"):
                continue
            parser = OutboundLinks()
            parser.feed(post.get("content", ""))
            links = [(post.get("card") or {}).get("url"), *parser.urls]
            event = next((match for link in links if (match := by_link.get(article_key(link)))), None)
            if event:
                seen.add(post["id"])
                yield event, post


def mastodon_replies(root):
    thread = request(MASTODON_API + f"statuses/{root['id']}/context", timeout=5)
    for post in thread.get("descendants", []):
        if post.get("in_reply_to_id") != root["id"] or post.get("visibility") != "public":
            continue
        if post.get("language") not in {None, "en"} or not post.get("uri"):
            continue
        row = candidate("mastodon", post["uri"], post.get("url") or post["uri"],
                        clean(post.get("content")), post.get("created_at"), root.get("content"),
                        author_name=(post.get("account") or {}).get("acct"), parent_text=root.get("content"))
        if row:
            yield row


def lobsters_threads(events):
    by_link = linked_events(events)
    for story in request("https://lobste.rs/newest.json", timeout=5):
        event = by_link.get(article_key(story.get("url")))
        if event and story.get("comment_count"):
            yield event, story


def lobsters_replies(story):
    thread = request(f"https://lobste.rs/s/{quote(story['short_id'], safe='')}.json", timeout=5)
    for post in thread.get("comments", []):
        if post.get("is_deleted") or post.get("is_moderated"):
            continue
        url = post.get("url") or post.get("short_id_url")
        if not url:
            continue
        row = candidate("lobsters", post["short_id"], url,
                        clean(post.get("comment_plain") or post.get("comment")), post.get("created_at"),
                        author_name=post.get("commenting_user") or post.get("username"))
        if row:
            yield row


def bogleheads_threads(events):
    by_link = linked_events(events)
    with open_response("https://www.bogleheads.org/forum/feed",
                       headers={"User-Agent": "PerceptionAtlas/0.1", "Accept": "application/atom+xml"}, timeout=5) as response:
        root = ElementTree.fromstring(response.read(400_000))
    ns = "{http://www.w3.org/2005/Atom}"
    for entry in root.findall(f"{ns}entry"):
        content = entry.findtext(f"{ns}content", "")
        parser = OutboundLinks()
        parser.feed(content)
        event = next((match for link in parser.urls if (match := by_link.get(article_key(link)))), None)
        anchor = entry.find(f"{ns}link")
        if event and anchor is not None and anchor.get("href"):
            url = anchor.get("href")
            row = candidate("bogleheads", entry.findtext(f"{ns}id") or url, url, clean(content),
                            entry.findtext(f"{ns}published") or entry.findtext(f"{ns}updated"),
                            author_name=entry.findtext(f"{ns}author/{ns}name"))
            if row:
                yield event, [row]


def discourse_posts(events, host):
    by_link = linked_events(events)
    with open_response(host + "/posts.rss", headers={"Accept": "application/rss+xml", "User-Agent": "PerceptionAtlas/0.1"}, timeout=5) as response:
        feed = ElementTree.fromstring(response.read(750_000))
    channel = feed.find("channel")
    if channel is None:
        raise ValueError("Expected a public Discourse RSS feed.")
    for item in channel.findall("item"):
        url = item.findtext("link", "")
        if not url.startswith(host + "/t/"):
            continue
        body = item.findtext("description", "")
        parser = OutboundLinks()
        parser.feed(body)
        matches = {event["id"]: event for href in parser.urls
                   if (event := by_link.get(article_key(href)))}
        # A post linking multiple unrelated events does not have an unambiguous target.
        if len(matches) != 1:
            continue
        try:
            date = parsedate_to_datetime(item.findtext("pubDate", ""))
        except (ValueError, TypeError, OverflowError):
            continue
        date = date.astimezone(UTC) if date.tzinfo else date.replace(tzinfo=UTC)
        post = candidate("discourse", url, url, clean(body), stamp(date), item.findtext("title"),
                         author_name=item.findtext("{http://purl.org/dc/elements/1.1/}creator"))
        if post:
            yield next(iter(matches.values())), [post]


def discourse_sources():
    return tuple((f"Discourse · {name}", lambda events, host=host: discourse_posts(events, host), iter)
                 for name, host in DISCOURSE_FORUMS.items())


def collect_provider(path, events, analyzer, cutoff, upper, source):
    name, find, replies = source
    threads = count = failed = 0
    cached = {}
    if name == "Bluesky":
        with database(path) as db:
            cached = {row["uri"]: (row["reply_count"], row["quote_count"]) for row in db.execute(
                "SELECT uri,reply_count,quote_count FROM bluesky_thread_checks WHERE checked_at>=?",
                (stamp(now() - timedelta(minutes=10)),))}
    def fetch(event, thread):
        return {post["source_id"]: classify(analyzer, event, post) for post in replies(thread)
                if cutoff <= post["posted_at"] <= upper}

    def save(task, activity):
        nonlocal count, failed
        try:
            rows = task.result()
            if rows or activity:
                with database(path) as db:
                    before = db.total_changes
                    for row in rows.values():
                        save_reaction(db, row)
                    count += db.total_changes - before
                    if activity:
                        db.execute("INSERT OR REPLACE INTO bluesky_thread_checks VALUES (?, ?, ?, ?)",
                                   (*activity, stamp(now())))
        except (OSError, ValueError, KeyError) as exc:
            failed += 1
            logging.warning("%s discussion failed: %s", name, type(exc).__name__)

    slots = 4 if name == "Bluesky" else 1
    with ThreadPoolExecutor(max_workers=slots) as pool:
        pending = deque()
        try:
            for event, thread in find(events):
                threads += 1
                activity = None
                if name == "Bluesky" and isinstance(thread, dict) and thread.get("uri"):
                    activity = (thread["uri"], thread.get("replyCount") or 0, thread.get("quoteCount") or 0)
                    if cached.get(activity[0]) == activity[1:]:
                        continue
                pending.append((pool.submit(fetch, event, thread), activity))
                if len(pending) >= slots:
                    save(*pending.popleft())
        except (OSError, ValueError, KeyError, ElementTree.ParseError) as exc:
            failed += 1
            logging.warning("%s discovery failed: %s", name, type(exc).__name__)
        for task, activity in pending:
            save(task, activity)
    with database(path) as db:
        detail = f"{count} new public reactions across {threads} article matches."
        if failed:
            detail += f" {failed} requests failed."
        source_state(db, name, "degraded" if failed else "connected", detail)


def collect_public_reactions(path):
    sources = (
        ("Bluesky", bluesky_threads, bluesky_replies),
        ("Hacker News", hn_threads, hn_replies),
        ("Lemmy / Beehaw", lambda events: (item for host in ("https://lemmy.world", "https://beehaw.org")
                                          for item in forum_threads(events, "lemmy", host)), forum_replies),
        *((f"Lemmy · {urlsplit(host).hostname}", lambda events, host=host: forum_threads(events, "lemmy", host),
           forum_replies) for service, host, _, _ in FORUMS if service == "lemmy"
          and host not in {"https://lemmy.world", "https://beehaw.org"}),
        ("PieFed", lambda events: forum_threads(events, "piefed"), forum_replies),
        ("Mastodon", mastodon_threads, mastodon_replies),
        ("Lobsters", lobsters_threads, lobsters_replies),
        ("Bogleheads", bogleheads_threads, iter),
        *discourse_sources(),
        *((f"Bluesky · {actor}", lambda events, actor=actor: bluesky_threads(events, (actor,), pages=1, max_matches=6),
           bluesky_replies) for actor in INDIA_BLUESKY),
        *((f"Mastodon · #{tag}", lambda events, tag=tag: mastodon_threads(events, (tag,)), mastodon_replies)
          for tag in INDIA_MASTODON),
    )
    try:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
    except ImportError:
        with database(path) as db:
            for name, *_ in sources:
                source_state(db, name, "unconfigured", "Install vaderSentiment for local tone scoring.")
        return

    analyzer = SentimentIntensityAnalyzer()
    clock = now()
    cutoff = stamp(clock - timedelta(days=7))
    upper = stamp(clock + timedelta(minutes=5))
    with database(path) as db:
        events = [dict(row) for row in db.execute("""
            SELECT * FROM events WHERE url IS NOT NULL AND occurred_at >= ?
            ORDER BY occurred_at DESC
        """, (cutoff,))]
        by_id = {event["id"]: event for event in events}
        for report in db.execute("SELECT event_id,url FROM event_reports WHERE reported_at >= ?", (cutoff,)):
            if report["event_id"] in by_id:
                by_id[report["event_id"]].setdefault("additional_links", []).append(report["url"])
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        tasks = [pool.submit(collect_provider, path, events, analyzer, cutoff, upper, source) for source in sources]
        for task in tasks:
            task.result()

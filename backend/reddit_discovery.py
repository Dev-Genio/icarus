"""Find public Reddit permalinks for the existing Reddit and relevance checks."""

import json
import os
import re
import subprocess
from datetime import timedelta
from functools import lru_cache
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

from .public_links import post_link
from .sources import open_response

INDEX = "https://arctic-shift.photon-reddit.com/api"
REDDIT = "https://www.reddit.com"
COMMUNITIES = (
    (r"\bnba\b|\blakers\b|\bpelicans\b", ("nba",)),
    (r"\bcricket\b|\bt20\b|\bt20i\b|\bashes\b|\binnings\b", ("Cricket", "CricketAus")),
    (r"\bvar\b|\bhandball\b|\bpremier league\b|\bsoccer\b|\buefa\b|\bcoppa italia\b", ("soccer",)),
    (r"\bopenai\b|\bapple\b|\bgoogle\b|\bai model\b|\bchipmaker\b", ("technology",)),
)
GENERIC = set("breaking latest live update updates report reports admits over after today watch highlights test fifth first match thread against official announces".split())


def title_terms(title):
    words = re.findall(r"[^\W\d_]+", title.casefold(), re.UNICODE)
    return tuple(dict.fromkeys(word for word in words if len(word) >= 5 and word not in GENERIC))


def index_rows(endpoint, parameters):
    url = f"{INDEX}{endpoint}?{urlencode(parameters)}"
    try:
        response = subprocess.run(
            ["/usr/bin/curl", "-q", "--silent", "--fail", "--max-time", "4",
             "--max-filesize", "262144", url],
            check=True, capture_output=True, timeout=5,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise OSError("Public Reddit index request failed") from error
    result = json.loads(response.stdout)
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise ValueError("Reddit index returned no listing")
    return result["data"]


def feed_threads(url, terms):
    with open_response(url, timeout=4) as response:
        root = ElementTree.fromstring(response.read(512 * 1024))
    for item in root.findall("./channel/item") + root.findall("{*}entry"):
        title = item.findtext("{*}title", "")
        if not set(title_terms(title)).intersection(terms):
            continue
        for link in item.findall("{*}link"):
            parsed = post_link(link.get("href") or link.text or "")
            if parsed and parsed[0] == "reddit":
                yield parsed[2]
                break


def thread_searches(event, cutoff, clock):
    title = event["title"]
    terms = title_terms(title)
    communities = next((names for pattern, names in COMMUNITIES if re.search(pattern, title, re.I)),
                       ("worldnews", "news"))
    date_range = {
        "after": int(max(cutoff, clock - timedelta(days=3)).timestamp()),
        "before": int(clock.timestamp()),
        "fields": "id,subreddit,title",
        "limit": 5,
    }
    url = event.get("url") or ""
    if url.startswith(("https://", "http://")):
        yield "reddit_article_index", lambda: index_threads({**date_range, "url": url.split("?")[0].split("#")[0], "url_exact": "true"})
    if not terms:
        return
    for subreddit in communities:
        yield "reddit_community_index", lambda name=subreddit: community_threads(name, date_range["after"], terms)
        yield "reddit_rss", lambda name=subreddit: list(feed_threads(f"{REDDIT}/r/{name}/.rss", terms))
    for url in os.environ.get("ICARUS_REDDIT_RSS_FEEDS", "").replace(",", " ").split()[:4]:
        if urlsplit(url).scheme == "https":
            yield "reddit_rss", lambda feed=url: list(feed_threads(feed, terms))


def thread_url(row):
    if not isinstance(row, dict) or not row.get("id") or not row.get("subreddit"):
        return None
    url = f"{REDDIT}/r/{row['subreddit']}/comments/{row['id']}/"
    return url if post_link(url) else None


def index_threads(parameters):
    return [url for row in index_rows("/posts/search", parameters) if (url := thread_url(row))]


@lru_cache(maxsize=16)
def community_listing(subreddit, after):
    return index_rows("/posts/search", {
        "subreddit": subreddit, "after": after, "fields": "id,subreddit,title", "limit": 60,
    })


def community_threads(subreddit, after, terms):
    candidates = []
    for row in community_listing(subreddit, after):
        if not (url := thread_url(row)):
            continue
        title = row.get("title") or ""
        overlap = set(title_terms(title)).intersection(terms)
        if overlap:
            discussion = len(overlap) >= 2 and bool(re.search(r"\b(?:match|game) thread\b", title, re.I))
            candidates.append((len(overlap), discussion, sum(map(len, overlap)), url))
    candidates.sort(key=lambda item: item[:3], reverse=True)
    return [url for _, _, _, url in candidates[:4]]

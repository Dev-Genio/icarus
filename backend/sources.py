import base64
import html
import ipaddress
import json
import os
import re
import socket
import subprocess
import tempfile
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .store import now, stamp


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def reddit_cooldown(app=None):
    app = app or Path(os.environ.get("ICARUS_APP_DIR", Path(__file__).resolve().parents[1]))
    return app / "data/chrome-rate-limit-pause"


def cooldown_deadline(path):
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return 0


def note_reddit_rate_limit(path, retry_after):
    clock = now().timestamp()
    deadline = int(clock) + 300
    if retry_after:
        try:
            retry = clock + int(retry_after) if retry_after.isdecimal() else parsedate_to_datetime(retry_after).timestamp()
            deadline = max(deadline, int(retry))
        except (OverflowError, TypeError, ValueError):
            pass
    deadline = max(deadline, cooldown_deadline(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        file.write(str(deadline))
    os.replace(file.name, path)


def open_response(url, params=None, headers=None, payload=None, timeout=25):
    if params:
        url += "?" + urlencode(params)
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        headers["Content-Type"] = "application/json"
    host = urlsplit(url).hostname or ""
    cooldown = reddit_cooldown() if host in {"reddit.com", "redd.it"} or host.endswith((".reddit.com", ".redd.it")) else None
    if cooldown is not None and cooldown_deadline(cooldown) > now().timestamp():
        raise URLError("Reddit rate-limit cooldown is active.")
    try:
        return build_opener(NoRedirect()).open(Request(url, data=body, headers=headers), timeout=timeout)
    except HTTPError as error:
        if cooldown is not None and error.code == 429:
            note_reddit_rate_limit(cooldown, error.headers.get("Retry-After"))
        raise


def request(url, params=None, headers=None, payload=None, timeout=25):
    with open_response(url, params, headers, payload, timeout) as response:
        return json.load(response)


def published(value):
    try:
        date = datetime.fromtimestamp(value, UTC) if isinstance(value, (float, int)) else datetime.fromisoformat(value)
        return stamp(date.astimezone(UTC) if date.tzinfo else date.replace(tzinfo=UTC))
    except (TypeError, ValueError, OverflowError):
        return stamp(now())


def clean(value):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", value or "")).split())


def brave(query, news=False):
    endpoint = "news" if news else "web"
    result = request(f"https://api.search.brave.com/res/v1/{endpoint}/search",
                     {"q": query, "freshness": "pd" if news else "pw", "count": 6},
                     {"X-Subscription-Token": os.environ["BRAVE_API_KEY"]})
    return result.get("results", []) if news else result.get("web", {}).get("results", [])


def public_url(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"https", "http"} or parts.username is not None or not parts.hostname
                or parts.port not in {None, 80, 443}):
            return False
        addresses = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
        return bool(addresses) and all(ipaddress.ip_address(row[4][0]).is_global for row in addresses)
    except (OSError, ValueError):
        return False


def article_document(browser, url):
    if not public_url(url):
        return [], []
    context = browser.new_context(java_script_enabled=False, service_workers="block", accept_downloads=False)
    try:
        def read_document(route):
            if route.request.resource_type != "document" or not public_url(route.request.url):
                route.abort()
                return
            response = route.fetch(max_redirects=0, timeout=6500)
            try:
                if response.ok:
                    route.fulfill(response=response)
                else:
                    route.fulfill(status=502, body="Article unavailable")
            finally:
                response.dispose()

        context.route("**/*", read_document)
        page = context.new_page()
        response = page.goto(url, wait_until="domcontentloaded", timeout=8500)
        if response is None or not response.ok:
            return [], []
        paragraphs = page.locator("article p, main p").all_text_contents()[:35]
        links = page.locator("article a[href], main a[href]").evaluate_all(
            "(anchors) => anchors.map(anchor => anchor.href)")
        return paragraphs, links
    finally:
        context.close()


def reddit_posts(query):
    user_agent = os.environ.get("REDDIT_USER_AGENT", "desktop:ppi-local:v0.1")
    headers = {"Authorization": "Bearer " + os.environ["REDDIT_ACCESS_TOKEN"], "User-Agent": user_agent}
    matches = request("https://oauth.reddit.com/search",
                      {"q": query, "sort": "relevance", "t": "week", "limit": 3, "raw_json": 1}, headers)
    threads = {row["data"]["id"] for row in matches["data"]["children"]}
    if os.environ.get("BRAVE_API_KEY"):
        try:
            for result in brave(f"{query} site:reddit.com"):
                link = urlsplit(result["url"])
                if link.hostname in {"reddit.com", "www.reddit.com", "old.reddit.com"}:
                    match = re.search(r"/comments/([a-z0-9]+)(?:/|$)", link.path)
                    if match and len(threads) < 5:
                        threads.add(match[1])
        except (OSError, ValueError, KeyError):
            pass  # Reddit search can still supply candidates.

    def comments(children, parent):
        for row in children:
            if row.get("kind") != "t1":
                continue
            entry = row["data"]
            body = entry.get("body", "").strip()
            if body and body not in {"[removed]", "[deleted]"}:
                yield dict(source_id=entry["id"], text=body, url="https://www.reddit.com" + entry["permalink"],
                           posted_at=published(entry.get("created_utc")), platform="reddit",
                           discussion_context=clean(parent)[:600], author_name=entry.get("author"), parent_text=clean(parent)[:600])
            replies = entry.get("replies")
            if isinstance(replies, dict):
                yield from comments(replies["data"]["children"], body or parent)

    for thread in sorted(threads):
        payload = request(f"https://oauth.reddit.com/comments/{quote(thread, safe='')}",
                          {"sort": "new", "limit": 20, "depth": 2, "raw_json": 1}, headers)
        root = payload[0]["data"]["children"][0]["data"]
        yield from comments(payload[1]["data"]["children"], root.get("title", ""))


def x_posts(query, since=None):
    headers = {"Authorization": "Bearer " + os.environ["X_BEARER_TOKEN"]}
    params = {"query": f"({query}) -is:retweet", "max_results": 25, "tweet.fields": "created_at",
              "expansions": "author_id", "user.fields": "username,name,verified_type"}
    if since:
        params["since_id"] = since
    result = request("https://api.x.com/2/tweets/search/recent", params, headers)
    authors = {author["id"]: author for author in result.get("includes", {}).get("users", [])}
    for item in result.get("data", []):
        author = authors.get(item.get("author_id"), {})
        username = author.get("username")
        account = username or "i/web"
        yield dict(source_id=item["id"], text=item["text"], url=f"https://x.com/{account}/status/{item['id']}",
                   posted_at=published(item.get("created_at")), platform="x",
                   author_name=author.get("name") or username, author_verified_type=author.get("verified_type"))


def capture(stream, directory, seconds):
    if not public_url(stream):
        raise ValueError("Stream must be an operator-configured public HTTP(S) media URL.")
    file = str(Path(directory) / "clip.mp4")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "http,https,tcp,tls,crypto",
                    "-rw_timeout", "12000000", "-i", stream, "-t", str(seconds), "-map", "0:v:0?",
                    "-map", "0:a:0?", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", file],
                   timeout=seconds + 35, check=True, capture_output=True)
    return file


def media_clip(stream, model, seconds):
    with tempfile.TemporaryDirectory(prefix="ppi-media-") as directory:
        file = capture(stream, directory, seconds)
        extract = ["ffmpeg", "-nostdin", "-v", "error", "-i", file]
        audio = str(Path(directory) / "audio.wav")
        result = subprocess.run(extract + ["-vn", "-ac", "1", "-ar", "16000", audio],
                                timeout=20, capture_output=True)
        transcript = model.transcribe(audio, fp16=False)["text"].strip() if result.returncode == 0 else ""
        subprocess.run(extract + ["-vf", f"fps=4/{seconds},scale=480:-2", "-frames:v", "4",
                                  str(Path(directory) / "frame-%02d.jpg")], timeout=25, capture_output=True)
        frames = ["data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()
                  for path in sorted(Path(directory).glob("frame-*.jpg"))]
        if not transcript and not frames:
            raise ValueError("The media clip had no usable transcript or frames.")
        return transcript, frames

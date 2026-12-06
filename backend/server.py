import argparse
import gzip
import hmac
import json
import logging
import os
import re
import signal
import tempfile
import threading
from datetime import datetime, timedelta
from functools import partial
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg

from . import stats
from .analytics import CONSENT_COOKIE, MAX_BODY, VISITOR_COOKIE, count_browser, initialize_lifetime, record, traffic_summary
from .demo import seed
from .hosted_analytics import open_hosted_analytics
from .keywords import REGIONS, key as keyword_key
from .launch_alerts import save_signup, signup_email
from .hashtag_topics import hashtag_topics
from .news import named_location
from .neon_store import PublicationUnavailable, open_public_data, publish, publish_loop
from .polling import poll_loop, run_once
from .public_reactions import REAL_PLATFORMS
from .feed import rss_feed
from .seo import agent_guide, event_indexable, page_html, public_origin, robots, sitemap
from .topics import TOPICS
from .translation import LANGUAGES, add_display_titles, translate_titles
from .simulation import PLATFORM as SIMULATED_PLATFORM, simulate_snapshot, simulated_reactions
from .store import Person, database, event_reactions, initialize, now, snapshot, stamp, story_id, trend_reaction_summary
from .resurfacing import renewed_stories
from .story_list import PAGE_SIZES, story_page

ROOT = Path(__file__).resolve().parent.parent


EVENT_ROUTE = re.compile(r"/events/([a-z0-9-]{1,80})/?")
TREND_PLACES = {
    "HK": {"location": "Hong Kong", "lat": 22.3193, "lon": 114.1694},
    "SG": {"location": "Singapore", "lat": 1.3521, "lon": 103.8198},
}
PUBLIC_API_PATHS = {"/api/dashboard", "/api/stories", "/api/title-translations", "/api/hashtags", "/api/renewed-discussion"}
PUBLIC_DOCUMENT_PATHS = {"/", "/robots.txt", "/llms.txt", "/feed.xml", "/sitemap.xml"}


def public_api_path(path):
    return path in PUBLIC_API_PATHS or re.fullmatch(r"/api/events/[a-z0-9-]{1,80}/reactions", path) is not None



def collector_health(last_write):
    if not last_write:
        return {"state": "disconnected", "last_write": None}
    age = now() - datetime.fromisoformat(last_write)
    if age > timedelta(hours=2):
        state = "disconnected"
    elif age > timedelta(minutes=5):
        state = "degraded"
    else:
        state = "connected"
    return {"state": state, "last_write": last_write}


def handler_for(path, mode, allow_simulation=False, neon_url=None):
    hosted = path is None
    stats_password = os.environ.get("ICARUS_STATS_PASSWORD", "")
    signup_reader_url = os.environ.get("ICARUS_SIGNUPS_DATABASE_URL") if hosted else None
    if not 32 <= len(stats_password) <= 256:
        stats_password = ""
    require_detailed = mode == "live" and (bool(os.environ.get("OPENAI_API_KEY"))
                                           or os.environ.get("ICARUS_DETAILED_REACTIONS") == "1")
    configured_origin = public_origin(os.environ.get("PPI_PUBLIC_URL"))
    if hosted and not configured_origin and os.environ.get("VERCEL_ENV") == "production":
        configured_origin = public_origin("https://" + os.environ.get("VERCEL_PROJECT_PRODUCTION_URL", ""))
    indexing = mode == "live" and configured_origin is not None

    def analytics_db(local_path, *, read=False):
        return open_hosted_analytics(neon_url, read=read) if hosted else database(local_path)

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(ROOT / "frontend" / "dist"), **kwargs)

        def respond(self, data, status=HTTPStatus.OK):
            body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if hosted and self.command in {"GET", "HEAD"} and public_api_path(self.request_url()[0].path):
                self.send_header("Access-Control-Allow-Origin", "*")
            if getattr(self, "data_source", None):
                self.send_header("X-Icarus-Data-Source", self.data_source)
            if len(body) >= 16_384:
                self.send_header("Vary", "Accept-Encoding")
                for encoding in self.headers.get("Accept-Encoding", "").lower().split(","):
                    coding, _, weight = encoding.partition(";")
                    if coding.strip() == "gzip" and not re.fullmatch(r"\s*q\s*=\s*0(?:\.0*)?\s*", weight):
                        body = gzip.compress(body, compresslevel=1)
                        self.send_header("Content-Encoding", "gzip")
                        break
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if hosted and self.command in {"GET", "HEAD"} and status == HTTPStatus.OK and getattr(self, "data_source", None) == "neon":
                self.send_header("Vercel-CDN-Cache-Control", "max-age=10, stale-while-revalidate=20")
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def document(self, body, media_type, status, head_only, *, private=False, public_feed=False):
            self.send_response(status)
            self.send_header("Content-Type", f"{media_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if private:
                self.private_stats_headers()
            else:
                self.send_header("Cache-Control", "no-cache")
                if hosted and self.request_url()[0].path in PUBLIC_DOCUMENT_PATHS:
                    self.send_header("Access-Control-Allow-Origin", "*")
                if public_feed and hosted and status == HTTPStatus.OK:
                    self.send_header("Vercel-CDN-Cache-Control", "max-age=60, stale-while-revalidate=120")
            self.end_headers()
            if not head_only:
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def private_stats_headers(self):
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self'; "
                             "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")

        def stats_view(self, route, query, head_only=False):
            signups = route == stats.SIGNUPS_PATH
            status = HTTPStatus.OK
            content = stats.login_page(signups=signups)
            if not stats_password:
                status = HTTPStatus.SERVICE_UNAVAILABLE
                content = stats.login_page(unavailable=True)
            elif session := stats.session_hash(stats_password, self.headers.get("Cookie", "")):
                with analytics_db(path, read=True) as db:
                    row = db.execute("SELECT 1 FROM stats_sessions WHERE token_hash=? AND expires_at>?",
                                     (session, stamp(now()))).fetchone()
                    if row and not head_only:
                        if signups:
                            requested = query.get("page", ["1"])[0]
                            page = int(requested) if re.fullmatch(r"[1-9][0-9]{0,6}", requested) else 1
                            if hosted:
                                if not signup_reader_url:
                                    raise PublicationUnavailable("Missing signup reader connection.")
                                with open_hosted_analytics(signup_reader_url, read=True) as signups_db:
                                    content = stats.signup_list(signups_db, page)
                            else:
                                db.execute("BEGIN")
                                content = stats.signup_list(db, page)
                        else:
                            interval = query.get("days", ["7"])[0]
                            content = stats.dashboard(db, int(interval) if interval in stats.PERIODS else 7)
            self.document(content.encode(), "text/html", status, head_only, private=True)

        def stats_post(self, endpoint):
            if not stats_password:
                self.document(stats.login_page(unavailable=True).encode(), "text/html", HTTPStatus.SERVICE_UNAVAILABLE,
                              False, private=True)
                return
            if not self.same_origin():
                self.document(b"Forbidden", "text/plain", HTTPStatus.FORBIDDEN, False, private=True)
                return
            token = ""
            destination = "/stats"
            if endpoint == "/stats/login":
                signups = False
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1024 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                        raise ValueError("Invalid login form.")
                    if not hosted:
                        self.connection.settimeout(5)
                    form = parse_qs(self.rfile.read(length).decode(), max_num_fields=2)
                    supplied = form.get("password", [""])[0]
                    signups = form.get("view") == ["signups"]
                except (ValueError, OSError):
                    supplied = ""
                if not hmac.compare_digest(supplied.encode(), stats_password.encode()):
                    self.document(stats.login_page(error=True, signups=signups).encode(), "text/html", HTTPStatus.UNAUTHORIZED,
                                  False, private=True)
                    return
                with analytics_db(path) as db:
                    token = stats.create_session(db, stats_password)
                if signups:
                    destination = stats.SIGNUPS_PATH
            elif session := stats.session_hash(stats_password, self.headers.get("Cookie", "")):
                with analytics_db(path) as db:
                    db.execute("DELETE FROM stats_sessions WHERE token_hash=?", (session,))
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", destination)
            self.send_header("Set-Cookie", stats.cookie_header(token, secure=hosted))
            self.send_header("Content-Length", "0")
            self.private_stats_headers()
            self.end_headers()

        def same_origin(self):
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                return False
            origin = self.headers.get("Origin")
            try:
                origin_url = urlsplit(origin) if origin else None
                return origin_url is None or (
                    origin_url.scheme in {"https", "http"} and
                    origin_url.netloc.lower() == self.headers.get("Host", "").lower())
            except ValueError:
                return False

        def launch_signup(self):
            if not self.same_origin():
                self.respond({"error": "Invalid signup origin."}, HTTPStatus.FORBIDDEN)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Invalid signup body.")
                if not hosted:
                    self.connection.settimeout(5)
                email = signup_email(json.loads(self.rfile.read(length)))
            except (ValueError, OSError):
                email = None
            if not email:
                self.respond({"error": "Enter a valid email address."}, HTTPStatus.BAD_REQUEST)
                return
            try:
                with analytics_db(path) as db:
                    save_signup(db, email)
            except (psycopg.Error, OSError) as error:
                logging.warning("Launch signup unavailable (%s).", type(error).__name__)
                self.respond({"error": "Signups are temporarily unavailable."}, HTTPStatus.SERVICE_UNAVAILABLE)
                return
            self.respond({"ok": True})

        def public_document(self, path_info, query, head_only=False):
            origin = configured_origin
            if not origin:
                origin = (public_origin("https://" + self.headers.get("Host", "")) if hosted
                          else f"http://127.0.0.1:{self.server.server_port}")
            if path_info == "/robots.txt":
                self.document(robots(origin, indexing), "text/plain", HTTPStatus.OK, head_only)
                return True
            if path_info == "/llms.txt":
                self.document(agent_guide(origin), "text/plain", HTTPStatus.OK, head_only)
                return True
            if path_info == "/feed.xml":
                page = query.get("page", ["1"])[0]
                if not re.fullmatch(r"[1-9][0-9]{0,6}", page):
                    self.document(b"Invalid feed page.\n", "text/plain", HTTPStatus.BAD_REQUEST, head_only)
                    return True
                with open_public_data(path, neon_url) as db:
                    db.execute("BEGIN")
                    body = rss_feed(db, origin, int(page), mode == "live")
                self.document(body, "application/rss+xml", HTTPStatus.OK, head_only, public_feed=True)
                return True
            if path_info == "/sitemap.xml":
                with open_public_data(path, neon_url) as db:
                    body = sitemap(db, origin, mode == "live")
                self.document(body, "application/xml", HTTPStatus.OK, head_only)
                return True
            redirect = {"/privacy/": "/privacy", "/index.html": "/"}.get(path_info)
            event = None
            indexable = indexing
            status = HTTPStatus.OK
            if route := EVENT_ROUTE.fullmatch(path_info):
                with open_public_data(path, neon_url) as db:
                    canonical = story_id(db, route[1])
                    event = db.execute("SELECT title,summary FROM events WHERE id=?", (canonical,)).fetchone()
                    indexable = bool(event) and indexing and event_indexable(db, canonical)
                if not event:
                    status = HTTPStatus.NOT_FOUND
                elif path_info != f"/events/{canonical}":
                    redirect = f"/events/{canonical}"
            elif not redirect and path_info not in {"/", "/privacy"}:
                return False
            if redirect:
                self.send_response(HTTPStatus.PERMANENT_REDIRECT)
                self.send_header("Location", redirect)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return True
            try:
                template = (Path(self.directory) / "index.html").read_text(encoding="utf-8")
            except FileNotFoundError:
                if not hosted:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return True
                template = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
                template = template.replace('/src/main.jsx', '/assets/icarus.js').replace(
                    '</head>', '<link rel="stylesheet" href="/assets/icarus.css">\n</head>', 1)
            canonical_origin = origin if status == HTTPStatus.OK else None
            body = page_html(template, canonical_origin, path_info, event=event, indexable=indexable)
            self.document(body, "text/html", status, head_only)
            return True

        def request_url(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if hosted and url.path in {"/api/index", "/api/index.py"} and "__icarus_route" in query:
                url = url._replace(path=query.pop("__icarus_route")[0])
            return url, query

        def do_HEAD(self):
            url, query = self.request_url()
            if public_api_path(url.path):
                self.do_GET()
                return
            try:
                if url.path.rstrip("/") in {"/stats", stats.SIGNUPS_PATH}:
                    self.stats_view(url.path.rstrip("/"), query, head_only=True)
                elif not self.public_document(url.path, query, head_only=True):
                    super().do_HEAD()
            except (psycopg.Error, PublicationUnavailable):
                self.document(b"Service unavailable", "text/plain", HTTPStatus.SERVICE_UNAVAILABLE, True, private=True)

        def do_GET(self):
            try:
                self.get()
            except (psycopg.Error, PublicationUnavailable) as error:
                logging.warning("Published data query failed (%s).", type(error).__name__)
                self.respond({"error": "The published data is temporarily unavailable."}, HTTPStatus.SERVICE_UNAVAILABLE)

        def get(self):
            url, query = self.request_url()
            if url.path.rstrip("/") in {"/stats", stats.SIGNUPS_PATH}:
                try:
                    self.stats_view(url.path.rstrip("/"), query)
                except (psycopg.Error, PublicationUnavailable):
                    self.document(stats.login_page(unavailable=True).encode(), "text/html", HTTPStatus.SERVICE_UNAVAILABLE,
                                  False, private=True)
                return
            if self.public_document(url.path, query):
                return
            if not url.path.startswith("/api/"):
                static_root = Path(self.directory).resolve()
                target = (static_root / unquote(url.path).lstrip("/")).resolve()
                if url.path != "/" and (not target.is_file() or static_root not in target.parents):
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                super().do_GET()
                return
            if url.path == "/api/title-translations":
                language = query.get("lang", ["en"])[0]
                ids = query.get("id", [])
                reports = query.get("reports", ["0"])[0] == "1"
                if (language not in LANGUAGES or not 1 <= len(ids) <= (1 if reports else 8)
                        or any(not re.fullmatch(r"[a-z0-9-]{1,80}", event_id) for event_id in ids)):
                    self.respond({"error": "Invalid headline translation request."}, HTTPStatus.BAD_REQUEST)
                    return
                with open_public_data(path, neon_url) as db:
                    self.data_source = "neon" if getattr(db, "postgres", False) else "sqlite"
                    self.respond(translate_titles(db, language, ids, reports))
                return
            self.read_dashboard(url, query)

        def read_dashboard(self, url, query):
            hours = query.get("hours", ["24"])[0]
            platform = query.get("platform", [None])[0]
            person = query.get("person", [None])[0]
            reaction_mode = query.get("reactions", ["real"])[0]
            selected_id = query.get("event", [None])[0]
            search = query.get("q", [""])[0].strip()
            region = query.get("region", ["IN"])[0]
            trend_region = query.get("trend_region", [region])[0]
            trend = query.get("trend", [""])[0]
            topic = query.get("topic", [""])[0]
            tag = query.get("tag", [""])[0].strip()
            coverage = query.get("coverage", ["all"])[0]
            simulate = allow_simulation and reaction_mode == "simulated"
            allowed_platforms = {None, *REAL_PLATFORMS}
            if simulate:
                allowed_platforms.add(SIMULATED_PLATFORM)
            if reaction_mode not in ({"real", "simulated"} if allow_simulation else {"real"}):
                self.respond({"error": "Invalid reaction mode."}, HTTPStatus.BAD_REQUEST)
                return
            if hours not in {"6", "24", "72", "168"} or coverage not in {"all", "reacted"} or platform not in allowed_platforms or (
                    person is not None and person not in {p.value for p in Person}):
                self.respond({"error": "Invalid filter."}, HTTPStatus.BAD_REQUEST)
                return
            with open_public_data(path, None if simulate else neon_url) as db:
                self.data_source = "neon" if getattr(db, "postgres", False) else "sqlite"
                if url.path == "/api/renewed-discussion":
                    self.respond({"stories": renewed_stories(db, now())})
                    return
                if url.path == "/api/hashtags":
                    text = query.get("q", [""])[0].strip().lstrip("#").casefold()
                    selected = query.get("tag", [""])[0].strip().lstrip("#").casefold()
                    hashtag_region = query.get("tag_region", [""])[0].strip()
                    if max(len(text), len(selected), len(hashtag_region)) > 64:
                        self.respond({"error": "Hashtags are limited to 64 characters."}, HTTPStatus.BAD_REQUEST)
                        return
                    if topic and topic not in TOPICS:
                        self.respond({"error": "Invalid topic."}, HTTPStatus.BAD_REQUEST)
                        return
                    self.respond(hashtag_topics(db, int(hours), text, selected, hashtag_region, topic,
                                               auto_select=query.get("autoselect", ["1"])[0] != "0",
                                               require_detailed=require_detailed))
                    return
                if url.path in {"/api/dashboard", "/api/stories"}:
                    if max(len(search), len(trend), len(tag)) > 160 or any(
                            not re.fullmatch(r"[A-Z]{2}(?:-[A-Z0-9]{1,3})?", code) for code in (region, trend_region)):
                        self.respond({"error": "Invalid region or search longer than 160 characters."}, HTTPStatus.BAD_REQUEST)
                        return
                    if topic and topic not in TOPICS:
                        self.respond({"error": "Invalid topic."}, HTTPStatus.BAD_REQUEST)
                        return
                    is_story_list = url.path == "/api/stories"
                    paginate = None
                    if is_story_list:
                        page = query.get("page", ["1"])[0]
                        page_size = query.get("page_size", ["10"])[0]
                        country = query.get("country", ["known"])[0]
                        story_reactions = query.get("story_reactions", ["with"])[0]
                        if (not re.fullmatch(r"[1-9][0-9]{0,6}", page) or not re.fullmatch(r"[0-9]{2}", page_size)
                                or int(page_size) not in PAGE_SIZES or len(country) > 100
                                or story_reactions not in {"all", "with", "without"}):
                            self.respond({"error": "Invalid story list filters or page."}, HTTPStatus.BAD_REQUEST)
                            return
                        paginate = partial(story_page, topic=topic, country=country, reactions=story_reactions,
                                           page=int(page), page_size=int(page_size))
                    scoped_ids = query.get("story_ids", [None])[0]
                    story_ids = None if scoped_ids is None else list(dict.fromkeys(scoped_ids.split(",")))
                    if story_ids is not None and (len(story_ids) > 120 or
                            any(not re.fullmatch(r"[a-z0-9-]{1,80}", item) for item in story_ids)):
                        self.respond({"error": "Invalid story scope."}, HTTPStatus.BAD_REQUEST)
                        return
                    data = snapshot(db, mode, int(hours) + int(simulate),
                                    SIMULATED_PLATFORM if simulate else platform, person,
                                    None if is_story_list else selected_id, search, region,
                                    keyword_key(trend), topic, require_detailed=require_detailed, tag=tag,
                                    reacted_only=not is_story_list and coverage == "reacted" and not simulate,
                                    trend_hours=int(hours), paginate=None if simulate else paginate, story_ids=story_ids,
                                    trend_region=trend_region)
                    if simulate:
                        data = simulate_snapshot(data, int(hours), platform, person,
                                                 None if is_story_list else selected_id,
                                                 include_archived=bool(search or trend))
                    if paginate and simulate:
                        data = paginate(data["events"])
                    language = query.get("lang", [""])[0]
                    if language in LANGUAGES:
                        add_display_titles(db, language, data["events"])
                    if paginate:
                        self.respond(data)
                        return
                    with analytics_db(path, read=True) as local:
                        visitors = traffic_summary(local)
                    data.update(simulation_available=allow_simulation, reaction_mode=reaction_mode, topics=TOPICS,
                                trend_regions=REGIONS | {row["region"]: REGIONS.get(row["region"], row["region"])
                                                         for row in db.execute("SELECT DISTINCT region FROM regional_trends")},
                                visitors=visitors)
                    trend_locations = {}
                    for item in data["regional_trends"]:
                        code = item["region"]
                        if code not in trend_locations:
                            label = data["trend_regions"].get(code, code)
                            country_label = data["trend_regions"].get(code.split("-")[0], "")
                            trend_locations[code] = (TREND_PLACES.get(code)
                                                     or named_location("Turkey" if code == "TR" else country_label, label))
                        item.update(trend_locations[code])
                    if region in trend_locations:
                        data["trend_location"] = trend_locations[region]
                    if trend and not simulate:
                        data["trend_reactions"] = trend_reaction_summary(
                            db, [event["id"] for event in data["events"] if not topic or topic in event["topics"]],
                            int(hours), platform, person,
                            require_detailed=require_detailed)
                    publication = db.as_of if getattr(db, "postgres", False) else None
                    if publication:
                        data["as_of"] = publication
                    if mode == "live" and not simulate:
                        data["collector"] = collector_health(publication)
                    self.respond(data)
                elif url.path.startswith("/api/events/") and url.path.endswith("/reactions"):
                    event_id = unquote(url.path[len("/api/events/"):-len("/reactions")])
                    event = db.execute("SELECT id, title, occurred_at FROM events WHERE id = ?", (event_id,)).fetchone()
                    if event is None:
                        self.respond({"error": "Event not found."}, HTTPStatus.NOT_FOUND)
                        return
                    limit = query.get("limit", ["20"])[0]
                    if limit not in {"20", "60", "200"}:
                        self.respond({"error": "Invalid reaction limit."}, HTTPStatus.BAD_REQUEST)
                        return
                    if simulate:
                        reactions = simulated_reactions(event, int(hours), platform, person, int(limit))
                    else:
                        reactions = event_reactions(db, event_id, int(hours), platform, person, int(limit),
                                                    require_detailed=require_detailed)
                    self.respond({"reactions": reactions})
                else:
                    self.respond({"error": "Endpoint not found."}, HTTPStatus.NOT_FOUND)

        def do_POST(self):
            url, _ = self.request_url()
            endpoint = url.path
            if endpoint == "/api/launch-alerts":
                self.launch_signup()
                return
            if endpoint in {"/stats/login", "/stats/logout"}:
                try:
                    self.stats_post(endpoint)
                except psycopg.Error:
                    self.document(stats.login_page(unavailable=True).encode(), "text/html", HTTPStatus.SERVICE_UNAVAILABLE,
                                  False, private=True)
                return
            if endpoint not in {"/api/analytics", "/api/analytics/visitor"}:
                self.respond({"error": "Endpoint not found."}, HTTPStatus.NOT_FOUND)
                return
            count_only = endpoint == "/api/analytics/visitor"
            try:
                cookies = SimpleCookie(self.headers.get("Cookie", ""))
                consent = cookies.get(CONSENT_COOKIE)
                visitor = cookies.get(VISITOR_COOKIE)
                if (not self.same_origin() or not consent
                        or consent.value != ("essential" if count_only else "analytics") or not visitor):
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if count_only and length == 0:
                    accepted = count_browser(path, visitor.value, open_db=analytics_db)
                else:
                    if not 0 < length <= MAX_BODY or self.headers.get_content_type() != "application/json":
                        raise ValueError("Invalid analytics body.")
                    if not hosted:
                        self.connection.settimeout(5)
                    payload = json.loads(self.rfile.read(length))
                    if count_only and not isinstance(payload, dict):
                        raise ValueError("Invalid browser preferences.")
                    accepted = (count_browser(path, visitor.value, payload, open_db=analytics_db) if count_only
                                else record(path, visitor.value, payload, open_db=analytics_db))
            except psycopg.Error as error:
                logging.warning("Hosted analytics unavailable (%s).", type(error).__name__)
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
                return
            except (CookieError, ValueError, OSError):
                accepted = False
            if not accepted:
                self.respond({"error": "Invalid analytics event."}, HTTPStatus.BAD_REQUEST)
                return
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Serve the Icarus dashboard.")
    mode_options = parser.add_mutually_exclusive_group()
    mode_options.add_argument("--live", action="store_true", help="Collect live sources (default).")
    mode_options.add_argument("--demo", action="store_true", help="Serve fictional sample data without any source connections.")
    parser.add_argument("--simulate-reactions", action="store_true", help="Enable switching to generated examples alongside real reactions.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument("--interval", default=600, type=int, help="Minimum seconds between headline polls.")
    parser.add_argument("--poll-ttl", default=20, type=int, help="Maximum seconds per live events/reactions poll.")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--collect-once", action="store_true", help="Collect once without serving.")
    operation.add_argument("--publish-neon", action="store_true", help="Publish existing data to Neon and exit.")
    operation.add_argument("--read-only", action="store_true", help="Serve without collectors or publishing.")
    parser.add_argument("--db", type=Path, help="Live SQLite path.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.demo and (args.collect_once or args.publish_neon or args.simulate_reactions):
        parser.error("--collect-once, --publish-neon and --simulate-reactions require live mode.")
    if args.interval < 1 or args.poll_ttl < 1:
        parser.error("--interval and --poll-ttl must be positive seconds.")
    mode = "demo" if args.demo else "live"
    if mode == "demo":
        with tempfile.TemporaryDirectory(prefix="ppi-demo-") as directory:
            run(args, mode, Path(directory) / "sample.sqlite3")
    else:
        run(args, mode, args.db or ROOT / "data" / "live.sqlite3")


def run(args, mode, path):
    initialize(path)
    initialize_lifetime(path)
    neon_url = os.environ.get("DATABASE_URL") if mode == "live" else None
    if args.publish_neon or args.collect_once:
        if args.collect_once:
            run_once(path, args.poll_ttl)
        if neon_url:
            try:
                counts = publish(path, neon_url)
            except psycopg.Error as error:
                raise SystemExit(f"Neon publication failed ({type(error).__name__}, {error.sqlstate}).") from None
            if counts is None and args.publish_neon:
                raise SystemExit("No publication made. Check that local stories exist and no other writer is publishing.")
            if counts is not None:
                print(f"Published {counts['events']} events and {counts['reactions']} reactions to Neon.")
        elif args.publish_neon:
            raise SystemExit("Set DATABASE_URL to publish to Neon.")
        return
    if mode == "demo":
        with database(path) as db:
            seed(db)
    stop = threading.Event()
    workers = []

    with ThreadingHTTPServer((args.host, args.port), handler_for(path, mode, args.simulate_reactions, neon_url)) as http:
        if mode == "live" and not args.read_only:
            jobs = [(("headlines",), args.interval, args.poll_ttl)]
            jobs.append((("reactions",), 10, args.poll_ttl))
            jobs.append((("trends",), 600, 100))
            jobs.append((("analysis",), 45, 300))
            jobs.append((("topics",), 10, 180))
            jobs.append((("locations",), 20, 120))
            jobs.append((("sentiment",), 10, 120))
            jobs.append((("social",), 60, 150))
            jobs.append((("stories",), 60, 120))
            jobs.append((("translations",), 600, 180))
            for tasks, interval, ttl in jobs:
                worker = threading.Thread(target=poll_loop, args=(path, tasks, interval, ttl, stop))
                worker.start()
                workers.append(worker)
            if neon_url:
                worker = threading.Thread(target=publish_loop, args=(path, neon_url, stop))
                worker.start()
                workers.append(worker)
        label = "live headlines, public reactions, simulation available" if args.simulate_reactions else mode
        print(f"Icarus running at http://{args.host}:{args.port} ({label})", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            for worker in workers:
                worker.join()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    main()

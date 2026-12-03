import gzip
import hashlib
import html
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from .sources import clean, request
from .store import database, now, stamp
from .topics import BIGG_BOSS

INDIA_NATIONAL_FEEDS = (
    ("Indian Express", "Other", "https://indianexpress.com/section/india/feed/"),
    ("Indian Express · Political Pulse", "Politics", "https://indianexpress.com/section/political-pulse/feed/"),
    ("The Hindu", "Other", "https://www.thehindu.com/news/national/feeder/default.rss"),
    ("Hindustan Times", "Other", "https://www.hindustantimes.com/feeds/rss/india-news/rssfeed.xml"),
    ("NDTV India", "Other", "https://feeds.feedburner.com/ndtvnews-india-news"),
    ("India Today", "Other", "https://www.indiatoday.in/rss/1206578"),
    ("News18 India", "Other", "https://www.news18.com/commonfeeds/v1/eng/rss/india.xml"),
    ("Amar Ujala", "Other", "https://www.amarujala.com/rss/india-news.xml"),
)
INDIA_LOCAL_FEEDS = (
    *(("Indian Express · " + city, "Other", f"https://indianexpress.com/section/cities/{section}/feed/")
      for city, section in (("Delhi", "delhi"), ("Mumbai", "mumbai"), ("Kolkata", "kolkata"),
                            ("Bengaluru", "bangalore"), ("Chennai", "chennai"), ("Chandigarh", "chandigarh"))),
    *(("The Hindu · " + state, "Other", f"https://www.thehindu.com/news/national/{section}/feeder/default.rss")
      for state, section in (("Tamil Nadu", "tamil-nadu"), ("Kerala", "kerala"), ("Telangana", "telangana"))),
    ("EastMojo", "Other", "https://eastmojo.com/feed/"),
    ("Northeast Now", "Other", "https://nenow.in/feed/"),
    ("Hub News", "Other", "https://hubnetwork.in/feed/"),
    ("Mongabay India", "Climate", "https://india.mongabay.com/feed/"),
    ("MediaNama", "Technology", "https://www.medianama.com/feed/"),
)
INDIA_LANGUAGE_FEEDS = (
    ("Oneindia Tamil", "Other", "https://tamil.oneindia.com/rss/tamil-news-fb.xml"),
    ("Oneindia Malayalam", "Other", "https://malayalam.oneindia.com/rss/malayalam-news-fb.xml"),
)
INDIA_TV_FEEDS = (
    ("JustShowBiz", "Pop Culture", "https://www.justshowbiz.net/feed/"),
    ("Indian Express · Television", "Pop Culture", "https://indianexpress.com/section/entertainment/television/feed/"),
    ("NDTV", "Pop Culture", "https://feeds.feedburner.com/ndtvmovies-latest"),
)
INDIA_FEEDS = (
    *INDIA_NATIONAL_FEEDS, *INDIA_LOCAL_FEEDS, *INDIA_LANGUAGE_FEEDS,
    ("Odisha TV", "Other", "https://odishatv.in/rss"),
    *INDIA_TV_FEEDS,
    ("Kashmir Life", "Other", "https://kashmirlife.net/feed/"),
    ("NDTV Khabar", "Other", "https://feeds.feedburner.com/ndtvkhabar-latest"),
    ("NDTV Profit", "Markets", "https://feeds.feedburner.com/ndtvprofit-latest"),
    ("The Economic Times", "Markets", "https://economictimes.indiatimes.com/rssfeedstopstories.cms"),
    ("Hindustan Times", "Sports", "https://www.hindustantimes.com/feeds/rss/cricket/rssfeed.xml"),
    ("ESPNcricinfo · India", "Sports", "https://www.espncricinfo.com/rss/content/story/feeds/6.xml"),
    ("Hindustan Times", "Pop Culture", "https://www.hindustantimes.com/feeds/rss/entertainment/bollywood/rssfeed.xml"),
)
DOMESTIC_FEEDS = {feed[2] for feed in (*INDIA_NATIONAL_FEEDS, *INDIA_LOCAL_FEEDS)}
INDIA_TV_FEED_URLS = {feed[2] for feed in INDIA_TV_FEEDS}
LANGUAGE_FEED_URLS = {feed[2] for feed in INDIA_LANGUAGE_FEEDS}

FEEDS = (
    ("BBC News", "Other", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    ("BBC News", "Politics", "https://feeds.bbci.co.uk/news/politics/rss.xml"),
    ("BBC News", "Markets", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("The Guardian", "Other", "https://www.theguardian.com/world/rss"),
    ("Le Monde", "Other", "https://www.lemonde.fr/en/international/rss_full.xml"),
    ("Al Jazeera English", "Other", "https://www.aljazeera.com/xml/rss/all.xml"),
    ("DW English", "Other", "https://rss.dw.com/rdf/rss-en-all"),
    ("UN News", "Other", "https://news.un.org/feed/subscribe/en/news/all/rss.xml"),
    ("Federal Reserve", "Markets", "https://www.federalreserve.gov/feeds/press_monetary.xml"),
    ("ECB", "Markets", "https://www.ecb.europa.eu/rss/press.html"),
    ("BBC News", "Pop Culture", "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml"),
    ("The Guardian", "Pop Culture", "https://www.theguardian.com/culture/rss"),
    ("The Guardian", "Technology", "https://www.theguardian.com/media/social-media/rss"),
    ("BBC News", "Technology", "https://feeds.bbci.co.uk/news/technology/rss.xml"),
    ("BBC News", "Sports", "https://feeds.bbci.co.uk/sport/rss.xml"),
    ("The Guardian Sport", "Sports", "https://www.theguardian.com/sport/rss"),
    ("ESPNcricinfo", "Sports", "https://www.espncricinfo.com/rss/content/story/feeds/0.xml"),
    ("Sportstar", "Sports", "https://sportstar.thehindu.com/feeder/default.rss"),
    ("Sky Sports Football", "Sports", "https://www.skysports.com/rss/12040"),
    ("Sky Sports F1", "Sports", "https://www.skysports.com/rss/12433"),
    ("ESPN NBA", "Sports", "https://www.espn.com/espn/rss/nba/news"),
    ("ESPN NFL", "Sports", "https://www.espn.com/espn/rss/nfl/news"),
    ("Cyclingnews", "Sports", "https://www.cyclingnews.com/feeds/all/"),
    ("Tubefilter", "Influencers", "https://www.tubefilter.com/feed/"),
    *INDIA_FEEDS,
)

COUNTRIES = json.loads(Path(__file__).with_name("country_centers.json").read_text())
ALIASES = {
    "US": "United States of America", "U.S.": "United States of America", "USA": "United States of America",
    "United States": "United States of America", "UK": "United Kingdom", "U.K.": "United Kingdom",
    "Britain": "United Kingdom", "England": "United Kingdom", "UAE": "United Arab Emirates",
    "Czech Republic": "Czechia", "Ivory Coast": "Côte d'Ivoire",
    "Bosnia": "Bosnia and Herz.", "Democratic Republic of Congo": "Dem. Rep. Congo",
    "DR Congo": "Dem. Rep. Congo", "Central African Republic": "Central African Rep.",
    "Gaza": "Gaza Strip",
}
COUNTRY_LABELS = {
    "United States of America": "United States", "Dem. Rep. Congo": "Democratic Republic of the Congo",
    "Central African Rep.": "Central African Republic", "Bosnia and Herz.": "Bosnia and Herzegovina",
}
CITIES = {
    "Amsterdam": ("Netherlands", 52.37, 4.90), "Athens": ("Greece", 37.98, 23.73),
    "Bangkok": ("Thailand", 13.76, 100.50), "Beijing": ("China", 39.90, 116.41),
    "Berlin": ("Germany", 52.52, 13.41), "Brussels": ("Belgium", 50.85, 4.35),
    "Cairo": ("Egypt", 30.04, 31.24), "Cape Town": ("South Africa", -33.93, 18.42), "Delhi": ("India", 28.61, 77.21),
    "Dublin": ("Ireland", 53.35, -6.26), "Gaza City": ("", 31.50, 34.47),
    "Gaza Strip": ("", 31.42, 34.36),
    "Geneva": ("Switzerland", 46.20, 6.14), "Hong Kong": ("China", 22.32, 114.17),
    "Islamabad": ("Pakistan", 33.68, 73.05), "Istanbul": ("Turkey", 41.01, 28.98),
    "Jerusalem": ("", 31.78, 35.22), "Kabul": ("Afghanistan", 34.56, 69.21),
    "Karachi": ("Pakistan", 24.86, 67.01), "Kyiv": ("Ukraine", 50.45, 30.52),
    "Lagos": ("Nigeria", 6.52, 3.38), "London": ("United Kingdom", 51.51, -0.13),
    "Los Angeles": ("United States of America", 34.05, -118.24),
    "Madrid": ("Spain", 40.42, -3.70), "Manila": ("Philippines", 14.60, 120.98),
    "Mexico City": ("Mexico", 19.43, -99.13), "Milan": ("Italy", 45.46, 9.19),
    "Moscow": ("Russia", 55.76, 37.62), "Mumbai": ("India", 19.08, 72.88),
    "Nairobi": ("Kenya", -1.29, 36.82), "New Delhi": ("India", 28.61, 77.21),
    "New York": ("United States of America", 40.71, -74.01), "Ottawa": ("Canada", 45.42, -75.70),
    "Paris": ("France", 48.86, 2.35), "Riyadh": ("Saudi Arabia", 24.71, 46.68),
    "Rome": ("Italy", 41.90, 12.50), "San Francisco": ("United States of America", 37.77, -122.42),
    "São Paulo": ("Brazil", -23.55, -46.63), "Seoul": ("South Korea", 37.57, 126.98),
    "Singapore": ("Singapore", 1.35, 103.82), "Sydney": ("Australia", -33.87, 151.21),
    "Taipei": ("Taiwan", 25.03, 121.57), "Tehran": ("Iran", 35.69, 51.39),
    "Tel Aviv": ("Israel", 32.09, 34.78), "Tokyo": ("Japan", 35.68, 139.69),
    "Toronto": ("Canada", 43.65, -79.38), "Warsaw": ("Poland", 52.23, 21.01),
    "Washington DC": ("United States of America", 38.91, -77.04),
}
PLACES = sorted({*COUNTRIES, *ALIASES, *CITIES} - {"Georgia", "Jordan", "Guinea", "Guinea-Bissau"},
                key=lambda name: (-len(name), name))
PLACE_PATTERN = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, PLACES)) + r")(?!\w)")
LOCATIVE = re.compile(r"\b(?:in|near|across|outside|around|off|at|on)\s+(?:the\s+)?$", re.IGNORECASE)
STOP_WORDS = set("a an after and as at be been by could for from has have how in is it its new of on or over say says that the their this to was were what when who will with would".split())


def headline_location(title):
    """Approximate a place explicitly named in a headline."""
    matches = list(PLACE_PATTERN.finditer(title))
    located = [match for match in matches if LOCATIVE.search(title[:match.start()])]
    if located:
        matches = located
    resolved = {ALIASES.get(match[0], match[0]) for match in matches}
    if not resolved:
        return {}
    cities = resolved & CITIES.keys()
    if len(cities) == 1:
        city = next(iter(cities))
        country, lat, lon = CITIES[city]
        if resolved - {city, country}:
            return {}
        label = f"{city}, {COUNTRY_LABELS.get(country, country)}" if country and city != country else city
        return dict(location=label, lat=lat, lon=lon)
    if len(resolved) != 1:
        return {}
    country = next(iter(resolved))
    if country in COUNTRIES:
        lon, lat = COUNTRIES[country]
        return dict(location=COUNTRY_LABELS.get(country, country), lat=lat, lon=lon)
    return {}


# Natural Earth populated places with a conservative list of ambiguous common words.
GAZETTEER = json.loads(Path(__file__).with_name("populated_places.json").read_text())
AMBIGUOUS_CITY_NAMES = {
    "Bath", "Mobile", "Orange", "Nice", "Reading", "Springfield", "Lincoln", "Split",
    "Corona", "Independence", "Paradise", "Victory", "Commerce", "Enterprise", "Sale",
    "Brest", "Columbia", "Kingston", "Portland", "Richmond", "Cambridge", "Victoria", "York",
}
REGIONS = {
    "California": ("United States", 37.18, -119.47), "Iowa": ("United States", 42.08, -93.49),
    "New Jersey": ("United States", 40.15, -74.67), "Wisconsin": ("United States", 44.63, -89.70),
    "Minnesota": ("United States", 46.08, -94.31), "Texas": ("United States", 31.47, -99.33),
    "Alaska": ("United States", 64.05, -152.48), "Florida": ("United States", 27.77, -81.64),
    "Scotland": ("United Kingdom", 56.5, -4.2), "Wales": ("United Kingdom", 52.3, -3.7),
    "Northern Ireland": ("United Kingdom", 54.61, -6.69), "Quebec": ("Canada", 52.11, -71.04),
    "Ontario": ("Canada", 50.0, -85.0), "British Columbia": ("Canada", 54.0, -125.0),
    "New South Wales": ("Australia", -32.25, 147.02), "Queensland": ("Australia", -22.57, 144.09),
    "Western Australia": ("Australia", -26.18, 121.52), "Bavaria": ("Germany", 48.94, 11.42),
    "Catalonia": ("Spain", 41.8, 1.62), "Brittany": ("France", 48.2, -2.93),
    "Maharashtra": ("India", 19.6, 75.38),
    "Karnataka": ("India", 14.58, 75.6), "Kerala": ("India", 10.39, 76.29),
    "Uttar Pradesh": ("India", 27.18, 80.87), "Bihar": ("India", 25.9, 85.83),
    "Assam": ("India", 26.34, 92.55), "Tamil Nadu": ("India", 11.35, 78.16),
    "Gujarat": ("India", 22.7, 71.57), "Rajasthan": ("India", 26.6, 73.92),
    "West Bengal": ("India", 23.67, 87.98),
    "Nagaland": ("India", 26.15, 94.55),
}
EXTENDED_NAMES = set(GAZETTEER) | REGIONS.keys()
EXTENDED_PATTERN = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(
    EXTENDED_NAMES, key=lambda name: (-len(name), name)))) + r")(?!\w)")
QUALIFIER = re.compile(r"^[\s,–-]+([^.;:!?()]+)")
VENUE = re.compile(r"^\s+(?:airport|district|hospital|hotel)\b", re.IGNORECASE)


def resolve_extended(text):
    places = {}
    for match in EXTENDED_PATTERN.finditer(text):
        name = match[0]
        before, after = text[:match.start()], text[match.end():]
        located = LOCATIVE.search(before) or VENUE.match(after)
        if name in REGIONS:
            country, lat, lon = REGIONS[name]
            if country and (located or not before.strip() or re.search(r"['’]s\b", after[:3])):
                places[name, country] = dict(location=f"{name}, {country}", lat=lat, lon=lon)
            continue
        rows = GAZETTEER[name]
        qualifier = QUALIFIER.match(after)
        qualified = []
        if qualifier:
            value = qualifier[1]
            for row in rows:
                names = {row[1], row[4], COUNTRY_LABELS.get(row[1], row[1])} - {"", name}
                if any(re.match(re.escape(label) + r"\b", value) for label in names):
                    qualified.append(row)
        if qualified:
            rows = qualified
        elif not located or name in AMBIGUOUS_CITY_NAMES:
            continue
        if len(rows) == 1:
            city, country, lat, lon, _ = rows[0]
            label = f"{city}, {COUNTRY_LABELS.get(country, country)}"
            places[city, country] = dict(location=label, lat=lat, lon=lon)
    return next(iter(places.values())) if len(places) == 1 else {}


def geotag(title, summary=""):
    precise = resolve_extended(title)
    if precise:
        return precise
    original = headline_location(title)
    if original and not is_country_location(original["location"]):
        return original
    # Summaries can mention people and places unrelated to the event. Require a locative phrase.
    description = summary.strip()[:1600]
    if description:
        place = resolve_extended(description) or (
            headline_location(description) if any(LOCATIVE.search(description[:match.start()])
                                                  for match in PLACE_PATTERN.finditer(description)) else {})
        if place and (not original or (
                not is_country_location(place["location"])
                and place["location"].rsplit(", ", 1)[-1] == original["location"])):
            return place
    return original


COUNTRY_NAMES = {name.casefold(): name for name in COUNTRIES}
COUNTRY_NAMES.update({alias.casefold(): name for alias, name in ALIASES.items() if name in COUNTRIES})
COUNTRY_NAMES.update({label.casefold(): name for name, label in COUNTRY_LABELS.items() if name in COUNTRIES})
LOCALITY_NAMES = {name.casefold(): name for name in (*GAZETTEER, *REGIONS, *CITIES)}


def is_country_location(location):
    return (location or "").strip().casefold() in COUNTRY_NAMES


def location_mentioned(place, text):
    name = (place or "").split(",", 1)[0].strip()
    return bool(name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I))


def named_location(country, place):
    """Resolve a model-suggested place using local coordinates."""
    country = COUNTRY_NAMES.get((country or "").strip().casefold())
    if not country:
        return {}
    name = LOCALITY_NAMES.get((place or "").split(",")[0].strip().casefold(), "")
    label = COUNTRY_LABELS.get(country, country)
    known = CITIES.get(name) or REGIONS.get(name)
    if known and COUNTRY_NAMES.get(known[0].casefold()) == country:
        return dict(location=f"{name}, {label}", lat=known[1], lon=known[2])
    matches = {(city, lat, lon) for city, nation, lat, lon, _ in GAZETTEER.get(name, ())
               if COUNTRY_NAMES.get(nation.casefold()) == country}
    if len(matches) == 1:
        city, lat, lon = matches.pop()
        return dict(location=f"{city}, {label}", lat=lat, lon=lon)
    lon, lat = COUNTRIES[country]
    return dict(location=label, lat=lat, lon=lon)


def reaction_query(title):
    words = re.findall(r"[^\W_]+", title)
    return " ".join([word for word in words if word.casefold() not in STOP_WORDS][:6])


def canonical_article(url):
    try:
        link = urlsplit(url or "")
    except ValueError:
        return None
    if link.scheme not in {"https", "http"} or not link.hostname or link.username is not None:
        return None
    tracking = {"cmp", "ocid", "xtor", "at_medium", "at_campaign", "at_campaign_type", "at_link_id",
                "at_link_type", "at_link_origin", "at_link_title", "at_ptr_name", "at_format",
                "at_bbc_team", "at_objective", "fbclid", "gclid", "msclkid", "igshid", "mc_cid", "mc_eid"}
    query = [(key, value) for key, value in parse_qsl(link.query, keep_blank_values=True)
             if not key.lower().startswith("utm_") and key.lower() not in tracking]
    query = urlencode(sorted(query, key=lambda pair: pair[0]))
    return urlunsplit((link.scheme, link.netloc, link.path, query, ""))


def article_key(url):
    canonical = canonical_article(url)
    if not canonical:
        return None
    parts = urlsplit(canonical)
    host = parts.hostname.removeprefix("www.")
    if host == "bbc.com":
        host = "bbc.co.uk"
    return host, parts.path.rstrip("/"), parts.query


def news_event_id(identity):
    host, path, query = identity
    key = host + path + (f"?{query}" if query else "")
    return "news-" + hashlib.sha256(key.encode()).hexdigest()[:16]


def feed_fields(element):
    return {child.tag.rsplit("}", 1)[-1]: child for child in element}


def feed_text(fields, *names):
    for name in names:
        child = fields.get(name)
        if child is not None:
            value = "".join(child.itertext()).strip()
            if value:
                return value
    return ""


COPY_FILENAME = re.compile(r"[a-z][a-z0-9_-]{0,22}\s*\(\d{1,4}\)(?:\.(?:jpe?g|png|webp|gif|mp4))?")


def article_summary(value):
    body = clean(value)
    return "" if COPY_FILENAME.fullmatch(body) else body


def parse_articles(data, publisher, category, *, cutoff=None, limit=12):
    if data.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
            data = compressed.read(2_000_000)
    document = ElementTree.fromstring(data)
    items = [item for item in document.iter() if item.tag.rsplit("}", 1)[-1] in {"item", "entry"}]
    if not items and document.tag.rsplit("}", 1)[-1].lower() not in {"rss", "rdf", "feed"}:
        raise ValueError("Publisher response is not a recognized feed.")
    clock = now()
    cutoff = cutoff or clock - timedelta(days=7)
    articles = []
    for item in items:
        fields = feed_fields(item)
        date_text = feed_text(fields, "pubDate", "published", "date", "updated")
        try:
            date = datetime.fromisoformat(date_text)
        except ValueError:
            try:
                date = parsedate_to_datetime(date_text)
            except (TypeError, ValueError, OverflowError):
                continue
        date = date.replace(tzinfo=UTC) if date.tzinfo is None else date.astimezone(UTC)
        if not cutoff <= date <= clock + timedelta(minutes=5):
            continue
        title = clean(html.unescape(feed_text(fields, "title")))
        summary = next((text for name in ("description", "summary", "content")
                        if (text := article_summary(html.unescape(feed_text(fields, name))))), "")
        link = next((child.get("href") for child in item if child.tag.rsplit("}", 1)[-1] == "link"
                     and child.get("rel", "alternate") == "alternate" and child.get("href")), None)
        canonical = canonical_article(link or feed_text(fields, "link"))
        if title and canonical:
            articles.append(dict(url=canonical, title=title[:240], description=summary[:1400],
                                 page_age=stamp(date), publisher=publisher, category=category))
    return sorted(articles, key=lambda item: item["page_age"], reverse=True)[:limit]


def read_feed(feed, validators=None, *, cutoff=None, limit=12):
    publisher, category, url = feed
    headers = {"User-Agent": "PerceptionAtlas/0.1", "Accept": "application/rss+xml, application/xml, text/xml"}
    if validators:
        for header, value in zip(("If-None-Match", "If-Modified-Since"), validators):
            if value:
                headers[header] = value
    try:
        with urlopen(Request(url, headers=headers), timeout=7) as response:
            articles = parse_articles(response.read(2_000_000), publisher, category, cutoff=cutoff, limit=limit)
            if url in DOMESTIC_FEEDS or url in LANGUAGE_FEED_URLS or url in INDIA_TV_FEED_URLS:
                lon, lat = COUNTRIES["India"]
                for article in articles:
                    if (url in DOMESTIC_FEEDS
                            or url in INDIA_TV_FEED_URLS and BIGG_BOSS.search(article["title"])
                            or url in LANGUAGE_FEED_URLS and re.match(
                                r"/news/(?:india|tamilnadu|tamil-nadu|kerala)/", urlsplit(article["url"]).path)):
                        article["fallback_place"] = dict(location="India", lat=lat, lon=lon)
            return articles, response.headers.get("ETag"), response.headers.get("Last-Modified")
    except HTTPError as exc:
        if exc.code == 304:
            return None, None, None
        raise


def earthquakes(period="day"):
    url = f"https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_{period}.geojson"
    result = request(url, timeout=7)
    articles = []
    for feature in result["features"]:
        point = feature["geometry"]["coordinates"]
        details = feature["properties"]
        place = details.get("place") or "Location not supplied"
        articles.append(dict(
            url=details["url"], title=details["title"],
            description=f"USGS reports a magnitude {details['mag']:g} earthquake at a depth of {point[2]:g} km.",
            page_age=stamp(datetime.fromtimestamp(details["time"] / 1000, UTC)),
            publisher="USGS Earthquake Hazards Program", category="Earthquakes",
            place=dict(location=place, lon=point[0], lat=point[1]),
        ))
    return articles, None, None


def publisher_feeds(path):
    with database(path) as db:
        validators = {row["url"]: (row["etag"], row["modified"]) for row in db.execute("SELECT * FROM feed_validators")}
    with ThreadPoolExecutor(max_workers=len(FEEDS) + 1) as pool:
        futures = [pool.submit(read_feed, feed, validators.get(feed[2]), limit=30) for feed in FEEDS]
        usgs = pool.submit(earthquakes)
        for feed, future in zip(FEEDS, futures):
            yield (*feed, future)
        yield "USGS", "Earthquakes", None, usgs

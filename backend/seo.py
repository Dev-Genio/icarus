import re
from html import escape
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

HOME_TITLE = "Icarus | Global Public Reactions"
HOME_DESCRIPTION = "Explore world events on an interactive map and see public reactions, sentiment, and discussion sources."
PRIVACY_DESCRIPTION = "Learn how Icarus handles browser preferences, visitor counts, and optional analytics."
SOCIAL_IMAGE = "/icarus-social.jpg"
SOCIAL_IMAGE_ALT = "Winged Icarus looking upward beside the Icarus wordmark."
META_BLOCK = re.compile(r"<!-- seo:start -->.*?<!-- seo:end -->", re.DOTALL)
PUBLIC_STORIES = """
    SELECT DISTINCT COALESCE(s.story_id,r.event_id) AS story_id
    FROM reactions r LEFT JOIN event_stories s ON s.event_id=r.event_id
    WHERE r.url IS NOT NULL AND r.analysis_method NOT IN ('excluded','sample','curated_sample')
"""


def public_origin(value):
    if not value or any(character.isspace() for character in value):
        return None
    try:
        url = urlsplit(value)
        if (url.scheme in {"http", "https"} and url.hostname
                and url.username is None and url.path in {"", "/"} and not url.query and not url.fragment):
            port = url.port
            host = url.hostname.lower()
            host = f"[{host}]" if ":" in host else host.encode("idna").decode("ascii")
            if not re.fullmatch(r"(?:[a-z0-9.-]+|\[[a-f0-9:]+\])", host):
                return None
            if port is not None and (url.scheme, port) not in {("http", 80), ("https", 443)}:
                host += f":{port}"
            return f"{url.scheme}://{host}"
    except (ValueError, UnicodeError):
        return None
    return None


def preview_text(text, limit=160):
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    prefix = text[:limit - 1]
    return (prefix.rsplit(" ", 1)[0] if " " in prefix else prefix) + "…"


def page_html(template, origin, route, *, event=None, indexable=False):
    title, description, kind = HOME_TITLE, HOME_DESCRIPTION, "website"
    if route == "/privacy":
        title, description = "Privacy policy | Icarus", PRIVACY_DESCRIPTION
    elif event:
        title = f"{preview_text(event['title'], 100)} | Icarus"
        description = preview_text(event["summary"] or
                                   f"See public reactions and reporting on {event['title']}.")
        kind = "article"
    elif route.startswith("/events/"):
        title = "Event unavailable | Icarus"
    tags = [f"<title>{escape(title)}</title>"]
    metadata = {
        "description": description,
        "robots": "index, follow" if indexable else "noindex, follow",
        "twitter:card": "summary_large_image" if origin else "summary",
        "twitter:title": title,
        "twitter:description": description,
    }
    open_graph = {"og:site_name": "Icarus", "og:type": kind, "og:title": title, "og:description": description}
    if origin:
        canonical = origin + route
        tags.append(f'<link rel="canonical" href="{escape(canonical)}">')
        open_graph["og:url"] = canonical
        image = origin + SOCIAL_IMAGE
        metadata.update({"twitter:image": image, "twitter:image:alt": SOCIAL_IMAGE_ALT})
        open_graph.update({
            "og:image": image, "og:image:type": "image/jpeg", "og:image:width": "1200",
            "og:image:height": "630", "og:image:alt": SOCIAL_IMAGE_ALT,
        })
    tags.extend(f'<meta property="{name}" content="{escape(value)}">' for name, value in open_graph.items())
    tags.extend(f'<meta name="{name}" content="{escape(value)}">' for name, value in metadata.items())
    return META_BLOCK.sub(lambda _: "\n    ".join(tags), template).encode("utf-8")


def event_indexable(db, event_id):
    return db.execute(f"SELECT 1 FROM ({PUBLIC_STORIES}) AS stories WHERE story_id=?", (event_id,)).fetchone() is not None


def sitemap(db, origin, include_events):
    urls = ["/", "/privacy"]
    if include_events:
        urls.extend(f"/events/{row['id']}" for row in db.execute(f"""
            SELECT e.id FROM events e JOIN ({PUBLIC_STORIES}) s ON s.story_id=e.id
            ORDER BY e.occurred_at DESC, e.id LIMIT 49998
        """))
    document = Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
    for route in urls:
        SubElement(SubElement(document, "url"), "loc").text = origin + route
    return tostring(document, encoding="utf-8", xml_declaration=True)


def robots(origin, indexing):
    rules = [
        "User-agent: *",
        "Disallow: /stats",
        "Disallow: /api/",
        "Allow: /api/dashboard",
        "Allow: /api/stories",
        "Allow: /api/events/",
        "Allow: /api/title-translations",
    ]
    if indexing:
        rules.append(f"Sitemap: {origin}/sitemap.xml")
    return ("\n".join(rules) + "\n").encode()


def agent_guide(origin):
    return f"""# Icarus

> Icarus collects public news and discussion and shows how people react to reported events.

## Data

- [RSS archive]({origin}/feed.xml) — Start here for bulk reading. Each page contains up to 50 canonical stories with headlines, summaries, publisher reports, discussion links, tags, location, and deduplicated public reactions. Follow the Atom `next` link for older stories.
- [Story list API]({origin}/api/stories?hours=168&country=all&story_reactions=all&page_size=50&page=1) — Paginated JSON for the latest seven days. Follow the `page` and `pages` fields. Use `q` for search, `topic` for topic, and `lang` for cached headline translations.
- [Dashboard API]({origin}/api/dashboard?hours=168) — Recent stories, sentiment and emotion counts, regional trends, source status, and the latest publication timestamp.
- [Public sitemap]({origin}/sitemap.xml) — Canonical story pages and site navigation.
- [Dashboard]({origin}/) — Interactive view for people.

## Reading stories

Use the RSS story ID or the story list's `id` in `/events/{{id}}` for the story page or `/api/events/{{id}}/reactions?hours=168&limit=60` for recent reactions in JSON.
Use `/api/title-translations?lang=hi&id={{id}}&reports=1` for cached story and publisher headlines.
Publisher and discussion URLs point to the original sources. Sentiment labels describe Icarus's collected reactions and should be interpreted in that context.
""".encode()

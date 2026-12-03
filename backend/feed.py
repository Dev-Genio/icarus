import re
from collections import defaultdict
from datetime import UTC, datetime
from email.utils import format_datetime
from html import escape
from urllib.parse import quote, urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

PAGE_SIZE = 50
XML_INVALID = re.compile(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")
STORIES = """
    SELECT e.id, e.title, e.summary, e.publisher, e.location, e.lat, e.lon, e.occurred_at,
           COALESCE(t.topic, e.category) AS category
    FROM events e LEFT JOIN news_topics t ON t.event_id=e.id
    WHERE NOT EXISTS (
        SELECT 1 FROM event_stories s WHERE s.event_id=e.id AND s.story_id<>e.id
    )
    ORDER BY e.occurred_at DESC, e.id DESC LIMIT ? OFFSET ?
"""


def archive(db, page):
    rows = db.execute(STORIES, (PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
    stories = {row["id"]: dict(row) for row in rows[:PAGE_SIZE]}
    if not stories:
        return stories, False
    placeholders = ",".join("?" for _ in stories)
    members = f"""
        WITH members AS (
            SELECT id AS event_id, id AS story_id FROM events WHERE id IN ({placeholders})
            UNION
            SELECT event_id, story_id FROM event_stories WHERE story_id IN ({placeholders})
        )
    """
    params = (*stories, *stories)
    queries = {
        "reports": """
            SELECT m.story_id,e.title,e.url,e.publisher,e.occurred_at AS reported_at
            FROM members m JOIN events e ON e.id=m.event_id WHERE e.url<>''
            UNION
            SELECT m.story_id,r.title,r.url,r.publisher,r.reported_at
            FROM members m JOIN event_reports r ON r.event_id=m.event_id
            ORDER BY reported_at DESC,url,title
        """,
        "discussions": """
            SELECT DISTINCT m.story_id,d.platform,d.title,d.url
            FROM members m JOIN event_discussion_links d ON d.event_id=m.event_id
            ORDER BY d.platform,d.url,d.title
        """,
        "tags": """
            SELECT DISTINCT m.story_id,t.tag FROM members m JOIN event_story_tags t ON t.event_id=m.event_id
            ORDER BY t.tag
        """,
        "reactions": """
            , ranked AS (
                SELECT m.story_id,r.platform,r.posted_at,r.sentiment,r.emotion,r.person_category,
                       r.reaction,r.url,r.analysis_method,r.sentiment_target,r.sentiment_reason,
                       row_number() OVER (
                           PARTITION BY m.story_id,r.platform,r.source_id
                           ORDER BY r.decision_context IS NOT NULL DESC,r.context_reviewed DESC,
                                    (r.event_id=m.story_id) DESC,r.event_id
                       ) AS rank
                FROM members m JOIN reactions r ON r.event_id=m.event_id
                WHERE r.analysis_method NOT IN ('excluded','sample')
            )
            SELECT * FROM ranked WHERE rank=1 ORDER BY posted_at DESC,platform,url,reaction
        """,
    }
    for name, query in queries.items():
        grouped = defaultdict(list)
        for row in db.execute(members + query, params):
            value = dict(row)
            story = value.pop("story_id")
            value.pop("rank", None)
            grouped[story].append(value)
        for story, event in stories.items():
            event[name] = grouped[story]
    return stories, len(rows) > PAGE_SIZE


def xml_text(value):
    return XML_INVALID.sub("", str(value))


def text(parent, tag, value, **attributes):
    node = SubElement(parent, tag, attributes)
    node.text = xml_text(value)
    return node


def date(value):
    return format_datetime(datetime.fromisoformat(value).astimezone(UTC), usegmt=True)


def public_link(value):
    try:
        url = urlsplit(value or "")
        if url.scheme in {"http", "https"} and url.hostname and url.username is None:
            return value
    except ValueError:
        pass
    return None


def story_item(channel, origin, story):
    link = f"{origin}/events/{quote(story['id'], safe='')}"
    item = SubElement(channel, "item")
    text(item, "title", story["title"])
    text(item, "link", link)
    text(item, "guid", link, isPermaLink="true")
    text(item, "description", escape(story["summary"] or story["title"]))
    text(item, "pubDate", date(story["occurred_at"]))
    for category in dict.fromkeys([story["category"], *(entry["tag"] for entry in story["tags"])]):
        text(item, "category", category)
    text(item, "icarus:id", story["id"])
    for field in ("publisher", "location", "lat", "lon"):
        if story[field] is not None and story[field] != "":
            text(item, f"icarus:{field}", story[field])
    for kind in ("reports", "discussions", "reactions"):
        group = SubElement(item, f"icarus:{kind}", count=str(len(story[kind])))
        for record in story[kind]:
            entry = SubElement(group, "icarus:entry")
            for field, value in record.items():
                if field == "url":
                    value = public_link(value)
                if value is not None and value != "":
                    text(entry, f"icarus:{field}", value)
    SubElement(item, "atom:link", rel="related", type="application/json",
               href=f"{origin}/api/events/{quote(story['id'], safe='')}/reactions?hours=168&limit=60")


def rss_feed(db, origin, page, include_events=True):
    stories, more = archive(db, page) if include_events else ({}, False)
    root = Element("rss", {"version": "2.0", "xmlns:atom": "http://www.w3.org/2005/Atom",
                           "xmlns:icarus": "urn:icarus:public-feed:1"})
    channel = SubElement(root, "channel")
    text(channel, "title", "Icarus | Global Public Reactions")
    text(channel, "link", origin + "/")
    text(channel, "description", "Public news stories, publisher reports, reactions, and discussion links collected by Icarus.")
    feed_url = origin + "/feed.xml"
    for relation, number in (("self", page), ("first", 1), ("previous", page - 1), ("next", page + 1)):
        if (relation == "previous" and page == 1) or (relation == "next" and not more):
            continue
        href = feed_url if number == 1 else f"{feed_url}?page={number}"
        SubElement(channel, "atom:link", rel=relation, href=href, type="application/rss+xml")
    if publication := getattr(db, "as_of", None):
        text(channel, "lastBuildDate", date(publication))
    for story in stories.values():
        story_item(channel, origin, story)
    return tostring(root, encoding="utf-8", xml_declaration=True)

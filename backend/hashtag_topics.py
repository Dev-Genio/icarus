"""Rank public hashtags and chart the emotions of associated reactions."""

import json
from collections import Counter, defaultdict
from datetime import timedelta

from .hashtags import extract_hashtags
from .news import COUNTRY_LABELS, COUNTRY_NAMES
from .store import now, reaction_window, stamp, trend_reaction_summary
from .topics import event_topics

SCAN_LIMIT = 10000


def story_region(location):
    if location:
        country = COUNTRY_NAMES.get(location.rsplit(",", 1)[-1].strip().casefold())
        if country:
            return COUNTRY_LABELS.get(country, country)
    return ""


def reaction_identity(row):
    return row["platform"], row["source_id"]


def story_reaction_index(db, rows, story_ids, hours):
    by_story = defaultdict(set)
    if not story_ids:
        return by_story
    if len(rows) > SCAN_LIMIT:
        window, times = reaction_window(hours, stamp(now() - timedelta(hours=hours)))
        postgres = getattr(db, "postgres", False)
        scope = "id=ANY(?)" if postgres else "id IN (" + ",".join("?" for _ in story_ids) + ")"
        params = [list(story_ids)] if postgres else sorted(story_ids)
        rows = db.execute(f"""
            WITH selected_stories AS (SELECT id FROM events WHERE {scope}),
                 members AS (
                     SELECT id AS story_id, id AS event_id FROM selected_stories
                     UNION
                     SELECT chosen.id, s.event_id FROM selected_stories chosen
                     JOIN event_stories s ON s.story_id=chosen.id
                 )
            SELECT m.story_id,r.platform,r.source_id FROM members m
            JOIN reactions r ON r.event_id=m.event_id
            WHERE {window} AND r.analysis_method!='excluded'
        """, [*params, *times])
    for row in rows:
        if row["story_id"] in story_ids:
            by_story[row["story_id"]].add(reaction_identity(row))
    return by_story


def hashtag_topics(db, hours, query="", selected="", region="", topic="", *, auto_select=True, require_detailed=False):
    postgres = getattr(db, "postgres", False)
    source = "to_jsonb(r)->>'hashtags'" if postgres else "r.source_text"
    window, params = reaction_window(hours, stamp(now() - timedelta(hours=hours)))
    rows = db.execute(f"""
        SELECT r.platform,r.source_id,r.posted_at,r.reaction,r.url,r.emotion,r.sentiment,r.context_reviewed,r.analysis_method,
               COALESCE(s.story_id,r.event_id) AS story_id,e.title,e.publisher,e.summary,e.location,e.lat,e.lon,COALESCE(n.topic,e.category) AS category,{source} AS tag_source
        FROM reactions r
        LEFT JOIN event_stories s ON s.event_id=r.event_id
        JOIN events e ON e.id=COALESCE(s.story_id,r.event_id)
        LEFT JOIN news_topics n ON n.event_id=e.id
        WHERE {window} AND r.analysis_method!='excluded'
        ORDER BY r.posted_at DESC,r.platform,r.source_id,r.event_id LIMIT ?
    """, (*params, SCAN_LIMIT + 1)).fetchall()
    labels = {}
    groups = defaultdict(dict)
    topic_matches = {}
    for raw in rows[:SCAN_LIMIT]:
        row = dict(raw)
        if topic:
            story = row["story_id"]
            if story not in topic_matches:
                topic_matches[story] = topic in event_topics(row["title"], row["summary"], row["category"])
            if not topic_matches[story]:
                continue
        row["region"] = story_region(row["location"])
        source_text = row["tag_source"]
        tags = (json.loads(source_text) if postgres and source_text is not None
                else extract_hashtags((None if postgres else source_text) or row["reaction"]))
        for label in tags:
            identifier = label.casefold()
            if query and query not in identifier:
                continue
            labels.setdefault(identifier, label)
            groups[identifier].setdefault((*reaction_identity(row), row["story_id"]), row)
    regions = {row["region"] for matches in groups.values() for row in matches.values() if row["region"]}
    scoped = {tag: [row for row in matches.values() if not region or row["region"] == region]
              for tag, matches in groups.items()}
    unique_counts = {tag: len({reaction_identity(row) for row in values}) for tag, values in scoped.items() if values}
    ranked = sorted(unique_counts, key=lambda tag: (-unique_counts[tag], tag))
    if selected not in ranked:
        selected = ranked[0] if auto_select and ranked else ""
    story_matches = scoped.get(selected, [])
    distinct = {}
    for row in story_matches:
        distinct.setdefault(reaction_identity(row), row)
    matches = list(distinct.values())

    displayed = list(dict.fromkeys([*ranked[:36], *([selected] if selected else [])]))
    story_ids = {row["story_id"] for tag in displayed for row in scoped[tag]}
    indexed = story_reaction_index(db, rows, story_ids, hours)

    def union_count(stories):
        result = set()
        for story in stories:
            result.update(indexed[story])
        return len(result)

    summaries = {}
    markers = []
    for tag in displayed:
        stories = {row["story_id"] for row in scoped[tag]}
        regional_stories = defaultdict(set)
        regional_pins = {}
        for row in scoped[tag]:
            if not row["region"]:
                continue
            regional_stories[row["region"]].add(row["story_id"])
            if row["lat"] is not None and row["lon"] is not None:
                regional_pins.setdefault(row["region"], row)
        regional_counts = sorted(
            ((name, union_count(ids)) for name, ids in regional_stories.items()),
            key=lambda item: (-item[1], item[0]))
        summaries[tag] = {"id": tag, "label": labels[tag], "count": unique_counts[tag],
                          "reaction_count": union_count(stories), "regions": regional_counts[:4]}
        if tag in ranked[:24] or tag == selected:
            for name, count in [(name, count) for name, count in regional_counts if name in regional_pins][:3]:
                marker = regional_pins[name]
                markers.append(dict(tag=tag, title="#" + labels[tag], region=name,
                                    lat=marker["lat"], lon=marker["lon"], count=count))

    def counts(rows):
        reviewed = [row for row in rows if row["context_reviewed"] or
                    row["analysis_method"] in {"sample", "curated_sample"}]
        return {
            "counts": dict(Counter(row["sentiment"] for row in reviewed)),
            "pending": len(rows) - len(reviewed),
            "emotions": dict(Counter(row["emotion"] for row in rows if row["emotion"])),
        }

    def sample(row):
        return {field: row[field] for field in ("platform", "story_id", "title", "posted_at", "reaction", "url", "emotion", "region")}

    grouped_stories = defaultdict(list)
    for row in story_matches:
        grouped_stories[row["story_id"]].append(row)
    linked = []
    for story_id, group in sorted(grouped_stories.items(), key=lambda item: -len(item[1]))[:120]:
        linked.append(dict(id=story_id, title=group[0]["title"], publisher=group[0]["publisher"],
                           total=len(group), reactions=[sample(row) for row in group[:8]], **counts(group)))

    overall = counts(matches)
    linked_story_reactions = trend_reaction_summary(
        db, list(grouped_stories), hours, require_detailed=require_detailed)
    return {
        "linked_story_reactions": linked_story_reactions,
        "sentiments": overall["counts"],
        "pending": overall["pending"],
        "tags": [summaries[tag] for tag in ranked[:36]],
        "selected": summaries.get(selected),
        "regions": sorted(regions),
        "markers": markers,
        "story_ids": [story["id"] for story in linked],
        "emotions": overall["emotions"],
        "reactions": [sample(row) for row in matches[:20]],
        "linked_stories": linked,
        "sampled": len(rows) > SCAN_LIMIT,
    }

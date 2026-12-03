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

    def summary(tag):
        by_region = {(row["region"], reaction_identity(row)) for row in scoped[tag] if row["region"]}
        related = Counter(name for name, _ in by_region)
        return {"id": tag, "label": labels[tag], "count": unique_counts[tag], "regions": related.most_common(4)}

    markers = []
    for tag in dict.fromkeys([*ranked[:24], *([selected] if selected else [])]):
        located = defaultdict(list)
        for row in scoped[tag]:
            if row["lat"] is not None and row["lon"] is not None and row["region"]:
                located[row["region"]].append(row)
        for name, group in sorted(located.items(), key=lambda item: -len(item[1]))[:3]:
            marker = group[0]
            markers.append(dict(tag=tag, title="#" + labels[tag], region=name,
                                lat=marker["lat"], lon=marker["lon"], count=len({reaction_identity(row) for row in group})))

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
        "tags": [summary(tag) for tag in ranked[:36]],
        "selected": summary(selected) if selected else None,
        "regions": sorted(regions),
        "markers": markers,
        "story_ids": [story["id"] for story in linked],
        "emotions": overall["emotions"],
        "reactions": [sample(row) for row in matches[:20]],
        "linked_stories": linked,
        "sampled": len(rows) > SCAN_LIMIT,
    }

"""Rank public hashtags and chart the emotions of associated reactions."""

import json
from collections import Counter, defaultdict
from datetime import timedelta

from .hashtags import extract_hashtags
from .store import now, reaction_window, stamp

SCAN_LIMIT = 10000


def hashtag_topics(db, hours, query="", selected=""):
    postgres = getattr(db, "postgres", False)
    source = "to_jsonb(r)->>'hashtags'" if postgres else "r.source_text"
    window, params = reaction_window(hours, stamp(now() - timedelta(hours=hours)))
    rows = db.execute(f"""
        SELECT r.platform,r.source_id,r.posted_at,r.reaction,r.url,r.emotion,
               COALESCE(s.story_id,r.event_id) AS story_id,e.title,{source} AS tag_source
        FROM reactions r
        LEFT JOIN event_stories s ON s.event_id=r.event_id
        JOIN events e ON e.id=COALESCE(s.story_id,r.event_id)
        WHERE {window} AND r.analysis_method!='excluded'
        ORDER BY r.posted_at DESC,r.platform,r.source_id,r.event_id LIMIT ?
    """, (*params, SCAN_LIMIT + 1)).fetchall()
    labels = {}
    groups = defaultdict(dict)
    for row in rows[:SCAN_LIMIT]:
        source_text = row["tag_source"]
        tags = (json.loads(source_text) if postgres and source_text is not None
                else extract_hashtags((None if postgres else source_text) or row["reaction"]))
        for label in tags:
            identifier = label.casefold()
            if query and query not in identifier:
                continue
            labels.setdefault(identifier, label)
            groups[identifier].setdefault((row["platform"], row["source_id"]), row)
    ranked = sorted(groups, key=lambda tag: (-len(groups[tag]), tag))
    if selected not in groups:
        selected = ranked[0] if ranked else ""
    matches = list(groups.get(selected, {}).values())

    def summary(tag):
        return {"id": tag, "label": labels[tag], "count": len(groups[tag])}

    return {
        "tags": [summary(tag) for tag in ranked[:36]],
        "selected": summary(selected) if selected else None,
        "emotions": dict(Counter(row["emotion"] for row in matches if row["emotion"])),
        "reactions": [{field: row[field] for field in ("platform", "story_id", "title", "posted_at", "reaction", "url", "emotion")}
                      for row in matches[:20]],
        "sampled": len(rows) > SCAN_LIMIT,
    }

"""Find renewed public discussion without changing a story's publication date."""

from collections import Counter
from datetime import timedelta

from .hashtags import extract_hashtags
from .keywords import key
from .store import stamp


def trend_signals(db, clock):
    recent = (stamp(clock - timedelta(days=1)), stamp(clock))
    rows = db.execute("""
        WITH links AS (
            SELECT r.event_id, a.keyword, a.started_at
            FROM trend_articles a JOIN event_reports r ON r.url=a.url
            WHERE a.started_at BETWEEN ? AND ?
            UNION
            SELECT e.id, a.keyword, a.started_at
            FROM trend_articles a JOIN events e ON e.url=a.url
            WHERE a.started_at BETWEEN ? AND ?
        )
        SELECT coalesce(s.story_id, l.event_id) AS story_id, l.keyword
        FROM links l LEFT JOIN event_stories s ON s.event_id=l.event_id
        ORDER BY l.started_at DESC, l.keyword, l.event_id LIMIT 180
    """, recent * 2)
    signals = {}
    for row in rows:
        phrase = " ".join(row["keyword"].split())
        if 4 <= len(phrase) <= 90:
            signals.setdefault(row["story_id"], phrase)
    return signals


def older_hashtag_targets(db, tags, clock):
    # Match a complete multiword headline phrase, never a substring of a word.
    signals = {tag.casefold().replace("_", ""): tag for tag in tags
               if len(tag.replace("_", "")) >= 8}
    if not signals:
        return {}
    matched = {}
    used = Counter()
    for row in db.execute("""
        SELECT e.id, e.title, coalesce(s.story_id, e.id) AS story_id
        FROM events e LEFT JOIN event_stories s ON s.event_id=e.id
        WHERE e.occurred_at BETWEEN ? AND ?
        ORDER BY e.occurred_at DESC, e.id
    """, (stamp(clock - timedelta(days=90)), stamp(clock - timedelta(days=2)))):
        if row["story_id"] in matched:
            continue
        words = key(row["title"]).split()
        for start in range(len(words)):
            for length in range(2, min(5, len(words) - start) + 1):
                phrase = "".join(words[start:start + length])
                if phrase in signals and used[phrase] < 2:
                    matched[row["story_id"]] = signals[phrase]
                    used[phrase] += 1
                    break
            else:
                continue
            break
    return matched


def renewed_stories(db, clock):
    recent = stamp(clock - timedelta(hours=3))
    end = stamp(clock)
    rows = db.execute("""
        WITH unique_reactions AS (
            SELECT coalesce(s.story_id, r.event_id) AS story_id, r.platform, r.source_id,
                   max(r.posted_at) AS posted_at
            FROM reactions r LEFT JOIN event_stories s ON s.event_id=r.event_id
            WHERE r.analysis_method NOT IN ('excluded', 'sample', 'curated_sample', 'simulated')
              AND r.posted_at BETWEEN ? AND ?
            GROUP BY coalesce(s.story_id, r.event_id), r.platform, r.source_id
        ), activity AS (
            SELECT story_id, sum(CASE WHEN posted_at>=? THEN 1 ELSE 0 END) AS recent_count,
                   sum(CASE WHEN posted_at<? THEN 1 ELSE 0 END) AS prior_count,
                   max(posted_at) AS latest_reaction_at
            FROM unique_reactions GROUP BY story_id
        )
        SELECT e.id, e.title, e.occurred_at, a.recent_count, a.latest_reaction_at
        FROM activity a JOIN events e ON e.id=a.story_id
        WHERE e.id LIKE ? AND e.occurred_at<=?
          AND a.recent_count>=4 AND a.recent_count*7>=2*a.prior_count
        ORDER BY a.recent_count DESC, a.latest_reaction_at DESC, e.id LIMIT 8
    """, (stamp(clock - timedelta(days=1)), end, recent, recent, "news-%",
          stamp(clock - timedelta(days=2)))).fetchall()
    if not rows:
        return []
    ids = [row["id"] for row in rows]
    slots = ",".join("?" for _ in ids)
    hashtags = {story: Counter() for story in ids}
    seen = set()
    for row in db.execute(f"""
        SELECT coalesce(s.story_id, r.event_id) AS story_id, r.platform, r.source_id, r.reaction
        FROM reactions r LEFT JOIN event_stories s ON s.event_id=r.event_id
        WHERE r.posted_at BETWEEN ? AND ?
          AND r.analysis_method NOT IN ('excluded', 'sample', 'curated_sample', 'simulated')
          AND coalesce(s.story_id, r.event_id) IN ({slots})
        ORDER BY r.posted_at DESC, r.platform, r.source_id
        LIMIT 2000
    """, (recent, end, *ids)):
        identity = (row["story_id"], row["platform"], row["source_id"])
        if identity not in seen:
            seen.add(identity)
            hashtags[row["story_id"]].update(tag.casefold() for tag in extract_hashtags(row["reaction"]))
    trends = trend_signals(db, clock)
    return [dict(row) | {
        "trend": trends.get(row["id"]),
        "hashtag": next((tag for tag, count in hashtags[row["id"]].most_common(1) if count >= 2), None),
    } for row in rows]

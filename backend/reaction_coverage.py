"""Pick distinct, uncovered news stories for browser discussion searches."""

from datetime import timedelta

from .store import stamp


def uncovered_browser_targets(db, clock, limit=12):
    """Rotate through uncovered stories, using recent headlines for search."""
    rows = db.execute("""
        WITH recent AS (
            SELECT e.id, e.title, e.occurred_at, coalesce(s.story_id, e.id) AS story_id,
                   row_number() OVER (
                       PARTITION BY coalesce(s.story_id, e.id)
                       ORDER BY EXISTS (
                           SELECT 1 FROM event_discussion_links d
                           WHERE d.event_id=e.id AND d.platform='reddit'
                       ) DESC, e.occurred_at DESC, e.id
                   ) AS headline_rank
            FROM events e LEFT JOIN event_stories s ON s.event_id=e.id
            WHERE e.id LIKE 'news-%' AND e.occurred_at BETWEEN ? AND ?
        )
        SELECT id, title, EXISTS (
            SELECT 1 FROM event_discussion_links d
            WHERE d.event_id=e.id AND d.platform='reddit'
        ) AS known_thread FROM recent e
        WHERE headline_rank=1
          AND NOT EXISTS (
              SELECT 1 FROM reactions r
              WHERE r.event_id=e.story_id AND r.analysis_method!='excluded'
          )
          AND NOT EXISTS (
              SELECT 1 FROM event_stories s JOIN reactions r ON r.event_id=s.event_id
              WHERE s.story_id=e.story_id AND r.analysis_method!='excluded'
          )
        ORDER BY occurred_at DESC, id
    """, (stamp(clock - timedelta(days=7)), stamp(clock))).fetchall()
    known = [row for row in rows if row["known_thread"]]
    unknown = [row for row in rows if not row["known_thread"]]
    window = int(clock.timestamp()) // 300

    def rotate(candidates, count):
        if len(candidates) <= count:
            return candidates
        start = window * count % len(candidates)
        return (candidates[start:] + candidates[:start])[:count]

    ready = rotate(known, limit // 2)
    discovery = rotate(unknown, limit - len(ready))
    if len(ready) + len(discovery) < limit:
        ready = rotate(known, limit - len(discovery))
    return ready + discovery

import sqlite3
from datetime import UTC, datetime
from unittest import TestCase

from backend.resurfacing import older_hashtag_targets, renewed_stories


class ResurfacingTests(TestCase):
    def test_old_story_with_a_new_burst_uses_canonical_id_and_original_date(self):
        clock = datetime(2026, 12, 6, 12, tzinfo=UTC)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE events(id, title, occurred_at, url);
            CREATE TABLE event_stories(event_id, story_id);
            CREATE TABLE event_reports(event_id, url);
            CREATE TABLE trend_articles(keyword, started_at, url);
            CREATE TABLE reactions(event_id, platform, source_id, posted_at, analysis_method, reaction);
            INSERT INTO events VALUES
                ('news-original', 'Historic River Bridge reopened', '2026-11-30T12:00:00+00:00', 'original'),
                ('news-copy', 'Historic River Bridge returns to service', '2026-12-01T12:00:00+00:00', 'copy'),
                ('news-new', 'Recent headline', '2026-12-06T09:00:00+00:00', 'new'),
                ('news-steady', 'Steady interest', '2026-12-01T12:00:00+00:00', 'steady');
            INSERT INTO event_stories VALUES ('news-copy', 'news-original');
            INSERT INTO trend_articles VALUES ('river bridge reopening', '2026-12-06T11:00:00+00:00', 'copy');
        """)
        rows = [(event, "reddit", str(index), "2026-12-06T11:00:00+00:00", "reviewed", "#RiverBridge")
                for event in ("news-copy", "news-original", "news-new", "news-steady") for index in range(4)]
        rows.extend(("news-steady", "reddit", str(index + 4), "2026-12-06T06:00:00+00:00", "reviewed", "Earlier")
                    for index in range(16))
        db.executemany("INSERT INTO reactions VALUES (?, ?, ?, ?, ?, ?)", rows)

        self.assertEqual(older_hashtag_targets(db, ["RiverBridge"], clock), {"news-original": "RiverBridge"})
        self.assertEqual(renewed_stories(db, clock), [{
            "id": "news-original", "title": "Historic River Bridge reopened",
            "occurred_at": "2026-11-30T12:00:00+00:00", "recent_count": 4,
            "latest_reaction_at": "2026-12-06T11:00:00+00:00",
            "hashtag": "riverbridge", "trend": "river bridge reopening",
        }])

import tempfile
import unittest
from pathlib import Path

from backend.hashtag_topics import hashtag_topics
from backend.keywords import keyword_context
from backend.store import database, initialize, now, save_event, save_reaction, stamp


class LinkedReactionTotalsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "test.sqlite"
        initialize(self.path)

    def test_hashtag_keeps_both_stories_for_duplicate_post_and_counts_it_once(self):
        with database(self.path) as db:
            for event_id in ("news-1", "news-2"):
                save_event(db, dict(id=event_id, title="A final in India", category="Sports",
                                    location="India", lat=20, lon=78, summary="", url=None,
                                    publisher="Sports Desk", occurred_at=stamp(now()), query="final"))
                for source_id, text in (("shared", "#Final Good game tonight"), (event_id, "Great match today")):
                    save_reaction(db, dict(platform="reddit", source_id=source_id, event_id=event_id,
                                          person_category="member_of_public", sentiment="positive",
                                          reaction=text, url=None, posted_at=stamp(now()), context_reviewed=1))
            result = hashtag_topics(db, 24, selected="final")
        self.assertEqual(set(result["story_ids"]), {"news-1", "news-2"})
        self.assertEqual(result["selected"]["count"], 1)
        self.assertEqual(result["linked_story_reactions"]["total"], 3)
        self.assertEqual(result["tags"][0]["reaction_count"], 3)
        self.assertEqual(result["selected"]["regions"], [("India", 3)])
        self.assertEqual(result["markers"][0]["count"], 3)

    def test_matching_report_outside_preview_still_links_trend(self):
        clock = now()
        started = stamp(clock)
        events = {"news-1": {"id": "news-1", "url": None, "title": "A linked story", "summary": "", "reports": []}}
        with database(self.path) as db:
            db.execute("INSERT INTO regional_trends VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ("IN", "cup final", "Cup Final", started, started, None, None, None))
            db.execute("INSERT INTO trend_articles VALUES (?, ?, ?, ?)",
                       ("IN", "cup final", started, "https://example.com/match"))
            keyword_context(db, events, clock, stamp, "WW", "cup final", selected_region="IN",
                            extra_reports={"news-1": [("https://example.com/match", "A report")]})
        self.assertEqual(events["news-1"]["keyword_interest"][0]["keyword"], "cup final")


if __name__ == "__main__":
    unittest.main()

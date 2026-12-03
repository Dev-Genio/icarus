import json
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.collector import article_location, headlines
from backend.decisions import DecisionQuestions
from backend.geolocate import locate_batch, pending_locations
from backend.news import article_key, canonical_article, geotag, named_location, news_event_id
from backend.reaction_ownership import source_owned
from backend.sentiment import pending_batch, review_batch
from backend.store import database, initialize, now, save_event, save_reaction, stamp, story_id
from backend.stories import compatible_subjects, conflicting_fixture, group_batch


class FixedChoices(DecisionQuestions):
    method = "fixture"

    def answer_choices(self, evidence, questions, *, purpose):
        override = {"stance_0": "opposes", "source_stance_0": "supports",
                    "tone_0": "neutral", "ownership_0": "public"}
        return {item["name"]: override.get(item["name"], item["choices"][0]["value"])
                for item in questions}


class CollectorEditorialTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "live.sqlite3"
        initialize(self.path)

    def event(self, slug, title, *, url=None, publisher="BBC News", hours=1, place=None, summary=""):
        row = dict(id=f"news-{slug}", title=title, summary=summary, category="Other", location=None,
                   lat=None, lon=None, url=url or f"https://bbc.com/{slug}", publisher=publisher,
                   occurred_at=stamp(now() - timedelta(hours=hours)), query=title)
        row.update(place or {})
        with database(self.path) as db:
            save_event(db, row)
        return row

    def test_source_accounts_excluded_without_dropping_fans(self):
        event = self.event("fixture", "Arsenal vs Lazio: scores from Rome")
        self.assertTrue(source_owned(event, {"url": "https://x.com/BBCNews/status/12345678"}))
        self.assertTrue(source_owned(event, {"url": "https://x.com/Arsenal/status/12345679"}))
        self.assertFalse(source_owned(event, {"url": "https://x.com/ArsenalFan/status/12345680"}))
        with database(self.path) as db:
            for post in ("Arsenal", "ArsenalFan"):
                save_reaction(db, dict(platform="x", source_id=post, event_id=event["id"],
                                      person_category="unknown", sentiment="neutral", reaction="We won the match.",
                                      url=f"https://x.com/{post}/status/12345679", posted_at=stamp(now())))
            self.assertEqual([row[0] for row in db.execute("SELECT source_id FROM reactions")], ["ArsenalFan"])
            db.execute("UPDATE reactions SET author_name='BBC News'")
        initialize(self.path)
        with database(self.path) as db:
            self.assertEqual(db.execute("SELECT analysis_method FROM reactions").fetchone()[0], "excluded")

    def test_event_stance_is_independent_of_parent_and_tone(self):
        event = self.event("attack", "Local authorities report a bombing")
        post = dict(platform="x", source_id="1", url="https://x.com/localreader/status/12345679",
                    posted_at=stamp(now()), reaction="The report is accurate. The attack was wrong.",
                    parent_text="The report is accurate.", event_id=event["id"], author_name="Local Reader",
                    person_category="unknown", sentiment="neutral", context_reviewed=1,
                    decision_context={"stance": "supports", "stance_target": "source_post"})
        with database(self.path) as db:
            save_reaction(db, post)
            reviewed_event, batch = pending_batch(db, 8, None, detailed=True)
        self.assertEqual(len(batch), 1)
        review_batch(self.path, FixedChoices(), reviewed_event, batch)
        with database(self.path) as db:
            stored = db.execute("SELECT decision_context,sentiment FROM reactions").fetchone()
            self.assertEqual(stored["sentiment"], "neutral")
            context = json.loads(stored["decision_context"])
            self.assertEqual((context["stance"], context["stance_target"]), ("opposes", "event"))
            self.assertEqual(context["source_post_stance"], "supports")
            self.assertEqual(context["stance_version"], 2)
            self.assertFalse(pending_batch(db, 8, None, detailed=True)[1])
        factual = FixedChoices().reactions(event, [post | {"text": "I agree the report is accurate."}])[0]
        self.assertEqual((factual["sentiment"], factual["decision_context"]["stance"]), ("neutral", "unclear"))

    def test_city_in_evidence_replaces_existing_country_pin(self):
        place = geotag("India reports new rail works", "The new railway station in Mumbai opened on Monday.")
        self.assertEqual(place["location"], "Mumbai, India")
        self.assertEqual(article_location("India announces an update", "Update published Monday.", "Mumbai, India")["location"], "India")
        event = self.event("rail", "India reports new rail works", place=named_location("India", None),
                           summary="The new railway station in Mumbai opened on Monday.")
        with database(self.path) as db:
            db.execute("INSERT INTO news_location_checks(event_id,revision) VALUES (?,1)", (event["id"],))
            rows = pending_locations(db, 8, False)
        class CountryModel:
            def news_locations(self, rows):
                return [{"country": "India", "place": None} for _ in rows]
        self.assertEqual(locate_batch(self.path, CountryModel(), rows), 1)
        with database(self.path) as db:
            self.assertEqual(db.execute("SELECT location FROM events").fetchone()[0], "Mumbai, India")
            self.assertFalse(pending_locations(db, 8, False))

    def test_tracking_removed_but_article_ids_and_distinct_fixtures_survive(self):
        tracked = "https://www.bbc.com/sport?id=123&at_medium=RSS&utm_source=feed&at_campaign=example"
        normalized = "https://bbc.co.uk/sport?id=123"
        self.assertNotIn("at_medium", canonical_article(tracked))
        self.assertEqual(article_key(tracked), article_key(normalized))
        self.assertNotEqual(article_key(tracked), article_key("https://bbc.com/sport?id=456"))
        original = self.event("legacy", "Coppa Italia: Arsenal vs Lazio live coverage", url=tracked, hours=3)
        different = self.event("other", "Coppa Italia: Arsenal vs Bologna live coverage", hours=2)
        report = "https://example.org/match?at_medium=RSS"
        self.assertTrue(conflicting_fixture(original["title"], different["title"]))
        self.assertFalse(compatible_subjects(original["title"], different["title"]))
        self.assertFalse(compatible_subjects("Coppa Italia preview and live score", "Coppa Italia live score and preview"))
        self.assertTrue(compatible_subjects(original["title"], "Lazio vs Arsenal: Coppa Italia highlights"))
        self.assertTrue(conflicting_fixture("AC Milan vs Lazio: live", "Inter Milan vs Lazio: live"))
        self.assertFalse(conflicting_fixture("New Orleans Pelicans vs. Los Angeles Lakers - 1st Quarter Highlights",
                                             "New Orleans Pelicans vs. Los Angeles Lakers - 1st Half Highlights"))
        with database(self.path) as db:
            db.execute("INSERT INTO event_stories VALUES (?,?)", (original["id"], original["id"]))
            db.execute("INSERT INTO event_stories VALUES (?,?)", (different["id"], original["id"]))
            db.execute("INSERT INTO event_reports VALUES (?,?,?,?,?)",
                       (report, original["id"], "Newcastle vs Chelsea: live coverage", "Fixture", stamp(now())))
        headlines(self.path, [dict(url=normalized, title=original["title"], category="Other",
                                   publisher="BBC News", page_age=stamp(now()))])
        class GenerousModel:
            def story_matches(self, pairs):
                return [True] * len(pairs)
        group_batch(self.path, GenerousModel(), 30)
        with database(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 3)
            self.assertEqual(story_id(db, different["id"]), different["id"])
            self.assertFalse(db.execute("SELECT 1 FROM event_reports WHERE url=?", (report,)).fetchone())
            self.assertEqual(story_id(db, news_event_id(article_key(report))), news_event_id(article_key(report)))


if __name__ == "__main__":
    unittest.main()

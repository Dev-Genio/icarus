import io
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from backend import reddit_discovery as discovery


class RedditDiscoveryTests(unittest.TestCase):
    def test_matches_entity_in_community_listing(self):
        rows = [
            {"id": "a1", "subreddit": "nba", "title": "Watch the latest match highlights"},
            {"id": "b2", "subreddit": "nba", "title": "Lakers at Pelicans post game thread"},
            {"id": "c3", "subreddit": "nba", "title": "Lakers roster"},
        ]
        with patch.object(discovery, "community_listing", return_value=rows):
            self.assertEqual(discovery.community_threads("nba", 0, ("lakers", "pelicans")), [
                "https://www.reddit.com/r/nba/comments/b2/",
                "https://www.reddit.com/r/nba/comments/c3/",
            ])

    def test_atom_feed_discovers_only_matching_reddit_links(self):
        xml = b"""<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title>Lakers post game</title><link href="https://www.reddit.com/r/nba/comments/a1/"/></entry>
          <entry><title>Other game</title><link href="https://www.reddit.com/r/nba/comments/b2/"/></entry>
          <entry><title>Lakers</title><link href="https://example.com/r/nba/comments/c3/"/></entry>
        </feed>"""
        with patch.object(discovery, "open_response", return_value=io.BytesIO(xml)):
            self.assertEqual(list(discovery.feed_threads("https://example.com", ("lakers",))),
                             ["https://www.reddit.com/r/nba/comments/a1/"])

    def test_exact_article_strips_tracking(self):
        clock = datetime(2026, 12, 3, tzinfo=UTC)
        name, search = next(discovery.thread_searches(
            {"title": "Lakers at Pelicans", "url": "https://example.com/story?utm_medium=rss"},
            clock - timedelta(days=7), clock))
        self.assertEqual(name, "reddit_article_index")
        with patch.object(discovery, "index_threads") as index:
            search()
        self.assertEqual(index.call_args.args[0]["url"], "https://example.com/story")
        self.assertEqual(index.call_args.args[0]["url_exact"], "true")

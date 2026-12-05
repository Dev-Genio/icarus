import unittest
from unittest.mock import Mock

from backend.reddit_relevance import relevant_browser_posts, unrelated_personal_thread


class BrowserRedditRelevanceTest(unittest.TestCase):
    def test_reviews_parent_thread_before_comments(self):
        event = {"title": "Why a cybersecurity scare sent bitcoin and other cryptocurrencies down sharply"}

        def comment(subreddit, thread, identity, title, text):
            return {
                "platform": "reddit",
                "url": f"https://www.reddit.com/r/{subreddit}/comments/{thread}/comment/{identity}/",
                "discussion_context": title,
                "text": text,
            }

        dating = comment("relationships", "abc", "one", "Should I Wait for Him or Should I Give Up?", "Move on.")
        spillover = comment("all", "def", "two", "How do I get back with my ex?", "Give it time.")
        first = comment("Bitcoin", "ghi", "three", "Bitcoin falls after cybersecurity scare", "I'm worried.")
        second = comment("Bitcoin", "ghi", "four", first["discussion_context"], "Same here.")
        untitled = comment("Bitcoin", "xyz", "five", "", "Bitcoin")
        x_post = {"platform": "x"}
        model = Mock()
        model.discussion_matches.return_value = [False, True]

        self.assertEqual(
            relevant_browser_posts(event, [dating, spillover, first, second, untitled, x_post], model),
            [first, second, x_post],
        )
        model.discussion_matches.assert_called_once_with(event, [
            {"headline": spillover["discussion_context"], "context": ""},
            {"headline": first["discussion_context"], "context": ""},
        ])

    def test_personal_subreddit_may_discuss_story(self):
        self.assertFalse(unrelated_personal_thread(
            "Netflix adapts Jo Bachay Hain San Samait Lo",
            "What do you think of Netflix adapting this?",
            "I read the book.",
            "https://www.reddit.com/r/relationships/comments/abc/comment/one/",
        ))

"""Relevance checks for Reddit comments captured from browser threads."""

from .keywords import STOP, key as normalized_title, words
from .reddit_backfill import comment_link

PERSONAL_ADVICE_SUBREDDITS = {
    "breakups", "dating", "dating_advice", "deadbedrooms", "exnocontact",
    "relationship_advice", "relationshipadvice", "relationships", "sex", "sexadvice",
}
GENERIC_TERMS = {"advice", "dating", "people", "relationship", "relationships", "sexual", "story"}


def unrelated_personal_thread(event_title, thread_title, text, url):
    """Catch personal-advice threads with no identifiable connection to the headline."""
    link = comment_link(url)
    if not link or not thread_title.strip():
        return False
    community = link[2].split("/")[2].casefold()
    if community not in PERSONAL_ADVICE_SUBREDDITS:
        return False
    anchors = {word.casefold() for word in words(event_title) if len(word) >= 4}
    evidence = {word.casefold() for word in words(f"{thread_title} {text}")}
    return not ((anchors - STOP - GENERIC_TERMS) & evidence)


def relevant_browser_posts(event, posts, model, cache=None, verified_threads=None):
    """Review each Reddit thread once per batch before reviewing its comments."""
    threads = {}
    candidates = []
    for post in posts:
        if post["platform"] != "reddit":
            candidates.append((None, post))
            continue
        link = comment_link(post["url"])
        if not link:
            continue
        thread_id = link[0]
        title = (post.get("discussion_context") or "").strip()
        if not title or unrelated_personal_thread(event["title"], title, post["text"], post["url"]):
            continue
        threads.setdefault(thread_id, title)
        candidates.append((thread_id, post))

    verified_threads = verified_threads or {}
    accepted = {None, *(thread_id for thread_id, title in threads.items()
                        if thread_id in verified_threads and normalized_title(title) == normalized_title(verified_threads[thread_id]))}
    cache = {} if cache is None else cache
    keys = {thread_id: (event.get("id"), event["title"], thread_id, title)
            for thread_id, title in threads.items()}
    accepted.update(thread_id for thread_id, key in keys.items() if cache.get(key))
    thread_ids = [thread_id for thread_id, key in keys.items() if key not in cache and thread_id not in accepted]
    for start in range(0, len(thread_ids), 12):
        batch = thread_ids[start:start + 12]
        evidence = [{"headline": threads[thread_id], "context": ""} for thread_id in batch]
        matches = model.discussion_matches(event, evidence)
        for thread_id, matched in zip(batch, matches, strict=True):
            cache[keys[thread_id]] = matched
            if matched:
                accepted.add(thread_id)
    return [post for thread_id, post in candidates if thread_id in accepted]

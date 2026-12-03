import argparse
import fcntl
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from .decisions import DecisionsBudgetReached, decision_config, decision_model
from .news import STOP_WORDS, article_key, canonical_article, geotag, news_event_id, reaction_query
from .search_index import search_expression
from .store import database, initialize, now, save_event, source_state, stamp, story_id
from .topics import event_topic

SOURCE = "Story grouping"
WORDS = re.compile(r"[^\W_]+")
NAMES = re.compile(r"(?<!\w)[A-Z][a-z]+(?:[-’'][A-Z]?[a-z]+)*(?:\s+[A-Z][a-z]+(?:[-’'][A-Z]?[a-z]+)*){1,3}(?!\w)")
NAMED_ENTITIES = {
    "ScoutOP": r"\b(?:sc[o0]ut\s*op|tanmay singh)\b",
    "Gautam Gambhir": r"\bGambhir\b",
    "Warren Buffett": r"\bBuffett\b",
    "Michael Caine": r"\bMichael Caine\b",
    "Bigg Boss": r"\bBigg Boss\b",
    "Love Gill": r"\bLove Gill\b",
    "Kaashvi": r"\bKaa?shvi\b",
}
NAME_PREFIXES = {"a", "an", "at", "as", "by", "for", "from", "in", "is", "it", "of", "on", "the", "to"}
GENERIC = {"World News", "Latest News", "Breaking News", "Related Posts", "Live Updates"}
COMMON = STOP_WORDS | {"says", "news", "watch", "latest", "live", "report", "reports", "update", "updates"}
DEATH = re.compile(r"\b(?:dead|dies|died|death|demise|obituary|passed away|muere|murió|fallece|gestorben|décède)\b", re.I)
PROPER_WORD = re.compile(r"(?<!\w)[A-Z][^\W\d_]+")
VERSUS = re.compile(r"\s+(?:v|vs\.?|versus)\s+", re.I)
GENERIC_SUBJECTS = COMMON | set(
    "coppa italia test match matches fixture fixtures live score scores highlights preview predictions "
    "cup trophy league championship tournament series final semifinal quarterfinal round season tickets "
    "today tonight latest team first second third fourth wins win beat beats defeats lose loses report "
    "update watch shocking breaking world how where when full official".split()
)


def tags_for(title):
    tags = {name for name, aliases in NAMED_ENTITIES.items() if re.search(aliases, title, re.I)}
    for match in NAMES.finditer(title):
        words = match[0].split()
        if words[0].casefold() in NAME_PREFIXES:
            words = words[1:]
        if len(words) < 2 or any(word.casefold() in NAME_PREFIXES for word in words):
            continue
        name = " ".join(words)
        if name not in GENERIC and not any(re.search(aliases, name, re.I) for aliases in NAMED_ENTITIES.values()):
            tags.add(name)
    return sorted(tags)[:8]


def terms(text):
    return {word for word in WORDS.findall(text.casefold()) if len(word) >= 3 and word not in COMMON}


def story_entities(title):
    known = {name.casefold() for name, aliases in NAMED_ENTITIES.items() if re.search(aliases, title, re.I)}
    return known | {word.casefold() for word in PROPER_WORD.findall(title)
                    if word.casefold() not in GENERIC_SUBJECTS}


def fixture_teams(title):
    sides = VERSUS.split(title, maxsplit=1)
    if len(sides) != 2:
        return set()
    left, right = sides
    left = re.split(r"[:|—–]|\s+-\s+", left)[-1]
    right = re.split(r"[:|—–,(]|\s+-\s+|\s+(?:live|highlights|preview|\d+(?:st|nd|rd|th))\b",
                     right, maxsplit=1, flags=re.I)[0]
    teams = []
    for part in (left, right):
        names = story_entities(part)
        if not names:
            return set()
        teams.append(frozenset(names))
    return set(teams)


def conflicting_fixture(left, right):
    a, b = fixture_teams(left), fixture_teams(right)
    if len(a) != 2 or len(b) != 2:
        return False
    # Match both sides in either order. A shortened team name can still be verified by the model.
    left_a, right_a = a
    left_b, right_b = b
    def same_team(first, second):
        return first <= second or second <= first

    return not ((same_team(left_a, left_b) and same_team(right_a, right_b))
                or (same_team(left_a, right_b) and same_team(right_a, left_b)))


def compatible_subjects(left, right):
    return bool(story_entities(left) & story_entities(right)) and not conflicting_fixture(left, right)


def repair_fixture_reports(db, cutoff):
    detached = [row for row in db.execute("""
        SELECT r.*, e.title AS root_title, e.url AS root_url, e.category
        FROM event_reports r JOIN events e ON e.id=r.event_id
        WHERE r.reported_at>=?
    """, (cutoff,)) if conflicting_fixture(row["title"], row["root_title"])]
    if not detached:
        return
    existing = {key for row in db.execute("SELECT url FROM events WHERE url IS NOT NULL")
                if (key := article_key(row["url"]))}
    for row in detached:
        url = canonical_article(row["url"])
        identity = article_key(url)
        if not identity or identity == article_key(row["root_url"]):
            continue
        if identity not in existing:
            place = {"location": None, "lat": None, "lon": None} | geotag(row["title"])
            save_event(db, dict(id=news_event_id(identity), title=row["title"], url=url, summary="",
                                publisher=row["publisher"], category=event_topic(row["title"], row["category"]),
                                occurred_at=row["reported_at"], query=reaction_query(row["title"]), **place))
            existing.add(identity)
        if url != row["url"] and db.execute("DELETE FROM trend_article_dates WHERE url=?", (row["url"],)).rowcount:
            db.execute("INSERT OR IGNORE INTO trend_article_dates VALUES (?)", (url,))
        db.execute("DELETE FROM event_reports WHERE url=? AND event_id=?", (row["url"], row["event_id"]))


def candidates_for(event, index, by_id, features):
    words, entities, timestamp = features[event["id"]]
    matches = Counter(other for word in words for other in index[word])
    ranked = []
    for other, overlap in matches.items():
        if overlap < 2 or other == event["id"]:
            continue
        article = by_id[other]
        if bool(DEATH.search(event["title"])) != bool(DEATH.search(article["title"])):
            continue
        other_words, other_entities, other_time = features[other]
        if (other_time, other) >= (timestamp, event["id"]) or timestamp - other_time > timedelta(days=3):
            continue
        fraction = overlap / min(len(words), len(other_words))
        same_entity = bool(entities & other_entities)
        if not same_entity or conflicting_fixture(event["title"], article["title"]):
            continue
        score = fraction + min(overlap, 8) * .08
        ranked.append((score, other_time, article))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [article for _, _, article in ranked[:4]]


def group_batch(path, model, limit, query=None):
    cutoff = stamp(now() - timedelta(days=10))
    with database(path) as db:
        db.execute("BEGIN IMMEDIATE")
        repair_fixture_reports(db, cutoff)
    with database(path) as db:
        rows = db.execute("""
            SELECT e.id,e.title,substr(e.summary,1,350) AS summary,e.occurred_at,e.url
            FROM events e WHERE e.id LIKE 'news-%' AND category!='Earthquakes' AND occurred_at>=?
        """, (cutoff,)).fetchall()
        known = {row[0]: row[1] for row in db.execute("SELECT event_id,story_id FROM event_stories")}
        counts = dict(db.execute("SELECT event_id,count(*) FROM reactions WHERE analysis_method!='excluded' GROUP BY event_id"))
        filter_ids = {row[0] for row in db.execute(
            "SELECT DISTINCT event_id FROM event_search WHERE event_search MATCH ?", (search_expression(query),)
        )} if query else None
    by_id = {row["id"]: dict(row) for row in rows}
    url_roots = {}
    for event in sorted(by_id.values(), key=lambda item: (item["occurred_at"], item["id"])):
        if identity := article_key(event["url"]):
            url_roots.setdefault(identity, event["id"])
    features = {}
    index = defaultdict(set)
    with database(path) as db:
        for event_id, root in list(known.items()):
            event, canonical = by_id.get(event_id), by_id.get(root)
            if (event and canonical and event_id != root
                    and article_key(event["url"]) != article_key(canonical["url"])
                    and conflicting_fixture(event["title"], canonical["title"])):
                db.execute("UPDATE event_stories SET story_id=event_id WHERE event_id=? AND story_id=?",
                           (event_id, root))
                known[event_id] = event_id
        for event_id, event in by_id.items():
            words = terms(event["title"])
            tags = tags_for(event["title"])
            features[event_id] = words, story_entities(event["title"]), datetime.fromisoformat(event["occurred_at"])
            if event_id not in known:
                db.executemany("INSERT OR IGNORE INTO event_story_tags VALUES (?, ?)", ((event_id, tag) for tag in tags))
            for word in words:
                index[word].add(event_id)
    pending = [event for event_id, event in by_id.items() if event_id not in known
               and (filter_ids is None or event_id in filter_ids)]
    pending.sort(key=lambda event: (counts.get(event["id"], 0) > 0, event["occurred_at"]), reverse=True)
    selected = pending[:limit]
    grouped = 0
    checked = 0
    for offset in range(0, len(selected), 6):
        batch = selected[offset:offset+6]
        pairs = []
        matches = defaultdict(list)
        for event in batch:
            original = url_roots.get(article_key(event["url"]))
            duplicate_root = known.get(original, original)
            if duplicate_root and duplicate_root != event["id"] and duplicate_root in by_id:
                matches[event["id"]].append(duplicate_root)
                continue
            roots = set()
            for candidate in candidates_for(event, index, by_id, features):
                root = known.get(candidate["id"], candidate["id"])
                if (root in by_id and root not in roots and
                        bool(DEATH.search(event["title"])) == bool(DEATH.search(by_id[root]["title"])) and
                        compatible_subjects(event["title"], by_id[root]["title"])):
                    roots.add(root)
                    pairs.append((event, by_id[root]))
        try:
            labels = model.story_matches(pairs)
        except DecisionsBudgetReached as exc:
            with database(path) as db:
                source_state(db, SOURCE, "degraded", str(exc))
            break
        for (event, candidate), match in zip(pairs, labels, strict=True):
            if match:
                matches[event["id"]].append(candidate["id"])
        with database(path) as db:
            db.execute("BEGIN IMMEDIATE")
            for event in batch:
                event_id = event["id"]
                options = matches[event_id]
                # A root that moved during this batch has not been compared directly.
                root = next((candidate for candidate in options if story_id(db, candidate) == candidate), event_id)
                db.execute("UPDATE event_stories SET story_id=? WHERE story_id=?", (root, event_id))
                db.execute("INSERT OR REPLACE INTO event_stories VALUES (?, ?)", (event_id, root))
                known[event_id] = root
                grouped += root != event_id
                checked += 1
    else:
        with database(path) as db:
            source_state(db, SOURCE, "connected", f"Checked {checked} headlines and grouped {grouped} as related coverage.")
    return checked, grouped


def collect_stories(path, limit=30, query=None, wait=False):
    token, url = decision_config()
    if not token and not url:
        return 0, 0
    with Path(path).with_suffix(".stories.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            return 0, 0
        return group_batch(path, decision_model(path, token, url), limit, query)


def main():
    parser = argparse.ArgumentParser(description="Group recent headlines into stories and tag people and entities.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--limit", type=int, default=90)
    parser.add_argument("--query")
    args = parser.parse_args()
    if args.limit < 1 or args.query and not search_expression(args.query):
        parser.error("Provide a positive limit and a searchable query.")
    logging.basicConfig(level=logging.INFO)
    initialize(args.db)
    checked, grouped = collect_stories(args.db, args.limit, args.query, wait=True)
    print(f"Checked {checked} headlines. Grouped {grouped} as related coverage.")


if __name__ == "__main__":
    main()

import argparse
import fcntl
import json
import logging
import re
from datetime import timedelta
from pathlib import Path

from .decisions import STANCE_VERSION, decision_config, decision_model
from .store import database, initialize, now, reaction_window, source_state, stamp, story_id

SOURCE = "Qwen reaction analysis"
DECISIONS_SOURCE = "OpenAI Decisions reaction analysis"
BATCH_SIZE = 8
X_HANDLE = re.compile(r"https://(?:x|twitter)\.com/([A-Za-z0-9_]+)/status/")


def review_batch(path, model, event, candidates):
    try:
        results = model.reactions(event, candidates)
    except ValueError:
        if len(candidates) == 1:
            raise
        half = len(candidates) // 2
        return (review_batch(path, model, event, candidates[:half])
                + review_batch(path, model, event, candidates[half:]))
    labels = {(row["platform"], row["source_id"]): row for row in results}
    method = model.method
    with database(path) as db:
        for item in candidates:
            identity = item["platform"], item["source_id"]
            label = labels.get(identity)
            if getattr(model, "detailed_reactions", False):
                if not label:
                    db.execute("""
                        UPDATE reactions SET analysis_method='excluded', context_reviewed=1
                        WHERE platform=? AND source_id=? AND event_id=?
                        AND json_extract(decision_context,'$.stance_version') IS NOT ?
                    """, (*identity, event["id"], STANCE_VERSION))
                    continue
                db.execute("""
                    UPDATE reactions SET sentiment=?, person_category=?, emotion=?, emotion_method=?, author_name=?,
                        context_reviewed=1, decision_context=?,
                        analysis_method=CASE WHEN analysis_method='curated_sample' THEN analysis_method ELSE ? END
                    WHERE platform=? AND source_id=? AND event_id=?
                    AND analysis_method!='excluded' AND json_extract(decision_context,'$.stance_version') IS NOT ?
                """, (label["sentiment"], label["person_category"], label["emotion"], method, item.get("author_name"),
                      json.dumps(label["decision_context"]), method, *identity, event["id"], STANCE_VERSION))
            elif label and item["context_reviewed"]:
                db.execute("""
                    UPDATE reactions SET emotion=?, emotion_method=?
                    WHERE platform=? AND source_id=? AND event_id=? AND emotion IS NULL
                """, (label["emotion"], method, *identity, event["id"]))
            elif label:
                db.execute("""
                    UPDATE reactions SET sentiment=?, person_category=?, sentiment_target=?, sentiment_reason=?,
                        emotion=?, emotion_method=?, context_reviewed=1,
                        analysis_method=CASE WHEN analysis_method='curated_sample' THEN analysis_method ELSE ? END
                    WHERE platform=? AND source_id=? AND event_id=? AND context_reviewed=0
                """, (label["sentiment"], label["person_category"], label.get("sentiment_target"),
                      label.get("sentiment_reason"), label["emotion"], method, method, *identity, event["id"]))
            else:
                db.execute("""
                    UPDATE reactions SET analysis_method='excluded', context_reviewed=1
                    WHERE platform=? AND source_id=? AND event_id=? AND context_reviewed=0
                """, (*identity, event["id"]))
    return len(candidates)


def pending_batch(db, limit, event_id, detailed=False):
    if event_id:
        event_id = story_id(db, event_id)
    time_filter, params = reaction_window(168, stamp(now() - timedelta(days=7)))
    fields = ("json_extract(r.decision_context,'$.stance_version') IS NOT ?" if detailed
              else "(r.context_reviewed=0 OR r.emotion IS NULL)")
    if detailed:
        params.append(STANCE_VERSION)
    missing = f"{time_filter} AND {fields} AND r.analysis_method NOT IN ('sample', 'excluded')"
    event = db.execute(f"""
        SELECT e.*, COALESCE(q.topic,e.category) AS reviewed_topic
        FROM reactions r JOIN events e ON e.id=r.event_id LEFT JOIN news_topics q ON q.event_id=e.id
        WHERE {missing} AND (? IS NULL OR e.id=? OR e.id IN (SELECT event_id FROM event_stories WHERE story_id=?))
        ORDER BY (r.decision_context IS NULL) DESC, r.posted_at DESC, e.id LIMIT 1
    """, [*params, event_id, event_id, event_id]).fetchone()
    if event is None:
        return None, []
    candidates = [dict(row) for row in db.execute(f"""
        SELECT platform, source_id, COALESCE(source_text,reaction) AS text, url, posted_at,
               discussion_context, context_reviewed, author_name, parent_text
        FROM reactions r WHERE {missing} AND event_id=?
        ORDER BY (decision_context IS NULL) DESC, posted_at DESC, source_id LIMIT ?
    """, [*params, event["id"], limit])]
    for post in candidates:
        if post["platform"] == "x" and not post["author_name"] and (match := X_HANDLE.match(post["url"] or "")):
            if match[1].lower() != "i":
                post["author_name"] = f"@{match[1]}"
    return dict(event) | {"category": event["reviewed_topic"]}, candidates


def review_reactions(path, limit=BATCH_SIZE, *, event_id=None, report=False):
    path = Path(path)
    openai_key, url = decision_config()
    if not openai_key and not url:
        return
    source = DECISIONS_SOURCE if openai_key else SOURCE
    with path.resolve().with_suffix(".sentiment.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if report else fcntl.LOCK_NB))
        except BlockingIOError:
            return
        checked = 0
        model = None
        while limit is None or checked < limit:
            size = BATCH_SIZE if limit is None else min(limit-checked, BATCH_SIZE)
            with database(path) as db:
                event, candidates = pending_batch(db, size, event_id, detailed=True)
            if not candidates:
                break
            try:
                if model is None:
                    model = decision_model(path, openai_key, url)
                checked += review_batch(path, model, event, candidates)
            except (OSError, ValueError, KeyError) as exc:
                with database(path) as db:
                    source_state(db, source, "degraded", "Reaction analysis paused. Pending reactions will be retried.")
                logging.warning("%s: %s", source, exc)
                if report:
                    raise
                return
            with database(path) as db:
                source_state(db, source, "connected", f"Reviewed {checked} reactions in this run. Model · {model.model}")
            if report:
                print(f"Reviewed {checked} reactions.", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Review reaction sentiment and emotion with the configured model.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--event")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("Set a positive limit.")
    initialize(args.db)
    review_reactions(args.db, args.limit, event_id=args.event, report=True)


if __name__ == "__main__":
    main()

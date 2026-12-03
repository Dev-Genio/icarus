import argparse
import fcntl
import logging
import os
from datetime import timedelta
from pathlib import Path

from .decisions import Decisions
from .model import DEFAULT_MODEL_URL, Qwen
from .store import database, initialize, now, source_state, stamp

SOURCE = "Qwen news topics"
BATCH_SIZE = 20
TOPIC_REVISION = 2


def pending_news(db, limit, *, reacted_only=False):
    return db.execute("""
        SELECT e.id, e.title, e.summary FROM events e
        LEFT JOIN news_topics q ON q.event_id = e.id
        WHERE e.id LIKE 'news-%' AND (q.revision IS NULL OR q.revision != ?)
          AND (? = 0 OR EXISTS (
              SELECT 1 FROM reactions r WHERE r.event_id=e.id AND r.posted_at>=?
              AND r.analysis_method NOT IN ('sample', 'excluded')
          ))
        ORDER BY CASE e.category WHEN 'Military & War' THEN 0 WHEN 'Sports' THEN 1 ELSE 2 END,
                 CASE q.topic WHEN 'Military & War' THEN 0 WHEN 'Sports' THEN 0 ELSE 1 END,
                 e.occurred_at DESC, e.id
        LIMIT ?
    """, (TOPIC_REVISION, reacted_only, stamp(now() - timedelta(days=7)), limit)).fetchall()


def categorize_batch(path, model, rows):
    try:
        topics = model.news_topics(rows)
    except ValueError:
        if len(rows) == 1:
            raise
        # Retry smaller groups if the model could not complete the entire response.
        half = len(rows) // 2
        categorize_batch(path, model, rows[:half])
        categorize_batch(path, model, rows[half:])
        return
    with database(path) as db:
        db.executemany("""
            INSERT INTO news_topics (event_id, topic, model, revision) VALUES (?, ?, ?, ?)
            ON CONFLICT(event_id) DO UPDATE SET topic=excluded.topic, model=excluded.model, revision=excluded.revision
        """, [(row["id"], topic, model.model, TOPIC_REVISION)
              for row, topic in zip(rows, topics, strict=True)])


def categorize_news(path, limit=BATCH_SIZE, *, report=False):
    path = Path(path)
    openai_key = os.environ.get("OPENAI_API_KEY")
    url = os.environ.get("PPI_MODEL_BASE_URL", DEFAULT_MODEL_URL)
    source = "OpenAI Decisions news topics" if openai_key else SOURCE
    if not openai_key and not url:
        with database(path) as db:
            source_state(db, SOURCE, "disabled", "Local Qwen is disabled.")
        return 0

    # A manual backfill and the scheduled worker share the queue.
    with path.resolve().with_suffix(".topics.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if report else fcntl.LOCK_NB))
        except BlockingIOError:
            return 0
        completed = 0
        model = None
        while limit is None or completed < limit:
            batch_size = BATCH_SIZE if limit is None else min(BATCH_SIZE, limit - completed)
            with database(path) as db:
                rows = pending_news(db, batch_size, reacted_only=bool(openai_key) and not report)
            if not rows:
                break
            try:
                if model is None:
                    model = Decisions(openai_key, path) if openai_key else Qwen(url)
                categorize_batch(path, model, rows)
            except (OSError, ValueError, KeyError) as exc:
                with database(path) as db:
                    source_state(db, source, "degraded", "Categorization paused. Pending articles will be retried.")
                logging.warning("%s: %s", source, exc)
                if report:
                    raise
                return completed
            completed += len(rows)
            update_progress(path, source, model.model)
            if report:
                print(f"Categorized {completed} news events in this run.", flush=True)
        return completed


def update_progress(path, source, model):
    with database(path) as db:
        done, total = db.execute("""
            SELECT COUNT(CASE WHEN q.revision = ? THEN 1 END), COUNT(*) FROM events e
            LEFT JOIN news_topics q ON q.event_id = e.id
            WHERE e.id LIKE 'news-%'
        """, (TOPIC_REVISION,)).fetchone()
        source_state(db, source, "connected", f"{done:,} of {total:,} news events categorized. Model · {model}")


def main():
    parser = argparse.ArgumentParser(description="Categorize stored news with the configured classifier.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("Set a positive limit.")
    initialize(args.db)
    categorize_news(args.db, args.limit, report=True)


if __name__ == "__main__":
    main()

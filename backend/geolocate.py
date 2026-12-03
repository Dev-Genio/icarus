import argparse
import fcntl
import logging
import os
from datetime import timedelta
from pathlib import Path

from .decisions import Decisions
from .model import DEFAULT_MODEL_URL, Qwen
from .news import named_location
from .store import database, initialize, now, source_state, stamp

SOURCE = "Qwen event locations"
BATCH_SIZE = 8


def pending_locations(db, limit, reacted_only):
    cutoff = stamp(now() - timedelta(days=7))
    return db.execute("""
        WITH activity AS (
            SELECT event_id, COUNT(*) AS total FROM reactions
            WHERE posted_at >= ? AND analysis_method NOT IN ('sample', 'excluded')
            GROUP BY event_id
        )
        SELECT e.id, e.title, e.summary, e.publisher FROM events e
        LEFT JOIN news_location_checks c ON c.event_id = e.id
        LEFT JOIN activity a ON a.event_id = e.id
        WHERE e.id LIKE 'news-%' AND (e.lat IS NULL OR e.lon IS NULL) AND c.event_id IS NULL
          AND (e.occurred_at >= ? OR a.total > 0) AND (? = 0 OR a.total > 0)
        ORDER BY COALESCE(a.total, 0) DESC, e.occurred_at DESC, e.id
        LIMIT ?
    """, (cutoff, cutoff, reacted_only, limit)).fetchall()


def locate_batch(path, model, rows):
    try:
        labels = model.news_locations(rows)
    except ValueError:
        if len(rows) == 1:
            raise
        half = len(rows) // 2
        return locate_batch(path, model, rows[:half]) + locate_batch(path, model, rows[half:])
    with database(path) as db:
        mapped = 0
        for row, label in zip(rows, labels, strict=True):
            place = named_location(label["country"], label["place"])
            if place:
                mapped += db.execute("""
                    UPDATE events SET location = :location, lat = :lat, lon = :lon
                    WHERE id = :id AND (lat IS NULL OR lon IS NULL)
                """, place | {"id": row["id"]}).rowcount
            db.execute("INSERT OR IGNORE INTO news_location_checks VALUES (?)", (row["id"],))
        return mapped


def locate_news(path, limit=BATCH_SIZE, *, reacted_only=None, report=False):
    path = Path(path)
    openai_key = os.environ.get("OPENAI_API_KEY")
    if reacted_only is None:
        reacted_only = bool(openai_key)
    url = os.environ.get("PPI_MODEL_BASE_URL", DEFAULT_MODEL_URL)
    source = "OpenAI Decisions event locations" if openai_key else SOURCE
    if not openai_key and not url:
        return
    with path.resolve().with_suffix(".locations.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if report else fcntl.LOCK_NB))
        except BlockingIOError:
            return
        checked, mapped = 0, 0
        model = None
        while limit is None or checked < limit:
            size = BATCH_SIZE if limit is None else min(BATCH_SIZE, limit - checked)
            with database(path) as db:
                rows = pending_locations(db, size, reacted_only)
            if not rows:
                break
            try:
                if model is None:
                    model = Decisions(openai_key, path) if openai_key else Qwen(url)
                mapped += locate_batch(path, model, rows)
            except (OSError, ValueError, KeyError) as exc:
                with database(path) as db:
                    source_state(db, source, "degraded", "Location analysis paused. Pending articles will be retried.")
                logging.warning("%s: %s", source, exc)
                if report:
                    raise
                return
            checked += len(rows)
            with database(path) as db:
                source_state(db, source, "connected", f"Located {mapped} of {checked} events in this run. Model · {model.model}")
            if report:
                print(f"Located {mapped} of {checked} checked events.", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Backfill approximate event locations with the configured classifier.")
    parser.add_argument("--db", type=Path, default=Path("data/live.sqlite3"))
    parser.add_argument("--reacted-only", action="store_true")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("Set a positive limit.")
    initialize(args.db)
    locate_news(args.db, args.limit, reacted_only=args.reacted_only, report=True)


if __name__ == "__main__":
    main()

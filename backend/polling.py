import fcntl
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .store import database, now, source_state, stamp


# The local model serves one request at a time. Space out background enrichment
# and let reaction collection and review run while that work is cooling down.
ENRICHMENT_INTERVALS = {"analysis": 120, "topics": 90, "locations": 120, "stories": 180}


def run_task(task, path, work):
    interval = ENRICHMENT_INTERVALS.get(task)
    if interval is None:
        return work(path)
    with Path(path).with_suffix(".enrichment.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        last_run = Path(path).with_suffix(f".{task}.last-run")
        try:
            if time.time() - last_run.stat().st_mtime < interval:
                return
        except FileNotFoundError:
            pass
        last_run.touch()
        return work(path)


def stop_worker(worker):
    if worker.poll() is not None:
        return
    try:
        os.killpg(worker.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    worker.wait()


def poll_once(path, tasks, ttl, stop):
    started = time.monotonic()
    started_at = stamp(now())
    deadline = started + ttl
    workers = {}
    outcomes = {}
    environment = {name: value for name, value in os.environ.items() if name != "DATABASE_URL"}
    try:
        for task in tasks:
            if stop.is_set():
                break
            workers[task] = subprocess.Popen(
                [sys.executable, "-m", "backend.polling", task, str(path)], start_new_session=True, env=environment
            )
        while workers and not stop.is_set():
            for task, worker in list(workers.items()):
                if worker.poll() is not None:
                    outcomes[task] = ("connected", f"Started {started_at}. Finished in {time.monotonic() - started:.1f}s.") if worker.returncode == 0 else (
                        "error", f"Worker exited with status {worker.returncode}.")
                    workers.pop(task)
            remaining = deadline - time.monotonic()
            if not workers or remaining <= 0:
                break
            stop.wait(min(0.1, remaining))
    finally:
        for task, worker in workers.items():
            finished = worker.poll() is not None
            stop_worker(worker)
            if not stop.is_set():
                if finished and worker.returncode == 0:
                    outcomes[task] = ("connected", f"Started {started_at}. Finished in {time.monotonic() - started:.1f}s.")
                else:
                    outcomes[task] = ("degraded", f"Started {started_at}. Poll exceeded its {ttl:g}-second TTL.")
    if not stop.is_set():
        with database(path) as db:
            for task, (state, detail) in outcomes.items():
                if state != "connected":
                    logging.warning("%s poll: %s", task, detail)
                source_state(db, {"headlines": "Events poll", "reactions": "Reactions poll",
                                  "trends": "Regional trends poll", "analysis": "Model poll", "topics": "News topics poll",
                                  "locations": "News locations poll", "sentiment": "Sentiment review poll",
                                  "social": "Public Reddit and X poll", "stories": "Story grouping poll",
                                  "translations": "Headline translation poll"}[task], state, detail)


def poll_loop(path, tasks, interval, ttl, stop):
    while not stop.is_set():
        started = time.monotonic()
        try:
            poll_once(path, tasks, ttl, stop)
        except Exception:
            logging.exception("Polling %s failed.", ", ".join(tasks))
        stop.wait(max(0, interval - (time.monotonic() - started)))


def run_once(path, ttl):
    stop = threading.Event()
    poll_once(path, ("headlines",), ttl, stop)
    poll_once(path, ("trends",), 100, stop)
    poll_once(path, ("reactions",), ttl, stop)
    poll_once(path, ("analysis",), 300, stop)
    poll_once(path, ("topics",), 180, stop)
    poll_once(path, ("locations",), 120, stop)
    poll_once(path, ("sentiment",), 120, stop)
    poll_once(path, ("social",), 150, stop)
    poll_once(path, ("stories",), 120, stop)
    poll_once(path, ("translations",), 180, stop)


if __name__ == "__main__":
    from .categorize import categorize_news
    from .collector import analyze, collect_headlines
    from .geolocate import locate_news
    from .public_reactions import collect_public_reactions
    from .public_social import collect_public_social
    from .sentiment import review_reactions
    from .stories import collect_stories
    from .translation import collect_translations
    from .trends import collect_trends

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    task, path = sys.argv[1:]
    work = {"headlines": collect_headlines, "trends": collect_trends, "reactions": collect_public_reactions,
     "analysis": analyze, "topics": categorize_news, "locations": locate_news, "sentiment": review_reactions,
     "social": lambda db: collect_public_social(db, limit=2), "stories": collect_stories, "translations": collect_translations}[task]
    run_task(task, path, work)

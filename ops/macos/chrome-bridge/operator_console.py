"""Read-only live console for the local Icarus collector."""

import argparse
import json
import os
import sqlite3
import statistics
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

APP = Path(os.environ.get("ICARUS_APP_DIR", "/Library/Application Support/Icarus"))
METRICS = APP / "logs/operator-metrics.jsonl"


def read_db(clock):
    uri = (APP / "data/live.sqlite3").as_uri()
    cutoff = (clock - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
    for options in ("?mode=ro", "?mode=ro&immutable=1"):
        try:
            with sqlite3.connect(uri + options, uri=True, timeout=0.5) as db:
                def count(query, args=()):
                    return db.execute(query, args).fetchone()[0]

                stats = {
                    "events": count("SELECT count(*) FROM events WHERE id LIKE 'news-%'"),
                    "reports": count("SELECT count(*) FROM event_reports"),
                    "recent_reports": count("SELECT count(*) FROM event_reports WHERE reported_at>=?", (cutoff,)),
                    "publishers": count("SELECT count(DISTINCT publisher) FROM event_reports WHERE reported_at>=?", (cutoff,)),
                    "threads": count("SELECT count(DISTINCT url) FROM event_discussion_links"),
                    "reactions": count("SELECT count(*) FROM reactions WHERE analysis_method <> 'excluded'"),
                    "recent_reactions": count("SELECT count(*) FROM reactions WHERE posted_at>=? AND analysis_method <> 'excluded'", (cutoff,)),
                    "feeds": count("SELECT count(*) FROM feed_validators"),
                    "translations": db.execute("SELECT language,count(*) FROM nmt_title_translations GROUP BY language ORDER BY language").fetchall(),
                    "translated_titles": count("SELECT count(DISTINCT original) FROM nmt_title_translations"),
                    "latest_news": count("SELECT max(reported_at) FROM event_reports"),
                    "sources": db.execute("""
                        SELECT source,state,detail FROM source_state
                        WHERE source IN ('Headline translations','Headline translation poll',
                                        'Public Reddit and X collection','Public Reddit and X poll','Events poll')
                        ORDER BY source
                    """).fetchall(),
                    "snapshot": options.endswith("immutable=1"),
                }
                return stats
        except sqlite3.Error as error:
            last_error = error
    raise last_error


def read_metrics(clock):
    try:
        with METRICS.open("rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 512_000))
            if size > 512_000:
                stream.readline()
            lines = stream.readlines()
    except OSError:
        return []
    values = []
    cutoff = clock - timedelta(hours=1)
    for line in lines:
        try:
            item = json.loads(line)
            if datetime.fromisoformat(item["at"]) >= cutoff:
                values.append(item)
        except (ValueError, KeyError, TypeError):
            continue
    return values


def processes():
    output = subprocess.run(["/bin/ps", "-axo", "command="], capture_output=True, text=True, check=True).stdout
    return Counter(line.split(" -m backend.polling ", 1)[1].split()[0]
                   for line in output.splitlines()
                   if " -m backend.polling " in line and "python" in line.lower())


def screen():
    clock = datetime.now(UTC)
    print("ICARUS  /  LOCAL OPERATIONS")
    print(clock.astimezone().strftime("%d %b %Y  %H:%M:%S %Z"))
    try:
        db = read_db(clock)
    except sqlite3.Error as error:
        print(f"Database unavailable — {error}")
        return
    pages = read_metrics(clock)
    scans = [row for row in pages if row.get("kind") == "chrome_scan"]
    reviews = [row for row in pages if row.get("kind") == "chrome_review"]
    model = [row for row in pages if row.get("kind") == "qwen"]
    timed = [row for row in model if isinstance(row.get("completion_tokens"), int)
             and row["completion_tokens"] > 0 and row.get("seconds", 0) > 0]
    try:
        translation_workers = str(processes()["translations"])
    except (OSError, subprocess.SubprocessError):
        translation_workers = "unknown"

    print(f"\nDATA{'  [checkpointed database]' if db['snapshot'] else ''}")
    print(f"  {db['events']:,} stories   {db['reports']:,} publisher articles   {db['reactions']:,} saved reactions")
    print(f"  Past 24 h  {db['recent_reports']:,} articles from {db['publishers']:,} publishers   {db['recent_reactions']:,} reactions by posted time")
    print(f"  {db['feeds']:,} tracked feed URLs   {db['threads']:,} distinct verified discussion URLs")
    print(f"  Latest article time  {db['latest_news'] or 'unavailable'}")

    pairs = sum(total for _, total in db["translations"])
    print("\nTRANSLATIONS")
    print(f"  {translation_workers} active worker(s)   {pairs:,} cached translations   "
          f"{db['translated_titles']:,} distinct headlines   {len(db['translations'])} languages with cached results")
    if db["translations"]:
        print("  " + "   ".join(f"{language} {total:,}" for language, total in db["translations"]))

    print("\nCHROME  /  PAST HOUR")
    if scans:
        totals = Counter()
        for row in scans:
            totals.update({key: row.get(key, 0) for key in
                           ("pages_opened", "pages_read", "pages_blocked", "reaction_candidates", "hashtags")})
        print(f"  {totals['pages_opened']:,} URL visits   {totals['pages_read']:,} with results   {totals['pages_blocked']:,} blocked")
        print(f"  {totals['reaction_candidates']:,} reaction candidates   {totals['hashtags']:,} hashtag observations")
    else:
        print("  URL counters awaiting a scan from extension 0.2.4.")
    if reviews:
        print(f"  {sum(row['reviewed'] for row in reviews):,} reviewed   {sum(row['saved'] for row in reviews):,} saved")

    print("\nQWEN  /  PAST HOUR")
    if timed:
        latest = timed[-1]
        median = statistics.median(row["completion_tokens"] / row["seconds"] for row in timed)
        print(f"  {latest['completion_tokens'] / latest['seconds']:.1f} output tok/s last   {median:.1f} median   {len(timed)} measured requests")
        print(f"  Last  {latest['task']}   {latest['completion_tokens']} output tokens   {latest['seconds']:.1f}s elapsed")
    else:
        print(f"  {len(model)} requests recorded. Waiting for a response with token usage.")
    if db["sources"]:
        print("\nCOLLECTOR")
        for source, state, detail in db["sources"]:
            print(f"  {source}  [{state}]  {detail}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Show one snapshot.")
    parser.add_argument("--interval", type=float, default=5, help="Refresh in seconds.")
    args = parser.parse_args()
    if args.interval < 2:
        parser.error("Use a refresh interval of at least 2 seconds.")
    try:
        while True:
            if sys.stdout.isatty() and not args.once:
                print("\x1b[2J\x1b[H", end="")
            screen()
            if args.once or not sys.stdout.isatty():
                break
            print("\nCtrl-C to close")
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

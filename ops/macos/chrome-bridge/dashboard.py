"""Read-only status data for the loopback Icarus dashboard."""
import sqlite3
import statistics
import subprocess
from collections import Counter
from datetime import UTC, datetime, timedelta

from operator_console import APP, processes, read_db, read_metrics


def percentile(values, fraction):
    return statistics.quantiles(values, n=100, method="inclusive")[round(fraction * 100) - 1] if len(values) > 1 else (
        values[0] if values else None)


def hourly_activity(clock, checkpointed):
    current = clock.replace(minute=0, second=0, microsecond=0)
    hours = [(current - timedelta(hours=offset)).isoformat() for offset in range(23, -1, -1)]
    cutoff = hours[0]
    uri = (APP / "data/live.sqlite3").as_uri() + "?mode=ro"
    if checkpointed:
        uri += "&immutable=1"
    with sqlite3.connect(uri, uri=True, timeout=0.5) as db:
        articles = dict(db.execute("""
            SELECT substr(reported_at,1,13), count(*) FROM event_reports
            WHERE reported_at>=? GROUP BY 1
        """, (cutoff,)))
        reactions = Counter()
        platforms = Counter()
        for hour, platform, count in db.execute("""
            SELECT substr(posted_at,1,13), platform, count(*) FROM reactions
            WHERE posted_at>=? AND analysis_method!='excluded' GROUP BY 1,2
        """, (cutoff,)):
            reactions[hour] += count
            platforms[platform] += count
    return dict(hours=[dict(at=hour, articles=articles.get(hour[:13], 0), reactions=reactions[hour[:13]]) for hour in hours],
                platforms=platforms.most_common())


def console_status():
    clock = datetime.now(UTC)
    data = read_db(clock)
    activity = hourly_activity(clock, data["snapshot"])
    metrics = read_metrics(clock)
    scans = [row for row in metrics if row.get("kind") == "chrome_scan"]
    reviews = [row for row in metrics if row.get("kind") == "chrome_review"]
    queue_busy = sum(row.get("kind") == "chrome_queue_busy" for row in metrics)
    generations = [row for row in metrics if row.get("kind") == "qwen"]
    chrome = {
        key: sum(row.get(key, 0) for row in scans) if scans else None
        for key in ("pages_opened", "pages_read", "pages_blocked", "reaction_candidates", "hashtags")
    }
    chrome["queue_busy"] = queue_busy
    chrome.update({key: sum(row.get(key, 0) for row in reviews) if reviews else None
                   for key in ("reviewed", "saved")})
    samples = []
    for row in generations:
        tokens, seconds = row.get("completion_tokens"), row.get("seconds", 0)
        if not isinstance(tokens, int) or tokens < 1 or seconds <= 0:
            continue
        generation = row.get("generation_seconds") or 0
        samples.append(dict(
            at=row["at"], task=row["task"], tokens=tokens, seconds=seconds,
            first=row.get("first_token_seconds"),
            rate=(tokens - 1) / generation if tokens > 1 and generation >= 0.25 else None,
            effective=tokens / seconds,
        ))
    rates = [row["rate"] for row in samples if row["rate"] is not None]
    first_times = [row["first"] for row in samples if row["first"] is not None]
    try:
        workers = processes()["translations"]
    except (OSError, subprocess.SubprocessError):
        workers = None
    return dict(at=clock.isoformat(), data=data, chrome=chrome, activity=activity, translation_workers=workers,
                model=dict(requests=len(generations), samples=samples, median=percentile(rates, .5),
                           first_p50=percentile(first_times, .5),
                           latency_p95=percentile([row["seconds"] for row in samples], .95)))

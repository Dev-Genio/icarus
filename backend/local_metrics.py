"""Small append-only local metrics for the Icarus operator console."""
import json
import os
from datetime import UTC, datetime
from pathlib import Path

METRICS = Path(os.environ.get("ICARUS_APP_DIR", "/Library/Application Support/Icarus")) / "logs/operator-metrics.jsonl"


def record(kind, **fields):
    try:
        line = json.dumps(dict(at=datetime.now(UTC).isoformat(), kind=kind, **fields)) + "\n"
        with METRICS.open("ab", buffering=0) as stream:
            stream.write(line.encode())
    except OSError:
        # Metrics must never stop collection.
        pass

#!/bin/bash
# Run on the source Mac. Writes encrypted payload files beside this script.
set -euo pipefail
umask 077

if [[ "$#" -ne 2 ]]; then
    echo "Usage: ./refresh-private.sh /path/to/source-project /path/to/icarus-unlock-key.txt" >&2
    exit 1
fi
bundle="$(cd -- "$(dirname -- "$0")" && pwd)"
project="$(cd -- "$1" && pwd)"
key="$(cd -- "$(dirname -- "$2")" && pwd)/$(basename -- "$2")"
python="${ICARUS_PYTHON:-$project/.venv/bin/python}"
[[ -s "$key" && -f "$project/.env" && -f "$project/data/live.sqlite3" ]]

private="$(/usr/bin/mktemp -d "${TMPDIR:-/tmp}/icarus-export.XXXXXX")"
trap '/bin/rm -rf -- "$private"' EXIT

"$python" - "$project" "$private" <<'PY'
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path

project, stage = (Path(value) for value in sys.argv[1:])
env_result = subprocess.run(
    ["/bin/bash", "-c", 'set -a; source "$1" && /usr/bin/env -0', "icarus-env", str(project / ".env")],
    env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
)
if env_result.returncode:
    sys.exit("Could not read the source environment file.")
settings = dict(entry.split("=", 1) for entry in env_result.stdout.decode().split("\0") if "=" in entry)
settings = {name: value for name, value in settings.items() if name.startswith(
    ("PPI_", "ICARUS_", "OPENAI_", "REDDIT_", "X_", "BRAVE_")
) or name == "DATABASE_URL"}
if not settings.get("DATABASE_URL") or not settings.get("OPENAI_API_KEY"):
    sys.exit("Source configuration must include DATABASE_URL and OPENAI_API_KEY.")
settings.update(PPI_MODEL_BASE_URL="", PPI_PLAYWRIGHT="0")
settings.pop("PPI_STREAMS", None)
settings.setdefault("PPI_DECISIONS_DAILY_CALLS", "60")
settings.setdefault("PPI_DECISIONS_HOURLY_CALLS", "5")
settings.setdefault("PPI_DECISIONS_DAILY_NEWS_CALLS", "12")
(stage / ".env").write_text("".join(f"{key}={shlex.quote(value)}\n" for key, value in sorted(settings.items())))

source = project / "data" / "live.sqlite3"
with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as live:
    with sqlite3.connect(stage / "live.sqlite3") as snapshot:
        live.backup(snapshot)
        if snapshot.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            sys.exit("SQLite snapshot integrity check failed.")
        for table in ("events", "reactions"):
            print(f"Snapshot includes {snapshot.execute(f'SELECT count(*) FROM {table}').fetchone()[0]:,} {table}.")
PY

/usr/bin/tar -czf - -C "$private" .env live.sqlite3 | \
    /usr/bin/openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 -pass "file:$key" \
    -out "$private/private.tar.gz.enc"
"$python" - "$bundle/verify-payload.py" "$private" "$key" <<'PY'
import runpy
import sys
from pathlib import Path

stage, key = Path(sys.argv[2]), Path(sys.argv[3])
digest = runpy.run_path(sys.argv[1])["payload_digest"]
(stage / "private.tar.gz.hmac").write_text(digest(stage / "private.tar.gz.enc", key.read_bytes().splitlines()[0]) + "\n")
PY
/bin/mv -f "$private/private.tar.gz.enc" "$private/private.tar.gz.hmac" "$bundle/"

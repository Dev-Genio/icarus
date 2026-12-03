#!/bin/bash
set -euo pipefail
umask 077

bundle="$(cd -- "$(dirname -- "$0")" && pwd)"
destination='/Library/Application Support/Icarus'
service='com.dev-genio.icarus'
plist="/Library/LaunchDaemons/$service.plist"
python="${ICARUS_PYTHON:-$(command -v python3 || true)}"

if [[ "$OSTYPE" != darwin* || "$EUID" -eq 0 || "$#" -ne 1 || -z "$python" ]]; then
    echo "Run as a macOS administrator (without sudo): ./install.sh /path/to/icarus-unlock-key.txt" >&2
    echo "Python 3.11–3.14 is required. Set ICARUS_PYTHON to its full path if needed." >&2
    exit 1
fi
"$python" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 14) else "Use Python 3.11–3.14.")'

if [[ -e "$destination/.env" || -e "$destination/data/live.sqlite3" || -e "$plist" ]]; then
    echo "An Icarus installation already exists. See HANDOFF.md for updating it without replacing its data." >&2
    exit 1
fi

"$python" "$bundle/verify-payload.py" "$bundle/private.tar.gz.enc" "$1" "$bundle/private.tar.gz.hmac"
private="$(/usr/bin/mktemp -d "${TMPDIR:-/tmp}/icarus-install.XXXXXX")"
trap '/bin/rm -rf -- "$private"' EXIT
/usr/bin/openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 \
    -pass "file:$1" -in "$bundle/private.tar.gz.enc" | /usr/bin/tar -xzf - -C "$private"
"$python" - "$private/live.sqlite3" <<'PY'
import sqlite3
import sys
from pathlib import Path

with sqlite3.connect(Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True) as db:
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        sys.exit("The transfer database failed its integrity check.")
    for table in ("events", "reactions"):
        print(f"{db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]:,} {table} in the snapshot")
PY

account="$(/usr/bin/id -un)"
group="$(/usr/bin/id -gn)"
sudo /usr/bin/install -d -m 700 -o "$account" -g "$group" "$destination"
cd -- "$destination"
/bin/mkdir -p data logs
/usr/bin/ditto "$bundle/app" "$destination"
/bin/chmod 700 "$destination" data logs
/usr/bin/install -m 700 "$bundle/run-collector.sh" "$destination/run-collector.sh"
"$python" -m venv .venv
"./.venv/bin/python" -m pip install --disable-pip-version-check -r requirements.txt vaderSentiment==3.3.2 certifi

"$python" - "$private/collector.plist" "$destination" "$account" "$service" <<'PY'
import plistlib
import sys
from pathlib import Path

destination, account, service = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
with open(sys.argv[1], "wb") as handle:
    plistlib.dump({
        "Label": service,
        "ProgramArguments": [str(destination / "run-collector.sh")],
        "UserName": account,
        "WorkingDirectory": str(destination),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "ExitTimeOut": 45,
        "StandardOutPath": str(destination / "logs/collector.log"),
        "StandardErrorPath": str(destination / "logs/collector-error.log"),
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    }, handle)
PY
/usr/bin/plutil -lint "$private/collector.plist"
# Keep the launchd definition outside /Library/LaunchDaemons until cutover.
/usr/bin/install -m 644 "$private/collector.plist" "$destination/collector.plist"
/usr/bin/install -m 600 "$private/live.sqlite3" data/live.sqlite3
/usr/bin/install -m 600 "$private/.env" .env
echo "Staged at $destination. The collector has not started."
echo "At cutover, stop the old publisher first, then run:"
echo "  sudo install -m 644 -o root -g wheel \"$destination/collector.plist\" \"$plist\""
echo "  sudo launchctl enable system/$service"
echo "  sudo launchctl bootstrap system \"$plist\""

#!/bin/bash
set -euo pipefail

ops="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$ops/../.." && pwd)"
app="${ICARUS_APP_DIR:-/Library/Application Support/Icarus}"
bridge="$app/chrome-bridge"
extension="$app/chrome-extension"
python="$app/.venv/bin/python"
label="com.dev-genio.icarus-chrome"
domain="gui/$(id -u)"
agents="$HOME/Library/LaunchAgents"
plist="$agents/$label.plist"

if [[ ! -x "$python" || ! -f "$app/backend/local_metrics.py" || ! -f "$app/.env" ]]; then
  echo "Update the installed Icarus collector from this checkout first." >&2
  exit 1
fi

umask 077
mkdir -p "$bridge" "$extension" "$agents"
for name in bridge.py dashboard.py dashboard.html dashboard.js dashboard.css operator_console.py tag_explorer.py run.sh; do
  install -m 600 "$ops/chrome-bridge/$name" "$bridge/$name"
done
for name in manifest.json panel.html panel.js worker.js; do
  install -m 600 "$ops/chrome-extension/$name" "$extension/$name"
done
for name in cormorant-garamond.woff2 source-sans-3.woff2; do
  install -m 600 "$repo/frontend/src/fonts/$name" "$bridge/$name"
done
install -m 600 "$repo/frontend/src/art/icarus-engraving.jpg" "$bridge/icarus-engraving.jpg"

"$python" - "$app" "$plist" "$label" <<'PY'
import json
import os
import plistlib
import secrets
import sys
from pathlib import Path

app, plist, service = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
bridge = app / "chrome-bridge"
token = bridge / "token"
try:
    with token.open("x") as handle:
        handle.write(secrets.token_urlsafe(32))
except FileExistsError:
    pass
os.chmod(token, 0o600)
config = app / "chrome-extension" / "bridge-config.js"
config.write_text("const BRIDGE_TOKEN = " + json.dumps(token.read_text().strip()) + ";\n")
os.chmod(config, 0o600)

with plist.open("wb") as handle:
    plistlib.dump(dict(
        Label=service, ProgramArguments=["/bin/bash", str(bridge / "run.sh"), str(app)],
        RunAtLoad=True, KeepAlive=True, StandardOutPath=str(bridge / "bridge.log"),
        StandardErrorPath=str(bridge / "bridge.log"),
    ), handle)
PY

if launchctl print "$domain/$label" >/dev/null 2>&1; then
  launchctl bootout "$domain/$label"
fi
launchctl bootstrap "$domain" "$plist"
printf 'Dashboard: http://127.0.0.1:18746/console\nChrome extension folder: %s\n' "$extension"

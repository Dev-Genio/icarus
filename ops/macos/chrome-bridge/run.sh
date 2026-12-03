#!/bin/bash
set -euo pipefail
app="$1"
cd "$app"
set -a
. ./.env
set +a
export ICARUS_APP_DIR="$app"
exec ./.venv/bin/python "$app/chrome-bridge/bridge.py"

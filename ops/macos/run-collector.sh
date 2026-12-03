#!/bin/bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
set -a
source ./.env
set +a
export SSL_CERT_FILE="$("./.venv/bin/python" -m certifi)"
exec "./.venv/bin/python" -m backend.server --live --host 127.0.0.1 --port "${ICARUS_PORT:-8000}"

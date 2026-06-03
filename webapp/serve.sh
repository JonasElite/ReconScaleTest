#!/usr/bin/env bash
# Startet das lokale Reconciliation-Dashboard.
#   bash webapp/serve.sh [PORT]
# Danach im Browser oeffnen:  http://localhost:8000
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${1:-8000}"

python3 -m pip install --quiet -r "$HERE/../reconscale/requirements.txt"
exec python3 "$HERE/server.py" "$PORT"

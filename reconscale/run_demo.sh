#!/usr/bin/env bash
# End-to-End Scale-Demo: Abhaengigkeiten -> 10 Mio. Datensaetze -> Abgleich.
# Alles lokal, ohne Server. Aufruf:  bash run_demo.sh [ROWS]
set -euo pipefail

ROWS="${1:-10000000}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="$HERE/../data"
OUT="$HERE/../output"

echo "==> Installiere Abhaengigkeiten"
python3 -m pip install --quiet -r "$HERE/requirements.txt"

echo "==> Generiere $ROWS synthetische Datensaetze"
python3 "$HERE/generate_data.py" --rows "$ROWS" --outdir "$DATA"

echo "==> Fuehre Reconciliation aus"
python3 "$HERE/reconcile.py" --datadir "$DATA" --outdir "$OUT"

echo "==> Fertig. Ergebnisse in: $OUT"

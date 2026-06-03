"""
Parser fuer die echte Kunden-Excel (DEPS Output INT 24 comparison_Test.xlsx).

Bringt die vier relevanten Sheets in genau das Parquet-Format, das auch der
Generator erzeugt -> dieselbe Engine (reconcile.py) laeuft unveraendert auf
echten UND synthetischen Daten. Das ist die Bruecke vom realen (kleinen)
Datensatz zum 10-Mio-Scale-Demo.

  Flow A (DLA):
    Soll  = 'CPS INT 24 (To Pay)'   -> expected_dla.parquet
    Ist   = 'DLA DEPS (Actually Paid)' -> actual_dla.parquet
  Flow B (SP):
    Soll  = 'SP DEPS (To Pay)'      -> expected_sp.parquet
    Ist   = 'HBS01 (Actually Paid)' -> actual_hbs_components.parquet

Match-Schluessel = blanke NINO (erstes Token des BACS-Feldes 9L), z. B.
'YX111110A DWP DLA' -> 'YX111110A'.

Beispiel:
    python parse_real_excel.py \
        --excel "../DEPS Output INT 24 comparison_Test.xlsx" \
        --outdir ../data_real
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import openpyxl
import pyarrow as pa
import pyarrow.parquet as pq

# Fixed-width Schema fuer 'CPS INT 24' (aus parseCPSINT24 1.py)
_CPS_SCHEMA = [
    ("dest_sort_code", 6), ("dest_account", 8), ("account_type", 1),
    ("transaction_code", 2), ("orig_sort_code", 6), ("orig_account", 8),
    ("free_format", 4), ("amount", 11), ("user_name", 18),
    ("user_reference", 18), ("account_name", 18), ("bacs_day", 6),
]
_PAYMENT_LINE = re.compile(r"^\d{6}")


def _nino(text: str) -> str:
    """Erstes Token als blanke NINO."""
    return str(text).strip().split()[0]


def _write(path: Path, table: pa.Table) -> None:
    pq.write_table(table, path, compression="zstd")
    print(f"  {path.name}: {table.num_rows:,} Zeilen")


def _rows(ws, skip: int):
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if i < skip:
            continue
        yield row


def parse_dla(wb, outdir: Path) -> None:
    """DLA DEPS (Actually Paid): Tabellenkopf in Zeile 3, Daten ab Zeile 4."""
    ws = wb["DLA DEPS (Actually Paid)"]
    keys, amounts = [], []
    for row in _rows(ws, skip=3):
        bacs, amount = row[1], row[3]
        if bacs is None or amount is None:
            continue
        keys.append(_nino(bacs))
        amounts.append(int(amount))
    _write(outdir / "actual_dla.parquet",
           pa.table({"match_key": keys, "amount_actual": amounts}))


def parse_cps(wb, outdir: Path) -> None:
    """CPS INT 24 (To Pay): einspaltige Fixed-Width-Zahlungssaetze."""
    ws = wb["CPS INT 24 (To Pay)"]
    keys, amounts = [], []
    for row in ws.iter_rows(values_only=True):
        line = row[0]
        if line is None or not _PAYMENT_LINE.match(str(line)):
            continue
        line = str(line)
        pos, rec = 0, {}
        for col, width in _CPS_SCHEMA:
            rec[col] = line[pos:pos + width].strip()
            pos += width
        if not rec["amount"]:
            continue
        keys.append(_nino(rec["user_name"]))
        amounts.append(int(rec["amount"]))
    _write(outdir / "expected_dla.parquet",
           pa.table({"match_key": keys, "amount_expected": amounts}))


def parse_sp(wb, outdir: Path) -> None:
    """SP DEPS (To Pay): wie DLA, Schluessel = NINO aus Bacs Field 9L."""
    ws = wb["SP DEPS (To Pay)"]
    keys, amounts = [], []
    for row in _rows(ws, skip=3):
        bacs, amount = row[1], row[3]
        if bacs is None or amount is None:
            continue
        keys.append(_nino(bacs))
        amounts.append(int(round(float(amount))))
    _write(outdir / "expected_sp.parquet",
           pa.table({"match_key": keys, "amount_expected": amounts}))


def parse_hbs(wb, outdir: Path) -> None:
    """HBS01 (Actually Paid): CLN-Kopf setzt NINO, CMP liefert Komponenten."""
    ws = wb["HBS01 (Actually Paid)"]
    keys, amounts = [], []
    current = None
    for row in ws.iter_rows(values_only=True):
        line = row[0]
        if line is None:
            continue
        parts = str(line).split("|")
        if parts[0] == "CLN":
            current = parts[4].strip()
        elif parts[0] == "CMP" and current is not None:
            keys.append(current)
            amounts.append(int(round(float(parts[-1]))))
    _write(outdir / "actual_hbs_components.parquet",
           pa.table({"match_key": keys, "component_amount": amounts}))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--excel", type=Path, required=True)
    ap.add_argument("--outdir", type=Path, default=Path("data_real"))
    args = ap.parse_args()

    args.outdir.mkdir(parents=True, exist_ok=True)
    print(f"Parse {args.excel.name} -> {args.outdir.resolve()}")
    wb = openpyxl.load_workbook(args.excel, read_only=True, data_only=True)
    parse_cps(wb, args.outdir)   # Soll DLA
    parse_dla(wb, args.outdir)   # Ist  DLA
    parse_sp(wb, args.outdir)    # Soll SP
    parse_hbs(wb, args.outdir)   # Ist  SP (Komponenten)
    print("Fertig. Engine ausfuehren mit:  python reconcile.py "
          f"--datadir {args.outdir}")


if __name__ == "__main__":
    main()

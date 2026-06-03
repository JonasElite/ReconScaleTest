"""
Reconciliation-Engine (DuckDB) fuer den Payment-Matching Scale-Demo.

Liest die Parquet-Dateien aus dem Generator (oder aus echten, geparsten
Kundendaten) und gleicht "Actually Paid" gegen "To Pay" ab.

Warum DuckDB + Parquet statt Excel/pandas-merge?
  * Excel-Sheets enden bei ~1,048 Mio. Zeilen -> 10 Mio. passen gar nicht.
  * openpyxl liest Zellen einzeln (Minuten fuer Hunderttausende Zeilen).
  * DuckDB ist eine eingebettete, vektorisierte, multi-threaded OLAP-Engine.
    Der Hash-Join + die Aggregation laufen out-of-core und parallel ->
    10 Mio. Zeilen in wenigen Sekunden, komplett lokal, ohne Server.

Konvention: difference = Ist - Soll  (actual - expected)
  difference == 0  -> Correct
  difference  > 0  -> Overpayment
  difference  < 0  -> Underpayment
  nur Soll vorhanden -> instruiert, aber nicht gezahlt
  nur Ist  vorhanden -> gezahlt ohne Instruktion

Beispiel:
    python reconcile.py --datadir ../data --outdir ../output
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

import duckdb

# Klassifizierungs-Logik als wiederverwendbares SQL-Fragment.
# Aggregiert (oder pass-through) Soll/Ist liegen als Views 'exp'/'act' vor.
_RECONCILE_SQL = """
WITH joined AS (
    SELECT
        COALESCE(e.match_key, a.match_key)            AS match_key,
        e.amount_expected                             AS amount_expected,
        a.amount_actual                               AS amount_actual,
        COALESCE(a.amount_actual, 0)
            - COALESCE(e.amount_expected, 0)          AS difference
    FROM exp e
    FULL OUTER JOIN act a USING (match_key)
)
SELECT
    *,
    CASE
        WHEN amount_expected IS NULL THEN 'Unmatched: paid not instructed'
        WHEN amount_actual   IS NULL THEN 'Unmatched: instructed not paid'
        WHEN difference = 0          THEN 'Correct'
        WHEN difference > 0          THEN 'Overpayment'
        ELSE                              'Underpayment'
    END AS status
FROM joined
"""


def _connect(threads: int | None, mem: str | None) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    if threads:
        con.execute(f"PRAGMA threads={threads}")
    if mem:
        con.execute(f"PRAGMA memory_limit='{mem}'")
    return con


def _run_flow(
    con: duckdb.DuckDBPyConnection,
    name: str,
    exp_sql: str,
    act_sql: str,
    outdir: Path,
) -> None:
    """Fuehrt einen Abgleich-Flow aus und schreibt Summary + Ausnahmen."""
    print(f"\n=== Flow: {name} ===")

    con.execute(f"CREATE OR REPLACE VIEW exp AS {exp_sql}")
    con.execute(f"CREATE OR REPLACE VIEW act AS {act_sql}")
    con.execute(f"CREATE OR REPLACE VIEW recon AS {_RECONCILE_SQL}")

    # 1) Summary (treibt die eigentliche Berechnung)
    t0 = time.perf_counter()
    summary = con.execute(
        """
        SELECT
            status,
            COUNT(*)                              AS records,
            SUM(COALESCE(difference, 0)) / 100.0  AS net_diff_gbp
        FROM recon
        GROUP BY status
        ORDER BY records DESC
        """
    ).fetchall()
    dt = time.perf_counter() - t0

    total = sum(r[1] for r in summary)
    print(f"  Abgleich von {total:,} Schluesseln in {dt:,.2f}s")
    print(f"  {'Status':<34}{'Records':>14}{'Netto-Diff (GBP)':>20}")
    print(f"  {'-'*34}{'-'*14}{'-'*20}")
    for status, records, net in summary:
        print(f"  {status:<34}{records:>14,}{(net or 0):>20,.2f}")

    # 2) Ausnahmen (alles ausser 'Correct') als Parquet -> weiterverarbeitbar
    outdir.mkdir(parents=True, exist_ok=True)
    exc_path = outdir / f"{name}_exceptions.parquet"
    t0 = time.perf_counter()
    con.execute(
        f"""
        COPY (
            SELECT match_key, amount_expected, amount_actual, difference, status
            FROM recon
            WHERE status <> 'Correct'
            ORDER BY ABS(difference) DESC NULLS LAST
        ) TO '{exc_path.as_posix()}' (FORMAT parquet, COMPRESSION zstd)
        """
    )
    dt = time.perf_counter() - t0
    n_exc = con.execute(
        f"SELECT COUNT(*) FROM read_parquet('{exc_path.as_posix()}')"
    ).fetchone()[0]
    print(f"  {n_exc:,} Ausnahmen -> {exc_path.name} ({dt:,.2f}s)")

    # 3) Summary als CSV
    csv_path = outdir / f"{name}_summary.csv"
    con.execute(
        f"""
        COPY (
            SELECT status, COUNT(*) AS records,
                   SUM(COALESCE(difference,0))/100.0 AS net_diff_gbp
            FROM recon GROUP BY status ORDER BY records DESC
        ) TO '{csv_path.as_posix()}' (HEADER, DELIMITER ',')
        """
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--datadir", type=Path, default=Path("data"))
    ap.add_argument("--outdir", type=Path, default=Path("output"))
    ap.add_argument("--threads", type=int, default=None, help="Default: alle Kerne")
    ap.add_argument("--memory", type=str, default=None, help="z. B. '12GB'")
    ap.add_argument("--flow", choices=["dla", "sp", "both"], default="both")
    args = ap.parse_args()

    d = args.datadir
    con = _connect(args.threads, args.memory)
    n_threads = con.execute("SELECT current_setting('threads')").fetchone()[0]
    print(f"DuckDB {duckdb.__version__} | Threads: {n_threads}")

    wall0 = time.perf_counter()

    if args.flow in ("dla", "both"):
        _run_flow(
            con,
            "dla",
            exp_sql=f"SELECT match_key, amount_expected "
                    f"FROM read_parquet('{(d/'expected_dla.parquet').as_posix()}')",
            act_sql=f"SELECT match_key, amount_actual "
                    f"FROM read_parquet('{(d/'actual_dla.parquet').as_posix()}')",
            outdir=args.outdir,
        )

    if args.flow in ("sp", "both"):
        # HBS-Komponenten werden hier zur Soll-Vergleichsbasis aggregiert.
        _run_flow(
            con,
            "sp",
            exp_sql=f"SELECT match_key, amount_expected "
                    f"FROM read_parquet('{(d/'expected_sp.parquet').as_posix()}')",
            act_sql=f"SELECT match_key, SUM(component_amount) AS amount_actual "
                    f"FROM read_parquet('{(d/'actual_hbs_components.parquet').as_posix()}') "
                    f"GROUP BY match_key",
            outdir=args.outdir,
        )

    print(f"\nGesamt-Laufzeit Engine: {time.perf_counter()-wall0:,.2f}s")


if __name__ == "__main__":
    main()

"""
Synthetischer Daten-Generator fuer den Payment-Reconciliation Scale-Demo.

Erzeugt ~10 Mio. Datensaetze, die der echten Kundenstruktur aehneln
(DEPS Output INT 24 comparison_Test.xlsx), und schreibt sie als Parquet.

Zwei Abgleich-Flows werden nachgebildet:

  Flow A  (DLA):  "CPS INT 24 (To Pay)"  vs  "DLA DEPS (Actually Paid)"
                  1:1-Match ueber den NINO-Schluessel, Betraege in Pence.

  Flow B  (SP):   "SP DEPS (To Pay)"     vs  "HBS01 (Actually Paid)"
                  HBS-Anspruch besteht aus mehreren Komponenten (CMP),
                  die pro NINO aggregiert werden muessen.

Design-Prinzipien fuer Skalierung:
  * Vektorisierte Erzeugung mit numpy (kein Python-Loop pro Zeile).
  * Deterministisch ueber den Zeilenindex -> reproduzierbar, kein State.
  * Chunked Streaming in einen pyarrow ParquetWriter -> konstanter,
    niedriger Speicherbedarf unabhaengig von der Zeilenzahl.

Beispiel:
    python generate_data.py --rows 10_000_000 --outdir ../data
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

# NINO-aehnliche Buchstaben (ohne leicht verwechselbare wie I, O, Q, U, V)
_LETTERS = np.array(list("ABCDEFGHJKLMNPRSTWXYZ"))

# Anteile der Abweichungs-Klassen (Rest = "Correct")
_PCT_MISSING = 3   # instruiert, aber nicht gezahlt  -> fehlt auf Actual-Seite
_PCT_OVER = 5      # Ueberzahlung
_PCT_UNDER = 7     # Unterzahlung
# zusaetzlich: Anteil "gezahlt ohne Instruktion" (nur Actual-Seite)
_EXTRA_FRAC = 0.02


def _ninos(idx: np.ndarray) -> np.ndarray:
    """Erzeugt eindeutige NINO-aehnliche Schluessel aus dem Zeilenindex.

    Format: 2 Buchstaben + 6 Ziffern + 1 Buchstabe, z. B. ``AB001234C``.
    Eindeutig, weil (Praefix, Ziffern) bijektiv aus ``idx`` folgen.
    """
    idx = idx.astype(np.int64)
    band = idx // 1_000_000
    num = idx % 1_000_000
    p1 = _LETTERS[band % _LETTERS.size]
    p2 = _LETTERS[(band // _LETTERS.size) % _LETTERS.size]
    digits = np.char.zfill(num.astype("U6"), 6)
    suffix = _LETTERS[(idx % 4)]
    key = np.char.add(np.char.add(np.char.add(p1, p2), digits), suffix)
    return key


def _expected_pence(idx: np.ndarray) -> np.ndarray:
    """Deterministischer 'Soll'-Betrag in Pence (ca. 90-550 GBP)."""
    i = idx.astype(np.uint64)
    return (9000 + (i * np.uint64(2654435761) % np.uint64(4601)) * np.uint64(10)).astype(np.int64)


def _status_bucket(idx: np.ndarray) -> np.ndarray:
    """Deterministischer Bucket 0..99 zur Klassen-Zuteilung."""
    i = idx.astype(np.uint64)
    return ((i * np.uint64(40503) + np.uint64(12345)) % np.uint64(100)).astype(np.int64)


def _delta_pence(idx: np.ndarray) -> np.ndarray:
    """Deterministische Abweichung in Pence (10..5000)."""
    i = idx.astype(np.uint64)
    return ((i * np.uint64(2246822519) % np.uint64(500)) + 1).astype(np.int64) * 10


def _writer(path: Path, schema: pa.Schema) -> pq.ParquetWriter:
    return pq.ParquetWriter(path, schema, compression="zstd")


def _chunks(total: int, size: int):
    start = 0
    while start < total:
        end = min(start + size, total)
        yield start, end
        start = end


# --------------------------------------------------------------------------
# Flow A: 1:1 DLA
# --------------------------------------------------------------------------
def generate_flow_dla(rows: int, outdir: Path, chunk: int, progress=None) -> None:
    exp_path = outdir / "expected_dla.parquet"
    act_path = outdir / "actual_dla.parquet"
    schema_exp = pa.schema([("match_key", pa.string()), ("amount_expected", pa.int64())])
    schema_act = pa.schema([("match_key", pa.string()), ("amount_actual", pa.int64())])

    extra = int(rows * _EXTRA_FRAC)
    total = rows + extra
    done = 0
    t0 = time.perf_counter()
    with _writer(exp_path, schema_exp) as w_exp, _writer(act_path, schema_act) as w_act:
        # Hauptmenge: alle instruierten Datensaetze
        for start, end in _chunks(rows, chunk):
            idx = np.arange(start, end)
            keys = _ninos(idx)
            exp = _expected_pence(idx)
            bucket = _status_bucket(idx)
            delta = _delta_pence(idx)

            # Soll-Seite ("To Pay") enthaelt ALLE Datensaetze
            w_exp.write_table(pa.table({"match_key": keys, "amount_expected": exp}))

            # Ist-Seite ("Actually Paid"): missing-Faelle fallen weg,
            # over/under werden veraendert, Rest = korrekt.
            actual = exp.copy()
            over = (bucket >= _PCT_MISSING) & (bucket < _PCT_MISSING + _PCT_OVER)
            under = (bucket >= _PCT_MISSING + _PCT_OVER) & (
                bucket < _PCT_MISSING + _PCT_OVER + _PCT_UNDER
            )
            actual[over] = exp[over] + delta[over]
            actual[under] = np.maximum(exp[under] - delta[under], 10)

            paid_mask = bucket >= _PCT_MISSING  # missing-Faelle nicht zahlen
            w_act.write_table(
                pa.table(
                    {"match_key": keys[paid_mask], "amount_actual": actual[paid_mask]}
                )
            )
            done += end - start
            if progress:
                progress(done, total, "dla")

        # Extra: "gezahlt ohne Instruktion" -> nur Ist-Seite, eigener idx-Raum
        for start, end in _chunks(extra, chunk):
            idx = np.arange(rows + start, rows + end)
            keys = _ninos(idx)
            amt = _expected_pence(idx)
            w_act.write_table(pa.table({"match_key": keys, "amount_actual": amt}))
            done += end - start
            if progress:
                progress(done, total, "dla")

    dt = time.perf_counter() - t0
    print(
        f"[DLA]  {rows:,} Soll + {int(rows*(1-_PCT_MISSING/100)):,} Ist "
        f"(+{extra:,} ohne Instruktion) in {dt:,.1f}s"
    )


# --------------------------------------------------------------------------
# Flow B: HBS-Komponenten -> Aggregation
# --------------------------------------------------------------------------
def generate_flow_sp(claims: int, outdir: Path, chunk: int, progress=None) -> None:
    exp_path = outdir / "expected_sp.parquet"
    comp_path = outdir / "actual_hbs_components.parquet"
    schema_exp = pa.schema([("match_key", pa.string()), ("amount_expected", pa.int64())])
    schema_comp = pa.schema(
        [("match_key", pa.string()), ("component_amount", pa.int64())]
    )

    t0 = time.perf_counter()
    total_comp = 0
    done = 0
    # eigener idx-Offset, damit Schluessel sich von Flow A unterscheiden
    base = 50_000_000
    with _writer(exp_path, schema_exp) as w_exp, _writer(comp_path, schema_comp) as w_comp:
        for start, end in _chunks(claims, chunk):
            idx = np.arange(base + start, base + end)
            keys = _ninos(idx)
            exp = _expected_pence(idx)
            bucket = _status_bucket(idx)
            delta = _delta_pence(idx)

            w_exp.write_table(pa.table({"match_key": keys, "amount_expected": exp}))

            # tatsaechlich gezahlte Gesamtsumme je Anspruch
            total = exp.copy()
            over = (bucket >= _PCT_MISSING) & (bucket < _PCT_MISSING + _PCT_OVER)
            under = (bucket >= _PCT_MISSING + _PCT_OVER) & (
                bucket < _PCT_MISSING + _PCT_OVER + _PCT_UNDER
            )
            total[over] = exp[over] + delta[over]
            total[under] = np.maximum(exp[under] - delta[under], 10)
            paid_mask = bucket >= _PCT_MISSING

            keys_p = keys[paid_mask]
            total_p = total[paid_mask]
            # Anzahl Komponenten je Anspruch: 1..5
            ncomp = (idx[paid_mask] % 5).astype(np.int64) + 1

            # Komponenten erzeugen: gleichmaessige Aufteilung, Rest auf erste
            comp_keys = np.repeat(keys_p, ncomp)
            base_amt = (total_p // ncomp)
            comp_amt = np.repeat(base_amt, ncomp)
            # Index der jeweils ersten Komponente eines Anspruchs
            first_pos = np.zeros(len(comp_keys), dtype=bool)
            first_pos[np.r_[0, np.cumsum(ncomp)[:-1]]] = True
            remainder = total_p - base_amt * ncomp
            comp_amt[first_pos] += remainder

            w_comp.write_table(
                pa.table({"match_key": comp_keys, "component_amount": comp_amt})
            )
            total_comp += len(comp_keys)
            done += end - start
            if progress:
                progress(done, claims, "sp")

    dt = time.perf_counter() - t0
    print(
        f"[SP]   {claims:,} Ansprueche -> {total_comp:,} HBS-Komponenten "
        f"in {dt:,.1f}s"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rows", type=int, default=10_000_000, help="Zeilen fuer Flow A (DLA)")
    ap.add_argument(
        "--sp-claims",
        type=int,
        default=None,
        help="Anspruechen fuer Flow B (Default: rows//3)",
    )
    ap.add_argument("--outdir", type=Path, default=Path("data"))
    ap.add_argument("--chunk", type=int, default=2_000_000, help="Zeilen je Schreib-Chunk")
    ap.add_argument("--flow", choices=["dla", "sp", "both"], default="both")
    args = ap.parse_args()

    args.outdir.mkdir(parents=True, exist_ok=True)
    sp_claims = args.sp_claims if args.sp_claims is not None else max(args.rows // 3, 1)

    print(f"Generiere synthetische Daten -> {args.outdir.resolve()}")
    if args.flow in ("dla", "both"):
        generate_flow_dla(args.rows, args.outdir, args.chunk)
    if args.flow in ("sp", "both"):
        generate_flow_sp(sp_claims, args.outdir, args.chunk)
    print("Fertig.")


if __name__ == "__main__":
    main()

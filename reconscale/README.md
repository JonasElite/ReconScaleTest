# Payment Reconciliation – Scale Demo

Nachweis, dass der Abgleich von **„tatsächlich gezahlt“ gegen „hätte gezahlt
werden müssen“** auch bei **10+ Mio. Datensätzen in wenigen Sekunden** läuft –
komplett **lokal**, ohne Server, ohne Cloud.

Die fachliche Logik entspricht den vorhandenen Skripten
(`reconciliation.py`, `reconciliation2.py`, `parseCPSINT24 1.py`) und der
Kunden-Excel `DEPS Output INT 24 comparison_Test.xlsx`. Neu ist die
**Architektur darunter**, die mit der Skalierung umgeht.

---

## Das Problem mit dem bisherigen Ansatz (Excel + pandas)

| Engpass | Warum er bei 10 Mio. Zeilen bricht |
|---|---|
| **Excel als Speicher** | Ein Worksheet endet bei **1.048.576 Zeilen**. 10 Mio. passen physisch nicht hinein. |
| **`openpyxl`** | Liest Zellen einzeln über XML – Hunderttausende Zeilen dauern Minuten, der Speicher explodiert. |
| **`pandas.merge`** | Lädt **beide** Seiten komplett in den RAM und materialisiert das Join-Ergebnis – bei 10 Mio. × mehreren Spalten schnell mehrere GB. |
| **`.apply(classify)`** | Python-Schleife Zeile für Zeile statt vektorisiert. |

## Die Lösung: spaltenbasiertes Parquet + DuckDB

```
            ┌────────────────────┐        ┌────────────────────┐
Rohdaten →  │  Ingestion/Parsing │   →    │   Parquet (zstd)   │
(Excel,     │  numpy, vektorisiert│        │  spaltenbasiert,   │
 Fixed-     │  chunked streaming │        │  komprimiert       │
 Width,     └────────────────────┘        └─────────┬──────────┘
 Pipe)                                               │
                                                     ▼
                                          ┌────────────────────┐
                                          │      DuckDB        │
                                          │ vektorisiert,      │
                                          │ multi-threaded,    │
                                          │ out-of-core        │
                                          │ HASH JOIN + GROUP  │
                                          └─────────┬──────────┘
                                                    ▼
                                   Summary (CSV) + Ausnahmen (Parquet)
```

**Warum das skaliert**

- **Parquet** ist spaltenbasiert und komprimiert: die 10-Mio-Zeilen-Demo
  belegt nur ~76 MB statt vieler GB. Es werden nur die benötigten Spalten
  gelesen.
- **DuckDB** ist eine eingebettete OLAP-Engine (wie „SQLite für Analytics“).
  Der Join läuft **vektorisiert, parallel über alle CPU-Kerne und out-of-core**
  – größer als der RAM ist kein Problem. Kein Server, eine `pip install`.
- **`numpy` + chunked Parquet-Writer**: die Datenerzeugung/-aufnahme ist
  vektorisiert und streamt in Blöcken → **konstanter, niedriger Speicher**
  unabhängig von der Zeilenzahl.

---

## Die zwei abgebildeten Abgleich-Flows

Beide stammen 1:1 aus der Kunden-Excel:

**Flow A – DLA (1:1-Match)**
`CPS INT 24 (To Pay)`  ↔  `DLA DEPS (Actually Paid)`
Match über die NINO (BACS-Feld 9L), Beträge in Pence.

**Flow B – SP (Aggregation)**
`SP DEPS (To Pay)`  ↔  `HBS01 (Actually Paid)`
Ein HBS-Anspruch besteht aus mehreren `CMP`-Komponenten, die je NINO zur
Ist-Summe **aggregiert** werden müssen, bevor verglichen wird.

**Klassifizierung** (`difference = Ist − Soll`):

| difference | Status |
|---|---|
| `= 0` | Correct |
| `> 0` | Overpayment |
| `< 0` | Underpayment |
| nur Soll | Unmatched: instructed not paid |
| nur Ist  | Unmatched: paid not instructed |

Der **FULL OUTER JOIN** fängt – anders als der `how="inner"`-Merge der
Altskripte – auch die Fälle ab, die nur auf **einer** Seite existieren
(nicht gezahlt / ohne Instruktion gezahlt). Genau dort steckt das Risiko.

---

## Benchmark (Referenz: 4 Kerne, 15 GB RAM, lokal)

| Schritt | Volumen | Zeit |
|---|---|---|
| Generierung Flow A | 10.000.000 Soll + 9.700.000 Ist | ~10 s |
| Generierung Flow B | 3.333.333 Ansprüche → 9.699.994 Komponenten | ~6 s |
| **Abgleich Flow A** | **10,2 Mio. Schlüssel, FULL OUTER JOIN** | **~1,0 s** |
| Abgleich Flow B | 9,7 Mio. Komponenten aggregieren + Join | ~0,5 s |
| Engine gesamt (inkl. Schreiben aller Ausnahmen) | ~20 Mio. Zeilen | **~5 s** |
| Parquet-Größe auf Disk | gesamt | ~76 MB |

> Der reine Matching-Schritt für 10 Mio. Zeilen liegt **bei ~1 Sekunde**.
> Auf einer typischen Workstation mit mehr Kernen wird es proportional schneller.

---

## Live-Dashboard (Web-Frontend)

Für die Vorführung gibt es ein lokales Web-Dashboard (`../webapp/`) – reines
Python (stdlib `http.server`) + DuckDB, **keine zusätzlichen Abhängigkeiten,
offline lauffähig**:

```bash
bash webapp/serve.sh          # startet Server
# Browser: http://localhost:8000
```

Es zeigt drei Dinge, die der Kunde sehen will:

1. **Live-Generierung** – echter Fortschrittsbalken, während Millionen
   Datensätze in Chunks erzeugt werden (Sekunden).
2. **Live-Matching** – ein großer Zähler läuft auf die echte Gesamtzahl hoch,
   mit **echtem Durchsatz (Zeilen/Sek.)** und **echter Join-Laufzeit**; ein
   „Live-Feed" lässt echte einzelne Datensätze vorbeiscrollen; fünf Status-
   Karten (Korrekt / Über- / Unterzahlung / nicht gezahlt / ohne Instruktion)
   zählen animiert hoch.
3. **Jeden einzelnen Match durchsuchen** – eine paginierte Tabelle über **alle**
   10 Mio.+ reconcilten Zeilen, mit Status-Filter, Schlüssel-Suche und
   sortierbaren Spalten. Jede Seite kommt in Millisekunden direkt aus DuckDB
   (auch bei Offset 9.000.000). Genau hier sieht man: *jeder* einzelne der
   Millionen Abgleiche ist einsehbar.

> Ablauf in der Demo: Datenmenge wählen → **① Daten erzeugen** → **② Abgleich
> starten** → unten live durch die Millionen Matches blättern.

## Schnellstart (CLI)

```bash
# Alles in einem Schritt (Install + 10 Mio. erzeugen + abgleichen):
bash reconscale/run_demo.sh

# Oder größer/kleiner:
bash reconscale/run_demo.sh 50000000      # 50 Mio.
```

Einzelschritte:

```bash
pip install -r reconscale/requirements.txt

# 1) Synthetische Daten erzeugen
python reconscale/generate_data.py --rows 10000000 --outdir data

# 2) Abgleich ausführen
python reconscale/reconcile.py --datadir data --outdir output
```

**Auf den echten Kundendaten** (gleiche Engine, beweist Format-Treue):

```bash
python reconscale/parse_real_excel.py \
    --excel "DEPS Output INT 24 comparison_Test.xlsx" --outdir data_real
python reconscale/reconcile.py --datadir data_real --outdir output_real
```

---

## Dateien

| Datei | Zweck |
|---|---|
| `generate_data.py` | Vektorisierter, chunked Generator → Parquet (synthetisch, ~10 Mio.) |
| `parse_real_excel.py` | Liest die echten Excel-Sheets in dasselbe Parquet-Format |
| `reconcile.py` | DuckDB-Abgleich-Engine: Join, Aggregation, Klassifizierung, Export |
| `run_demo.sh` | One-Command End-to-End-Demo |
| `requirements.txt` | Abhängigkeiten (`numpy`, `pyarrow`, `duckdb`, `openpyxl`) |

**Outputs** je Flow: `<flow>_summary.csv` (Kennzahlen) und
`<flow>_exceptions.parquet` (alle Abweichungen, nach Betrag sortiert –
direkt weiterverarbeitbar, z. B. in Power BI / `Reconciliation.pbix`).

---

## Designentscheidungen für die Skalierung (kurz)

1. **Beträge in Pence als `int64`** – exakt, keine Float-Rundungsfehler beim Vergleich.
2. **Match-Schlüssel = blanke NINO** (erstes Token von BACS 9L) – einheitlich
   über beide Quellen beider Flows.
3. **Deterministische, vektorisierte Generierung** über den Zeilenindex –
   reproduzierbar, kein State, beliebig parallelisierbar.
4. **Chunked Parquet-Writer** – Speicher bleibt konstant, egal ob 1 Mio. oder 1 Mrd.
5. **Logik als SQL in DuckDB** – die Engine optimiert Join-Reihenfolge,
   Parallelität und Spilling automatisch; dieselbe Query skaliert von 30 Zeilen
   (echte Excel) bis 10 Mio.+ ohne Codeänderung.

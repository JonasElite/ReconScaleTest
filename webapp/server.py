"""
Lokaler Web-Server fuer das Payment-Reconciliation Scale-Demo.

Reines Python (stdlib http.server) + DuckDB -> keine zusaetzlichen Deps,
laeuft komplett lokal/offline. Liefert:

  GET /                      Dashboard (statische Seite)
  GET /api/status            Welche Daten liegen vor (Zeilenzahlen)
  GET /api/generate  (SSE)   Erzeugt N synthetische Datensaetze, live-Fortschritt
  GET /api/run       (SSE)   Baut die Abgleich-Tabellen, meldet echte Laufzeit
  GET /api/summary           Aggregierte Kennzahlen je Flow
  GET /api/feed              Zufaellige echte Match-Zeilen (Live-Ticker)
  GET /api/browse            Paginierte/gefilterte Sicht auf JEDEN einzelnen Match

Die Abgleich-Ergebnisse landen in einer persistenten DuckDB-Datei
(output/recon.duckdb), sodass nach einem Lauf alle Millionen Zeilen
sofort durchblaetterbar sind.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import duckdb

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RECON_DIR = ROOT / "reconscale"
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "output"
STATIC = HERE / "static"
DB_PATH = OUT_DIR / "recon.duckdb"

# Module aus reconscale/ wiederverwenden (gleiche Logik wie CLI)
sys.path.insert(0, str(RECON_DIR))
import generate_data  # noqa: E402
from reconcile import _RECONCILE_SQL  # noqa: E402

# Persistente DuckDB-Verbindung; Cursor pro Request -> thread-safe.
OUT_DIR.mkdir(parents=True, exist_ok=True)
_CON = duckdb.connect(str(DB_PATH))
_CON.execute("PRAGMA threads=4")
_GEN_LOCK = threading.Lock()

# exp/act sind Templates mit {path}-Platzhalter. CREATE VIEW/TABLE kann in
# DuckDB nicht mit gebundenen Parametern prepared werden -> Pfade (rein
# server-seitig kontrolliert) werden direkt eingesetzt.
_FLOWS = {
    "dla": {
        "table": "recon_dla",
        "exp": "SELECT match_key, amount_expected FROM read_parquet('{path}')",
        "exp_file": "expected_dla.parquet",
        "act": "SELECT match_key, amount_actual FROM read_parquet('{path}')",
        "act_file": "actual_dla.parquet",
        "label": "DLA  (CPS INT 24 -> DLA DEPS, 1:1)",
    },
    "sp": {
        "table": "recon_sp",
        "exp": "SELECT match_key, amount_expected FROM read_parquet('{path}')",
        "exp_file": "expected_sp.parquet",
        "act": "SELECT match_key, SUM(component_amount) AS amount_actual "
               "FROM read_parquet('{path}') GROUP BY match_key",
        "act_file": "actual_hbs_components.parquet",
        "label": "SP  (HBS01-Komponenten -> SP DEPS, aggregiert)",
    },
}

_STATUSES = [
    "Correct", "Overpayment", "Underpayment",
    "Unmatched: instructed not paid", "Unmatched: paid not instructed",
]


def _cur():
    return _CON.cursor()


def _table_exists(name: str) -> bool:
    r = _cur().execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name=?", [name]
    ).fetchone()
    return r is not None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # close-delimitierte Bodies -> einfaches SSE

    def log_message(self, *a):  # leiser Server
        pass

    # ---- kleine Helfer -------------------------------------------------
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse_open(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

    def _sse(self, obj):
        try:
            self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            raise

    def _static(self, path: str):
        if path.startswith("/static/"):
            path = path[len("/static/"):]
        rel = path.lstrip("/")
        if rel in ("", "index.html"):
            rel = "index.html"
        fp = (STATIC / rel).resolve()
        if not str(fp).startswith(str(STATIC)) or not fp.is_file():
            self.send_error(404)
            return
        ctype = {
            ".html": "text/html", ".js": "application/javascript",
            ".css": "text/css",
        }.get(fp.suffix, "application/octet-stream")
        body = fp.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---- Routing -------------------------------------------------------
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == "/api/status":
                return self.api_status()
            if u.path == "/api/generate":
                return self.api_generate(q)
            if u.path == "/api/run":
                return self.api_run(q)
            if u.path == "/api/summary":
                return self.api_summary(q)
            if u.path == "/api/feed":
                return self.api_feed(q)
            if u.path == "/api/browse":
                return self.api_browse(q)
            return self._static(u.path)
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001 - Demo: Fehler sichtbar machen
            try:
                self._json({"error": str(exc)}, code=500)
            except Exception:
                pass

    # ---- API -----------------------------------------------------------
    def api_status(self):
        out = {"flows": {}}
        for key, f in _FLOWS.items():
            exp_f = DATA_DIR / f["exp_file"]
            act_f = DATA_DIR / f["act_file"]
            info = {"label": f["label"], "has_data": exp_f.exists() and act_f.exists()}
            if info["has_data"]:
                info["expected_rows"] = _cur().execute(
                    "SELECT count(*) FROM read_parquet(?)", [str(exp_f)]
                ).fetchone()[0]
                info["actual_rows"] = _cur().execute(
                    "SELECT count(*) FROM read_parquet(?)", [str(act_f)]
                ).fetchone()[0]
            info["reconciled"] = _table_exists(f["table"])
            if info["reconciled"]:
                info["reconciled_rows"] = _cur().execute(
                    f"SELECT count(*) FROM {f['table']}"
                ).fetchone()[0]
            out["flows"][key] = info
        return self._json(out)

    def api_generate(self, q):
        rows = max(1, int(q.get("rows", ["2000000"])[0]))
        chunk = 500_000
        self._sse_open()
        if not _GEN_LOCK.acquire(blocking=False):
            self._sse({"phase": "error", "msg": "Generierung laeuft bereits"})
            return
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            t0 = time.perf_counter()
            self._sse({"phase": "start", "rows": rows})

            def cb(done, total, flow):
                self._sse({"phase": "progress", "flow": flow,
                           "done": int(done), "total": int(total),
                           "elapsed": round(time.perf_counter() - t0, 2)})

            generate_data.generate_flow_dla(rows, DATA_DIR, chunk, progress=cb)
            generate_data.generate_flow_sp(max(rows // 3, 1), DATA_DIR, chunk, progress=cb)
            # Alte Ergebnis-Tabellen verwerfen -> Browse zeigt frische Daten erst nach Run
            for f in _FLOWS.values():
                _cur().execute(f"DROP TABLE IF EXISTS {f['table']}")
            self._sse({"phase": "done", "elapsed": round(time.perf_counter() - t0, 2)})
        finally:
            _GEN_LOCK.release()

    def api_run(self, q):
        which = q.get("flow", ["both"])[0]
        flows = ["dla", "sp"] if which == "both" else [which]
        self._sse_open()
        self._sse({"phase": "start", "flows": flows})
        for key in flows:
            f = _FLOWS[key]
            exp_f = str(DATA_DIR / f["exp_file"])
            act_f = str(DATA_DIR / f["act_file"])
            cur = _cur()
            cur.execute(f"CREATE OR REPLACE VIEW exp AS {f['exp'].format(path=exp_f)}")
            cur.execute(f"CREATE OR REPLACE VIEW act AS {f['act'].format(path=act_f)}")
            t0 = time.perf_counter()
            cur.execute(f"CREATE OR REPLACE TABLE {f['table']} AS {_RECONCILE_SQL}")
            join_s = time.perf_counter() - t0
            n = cur.execute(f"SELECT count(*) FROM {f['table']}").fetchone()[0]
            counts = dict(cur.execute(
                f"SELECT status, count(*) FROM {f['table']} GROUP BY status"
            ).fetchall())
            net = cur.execute(
                f"SELECT COALESCE(SUM(difference),0)/100.0 FROM {f['table']}"
            ).fetchone()[0]
            self._sse({
                "phase": "flow_done", "flow": key, "label": f["label"],
                "rows": int(n), "join_seconds": round(join_s, 3),
                "throughput": int(n / join_s) if join_s > 0 else n,
                "counts": {s: int(counts.get(s, 0)) for s in _STATUSES},
                "net_diff_gbp": round(net or 0, 2),
            })
        self._sse({"phase": "done"})

    def api_summary(self, q):
        key = q.get("flow", ["dla"])[0]
        f = _FLOWS.get(key)
        if not f or not _table_exists(f["table"]):
            return self._json({"ready": False})
        rows = _cur().execute(
            f"""SELECT status, count(*) AS records,
                       COALESCE(SUM(difference),0)/100.0 AS net_gbp
                FROM {f['table']} GROUP BY status"""
        ).fetchall()
        by = {s: {"records": 0, "net_gbp": 0.0} for s in _STATUSES}
        for s, r, n in rows:
            by[s] = {"records": int(r), "net_gbp": round(n or 0, 2)}
        total = sum(v["records"] for v in by.values())
        return self._json({"ready": True, "flow": key, "label": f["label"],
                           "total": total, "by_status": by})

    def api_feed(self, q):
        key = q.get("flow", ["dla"])[0]
        n = min(int(q.get("n", ["12"])[0]), 50)
        f = _FLOWS.get(key)
        if not f or not _table_exists(f["table"]):
            return self._json({"rows": []})
        rows = _cur().execute(
            f"""SELECT match_key, amount_expected, amount_actual, difference, status
                FROM {f['table']} USING SAMPLE {n} ROWS"""
        ).fetchall()
        return self._json({"rows": [self._row(r) for r in rows]})

    def api_browse(self, q):
        key = q.get("flow", ["dla"])[0]
        f = _FLOWS.get(key)
        if not f or not _table_exists(f["table"]):
            return self._json({"ready": False, "rows": [], "total": 0})

        status = q.get("status", ["all"])[0]
        search = q.get("q", [""])[0].strip().upper()
        sort = q.get("sort", ["match_key"])[0]
        direction = "DESC" if q.get("dir", ["asc"])[0].lower() == "desc" else "ASC"
        limit = min(max(int(q.get("limit", ["50"])[0]), 1), 500)
        offset = max(int(q.get("offset", ["0"])[0]), 0)

        sort_cols = {"match_key", "amount_expected", "amount_actual",
                     "difference", "status"}
        if sort not in sort_cols:
            sort = "match_key"

        where, params = [], []
        if status == "exceptions":
            where.append("status <> 'Correct'")
        elif status in _STATUSES:
            where.append("status = ?")
            params.append(status)
        if search:
            where.append("match_key LIKE ?")
            params.append(search + "%")
        wsql = ("WHERE " + " AND ".join(where)) if where else ""

        t = f["table"]
        total = _cur().execute(
            f"SELECT count(*) FROM {t} {wsql}", params
        ).fetchone()[0]
        rows = _cur().execute(
            f"""SELECT match_key, amount_expected, amount_actual, difference, status
                FROM {t} {wsql}
                ORDER BY {sort} {direction} NULLS LAST, match_key
                LIMIT ? OFFSET ?""",
            params + [limit, offset],
        ).fetchall()
        return self._json({
            "ready": True, "total": total, "offset": offset, "limit": limit,
            "rows": [self._row(r) for r in rows],
        })

    @staticmethod
    def _row(r):
        mk, exp, act, diff, status = r
        return {
            "match_key": mk,
            "expected_gbp": None if exp is None else exp / 100.0,
            "actual_gbp": None if act is None else act / 100.0,
            "difference_gbp": None if diff is None else diff / 100.0,
            "status": status,
        }


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Reconciliation-Dashboard:  http://localhost:{port}")
    print("Strg+C zum Beenden.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nServer beendet.")


if __name__ == "__main__":
    main()

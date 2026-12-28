#!/usr/bin/env python3
"""Sincroniza feeds GTFS catalogados no NAP Portugal para SQLite.

Importação em streaming: cada ficheiro do ZIP é lido linha a linha
(zipfile + csv) e inserido em batches pequenos, guardando apenas os
campos necessários ao planeador. É assim que feeds grandes como a
Carris (stop_times ~136 MB) e a Carris Metropolitana (~585 MB) são
importados sem carregar o ficheiro inteiro em memória.

Uso:  python3 sync.py [--only carris,carris-metropolitana] [--db data.db]
Em caso de falha de um feed, mantém-se a última versão válida desse
feed (a substituição só acontece no fim, numa transação).
"""
import argparse, csv, io, json, os, sqlite3, sys, tempfile, time, urllib.error, urllib.request, zipfile
from datetime import datetime, timezone

BATCH = 2000
SCHEMA = """
CREATE TABLE IF NOT EXISTS feeds(id TEXT PRIMARY KEY, name TEXT, nap_id INT,
  url TEXT, mode TEXT, status TEXT, last_sync TEXT, last_error TEXT,
  feed_start TEXT, feed_end TEXT, stops INT, routes INT, trips INT, stop_times INT);
CREATE TABLE IF NOT EXISTS stops(feed TEXT, stop_id TEXT, name TEXT, lat REAL, lon REAL,
  PRIMARY KEY(feed, stop_id));
CREATE TABLE IF NOT EXISTS routes(feed TEXT, route_id TEXT, short_name TEXT, long_name TEXT,
  PRIMARY KEY(feed, route_id));
CREATE TABLE IF NOT EXISTS trips(feed TEXT, trip_id TEXT, route_id TEXT, service_id TEXT,
  headsign TEXT, PRIMARY KEY(feed, trip_id));
CREATE TABLE IF NOT EXISTS calendar(feed TEXT, service_id TEXT, days TEXT,
  start_date TEXT, end_date TEXT, PRIMARY KEY(feed, service_id));
CREATE TABLE IF NOT EXISTS calendar_dates(feed TEXT, service_id TEXT, date TEXT,
  exception_type INT, PRIMARY KEY(feed, service_id, date));
CREATE TABLE IF NOT EXISTS stop_times(feed TEXT, trip_id TEXT, stop_id TEXT,
  seq INT, arr INT, dep INT, pickup INT, dropoff INT);
CREATE INDEX IF NOT EXISTS ix_st_stop ON stop_times(feed, stop_id, dep);
CREATE INDEX IF NOT EXISTS ix_st_trip ON stop_times(feed, trip_id, seq);
CREATE INDEX IF NOT EXISTS ix_stops_name ON stops(name);
CREATE TABLE IF NOT EXISTS catalog(nap_id INT PRIMARY KEY, name TEXT, description TEXT,
  supplier TEXT, supplier_url TEXT, format TEXT, modes TEXT, access_url TEXT,
  publish_date TEXT, integrated INT);
CREATE TABLE IF NOT EXISTS sync_state(key TEXT PRIMARY KEY, value TEXT);
"""
NAP_CATALOG_API = "https://nap-portugal.imt-ip.pt/API/api/MultimodalSupplies/Search"
RETRIES = int(os.environ.get("SYNC_RETRIES", "3"))
LOCK_TTL = int(os.environ.get("SYNC_LOCK_TTL", "7200"))  # segundos; lock mais velho é considerado preso

def download(url, dest=None, data=None, timeout=120):
    """Download com retries e backoff exponencial. Devolve bytes ou escreve em dest."""
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            req = urllib.request.Request(url, data=data, headers={
                "User-Agent": "planeador-viagem-nap-portugal/1.1",
                **({"Content-Type": "application/json"} if data else {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if dest is None:
                    return r.read()
                with open(dest, "wb") as fh:
                    while chunk := r.read(1 << 20):
                        fh.write(chunk)
                return None
        except Exception as e:  # rede, HTTP 5xx, timeout de leitura
            last = e
            if attempt < RETRIES:
                wait = min(60, 2 ** attempt * 2)
                print(f"download falhou ({e}); nova tentativa {attempt+1}/{RETRIES} em {wait}s", file=sys.stderr)
                time.sleep(wait)
    raise last

class SyncLock:
    """Lock por ficheiro com expiração: evita duas sincronizações em simultâneo
    e recupera de uma importação presa (processo morto ou lock antigo)."""
    def __init__(self, db_path, force=False):
        self.path = db_path + ".lock"; self.force = force; self.acquired = False
    def __enter__(self):
        if os.path.exists(self.path) and not self.force:
            try:
                info = json.load(open(self.path, encoding="utf-8")); age = time.time() - info.get("ts", 0)
                pid = info.get("pid")
                alive = False
                if pid:
                    try: os.kill(pid, 0); alive = True
                    except OSError: alive = False
                if alive and age < LOCK_TTL:
                    raise SystemExit(f"Sincronização já em curso (pid {pid}, há {int(age)}s). "
                                     "Use --force-unlock se tiver a certeza de que está presa.")
                print(f"Lock anterior expirado/morto (pid {pid}, idade {int(age)}s) — a recuperar.", file=sys.stderr)
            except SystemExit: raise
            except Exception: pass
        with open(self.path, "w") as fh:
            json.dump({"pid": os.getpid(), "ts": time.time()}, fh)
        self.acquired = True; return self
    def __exit__(self, *exc):
        if self.acquired:
            try: os.unlink(self.path)
            except OSError: pass

def sync_catalog(db, integrated_ids):
    """Catálogo publicado do NAP (87 registos em 2026-12-28). Em caso de
    falha mantém o catálogo anterior."""
    try:
        payload = json.dumps({"local": "pt", "rowsNumber": 300, "pageIndex": 0, "published": True}).encode()
        recs = json.loads(download(NAP_CATALOG_API, data=payload, timeout=60))
        if isinstance(recs, dict):
            # Formato atual da API: {"isSuccess":true,"dto":{"records":87,
            # "multimodalSupplySimpleOutputDTOs":[...]}} (verificado 2026-12-28)
            dto = recs.get("dto") or {}
            recs = (dto.get("multimodalSupplySimpleOutputDTOs")
                    or recs.get("data") or recs.get("results") or [])
        if not recs:
            raise ValueError("catálogo NAP vazio")
        cur = db.cursor(); cur.execute("BEGIN")
        cur.execute("DELETE FROM catalog")
        for r in recs:
            modes = ", ".join(m.get("transportationMode", "") for m in r.get("transportationModeList") or [])
            cur.execute("INSERT OR REPLACE INTO catalog VALUES (?,?,?,?,?,?,?,?,?,?)",
                (r.get("multimodalSupplyID"), r.get("name", ""), r.get("description", ""),
                 (r.get("supplier") or "").strip(), r.get("supplierURL", ""),
                 r.get("dataFormatDataModel", ""), modes, r.get("accessURL", ""),
                 r.get("publishDate", ""), 1 if r.get("multimodalSupplyID") in integrated_ids else 0))
        cur.execute("INSERT INTO sync_state VALUES ('catalog_synced_at',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (datetime.now(timezone.utc).isoformat(),))
        db.commit(); print(f"catálogo NAP: {len(recs)} registos publicados")
    except Exception as e:
        db.rollback(); print(f"catálogo NAP: ERRO {e} (mantido o anterior, se existia)", file=sys.stderr)


def secs(t):
    try:
        h, m, s = (int(x) for x in t.strip().split(":"))
        return h * 3600 + m * 60 + s
    except Exception:
        return None

def rows(zf, name):
    """Itera linhas CSV de um membro do ZIP sem o carregar todo em memória."""
    try:
        raw = zf.open(name)
    except KeyError:
        return
    text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
    yield from csv.DictReader(text)

def insert_batched(cur, sql, gen):
    n, buf = 0, []
    for row in gen:
        buf.append(row)
        if len(buf) >= BATCH:
            cur.executemany(sql, buf); n += len(buf); buf = []
    if buf:
        cur.executemany(sql, buf); n += len(buf)
    return n

def sync_feed(db, feed):
    fid = feed["id"]
    had_previous = db.execute("SELECT stops FROM feeds WHERE id=?", (fid,)).fetchone()
    db.execute("INSERT INTO feeds(id,name,nap_id,url,mode,status) VALUES (?,?,?,?,?,'a_sincronizar') "
               "ON CONFLICT(id) DO UPDATE SET status='a_sincronizar'",
               (fid, feed["name"], feed.get("napId"), feed["url"], feed.get("mode", "")))
    db.commit()
    path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            path = tmp.name
        download(feed["url"], dest=path, timeout=120)  # retries + backoff; timeout por leitura
        cur = db.cursor()
        cur.execute("BEGIN")
        for t in ("stops", "routes", "trips", "calendar", "calendar_dates", "stop_times"):
            cur.execute(f"DELETE FROM {t} WHERE feed=?", (fid,))
        with zipfile.ZipFile(path) as zf:
            names = {os.path.basename(n): n for n in zf.namelist()}
            if "stops.txt" not in names or "stop_times.txt" not in names:
                raise ValueError("ZIP sem stops.txt/stop_times.txt — versão anterior mantida")
            def member(base):
                return rows(zf, names[base]) if base in names else iter(())
            n_stops = insert_batched(cur, "INSERT OR REPLACE INTO stops VALUES (?,?,?,?,?)",
                ((fid, r["stop_id"], r.get("stop_name", ""), float(r["stop_lat"]), float(r["stop_lon"]))
                 for r in member("stops.txt") if r.get("stop_lat") and r.get("stop_lon")))
            n_routes = insert_batched(cur, "INSERT OR REPLACE INTO routes VALUES (?,?,?,?)",
                ((fid, r["route_id"], r.get("route_short_name", ""), r.get("route_long_name", ""))
                 for r in member("routes.txt")))
            n_trips = insert_batched(cur, "INSERT OR REPLACE INTO trips VALUES (?,?,?,?,?)",
                ((fid, r["trip_id"], r.get("route_id", ""), r.get("service_id", ""), r.get("trip_headsign", ""))
                 for r in member("trips.txt")))
            days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
            insert_batched(cur, "INSERT OR REPLACE INTO calendar VALUES (?,?,?,?,?)",
                ((fid, r["service_id"], "".join(r.get(d, "0") for d in days),
                  r.get("start_date", ""), r.get("end_date", "")) for r in member("calendar.txt")))
            insert_batched(cur, "INSERT OR REPLACE INTO calendar_dates VALUES (?,?,?,?)",
                ((fid, r["service_id"], r["date"], int(r.get("exception_type", 1)))
                 for r in member("calendar_dates.txt")))
            n_st = insert_batched(cur, "INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",
                ((fid, r["trip_id"], r["stop_id"], int(r.get("stop_sequence") or 0),
                  secs(r.get("arrival_time", "")), secs(r.get("departure_time", "")),
                  int(r["pickup_type"]) if (r.get("pickup_type") or "").strip().isdigit() else None,
                  int(r["drop_off_type"]) if (r.get("drop_off_type") or "").strip().isdigit() else None)
                 for r in member("stop_times.txt")
                 if secs(r.get("departure_time", "")) is not None))
            info = next(member("feed_info.txt"), {})
        cur.execute(
            "INSERT INTO feeds VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET status='ok',last_sync=excluded.last_sync,last_error='',"
            "feed_start=excluded.feed_start,feed_end=excluded.feed_end,stops=excluded.stops,"
            "routes=excluded.routes,trips=excluded.trips,stop_times=excluded.stop_times",
            (fid, feed["name"], feed.get("napId"), feed["url"], feed.get("mode", ""), "ok",
             datetime.now(timezone.utc).isoformat(), "", info.get("feed_start_date", ""),
             info.get("feed_end_date", ""), n_stops, n_routes, n_trips, n_st))
        db.commit()
        print(f"{fid}: {n_stops} paragens, {n_routes} linhas, {n_trips} viagens, {n_st} horários")
    except Exception as e:  # mantém a última versão válida
        db.rollback()
        status = "erro_com_versao_anterior" if had_previous and had_previous[0] else "erro"
        db.execute("INSERT INTO feeds(id,name,nap_id,url,mode,status,last_error) VALUES (?,?,?,?,?,?,?) "
                   "ON CONFLICT(id) DO UPDATE SET status=excluded.status,last_error=excluded.last_error",
                   (fid, feed["name"], feed.get("napId"), feed["url"], feed.get("mode", ""), status, str(e)[:500]))
        db.commit()
        print(f"{fid}: ERRO {e} (mantida a versão anterior, se existia)", file=sys.stderr)
    finally:
        if path and os.path.exists(path):
            os.unlink(path)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="ids separados por vírgulas")
    ap.add_argument("--db", default=os.environ.get("DB_PATH", "data.db"))
    ap.add_argument("--no-catalog", action="store_true", help="não sincronizar o catálogo NAP")
    ap.add_argument("--force-unlock", action="store_true", help="ignorar lock de sincronização existente")
    args = ap.parse_args()
    feeds = json.load(open(os.path.join(os.path.dirname(__file__), "feeds.json"), encoding="utf-8"))
    selected = [f for f in feeds if f["id"] in args.only.split(",")] if args.only else feeds
    with SyncLock(args.db, force=args.force_unlock):
        db = sqlite3.connect(args.db, timeout=60)
        db.executescript(SCHEMA)
        cols = {r[1] for r in db.execute("PRAGMA table_info(stop_times)")}
        for col in ("pickup", "dropoff"):  # migração de bases antigas
            if col not in cols:
                db.execute(f"ALTER TABLE stop_times ADD COLUMN {col} INT")
        db.commit()
        if not args.no_catalog:
            sync_catalog(db, {f.get("napId") for f in feeds})
        for feed in selected:
            sync_feed(db, feed)
        db.close()

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Build estática para Cloudflare Pages (sem servidor permanente).

Fluxo: (opcional) sync.py -> SQLite -> dist/ com HTML/JS + JSON particionado.
O browser descarrega apenas o manifest, o índice de paragens e os ficheiros
das redes necessárias a cada itinerário. As viagens são deduplicadas em
padrões (sequência de paragens + tempos relativos), o que reduz muito o
tamanho face aos stop_times brutos.

Uso:
  python3 build_static.py --sync --out dist
  python3 build_static.py --db data.db --out dist
  python3 build_static.py --sync --only cp,fertagus --out dist

Limites Cloudflare Pages Free verificados em 2026-12-28: 20.000 ficheiros
por site e 25 MiB por ficheiro. A build falha se algum ficheiro exceder
25 MiB e reporta tamanhos/contagens no fim e em dist/data/manifest.json.
"""
import argparse, json, os, shutil, sqlite3, subprocess, sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
MAX_FILE = 25 * 1024 * 1024
MAX_FILES = 20000


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
    return os.path.getsize(path)


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return os.path.getsize(path)


def feed_export(c, feed_id, stop_index):
    """Exporta uma rede em padrões deduplicados.

    stop_index: {stop_id: índice local}. Formato consumido por static/app.js:
    routes [[curto,longo]], services [[dias,início,fim]],
    exceptions {yyyymmdd:[[serviceIdx,tipo]]},
    patterns [[[stopIdx,arrOff,depOff],...]], headsigns [destino,...],
    trips [[patternIdx,serviceIdx,routeIdx,headsignIdx,[depBase,...]]]
    (viagens com o mesmo padrão/serviço/linha/destino agrupadas por horas
    de partida — essencial em feeds com centenas de milhares de viagens)
    """
    routes = [(r[0], r[1] or "", r[2] or "") for r in c.execute(
        "SELECT route_id,short_name,long_name FROM routes WHERE feed=? ORDER BY route_id", (feed_id,))]
    route_idx = {rid: i for i, (rid, _, _) in enumerate(routes)}

    services = [(r[0], r[1] or "0000000", r[2] or "", r[3] or "") for r in c.execute(
        "SELECT service_id,days,start_date,end_date FROM calendar WHERE feed=? ORDER BY service_id", (feed_id,))]
    service_idx = {sid: i for i, (sid, *_rest) in enumerate(services)}

    def svc(sid):
        if sid not in service_idx:  # serviço só em calendar_dates
            service_idx[sid] = len(services)
            services.append((sid, "0000000", "", ""))
        return service_idx[sid]

    exceptions = {}
    for sid, day, exc in c.execute(
            "SELECT service_id,date,exception_type FROM calendar_dates WHERE feed=?", (feed_id,)):
        exceptions.setdefault(day, []).append([svc(sid), exc])

    trips_meta = {r[0]: (r[1], r[2], r[3] or "") for r in c.execute(
        "SELECT trip_id,route_id,service_id,headsign FROM trips WHERE feed=?", (feed_id,))}

    patterns, pattern_idx, trip_groups = [], {}, {}
    headsigns, headsign_idx = [], {}
    current_trip, current = None, []

    def flush(trip_id, rows):
        if trip_id is None or not rows or trip_id not in trips_meta:
            return
        base = rows[0][2] if rows[0][2] is not None else rows[0][1]
        if base is None:
            return
        pat = tuple((sidx, (arr - base) if arr is not None else None,
                     (dep - base) if dep is not None else None)
                    for sidx, arr, dep in rows)
        if pat not in pattern_idx:
            pattern_idx[pat] = len(patterns)
            patterns.append([list(p) for p in pat])
        route_id, service_id, headsign = trips_meta[trip_id]
        if headsign not in headsign_idx:
            headsign_idx[headsign] = len(headsigns)
            headsigns.append(headsign)
        key = (pattern_idx[pat], svc(service_id), route_idx.get(route_id, -1),
               headsign_idx[headsign])
        trip_groups.setdefault(key, []).append(base)

    for trip_id, stop_id, arr, dep in c.execute(
            "SELECT trip_id,stop_id,arr,dep FROM stop_times WHERE feed=? "
            "ORDER BY trip_id,seq", (feed_id,)):
        if trip_id != current_trip:
            flush(current_trip, current)
            current_trip, current = trip_id, []
        sidx = stop_index.get(stop_id)
        if sidx is not None:
            current.append((sidx, arr, dep))
    flush(current_trip, current)
    # Contagem aproximada de partidas por paragem (para ordenar sugestões:
    # plataformas reais antes de estações-pai sem horários)
    counts = [0] * len(stop_index)
    for (p, _s, _r, _h), deps in trip_groups.items():
        for stop_idx, _arr, dep_off in patterns[p]:
            if dep_off is not None:
                counts[stop_idx] += len(deps)
    trips = [[p, s, r, h, sorted(deps)] for (p, s, r, h), deps in trip_groups.items()]
    trips.sort(key=lambda t: t[4][0] if t[4] else 0)
    return {
        "id": feed_id,
        "routes": [[short, long] for _rid, short, long in routes],
        "services": [[days, start, end] for _sid, days, start, end in services],
        "exceptions": exceptions,
        "patterns": patterns,
        "headsigns": headsigns,
        "trips": trips,
        "_stopCounts": counts,
    }


def build(db_path, out, allow_empty=False, allow_missing=False):
    if not os.path.exists(db_path):
        raise SystemExit(f"Base de dados não encontrada: {db_path} (corra com --sync ou sync.py primeiro)")
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        feeds = [dict(r) for r in c.execute("SELECT * FROM feeds ORDER BY name")]
    except sqlite3.OperationalError as e:
        raise SystemExit(f"Base de dados sem esquema esperado: {e}")
    total_stops = c.execute("SELECT count(*) FROM stops").fetchone()[0]
    if not feeds or not total_stops:
        if not allow_empty:
            raise SystemExit("Sem redes/paragens sincronizadas — build abortada para não publicar um site vazio. "
                             "Use --sync ou --allow-empty (testes).")
        print("AVISO: build vazia permitida por --allow-empty", file=sys.stderr)
    # Não publicar silenciosamente uma versão degradada: sem catálogo NAP os
    # downloads mobilityDCAT-AP ficariam vazios; rede sem paragens desaparecia
    # do planeador. Em deploy diário, falhar mantém a versão anterior online.
    try:
        catalog_count = c.execute("SELECT count(*) FROM catalog").fetchone()[0]
    except sqlite3.OperationalError:
        catalog_count = 0
    missing = [f["id"] for f in feeds if not f["stops"]]
    if (not catalog_count or missing) and not (allow_empty or allow_missing):
        raise SystemExit(
            f"Build abortada: catálogo NAP com {catalog_count} registos; "
            f"redes sem paragens: {missing or 'nenhuma'}. "
            "Verifique a sincronização ou use --allow-missing para publicar mesmo assim.")
    if not catalog_count or missing:
        print(f"AVISO: catálogo={catalog_count} registos, redes sem paragens={missing}",
              file=sys.stderr)

    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(os.path.join(out, "data", "feeds"))
    sizes = {}

    # Interface estática + docs + licença
    for src, dst in [("static/index.html", "index.html"), ("static/app.js", "app.js"),
                     ("docs/perfil-netex-pt-v0.1.md", "docs/perfil-netex-pt-v0.1.md"),
                     ("docs/exemplo-netex-pt.xml", "docs/exemplo-netex-pt.xml"),
                     ("LICENSE", "LICENSE")]:
        target = os.path.join(out, dst)
        os.makedirs(os.path.dirname(target) or out, exist_ok=True)
        shutil.copyfile(os.path.join(ROOT, src), target)
        sizes[dst] = os.path.getsize(target)

    # Índice global de paragens, agrupado por rede:
    # [feedIdx, stopId, nome, lat, lon, índiceLocalNaRede, partidasAprox]
    stops_out, feed_manifest = [], []
    for fi, feed in enumerate(feeds):
        rows = c.execute("SELECT stop_id,name,lat,lon FROM stops WHERE feed=? ORDER BY stop_id",
                         (feed["id"],)).fetchall()
        stop_index = {r["stop_id"]: i for i, r in enumerate(rows)}
        data = feed_export(c, feed["id"], stop_index)
        counts = data.pop("_stopCounts")
        for local_idx, r in enumerate(rows):
            stops_out.append([fi, r["stop_id"], r["name"],
                              round(r["lat"], 5) if r["lat"] is not None else None,
                              round(r["lon"], 5) if r["lon"] is not None else None,
                              local_idx, counts[local_idx]])
        rel = f"data/feeds/{feed['id']}.json"
        sizes[rel] = write_json(os.path.join(out, rel), data)
        feed_manifest.append({
            "id": feed["id"], "name": feed["name"], "mode": feed["mode"],
            "napId": feed["nap_id"], "status": feed["status"],
            "lastSync": feed["last_sync"], "feedStart": feed["feed_start"],
            "feedEnd": feed["feed_end"], "stops": feed["stops"] or len(rows),
            "routes": feed["routes"], "trips": feed["trips"],
            "stopTimes": feed["stop_times"], "file": rel,
            "patterns": len(data["patterns"]), "tripGroups": len(data["trips"]),
            "exportedTrips": sum(len(t[4]) for t in data["trips"]),
            "bytes": sizes[rel],
        })
        print(f"{feed['id']}: {len(rows)} paragens, "
              f"{sum(len(t[4]) for t in data['trips'])} viagens em {len(data['trips'])} grupos, "
              f"{len(data['patterns'])} padrões, {sizes[rel]/1024:.0f} KiB")

    sizes["data/stops.json"] = write_json(os.path.join(out, "data/stops.json"),
                                          {"feeds": [f["id"] for f in feeds], "stops": stops_out})

    # Cobertura agregada (grelha ~0,05°) para o mapa em canvas
    feed_pos = {f["id"]: i for i, f in enumerate(feeds)}
    cells = [[r[0], r[1], feed_pos[r[2]], r[3]] for r in c.execute(
        "SELECT round(lat*20)/20, round(lon*20)/20, feed, count(*) FROM stops "
        "WHERE lat IS NOT NULL GROUP BY 1,2,3")]
    sizes["data/coverage.json"] = write_json(os.path.join(out, "data/coverage.json"),
                                             {"cells": cells})

    # Indicadores, interoperabilidade e downloads reutilizam server.py
    sys.path.insert(0, ROOT)
    import server as server_mod
    sizes["data/territories.json"] = write_json(
        os.path.join(out, "data/territories.json"), server_mod.territories(c))
    interop = server_mod.interoperability(c)
    interop["downloads"] = {"turtle": "data/mobilitydcat-ap-nap-portugal.ttl",
                            "jsonld": "data/mobilitydcat-ap-nap-portugal.jsonld"}
    interop["netexProfile"] = {**interop["netexProfile"],
                               "spec": "docs/perfil-netex-pt-v0.1.md",
                               "example": "docs/exemplo-netex-pt.xml"}
    sizes["data/interoperability.json"] = write_json(
        os.path.join(out, "data/interoperability.json"), interop)
    sizes["data/mobilitydcat-ap-nap-portugal.ttl"] = write_text(
        os.path.join(out, "data/mobilitydcat-ap-nap-portugal.ttl"),
        server_mod.mobilitydcat(c, "ttl").replace("/api/interoperability", "data/interoperability.json"))
    sizes["data/mobilitydcat-ap-nap-portugal.jsonld"] = write_text(
        os.path.join(out, "data/mobilitydcat-ap-nap-portugal.jsonld"),
        server_mod.mobilitydcat(c, "jsonld"))
    catalog = server_mod._catalog_rows(c)
    sizes["data/catalog.json"] = write_json(os.path.join(out, "data/catalog.json"),
                                           {"catalog": catalog})

    manifest = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "prototype": "Protótipo independente e não oficial; sem ligação oficial ao IMT/NAP nem aos operadores.",
        "limits": "Itinerários diretos ou com 1 transbordo calculados no browser sobre os dados desta build; "
                   "sem tarifas nem tempo real. Confirme horários com o operador.",
        "feeds": feed_manifest,
        "totals": {"feeds": len(feeds), "stops": total_stops,
                   "catalogRecords": len(catalog),
                   "stopTimes": sum(f["stopTimes"] or 0 for f in feed_manifest)},
        "files": {"stops": "data/stops.json", "coverage": "data/coverage.json",
                  "territories": "data/territories.json",
                  "interoperability": "data/interoperability.json",
                  "catalog": "data/catalog.json"},
    }
    sizes["data/manifest.json"] = write_json(os.path.join(out, "data/manifest.json"), manifest)

    sizes["_headers"] = write_text(os.path.join(out, "_headers"),
        "/data/manifest.json\n  Cache-Control: no-cache\n"
        "/data/*\n  Cache-Control: public, max-age=3600\n"
        "/*\n  X-Content-Type-Options: nosniff\n  Referrer-Policy: strict-origin-when-cross-origin\n")
    sizes["robots.txt"] = write_text(os.path.join(out, "robots.txt"), "User-agent: *\nAllow: /\n")
    # SPA simples: qualquer rota desconhecida volta à página principal
    shutil.copyfile(os.path.join(out, "index.html"), os.path.join(out, "404.html"))
    sizes["404.html"] = sizes["index.html"]
    c.close()

    files = []
    for base, _dirs, names in os.walk(out):
        for name in names:
            p = os.path.join(base, name)
            files.append((os.path.relpath(p, out), os.path.getsize(p)))
    total = sum(s for _p, s in files)
    biggest = sorted(files, key=lambda x: -x[1])[:5]
    print(f"\nBuild em {out}: {len(files)} ficheiros, {total/1024/1024:.2f} MiB no total")
    for path, size in biggest:
        print(f"  maior: {path} — {size/1024/1024:.2f} MiB")
    print(f"Limites Cloudflare Pages Free: {MAX_FILES} ficheiros/site, 25 MiB/ficheiro")
    over = [(p, s) for p, s in files if s > MAX_FILE]
    if over or len(files) > MAX_FILES:
        raise SystemExit(f"Build excede limites Cloudflare Pages: {over} ficheiros={len(files)}")
    return manifest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("DB_PATH", "data.db"))
    ap.add_argument("--out", default="dist")
    ap.add_argument("--sync", action="store_true", help="sincronizar feeds/catálogo antes da build")
    ap.add_argument("--only", help="ids de feeds separados por vírgulas (com --sync)")
    ap.add_argument("--no-catalog", action="store_true")
    ap.add_argument("--allow-empty", action="store_true", help="permitir build sem dados (testes)")
    ap.add_argument("--allow-missing", action="store_true",
                    help="publicar mesmo com catálogo vazio ou redes sem paragens")
    args = ap.parse_args()
    if args.sync:
        cmd = [sys.executable, os.path.join(ROOT, "sync.py"), "--db", args.db]
        if args.only:
            cmd += ["--only", args.only]
        if args.no_catalog:
            cmd += ["--no-catalog"]
        print("+", " ".join(cmd))
        subprocess.run(cmd, check=True, cwd=ROOT)
    build(args.db, args.out, allow_empty=args.allow_empty, allow_missing=args.allow_missing)


if __name__ == "__main__":
    main()

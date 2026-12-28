#!/usr/bin/env python3
"""Servidor do Planeador de Viagem NAP Portugal (só biblioteca padrão).

Endpoints: /api/state, /api/search?q=, /api/coverage, /api/territories,
/api/catalog, /api/interoperability, /api/mobilitydcat.ttl, /api/mobilitydcat.jsonld,
/api/plan?from=feed:stop&to=feed:stop&date=YYYY-MM-DD&time=HH:MM
Itinerários diretos e com um transbordo (mesma paragem ou caminhada
até ~600 m entre paragens de redes diferentes). Sem tarifas.
"""
import json, math, os, sqlite3
from datetime import date, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

DB = os.environ.get("DB_PATH", "data.db")
ROOT = os.path.join(os.path.dirname(__file__), "public")

def db():
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c

def services_on(c, feed, d):
    """service_id ativos numa data (calendar + calendar_dates)."""
    ymd, wd = d.strftime("%Y%m%d"), d.weekday()
    active = {r[0] for r in c.execute(
        "SELECT service_id FROM calendar WHERE feed=? AND start_date<=? AND end_date>=? "
        f"AND substr(days,{wd+1},1)='1'", (feed, ymd, ymd))}
    for sid, exc in c.execute("SELECT service_id,exception_type FROM calendar_dates WHERE feed=? AND date=?", (feed, ymd)):
        (active.add if exc == 1 else active.discard)(sid)
    return active

def legs_from(c, feed, stop_id, d, after, limit=400):
    """Partidas de uma paragem depois de `after` (segundos), com destino final da viagem."""
    svc = services_on(c, feed, d)
    if not svc:
        return []
    q = ("SELECT st.trip_id, st.seq, st.dep, t.route_id, t.service_id, t.headsign, "
         "r.short_name, r.long_name FROM stop_times st JOIN trips t ON t.feed=st.feed AND t.trip_id=st.trip_id "
         "LEFT JOIN routes r ON r.feed=st.feed AND r.route_id=t.route_id "
         "WHERE st.feed=? AND st.stop_id=? AND st.dep>=? ORDER BY st.dep LIMIT ?")
    out = []
    for r in c.execute(q, (feed, stop_id, after, limit)):
        if r["service_id"] in svc:
            out.append(dict(r))
    return out

def trip_stops(c, feed, trip_id, after_seq=-1):
    return [dict(r) for r in c.execute(
        "SELECT st.stop_id, st.seq, st.arr, st.dep, s.name, s.lat, s.lon FROM stop_times st "
        "JOIN stops s ON s.feed=st.feed AND s.stop_id=st.stop_id "
        "WHERE st.feed=? AND st.trip_id=? AND st.seq>? ORDER BY st.seq", (feed, trip_id, after_seq))]

def haversine(a, b, c_, d_):
    R, p = 6371000, math.pi / 180
    h = math.sin((c_-a)*p/2)**2 + math.cos(a*p)*math.cos(c_*p)*math.sin((d_-b)*p/2)**2
    return 2 * R * math.asin(math.sqrt(h))

def fmt(s):
    return f"{s//3600:02d}:{(s%3600)//60:02d}" if s is not None else ""

def plan(c, frm, to, d, after):
    f_feed, f_stop = frm.split(":", 1)
    t_feed, t_stop = to.split(":", 1)
    dest = c.execute("SELECT * FROM stops WHERE feed=? AND stop_id=?", (t_feed, t_stop)).fetchone()
    if not dest:
        return []
    results = []
    for dep in legs_from(c, f_feed, f_stop, d, after):
        stops = trip_stops(c, f_feed, dep["trip_id"], dep["seq"])
        # direto
        hit = next((s for s in stops if f_feed == t_feed and s["stop_id"] == t_stop), None)
        if hit:
            results.append({"depart": fmt(dep["dep"]), "arrive": fmt(hit["arr"]), "transfers": 0,
                            "legs": [{"feed": f_feed, "route": dep["short_name"] or dep["long_name"],
                                      "headsign": dep["headsign"], "from": f_stop, "to": hit["name"],
                                      "depart": fmt(dep["dep"]), "arrive": fmt(hit["arr"])}]})
            if len(results) >= 5:
                return results
            continue
        # um transbordo: sair numa paragem da viagem e apanhar outra rede (ou a mesma)
        for s in stops[:60]:
            near = [dict(r) for r in c.execute(
                "SELECT feed,stop_id,name,lat,lon FROM stops WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
                (s["lat"]-0.006, s["lat"]+0.006, s["lon"]-0.008, s["lon"]+0.008))]
            for n in near:
                if haversine(s["lat"], s["lon"], n["lat"], n["lon"]) > 600:
                    continue
                walk = int(haversine(s["lat"], s["lon"], n["lat"], n["lon"]) / 1.2)
                for dep2 in legs_from(c, n["feed"], n["stop_id"], d, (s["arr"] or 0) + walk + 120, 60):
                    stops2 = trip_stops(c, n["feed"], dep2["trip_id"], dep2["seq"])
                    hit2 = next((x for x in stops2 if n["feed"] == t_feed and x["stop_id"] == t_stop), None)
                    if hit2:
                        results.append({"depart": fmt(dep["dep"]), "arrive": fmt(hit2["arr"]), "transfers": 1,
                            "legs": [
                                {"feed": f_feed, "route": dep["short_name"] or dep["long_name"], "headsign": dep["headsign"],
                                 "from": f_stop, "to": s["name"], "depart": fmt(dep["dep"]), "arrive": fmt(s["arr"])},
                                {"feed": n["feed"], "route": dep2["short_name"] or dep2["long_name"], "headsign": dep2["headsign"],
                                 "from": n["name"], "to": hit2["name"], "depart": fmt(dep2["dep"]), "arrive": fmt(hit2["arr"]),
                                 "walk_m": round(haversine(s["lat"], s["lon"], n["lat"], n["lon"]))}]})
                        break
                if results and results[-1]["transfers"] == 1:
                    break
            if results and results[-1]["transfers"] == 1:
                break
        if len(results) >= 5:
            break
    return sorted(results, key=lambda r: r["arrive"])[:5]

# --- Indicadores territoriais (21 CIM, 2 AM, Madeira, Açores) ---
TERR = json.load(open(os.path.join(os.path.dirname(__file__), "territories.json"), encoding="utf-8"))
_terr_cache = {}
def _in_ring(lon, lat, ring):
    inside = False; j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]; xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside
def _in_polys(lon, lat, polys):
    for poly in polys:
        if poly and _in_ring(lon, lat, poly[0]) and not any(_in_ring(lon, lat, h) for h in poly[1:]):
            return True
    return False
_BBOX = {}
for _nuts, _polys in TERR["polygons"].items():
    _pts = [pt for poly in _polys for ring in poly for pt in ring]
    _BBOX[_nuts] = (min(x for x, y in _pts), min(y for x, y in _pts),
                    max(x for x, y in _pts), max(y for x, y in _pts))
def _nuts_of(lon, lat):
    for nuts, polys in TERR["polygons"].items():
        b = _BBOX[nuts]
        if b[0] <= lon <= b[2] and b[1] <= lat <= b[3] and _in_polys(lon, lat, polys):
            return nuts
    return None
def territories(c):
    key = c.execute("SELECT count(*), coalesce(max(last_sync),'') FROM feeds").fetchone()
    key = (key[0], key[1], c.execute("SELECT count(*) FROM stops").fetchone()[0])
    if _terr_cache.get("key") == key:
        return _terr_cache["data"]
    nuts_entity = {n: e for e in TERR["entities"] for n in e["nuts"]}
    agg = {e["id"]: {"id": e["id"], "name": e["name"], "type": e["type"], "region": e["region"],
                     "nuts": e["nuts"], "areaKm2": e["areaKm2"], "stops": 0,
                     "feeds": set(), "routes": set(),
                     "subareas": [{"label": sa["label"], "stops": 0, "feeds": set()} for sa in e["subareas"]]}
           for e in TERR["entities"]}
    stop_entity = {}
    unassigned = 0
    for feed, stop_id, lat, lon in c.execute("SELECT feed,stop_id,lat,lon FROM stops"):
        nuts = _nuts_of(lon, lat); ent = nuts_entity.get(nuts)
        if not ent:
            unassigned += 1; continue
        a = agg[ent["id"]]; a["stops"] += 1; a["feeds"].add(feed)
        stop_entity[(feed, stop_id)] = ent["id"]
        for sa, sa_agg in zip(ent["subareas"], a["subareas"]):
            if ("nuts" in sa and nuts in sa["nuts"]) or \
               ("bbox" in sa and sa["bbox"][0] <= lon <= sa["bbox"][2] and sa["bbox"][1] <= lat <= sa["bbox"][3]):
                sa_agg["stops"] += 1; sa_agg["feeds"].add(feed)
    for feed, route_id, stop_id in c.execute(
            "SELECT DISTINCT t.feed, t.route_id, st.stop_id FROM stop_times st "
            "JOIN trips t ON t.feed=st.feed AND t.trip_id=st.trip_id"):
        eid = stop_entity.get((feed, stop_id))
        if eid:
            agg[eid]["routes"].add((feed, route_id))
    total = sum(a["stops"] for a in agg.values())
    entities = []
    for e in TERR["entities"]:
        a = agg[e["id"]]
        entities.append({**{k: a[k] for k in ("id", "name", "type", "region", "nuts", "areaKm2", "stops")},
            "routes": len(a["routes"]), "networks": len(a["feeds"]), "feeds": sorted(a["feeds"]),
            "sharePct": round(100 * a["stops"] / total, 1) if total else 0,
            "densityPer100Km2": round(100 * a["stops"] / a["areaKm2"], 1) if a["areaKm2"] else None,
            "label": None if a["stops"] else "sem cobertura integrada nos dados usados",
            "subareas": [{"label": sa["label"], "stops": sa["stops"], "networks": len(sa["feeds"])}
                         for sa in a["subareas"]]})
    data = {"entities": entities, "totalStopsAssigned": total, "unassignedStops": unassigned,
            "source": TERR["source"],
            "note": "Paragens atribuídas por coordenadas às fronteiras NUTS III 2024 (Eurostat/GISCO, simplificadas). "
                    "«Sem cobertura integrada» não significa ausência real de transporte público."}
    _terr_cache.update(key=key, data=data)
    return data

# --- Interoperabilidade: mobilityDCAT-AP + evidência para perfil NeTEx ---
def _catalog_rows(c):
    try:
        return [dict(r) for r in c.execute("SELECT * FROM catalog ORDER BY nap_id")]
    except sqlite3.OperationalError:
        return []
def _standard(fmt, name):
    f = (fmt or "").upper()
    if "GTFS" in f and ("RT" in name.upper() or "TEMPO REAL" in name.upper()):
        return "gtfs-rt"
    return {"GTFS": "gtfs", "NETEX": "netex", "DATEX II": "datex-II"}.get(f,
           "inspire" if "INSPIRE" in f else "other")
def _theme(fmt, name):
    std = _standard(fmt, name)
    if std in ("gtfs", "netex"):
        return "public-transport-scheduled-transport"
    if std == "datex-II":
        return "real-time-traffic-data"
    if std == "gtfs-rt":
        return "real-time-estimated-departure-and-arrival-times"
    return None
def _modes(modes):
    m = (modes or "").lower(); out = []
    if "autocarro" in m: out.append("bus")
    if "elétrico" in m or "eletrico" in m: out.append("tram-light-rail")
    if "metro" in m: out.append("metro-subway-train")
    if "ferrovi" in m or "comboio" in m: out.append("regional-and-local-rail")
    if "bicicleta" in m: out.append("bicycle")
    if "pedonal" in m: out.append("pedestrian")
    if "marítimo" in m or "ferry" in m or "fluvial" in m: out.append("maritime")
    return out
def _esc(t):
    return (t or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
def mobilitydcat(c, fmt="ttl"):
    rows = _catalog_rows(c)
    feeds = {r["nap_id"]: dict(r) for r in c.execute("SELECT * FROM feeds WHERE nap_id IS NOT NULL")}
    agents = {}
    for r in rows:
        agents.setdefault(r["supplier"] or "Fornecedor não indicado", len(agents) + 1)
    if fmt == "jsonld":
        graph = [{"@id": "urn:planeador-nap-pt:catalogo", "@type": "dcat:Catalog",
                  "dct:title": {"@value": "Catálogo de mobilidade derivado do NAP Portugal (protótipo independente)", "@language": "pt"},
                  "dct:description": {"@value": "Metadados mobilityDCAT-AP gerados dos registos publicados no NAP Portugal e dos feeds GTFS integrados. Protótipo independente, sem endosso do IMT/NAPCORE; os dados permanecem nos fornecedores.", "@language": "pt"},
                  "dct:publisher": {"@id": "urn:planeador-nap-pt:agente:planeador"},
                  "foaf:homepage": {"@id": "https://nap-portugal.imt-ip.pt/nap/multimodal"},
                  "dct:language": {"@id": "http://publications.europa.eu/resource/authority/language/POR"},
                  "dct:spatial": {"@id": "http://publications.europa.eu/resource/authority/country/PRT"},
                  "dct:conformsTo": {"@id": "https://w3id.org/mobilitydcat-ap/releases/3.0.0"},
                  "dcat:dataset": [{"@id": f"urn:planeador-nap-pt:dataset:{r['nap_id']}"} for r in rows]}]
        for name, i in agents.items():
            graph.append({"@id": f"urn:planeador-nap-pt:agente:{i}", "@type": "foaf:Agent",
                          "foaf:name": {"@value": name, "@language": "pt"}})
        for r in rows:
            ds = {"@id": f"urn:planeador-nap-pt:dataset:{r['nap_id']}", "@type": "dcat:Dataset",
                  "dct:identifier": {"@value": f"NAP-PT-{r['nap_id']}", "@language": "pt"},
                  "dct:title": {"@value": r["name"], "@language": "pt"},
                  "dct:description": {"@value": r["description"] or r["name"], "@language": "pt"},
                  "dct:publisher": {"@id": f"urn:planeador-nap-pt:agente:{agents[r['supplier'] or 'Fornecedor não indicado']}"},
                  "dct:spatial": {"@id": "http://publications.europa.eu/resource/authority/country/PRT"},
                  "dcat:keyword": [{"@value": r["format"] or "Outro", "@language": "pt"},
                                   {"@value": "integrado" if r["integrated"] else "catalogado", "@language": "pt"}],
                  "dcat:distribution": {"@id": f"urn:planeador-nap-pt:distribuicao:{r['nap_id']}"}}
            if _theme(r["format"], r["name"]):
                ds["mobilitydcatap:mobilityTheme"] = {"@id": "https://w3id.org/mobilitydcat-ap/mobility-theme/" + _theme(r["format"], r["name"])}
            if _modes(r["modes"]):
                ds["mobilitydcatap:transportMode"] = [{"@id": "https://w3id.org/mobilitydcat-ap/transport-mode/" + m} for m in _modes(r["modes"])]
            f = feeds.get(r["nap_id"])
            if f and f.get("feed_start") and f.get("feed_end"):
                ds["dct:temporal"] = {"@type": "dct:PeriodOfTime",
                    "dcat:startDate": {"@value": f"{f['feed_start'][:4]}-{f['feed_start'][4:6]}-{f['feed_start'][6:8]}", "@type": "xsd:date"},
                    "dcat:endDate": {"@value": f"{f['feed_end'][:4]}-{f['feed_end'][4:6]}-{f['feed_end'][6:8]}", "@type": "xsd:date"}}
            graph.append(ds)
            dist = {"@id": f"urn:planeador-nap-pt:distribuicao:{r['nap_id']}", "@type": "dcat:Distribution",
                    "dct:title": {"@value": f"Distribuição {r['format'] or 'Outro'} — {r['name']}", "@language": "pt"},
                    "mobilitydcatap:mobilityDataStandard": {"@id": "https://w3id.org/mobilitydcat-ap/mobility-data-standard/" + _standard(r["format"], r["name"])}}
            if r["access_url"]:
                dist["dcat:accessURL"] = {"@id": r["access_url"]}
                if r["integrated"]:
                    dist["dcat:downloadURL"] = {"@id": r["access_url"]}
            graph.append(dist)
        return json.dumps({"@context": {"dcat": "http://www.w3.org/ns/dcat#", "dct": "http://purl.org/dc/terms/",
            "foaf": "http://xmlns.com/foaf/0.1/", "mobilitydcatap": "https://w3id.org/mobilitydcat-ap#",
            "xsd": "http://www.w3.org/2001/XMLSchema#"}, "@graph": graph}, ensure_ascii=False, indent=2)
    lines = ["# mobilityDCAT-AP gerado a partir do catálogo NAP Portugal sincronizado (protótipo independente)",
             "# Campos sem fonte conhecida ficam em falta — ver /api/interoperability.",
             "@prefix dcat: <http://www.w3.org/ns/dcat#> .", "@prefix dct: <http://purl.org/dc/terms/> .",
             "@prefix foaf: <http://xmlns.com/foaf/0.1/> .",
             "@prefix mobilitydcatap: <https://w3id.org/mobilitydcat-ap#> .",
             "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .", "",
             "<urn:planeador-nap-pt:catalogo> a dcat:Catalog ;",
             '  dct:title "Catálogo de mobilidade derivado do NAP Portugal (protótipo independente)"@pt ;',
             '  dct:description "Metadados mobilityDCAT-AP gerados dos registos publicados no NAP Portugal e dos feeds GTFS integrados. Protótipo independente, sem endosso do IMT/NAPCORE; os dados permanecem nos fornecedores."@pt ;',
             "  dct:publisher <urn:planeador-nap-pt:agente:planeador> ;",
             "  foaf:homepage <https://nap-portugal.imt-ip.pt/nap/multimodal> ;",
             "  dct:language <http://publications.europa.eu/resource/authority/language/POR> ;",
             "  dct:spatial <http://publications.europa.eu/resource/authority/country/PRT> ;",
             "  dct:conformsTo <https://w3id.org/mobilitydcat-ap/releases/3.0.0>" +
             "".join(f" ;\n  dcat:dataset <urn:planeador-nap-pt:dataset:{r['nap_id']}>" for r in rows) + " .", ""]
    for name, i in agents.items():
        lines += [f"<urn:planeador-nap-pt:agente:{i}> a foaf:Agent ;", f'  foaf:name "{_esc(name)}"@pt .', ""]
    for r in rows:
        lines += [f"<urn:planeador-nap-pt:dataset:{r['nap_id']}> a dcat:Dataset ;",
                  f'  dct:identifier "NAP-PT-{r["nap_id"]}"@pt ;',
                  f'  dct:title "{_esc(r["name"])}"@pt ;',
                  f'  dct:description "{_esc(r["description"] or r["name"])}"@pt ;',
                  f"  dct:publisher <urn:planeador-nap-pt:agente:{agents[r['supplier'] or 'Fornecedor não indicado']}> ;",
                  "  dct:spatial <http://publications.europa.eu/resource/authority/country/PRT> ;",
                  f'  dcat:keyword "{_esc(r["format"] or "Outro")}"@pt ;',
                  f'  dcat:keyword "{"integrado" if r["integrated"] else "catalogado"}"@pt ;',
                  f"  dcat:distribution <urn:planeador-nap-pt:distribuicao:{r['nap_id']}>"]
        if _theme(r["format"], r["name"]):
            lines[-1] += " ;"
            lines.append(f"  mobilitydcatap:mobilityTheme <https://w3id.org/mobilitydcat-ap/mobility-theme/{_theme(r['format'], r['name'])}>")
        for m in _modes(r["modes"]):
            lines[-1] += " ;"
            lines.append(f"  mobilitydcatap:transportMode <https://w3id.org/mobilitydcat-ap/transport-mode/{m}>")
        f = feeds.get(r["nap_id"])
        if f and f.get("feed_start") and f.get("feed_end"):
            lines[-1] += " ;"
            lines.append(f'  dct:temporal [ a dct:PeriodOfTime ; dcat:startDate "{f["feed_start"][:4]}-{f["feed_start"][4:6]}-{f["feed_start"][6:8]}"^^xsd:date ; dcat:endDate "{f["feed_end"][:4]}-{f["feed_end"][4:6]}-{f["feed_end"][6:8]}"^^xsd:date ]')
        lines[-1] += " ."; lines.append("")
        lines += [f"<urn:planeador-nap-pt:distribuicao:{r['nap_id']}> a dcat:Distribution ;",
                  f'  dct:title "Distribuição {_esc(r["format"] or "Outro")} — {_esc(r["name"])}"@pt ;',
                  f"  mobilitydcatap:mobilityDataStandard <https://w3id.org/mobilitydcat-ap/mobility-data-standard/{_standard(r['format'], r['name'])}>"]
        if r["access_url"]:
            lines[-1] += " ;"; lines.append(f"  dcat:accessURL <{r['access_url']}>")
            if r["integrated"]:
                lines[-1] += " ;"; lines.append(f"  dcat:downloadURL <{r['access_url']}>")
        lines[-1] += " ."; lines.append("")
    return "\n".join(lines)
def interoperability(c):
    rows = _catalog_rows(c); n = len(rows)
    def cnt(fn): return sum(1 for r in rows if fn(r))
    checks = [
        ("dct:title (obrigatório)", cnt(lambda r: r["name"]), "Nome do registo no NAP."),
        ("dct:description (obrigatório)", n, "Descrição do NAP; sem descrição usa-se o título."),
        ("dct:publisher (obrigatório)", cnt(lambda r: r["supplier"]), "Fornecedor indicado no NAP (foaf:Agent)."),
        ("mobilitydcatap:mobilityTheme (obrigatório)", cnt(lambda r: _theme(r["format"], r["name"])),
         "Mapeado do formato para o vocabulário controlado; formatos genéricos ficam sem tema."),
        ("dct:spatial (obrigatório)", n, "Portugal (PRT); cobertura fina por dataset não consta do catálogo."),
        ("dcat:distribution (obrigatório)", n, "Uma distribuição por registo, com mobilityDataStandard controlado."),
        ("dcat:accessURL na distribuição", cnt(lambda r: r["access_url"]), "URL de acesso do NAP."),
        ("mobilitydcatap:transportMode", cnt(lambda r: _modes(r["modes"])), "Mapeado dos modos do NAP."),
        ("dct:temporal (validade do feed)", c.execute(
            "SELECT count(*) FROM feeds WHERE feed_start!='' AND feed_end!=''").fetchone()[0],
         "Só nos feeds GTFS integrados, a partir do feed_info."),
        ("dct:accrualPeriodicity (obrigatório)", 0, "Periodicidade não consta do catálogo NAP — não inventada."),
        ("dct:license na distribuição", 0, "Licença não consta dos registos — não inventada."),
    ]
    def one(sql):
        try: return c.execute(sql).fetchone()[0]
        except sqlite3.OperationalError: return 0
    field_stats = [
        ("Paragens com coordenadas (StopPlace/Centroid)", one("SELECT count(*) FROM stops WHERE lat IS NOT NULL"), one("SELECT count(*) FROM stops")),
        ("Linhas com nome curto (Line/ShortName)", one("SELECT count(*) FROM routes WHERE short_name!=''"), one("SELECT count(*) FROM routes")),
        ("Linhas com nome longo (Line/Name)", one("SELECT count(*) FROM routes WHERE long_name!=''"), one("SELECT count(*) FROM routes")),
        ("Viagens com destino indicado (DestinationDisplay)", one("SELECT count(*) FROM trips WHERE headsign!=''"), one("SELECT count(*) FROM trips")),
        ("Horários com restrição de embarque/desembarque", one("SELECT count(*) FROM stop_times WHERE pickup>0 OR dropoff>0"), one("SELECT count(*) FROM stop_times")),
    ]
    return {"catalogCount": n, "integratedCount": sum(1 for r in rows if r["integrated"]),
            "checks": [{"label": a, "present": b, "total": n, "note": d} for a, b, d in checks],
            "gaps": ["dct:accrualPeriodicity em falta: o catálogo do NAP não indica a periodicidade de atualização.",
                     "Licença (dct:license) em falta nos registos sincronizados.",
                     "Ponto de contacto (dcat:contactPoint) em falta: sem email/telefone estruturados.",
                     "Cobertura espacial fina em falta: usa-se Portugal (PRT) para todos os datasets.",
                     "Tema de mobilidade em falta nos registos de formato genérico sem mapeamento seguro.",
                     "Verificação interna de presença — não é validação SHACL oficial do NAPCORE."],
            "fieldStats": [{"label": a, "present": b, "total": t} for a, b, t in field_stats],
            "downloads": {"turtle": "/api/mobilitydcat.ttl", "jsonld": "/api/mobilitydcat.jsonld"},
            "netexProfile": {"label": "Minuta v0.1 de perfil NeTEx português (proposta independente, não oficial)",
                             "spec": "/docs/perfil-netex-pt-v0.1.md", "example": "/docs/exemplo-netex-pt.xml"}}

class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)
    def send_json(self, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def send_raw(self, body, ctype, filename=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path.startswith("/docs/"):
            name = os.path.basename(u.path)
            path = os.path.join(os.path.dirname(__file__), "docs", name)
            if os.path.isfile(path):
                ctype = "application/xml" if name.endswith(".xml") else "text/markdown; charset=utf-8"
                return self.send_raw(open(path, encoding="utf-8").read(), ctype)
            return self.send_error(404)
        if not u.path.startswith("/api/"):
            return super().do_GET()
        c = db()
        try:
            if u.path == "/api/state":
                self.send_json({"feeds": [dict(r) for r in c.execute("SELECT * FROM feeds ORDER BY name")]})
            elif u.path == "/api/search":
                term = f"%{q.get('q','')}%"
                self.send_json({"stops": [dict(r) for r in c.execute(
                    "SELECT s.feed,s.stop_id,s.name,s.lat,s.lon,f.name AS feed_name FROM stops s "
                    "JOIN feeds f ON f.id=s.feed WHERE s.name LIKE ? ORDER BY length(s.name) LIMIT 20", (term,))]})
            elif u.path == "/api/coverage":
                # grelha de densidade ~0,05° + contagens por rede (agregação no servidor)
                cells = [dict(r) for r in c.execute(
                    "SELECT round(lat*20)/20 AS lat, round(lon*20)/20 AS lon, feed, count(*) AS n "
                    "FROM stops GROUP BY lat, lon, feed")]
                self.send_json({"cells": cells,
                                "feeds": [dict(r) for r in c.execute("SELECT id,name,mode,status,last_sync,feed_start,feed_end,stops,routes FROM feeds ORDER BY name")]})
            elif u.path == "/api/territories":
                self.send_json(territories(c))
            elif u.path == "/api/catalog":
                self.send_json({"catalog": _catalog_rows(c)})
            elif u.path == "/api/interoperability":
                self.send_json(interoperability(c))
            elif u.path == "/api/mobilitydcat.ttl":
                self.send_raw(mobilitydcat(c, "ttl"), "text/turtle; charset=utf-8", "mobilitydcat-ap-nap-portugal.ttl")
            elif u.path == "/api/mobilitydcat.jsonld":
                self.send_raw(mobilitydcat(c, "jsonld"), "application/ld+json; charset=utf-8", "mobilitydcat-ap-nap-portugal.jsonld")
            elif u.path == "/api/plan":
                d = date.fromisoformat(q.get("date") or date.today().isoformat())
                h, m = (int(x) for x in (q.get("time") or "08:00").split(":"))
                self.send_json({"itineraries": plan(c, q["from"], q["to"], d, h*3600+m*60)})
            else:
                self.send_error(404)
        finally:
            c.close()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"A servir em http://localhost:{port}")
    ThreadingHTTPServer(("", port), H).serve_forever()

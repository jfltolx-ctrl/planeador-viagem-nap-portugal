"""Testes da build estática Cloudflare Pages (GTFS sintético, sem rede)."""
import io, json, os, sqlite3, sys, tempfile, unittest, zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("SYNC_RETRIES", "1")
import build_static
import sync as sync_mod
from test_package import synthetic_gtfs


class StaticBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "data.db")
        self.out = os.path.join(self.tmp.name, "dist")
        zip_path = os.path.join(self.tmp.name, "feed.zip")
        synthetic_gtfs(zip_path)
        db = sqlite3.connect(self.db_path)
        db.executescript(sync_mod.SCHEMA)
        # Segunda rede com transbordo a pé a partir de Oriente (B)
        files = {
            "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n"
                         "B2,Oriente Sul,38.7670,-9.0990\nC,Cascais,38.6960,-9.4210\n",
            "routes.txt": "route_id,route_short_name,route_long_name\nR2,EX2,Outra Linha\n",
            "trips.txt": "trip_id,route_id,service_id,trip_headsign\nT2,R2,S1,Cascais\n",
            "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                            "S1,1,1,1,1,1,1,1,20260101,20271231\n",
            "stop_times.txt": "trip_id,stop_id,stop_sequence,arrival_time,departure_time\n"
                              "T2,B2,1,08:30:00,08:30:00\nT2,C,2,09:00:00,09:00:00\n",
            "feed_info.txt": "feed_start_date,feed_end_date\n20260101,20271231\n",
        }
        zip2 = os.path.join(self.tmp.name, "feed2.zip")
        with zipfile.ZipFile(zip2, "w") as zf:
            for name, content in files.items():
                zf.writestr(name, content)
        sync_mod.sync_feed(db, {"id": "exemplo", "name": "Rede Exemplo", "napId": 99999,
                                "mode": "autocarro", "url": "file://" + zip_path})
        sync_mod.sync_feed(db, {"id": "exemplo2", "name": "Rede Exemplo 2", "napId": 99998,
                                "mode": "comboio", "url": "file://" + zip2})
        db.execute("INSERT INTO catalog VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (99999, "GTFS Exemplo", "Feed de exemplo", "Fornecedor Exemplo", "",
                    "GTFS", "Autocarro", "https://example.invalid/feed.zip", "2026-01-01", 1))
        db.commit(); db.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_outputs_and_limits(self):
        manifest = build_static.build(self.db_path, self.out)
        self.assertEqual(manifest["totals"]["feeds"], 2)
        self.assertEqual(manifest["totals"]["stops"], 4)
        for rel in ("index.html", "app.js", "404.html", "_headers",
                    "data/manifest.json", "data/stops.json", "data/coverage.json",
                    "data/territories.json", "data/interoperability.json",
                    "data/mobilitydcat-ap-nap-portugal.ttl",
                    "data/mobilitydcat-ap-nap-portugal.jsonld",
                    "data/feeds/exemplo.json", "data/feeds/exemplo2.json",
                    "docs/perfil-netex-pt-v0.1.md", "docs/exemplo-netex-pt.xml"):
            path = os.path.join(self.out, rel)
            self.assertTrue(os.path.isfile(path), rel)
            self.assertLessEqual(os.path.getsize(path), build_static.MAX_FILE, rel)
        stops = json.load(open(os.path.join(self.out, "data/stops.json")))
        self.assertEqual(len(stops["stops"]), 4)
        feed = json.load(open(os.path.join(self.out, "data/feeds/exemplo.json")))
        self.assertEqual(len(feed["patterns"]), 1)
        self.assertEqual(feed["trips"][0][4], [8 * 3600])  # dep base 08:00 agrupada
        self.assertEqual(feed["headsigns"], ["Oriente"])
        terr = json.load(open(os.path.join(self.out, "data/territories.json")))
        self.assertEqual(len(terr["entities"]), 25)
        ttl = open(os.path.join(self.out, "data/mobilitydcat-ap-nap-portugal.ttl")).read()
        self.assertIn("mobilitydcatap:mobilityTheme", ttl)
        index = open(os.path.join(self.out, "index.html")).read()
        self.assertIn("não oficial", index)
        self.assertNotIn("/api/", index)

    def test_empty_build_refused(self):
        empty = os.path.join(self.tmp.name, "empty.db")
        db = sqlite3.connect(empty); db.executescript(sync_mod.SCHEMA); db.close()
        with self.assertRaises(SystemExit):
            build_static.build(empty, os.path.join(self.tmp.name, "dist2"))


if __name__ == "__main__":
    unittest.main()

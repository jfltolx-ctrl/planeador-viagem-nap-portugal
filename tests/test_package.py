"""Testes locais com GTFS sintético (sem rede)."""
import io, json, os, sqlite3, sys, tempfile, unittest, zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("SYNC_RETRIES", "1")
import sync as sync_mod
import server as server_mod

def synthetic_gtfs(path):
    files = {
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\nA,Rossio,38.7139,-9.1394\nB,Oriente,38.7678,-9.0994\n",
        "routes.txt": "route_id,route_short_name,route_long_name\nR1,EX1,Linha Exemplo\n",
        "trips.txt": "trip_id,route_id,service_id,trip_headsign\nT1,R1,S1,Oriente\n",
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nS1,1,1,1,1,1,1,1,20260101,20271231\n",
        "stop_times.txt": "trip_id,stop_id,stop_sequence,arrival_time,departure_time,pickup_type,drop_off_type\nT1,A,1,08:00:00,08:00:00,0,1\nT1,B,2,08:20:00,08:20:00,1,0\n",
        "feed_info.txt": "feed_start_date,feed_end_date\n20260101,20271231\n",
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)

class PackageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "data.db")
        self.zip_path = os.path.join(self.tmp.name, "feed.zip")
        synthetic_gtfs(self.zip_path)
        self.db = sqlite3.connect(self.db_path)
        self.db.executescript(sync_mod.SCHEMA)
        self.feed = {"id": "exemplo", "name": "Rede Exemplo", "napId": 99999,
                     "mode": "autocarro", "url": "file://" + self.zip_path}

    def tearDown(self):
        self.db.close(); self.tmp.cleanup()

    def test_sync_feed_and_territories(self):
        sync_mod.sync_feed(self.db, self.feed)
        row = self.db.execute("SELECT status,stops,routes FROM feeds WHERE id='exemplo'").fetchone()
        self.assertEqual(row, ("ok", 2, 1))
        self.db.row_factory = sqlite3.Row
        terr = server_mod.territories(self.db)
        self.assertEqual(len(terr["entities"]), 25)
        aml = next(e for e in terr["entities"] if e["id"] == "aml")
        self.assertEqual(aml["stops"], 2)
        acores = next(e for e in terr["entities"] if e["id"] == "acores")
        self.assertEqual(acores["stops"], 0)
        self.assertIn("sem cobertura integrada", acores["label"])

    def test_failed_feed_keeps_previous(self):
        sync_mod.sync_feed(self.db, self.feed)
        bad = dict(self.feed, url="file:///nao-existe.zip")
        sync_mod.sync_feed(self.db, bad)
        status, stops = self.db.execute(
            "SELECT status,stops FROM feeds WHERE id='exemplo'").fetchone()
        self.assertEqual(status, "erro_com_versao_anterior")
        self.assertEqual(stops, 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM stops").fetchone()[0], 2)

    def test_lock_recovers_stale(self):
        lock_path = self.db_path + ".lock"
        with open(lock_path, "w") as fh:
            json.dump({"pid": 999999, "ts": 0}, fh)  # pid morto + antigo
        with sync_mod.SyncLock(self.db_path):
            self.assertTrue(os.path.exists(lock_path))
        self.assertFalse(os.path.exists(lock_path))

    def test_mobilitydcat_generation(self):
        self.db.execute("INSERT INTO catalog VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (99999, "GTFS Exemplo", "Feed de exemplo", "Fornecedor Exemplo", "",
                         "GTFS", "Autocarro", "https://example.invalid/feed.zip", "2026-01-01", 1))
        self.db.commit(); self.db.row_factory = sqlite3.Row
        ttl = server_mod.mobilitydcat(self.db, "ttl")
        self.assertIn("mobilitydcatap:mobilityTheme", ttl)
        self.assertIn("dataset:99999", ttl)
        doc = json.loads(server_mod.mobilitydcat(self.db, "jsonld"))
        self.assertTrue(any(n.get("@id", "").endswith("dataset:99999") for n in doc["@graph"]))
        inter = server_mod.interoperability(self.db)
        self.assertEqual(inter["catalogCount"], 1)
        self.assertTrue(any(ch["present"] == 0 for ch in inter["checks"]))  # lacunas declaradas

if __name__ == "__main__":
    unittest.main()

"""Small deterministic tests without real machine data."""
import json
import sqlite3
import time
import unittest

import cli


class PowerTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE samples(ts INTEGER PRIMARY KEY,dt,watts,heat_w,ac_w,ac,battery_w,
          wh,full_wh,pct,brightness,displays,gpu_w,gpu_pct,gpu_jobs,gpu_mhz,e_pct,p_pct,
          e_idle,p_idle,irq,temp,kernel,generation,boot,profile,details);
        CREATE TABLE apps(ts,name,cpu);
        CREATE TABLE sleeps(ts,seconds,wh,wake);
        CREATE TABLE incidents(ts,reason);
        CREATE TABLE hourly(ts,seconds,wh);
        """)

    def sample(self, t, dt, w, gen="a", brightness=40):
        controls = json.dumps(dict(status="Discharging", dpms=1, online="0-7",
                                   boost=0, e_max_khz=2424000, p_max_khz=2400000))
        self.db.execute("""INSERT INTO samples(ts,dt,watts,ac,battery_w,wh,brightness,displays,
                            e_pct,p_pct,temp,kernel,generation,boot,profile,details)
                            VALUES(?,?,?,0,10,20,?,1,5,3,32,'K',?,'B','balanced',?)""",
                        (t, dt, w, brightness, gen, controls))
        self.db.execute("INSERT INTO apps VALUES(?, 'orb', 7)", (t,))

    def test_empty(self):
        d = cli.report(self.db, 1, 999)
        self.assertIsNone(d["watts"])
        self.assertIsNone(cli.panel(self.db, 10)["age"])
        self.assertIn("No valid power", cli.page(d, ""))

    def test_weighted_energy_across_gap(self):
        for ts, dt, w in [(10, 0, 4), (20, 10, 8), (40, 20, 10),
                          (1000, 0, 2), (1020, 20, 4)]:
            self.sample(ts, dt, w)
        d = cli.report(self.db, 0, 1100)
        self.assertEqual(d["seconds"], 50)
        self.assertEqual(d["watts"], 6)
        self.assertAlmostEqual(d["wh"], 300 / 3600, places=4)
        self.assertEqual(len(d["history"]), 2)

    def test_matching(self):
        for t in range(10, 300, 10):
            self.sample(t, 10, 4 if t <= 150 else 8, "a" if t <= 150 else "b")
        c = cli.report(self.db, 0, 300)["comparison"]
        self.assertEqual(c["delta_w"], 4)
        self.db.execute("UPDATE samples SET brightness=90 WHERE generation='b'")
        c = cli.report(self.db, 0, 300)["comparison"]
        self.assertEqual(c["matched_seconds"], 0)
        self.assertNotIn("delta_w", c)

    def test_archive(self):
        self.db.executemany("INSERT INTO hourly VALUES(?,?,?)", [(0, 3600, 8), (3600, 3600, 10)])
        self.sample(3600, 0, 10)
        self.sample(3610, 10, 10)
        d = cli.report(self.db, 0, 7200)
        self.assertEqual(d["archived"]["seconds"], 3600)
        self.assertEqual(d["seconds"], 3610)
        self.assertEqual(d["wh"], 8.0278)

    def test_stale(self):
        for t in range(10, 201, 10):
            self.sample(t, 10, 7)
        self.assertEqual(cli.panel(self.db, 200)["minutes"], 120)
        self.assertIsNone(cli.panel(self.db, 400)["watts"])
        self.db.execute("UPDATE samples SET ac=1 WHERE ts=200")
        self.assertIsNone(cli.panel(self.db, 200)["minutes"])

    def test_escaped(self):
        self.db.execute("INSERT INTO incidents VALUES(3, '<script>')")
        page = cli.page(cli.report(self.db, 1, 30), "")
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_window(self):
        self.assertEqual(cli.point("7d", 604801), 1)
        with self.assertRaises(ValueError):
            cli.point("-2w", int(time.time()))


if __name__ == "__main__":
    unittest.main()

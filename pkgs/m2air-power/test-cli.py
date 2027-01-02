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

    def test_battery_and_usb(self):
        for t in range(10, 801, 10):
            self.sample(t, 10, 8)
        self.db.execute("""UPDATE samples SET full_wh=40,details=json_set(details,
                         '$.design_wh',50,'$.cycles',800,'$.usb_sources',0)""")
        d = cli.report(self.db, 0, 800)
        self.assertEqual(d["battery"]["health_pct"], 80)
        self.assertEqual(d["modes"][0]["current_h"], 4)
        self.assertEqual(d["modes"][0]["new_h"], 5.26)
        self.assertIsNone(d["battery"]["usb_output_w"])
        self.assertIn("Output watts unavailable", cli.page(d, ""))
        self.db.execute("UPDATE samples SET details=json_set(details,'$.usb_sources',1) WHERE ts>400")
        modes = cli.report(self.db, 0, 800)["modes"]
        self.assertEqual(len(modes), 2)
        self.assertEqual(sum(m["seconds"] for m in modes), 780)
        self.assertTrue(all(m["current_h"] is None for m in modes))

    def test_distinct_power_contexts(self):
        for t in range(10, 300, 10):
            self.sample(t, 10, 5, "a" if t <= 150 else "b")
        for field, value in (("usb_sources", 1), ("remarkable", 0), ("status", "Charging")):
            self.db.execute("SAVEPOINT change")
            self.db.execute("UPDATE samples SET details=json_set(details,?,?) WHERE generation='b'",
                            ("$." + field, value))
            self.assertEqual(cli.report(self.db, 0, 300)["comparison"]["matched_seconds"], 0)
            self.db.execute("ROLLBACK TO change")
            self.db.execute("RELEASE change")

    def test_preview_energy_is_retained_but_not_credited_to_a_generation(self):
        for t in range(10, 300, 10):
            self.sample(t, 10, 5, "a" if t <= 150 else "b")
        baseline = cli.report(self.db, 0, 300)
        for value in (None, 0, 1):
            self.db.execute("UPDATE samples SET details=json_set(details,'$.collector_installed',?) WHERE generation='b'", (value,))
            report = cli.report(self.db, 0, 300)
            self.assertEqual(report["comparison"]["matched_seconds"], 0)
            self.assertEqual(report["watts"], baseline["watts"])
        self.db.execute("UPDATE samples SET details=json_set(details,'$.collector_installed',1)")
        self.assertEqual(cli.report(self.db, 0, 300)["comparison"], baseline["comparison"])
        self.db.execute("UPDATE samples SET details=json_set(details,'$.collector_installed',0)")
        self.assertEqual(cli.report(self.db, 0, 300)["comparison"]["matched_seconds"], 0)

    def test_matching(self):
        for t in range(10, 300, 10):
            self.sample(t, 10, 4 if t <= 150 else 8, "a" if t <= 150 else "b")
        c = cli.report(self.db, 0, 300)["comparison"]
        self.assertEqual(c["delta_w"], 4)
        self.db.execute("UPDATE samples SET brightness=90 WHERE generation='b'")
        c = cli.report(self.db, 0, 300)["comparison"]
        self.assertEqual(c["matched_seconds"], 0)
        self.assertNotIn("delta_w", c)

    def test_blocks_and_regression(self):
        for i in range(32):
            for j in range(1, 30):
                self.sample(300*i + j*10, 10, 4 + (i % 3) + 3*(i >= 16), "ab"[i >= 16])
        c = cli.report(self.db, 0, 9600)["comparison"]
        self.assertTrue(c["regression_signal"])
        self.assertLess(c["ci95_w"][0], c["delta_w"])
        self.assertEqual(c, cli.report(self.db, 0, 9600)["comparison"])
        self.assertNotIn("ci95_w", cli.report(self.db, 4500, 5100)["comparison"])

    def test_app_snapshots_only_cover_their_own_stable_intervals(self):
        for t in range(10, 171, 10):
            self.sample(t, 10, 5, "a" if t <= 80 else "b")
        self.db.executescript("""
            DELETE FROM apps WHERE ts NOT IN (40,80,100,130,170);
            UPDATE samples SET details=json_set(details,'$.apps_seconds',20)
                WHERE ts IN (40,80,100,130,170);
        """)
        # A has 20 s each at 40 and 80. The scan ending at 100 straddles
        # the generation switch, so B has only the scans at 130 and 170.
        report = cli.report(self.db, 0, 170)
        self.assertEqual(report["comparison"]["matched_seconds"], 40)
        self.assertEqual(report["seconds"], 160)
        self.db.execute("DELETE FROM apps WHERE ts=130")
        report = cli.report(self.db, 0, 170)
        self.assertEqual(report["comparison"]["matched_seconds"], 20)
        self.assertEqual(report["seconds"], 160)

    def test_switch_rates_and_weighted_cpu(self):
        self.sample(30, 10, 6)
        self.sample(50, 20, 6)
        self.db.executescript("""
            CREATE TABLE switches(ts,name,seconds,voluntary_s);
            INSERT INTO switches VALUES(30,'orb',10,10),(50,'orb',20,4);
            UPDATE samples SET details=json_set(details,'$.apps_seconds',dt);
        """)
        d = cli.report(self.db, 0, 60)
        self.assertEqual(d["switches"][0]["voluntary_s"], 6)
        self.assertEqual(d["apps"][0]["cpu_score"], 210)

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

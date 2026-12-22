"""Filesystem fixtures. No access to live sysfs or the desktop bus."""

import contextlib
import io
import os
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(value) + "\n")


class Profiles(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "omarchy-power/omarchnix-m2-profile"
        spec = spec_from_loader("policy", SourceFileLoader("policy", str(path)))
        self.m = m = module_from_spec(spec)
        spec.loader.exec_module(m)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        m.SYS = Path(tmp.name) / "sys"
        m.CPU = m.SYS / "devices/system/cpu"
        m.FREQ = m.CPU / "cpufreq"
        m.STATE = Path(tmp.name) / "state"
        self.ac = m.SYS / "class/power_supply/macsmc-ac/online"
        self.nix = m.SYS / "fs/cgroup/system.slice/nix-daemon.service/cpu.uclamp.max"
        self.bg = (
            m.SYS
            / f"fs/cgroup/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/background.slice/cpu.uclamp.max"
        )
        self.gpu = m.SYS / "class/drm/card0/device"
        self.delay = self.gpu / "power/autosuspend_delay_ms"
        write(self.delay, 200)
        (self.gpu / "driver").symlink_to(m.SYS / "bus/platform/drivers/aurora")
        write(self.gpu / "power/runtime_status", "active")
        write(self.ac, 0)
        write(self.nix, "max")
        write(self.bg, "max")
        write(m.FREQ / "boost", 1)
        for i in range(4, 8):
            write(m.CPU / f"cpu{i}/online", 1)
        self.e = m.FREQ / "policy0"
        self.p = m.FREQ / "policy4"
        write(self.e / "scaling_driver", "apple-cpufreq")
        write(self.e / "related_cpus", "0 1 2 3")
        write(self.p / "related_cpus", "4 5 6 7")
        write(self.e / "affected_cpus", "0 1 2 3")
        write(self.p / "affected_cpus", "4 5 6 7")
        write(self.e / "scaling_available_frequencies", "2424000 2256000 2004000")
        write(self.p / "scaling_available_frequencies", "3204000 2400000 1968000")
        write(self.p / "scaling_boost_frequencies", "3504000")
        write(self.e / "scaling_max_freq", 2424000)
        write(self.p / "scaling_max_freq", 3504000)
        self.ppd = "balanced"
        self.events = []

        def run(*cmd):
            if cmd[:2] == ("busctl", "get-property"):
                return f's "{self.ppd}"'
            if cmd[:2] == ("busctl", "set-property"):
                self.ppd = cmd[-1]
            if cmd[0] == "systemctl":
                self.events.append((cmd, m.read(m.STATE / "active")))
            return ""

        m.run = run

    def change(self, name="", temporary=False):
        self.m.main(["set", "autodetect", name, str(temporary).lower()])

    def test_migration_and_automatic_restore(self):
        m = self.m
        write(m.STATE / "battery", "performance")
        self.change()
        self.assertEqual(m.read(m.STATE / "battery"), "balanced")
        self.assertEqual(m.read(self.p / "scaling_max_freq"), "2400000")
        self.assertEqual(m.read(self.bg), "50.00")
        self.change("performance")
        self.assertEqual(m.read(m.STATE / "battery"), "balanced")
        self.assertEqual(m.read(m.FREQ / "boost"), "1")
        self.change("power-saver", True)
        self.assertEqual(self.events[-1][1], "power-saver")
        self.assertIn("--signal=USR1", self.events[-1][0])
        self.assertEqual(m.read(m.STATE / "battery"), "balanced")
        self.assertEqual(m.read(self.p / "scaling_max_freq"), "1968000")
        self.assertEqual(m.read(m.CPU / "cpu4/online"), "1")
        self.assertEqual(m.read(m.CPU / "cpu5/online"), "0")
        self.assertEqual(m.read(self.delay), "50")
        self.change("endurance")
        self.assertEqual(m.read(m.CPU / "cpu4/online"), "0")
        self.assertEqual(m.read(self.e / "scaling_max_freq"), "2004000")
        write(self.ac, 1)
        self.change()
        self.assertEqual(m.read(self.p / "scaling_max_freq"), "3204000")
        self.assertEqual(m.read(m.CPU / "cpu7/online"), "1")
        self.assertEqual(m.read(self.bg), "max")

    def test_partial_then_missing_hotplug_keeps_all_cores_and_applies_limits(self):
        m = self.m
        for i in range(4, 8):
            (m.CPU / f"cpu{i}/online").unlink()
            self.change("power-saver")
            self.assertEqual(m.read(self.p / "scaling_max_freq"), "1968000")
            self.assertEqual(m.read(self.e / "scaling_max_freq"), "2256000")
            self.change("endurance")
            self.assertEqual(m.read(self.p / "scaling_max_freq"), "1968000")
            self.assertEqual(m.read(self.e / "scaling_max_freq"), "2004000")
            self.assertEqual(
                m.topology(), {"hotplug": False, "online_e": [0, 1, 2, 3], "online_p": [4, 5, 6, 7]}
            )
            for j in range(4, 8):
                path = m.CPU / f"cpu{j}/online"
                if j <= i:
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(m.read(path), "1")
        self.change("power-saver", True)
        self.assertEqual(m.read(m.STATE / "active"), "endurance")
        self.change("balanced")
        self.assertEqual(m.read(self.p / "scaling_max_freq"), "2400000")
        write(self.p / "affected_cpus", "4 5 6")
        with self.assertRaises(ValueError):
            m.verify("balanced", "battery")

    def test_unsupported_runtime_pm(self):
        write(self.gpu / "power/runtime_status", "unsupported")
        self.change("power-saver")
        self.assertEqual(self.m.read(self.delay), "200")

    def test_late_write_failure_or_silent_clamping_restores_topology_caps_ppd_and_preferences(self):
        m = self.m
        self.change("balanced")
        original = Path.write_text

        def snapshot():
            return {f: f.read_bytes() for f in m.SYS.parent.rglob("*") if f.is_file()}

        before = snapshot()
        for silent in (False, True):

            def faulty(path, value, silent=silent):
                if path == self.delay and value.strip() == "50":
                    if silent:
                        return 0
                    raise PermissionError("test")
                return original(path, value)

            with (
                patch.object(Path, "write_text", faulty),
                self.assertRaises((ValueError, PermissionError)),
            ):
                self.change("power-saver")
            self.assertEqual(before, snapshot())
            self.assertEqual(self.ppd, "balanced")
            self.assertEqual(len(self.events), 1)

    def test_stale_source_and_drift(self):
        m = self.m
        with self.assertRaises(ValueError):
            m.main(["set", "ac", "performance", "false"])
        self.change("balanced")

        def active():
            with (
                contextlib.redirect_stdout(io.StringIO()) as out,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                m.main(["list", "--active-state"])
            return [line for line in out.getvalue().splitlines() if line.endswith("\t1")]

        self.assertEqual(active(), ["balanced\t1"])
        write(self.p / "scaling_max_freq", 3204000)
        self.assertEqual(active(), [])


if __name__ == "__main__":
    unittest.main()

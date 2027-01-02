import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import light


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        light.SYS = root
        light.RUNTIME = root
        light.STATE = root / "state"
        self.sensor = root / "bus/iio/devices/iio:device6"
        self.sensor.mkdir(parents=True)
        (self.sensor / "name").write_text("aop-sensors-als")
        (self.sensor / "in_illuminance_input").write_text("100")
        self.ac = root / "class/power_supply/macsmc-ac/online"
        self.ac.parent.mkdir(parents=True)
        self.ac.write_text("1")
        self.dpms = root / "class/drm/card1-eDP-1/dpms"
        self.dpms.parent.mkdir(parents=True)
        self.dpms.write_text("On")
        for device in light.DEVICES.values():
            path = root / "class" / device
            path.mkdir(parents=True)
            (path / "max_brightness").write_text("100")
            (path / "brightness").write_text("45")
        self.level = root / "class" / light.DEVICES["display"] / "brightness"

    def test_sensor(self):
        path = self.sensor / "in_illuminance_input"
        path.write_text("34.2")
        self.assertEqual(light.ambient(), 34.2)
        for value in ("nan", "-1", "inf", "unknown"):
            path.write_text(value)
            with self.assertRaises(ValueError):
                light.ambient()

    def test_policy(self):
        self.assertEqual(light.targets(0, False, -25)["display"], 12)
        self.assertEqual(light.targets(20000, False, 0), {"display": 100, "keyboard": 0})
        self.assertGreater(light.targets(100, True, 0)["display"],
                           light.targets(100, False, 0)["display"])
        self.assertGreater(light.targets(20, False, 0)["keyboard"], 0)

    @patch("light.write")
    def test_blank_and_idle(self, write):
        channel = light.Channel("display")
        for name in ("omarchy-brightness-zero", "m2air-light-idle",
                     "omarchy-brightness-keyboard-kbd_backlight"):
            marker = light.RUNTIME / name
            marker.touch()
            channel.adjust(90)
            marker.unlink()
        self.dpms.write_text("Off")
        channel.adjust(90)
        self.dpms.write_text("On")
        self.level.write_text("0")
        channel.adjust(90)
        write.assert_not_called()

    @patch("light.time.sleep")
    @patch("light.write")
    def test_deadband_transition_manual(self, write, sleep):
        steps = []

        def update(device, value):
            steps.append(value)
            (device / "brightness").write_text(str(value))

        write.side_effect = update
        channel = light.Channel("display")
        channel.adjust(47)
        self.assertFalse(steps)
        channel.adjust(52)
        self.assertEqual(steps, [48, 51, 52])
        self.level.write_text("98")
        channel.adjust(52)
        self.assertFalse(light.automatic("display"))
        light.Channel("display").adjust(52)
        self.assertEqual(self.level.read_text(), "98")
        self.assertTrue(light.automatic("keyboard"))

    @patch("light.write")
    def test_readback_failure(self, write):
        with self.assertRaises(ValueError):
            light.Channel("display").adjust(80)
        self.assertFalse(light.automatic("display"))

    @patch("light.write")
    def test_learn_per_source(self, write):
        light.save("offset", 2)
        light.save("display", "manual")
        self.level.write_text("60")
        light.learn()
        self.assertTrue(light.automatic("display"))
        self.assertEqual(light.offset(True), 4)
        self.assertEqual(light.offset(False), 2)
        self.ac.write_text("0")
        light.save("display", "manual")
        self.level.write_text("42")
        light.learn()
        self.assertEqual(light.offset(False), -6)
        self.assertEqual(light.offset(True), 4)
        with patch("sys.argv", ["m2air-light", "offset", "0"]):
            light.main()
        self.assertEqual([light.offset(ac) for ac in (True, False)], [0, 0])
        write.assert_not_called()

    def test_learn_rejects_transient_and_extreme_levels(self):
        with self.assertRaises(ValueError):
            light.learn()
        light.save("display", "manual")
        self.dpms.write_text("Off")
        with self.assertRaises(ValueError):
            light.learn()
        self.dpms.write_text("On")
        self.level.write_text("100")
        with self.assertRaises(ValueError):
            light.learn()
        self.assertFalse(light.automatic("display"))
        self.assertEqual(light.offset(True), 0)

    def test_learn_saturated(self):
        (self.sensor / "in_illuminance_input").write_text("5000")
        light.save("display", "manual")
        self.level.write_text("85")
        light.learn()
        self.assertEqual(light.targets(5000, True, light.offset(True))["display"], 85)
        light.save("display", "manual")
        self.level.write_text("80")
        with self.assertRaises(ValueError):
            light.learn()
        self.assertFalse(light.automatic("display"))

    def test_manual_auto_between_samples(self):
        channel = light.Channel("display")
        channel.adjust(45)
        light.save("display", "manual")
        self.level.write_text("65")
        light.learn()
        channel.adjust(65)
        self.assertTrue(light.automatic("display"))
        self.assertEqual(channel.expected, 65)

    @patch("light.boottime", side_effect=[100, 100, 410])
    @patch("light.time.sleep")
    def test_suspend_mid_transition(self, sleep, clock):
        def update(device, value):
            (device / "brightness").write_text(str(value))
        with patch("light.write", side_effect=update):
            light.Channel("display").adjust(90)
        self.assertEqual(self.level.read_text(), "48")
        self.assertTrue(light.automatic("display"))


if __name__ == "__main__":
    unittest.main()

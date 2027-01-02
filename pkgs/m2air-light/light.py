"""Follow Apple AOP lux when visible. Respect Omarchy's manual and idle controls."""

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

SYS = Path("/sys")
RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "m2air-light"
DEVICES = {"display": "backlight/apple-panel-bl", "keyboard": "leds/kbd_backlight"}


def ambient():
    for path in (SYS / "bus/iio/devices").glob("iio:device*/in_illuminance_input"):
        if (path.parent / "name").read_text().strip() == "aop-sensors-als":
            lux = float(path.read_text())
            if math.isfinite(lux) and lux >= 0:
                return lux
    raise ValueError("No valid Apple ambient light reading")


def visible():
    markers = ("omarchy-brightness-zero", "m2air-light-idle",
               "omarchy-brightness-keyboard-kbd_backlight")
    if any((RUNTIME / name).exists() for name in markers):
        return False
    if not int((SYS / "class" / DEVICES["display"] / "brightness").read_text()):
        return False
    return any(p.read_text().strip() == "On"
               for p in (SYS / "class/drm").glob("card*-eDP-*/dpms"))


def targets(lux, ac, offset):
    # Logarithmic interpolation between tentative lux anchors. No outdoor cap.
    curve = [(0, 15, 30), (20, 32, 25), (100, 48, 10), (250, 58, 0),
             (1000, 80, 0), (5000, 100, 0)]
    lux = min(lux, curve[-1][0])
    for (a, x, k), (b, y, j) in zip(curve, curve[1:]):
        if lux <= b:
            fraction = math.log((lux + 1) / (a + 1)) / math.log((b + 1) / (a + 1))
            panel = x + (y - x) * fraction + (8 if ac else 0) + offset
            keyboard = (k + (j - k) * fraction) * (1 if ac else 0.7)
            return {"display": max(12, min(100, round(panel))), "keyboard": round(keyboard)}


def preference(name, default):
    try:
        return (STATE / name).read_text().strip()
    except FileNotFoundError:
        return default


def save(name, value):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = STATE / f".{name}-{os.getpid()}"
    tmp.write_text(str(value) + "\n")
    tmp.replace(STATE / name)


def automatic(name):
    return preference(name, "auto") == "auto"


def plugged():
    return bool(int((SYS / "class/power_supply/macsmc-ac/online").read_text()))


def offset_key(ac):
    return "offset-ac" if ac else "offset-battery"


def offset(ac):
    return int(preference(offset_key(ac), preference("offset", "0")))


def learn():
    # Only an explicit user action trains the policy. Idle dimming, lock
    # screens and transient writes from other software are not preferences.
    if automatic("display") or not visible():
        raise ValueError("Choose manual display brightness with the panel awake first")
    panel = SYS / "class" / DEVICES["display"]
    maximum = int((panel / "max_brightness").read_text())
    level = int((panel / "brightness").read_text())
    ac = plugged()
    lux = ambient()
    if maximum <= 0 or level <= 0:
        raise ValueError("Panel unavailable or blank")
    desired = round(level * 100 / maximum)
    # Invert the actual clamped curve, preferring the smallest correction.
    points = next((p for p in sorted(range(-25, 26), key=abs)
                   if targets(lux, ac, p)["display"] == desired), None)
    if points is None:
        raise ValueError("Adjustment exceeds 25 points; keeping manual brightness")
    save(offset_key(ac), points)
    save("display", "auto")


def boottime():
    # Unlike CLOCK_MONOTONIC, this includes time spent in suspend.
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def write(device, value):
    # Use the same logind/brightnessctl access as the existing keyboard shortcuts.
    subprocess.run(["brightnessctl", "-q", "-d", device.name, "set", str(value)],
                   check=True, timeout=2)


class Channel:
    def __init__(self, name):
        self.name = name
        self.expected = None
        self.mode_version = None

    def adjust(self, pct):
        device = SYS / "class" / DEVICES[self.name]
        try:
            version = (STATE / self.name).stat().st_mtime_ns
        except FileNotFoundError:
            version = None
        # A manual → auto round trip can happen between two polls.
        if self.mode_version != version:
            self.expected = None
            self.mode_version = version
        if not device.is_dir() or not automatic(self.name):
            self.expected = None
            return
        maximum = int((device / "max_brightness").read_text())
        level = device / "brightness"
        current = int(level.read_text())
        if self.expected is None:
            self.expected = current
            # A user who already turned their keyboard off should not lose that
            # choice. Previously automated zero is identified across restarts.
            if self.name == "keyboard" and current == 0 and preference("keyboard", "") == "":
                save(self.name, "manual")
                return
        target = round(maximum * pct / 100)
        deadband = max(1, round(0.04 * maximum))
        step = max(1, round(maximum * 0.03))
        if abs(target - current) < deadband and target != 0:
            target = current
        previous = boottime()
        while visible() and automatic(self.name):
            now = boottime()
            if now - previous > 3:
                # Do not finish a pre-suspend transition with a stale target.
                return
            previous = now
            if int(level.read_text()) != self.expected:
                # Any outside write wins, including during a transition.
                save(self.name, "manual")
                self.expected = None
                return
            if target == self.expected:
                return
            value = self.expected + max(-step, min(step, target - self.expected))
            if self.name == "keyboard" and value == 0:
                save("keyboard", "auto")
                self.mode_version = (STATE / self.name).stat().st_mtime_ns
            write(device, value)
            if int(level.read_text()) != value:
                save(self.name, "manual")
                raise ValueError(f"{self.name} readback changed, yielding to manual control")
            self.expected = value
            time.sleep(0.12)


def run():
    channels = [Channel(name) for name in DEVICES]
    filtered = None
    previous = boottime()
    while True:
        try:
            now = boottime()
            if now - previous > 20:
                filtered = None
            previous = now
            if visible() and any(automatic(name) for name in DEVICES):
                lux = ambient()
                if not automatic("display") or channels[0].expected is None:
                    filtered = None
                filtered = lux if filtered is None else 0.65 * filtered + 0.35 * lux
                ac = plugged()
                goals = targets(filtered, ac, offset(ac))
                for channel in channels:
                    if boottime() - now > 10:
                        break
                    channel.adjust(goals[channel.name])
            else:
                filtered = None
                for channel in channels:
                    if not automatic(channel.name):
                        channel.expected = None
            time.sleep(6 if filtered is not None else 12)
        except (OSError, ValueError, subprocess.SubprocessError) as err:
            print(err, file=sys.stderr)
            time.sleep(60)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Use manual, set a comfortable display level, then learn to remember "
        "the correction for this power source and resume auto. "
        "offset POINTS resets both sources."))
    parser.add_argument("action", choices=["status", "auto", "manual", "keyboard-auto",
                                          "keyboard-manual", "offset", "learn", "run"])
    parser.add_argument("points", type=int, nargs="?")
    args = parser.parse_args()
    if args.action == "run":
        run()
    elif args.action == "offset":
        if args.points is None or abs(args.points) > 25:
            parser.error("Choose an offset between -25 and 25 percentage points")
        save("offset", args.points)
        for ac in (False, True):
            (STATE / offset_key(ac)).unlink(missing_ok=True)
    elif args.action == "learn":
        try:
            learn()
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
    elif args.action == "status":
        print(json.dumps({"visible": visible(), "lux": ambient(),
                          "offset": offset(plugged()),
                          "offset_ac": offset(True), "offset_battery": offset(False),
                          **{k: preference(k, "auto") for k in DEVICES}}))
    else:
        name, _, mode = args.action.rpartition("-")
        save(name or "display", mode)


if __name__ == "__main__":
    main()

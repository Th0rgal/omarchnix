#!/usr/bin/env python3
"""AirPods status, 1-click connect/handoff, and PipeWire audio sink switcher for Omarchnix.

Subcommands:
  status             Emit JSON array of paired AirPods / Apple audio devices (with battery & phone state).
  connect <mac>      Connect AirPods via BlueZ and switch PipeWire default audio output to them.
  disconnect <mac>   Disconnect AirPods cleanly so another host (Razr / iPhone) can take over.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time

BLUETOOTHCTL_BIN = "@BLUETOOTHCTL_BIN@"
WPCTL_BIN = "@WPCTL_BIN@"
ADB_BIN = "@ADB_BIN@"

if BLUETOOTHCTL_BIN.startswith("@"):
    BLUETOOTHCTL_BIN = "bluetoothctl"
if WPCTL_BIN.startswith("@"):
    WPCTL_BIN = "wpctl"
if ADB_BIN.startswith("@"):
    ADB_BIN = "adb"


def run_cmd(args: list[str], *, timeout: float = 8.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return (proc.returncode, proc.stdout, proc.stderr)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return (124, "", str(exc))


def is_airpods_device(name: str, icon: str) -> bool:
    low = name.lower()
    if "airpods" in low or "beats" in low:
        return True
    return False


def phone_active_a2dp_suffixes() -> set[str]:
    """Best-effort check whether the USB-connected Android phone currently holds A2DP."""
    rc, out, _ = run_cmd([ADB_BIN, "devices"], timeout=1.5)
    if rc != 0 or "\tdevice" not in out:
        return set()
    rc2, dump, _ = run_cmd(
        [ADB_BIN, "shell", "dumpsys bluetooth_manager 2>/dev/null | grep -A2 'A2dpStateMachine for'"],
        timeout=2.5,
    )
    if rc2 != 0:
        return set()
    suffixes: set[str] = set()
    blocks = dump.split("A2dpStateMachine for ")
    for blk in blocks[1:]:
        if "state=Connected" in blk:
            m = re.search(r"([0-9A-Fa-f]{2}:[0-9A-Fa-f]{2})\b", blk)
            if m:
                suffixes.add(m.group(1).upper())
    return suffixes


def parse_bt_info(mac: str) -> dict[str, object]:
    rc, out, _ = run_cmd([BLUETOOTHCTL_BIN, "info", mac], timeout=3.0)
    if rc != 0:
        return {}
    name = ""
    alias = ""
    icon = ""
    paired = False
    connected = False
    battery = -1
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Name:"):
            name = s.split(":", 1)[1].strip()
        elif s.startswith("Alias:"):
            alias = s.split(":", 1)[1].strip()
        elif s.startswith("Icon:"):
            icon = s.split(":", 1)[1].strip()
        elif s.startswith("Paired:"):
            paired = s.split(":", 1)[1].strip().lower() == "yes"
        elif s.startswith("Connected:"):
            connected = s.split(":", 1)[1].strip().lower() == "yes"
        elif s.startswith("Battery Percentage:"):
            m = re.search(r"\((\d+)\)", s)
            if m:
                battery = int(m.group(1))
    display_name = name or alias or mac
    # Strip Apple's " - Find My" suffix for a cleaner UI label.
    display_name = re.sub(r"\s*-\s*Find My\s*$", "", display_name, flags=re.IGNORECASE)
    return {
        "mac": mac.upper(),
        "name": display_name,
        "icon": icon,
        "paired": paired,
        "connected": connected,
        "battery": battery,
    }


def cmd_status() -> int:
    rc, out, _ = run_cmd([BLUETOOTHCTL_BIN, "devices", "Paired"], timeout=3.0)
    if rc != 0:
        rc, out, _ = run_cmd([BLUETOOTHCTL_BIN, "devices"], timeout=3.0)
    if rc != 0:
        print("[]")
        return 0

    phone_suffixes = phone_active_a2dp_suffixes()
    results = []
    for line in out.splitlines():
        m = re.match(r"^Device\s+([0-9A-Fa-f:]{17})\s+(.*)$", line.strip())
        if not m:
            continue
        mac, label = m.group(1).upper(), m.group(2).strip()
        if not is_airpods_device(label, ""):
            continue
        info = parse_bt_info(mac)
        if not info or not info.get("paired"):
            continue
        suffix = mac[-5:]
        info["onPhone"] = (not info["connected"]) and (suffix in phone_suffixes)
        results.append(info)
    print(json.dumps(results))
    return 0


def set_pipewire_default_sink(mac: str) -> None:
    """Wait briefly for PipeWire to expose bluez_output.<MAC> and set it as default sink."""
    mac_us = mac.upper().replace(":", "_")
    for _ in range(10):
        rc, out, _ = run_cmd([WPCTL_BIN, "status", "-n"], timeout=2.5)
        if rc == 0:
            in_sinks = False
            for line in out.splitlines():
                if "Sinks:" in line:
                    in_sinks = True
                    continue
                if in_sinks and ("Sources:" in line or "Filters:" in line or "Streams:" in line):
                    break
                if in_sinks and mac_us in line.upper():
                    m = re.search(r"(\d+)\.", line)
                    if m:
                        run_cmd([WPCTL_BIN, "set-default", m.group(1)], timeout=2.0)
                        return
        time.sleep(0.4)


def cmd_connect(mac: str) -> int:
    mac = mac.strip().upper()
    if not re.match(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$", mac):
        print(f"Invalid Bluetooth MAC: {mac}", file=sys.stderr)
        return 2
    run_cmd([BLUETOOTHCTL_BIN, "trust", mac], timeout=3.0)
    rc, out, err = run_cmd([BLUETOOTHCTL_BIN, "connect", mac], timeout=12.0)
    if rc != 0 or "Connection successful" not in out:
        msg = (err.strip() or out.strip() or "Failed to connect").splitlines()[-1]
        print(msg, file=sys.stderr)
        return 1
    set_pipewire_default_sink(mac)
    print(json.dumps({"ok": True, "mac": mac, "connected": True}))
    return 0


def cmd_disconnect(mac: str) -> int:
    mac = mac.strip().upper()
    if not re.match(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$", mac):
        print(f"Invalid Bluetooth MAC: {mac}", file=sys.stderr)
        return 2
    rc, out, err = run_cmd([BLUETOOTHCTL_BIN, "disconnect", mac], timeout=8.0)
    if rc != 0:
        msg = (err.strip() or out.strip() or "Failed to disconnect").splitlines()[-1]
        print(msg, file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, "mac": mac, "connected": False}))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__.strip())
        return 0
    sub = argv[1]
    if sub == "status":
        return cmd_status()
    if sub == "connect" and len(argv) == 3:
        return cmd_connect(argv[2])
    if sub == "disconnect" and len(argv) == 3:
        return cmd_disconnect(argv[2])
    print(f"Invalid arguments: {' '.join(argv[1:])}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

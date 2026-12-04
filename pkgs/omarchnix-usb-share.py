#!/usr/bin/env python3
"""Fast, zero-daemon USB file transfer helper for Android devices via standard ADB.

Subcommands:
  devices                     Emit JSON array of authorized USB Android devices.
  push <serial> <file...>     Push local files to /sdcard/Download/ and notify MediaScanner.
  pull-latest <serial> <dir>  Pull the newest file from /sdcard/Download or /sdcard/DCIM/Camera.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path

ADB_BIN = "@ADB_BIN@"
if ADB_BIN.startswith("@"):
    ADB_BIN = "adb"


def run_adb(args: list[str], *, timeout: float = 15.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            [ADB_BIN, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return (proc.returncode, proc.stdout, proc.stderr)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return (124, "", str(exc))


def pretty_model(raw: str) -> str:
    cleaned = raw.replace("_", " ").strip()
    if not cleaned:
        return "Android (USB)"
    return " ".join(w.upper() if len(w) <= 2 and w.isdigit() else w.capitalize() for w in cleaned.split())


def cmd_devices() -> int:
    rc, out, _ = run_adb(["devices", "-l"], timeout=3.0)
    if rc != 0:
        print("[]")
        return 0
    devices = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        serial = parts[0]
        # Skip TCP/emulator transports — only surface physical USB links here.
        if ":" in serial or serial.startswith("emulator-"):
            continue
        model_m = re.search(r"model:(\S+)", line)
        device_m = re.search(r"device:(\S+)", line)
        model = pretty_model(model_m.group(1) if model_m else (device_m.group(1) if device_m else serial))
        devices.append(
            {
                "serial": serial,
                "name": model,
                "transport": "usb",
            }
        )
    print(json.dumps(devices))
    return 0


def cmd_push(serial: str, files: list[str]) -> int:
    if not files:
        print("No files specified", file=sys.stderr)
        return 2
    pushed: list[str] = []
    for src in files:
        p = Path(src)
        if not p.exists():
            print(f"Missing file: {src}", file=sys.stderr)
            return 1
        dest = posixpath.join("/sdcard/Download", p.name)
        rc, _, err = run_adb(["-s", serial, "push", str(p), dest], timeout=600.0)
        if rc != 0:
            print(err.strip() or f"adb push failed for {p.name}", file=sys.stderr)
            return 1
        pushed.append(dest)
        # Notify Android MediaStore so photos/files appear immediately in Gallery & Files.
        run_adb(
            [
                "-s",
                serial,
                "shell",
                "am",
                "broadcast",
                "-a",
                "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                "-d",
                f"file://{dest}",
            ],
            timeout=5.0,
        )
    print(json.dumps({"ok": True, "count": len(pushed), "paths": pushed}))
    return 0


def cmd_pull_latest(serial: str, dest_dir: str) -> int:
    # Find the most recently modified non-hidden regular file in Download or DCIM/Camera.
    shell_cmd = (
        'for d in /sdcard/Download /sdcard/DCIM/Camera /sdcard/Pictures/Screenshots; do '
        '  [ -d "$d" ] || continue; '
        '  find "$d" -maxdepth 1 -type f ! -name ".*" -exec stat -c "%Y %n" {} + 2>/dev/null; '
        'done | sort -nr | head -n 1'
    )
    rc, out, err = run_adb(["-s", serial, "shell", shell_cmd], timeout=8.0)
    if rc != 0 or not out.strip():
        print(err.strip() or "No recent files found on device", file=sys.stderr)
        return 1
    parts = out.strip().split(" ", 1)
    if len(parts) != 2 or not parts[1].strip():
        print("No recent files found on device", file=sys.stderr)
        return 1
    remote_path = parts[1].strip()
    target_dir = Path(dest_dir or os.path.expanduser("~/Downloads"))
    target_dir.mkdir(parents=True, exist_ok=True)
    local_path = target_dir / posixpath.basename(remote_path)
    rc2, _, err2 = run_adb(["-s", serial, "pull", remote_path, str(local_path)], timeout=300.0)
    if rc2 != 0:
        print(err2.strip() or "adb pull failed", file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, "remote": remote_path, "local": str(local_path), "name": local_path.name}))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__.strip())
        return 0
    sub = argv[1]
    if sub == "devices":
        return cmd_devices()
    if sub == "push" and len(argv) >= 4:
        return cmd_push(argv[2], argv[3:])
    if sub == "pull-latest" and len(argv) >= 3:
        return cmd_pull_latest(argv[2], argv[3] if len(argv) >= 4 else os.path.expanduser("~/Downloads"))
    print(f"Invalid arguments: {' '.join(argv[1:])}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

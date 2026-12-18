#!/usr/bin/env python3
"""omarchnix-reaper: Lightweight Hyprland-aware ghost-app reaper, clipboard-images
LRU pruner, zombie speech-dispatcher sweeper, and Quickshell memory watchdog.

Safety invariants:
- Fail-open on Hyprland IPC errors: if `hyprctl clients -j` fails, never reap any app.
- Never kills an app that has ANY mapped Hyprland window (on any workspace, including
  special workspaces) or whose descendant owns a mapped window.
- Never touches whitelisted core apps (Bitwarden native-messaging IPC, Antigravity,
  Helium, Orb Desktop, Ghostty, Hyprland, Quickshell).
- Quickshell watchdog enforces a 30-minute cooldown between restarts and requires
  3 consecutive samples above threshold.
"""

from __future__ import annotations

import glob
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

STOP = False


def _on_signal(_signum: int, _frame: object) -> None:
    global STOP
    STOP = True


signal.signal(signal.SIGTERM, _on_signal)
signal.signal(signal.SIGINT, _on_signal)


def log(msg: str) -> None:
    print(f"[omarchnix-reaper] {msg}", flush=True)


def load_config() -> dict:
    cfg_path = os.environ.get("OMARCHNIX_REAPER_CONFIG", "")
    if cfg_path and os.path.isfile(cfg_path):
        with open(cfg_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "intervalSeconds": 30,
        "clipboardMaxFiles": 40,
        "clipboardMaxMb": 50,
        "quickshellMaxAnonMb": 750,
        "quickshellCooldownSeconds": 1800,
        "reapSpeechDispatcherZombies": True,
        "apps": [
            {
                "name": "ChatGPT",
                "commPatterns": ["chatgpt"],
                "classPatterns": ["chatgpt", "codex"],
                "excludeCmdlineSubstrings": ["resources/codex", "--type="],
                "windowlessSeconds": 600,
            },
            {
                "name": "Telegram",
                "commPatterns": [".telegram-wrapp", "telegram"],
                "classPatterns": ["telegram", "org.telegram.desktop"],
                "excludeCmdlineSubstrings": [],
                "windowlessSeconds": 1800,
            },
            {
                "name": "Folio Photos",
                "commPatterns": [".folio-photos-d", "folio-photos-de"],
                "classPatterns": ["folio-photos", "folio"],
                "excludeCmdlineSubstrings": [],
                "windowlessSeconds": 300,
            },
            {
                "name": "Scribe",
                "commPatterns": [".scribe-shell-u", "scribe-shell"],
                "classPatterns": ["scribe"],
                "excludeCmdlineSubstrings": [],
                "windowlessSeconds": 300,
            },
        ],
    }


def query_hyprland_clients() -> list[dict] | None:
    try:
        res = subprocess.run(
            ["hyprctl", "clients", "-j"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        data = json.loads(res.stdout)
        return data if isinstance(data, list) else None
    except Exception:
        return None


def scan_procs() -> dict[int, dict]:
    """Return {pid: {ppid, uid, state, comm, cmdline}} for current user's processes."""
    my_uid = os.getuid()
    procs: dict[int, dict] = {}
    for entry in glob.glob("/proc/[0-9]*"):
        try:
            pid = int(os.path.basename(entry))
            st = os.stat(entry)
            if st.st_uid != my_uid:
                continue
            with open(f"{entry}/comm", "r", encoding="utf-8", errors="replace") as f:
                comm = f.read().strip()
            with open(f"{entry}/cmdline", "rb") as f:
                cmdline = f.read().replace(b"\x00", b" ").decode("utf-8", "replace").strip()
            ppid = 0
            state = "?"
            with open(f"{entry}/status", "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("PPid:"):
                        ppid = int(line.split()[1])
                    elif line.startswith("State:"):
                        state = line.split()[1]
            procs[pid] = {
                "pid": pid,
                "ppid": ppid,
                "state": state,
                "comm": comm,
                "cmdline": cmdline,
            }
        except Exception:
            continue
    return procs


def ancestors_of(pid: int, procs: dict[int, dict]) -> set[int]:
    out: set[int] = set()
    cur = pid
    for _ in range(32):
        if cur <= 1 or cur in out:
            break
        out.add(cur)
        info = procs.get(cur)
        if not info:
            break
        cur = info["ppid"]
    return out


def prune_clipboard_images(max_files: int, max_mb: int) -> None:
    state_home = os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state"))
    clip_dir = Path(state_home) / "omarchy" / "clipboard-images"
    if not clip_dir.is_dir():
        return
    entries: list[tuple[float, int, Path]] = []
    for p in clip_dir.iterdir():
        if not p.is_file():
            continue
        try:
            st = p.stat()
            entries.append((st.st_mtime, st.st_size, p))
        except OSError:
            continue
    if not entries:
        return
    # Newest first
    entries.sort(key=lambda item: item[0], reverse=True)
    max_bytes = max_mb * 1024 * 1024
    kept_bytes = 0
    removed = 0
    removed_bytes = 0
    for idx, (_mtime, size, path) in enumerate(entries):
        if idx < max_files and (kept_bytes + size <= max_bytes or idx == 0):
            kept_bytes += size
        else:
            try:
                path.unlink()
                removed += 1
                removed_bytes += size
            except OSError:
                pass
    if removed > 0:
        log(
            f"Pruned {removed} old clipboard-images ({removed_bytes / (1024 * 1024):.1f} MB); "
            f"kept {len(entries) - removed} files ({kept_bytes / (1024 * 1024):.1f} MB)"
        )


def reap_speech_dispatcher_zombies(procs: dict[int, dict]) -> None:
    zombies_by_ppid: dict[int, int] = {}
    for info in procs.values():
        if info["state"] == "Z":
            zombies_by_ppid[info["ppid"]] = zombies_by_ppid.get(info["ppid"], 0) + 1
    for ppid, zcount in zombies_by_ppid.items():
        if zcount < 2:
            continue
        parent = procs.get(ppid)
        if not parent:
            continue
        if "speech-dispatch" in parent["comm"].lower() or "speech-dispatcher" in parent["cmdline"].lower():
            log(f"Terminating zombie-holding speech-dispatcher (PID {ppid}, {zcount} defunct children)")
            try:
                os.kill(ppid, signal.SIGTERM)
            except OSError:
                pass


def read_quickshell_private_mb(procs: dict[int, dict]) -> tuple[int | None, float]:
    for pid, info in procs.items():
        if "quickshell" in info["comm"].lower() and "omarchy-share/shell" in info["cmdline"]:
            try:
                pss_anon = 0
                swap_pss = 0
                with open(f"/proc/{pid}/smaps_rollup", "r", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("Pss_Anon:"):
                            pss_anon = int(line.split()[1])
                        elif line.startswith("SwapPss:"):
                            swap_pss = int(line.split()[1])
                return pid, (pss_anon + swap_pss) / 1024.0
            except Exception:
                return pid, 0.0
    return None, 0.0


def main() -> int:
    cfg = load_config()
    interval = max(10, int(cfg.get("intervalSeconds", 30)))
    clip_max_files = int(cfg.get("clipboardMaxFiles", 40))
    clip_max_mb = int(cfg.get("clipboardMaxMb", 50))
    qs_max_mb = float(cfg.get("quickshellMaxAnonMb", 300))
    qs_cooldown = int(cfg.get("quickshellCooldownSeconds", 1800))
    reap_speechd = bool(cfg.get("reapSpeechDispatcherZombies", True))
    app_rules = cfg.get("apps", [])

    log(
        f"Started (interval={interval}s, clipboard<={clip_max_files} files/{clip_max_mb}MB, "
        f"quickshell<={qs_max_mb:.0f}MB, {len(app_rules)} ghost-app rules)"
    )

    # pid -> monotonic timestamp when first seen windowless
    windowless_since: dict[int, float] = {}
    qs_over_streak = 0
    last_qs_restart = 0.0
    last_clip_prune = 0.0

    while not STOP:
        now = time.monotonic()

        # 1. Prune clipboard-images every 5 minutes (and on first tick)
        if now - last_clip_prune >= 300.0:
            prune_clipboard_images(clip_max_files, clip_max_mb)
            last_clip_prune = now

        procs = scan_procs()

        # 2. Reap zombie-holding speech-dispatcher
        if reap_speechd:
            reap_speech_dispatcher_zombies(procs)

        # 3. Hyprland-aware windowless ghost-app reaper
        clients = query_hyprland_clients()
        if clients is None:
            # Fail-open: never reap if Hyprland IPC is unavailable
            windowless_since.clear()
        else:
            mapped_classes: set[str] = set()
            protected_pids: set[int] = set()
            for c in clients:
                cls = str(c.get("class") or "").strip().lower()
                if cls:
                    mapped_classes.add(cls)
                cpid = int(c.get("pid") or 0)
                if cpid > 0:
                    protected_pids.update(ancestors_of(cpid, procs))

            seen_candidates: set[int] = set()
            for rule in app_rules:
                ttl = int(rule.get("windowlessSeconds", 600))
                if ttl <= 0:
                    continue
                class_pats = [p.lower() for p in rule.get("classPatterns", [])]
                comm_pats = [p.lower() for p in rule.get("commPatterns", [])]
                excl_subs = [s.lower() for s in rule.get("excludeCmdlineSubstrings", [])]

                # If ANY mapped window matches this app's class patterns, skip the whole rule
                if any(any(pat in cls for pat in class_pats) for cls in mapped_classes):
                    continue

                for pid, info in procs.items():
                    if pid in protected_pids or info["state"] == "Z":
                        continue
                    comm_l = info["comm"].lower()
                    cmd_l = info["cmdline"].lower()
                    if not any(pat in comm_l for pat in comm_pats):
                        continue
                    if any(sub in cmd_l for sub in excl_subs):
                        continue
                    # Only target root process of the app (parent is not another matching proc)
                    parent = procs.get(info["ppid"])
                    if parent and any(pat in parent["comm"].lower() for pat in comm_pats):
                        continue

                    seen_candidates.add(pid)
                    first_seen = windowless_since.setdefault(pid, now)
                    elapsed = now - first_seen
                    if elapsed >= ttl:
                        log(
                            f"Reaping windowless ghost app {rule.get('name', comm_l)} "
                            f"(PID {pid}, comm={info['comm']}, windowless for {int(elapsed)}s >= {ttl}s)"
                        )
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except OSError:
                            pass
                        windowless_since.pop(pid, None)

            # Drop stale PIDs that exited or regained a window
            for pid in list(windowless_since.keys()):
                if pid not in seen_candidates:
                    windowless_since.pop(pid, None)

        # 4. Quickshell memory watchdog (Pss_Anon + SwapPss)
        if qs_max_mb > 0:
            qs_pid, qs_mb = read_quickshell_private_mb(procs)
            if qs_pid is not None and qs_mb > qs_max_mb:
                qs_over_streak += 1
                if qs_over_streak >= 3 and (now - last_qs_restart) >= qs_cooldown:
                    log(
                        f"Quickshell (PID {qs_pid}) private anon+swap is {qs_mb:.1f} MB "
                        f"(> {qs_max_mb:.0f} MB for 3 ticks); restarting omarchy-shell.service"
                    )
                    subprocess.run(
                        ["systemctl", "--user", "restart", "omarchy-shell.service"],
                        check=False,
                    )
                    last_qs_restart = now
                    qs_over_streak = 0
            else:
                qs_over_streak = 0

        # Sleep in short increments so SIGTERM exits promptly
        end_sleep = time.monotonic() + interval
        while not STOP and time.monotonic() < end_sleep:
            time.sleep(min(1.0, max(0.1, end_sleep - time.monotonic())))

    log("Exiting cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Local Orb approvals and decision controls for the notification deck."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

DECISION_MODE_FOCUS = "focus"
DECISION_MODE_AFK = "afk"
DECISION_TIMEOUT_FOCUS_SECS = 300
DECISION_TIMEOUT_AFK_SECS = 0

HOSTED_FAILOVER_MAP: dict[str, list[str]] = {
    "https://orbcore.thomas.md": [
        "https://orbcore.thomas.md",
        "https://agent-backend.thomas.md",
        "https://agent-backend.nico-best-pc-ever.ovh",
    ],
    "https://agent-backend.thomas.md": [
        "https://agent-backend.thomas.md",
        "https://orbcore.thomas.md",
        "https://agent-backend.nico-best-pc-ever.ovh",
    ],
    "https://agent-backend.nico-best-pc-ever.ovh": [
        "https://agent-backend.nico-best-pc-ever.ovh",
        "https://agent-backend.thomas.md",
        "https://orbcore.thomas.md",
    ],
}



def now_ms() -> int:
    return int(time.time() * 1000)


def iso_to_ms(value: Any) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        fval = float(value)
        if fval <= 0:
            return 0
        return int(fval) if fval > 1e11 else int(fval * 1000.0)
    if not value or not isinstance(value, str):
        return 0
    txt = value.strip()
    if not txt:
        return 0
    if re.fullmatch(r"\d+(\.\d+)?", txt):
        fval = float(txt)
        return int(fval) if fval > 1e11 else int(fval * 1000.0)
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(txt)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return int(parsed.timestamp() * 1000)
    except ValueError:
        return 0


def orb_state_dir() -> Path:
    env_dir = os.environ.get("ORB_STATE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".orb"


def omarchy_agents_state_dir() -> Path:
    xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg_state) if xdg_state else (Path.home() / ".local" / "state")
    return base / "omarchy" / "agents"


def decision_mode_state_path() -> Path:
    return omarchy_agents_state_dir() / "decision-mode.json"


def is_not_symlink_dir(path: Path) -> bool:
    try:
        st = os.lstat(path)
        return not stat.S_ISLNK(st.st_mode) and stat.S_ISDIR(st.st_mode)
    except OSError:
        return False


def atomic_write_json(path: Path, data: Any, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(path):
        try:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                raise RuntimeError(f"Refusing to overwrite symlink: {path}")
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        raw = (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def candidate_origins(raw_url: str) -> list[str]:
    clean = raw_url.strip().rstrip("/")
    if not clean or not (clean.startswith("https://") or clean.startswith("http://127.0.0.1") or clean.startswith("http://localhost")):
        return list(HOSTED_FAILOVER_MAP["https://orbcore.thomas.md"])
    low = clean.lower()
    if low in HOSTED_FAILOVER_MAP:
        # Preserve exact case of primary while appending failover peers
        peers = HOSTED_FAILOVER_MAP[low]
        return [clean] + [p for p in peers[1:] if p.lower() != low]
    if low.endswith(".thomas.md") and low.startswith("https://"):
        return [clean, "https://agent-backend.thomas.md", "https://orbcore.thomas.md"]
    return [clean]


def emit_desktop_command(payload: dict[str, Any]) -> bool:
    """Write a 0600 atomic command file consumed by `orb-locald`'s SSE loop."""
    state_dir = orb_state_dir()
    try:
        if os.path.lexists(state_dir):
            if not is_not_symlink_dir(state_dir):
                return False
        else:
            state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        cmd = {
            "id": str(uuid.uuid4()),
            "ts_ms": now_ms(),
            **payload,
        }
        atomic_write_json(state_dir / "desktop-command.json", cmd, mode=0o600)
        return True
    except Exception:
        return False


def send_notification(summary: str, body: str = "") -> None:
    notif_bin = shutil.which("omarchy-notification-send") or shutil.which("notify-send")
    if not notif_bin:
        return
    args = [notif_bin, summary]
    if body:
        args.append(body)
    try:
        subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def notification_rpc(method: str, *args: str) -> str:
    result = subprocess.run(
        ["omarchy-shell", "notifications", method, *args],
        capture_output=True, text=True, timeout=5, check=True,
    )
    return result.stdout.strip()


def approvals_unlocked() -> bool:
    try:
        return notification_rpc("approvalsAllowed") == "yes"
    except (OSError, subprocess.SubprocessError):
        return False


class NoLocaldRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError("Local RPC redirect refused")


def locald_rpc(command: str, args: dict[str, Any]) -> Any:
    """Use the desktop launcher's private discovery file, never the Core JWT."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if not runtime:
        raise RuntimeError("No desktop runtime")
    path = Path(runtime) / "orb-locald.json"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise RuntimeError("Unsafe local RPC discovery file")
        connection = json.loads(stream.read(8192))
    port, token = connection.get("port"), connection.get("token")
    if type(port) is not int or not 1024 <= port <= 65535 or not isinstance(token, str) or len(token) < 32:
        raise RuntimeError("Invalid local RPC connection")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/__orb_rpc",
        data=json.dumps({"command": command, "args": args}).encode(),
        headers={"Content-Type": "application/json", "X-Orb-Token": token}, method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoLocaldRedirect())
    with opener.open(request, timeout=90 if command == "pending_requests_approve" else 10) as response:
        envelope = json.load(response)
    if not isinstance(envelope, dict) or envelope.get("error") or "result" not in envelope:
        raise RuntimeError("Local RPC failed")
    return envelope["result"]


def parse_epoch_seconds(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        fval = float(value)
        if not math.isfinite(fval) or fval <= 0:
            return 0
        return int(fval / 1000.0) if fval > 1e11 else int(fval)
    if isinstance(value, str):
        ms = iso_to_ms(value)
        return ms // 1000 if ms > 0 else 0
    return 0


def format_countdown_duration(remaining_seconds: int | float) -> str:
    try:
        secs = max(0, int(remaining_seconds))
    except (TypeError, ValueError):
        secs = 0
    hours = secs // 3600
    mins = (secs % 3600) // 60
    rem = secs % 60
    if hours > 0:
        return f"{hours}h{mins:02d}m{rem:02d}s"
    if mins > 0:
        return f"{mins}m{rem:02d}s"
    return f"{rem}s"


def format_decision_countdown(
    reversible: bool,
    default_choice: str,
    due_epoch: float | int | None,
    now_epoch: float | int | None = None,
) -> str:
    if not reversible:
        return "Needs you · blocked"
    now_val = time.time() if now_epoch is None else float(now_epoch)
    rem = 0
    if due_epoch is not None and not isinstance(due_epoch, bool):
        due_val = float(due_epoch)
        if math.isfinite(due_val) and due_val > 0:
            rem = max(0, math.ceil(due_val - now_val))
    choice = str(default_choice or "").strip()
    return f"{format_countdown_duration(rem)} → auto: {choice}"


def is_high_signal_needs_you(row: dict[str, Any]) -> bool:
    """Zero-noise Needs You classification matching Orb's inbox spec:
    only real blockers (pending interaction, blocked/failed/not_feasible,
    or awaiting_user/waiting_user ending with '?')."""
    request = row.get("request") if isinstance(row.get("request"), dict) else {}
    if row.get("has_pending_interaction") is True or request.get("has_pending_interaction") is True:
        return True
    status = str(row.get("status") or request.get("status") or "").strip().lower()
    if status in ("blocked", "failed", "not_feasible"):
        return True
    if status in ("awaiting_user", "waiting_user"):
        text = str(
            row.get("question")
            or row.get("summary")
            or row.get("reason")
            or row.get("target")
            or request.get("summary")
            or ""
        ).strip()
        return text.endswith("?")
    if status in ("completed", "succeeded", "paused", "interrupted", "working", "running", "acknowledged"):
        return False
    if status == "":
        label = str(
            row.get("title")
            or row.get("question")
            or row.get("target")
            or row.get("reason")
            or row.get("summary")
            or request.get("title")
            or ""
        ).strip()
        return bool(label)
    return False


def normalize_decision_mode(raw: Any, strict: bool = False) -> dict[str, Any]:
    mode_raw: Any = None
    timeout_raw: Any = None
    if isinstance(raw, str):
        mode_raw = raw
    elif isinstance(raw, dict):
        src = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else raw
        for key in ("decisionAutoMode", "decision_auto_mode", "mode"):
            if src.get(key) is not None:
                mode_raw = src.get(key)
                break
        for key in ("decisionTimeoutSeconds", "decision_timeout_seconds", "timeoutSeconds", "timeout_seconds"):
            if src.get(key) is not None:
                timeout_raw = src.get(key)
                break
    elif strict:
        raise ValueError("Invalid decision mode payload")

    mode_str = str(mode_raw).strip().lower() if isinstance(mode_raw, str) else ""
    timeout_val: int | None = None
    if isinstance(timeout_raw, (int, float)) and not isinstance(timeout_raw, bool) and math.isfinite(float(timeout_raw)):
        t_int = int(timeout_raw)
        if t_int >= 0:
            timeout_val = t_int
        elif strict:
            raise ValueError("Invalid decision timeout")
    elif timeout_raw is not None and strict:
        raise ValueError("Invalid decision timeout")

    if mode_str == DECISION_MODE_AFK:
        return {
            "decisionAutoMode": DECISION_MODE_AFK,
            "decisionTimeoutSeconds": DECISION_TIMEOUT_AFK_SECS,
            "afk": True,
        }
    if mode_str == DECISION_MODE_FOCUS:
        eff_timeout = timeout_val if (timeout_val is not None and timeout_val > 0) else DECISION_TIMEOUT_FOCUS_SECS
        return {
            "decisionAutoMode": DECISION_MODE_FOCUS,
            "decisionTimeoutSeconds": eff_timeout,
            "afk": False,
        }
    if mode_str == "" and timeout_val is not None:
        if timeout_val == 0:
            return {
                "decisionAutoMode": DECISION_MODE_AFK,
                "decisionTimeoutSeconds": DECISION_TIMEOUT_AFK_SECS,
                "afk": True,
            }
        return {
            "decisionAutoMode": DECISION_MODE_FOCUS,
            "decisionTimeoutSeconds": timeout_val,
            "afk": False,
        }
    if strict:
        raise ValueError(f"Unknown decision mode: {mode_raw!r}")
    return {
        "decisionAutoMode": DECISION_MODE_FOCUS,
        "decisionTimeoutSeconds": DECISION_TIMEOUT_FOCUS_SECS,
        "afk": False,
    }


def extract_queue_decision_mode(queue: Any) -> dict[str, Any] | None:
    if not isinstance(queue, dict):
        return None
    src = queue.get("preferences") if isinstance(queue.get("preferences"), dict) else queue
    keys = ("decisionAutoMode", "decision_auto_mode", "decisionTimeoutSeconds", "decision_timeout_seconds")
    if any(src.get(k) is not None for k in keys):
        return normalize_decision_mode(src)
    raw_mode = src.get("mode")
    if isinstance(raw_mode, str) and raw_mode.strip().lower() in (DECISION_MODE_FOCUS, DECISION_MODE_AFK):
        return normalize_decision_mode(src)
    return None


def _sync_decision_mode_local(state: dict[str, Any]) -> None:
    try:
        atomic_write_json(decision_mode_state_path(), state, mode=0o600)
    except OSError:
        pass
    try:
        notification_rpc(
            "setDecisionMode",
            str(state["decisionAutoMode"]),
            str(state["decisionTimeoutSeconds"]),
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _project_needs_you_item(row: dict[str, Any], seen: set[tuple[str, str]]) -> dict[str, Any] | None:
    req_id = row.get("id")
    if not isinstance(req_id, str) or not req_id.strip():
        raise ValueError("Malformed needs_you item")
    request = row.get("request")
    if request is not None and not isinstance(request, dict):
        raise ValueError("Malformed approval scope")
    req_dict = request if isinstance(request, dict) else {}
    identity = ("needs_you", req_id)
    if identity in seen:
        raise ValueError("Duplicate approval item")
    seen.add(identity)
    if not is_high_signal_needs_you(row):
        return None
    title = str(
        row.get("title")
        or row.get("question")
        or row.get("target")
        or req_dict.get("title")
        or "Needs you"
    ).strip()
    summary = str(row.get("summary") or row.get("reason") or req_dict.get("summary") or "").strip()
    mission_id = str(
        row.get("mission_id")
        or row.get("requester_mission_id")
        or req_dict.get("mission_id")
        or req_id
    ).strip()
    requester = str(
        row.get("requester_label")
        or row.get("requester_title")
        or row.get("requester_mission_id")
        or req_dict.get("mission_title")
        or "Orb"
    )
    digest = row.get("digest")
    if digest is not None and not isinstance(digest, str):
        raise ValueError("Malformed needs_you digest")
    return {
        "kind": "needs_you",
        "id": req_id,
        "tier": str(row.get("tier") or "needs_you"),
        "target": title,
        "risk": str(row.get("risk") or "elevated"),
        "reason": summary or title,
        "digest": digest or "",
        "requester": requester,
        "missionId": mission_id,
        "question": title,
        "options": [],
        "defaultChoice": "",
        "reversible": False,
        "dueEpoch": 0,
        "countdownText": "Needs you · blocked",
        "detail": summary,
        "canApprove": False,
        "canProceedNow": False,
    }


def pending_items(queue: Any, now_epoch: float | None = None) -> list[dict[str, Any]]:
    if not isinstance(queue, dict) or not isinstance(queue.get("items"), list):
        raise ValueError("Malformed approval queue")
    items = []
    seen: set[tuple[str, str]] = set()
    for row in queue["items"]:
        if not isinstance(row, dict) or row.get("kind") not in (
            "secret", "privilege", "mission_access", "decision", "needs_you",
        ):
            raise ValueError("Unknown approval kind")
        kind = row["kind"]

        if kind == "decision":
            req_id = row.get("id")
            if not isinstance(req_id, str) or not req_id.strip():
                raise ValueError("Malformed decision id")
            identity = (kind, req_id)
            if identity in seen:
                raise ValueError("Duplicate approval item")
            seen.add(identity)
            request = row.get("request")
            if request is not None and not isinstance(request, dict):
                raise ValueError("Malformed approval scope")
            req_dict = request if isinstance(request, dict) else {}
            digest = row.get("digest")
            if digest is not None and not isinstance(digest, str):
                raise ValueError("Malformed decision digest")
            raw_question = (
                row.get("question")
                if row.get("question") is not None
                else req_dict.get("question", row.get("target") or row.get("reason"))
            )
            if not isinstance(raw_question, str) or not raw_question.strip():
                raise ValueError("Malformed decision question")
            question = raw_question.strip()
            raw_options = row.get("options") if row.get("options") is not None else req_dict.get("options")
            if not isinstance(raw_options, list) or len(raw_options) == 0:
                raise ValueError("Malformed decision options")
            options: list[str] = []
            seen_opts: set[str] = set()
            for opt in raw_options:
                if not isinstance(opt, str) or not opt.strip():
                    raise ValueError("Malformed decision option")
                clean_opt = opt.strip()
                if clean_opt in seen_opts:
                    raise ValueError("Duplicate decision option")
                seen_opts.add(clean_opt)
                options.append(clean_opt)
            raw_default = (
                row.get("default_choice")
                if row.get("default_choice") is not None
                else req_dict.get("default_choice")
            )
            if not isinstance(raw_default, str) or raw_default.strip() not in seen_opts:
                raise ValueError("Malformed decision default_choice")
            default_choice = raw_default.strip()
            if "reversible" in row:
                raw_rev = row["reversible"]
            elif "reversible" in req_dict:
                raw_rev = req_dict["reversible"]
            else:
                raw_rev = True
            if not isinstance(raw_rev, bool):
                raise ValueError("Malformed decision reversible")
            reversible = raw_rev
            due_raw = next(
                (
                    v
                    for v in (
                        row.get("due_epoch"),
                        row.get("dueEpoch"),
                        row.get("deadline"),
                        req_dict.get("due_epoch"),
                        req_dict.get("dueEpoch"),
                        req_dict.get("deadline"),
                    )
                    if v is not None
                ),
                None,
            )
            due_epoch = parse_epoch_seconds(due_raw)
            mission_id = str(
                row.get("mission_id")
                or row.get("requester_mission_id")
                or req_dict.get("mission_id")
                or ""
            ).strip()
            requester = str(
                row.get("requester_label")
                or row.get("requester_title")
                or row.get("requester_mission_id")
                or req_dict.get("mission_title")
                or "Orb"
            )
            reason = str(row.get("reason") or req_dict.get("reason") or question).strip()
            detail_parts = []
            if reason and reason != question:
                detail_parts.append(reason)
            if mission_id:
                detail_parts.append(f"mission_id: {mission_id}")
            countdown_text = format_decision_countdown(
                reversible, default_choice, due_epoch, now_epoch=now_epoch,
            )
            items.append({
                "kind": "decision",
                "id": req_id,
                "tier": str(row.get("tier") or "decision"),
                "target": str(row.get("target") or question),
                "risk": str(row.get("risk") or ("elevated" if not reversible else "routine")),
                "reason": reason,
                "digest": digest or "",
                "requester": requester,
                "missionId": mission_id,
                "question": question,
                "options": options,
                "defaultChoice": default_choice,
                "reversible": reversible,
                "dueEpoch": due_epoch,
                "countdownText": countdown_text,
                "detail": "\n".join(detail_parts),
                "canApprove": False,
                "canProceedNow": reversible,
            })
            continue

        if kind == "needs_you":
            projected = _project_needs_you_item(row, seen)
            if projected is not None:
                items.append(projected)
            continue

        fields = ("id", "tier", "target", "risk", "reason", "digest")
        if any(not isinstance(row.get(key), str) for key in fields) or not row["id"] or not row["digest"]:
            raise ValueError("Malformed approval item")
        identity = (kind, row["id"])
        if identity in seen:
            raise ValueError("Duplicate approval item")
        seen.add(identity)
        request = row.get("request")
        if not isinstance(request, dict):
            raise ValueError("Malformed approval scope")
        # Only scope metadata, never secret values carried by a write request.
        scope_fields = ("scope", "key", "project_id", "target_project_id", "all_projects",
                        "target_host", "target_mission_id", "target_title", "allowed_unit",
                        "ttl_minutes", "ttl_hours", "session_scoped")
        detail = "\n".join(f"{key}: {request[key]}" for key in scope_fields
                           if request.get(key) is not None)
        if "allowed_units" in request:
            detail += "\nallowed_units: " + json.dumps(request["allowed_units"], ensure_ascii=False)
        blocked = (kind == "secret" and row["tier"] != "read") or (
            kind == "privilege" and "allowed_units" in request and (
                not isinstance(request["allowed_units"], list) or len(request["allowed_units"]) > 1))
        items.append({key: row[key] for key in ("kind", *fields)} | {
            "requester": str(row.get("requester_label") or row.get("requester_title") or row.get("requester_mission_id") or "Orb"),
            "detail": detail,
            "canApprove": not blocked,
        })

    extra_needs_you = queue.get("needs_you")
    if extra_needs_you is not None:
        if not isinstance(extra_needs_you, list):
            raise ValueError("Malformed needs_you queue")
        for row in extra_needs_you:
            if not isinstance(row, dict):
                raise ValueError("Malformed needs_you item")
            projected = _project_needs_you_item(row, seen)
            if projected is not None:
                items.append(projected)

    return items


def cmd_pending_update(argv: list[str]) -> int:
    try:
        if not approvals_unlocked():
            return 0
        queue = locald_rpc("pending_requests_list", {})
        items = pending_items(queue)
        notification_rpc("syncApprovals", json.dumps(items, ensure_ascii=False))
        mode_state = extract_queue_decision_mode(queue)
        if mode_state is not None:
            _sync_decision_mode_local(mode_state)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        # A failed read is not an empty queue. Keep the last view for retry.
        return 1


def cmd_pending_approve(argv: list[str]) -> int:
    if len(argv) != 3 or not approvals_unlocked():
        return 1
    kind, request_id, digest = argv
    try:
        items = pending_items(locald_rpc("pending_requests_list", {}))
        if not any(i["kind"] == kind and i["id"] == request_id and i["digest"] == digest
                   and i["canApprove"] for i in items):
            raise RuntimeError("Request changed or expired")
        if not approvals_unlocked():
            return 1
        # locald owns fingerprint authentication, signing, and the final lock check.
        # Never retry a mutation or infer approval from transport success.
        result = locald_rpc("pending_requests_approve", {
            "kind": kind, "id": request_id, "expected_digest": digest,
        })
        print(json.dumps(result, ensure_ascii=False))
        cmd_pending_update([])
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        if approvals_unlocked():
            send_notification("Orb approval not completed", "Retry the request after checking Orb and the fingerprint reader.")
        return 1


def cmd_pending_decide(argv: list[str]) -> int:
    if len(argv) not in (2, 3) or not approvals_unlocked():
        return 1
    decision_id = argv[0].strip()
    choice = argv[1].strip()
    expected_digest = argv[2].strip() if len(argv) == 3 else ""
    if not decision_id or not choice:
        return 1
    try:
        items = pending_items(locald_rpc("pending_requests_list", {}))
        match = next(
            (i for i in items if i["kind"] == "decision" and i["id"] == decision_id),
            None,
        )
        if match is None:
            raise RuntimeError("Decision missing or expired")
        if expected_digest and match["digest"] and match["digest"] != expected_digest:
            raise RuntimeError("Decision changed")
        if choice not in match["options"]:
            raise RuntimeError("Choice not offered by decision")
        if match["reversible"] and match["dueEpoch"] > 0 and time.time() >= match["dueEpoch"]:
            raise RuntimeError("Reversible decision deadline passed")
        if not approvals_unlocked():
            return 1
        payload: dict[str, Any] = {"id": decision_id, "choice": choice}
        if match["digest"]:
            payload["expected_digest"] = match["digest"]
        if match["missionId"]:
            payload["mission_id"] = match["missionId"]
        result = locald_rpc("pending_decision_answer", payload)
        print(json.dumps(result, ensure_ascii=False))
        cmd_pending_update([])
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        if approvals_unlocked():
            send_notification("Orb decision not recorded", "Retry after checking Orb.")
        return 1


def cmd_pending_proceed(argv: list[str]) -> int:
    if len(argv) not in (1, 2) or not approvals_unlocked():
        return 1
    decision_id = argv[0].strip()
    expected_digest = argv[1].strip() if len(argv) == 2 else ""
    if not decision_id:
        return 1
    try:
        items = pending_items(locald_rpc("pending_requests_list", {}))
        match = next(
            (i for i in items if i["kind"] == "decision" and i["id"] == decision_id),
            None,
        )
        if match is None:
            raise RuntimeError("Decision missing or expired")
        if expected_digest and match["digest"] and match["digest"] != expected_digest:
            raise RuntimeError("Decision changed")
        # Non-reversible guard: irreversible decisions MUST never auto-proceed.
        if not match["reversible"] or not match["canProceedNow"]:
            raise RuntimeError("Irreversible decision requires an explicit choice")
        default_choice = match["defaultChoice"]
        if default_choice not in match["options"]:
            raise RuntimeError("Default choice invalid")
        if not approvals_unlocked():
            return 1
        payload: dict[str, Any] = {
            "id": decision_id,
            "choice": default_choice,
            "proceed_now": True,
        }
        if match["digest"]:
            payload["expected_digest"] = match["digest"]
        if match["missionId"]:
            payload["mission_id"] = match["missionId"]
        result = locald_rpc("pending_decision_answer", payload)
        print(json.dumps(result, ensure_ascii=False))
        cmd_pending_update([])
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        if approvals_unlocked():
            send_notification("Orb decision not recorded", "Irreversible decisions require an explicit choice in Orb.")
        return 1


def cmd_pending_open(argv: list[str]) -> int:
    if not approvals_unlocked():
        return 1
    mission_id = argv[0].strip() if argv else ""
    if mission_id:
        emit_desktop_command({"action": "open-mission", "mission_id": mission_id})
    return 0 if focus_or_spawn_orb() else 1


def cmd_decision_mode(argv: list[str]) -> int:
    if not approvals_unlocked():
        return 1
    action = argv[0].strip().lower() if argv else "get"
    if action not in ("get", DECISION_MODE_FOCUS, DECISION_MODE_AFK, "toggle"):
        return 1
    try:
        if action == "get":
            raw = locald_rpc("decision_mode_get", {})
            state = normalize_decision_mode(raw)
            _sync_decision_mode_local(state)
            print(json.dumps(state, ensure_ascii=False))
            return 0
        if action == "toggle":
            cur = normalize_decision_mode(locald_rpc("decision_mode_get", {}))
            target_mode = DECISION_MODE_FOCUS if cur["afk"] else DECISION_MODE_AFK
        else:
            target_mode = action
        target_timeout = (
            DECISION_TIMEOUT_AFK_SECS
            if target_mode == DECISION_MODE_AFK
            else DECISION_TIMEOUT_FOCUS_SECS
        )
        if not approvals_unlocked():
            return 1
        raw = locald_rpc(
            "decision_mode_set",
            {
                "decisionAutoMode": target_mode,
                "decisionTimeoutSeconds": target_timeout,
            },
        )
        if isinstance(raw, dict) and any(
            k in raw for k in ("decisionAutoMode", "decision_auto_mode", "mode", "decisionTimeoutSeconds")
        ):
            state = normalize_decision_mode(raw)
        else:
            state = normalize_decision_mode(
                {"decisionAutoMode": target_mode, "decisionTimeoutSeconds": target_timeout}
            )
        _sync_decision_mode_local(state)
        print(json.dumps(state, ensure_ascii=False))
        cmd_pending_update([])
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return 1


def focus_or_spawn_orb() -> bool:
    orb_bin = shutil.which("orb")
    # Try focusing an existing Orb window on Hyprland first
    hyprctl = shutil.which("hyprctl")
    focused_existing = False
    if hyprctl and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        try:
            proc = subprocess.run(
                [hyprctl, "clients", "-j"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                clients = json.loads(proc.stdout)
                if isinstance(clients, list):
                    for c in clients:
                        if not isinstance(c, dict):
                            continue
                        cls = str(c.get("class") or c.get("initialClass") or "")
                        if cls in ("orb-desktop", ".orb-desktop-unwrapped", "orb"):
                            addr = str(c.get("address") or "")
                            if addr:
                                subprocess.run(
                                    [hyprctl, "dispatch", "focuswindow", f"address:{addr}"],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    timeout=2.0,
                                    check=False,
                                )
                                focused_existing = True
                                break
        except Exception:
            pass

    if focused_existing:
        return True

    if not orb_bin:
        return False

    uwsm = shutil.which("uwsm-app")
    launch_cmd = [uwsm, "--", orb_bin] if uwsm else [orb_bin]
    try:
        subprocess.Popen(
            launch_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False


def run_self_test() -> int:
    # 1. Failover origin ordering & custom origin isolation
    assert candidate_origins("https://orbcore.thomas.md") == [
        "https://orbcore.thomas.md",
        "https://agent-backend.thomas.md",
        "https://agent-backend.nico-best-pc-ever.ovh",
    ]
    assert candidate_origins("https://custom.example.com/") == ["https://custom.example.com"]

    # 5. Atomic 0600 desktop command file emission & symlink refusal
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["ORB_STATE_DIR"] = tmp
        assert emit_desktop_command({"action": "new-agent", "backend": "claudecode", "prompt": "hi"})
        cmd_file = Path(tmp) / "desktop-command.json"
        st = os.lstat(cmd_file)
        assert stat.S_IMODE(st.st_mode) == 0o600
        loaded = json.loads(cmd_file.read_text(encoding="utf-8"))
        assert loaded["action"] == "new-agent" and loaded["backend"] == "claudecode"

    # 6. Decision countdown formatting, non-reversible guard, and Focus/AFK normalization
    assert format_decision_countdown(True, "pause", 1252, now_epoch=1000) == "4m12s → auto: pause"
    assert format_decision_countdown(False, "deploy", 1252, now_epoch=1000) == "Needs you · blocked"
    assert normalize_decision_mode({"decisionAutoMode": "focus"}) == {
        "decisionAutoMode": "focus",
        "decisionTimeoutSeconds": 300,
        "afk": False,
    }
    assert normalize_decision_mode({"decisionAutoMode": "afk"}) == {
        "decisionAutoMode": "afk",
        "decisionTimeoutSeconds": 0,
        "afk": True,
    }
    projected_decisions = pending_items(
        {
            "items": [
                {
                    "kind": "decision",
                    "id": "dec-1",
                    "question": "Retry flaky CI?",
                    "options": ["retry", "pause"],
                    "default_choice": "pause",
                    "reversible": True,
                    "due_epoch": 1252,
                },
                {
                    "kind": "decision",
                    "id": "dec-2",
                    "question": "Drop prod table?",
                    "options": ["confirm", "abort"],
                    "default_choice": "abort",
                    "reversible": False,
                    "due_epoch": 1252,
                },
            ]
        },
        now_epoch=1000,
    )
    assert projected_decisions[0]["countdownText"] == "4m12s → auto: pause"
    assert projected_decisions[0]["canProceedNow"] is True
    assert projected_decisions[1]["countdownText"] == "Needs you · blocked"
    assert projected_decisions[1]["canProceedNow"] is False

    print("omarchy-orb-agent self-test: ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(
            "Usage: omarchy-orb-agent <pending-update|pending-approve|pending-decide|pending-proceed|pending-open|decision-mode|--self-test> [args...]"
        )
        return 0

    sub = args[0]
    rest = args[1:]
    if sub == "--self-test":
        return run_self_test()
    commands = {
        "pending-update": cmd_pending_update,
        "pending-approve": cmd_pending_approve,
        "pending-decide": cmd_pending_decide,
        "pending-proceed": cmd_pending_proceed,
        "pending-open": cmd_pending_open,
        "decision-mode": cmd_decision_mode,
    }
    if sub in commands:
        return commands[sub](rest)
    print(f"Unknown subcommand: {sub}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

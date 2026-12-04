#!/usr/bin/env python3
"""Captive portal discovery, URL extraction, and browser sign-in helper for Omarchnix.

Subcommands:
  probe [--iface <dev>]   Emit JSON describing captive-portal state and discovered login URL.
  open  <url>             Open the validated portal URL in Helium (or default browser) and
                          poll NetworkManager connectivity until sign-in completes.
  copy  <url>             Copy the validated portal URL to the Wayland clipboard.
"""

from __future__ import annotations

import fcntl
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

DEFAULT_PROBE_URL = "http://nmcheck.gnome.org/check_network_status.txt"
DEFAULT_PROBE_EXPECTED = "NetworkManager is online"
FALLBACK_PROBE_URL = "http://detectportal.firefox.com/success.txt"
FALLBACK_PROBE_EXPECTED = "success"
APPLE_PROBE_URL = "http://captive.apple.com/hotspot-detect.html"
APPLE_PROBE_EXPECTED = "Success"

USER_AGENT = "Omarchnix-CaptivePortal/1.0"
MAX_URL_LEN = 4096
PORTAL_KEYWORDS = (
    "portal",
    "captive",
    "splash",
    "login",
    "signin",
    "sign-in",
    "auth",
    "hotspot",
    "guest",
    "wifi",
    "wi-fi",
    "welcome",
    "wispr",
    "network-auth",
    "meraki",
    "aruba",
    "unifi",
    "ruckus",
    "boingo",
    "gogoair",
)


def run_cmd(
    args: list[str],
    *,
    timeout: float = 3.0,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            args,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            env=env,
        )
        return (
            proc.returncode,
            proc.stdout.decode("utf-8", errors="replace"),
            proc.stderr.decode("utf-8", errors="replace"),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return (124, "", "")


def c_locale_env() -> dict[str, str]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    return env


def sanitize_url(raw: str | None, base_url: str | None = None) -> str:
    if not raw:
        return ""
    candidate = html.unescape(raw).strip()
    if not candidate or len(candidate) > MAX_URL_LEN:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in candidate):
        return ""
    if base_url and not re.match(r"^https?://", candidate, re.IGNORECASE):
        candidate = urllib.parse.urljoin(base_url, candidate)
    parsed = urllib.parse.urlsplit(candidate)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    if len(candidate) > MAX_URL_LEN:
        return ""
    return candidate


def compact_display_url(url: str) -> str:
    if not url:
        return ""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.netloc
    path = parsed.path or ""
    if path == "/":
        path = ""
    shown = host + path
    if parsed.query:
        shown += "?…"
    return shown


def detect_browser_name() -> str:
    rc, out, _ = run_cmd(["omarchy-cmd-default-browser"], timeout=1.5)
    desktop = out.strip().lower() if rc == 0 else ""
    if "helium" in desktop:
        return "Helium"
    if "firefox" in desktop:
        return "Firefox"
    if "brave" in desktop:
        return "Brave"
    if "chromium" in desktop:
        return "Chromium"
    if "chrome" in desktop:
        return "Chrome"
    if "vivaldi" in desktop:
        return "Vivaldi"
    if shutil.which("helium"):
        return "Helium"
    return "Browser"


def default_route_iface() -> str:
    rc, out, _ = run_cmd(["ip", "-4", "-j", "route", "show", "default"], timeout=1.5)
    if rc == 0 and out.strip():
        try:
            routes = json.loads(out)
            routes.sort(key=lambda r: int(r.get("metric", 0)))
            for route in routes:
                dev = str(route.get("dev") or "")
                if dev:
                    return dev
        except (ValueError, TypeError):
            pass
    return ""


def list_nm_devices() -> list[dict[str, str]]:
    rc, out, _ = run_cmd(
        ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"],
        timeout=2.0,
        env=c_locale_env(),
    )
    if rc != 0:
        return []
    devices: list[dict[str, str]] = []
    for line in out.splitlines():
        if not line:
            continue
        # nmcli -t escapes literal ':' with '\:'
        parts = re.split(r"(?<!\\):", line, maxsplit=3)
        if len(parts) < 4:
            continue
        devices.append(
            {
                "device": parts[0].replace("\\:", ":"),
                "type": parts[1].replace("\\:", ":"),
                "state": parts[2].replace("\\:", ":"),
                "connection": parts[3].replace("\\:", ":"),
            }
        )
    return devices


def pick_target_device(requested_iface: str | None) -> dict[str, str]:
    devices = list_nm_devices()
    if requested_iface:
        for d in devices:
            if d["device"] == requested_iface:
                return d
    # Prefer connected Wi-Fi (captive portals overwhelmingly live on Wi-Fi, even
    # when the user temporarily plugged in USB tethering to work around one).
    for d in devices:
        if d["type"] == "wifi" and d["state"].startswith("connected"):
            return d
    for d in devices:
        if d["type"] == "wifi" and d["state"].startswith("connecting"):
            return d
    default_dev = default_route_iface()
    if default_dev:
        for d in devices:
            if d["device"] == default_dev:
                return d
    for d in devices:
        if d["state"].startswith("connected") and d["type"] in ("wifi", "ethernet"):
            return d
    return {"device": "", "type": "", "state": "disconnected", "connection": ""}


def nm_device_details(iface: str) -> dict[str, Any]:
    if not iface:
        return {"gateway": "", "dhcp_captive_uri": "", "ssid": ""}
    rc, out, _ = run_cmd(
        ["nmcli", "-t", "-f", "GENERAL.CONNECTION,IP4.GATEWAY,DHCP4", "device", "show", iface],
        timeout=2.0,
        env=c_locale_env(),
    )
    gateway = ""
    ssid = ""
    dhcp_captive_uri = ""
    if rc == 0:
        for line in out.splitlines():
            if line.startswith("GENERAL.CONNECTION:"):
                ssid = line.split(":", 1)[1].strip()
            elif line.startswith("IP4.GATEWAY:"):
                gw = line.split(":", 1)[1].strip()
                if gw and gw != "--":
                    gateway = gw
            elif "captive_portal" in line.lower() or "option_114" in line.lower():
                val = line.split("=", 1)[1].strip() if "=" in line else ""
                uri = sanitize_url(val)
                if uri:
                    dhcp_captive_uri = uri
    return {"gateway": gateway, "dhcp_captive_uri": dhcp_captive_uri, "ssid": ssid}


def nm_connectivity_state() -> str:
    rc, out, _ = run_cmd(
        ["nmcli", "networking", "connectivity"],
        timeout=2.0,
        env=c_locale_env(),
    )
    if rc != 0:
        return "unknown"
    val = out.strip().lower()
    if val in ("portal", "limited", "full", "none", "unknown"):
        return val
    return "unknown"


def curl_http(url: str, *, timeout: float = 4.5, accept: str | None = None) -> tuple[int, dict[str, str], str]:
    """Perform a single non-redirecting HTTP GET via curl. Returns (status_code, lower_headers, body)."""
    cmd = [
        "curl",
        "-sS",
        "-i",
        "--noproxy",
        "*",
        "--max-redirs",
        "0",
        "--connect-timeout",
        f"{min(timeout, 3.5):.1f}",
        "--max-time",
        f"{timeout:.1f}",
        "-A",
        USER_AGENT,
        "-H",
        "Cache-Control: no-cache, no-store",
        "-H",
        "Pragma: no-cache",
    ]
    if accept:
        cmd.extend(["-H", f"Accept: {accept}"])
    cmd.append(url)
    rc, out, _ = run_cmd(cmd, timeout=timeout + 1.0)
    if rc != 0 or not out:
        return (0, {}, "")

    sep = "\r\n\r\n" if "\r\n\r\n" in out else "\n\n"
    if sep in out:
        head, body = out.split(sep, 1)
    else:
        head, body = out, ""

    lines = head.splitlines()
    if not lines:
        return (0, {}, "")
    m = re.match(r"^HTTP/\S+\s+(\d{3})", lines[0].strip())
    status = int(m.group(1)) if m else 0
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return (status, headers, body)


def extract_url_from_body(body: str, base_url: str) -> tuple[str, str]:
    """Extract a captive-portal URL from WISPr XML, HTML meta refresh, JS redirect, or anchor."""
    if not body:
        return ("", "")

    # 1. WISPr <LoginURL>...</LoginURL> (Cisco Meraki, Aruba, Boingo, Orange, etc.)
    m = re.search(r"<LoginURL>\s*([^<\s]+)\s*</LoginURL>", body, re.IGNORECASE)
    if m:
        url = sanitize_url(m.group(1), base_url)
        if url:
            return (url, "wispr")

    # 2. <meta http-equiv="refresh" content="0;url=...">
    m = re.search(
        r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\'][^"\']*url\s*=\s*([^"\'>\s;]+)',
        body,
        re.IGNORECASE,
    )
    if m:
        url = sanitize_url(m.group(1), base_url)
        if url:
            return (url, "html-meta")

    # 3. JS window.location / location.href / location.replace(...)
    m = re.search(
        r'(?:window\.)?location(?:\.href)?\s*=\s*["\']([^"\']+)["\']|location\.replace\(\s*["\']([^"\']+)["\']\s*\)',
        body,
        re.IGNORECASE,
    )
    if m:
        url = sanitize_url(m.group(1) or m.group(2), base_url)
        if url:
            return (url, "html-meta")

    # 4. Simple redirect page anchor: <a href="...">redirected</a>
    m = re.search(r'<a[^>]+href=["\']([^"\']+)["\']', body, re.IGNORECASE)
    if m:
        url = sanitize_url(m.group(1), base_url)
        if url:
            return (url, "html-meta")

    return ("", "")


def probe_rfc8908(api_url: str) -> tuple[bool, str]:
    status, _, body = curl_http(api_url, timeout=2.0, accept="application/captive+json")
    if status != 200 or not body:
        return (False, "")
    try:
        data = json.loads(body)
    except ValueError:
        return (False, "")
    if data.get("captive") is True:
        user_url = sanitize_url(str(data.get("user-portal-url") or ""))
        if user_url:
            return (True, user_url)
    return (False, "")


def probe_http_endpoint(url: str, expected: str, *, substring: bool = False) -> tuple[str, str, str]:
    """Return (verdict, portal_url, source) where verdict is 'full' | 'portal' | 'error'."""
    status, headers, body = curl_http(url, timeout=4.5)
    if status == 0:
        return ("error", "", "")

    if status in (301, 302, 303, 307, 308):
        loc = sanitize_url(headers.get("location"), url)
        if loc:
            return ("portal", loc, "http-redirect")
        body_url, body_src = extract_url_from_body(body, url)
        return ("portal", body_url or url, body_src or "http-redirect")

    if status == 511:
        loc = sanitize_url(headers.get("location"), url)
        body_url, body_src = extract_url_from_body(body, url)
        return ("portal", loc or body_url or url, body_src or "http-511")

    if status == 200:
        matched = (expected in body) if substring else body.strip().startswith(expected)
        if matched:
            return ("full", "", "")
        body_url, body_src = extract_url_from_body(body, url)
        return ("portal", body_url or url, body_src or "http-body")

    if status in (401, 403):
        body_url, body_src = extract_url_from_body(body, url)
        if body_url:
            return ("portal", body_url, body_src)

    return ("error", "", "")


def looks_like_portal_url(url: str, gateway: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if not host or host == gateway:
        return False
    haystack = (host + parsed.path + "?" + parsed.query).lower()
    return any(kw in haystack for kw in PORTAL_KEYWORDS)


def probe_gateway(gateway: str, *, nm_is_portal: bool) -> tuple[bool, str, str]:
    """Probe http://<gateway>/ directly (works even when another interface owns the default route)."""
    if not gateway:
        return (False, "", "")
    gw_url = f"http://{gateway}/"
    status, headers, body = curl_http(gw_url, timeout=3.0)
    if status == 0:
        return (False, "", "")

    has_wispr = "wispaccessgatewayparam" in body.lower() or "<loginurl>" in body.lower()
    loc = sanitize_url(headers.get("location"), gw_url) if status in (301, 302, 303, 307, 308, 511) else ""
    body_url, body_src = extract_url_from_body(body, gw_url)

    if status == 511:
        return (True, loc or body_url or gw_url, body_src or "gateway-511")

    if has_wispr:
        return (True, loc or body_url or gw_url, "wispr" if body_src == "wispr" and not loc else "gateway-redirect")

    if loc and looks_like_portal_url(loc, gateway):
        return (True, loc, "gateway-redirect")

    if body_url and looks_like_portal_url(body_url, gateway):
        return (True, body_url, body_src or "gateway-redirect")

    # Only fall back to the gateway URL itself when NM already confirmed a portal.
    if nm_is_portal:
        return (True, loc or body_url or gw_url, "nm-portal")

    return (False, "", "")


def cmd_probe(requested_iface: str | None) -> int:
    browser_name = detect_browser_name()
    target = pick_target_device(requested_iface)
    iface = target["device"]
    if not iface or not target["state"].startswith("connected"):
        reported_state = "connecting" if (iface and target["state"].startswith("connecting")) else "none"
        print(
            json.dumps(
                {
                    "state": reported_state,
                    "portalDetected": False,
                    "portalUrl": "",
                    "displayUrl": "",
                    "fallbackUrl": DEFAULT_PROBE_URL,
                    "source": "",
                    "iface": iface,
                    "ssid": target["connection"] if reported_state == "connecting" else "",
                    "gateway": "",
                    "secondaryWifi": False,
                    "browserName": browser_name,
                }
            )
        )
        return 0

    details = nm_device_details(iface)
    gateway = details["gateway"]
    ssid = details["ssid"] or target["connection"]
    def_iface = default_route_iface()
    secondary_wifi = target["type"] == "wifi" and bool(def_iface) and def_iface != iface
    nm_state = nm_connectivity_state()
    nm_is_portal = nm_state == "portal"

    portal_detected = False
    portal_url = ""
    source = ""
    # Do not trust a stale cached "full" from NM when we are actively probing;
    # let the live HTTP probes determine whether the link is genuinely online.
    state = "unknown" if not secondary_wifi else nm_state

    # 1. RFC 8910 / DHCP Option 114 captive-portal API
    if details["dhcp_captive_uri"]:
        cap, uri = probe_rfc8908(details["dhcp_captive_uri"])
        if cap and uri:
            portal_detected = True
            portal_url = uri
            source = "dhcp-114"
            state = "portal"

    # 2. Standard HTTP probes when target interface owns the default route
    if not portal_detected and not secondary_wifi:
        probes = (
            (DEFAULT_PROBE_URL, DEFAULT_PROBE_EXPECTED, False),
            (FALLBACK_PROBE_URL, FALLBACK_PROBE_EXPECTED, False),
            (APPLE_PROBE_URL, APPLE_PROBE_EXPECTED, True),
        )
        for probe_url, expected, is_substr in probes:
            verdict, url, src = probe_http_endpoint(probe_url, expected, substring=is_substr)
            if verdict == "portal":
                portal_detected = True
                portal_url = url
                source = src
                state = "portal"
                break
            if verdict == "full":
                state = "full"
                break
        if not portal_detected and state == "unknown":
            state = "limited"

    # 3. Gateway probe (essential for secondary Wi-Fi behind USB tether, or when
    #    all external HTTP probes failed/timed out e.g. blocked DNS before login)
    if not portal_detected and gateway and (secondary_wifi or state != "full"):
        cap, url, src = probe_gateway(gateway, nm_is_portal=nm_is_portal)
        if cap:
            portal_detected = True
            portal_url = url
            source = src
            state = "portal"

    # 4. If NM says portal but none of the probes extracted a specific redirect URL,
    #    still surface the plain-HTTP probe URL so Helium triggers the portal redirect.
    if not portal_detected and nm_is_portal:
        portal_detected = True
        portal_url = DEFAULT_PROBE_URL
        source = "nm-portal"
        state = "portal"

    result = {
        "state": state,
        "portalDetected": portal_detected,
        "portalUrl": portal_url,
        "displayUrl": compact_display_url(portal_url),
        "fallbackUrl": DEFAULT_PROBE_URL,
        "source": source,
        "iface": iface,
        "ssid": ssid,
        "gateway": gateway,
        "secondaryWifi": secondary_wifi,
        "browserName": browser_name,
    }
    print(json.dumps(result))
    return 0


def tailscale_exit_node_active() -> bool:
    if not shutil.which("tailscale"):
        return False
    rc, out, _ = run_cmd(["tailscale", "status", "--json"], timeout=2.0)
    if rc != 0 or not out:
        return False
    try:
        data = json.loads(out)
        return data.get("ExitNodeStatus") is not None
    except ValueError:
        return False


def set_tailscale_exit_node(enabled: bool) -> bool:
    sock = "/var/run/tailscale/tailscaled.sock"
    if not os.path.exists(sock):
        return False
    val = "true" if enabled else "false"
    rc, _, _ = run_cmd(
        [
            "curl",
            "-fsS",
            "--unix-socket",
            sock,
            "-X",
            "POST",
            f"http://local-tailscaled.sock/localapi/v0/set-use-exit-node-enabled?enabled={val}",
        ],
        timeout=2.5,
    )
    return rc == 0


def launch_in_browser(url: str) -> None:
    if shutil.which("omarchy-launch-browser"):
        subprocess.Popen(
            ["omarchy-launch-browser", url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return
    for candidate in ("helium", "helium-browser", "xdg-open"):
        if shutil.which(candidate):
            subprocess.Popen(
                [candidate, url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
    raise RuntimeError("No browser found (helium / omarchy-launch-browser / xdg-open)")


def cmd_open(raw_url: str) -> int:
    url = sanitize_url(raw_url)
    if not url:
        print("omarchnix-captive-portal: refusing invalid URL", file=sys.stderr)
        return 2

    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    lock_path = Path(runtime_dir) / "omarchnix-captive-portal.lock"
    lock_file = open(lock_path, "w")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        got_lock = True
    except BlockingIOError:
        got_lock = False

    if not got_lock:
        launch_in_browser(url)
        return 0

    paused_exit_node = False
    try:
        if tailscale_exit_node_active() and set_tailscale_exit_node(False):
            paused_exit_node = True
            if shutil.which("omarchy-notification-send"):
                run_cmd(
                    [
                        "omarchy-notification-send",
                        "-g",
                        "󰤩",
                        "Tailscale exit node paused",
                        "Paused temporarily while signing in to Wi-Fi.",
                    ],
                    timeout=2.0,
                )

        launch_in_browser(url)

        # Poll NetworkManager connectivity quickly after opening the portal so
        # the status bar clears the warning icon right after login completes.
        deadline = time.monotonic() + 180.0
        while time.monotonic() < deadline:
            time.sleep(2.0)
            rc, out, _ = run_cmd(
                ["nmcli", "networking", "connectivity", "check"],
                timeout=4.0,
                env=c_locale_env(),
            )
            state = out.strip().lower() if rc == 0 else ""
            if state == "full":
                if shutil.which("omarchy-shell"):
                    run_cmd(["omarchy-shell", "-q", "omarchy.network", "checkConnectivity"], timeout=2.0)
                break
            if state == "none":
                break
    finally:
        if paused_exit_node:
            if set_tailscale_exit_node(True) and shutil.which("omarchy-notification-send"):
                run_cmd(
                    [
                        "omarchy-notification-send",
                        "-g",
                        "󰤨",
                        "Tailscale exit node restored",
                    ],
                    timeout=2.0,
                )
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()
    return 0


def cmd_copy(raw_url: str) -> int:
    url = sanitize_url(raw_url)
    if not url:
        print("omarchnix-captive-portal: refusing invalid URL", file=sys.stderr)
        return 2
    rc, _, _ = run_cmd(["wl-copy"], timeout=2.0, input_bytes=url.encode("utf-8"))
    return 0 if rc == 0 else 1


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    sub = argv[1]
    if sub == "probe":
        iface = None
        if len(argv) >= 4 and argv[2] == "--iface":
            iface = argv[3]
        return cmd_probe(iface)
    if sub == "open":
        if len(argv) < 3:
            print("Usage: omarchnix-captive-portal open <url>", file=sys.stderr)
            return 2
        return cmd_open(argv[2])
    if sub == "copy":
        if len(argv) < 3:
            print("Usage: omarchnix-captive-portal copy <url>", file=sys.stderr)
            return 2
        return cmd_copy(argv[2])
    print(f"Unknown subcommand: {sub}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

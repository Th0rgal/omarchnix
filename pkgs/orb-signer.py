import base64, getpass, json, os, shutil, subprocess, sys, time, uuid

OPENSSL = "@OPENSSL@"
NOTIFY = "@NOTIFY@"

def emit(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()

def fail(msg, code=1):
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()
    sys.exit(code)

args = sys.argv[1:]
if not args:
    fail("usage: orb-signer create|public|sign|auth|status|serve --key PATH")
cmd = args[0]

def opt(name):
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
    return None

def fprintd_enrolled():
    fplist = shutil.which("fprintd-list") or "/run/current-system/sw/bin/fprintd-list"
    fpverify = shutil.which("fprintd-verify") or "/run/current-system/sw/bin/fprintd-verify"
    if not (os.path.exists(fplist) and os.path.exists(fpverify)):
        return False, None
    try:
        r = subprocess.run([fplist, getpass.getuser()], capture_output=True, text=True, timeout=5)
        ok = r.returncode == 0 and (" - #" in r.stdout or "Fingerprints for user" in r.stdout and "has no fingers" not in r.stdout)
        return ok, fpverify
    except Exception:
        return False, None

def verify_touchid(reason):
    ok, fpverify = fprintd_enrolled()
    if not ok or not fpverify:
        return False, 3, "Touch ID sensor or enrolled fingerprint is not available"
    prompt_text = reason or "Touch sensor to authenticate"
    proc = None
    try:
        proc = subprocess.Popen(
            [fpverify],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        overlay_shown = False
        omarchy_shell = shutil.which("omarchy-shell") or "/etc/profiles/per-user/" + getpass.getuser() + "/bin/omarchy-shell"
        if os.path.exists(omarchy_shell):
            try:
                ipc_payload = json.dumps({
                    "app": "Orb",
                    "subtitle": prompt_text,
                    "pid": proc.pid,
                })
                clean_env = {k: v for k, v in os.environ.items() if k != "OMARCHY_PATH"}
                ipc = subprocess.run(
                    [omarchy_shell, "touchid", "begin", ipc_payload],
                    capture_output=True,
                    text=True,
                    timeout=0.6,
                    env=clean_env,
                )
                overlay_shown = ipc.returncode == 0 and "ok" in (ipc.stdout or "")
            except Exception:
                overlay_shown = False
        if not overlay_shown and os.path.exists(NOTIFY):
            try:
                subprocess.Popen(
                    [NOTIFY, "-a", "Orb", "-t", "8000", "Orb — Touch ID", prompt_text],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass
        out_s, err_s = proc.communicate(timeout=35)
        out = (out_s or "") + "\n" + (err_s or "")
        if proc.returncode == 0 and "verify-match" in out:
            return True, 0, ""
        if "verify-no-match" in out:
            return False, 1, "Touch ID: fingerprint did not match"
        return False, 2, "Touch ID: authentication cancelled"
    except subprocess.TimeoutExpired:
        if proc is not None and proc.poll() is None:
            proc.kill()
        return False, 2, "Touch ID: timed out"
    except Exception as exc:
        if proc is not None and proc.poll() is None:
            proc.kill()
        return False, 1, f"Touch ID: {exc}"

if cmd == "status":
    ok, _ = fprintd_enrolled()
    if ok:
        emit({"available": "true", "kind": "touch_id", "label": "Touch ID"})
    else:
        emit({"available": "false", "kind": "none", "label": "Unavailable"})
    sys.exit(0)

if cmd == "auth":
    reason = (opt("--reason") or "Authenticate").strip() or "Authenticate"
    ok, code, msg = verify_touchid(reason)
    if not ok:
        fail(msg, code)
    emit({"authenticated": "true"})
    sys.exit(0)

key_path = opt("--key")
if not key_path:
    fail("--key is required")

def pubkey_spki_b64(pem_path):
    r = subprocess.run(
        [OPENSSL, "pkey", "-in", pem_path, "-pubout", "-outform", "DER"],
        capture_output=True,
        check=True,
    )
    return base64.b64encode(r.stdout).decode("ascii")

def grace_eligible(payload_bytes):
    try:
        lines = payload_bytes.decode("utf-8").split("\n")
        if len(lines) < 6:
            return False
        route = lines[2].split(" ")
        if len(route) != 2 or route[0] != "POST":
            return False
        parts = [p for p in route[1].split("/") if p]
        if len(parts) != 5 or parts[:3] != ["api", "bitwarden", "requests"]:
            return False
        uuid.UUID(parts[3])
        return parts[4] in ("approve", "reject")
    except Exception:
        return False

def sign_payload(payload_bytes, skip_prompt=False):
    try:
        text = payload_bytes.decode("utf-8")
        lines = text.split("\n")
        summary = lines[-1] if lines else ""
        if not text.startswith("paloma-approval-v1\n") or not summary:
            return None, 1, "Not a Paloma approval payload"
    except Exception:
        return None, 1, "Not a Paloma approval payload"
    if not os.path.isfile(key_path):
        return None, 4, f"No approval key at {key_path}"
    if not skip_prompt:
        ok, code, msg = verify_touchid(summary)
        if not ok:
            return None, code, msg
    try:
        r = subprocess.run(
            [OPENSSL, "dgst", "-sha256", "-sign", key_path, "-binary"],
            input=payload_bytes,
            capture_output=True,
            check=True,
        )
        return base64.b64encode(r.stdout).decode("ascii"), 0, ""
    except Exception as exc:
        return None, 1, f"Signing failed: {exc}"

if cmd == "create":
    ok, _ = fprintd_enrolled()
    if not ok:
        fail("Touch ID is not enrolled on this machine (run fprintd-enroll first)", 3)
    os.makedirs(os.path.dirname(os.path.abspath(key_path)), exist_ok=True)
    gen = subprocess.run(
        [OPENSSL, "ecparam", "-name", "prime256v1", "-genkey", "-noout"],
        capture_output=True,
        check=True,
    )
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, gen.stdout)
        os.fsync(fd)
    finally:
        os.close(fd)
    emit({"public_key": pubkey_spki_b64(key_path)})
elif cmd == "public":
    if not os.path.isfile(key_path):
        fail(f"No approval key at {key_path}", 4)
    emit({"public_key": pubkey_spki_b64(key_path)})
elif cmd == "sign":
    payload = sys.stdin.buffer.read()
    sig, code, msg = sign_payload(payload, skip_prompt=False)
    if sig is None:
        fail(msg, code)
    emit({"signature": sig})
elif cmd == "serve":
    try:
        grace = min(max(int(opt("--grace") or "300"), 0), 3600)
    except ValueError:
        grace = 300
    held_at = None
    for raw_line in sys.stdin:
        now = time.time()
        if held_at is not None and (now - held_at) > grace:
            held_at = None
        try:
            payload = base64.b64decode(raw_line.strip(), validate=True)
        except Exception:
            emit({"error": "Invalid request", "code": "1"})
            continue
        elig = grace_eligible(payload)
        sig, code, msg = sign_payload(payload, skip_prompt=(elig and held_at is not None))
        if sig is not None:
            if elig and held_at is None and grace > 0:
                held_at = time.time()
            reply = {"signature": sig}
            if held_at is not None:
                reply["grace_until"] = str(int(held_at + grace))
            emit(reply)
        else:
            held_at = None
            emit({"error": msg, "code": str(code)})
else:
    fail(f"unknown command {cmd}")

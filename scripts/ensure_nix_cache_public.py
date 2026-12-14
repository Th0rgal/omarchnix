#!/usr/bin/env python3
"""Ensure the OVH S3 Nix binary cache bucket is publicly readable over HTTPS.

Nix's built-in `s3://` binary cache store uploads objects with the default
private ACL and ignores `&acl=public-read` query parameters. Clients
substituting via `https://<bucket>.<endpoint>` then receive HTTP 403 unless the
bucket grants anonymous `s3:GetObject` (Option A) or objects carry `public-read`
ACLs.

This script:
1. Applies a least-privilege public-read S3 bucket policy (`s3:GetObject` only,
   no `s3:ListBucket`, `s3:PutObject`, or `s3:DeleteObject`).
2. Verifies unauthenticated `https://` access to target `.narinfo` objects and
   their referenced `nar/...` payloads.
3. Falls back to setting `x-amz-acl: public-read` across bucket objects if the
   S3 endpoint requires object-level ACLs, then re-verifies HTTP 200 over
   unauthenticated HTTPS.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import hashlib
import hmac
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


def _quote(val: str) -> str:
    return urllib.parse.quote(val, safe="-_.~")


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


class OvhS3Client:
    def __init__(self, bucket: str, endpoint: str, region: str, access_key: str, secret_key: str) -> None:
        self.bucket = bucket
        self.endpoint = endpoint
        self.region = region
        self.host = f"{bucket}.{endpoint}"
        self.access_key = access_key
        self.secret_key = secret_key

    def request(
        self,
        method: str,
        path: str = "/",
        query: list[tuple[str, str | None]] | None = None,
        body: bytes = b"",
        extra_headers: dict[str, str] | None = None,
        timeout: int = 30,
    ) -> tuple[int, bytes]:
        now = dt.datetime.now(dt.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        datestamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(body).hexdigest()

        if path == "/" or not path:
            canonical_uri = "/"
        else:
            canonical_uri = "/" + "/".join(_quote(seg) for seg in path.lstrip("/").split("/"))

        q_items = query or []
        encoded_q = sorted((_quote(k), "" if v is None else _quote(v), v is None) for k, v in q_items)
        canonical_query = "&".join(f"{ek}={ev}" for ek, ev, _ in encoded_q)
        raw_query = "&".join(ek if is_flag else f"{ek}={ev}" for ek, ev, is_flag in encoded_q)

        headers: dict[str, str] = {
            "host": self.host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if body:
            headers["content-md5"] = base64.b64encode(hashlib.md5(body).digest()).decode("ascii")
        if extra_headers:
            for hk, hv in extra_headers.items():
                headers[hk.lower()] = hv.strip()

        sorted_hkeys = sorted(headers.keys())
        canonical_headers = "".join(f"{hk}:{headers[hk]}\n" for hk in sorted_hkeys)
        signed_headers = ";".join(sorted_hkeys)

        canonical_req = "\n".join(
            [
                method.upper(),
                canonical_uri,
                canonical_query,
                canonical_headers,
                signed_headers,
                payload_hash,
            ]
        )
        credential_scope = f"{datestamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_req.encode("utf-8")).hexdigest(),
            ]
        )

        k_date = _hmac_sha256(("AWS4" + self.secret_key).encode("utf-8"), datestamp)
        k_region = _hmac_sha256(k_date, self.region)
        k_service = _hmac_sha256(k_region, "s3")
        k_signing = _hmac_sha256(k_service, "aws4_request")
        signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        auth = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

        url = f"https://{self.host}{canonical_uri}"
        if raw_query:
            url = f"{url}?{raw_query}"

        req_headers = {hk: hv for hk, hv in headers.items() if hk != "host"}
        req_headers["Authorization"] = auth
        if body:
            req_headers.setdefault("Content-Type", "application/json")

        req = urllib.request.Request(url, data=body if method.upper() in ("PUT", "POST") else None, headers=req_headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def ensure_public_read_policy(self) -> tuple[bool, str]:
        for principal in ("*", {"AWS": ["*"]}):
            policy = {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Sid": "PublicReadNixBinaryCache",
                        "Effect": "Allow",
                        "Principal": principal,
                        "Action": ["s3:GetObject"],
                        "Resource": [f"arn:aws:s3:::{self.bucket}/*"],
                    }
                ],
            }
            payload = json.dumps(policy, separators=(",", ":")).encode("utf-8")
            status, resp = self.request("PUT", "/", [("policy", None)], body=payload)
            if 200 <= status < 300:
                return True, f"PutBucketPolicy succeeded (HTTP {status})"
            msg = resp.decode("utf-8", errors="replace")[:300]
            if status == 403 and "PublicAccessBlock" in msg:
                self.request("DELETE", "/", [("publicAccessBlock", None)])
                status2, resp2 = self.request("PUT", "/", [("policy", None)], body=payload)
                if 200 <= status2 < 300:
                    return True, f"PutBucketPolicy succeeded after clearing PublicAccessBlock (HTTP {status2})"
                msg = resp2.decode("utf-8", errors="replace")[:300]
            if status != 400:
                return False, f"PutBucketPolicy returned HTTP {status}: {msg}"
        return False, f"PutBucketPolicy rejected with HTTP 400: {msg}"

    def list_keys(self, max_total: int | None = None) -> list[str]:
        keys: list[str] = []
        token: str | None = None
        while True:
            q: list[tuple[str, str | None]] = [("list-type", "2"), ("max-keys", "1000")]
            if token:
                q.append(("continuation-token", token))
            status, raw = self.request("GET", "/", q)
            if status != 200:
                raise RuntimeError(f"ListObjectsV2 failed with HTTP {status}: {raw.decode('utf-8', errors='replace')[:240]}")
            root = ET.fromstring(raw)
            ns = ""
            if root.tag.startswith("{"):
                ns = root.tag.split("}")[0] + "}"
            for elem in root.findall(f"{ns}Contents/{ns}Key"):
                if elem.text:
                    keys.append(elem.text)
                    if max_total is not None and len(keys) >= max_total:
                        return keys
            is_trunc = root.findtext(f"{ns}IsTruncated", default="false").lower() == "true"
            token = root.findtext(f"{ns}NextContinuationToken")
            if not is_trunc or not token:
                return keys

    def make_all_objects_public_acl(self, keys: list[str]) -> None:
        def _put_acl(key: str) -> None:
            last_err = ""
            for _ in range(3):
                try:
                    st, body = self.request("PUT", f"/{key}", [("acl", None)], extra_headers={"x-amz-acl": "public-read"})
                    if 200 <= st < 300:
                        return
                    last_err = f"HTTP {st}: {body.decode('utf-8', errors='replace')[:200]}"
                    if st < 500 and st != 429:
                        break
                except Exception as exc:  # noqa: BLE001
                    last_err = str(exc)
            raise RuntimeError(f"PutObjectAcl({key}) failed: {last_err}")

        done = 0
        total = len(keys)
        with ThreadPoolExecutor(max_workers=48) as pool:
            futs = [pool.submit(_put_acl, k) for k in keys]
            for fut in as_completed(futs):
                fut.result()
                done += 1
                if done % 500 == 0 or done == total:
                    print(f"[nix-cache] Updated public-read ACL on {done}/{total} objects")


def _to_narinfo_key(arg: str) -> str:
    s = arg.strip()
    if s.startswith("/nix/store/"):
        s = s[len("/nix/store/") :]
    h = s.split("-", 1)[0]
    if h.endswith(".narinfo"):
        return h
    return f"{h}.narinfo"


def _unauth_get(url: str, head_only: bool = False) -> tuple[int, bytes]:
    headers = {"User-Agent": "omarchnix-cache-verifier/1.0"}
    if head_only:
        req = urllib.request.Request(url, headers=headers, method="HEAD")
    else:
        req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, b"" if head_only else resp.read()
    except urllib.error.HTTPError as exc:
        if head_only and exc.code in (403, 405):
            # Some S3 gateways disallow anonymous HEAD even when GET is allowed; probe 1 byte via GET.
            req2 = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-0"}, method="GET")
            try:
                with urllib.request.urlopen(req2, timeout=20) as resp2:
                    return resp2.status, b""
            except urllib.error.HTTPError as exc2:
                return exc2.code, b""
        return exc.code, b""


def verify_public_narinfo(base_url: str, narinfo_key: str) -> tuple[bool, str]:
    st, raw = _unauth_get(f"{base_url}/{narinfo_key}", head_only=False)
    if st != 200:
        return False, f"GET {base_url}/{narinfo_key} returned HTTP {st}"
    text = raw.decode("utf-8", errors="replace")
    nar_rel = None
    for line in text.splitlines():
        if line.startswith("URL:"):
            nar_rel = line.split(":", 1)[1].strip().lstrip("/")
            break
    if not nar_rel:
        return False, f"{narinfo_key} missing URL: field"
    st_nar, _ = _unauth_get(f"{base_url}/{nar_rel}", head_only=True)
    if st_nar not in (200, 206):
        return False, f"HEAD/Range {base_url}/{nar_rel} returned HTTP {st_nar}"
    return True, f"{narinfo_key} + {nar_rel} -> HTTP 200"


def main(argv: list[str]) -> int:
    access_key = os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
    secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
    if not access_key or not secret_key:
        print("AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY missing", file=sys.stderr)
        return 1

    bucket = os.environ.get("NIX_CACHE_BUCKET", "omarchnix-nix-cache-gra").strip()
    endpoint = os.environ.get("NIX_CACHE_ENDPOINT", "s3.gra.io.cloud.ovh.net").strip()
    region = os.environ.get("NIX_CACHE_REGION", "gra").strip()
    base_url = f"https://{bucket}.{endpoint}"

    client = OvhS3Client(bucket=bucket, endpoint=endpoint, region=region, access_key=access_key, secret_key=secret_key)
    ok_policy, policy_msg = client.ensure_public_read_policy()
    print(f"[nix-cache] {policy_msg}")

    targets = [_to_narinfo_key(a) for a in argv[1:] if a.strip()]
    if not targets:
        sample_keys = client.list_keys(max_total=50)
        targets = [k for k in sample_keys if k.endswith(".narinfo")][:3]

    need_acl_fallback = not ok_policy
    for t in targets:
        ok, msg = verify_public_narinfo(base_url, t)
        if not ok:
            print(f"[nix-cache] Public check before ACL fallback failed: {msg}")
            need_acl_fallback = True
            break

    if need_acl_fallback:
        all_keys = client.list_keys()
        print(f"[nix-cache] Applying public-read ACL fallback across {len(all_keys)} objects...")
        client.make_all_objects_public_acl(all_keys)

    st_info, _ = _unauth_get(f"{base_url}/nix-cache-info", head_only=False)
    if st_info != 200:
        print(f"[nix-cache] ERROR: {base_url}/nix-cache-info returned HTTP {st_info}", file=sys.stderr)
        return 1

    for t in targets:
        ok, msg = verify_public_narinfo(base_url, t)
        if not ok:
            print(f"[nix-cache] ERROR: {msg}", file=sys.stderr)
            return 1
        print(f"[nix-cache] Verified public HTTPS substitution: {msg}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

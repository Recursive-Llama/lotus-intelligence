#!/usr/bin/env python3
"""Reactive fetch guard — fail FAST on a blocked/stalled fetch, run UNCAPPED while one is progressing.

Bruce's rule (2026-07-03): no flat time cap. A flat cap is bad twice over — you wait the whole cap to learn
it's dead, and it kills a slow-but-working fetch. React to the actual failure instead:
  - STALL: connection open but no bytes moving. `requests` (connect, read) tuple timeout is exactly this —
    the READ timeout is the gap BETWEEN chunks, so a progressing download keeps resetting it and may run
    arbitrarily long, while a stalled socket fails in READ_TIMEOUT seconds. NOT a total-time cap.
  - BLOCK: a bot-challenge (Cloudflare etc.) never resolves — detect its signature in the first bytes and
    bail immediately, don't wait it out.
  - REPEAT: remember hosts that blocked/stalled (data/hard_sites.json) so we skip them next time instead of
    hanging on them again — reactive learning, with a TTL so a recovered site gets retried.

Scope: the opportunity SPEC pull-in (doc_extract / opportunity_deepen) uses this — plain HTTP file/API
fetches. The firm-website enrichment path renders JS via Playwright (a different failure surface) and needs
its own guard; this module is not it.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

_HERE = Path(__file__).resolve()
_HARD_FILE = _HERE.parents[1] / "data" / "hard_sites.json"
# Protects hard-site state between threads in this process only. Cross-process
# safety would require a file lock or a SQLite-backed store.
_HARD_FILE_LOCK = threading.Lock()

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122 Safari/537.36")
CONNECT_TIMEOUT = 6       # seconds to establish the TCP/TLS connection
READ_TIMEOUT = 25         # seconds of NO progress (no new bytes) before we call it stalled; resets per chunk
MAX_BYTES = 30 * 1024 * 1024
HARD_TTL = 7 * 86400      # retry a "hard" host after a week (bot configs change, sites recover)

# Cloudflare / generic bot-challenge fingerprints (checked against the first bytes + headers, lowercased).
_CHALLENGE_MARKERS = (
    b"just a moment", b"attention required", b"__cf_chl", b"cf-browser-verification",
    b"checking your browser", b"cf-challenge", b"enable javascript and cookies to continue",
)


def _host(url: str) -> str:
    return (urlparse(url).netloc or "").lower()


def _load_hard_unlocked() -> dict:
    try:
        return json.loads(_HARD_FILE.read_text())
    except Exception:
        return {}


def _load_hard() -> dict:
    with _HARD_FILE_LOCK:
        return _load_hard_unlocked()


def _mark_hard(host: str, reason: str) -> None:
    with _HARD_FILE_LOCK:
        data = _load_hard_unlocked()
        rec = data.get(host) or {"count": 0, "first_seen": int(time.time())}
        rec.update({
            "reason": reason,
            "ts": int(time.time()),
            "count": rec.get("count", 0) + 1,
        })
        data[host] = rec
        temp_path = None
        try:
            _HARD_FILE.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=_HARD_FILE.parent,
                prefix=f".{_HARD_FILE.name}.",
                delete=False,
            ) as temp:
                temp_path = Path(temp.name)
                json.dump(data, temp, indent=1, sort_keys=True)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp_path, _HARD_FILE)
        except Exception:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except Exception:
                    pass


def is_hard(host: str) -> bool:
    rec = _load_hard().get(host)
    return bool(rec and (time.time() - rec.get("ts", 0)) < HARD_TTL)


def _is_challenge(status: int, headers, head: bytes) -> bool:
    # Cloudflare's managed challenge sets `cf-mitigated: challenge` on a 403/503.
    if status in (403, 503) and any(k.lower() == "cf-mitigated" for k in headers):
        return True
    low = (head or b"").lower()
    return any(marker in low for marker in _CHALLENGE_MARKERS)


def guarded_get(url: str, *, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), max_bytes: int = MAX_BYTES,
                skip_hard: bool = True) -> tuple[bytes | None, dict]:
    """Fetch bytes with reactive failure handling. Returns (bytes|None, meta). A progressing download runs
    uncapped; a stall/block/oversize/hard-host fails fast with a reason in meta['error']."""
    host = _host(url)
    if skip_hard and is_hard(host):
        return None, {"error": "skipped_hard_host", "host": host}
    try:
        resp = requests.get(url, headers={"User-Agent": UA}, timeout=timeout, stream=True,
                            allow_redirects=True)
    except requests.exceptions.Timeout:
        _mark_hard(host, "connect_timeout")
        return None, {"error": "stalled_connect", "host": host}
    except requests.RequestException as exc:
        return None, {"error": f"request:{type(exc).__name__}", "host": host}

    chunks: list[bytes] = []
    total = 0
    head = b""
    try:
        # each iter_content read is bounded by the READ timeout -> a stalled stream raises fast, but a
        # steady (even slow) stream keeps resetting it and is allowed to run to completion.
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            if len(head) < 2048:
                head += chunk[:2048]
                if _is_challenge(resp.status_code, resp.headers, head):
                    resp.close()
                    _mark_hard(host, "bot_challenge")
                    return None, {"error": "blocked", "host": host}
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                resp.close()
                return None, {"error": "too_large", "host": host, "bytes": total}
    except requests.exceptions.Timeout:
        resp.close()
        _mark_hard(host, "read_stall")
        return None, {"error": "stalled_read", "host": host, "bytes": total}
    except requests.RequestException as exc:
        resp.close()
        return None, {"error": f"stream:{type(exc).__name__}", "host": host, "bytes": total}

    if resp.status_code >= 400:
        if _is_challenge(resp.status_code, resp.headers, head):
            _mark_hard(host, "bot_challenge")
            return None, {"error": "blocked", "host": host}
        return None, {"error": f"http_{resp.status_code}", "host": host}
    return b"".join(chunks), {"status": resp.status_code, "bytes": total,
                              "content_type": resp.headers.get("Content-Type")}


def main() -> int:
    import sys
    if len(sys.argv) < 2:
        print("usage: fetch_guard.py <url> [url...]  (probe: prints reactive outcome + timing)")
        return 2
    for url in sys.argv[1:]:
        t = time.time()
        data, meta = guarded_get(url)
        print(f"{'OK ' if data else 'FAIL'} {time.time()-t:5.1f}s  {meta}  {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

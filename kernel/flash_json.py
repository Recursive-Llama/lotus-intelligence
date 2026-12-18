#!/usr/bin/env python3
"""Resilient flash JSON call (shared). DeepSeek v4 is a reasoning model that
intermittently returns ONLY reasoning tokens with empty content; a naive
json.loads(content) then crashes. This retries on empty/parse-failure before
giving up — the lightweight version of what kernel _llm does for the broker side.

2026-07 additions (backward-compatible, both default off):
  - `fallback_model`: if the primary model errors after its attempts, retry once on
    this model (e.g. glm primary -> v4-pro fallback). Returns the first success.
  - `stage` + $TENDER_LLM_CALL_LOG: when both are set, append one JSON line per model
    attempt (stage/model/fell_back/ok/latency) so production has a call log.
NB `timeout` is a per-read timeout, NOT a wall-clock cap: a slow-but-streaming model
is not bounded by it.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import requests

DEFAULT_MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")
_OR_URL = "https://openrouter.ai/api/v1/chat/completions"


def _log_call(stage: str | None, model: str, fell_back: bool, ok: bool, latency: float,
              error: str | None = None) -> None:
    path = os.environ.get("TENDER_LLM_CALL_LOG")
    if not path or not stage:
        return
    try:
        with open(path, "a") as fh:
            fh.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "stage": stage,
                                 "model": model, "fell_back": fell_back, "ok": bool(ok),
                                 "latency_s": round(latency, 1), "error": error}, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _one_json(prompt, model, temperature, attempts, timeout, require_key, min_chars, key, max_tokens):
    last = "empty content after retries"
    for i in range(attempts):
        try:
            payload = {"model": model, "messages": [{"role": "user", "content": prompt}],
                       "response_format": {"type": "json_object"}, "temperature": temperature}
            if max_tokens is not None:
                payload["max_tokens"] = int(max_tokens)
            resp = requests.post(_OR_URL, headers={"Authorization": f"Bearer {key}"},
                                 json=payload, timeout=timeout)
            _debug_dump(model, i + 1, payload, resp)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"].get("content")
            if content:
                out = json.loads(content)
                if require_key is not None:
                    val = out.get(require_key)
                    if not isinstance(val, str) or len(val.strip()) < min_chars:
                        last = f"degenerate '{require_key}' ({len(val.strip()) if isinstance(val, str) else 0} chars)"
                        continue
                return out, None
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:200]
    return None, last


def flash_json(prompt: str, *, model: str | None = None, temperature: float = 0.1,
               attempts: int = 3, timeout: int = 90, require_key: str | None = None,
               min_chars: int = 0, fallback_model: str | None = None, stage: str | None = None,
               max_tokens: int | None = None) -> dict:
    """`require_key`/`min_chars`: some models (seen with glm-5.x) satisfy strict
    json_object mode by emitting a placeholder like '...' in a long free-text field.
    When require_key is set, a parsed result whose string value at that key is shorter
    than min_chars is treated as a failure and retried, the same as empty content."""
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        return {"error": "no OPENROUTER_API_KEY"}
    primary = model or DEFAULT_MODEL
    models = [primary] + ([fallback_model] if fallback_model and fallback_model != primary else [])
    err = "not attempted"
    for m in models:
        t0 = time.time()
        out, err = _one_json(
            prompt, m, temperature, attempts, timeout, require_key, min_chars, key, max_tokens
        )
        _log_call(stage, m, m != primary, out is not None, time.time() - t0, err)
        if out is not None:
            return out
    return {"error": err}


def _one_text(prompt, model, temperature, attempts, timeout, key):
    last = "empty"
    for _ in range(attempts):
        try:
            payload = {"model": model, "messages": [{"role": "user", "content": prompt}],
                       "temperature": temperature}
            resp = requests.post(_OR_URL, headers={"Authorization": f"Bearer {key}"},
                                 json=payload, timeout=timeout)
            _debug_dump(model, 1, payload, resp)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"].get("content")
            if content:
                return content, None
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:200]
    return None, last


def flash_text(prompt: str, *, model: str | None = None, temperature: float = 0.1,
               attempts: int = 3, timeout: int = 90, fallback_model: str | None = None,
               stage: str | None = None) -> str:
    """Plain text call for long prose where JSON mode can distort the output contract."""
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        return ""
    primary = model or DEFAULT_MODEL
    models = [primary] + ([fallback_model] if fallback_model and fallback_model != primary else [])
    for m in models:
        t0 = time.time()
        out, err = _one_text(prompt, m, temperature, attempts, timeout, key)
        _log_call(stage, m, m != primary, out is not None, time.time() - t0, err)
        if out is not None:
            return out
    return ""


def _debug_dump(model: str, attempt: int, payload: dict, resp: requests.Response) -> None:
    raw_dir = os.environ.get("TENDER_FLASH_JSON_RAW_DIR")
    if not raw_dir:
        return
    try:
        out_dir = Path(raw_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_model = "".join(ch if ch.isalnum() else "-" for ch in model).strip("-")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = out_dir / f"{stamp}-{safe_model}-attempt{attempt}.json"
        body = None
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001
            body = {"_non_json_body": resp.text[:20000]}
        prompt = payload["messages"][0]["content"]
        path.write_text(json.dumps({
            "request": {
                "model": payload.get("model"),
                "temperature": payload.get("temperature"),
                "max_tokens": payload.get("max_tokens"),
                "response_format": payload.get("response_format"),
                "prompt_chars": len(prompt),
                "prompt_preview": prompt[:2000],
                "prompt_tail": prompt[-2000:],
                "prompt_full": prompt[:300000],
                **({"prompt_full_truncated": True} if len(prompt) > 300000 else {}),
            },
            "response": {
                "status_code": resp.status_code,
                "headers": dict(resp.headers),
                "body": body,
            },
        }, indent=1, ensure_ascii=False))
    except Exception:
        return

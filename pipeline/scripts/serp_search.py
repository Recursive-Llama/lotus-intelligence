#!/usr/bin/env python3
"""Google search via SERP providers — the channel Tavily can't cover.

Providers (2026-06-12, all live-tested on the Spark Finance benchmark — the winner is
whoever surfaces the FCA register page carrying example@example.invalid):

- serper.dev   (SERPER_API_KEY_*)   ~2.5k trial. Real Google, fast. FREE TIER BLOCKS
                                     '"@domain"' exact-match queries ("Query pattern not
                                     allowed for free accounts") — general queries only.
- oxylabs      (OXY_LABS_USERNAME/PASSWORD_*) ~2k trial. Real Google, allows "@domain" →
                                     the email-pattern engine. Passed the benchmark.
- serpapi      (SERP_API_KEY_*)     100/month free. Allows everything; precious reserve.
(Brave was tested and removed 2026-06-12 — thin index, Bruce: drop it.)

Why not scrape Google ourselves: tested 2026-06-12 — plain HTTP gets the JS shell,
headless Chromium from the VPS gets "unusual traffic" + reCAPTCHA on request one.

Roles:
- `search(query)`            — general Google: serper → serpapi → oxylabs.
- `email_pattern_search(q)`  — "@domain" pattern discovery: oxylabs → serpapi → tavily
                               (serper skipped: free tier rejects the pattern).
- `default_search` (resolve_broker_website) falls back here on Tavily exhaustion.

Result shape matches tavily_search.search: [{url, title, content, snippet}].
Quotas are small, so every result is cached permanently in data/serp_cache.db under a
provider-agnostic key — any provider's answer serves all callers. force_refresh bypasses.
"""

from __future__ import annotations

import sys, os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import argparse
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

import requests

_DATA_DIR = Path(os.environ.get("LOTUS_DATA_DIR") or Path(__file__).resolve().parent.parent / "data")
_CACHE_PATH = _DATA_DIR / "serp_cache.db"
_STATE_PATH = _DATA_DIR / "serp_keys.state.json"
_KEY_COOLDOWN_S = 24 * 3600  # an exhausted quota will not recover in minutes


class SerpSearchError(RuntimeError):
    """All requested SERP providers failed or are on cooldown."""


# ---------------------------------------------------------------------------
# Cache + provider cooldown state
# ---------------------------------------------------------------------------

def _cache_conn() -> sqlite3.Connection:
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_CACHE_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS search_cache ("
        "key TEXT PRIMARY KEY, query TEXT, results_json TEXT, created_at INTEGER)"
    )
    return conn


def _cache_key(query: str, max_results: int) -> str:
    # Provider-agnostic: all engines answer the same Google-shaped question.
    return hashlib.sha256(f"google|{query}|{max_results}".encode()).hexdigest()


def _cache_get(conn: sqlite3.Connection, key: str) -> list[dict[str, Any]] | None:
    row = conn.execute("SELECT results_json FROM search_cache WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _cache_put(conn: sqlite3.Connection, key: str, query: str, results: list[dict[str, Any]]) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO search_cache (key, query, results_json, created_at) VALUES (?,?,?,?)",
        (key, query, json.dumps(results, ensure_ascii=False), int(time.time())),
    )
    conn.commit()


def _load_state() -> dict[str, Any]:
    try:
        return json.loads(_STATE_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    try:
        _STATE_PATH.write_text(json.dumps(state))
    except OSError:
        pass


def _on_cooldown(name: str) -> bool:
    failures = _load_state().get("provider_failure_at") or {}
    return time.time() - float(failures.get(name) or 0) < _KEY_COOLDOWN_S


def _mark_failed(name: str) -> None:
    state = _load_state()
    failures = state.get("provider_failure_at") or {}
    failures[name] = time.time()
    state["provider_failure_at"] = failures
    _save_state(state)


def _env_keys(prefix: str) -> list[str]:
    return [v.strip() for k, v in sorted(os.environ.items())
            if k.lower().startswith(prefix.lower()) and v.strip()]


# ---------------------------------------------------------------------------
# Providers — each returns the tavily-shaped record list or raises
# ---------------------------------------------------------------------------

def _serper(query: str, max_results: int) -> list[dict[str, Any]]:
    keys = _env_keys("SERPER_API_KEY")
    if not keys:
        raise SerpSearchError("no SERPER_API_KEY_*")
    resp = requests.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": keys[0], "Content-Type": "application/json"},
        json={"q": query, "num": max(10, max_results), "gl": "uk"},
        timeout=20,
    )
    if resp.status_code == 400 and "not allowed" in resp.text.lower():
        # Free tier rejects "@domain" exact-match patterns — fall through, don't cooldown.
        raise SerpSearchError(f"serper: query pattern blocked on free tier")
    resp.raise_for_status()
    return [
        {"url": x.get("link"), "title": x.get("title"),
         "content": x.get("snippet") or "", "snippet": x.get("snippet") or ""}
        for x in (resp.json().get("organic") or [])[:max_results]
    ]


def _serpapi(query: str, max_results: int) -> list[dict[str, Any]]:
    keys = _env_keys("SERP_API_KEY")
    if not keys:
        raise SerpSearchError("no SERP_API_KEY_*")
    last = "no key attempted"
    for api_key in keys:
        resp = requests.get(
            "https://serpapi.com/search.json",
            params={"engine": "google", "q": query, "num": max(10, max_results), "api_key": api_key},
            timeout=30,
        )
        if resp.status_code == 429 or "run out of searches" in resp.text.lower():
            last = "quota exhausted"
            continue
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("error"):
            last = payload["error"]
            continue
        return [
            {"url": x.get("link"), "title": x.get("title"),
             "content": x.get("snippet") or "", "snippet": x.get("snippet") or ""}
            for x in (payload.get("organic_results") or [])[:max_results]
        ]
    raise SerpSearchError(f"serpapi: {last}")


def _oxylabs(query: str, max_results: int) -> list[dict[str, Any]]:
    users = _env_keys("OXY_LABS_USERNAME")
    pwds = _env_keys("OXY_LABS_PASSWORD")
    if not users or not pwds:
        raise SerpSearchError("no OXY_LABS_USERNAME/PASSWORD_*")
    last = "no credential attempted"
    for user, pwd in zip(users, pwds):
        resp = requests.post(
            "https://realtime.oxylabs.io/v1/queries",
            auth=(user, pwd),
            json={"source": "google_search", "query": query, "parse": True,
                  "geo_location": "United Kingdom"},
            timeout=60,
        )
        if resp.status_code in (402, 403, 429):
            last = f"oxylabs {user[:8]}…: HTTP {resp.status_code} (quota/auth)"
            continue
        resp.raise_for_status()
        results = resp.json().get("results") or []
        organic = (((results[0] if results else {}).get("content") or {}).get("results") or {}).get("organic") or []
        return [
            {"url": x.get("url"), "title": x.get("title"),
             "content": str(x.get("desc") or ""), "snippet": str(x.get("desc") or "")}
            for x in organic[:max_results]
        ]
    raise SerpSearchError(last)


_PROVIDERS: dict[str, Callable[[str, int], list[dict[str, Any]]]] = {
    "serper": _serper,
    "serpapi": _serpapi,
    "oxylabs": _oxylabs,
}

# General Google: spend the big serper trial first, keep oxylabs for patterns.
_GENERAL_ORDER = ("serper", "serpapi", "oxylabs")
# "@domain" patterns: serper's free tier rejects them; oxylabs proved itself on the benchmark.
_PATTERN_ORDER = ("oxylabs", "serpapi")


def search(
    query: str,
    *,
    max_results: int = 8,
    force_refresh: bool = False,
    providers: tuple[str, ...] = _GENERAL_ORDER,
    **_ignored: Any,  # search_fn-compatibility (include_raw_content etc.)
) -> list[dict[str, Any]]:
    """Google search with provider fallback and a permanent provider-agnostic cache."""
    conn = _cache_conn()
    key = _cache_key(query, max_results)
    if not force_refresh:
        cached = _cache_get(conn, key)
        if cached is not None:
            return cached
    errors: list[str] = []
    for name in providers:
        if _on_cooldown(name):
            errors.append(f"{name}: cooldown")
            continue
        try:
            results = _PROVIDERS[name](query, max_results)
        except SerpSearchError as exc:
            errors.append(str(exc))
            continue
        except requests.RequestException as exc:
            _mark_failed(name)
            errors.append(f"{name}: {str(exc)[:120]}")
            continue
        _cache_put(conn, key, query, results)
        return results
    raise SerpSearchError("all providers failed: " + "; ".join(errors))


def email_pattern_search(query: str, *, max_results: int = 8, **kwargs: Any) -> list[dict[str, Any]]:
    """search_fn for find_domain_email_pattern — Google quality is what finds the personal
    emails (Spark's real j.davies@ convention sat on its FCA register page)."""
    try:
        return search(query, max_results=max_results, providers=_PATTERN_ORDER)
    except SerpSearchError:
        from tavily_search import search as tavily
        return tavily(query, max_results=max_results, include_raw_content=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    parser.add_argument("--max-results", type=int, default=8)
    parser.add_argument("--pattern", action="store_true", help="use the email-pattern provider order")
    parser.add_argument("--force-refresh", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    results = search(
        args.query, max_results=args.max_results, force_refresh=args.force_refresh,
        providers=_PATTERN_ORDER if args.pattern else _GENERAL_ORDER,
    )
    if args.json:
        print(json.dumps(results, indent=2))
        return 0
    for i, r in enumerate(results, 1):
        print(f"{i}. {r.get('title')}\n   {r.get('url')}\n   {(r.get('content') or '')[:200]}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Tavily search helper with automatic key rotation.

We hold N Tavily API keys in .env as TAVILY_API_KEY_01, _02, ..._05. This helper
tries them in order, rotating on rate-limit errors so a single key hitting its
daily cap doesn't block the pipeline.

State (current-key index + per-key recent failures) is held in
pipeline/data/tavily_keys.state.json so rotation persists across runs and
Hermes invocations.

Usage (CLI):
    python tavily_search.py "midlands engineering finance broker"

Usage (library):
    from tavily_search import search
    results = search("midlands engineering finance broker", max_results=5)
    for r in results:
        print(r["title"], r["url"], r["content"][:200])
"""

from __future__ import annotations

import sys, os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ensure_venv import ensure_project_venv; ensure_project_venv("tavily")

import argparse
import json
import time
from pathlib import Path
from typing import Any

from tool_log import log_call
from _resilience import with_retry
import _search_limit


STATE_PATH = Path(os.environ.get(
    "TAVILY_STATE_PATH",
    Path(__file__).resolve().parents[1] / "data" / "tavily_keys.state.json"
))

# Query cache: identical searches within the TTL return the stored results without
# spending a credit. Enrichment revisits the same firms often; the web moves slower
# than our wake cadence. SQLite (WAL) so parallel investigation workers share it.
CACHE_PATH = Path(os.environ.get(
    "TAVILY_CACHE_PATH",
    Path(__file__).resolve().parents[1] / "data" / "tavily_cache.db",
))
CACHE_TTL_SECONDS = 14 * 24 * 3600


def _cache_conn():
    import sqlite3
    conn = sqlite3.connect(CACHE_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS search_cache ("
        " cache_key TEXT PRIMARY KEY, query TEXT, results_json TEXT, created_at REAL)"
    )
    return conn


def _cache_key(query: str, max_results: int, search_depth: str,
               include_domains, exclude_domains) -> str:
    import hashlib
    raw = json.dumps([query.strip().lower(), max_results, search_depth,
                      include_domains or [], exclude_domains or []], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _cache_get(key: str) -> list[dict[str, Any]] | None:
    try:
        conn = _cache_conn()
        row = conn.execute(
            "SELECT results_json, created_at FROM search_cache WHERE cache_key=?", (key,)
        ).fetchone()
        conn.close()
    except Exception:  # noqa: BLE001 - cache failures must never block a search
        return None
    if not row or (time.time() - row[1]) > CACHE_TTL_SECONDS:
        return None
    try:
        return json.loads(row[0])
    except (json.JSONDecodeError, TypeError):
        return None


def _cache_put(key: str, query: str, results: list[dict[str, Any]]) -> None:
    try:
        conn = _cache_conn()
        conn.execute(
            "INSERT OR REPLACE INTO search_cache (cache_key, query, results_json, created_at) "
            "VALUES (?, ?, ?, ?)",
            (key, query[:300], json.dumps(results, ensure_ascii=False), time.time()),
        )
        conn.commit()
        conn.close()
    except Exception:  # noqa: BLE001
        pass

# How long to skip a key after it returns a quota / rate-limit error.
COOLDOWN_SECONDS = 60 * 60  # 1 hour


class TavilySearchRetryableError(RuntimeError):
    """All available Tavily keys are temporarily exhausted."""


def _load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {"current_index": 0, "last_failure_at": {}}
    try:
        return json.loads(STATE_PATH.read_text())
    except (json.JSONDecodeError, OSError):
        return {"current_index": 0, "last_failure_at": {}}


def _save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2))


def _available_keys() -> list[tuple[str, str]]:
    """Return list of (name, value) for TAVILY_API_KEY_NN in env, in order."""
    out: list[tuple[str, str]] = []
    for i in range(1, 21):  # support up to 20 keys
        name = f"TAVILY_API_KEY_{i:02d}"
        value = os.environ.get(name)
        if value:
            out.append((name, value))
    return out


def _key_on_cooldown(state: dict, key_name: str) -> bool:
    last = state.get("last_failure_at", {}).get(key_name, 0)
    return (time.time() - last) < COOLDOWN_SECONDS


def _search_once(
    query: str,
    *,
    max_results: int = 5,
    search_depth: str = "basic",
    include_answer: bool = False,
    include_raw_content: bool = False,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Run a Tavily search with automatic key rotation on rate-limit / quota errors.

    Returns the `results` list from the Tavily response.
    """
    try:
        from tavily import TavilyClient
    except ImportError:
        print(
            "Missing tavily-python. Install with: pip install tavily-python",
            file=sys.stderr,
        )
        return []

    keys = _available_keys()
    if not keys:
        print(
            "ERROR: No Tavily keys in env. Expected TAVILY_API_KEY_01 (etc).",
            file=sys.stderr,
        )
        return []

    ck = _cache_key(query, max_results, search_depth, include_domains, exclude_domains)
    cached = _cache_get(ck)
    if cached is not None:
        log_call(
            "tavily_search",
            input={"query": query, "max_results": max_results, "key": "CACHE"},
            outcome="ok",
            result_summary=f"{len(cached)} results (cache)",
            duration_ms=0,
        )
        return cached

    state = _load_state()
    start_index = state.get("current_index", 0) % len(keys)
    tried = 0
    last_error = None

    while tried < len(keys):
        idx = (start_index + tried) % len(keys)
        key_name, key_value = keys[idx]

        if _key_on_cooldown(state, key_name):
            tried += 1
            continue

        try:
            client = TavilyClient(api_key=key_value)
            kwargs: dict[str, Any] = {
                "query": query,
                "max_results": max_results,
                "search_depth": search_depth,
                "include_answer": include_answer,
                "include_raw_content": include_raw_content,
            }
            if include_domains:
                kwargs["include_domains"] = include_domains
            if exclude_domains:
                kwargs["exclude_domains"] = exclude_domains
            t0 = time.time()
            response = client.search(**kwargs)
            # Success — remember which key worked, clear its failure state
            state["current_index"] = idx
            state["last_failure_at"].pop(key_name, None)
            _save_state(state)
            _search_limit.clear()
            results = response.get("results", [])
            _cache_put(ck, query, results)
            log_call(
                "tavily_search",
                input={"query": query, "max_results": max_results, "key": key_name},
                outcome="ok",
                result_summary=f"{len(results)} results",
                duration_ms=int((time.time() - t0) * 1000),
            )
            return results

        except Exception as exc:  # noqa: BLE001 — Tavily lib raises a mixed bag
            last_error = exc
            err_msg = str(exc).lower()
            # Quota / rate-limit / 429 → cool this key down + try the next
            if any(s in err_msg for s in ("rate", "quota", "limit", "429", "exceeded")):
                state["last_failure_at"][key_name] = time.time()
                _save_state(state)
                tried += 1
                log_call(
                    "tavily_search",
                    input={"query": query, "key": key_name},
                    outcome="error",
                    error=f"rate/quota: {exc}",
                )
                continue
            # Hard error (bad query, auth) — don't keep retrying with other keys
            print(f"Tavily error on {key_name}: {exc}", file=sys.stderr)
            log_call(
                "tavily_search",
                input={"query": query, "key": key_name},
                outcome="error",
                error=str(exc),
            )
            return []

    # All keys exhausted (all on cooldown or all returning rate-limit-like errors).
    # Let the outer resilience wrapper retry the full rotation once more before
    # escalating.
    message = f"All {len(keys)} Tavily keys are on cooldown or rate-limited. Last error: {last_error}"
    print(message, file=sys.stderr)
    log_call(
        "tavily_search",
        input={"query": query},
        outcome="error",
        error=message,
    )
    # Loud stop (2026-06-11 Bruce): record exhaustion so the wakes PAUSE
    # search-dependent stages instead of letting evidence quality degrade silently.
    _search_limit.record_exhausted(message)
    raise TavilySearchRetryableError(message)


@with_retry(
    kind="tavily_search",
    max_attempts=2,
    base_delay_s=30,
    second_delay_s=180,
    retryable=(TavilySearchRetryableError,),
)
def search(
    query: str,
    *,
    max_results: int = 5,
    search_depth: str = "basic",
    include_answer: bool = False,
    include_raw_content: bool = False,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Run a Tavily search with key rotation and outer retry on key exhaustion."""
    # Tavily rejects queries over 400 chars outright ("Query is too long").
    # Clamp on a word boundary so an over-long LLM-written query degrades to a
    # usable search instead of a hard error that burns the attempt.
    if len(query) > 400:
        query = query[:400].rsplit(" ", 1)[0]
    return _search_once(
        query,
        max_results=max_results,
        search_depth=search_depth,
        include_answer=include_answer,
        include_raw_content=include_raw_content,
        include_domains=include_domains,
        exclude_domains=exclude_domains,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", help="Search query")
    parser.add_argument("--max-results", type=int, default=5)
    parser.add_argument("--depth", default="basic", choices=["basic", "advanced"])
    parser.add_argument("--include-answer", action="store_true")
    parser.add_argument("--json", action="store_true", help="Emit raw JSON")
    args = parser.parse_args()

    results = search(
        args.query,
        max_results=args.max_results,
        search_depth=args.depth,
        include_answer=args.include_answer,
    )

    if args.json:
        print(json.dumps(results, indent=2))
        return 0

    if not results:
        print("(no results)")
        return 0

    for i, r in enumerate(results, 1):
        print(f"{i}. {r.get('title','(no title)')}")
        print(f"   {r.get('url','')}")
        content = (r.get("content") or "").replace("\n", " ")
        print(f"   {content[:200]}...")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

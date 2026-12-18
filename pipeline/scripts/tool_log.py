"""Tool-call logging helper — auto-timestamped, written by wrappers themselves.

Why: Hermes can fabricate tool-log entries (we saw synthetic 00:00:00Z timestamps
in batch 4). Removing that failure mode means the WRAPPERS write the log, not
the agent. The wrapper knows when it was called, what arguments came in, what
came back. Hermes can't lie about a call it didn't make if it isn't writing
the entry.

Usage from inside a wrapper:

    from tool_log import log_call, log_call_timed

    # one-shot
    log_call("tavily_search",
             input={"query": q, "max_results": n},
             outcome="ok",
             result_summary=f"{len(results)} results")

    # context-managed (auto-measures duration)
    with log_call_timed("playwright_goto", input={"url": url}) as entry:
        page.goto(url)
        entry["result_summary"] = f"{page.url} ({len(page.content())}B body)"

Where the log goes:
  - $LOTUS_TOOL_LOG_PATH if set (Hermes briefs set this per batch)
  - otherwise /root/lotus-pipeline/data/tool_log.jsonl (default catch-all)

Path is created if missing. Entries appended (never rewritten).
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DEFAULT_LOG = Path("/root/lotus-pipeline/data/tool_log.jsonl")


def _resolve_log_path() -> Path:
    p = os.environ.get("LOTUS_TOOL_LOG_PATH")
    if p:
        path = Path(p)
        if not path.is_absolute():
            path = Path("/root/lotus-pipeline") / path
        return path
    return DEFAULT_LOG


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def log_call(
    tool: str,
    *,
    input: dict[str, Any] | None = None,
    outcome: str = "ok",
    result_summary: str | None = None,
    error: str | None = None,
    duration_ms: int | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Append a single tool-call entry with a real wall-clock UTC timestamp."""
    entry: dict[str, Any] = {
        "ts": _now_iso(),
        "tool": tool,
        "input": input or {},
        "outcome": outcome,
        "source": "wrapper",
    }
    if result_summary is not None:
        entry["result_summary"] = result_summary
    if error is not None:
        entry["error"] = str(error)[:500]
    if duration_ms is not None:
        entry["duration_ms"] = duration_ms
    if extra:
        entry.update(extra)

    path = _resolve_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except Exception:
        # Tool logging is best-effort — never crash the wrapper because we
        # couldn't write a log entry.
        pass


@contextmanager
def log_call_timed(
    tool: str,
    *,
    input: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> Iterator[dict[str, Any]]:
    """Context manager that measures duration and logs at the end.

    Yields a dict the caller can populate with `result_summary` / `outcome` /
    `error`. The dict is what gets written.
    """
    state: dict[str, Any] = {"outcome": "ok"}
    t0 = time.time()
    try:
        yield state
    except Exception as exc:
        state["outcome"] = "error"
        state.setdefault("error", str(exc))
        log_call(
            tool,
            input=input,
            outcome="error",
            error=state.get("error"),
            duration_ms=int((time.time() - t0) * 1000),
            extra=extra,
        )
        raise
    log_call(
        tool,
        input=input,
        outcome=state.get("outcome", "ok"),
        result_summary=state.get("result_summary"),
        error=state.get("error"),
        duration_ms=int((time.time() - t0) * 1000),
        extra=extra,
    )

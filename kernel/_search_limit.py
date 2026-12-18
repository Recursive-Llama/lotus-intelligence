#!/usr/bin/env python3
"""Web-search exhaustion state — the Tavily analogue of _hermes_limit.

Policy (2026-06-11 Bruce): when we cannot search, STOP the search-dependent stages
loudly rather than let quality degrade silently. tavily_search writes this state when
every key is on cooldown and clears it on the next successful search; the
pipeline_production wake (investigations) and lead_supply wake (enrichment + grid)
check it and skip their search-dependent stages while it is active.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

STATE_PATH = Path(os.environ.get(
    "SEARCH_LIMIT_STATE_PATH",
    Path(__file__).resolve().parents[1] / "data" / "search_limit_state.json",
))
CHECKIN_PATH = STATE_PATH.parent / "checkin-queue.jsonl"
# A Tavily key cooldown is 1h; if no search has succeeded for longer than this after
# exhaustion was recorded, the state is stale enough to retry anyway.
ACTIVE_WINDOW_SECONDS = 60 * 60


def record_exhausted(detail: str) -> None:
    """Called by tavily_search when ALL keys are on cooldown. Posts ONE checkin per episode."""
    prior: dict[str, Any] = {}
    if STATE_PATH.exists():
        try:
            prior = json.loads(STATE_PATH.read_text())
        except (json.JSONDecodeError, OSError):
            prior = {}
    state = {
        "exhausted_at": time.time(),
        "detail": detail[:300],
        "checkin_posted": bool(prior.get("checkin_posted")),
    }
    if not state["checkin_posted"]:
        try:
            import uuid
            from datetime import datetime, timezone
            with CHECKIN_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "kind": "search_exhausted",
                    "note": ("ALL Tavily keys exhausted — search-dependent stages "
                             "(investigations, enrichment, grid) are PAUSED until a key "
                             "recovers. Bruce: decide on more keys / paid provider."),
                    "detail": detail[:300],
                    "checkin_id": str(uuid.uuid4())[:8],
                    "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }) + "\n")
            state["checkin_posted"] = True
        except OSError:
            pass
    STATE_PATH.write_text(json.dumps(state, indent=2))


def clear() -> None:
    """Called by tavily_search on any successful search."""
    if STATE_PATH.exists():
        try:
            STATE_PATH.unlink()
        except OSError:
            pass


def active_limit() -> dict[str, Any] | None:
    """Return the exhaustion state if search is currently unavailable, else None."""
    if not STATE_PATH.exists():
        return None
    try:
        state = json.loads(STATE_PATH.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    if (time.time() - float(state.get("exhausted_at") or 0)) > ACTIVE_WINDOW_SECONDS:
        return None  # cooldowns have lapsed; let the next caller try again
    return state


def status_line(state: dict[str, Any]) -> str:
    age_min = int((time.time() - float(state.get("exhausted_at") or 0)) / 60)
    return f"search exhausted {age_min}min ago: {state.get('detail', '')[:120]}"

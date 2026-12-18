"""Calibration gates for scaled LLM jobs."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from _db import db


class CalibrationRequired(RuntimeError):
    """Deprecated. The cumulative 5-call/7-day calibration gate was replaced by a rate-based
    runaway guard (see _llm.assert_within_rate_limit) because it froze the live pipeline as soon
    as volume rose. Kept for backward-compatible imports / except clauses."""


class RunawayRateExceeded(RuntimeError):
    """Raised when a single LLM job makes an absurd number of calls in a short window — almost
    certainly a loop/bug. A cost guard, NOT a quality gate (quality = send-approval + divergence-QA)."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def has_recent_calibration(job_id: str, *, within_days: int = 7) -> bool:
    db.bootstrap()
    row = db.fetchone(
        "SELECT approved_at FROM calibration_log WHERE job_id=? ORDER BY approved_at DESC LIMIT 1",
        (job_id,),
    )
    if not row:
        return False
    return _parse_iso(row["approved_at"]) >= datetime.now(timezone.utc) - timedelta(days=within_days)


def assert_calibration_or_small(job_id: str, item_count: int, *, threshold: int = 5) -> None:
    """No-op (retired). Batch-size calibration gating is superseded by the per-call rate guard
    in _llm.assert_within_rate_limit, which a batch's individual calls pass through. Left as a
    no-op so existing call sites keep working without re-blocking the pipeline."""
    return


def record_calibration(
    job_id: str,
    *,
    approved_by: str,
    pack_versions: dict[str, Any] | None = None,
    report_path: str | None = None,
    note: str | None = None,
) -> str:
    db.bootstrap()
    calibration_id = f"cal_{uuid.uuid4().hex[:12]}"
    db.execute(
        "INSERT INTO calibration_log "
        "(calibration_id, job_id, approved_at, approved_by, pack_versions_json, report_path, note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            calibration_id,
            job_id,
            now_iso(),
            approved_by,
            json.dumps(pack_versions or {}, sort_keys=True),
            report_path,
            note,
        ),
    )
    db.conn.commit()
    return calibration_id

"""Retry, escalation, and resilience audit helpers."""

from __future__ import annotations

import functools
import json
import random
import time
from datetime import datetime, timezone
from typing import Any, Callable, TypeVar

try:
    from typing import ParamSpec
except ImportError:  # Python 3.9
    from typing_extensions import ParamSpec

from _paths import AUDIT_PATH, ESCALATION_PATH

P = ParamSpec("P")
R = TypeVar("R")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _write_audit(entry: dict[str, Any]) -> None:
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def _escalate(kind: str, payload: dict[str, Any], *, reason: str) -> None:
    ESCALATION_PATH.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": _now_iso(),
        "kind": kind,
        "reason": reason,
        "payload": payload,
    }
    with ESCALATION_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def with_retry(
    *,
    kind: str,
    max_attempts: int = 3,
    base_delay_s: float = 30.0,
    second_delay_s: float = 180.0,
    retryable: tuple[type[Exception], ...] = (Exception,),
    escalate_on_exhaust: bool = True,
    payload_builder: Callable[..., dict[str, Any]] | None = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorate a retryable operation with audit and escalation.

    The retry schedule is explicit: attempt 1, wait base_delay_s, attempt 2,
    wait second_delay_s, attempt 3, then escalate if still failing.
    """

    def deco(fn: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            attempt = 0
            last_exc: Exception | None = None
            t0 = time.time()
            delays = [base_delay_s, second_delay_s]

            while attempt < max_attempts:
                attempt += 1
                try:
                    result = fn(*args, **kwargs)
                    _write_audit(
                        {
                            "ts": _now_iso(),
                            "kind": kind,
                            "outcome": "ok",
                            "attempts": attempt,
                            "duration_ms": int((time.time() - t0) * 1000),
                        }
                    )
                    return result
                except retryable as exc:
                    last_exc = exc
                    _write_audit(
                        {
                            "ts": _now_iso(),
                            "kind": kind,
                            "outcome": "retry",
                            "attempt": attempt,
                            "error": str(exc)[:500],
                        }
                    )
                    if attempt >= max_attempts:
                        break
                    delay = delays[min(attempt - 1, len(delays) - 1)]
                    time.sleep(delay * (0.9 + 0.2 * random.random()))

            _write_audit(
                {
                    "ts": _now_iso(),
                    "kind": kind,
                    "outcome": "exhausted",
                    "attempts": attempt,
                    "error": str(last_exc)[:500] if last_exc else "unknown",
                    "duration_ms": int((time.time() - t0) * 1000),
                }
            )

            if escalate_on_exhaust:
                if payload_builder is not None:
                    try:
                        payload = payload_builder(*args, last_exc=last_exc, **kwargs)
                    except Exception as build_exc:  # noqa: BLE001 - escalation must survive payload bugs
                        payload = {
                            "args_repr": repr(args)[:500],
                            "kwargs_repr": repr(kwargs)[:500],
                            "payload_builder_error": str(build_exc)[:300],
                        }
                else:
                    payload = {"args_repr": repr(args)[:500], "kwargs_repr": repr(kwargs)[:500]}
                _escalate(kind, payload, reason=f"max_attempts={max_attempts} exhausted: {last_exc}")

            if last_exc is not None:
                raise last_exc
            raise RuntimeError(f"{kind}: exhausted with no exception")

        return wrapper

    return deco

"""Shared OpenRouter LLM primitive with pack injection and schema checks."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import requests

from _calibration import assert_calibration_or_small
from _calibration import has_recent_calibration, CalibrationRequired, RunawayRateExceeded
from _db import db
from _paths import LLM_FAILURE_DIR, LLM_INCIDENTS_PATH

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# Cheap workhorse (default for the bulk of calls) and the expensive model used for
# (a) the last-resort repair incident, (b) deliberate high-stakes/broker-facing calls
# (see EXPENSIVE_MODEL), and (c) divergence re-derivation QA.
DEFAULT_MODEL = "deepseek/deepseek-v4-flash"
ESCALATION_MODEL = "deepseek/deepseek-v4-pro"
# Semantic alias: use for deliberate high-stakes calls (broker-facing thesis copy), not
# just repair fallback. Same underlying model as ESCALATION_MODEL.
EXPENSIVE_MODEL = ESCALATION_MODEL
# Multimodal model for reading image-only documents (e.g. Companies House accounts PDFs).
# NB: qwen3.5-flash-02-23 is vision-capable but only served by providers that violate our
# OpenRouter data-policy guardrails (404 "no endpoints matching"). qwen3-vl-30b-a3b-instruct
# is available under the strict no-logging policy and read test figures accurately.
VISION_MODEL = "qwen/qwen3-vl-30b-a3b-instruct"
# Our default/expensive models are REASONING models: reasoning tokens count against the
# completion budget BEFORE the JSON answer, so a small max_tokens truncates the output and
# trips the repair ladder. Enforce a floor so no call is starved of headroom (these models
# are cheap; generous budgets cost ~nothing). Call sites can still ask for MORE.
MIN_COMPLETION_TOKENS = 3000

# Schema for the pack_debrief field every pack-governed call must emit.
PACK_DEBRIEF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["guidance_applied", "guidance_deviated"],
    "properties": {
        "guidance_applied": {
            "type": "array",
            "items": {"type": "string"},
        },
        "guidance_deviated": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["guidance", "reason", "confidence"],
                "properties": {
                    "guidance":   {"type": "string"},
                    "reason":     {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                },
            },
        },
        "guidance_unclear":   {"type": "array", "items": {"type": "string"}},
        "missing_guidance":   {"type": "array", "items": {"type": "string"}},
        "notes":              {"type": "string"},
    },
}

_DEBRIEF_INSTRUCTION = """\

## Response contract (pack-governed call)
Your response MUST be a JSON object with exactly two top-level keys:

  "result"      — your task output, matching the schema for this job
  "pack_debrief" — your self-assessment of how you applied the pack guidance:
    {
      "guidance_applied": ["<specific guidance point you followed>", ...],
      "guidance_deviated": [
        {"guidance": "<what the pack said>", "reason": "<why you deviated>", "confidence": 0.0-1.0}
      ],
      "guidance_unclear": ["<unclear guidance>", ...],
      "missing_guidance": ["<guidance you needed but wasn't in the pack>", ...]
    }

Empty arrays are valid. Do not omit pack_debrief; calls without it are rejected and retried.\
"""


class LLMCallError(RuntimeError):
    """Raised when an LLM call fails or returns invalid JSON."""

    def __init__(self, message: str, *, raw_content: str | None = None, category: str = "llm_error"):
        super().__init__(message)
        self.raw_content = raw_content
        self.category = category


class SchemaValidationError(LLMCallError):
    """Raised when the parsed JSON does not match the declared schema."""

    def __init__(
        self,
        message: str,
        *,
        raw_content: str | None = None,
        category: str = "schema_validation_error",
        path: str | None = None,
        keyword: str | None = None,
        limit: int | float | None = None,
    ):
        super().__init__(message, raw_content=raw_content, category=category)
        self.path = path
        self.keyword = keyword
        self.limit = limit


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _prompt_hash(system_prompt: str, user_prompt: str) -> str:
    return hashlib.sha256((system_prompt + "\n---\n" + user_prompt).encode("utf-8")).hexdigest()[:16]


def _validate_json(value: Any, schema: dict[str, Any] | None, *, path: str = "$") -> None:
    if schema is None:
        return
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        child_errors = []
        for child_type in schema_type:
            if child_type == "null" and value is None:
                return
            try:
                _validate_json(value, {**schema, "type": child_type}, path=path)
                return
            except SchemaValidationError as exc:
                child_errors.append(str(exc))
        raise SchemaValidationError(f"{path}: did not match any allowed type ({'; '.join(child_errors)})", path=path, keyword="type")
    if schema_type == "object":
        if not isinstance(value, dict):
            raise SchemaValidationError(f"{path}: expected object", path=path, keyword="type")
        for key in schema.get("required", []):
            if key not in value:
                raise SchemaValidationError(f"{path}.{key}: required", path=f"{path}.{key}", keyword="required")
        props = schema.get("properties", {})
        for key, child_schema in props.items():
            if key in value:
                _validate_json(value[key], child_schema, path=f"{path}.{key}")
    elif schema_type == "array":
        if not isinstance(value, list):
            raise SchemaValidationError(f"{path}: expected array", path=path, keyword="type")
        item_schema = schema.get("items")
        if item_schema:
            for i, item in enumerate(value):
                _validate_json(item, item_schema, path=f"{path}[{i}]")
    elif schema_type == "string":
        if not isinstance(value, str):
            raise SchemaValidationError(f"{path}: expected string", path=path, keyword="type")
    elif schema_type == "number":
        if not isinstance(value, (int, float)):
            raise SchemaValidationError(f"{path}: expected number", path=path, keyword="type")
    elif schema_type == "integer":
        if not isinstance(value, int):
            raise SchemaValidationError(f"{path}: expected integer", path=path, keyword="type")
    elif schema_type == "boolean":
        if not isinstance(value, bool):
            raise SchemaValidationError(f"{path}: expected boolean", path=path, keyword="type")
    if "enum" in schema and value not in schema["enum"]:
        raise SchemaValidationError(f"{path}: {value!r} not in enum", path=path, keyword="enum")
    if isinstance(value, str) and "maxLength" in schema and len(value) > int(schema["maxLength"]):
        raise SchemaValidationError(f"{path}: exceeds maxLength", path=path, keyword="maxLength", limit=int(schema["maxLength"]))
    if isinstance(value, (int, float)):
        if "minimum" in schema and value < schema["minimum"]:
            raise SchemaValidationError(f"{path}: below minimum", path=path, keyword="minimum", limit=schema["minimum"])
        if "maximum" in schema and value > schema["maximum"]:
            raise SchemaValidationError(f"{path}: above maximum", path=path, keyword="maximum", limit=schema["maximum"])


def _active_pack(pack_id: str) -> dict[str, Any] | None:
    return db.fetchone(
        "SELECT * FROM lesson_packs "
        "WHERE pack_id=? AND status='active' "
        "ORDER BY version DESC LIMIT 1",
        (pack_id,),
    )


def _select_variant(pack_id: str, call_id: str) -> tuple[str | None, str | None]:
    """Return (variant_id, variant_body) for an active variant test, or (None, None) if none active."""
    active_variants = db.fetchall(
        "SELECT * FROM pack_variants WHERE pack_id=? AND status='active'",
        (pack_id,),
    )
    if not active_variants:
        return (None, None)
    h = hashlib.sha256(f"{pack_id}:{call_id}".encode()).hexdigest()
    r = int(h[:8], 16) / 0xFFFFFFFF
    cumulative = 0.0
    for v in active_variants:
        cumulative += v["traffic_share"]
        if r < cumulative:
            db.execute(
                "INSERT OR IGNORE INTO pack_variant_assignments "
                "(call_id, pack_id, variant_id, assigned_at) VALUES (?, ?, ?, ?)",
                (call_id, pack_id, v["variant_id"], now_iso()),
            )
            db.conn.commit()
            return (v["variant_id"], v["variant_body"])
    # Remainder falls through to control body; do not record a variant assignment.
    return (None, None)


def _build_system_prompt(
    job_id: str,
    call_id: str,
) -> tuple[str, int | None, int | None, str, int, str | None]:
    """Return (system_prompt, domain_pack_version, job_pack_version, job_pack_id, job_pack_version, variant_id)."""
    db.bootstrap()
    job = db.fetchone("SELECT * FROM job_registry WHERE job_id=? AND active=1", (job_id,))
    if not job:
        raise LLMCallError(f"job_id {job_id!r} is not registered or active")
    domain_pack = _active_pack(f"{job['domain']}_pack")
    job_pack_id = f"{job_id}_pack"
    job_pack = _active_pack(job_pack_id)
    if not domain_pack or not job_pack:
        raise LLMCallError(f"job_id {job_id!r} has no active domain/job pack")

    # Variant selection: use variant body if an A/B test is active for this job pack.
    variant_id, variant_body = _select_variant(job_pack_id, call_id)
    effective_job_body = (variant_body or job_pack["prompt_body"]).strip()

    prompt = (
        "# Domain task guidance\n"
        f"{domain_pack['prompt_body'].strip()}\n\n"
        "# Job guidance\n"
        f"{effective_job_body}"
        f"{_DEBRIEF_INSTRUCTION}"
    )
    return prompt, domain_pack["version"], job_pack["version"], job_pack_id, job_pack["version"], variant_id


def _wrap_schema_for_debrief(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Wrap the caller's task schema inside a {result, pack_debrief} envelope."""
    return {
        "type": "object",
        "required": ["result", "pack_debrief"],
        "properties": {
            "result":       schema if schema is not None else {"type": "object"},
            "pack_debrief": PACK_DEBRIEF_SCHEMA,
        },
    }


def _persist_pack_debrief(
    *,
    call_id: str,
    pack_id: str,
    pack_version: int,
    variant_id: str | None,
    job_id: str,
    debrief: dict[str, Any],
    case_id: str | None = None,
    broker_id: str | None = None,
    firm_size_band: str | None = None,
    case_product: str | None = None,
    recipient_tier: str | None = None,
    signal_source: str | None = None,
) -> None:
    import json as _json
    from datetime import datetime as _dt, timezone as _tz
    ts = _dt.now(_tz.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    day_of_week = _dt.now(_tz.utc).strftime("%a")
    db.execute(
        "INSERT OR IGNORE INTO pack_debriefs ("
        "  debrief_id, pack_id, pack_version, variant_id, job_id, call_id,"
        "  case_id, broker_id, ts,"
        "  cohort_firm_size_band, cohort_case_product, cohort_recipient_tier,"
        "  cohort_signal_source, cohort_day_of_week,"
        "  guidance_applied_json, guidance_deviated_json,"
        "  guidance_unclear_json, missing_guidance_json, notes"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            f"deb_{uuid.uuid4().hex[:16]}",
            pack_id,
            pack_version,
            variant_id,
            job_id,
            call_id,
            case_id,
            broker_id,
            ts,
            firm_size_band,
            case_product,
            recipient_tier,
            signal_source,
            day_of_week,
            _json.dumps(debrief.get("guidance_applied") or [], ensure_ascii=False),
            _json.dumps(debrief.get("guidance_deviated") or [], ensure_ascii=False),
            _json.dumps(debrief.get("guidance_unclear") or [], ensure_ascii=False) if debrief.get("guidance_unclear") is not None else None,
            _json.dumps(debrief.get("missing_guidance") or [], ensure_ascii=False) if debrief.get("missing_guidance") is not None else None,
            debrief.get("notes"),
        ),
    )
    db.conn.commit()


def _extract_cost(response: requests.Response, body: dict[str, Any] | None = None) -> float | None:
    # OpenRouter returns spend in the usage object when the request opts in with
    # `usage: {include: true}` (see _call_openrouter_raw payload). That is the real
    # source — the x-openrouter-cost header is not actually sent, so without this the
    # logged cost was always NULL. Header kept as a defensive fallback.
    if body:
        cost = (body.get("usage") or {}).get("cost")
        if cost is not None:
            try:
                return float(cost)
            except (ValueError, TypeError):
                pass
    for header in ("x-openrouter-cost", "openrouter-cost"):
        raw = response.headers.get(header)
        if raw:
            try:
                return float(raw)
            except ValueError:
                return None
    return None


def _call_openrouter_raw(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    wants_json: bool,
    temperature: float,
    max_tokens: int,
    timeout_s: float,
    images: list[dict[str, str]] | None = None,
) -> tuple[str, dict[str, Any], float | None]:
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise LLMCallError("OPENROUTER_API_KEY not set")
    # Multimodal: when images are supplied, the user turn becomes a content array
    # (text + one image_url part per image, each a base64 data URL). Used for
    # image-only documents like scanned Companies House accounts PDFs.
    if images:
        user_content: Any = [{"type": "text", "text": user_prompt}] + [
            {"type": "image_url", "image_url": {"url": f"data:{img['mime']};base64,{img['b64']}"}}
            for img in images
        ]
    else:
        user_content = user_prompt
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "response_format": {"type": "json_object"} if wants_json else None,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "usage": {"include": True},  # ask OpenRouter to return spend in body.usage.cost
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://lotusintelligence.co.uk",
        "X-Title": "Lotus Intelligence",
    }
    # Reasoning models (deepseek v4) intermittently return ONLY reasoning tokens with empty
    # content. That is a transient quirk, not a malformed answer — a plain re-request usually
    # succeeds. Retry on empty content before handing back to the repair ladder (which would
    # otherwise waste attempts "repairing" nothing and can fall through to a false hold).
    last: tuple[str, dict[str, Any], float | None] = ("", {}, None)
    for attempt in range(3):
        response = requests.post(OPENROUTER_URL, headers=headers, json=payload, timeout=timeout_s)
        response.raise_for_status()
        body = response.json()
        content = _repair_mojibake(body["choices"][0]["message"].get("content") or "")
        usage, cost = body.get("usage", {}), _extract_cost(response, body)
        if content.strip():
            return content, usage, cost
        last = (content, usage, cost)
        if attempt < 2:
            time.sleep(0.4)
    return last


# Models occasionally emit UTF-8-as-cp1252 mojibake tokens (e.g. 'Â£' for '£')
# even when every prompt input is clean -- observed in broker-facing thesis drafts. The map is
# built by round-tripping each character the way the corruption happens, so the byte sequences
# are exact; none of them are legitimate English output, so blanket replacement is safe.
def _build_mojibake_map() -> dict[str, str]:
    out: dict[str, str] = {}
    for c in "£’‘“”–—€…éèàüöä ":
        for codec in ("cp1252", "latin-1"):
            try:
                bad = c.encode("utf-8").decode(codec)
            except UnicodeDecodeError:
                continue
            out[bad] = c
    return out


_MOJIBAKE_MAP = _build_mojibake_map()


def _repair_mojibake(content: str) -> str:
    if "Â" not in content and "â" not in content:
        return content
    for bad, good in _MOJIBAKE_MAP.items():
        content = content.replace(bad, good)
    return content


def _json_candidate(content: str) -> str:
    stripped = (content or "").strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.IGNORECASE | re.DOTALL)
    if fence:
        return fence.group(1).strip()
    if stripped and not stripped.startswith("{"):
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start >= 0 and end > start:
            return stripped[start : end + 1]
    return stripped


def _parse_model_json(content: str, schema: dict[str, Any] | None) -> dict[str, Any]:
    candidate = _json_candidate(content)
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise LLMCallError(f"non-JSON response: {exc}", raw_content=content, category="json_parse_error") from exc
    try:
        _validate_json(parsed, schema)
    except SchemaValidationError as exc:
        raise SchemaValidationError(
            str(exc),
            raw_content=content,
            category="schema_validation_error",
            path=exc.path,
            keyword=exc.keyword,
            limit=exc.limit,
        ) from exc
    return parsed


def _get_path_value(value: Any, path: str | None) -> Any:
    if not path or not path.startswith("$."):
        return None
    current = value
    for part in path[2:].split("."):
        if isinstance(current, dict):
            current = current.get(part)
        else:
            return None
    return current


def _set_path_value(value: dict[str, Any], path: str | None, replacement: Any) -> dict[str, Any]:
    if not path or not path.startswith("$."):
        return value
    out = json.loads(json.dumps(value))
    current: Any = out
    parts = path[2:].split(".")
    for part in parts[:-1]:
        if not isinstance(current, dict):
            return value
        current = current.get(part)
    if isinstance(current, dict):
        current[parts[-1]] = replacement
    return out


def _field_repair_schema(field_name: str, field_schema: dict[str, Any]) -> dict[str, Any]:
    clean_field_schema = {key: value for key, value in field_schema.items() if key != "required"}
    return {
        "type": "object",
        "required": [field_name],
        "properties": {field_name: clean_field_schema},
    }


def _schema_for_path(schema: dict[str, Any] | None, path: str | None) -> dict[str, Any] | None:
    if not schema or not path or not path.startswith("$."):
        return None
    current = schema
    for part in path[2:].split("."):
        props = current.get("properties") if isinstance(current, dict) else None
        if not isinstance(props, dict) or part not in props:
            return None
        current = {key: value for key, value in props[part].items() if key != "required"}
    return current


def _classify_call_kind(*, model: str, attempt_no: int) -> str:
    """Why was this model used? pro-by-design vs pro-by-escalation vs cheap.

    - normal:          attempt 1 on the cheap default (the dominant, healthy path)
    - intended_pro:    attempt 1 deliberately on the expensive model (thesis / direct pro)
    - recovered_retry: a flash retry (attempt 2/3) that resolved without reaching pro
    - escalation:      reached the expensive model only because the cheap attempts failed
    """
    if attempt_no >= 4 or (model == EXPENSIVE_MODEL and attempt_no > 1):
        return "escalation"
    if attempt_no == 1:
        return "intended_pro" if model == EXPENSIVE_MODEL else "normal"
    return "recovered_retry"


def _log_call(
    *,
    call_id: str,
    job_id: str,
    model: str,
    domain_pack_version: int | None,
    job_pack_version: int | None,
    prompt_hash: str,
    usage: dict[str, Any] | None,
    cost_usd: float | None,
    duration_ms: int,
    success: bool,
    error: str | None = None,
    attempt_no: int = 1,
    prior_attempts: list[dict[str, Any]] | None = None,
) -> None:
    # OR REPLACE: a single openrouter_call can log twice for one call_id when an
    # attempt fails then a retry succeeds. Keep one row per call (final outcome) —
    # this is also the correct unit for the calibration gate, which counts calls.
    # The surviving (final) write carries the full attempt trail, so call_kind /
    # attempt_models / escalation_reason describe the whole call, not just the last hop.
    prior = [a for a in (prior_attempts or []) if int(a.get("attempt", 0)) < attempt_no]
    attempt_models = [a.get("model") for a in prior] + [model]
    call_kind = _classify_call_kind(model=model, attempt_no=attempt_no)
    escalation_reason = (
        "; ".join(f"a{a.get('attempt')}:{a.get('category')}" for a in prior) or None
    ) if call_kind == "escalation" else None
    db.execute(
        "INSERT OR REPLACE INTO llm_call_log "
        "(call_id, job_id, model, domain_pack_version, job_pack_version, prompt_hash, "
        "input_tokens, output_tokens, cost_usd, duration_ms, success, error, created_at, "
        "attempt_no, attempts_count, attempt_models, call_kind, escalation_reason) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            call_id,
            job_id,
            model,
            domain_pack_version,
            job_pack_version,
            prompt_hash,
            (usage or {}).get("prompt_tokens"),
            (usage or {}).get("completion_tokens"),
            cost_usd,
            duration_ms,
            1 if success else 0,
            error,
            now_iso(),
            attempt_no,
            len(attempt_models),
            json.dumps(attempt_models, ensure_ascii=False),
            call_kind,
            escalation_reason,
        ),
    )
    db.conn.commit()


def log_external_call(
    *,
    job_id: str,
    model: str,
    call_kind: str,
    usage: dict[str, Any] | None = None,
    cost_usd: float | None = None,
    duration_ms: int = 0,
    success: bool = True,
    error: str | None = None,
) -> None:
    """Record a billed LLM request that does NOT go through openrouter_call.

    For direct _call_openrouter_raw users (divergence QA, thesis lab) and the
    secondary classifier client. call_kind is explicit ('qa' | 'lab' | 'normal')
    so these never masquerade as escalations. Best-effort: never raises.
    """
    try:
        db.execute(
            "INSERT OR REPLACE INTO llm_call_log "
            "(call_id, job_id, model, domain_pack_version, job_pack_version, prompt_hash, "
            "input_tokens, output_tokens, cost_usd, duration_ms, success, error, created_at, "
            "attempt_no, attempts_count, attempt_models, call_kind, escalation_reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"llm_ext_{uuid.uuid4().hex[:16]}",
                job_id,
                model,
                None,
                None,
                None,
                (usage or {}).get("prompt_tokens"),
                (usage or {}).get("completion_tokens"),
                cost_usd,
                duration_ms,
                1 if success else 0,
                error,
                now_iso(),
                1,
                1,
                json.dumps([model], ensure_ascii=False),
                call_kind,
                None,
            ),
        )
        db.conn.commit()
    except Exception:  # noqa: BLE001 - tracking must never break the caller
        pass


def _write_raw_attempt(
    *,
    incident_id: str,
    attempt: int,
    model: str,
    raw_content: str | None,
    error: str,
    category: str,
) -> str | None:
    if raw_content is None:
        return None
    LLM_FAILURE_DIR.mkdir(parents=True, exist_ok=True)
    path = LLM_FAILURE_DIR / f"{incident_id}-attempt-{attempt}-{model.replace('/', '_')}.txt"
    path.write_text(raw_content, encoding="utf-8")
    meta_path = path.with_suffix(".json")
    meta_path.write_text(
        json.dumps(
            {
                "incident_id": incident_id,
                "attempt": attempt,
                "model": model,
                "category": category,
                "error": error[:1000],
                "created_at": now_iso(),
                "raw_chars": len(raw_content),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return str(path)


def _record_attempt_failure(
    *,
    incident_id: str,
    attempts: list[dict[str, Any]],
    attempt: int,
    call_id: str,
    job_id: str,
    model: str,
    domain_pack_version: int | None,
    job_pack_version: int | None,
    prompt_hash: str,
    started: float,
    exc: Exception,
    usage: dict[str, Any] | None = None,
    cost_usd: float | None = None,
) -> None:
    raw = exc.raw_content if isinstance(exc, LLMCallError) else None
    category = exc.category if isinstance(exc, LLMCallError) else exc.__class__.__name__
    raw_path = _write_raw_attempt(
        incident_id=incident_id,
        attempt=attempt,
        model=model,
        raw_content=raw,
        error=str(exc),
        category=category,
    )
    attempts.append(
        {
            "attempt": attempt,
            "model": model,
            "category": category,
            "error": str(exc)[:1000],
            "raw_output_path": raw_path,
            "raw_preview": (raw or "")[:500],
        }
    )
    _log_call(
        call_id=call_id,
        job_id=job_id,
        model=model,
        domain_pack_version=domain_pack_version,
        job_pack_version=job_pack_version,
        prompt_hash=prompt_hash,
        usage=usage,
        cost_usd=cost_usd,
        duration_ms=int((time.time() - started) * 1000),
        success=False,
        error=f"{category}: {str(exc)[:450]}",
        attempt_no=attempt,
        prior_attempts=attempts,
    )


def _write_atlas_incident(
    *,
    incident_id: str,
    job_id: str,
    prompt_hash: str,
    attempts: list[dict[str, Any]],
    final_error: str,
) -> None:
    LLM_INCIDENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": now_iso(),
        "incident_id": incident_id,
        "job_id": job_id,
        "prompt_hash": prompt_hash,
        "status": "unresolved",
        "final_error": final_error[:1000],
        "attempts": attempts,
        "atlas_review_needed": True,
        "atlas_questions": [
            "Was this a one-off provider/model formatting failure?",
            "Is this task too difficult or too large for the default model?",
            "Should this job route some cases directly to the escalation model?",
            "Should prompt/context assembly or schema validation change?",
        ],
    }
    with LLM_INCIDENTS_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def _schema_prompt(schema: dict[str, Any] | None) -> str:
    return json.dumps(schema or {"type": "object"}, ensure_ascii=False, indent=2)


def _repair_prompt(*, raw_output: str | None, error: str, schema: dict[str, Any] | None) -> str:
    return (
        "Repair this failed LLM answer into strict valid JSON matching the schema below. "
        "Do not add new facts. Do not redo the task. Preserve the answer's substance where possible. "
        "Return only the repaired JSON object.\n\n"
        f"SCHEMA:\n{_schema_prompt(schema)}\n\n"
        f"ERROR:\n{error}\n\n"
        f"FAILED ANSWER:\n{raw_output or '[no model output was captured]'}"
    )


def _field_repair_prompt(
    *,
    field_path: str,
    current_value: Any,
    error: str,
    field_schema: dict[str, Any],
) -> str:
    max_len = field_schema.get("maxLength")
    limit_text = f" The value must be {max_len} characters or fewer." if max_len else ""
    field_name = field_path.split(".")[-1]
    return (
        f"Repair only the field {field_path}.{limit_text} "
        "Preserve the meaning and evidence, but make the smallest correction needed. "
        f"Return only JSON with this shape: {{\"{field_name}\": <corrected value>}}.\n\n"
        f"FIELD_SCHEMA:\n{json.dumps(_field_repair_schema(field_name, field_schema), ensure_ascii=False, indent=2)}\n\n"
        f"ERROR:\n{error}\n\n"
        f"CURRENT_VALUE:\n{json.dumps(current_value, ensure_ascii=False)}"
    )


DIAGNOSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["diagnosis", "failure_category", "recoverable", "final_json"],
    "properties": {
        "diagnosis": {"type": "string"},
        "failure_category": {"type": "string"},
        "recoverable": {"type": "boolean"},
        "final_json": {"type": ["object", "null"]},
    },
}


def _diagnosis_prompt(
    *,
    original_task: str,
    schema: dict[str, Any] | None,
    attempts: list[dict[str, Any]],
) -> str:
    return (
        "Diagnose this LLM failure trail. If there is an obvious safe fix, include it in final_json. "
        "Do not add new facts beyond the original task outputs/context. Return only JSON matching the diagnosis schema.\n\n"
        f"DIAGNOSIS_SCHEMA:\n{_schema_prompt(DIAGNOSIS_SCHEMA)}\n\n"
        f"TARGET_SCHEMA:\n{_schema_prompt(schema)}\n\n"
        f"ORIGINAL_TASK:\n{original_task}\n\n"
        f"ATTEMPTS:\n{json.dumps(attempts, ensure_ascii=False, indent=2)}"
    )


def _escalation_incident_prompt(
    *,
    original_task: str,
    schema: dict[str, Any] | None,
    attempts: list[dict[str, Any]],
) -> str:
    return (
        "You are receiving a structured LLM failure incident. Make exactly one attempt to recover the final answer. "
        "If safe, return only valid JSON matching TARGET_SCHEMA. If not safe, return JSON matching TARGET_SCHEMA with "
        "the fields you can support and conservative null/empty values; do not invent evidence.\n\n"
        f"TARGET_SCHEMA:\n{_schema_prompt(schema)}\n\n"
        f"ORIGINAL_TASK:\n{original_task}\n\n"
        f"FAILURE_TRAIL:\n{json.dumps(attempts, ensure_ascii=False, indent=2)}"
    )


_RUNAWAY_CEILING: int | None = None


def _runaway_ceiling() -> int:
    """Max LLM calls per job per hour before we treat it as a runaway loop. 0 disables. Cached.

    Replaces the old cumulative calibration gate (5 calls / 7 days) which froze the live pipeline
    the moment volume rose. This is purely a cost/runaway guard — the ceiling is set high enough
    that normal operation never reaches it; only a buggy loop does. Quality is enforced elsewhere
    (human send-approval + divergence-QA), not here.
    """
    global _RUNAWAY_CEILING
    if _RUNAWAY_CEILING is None:
        ceiling = 1000
        try:
            from load_config import load_config
            cfg = load_config()
            ceiling = int((cfg.get("llm_runaway") or {}).get("max_calls_per_job_per_hour") or 1000)
        except Exception:  # noqa: BLE001 - missing/invalid config => safe default
            ceiling = 1000
        _RUNAWAY_CEILING = max(0, ceiling)
    return _RUNAWAY_CEILING


def _calls_in_window(job_id: str, *, hours: int = 1) -> int:
    db.bootstrap()
    row = db.fetchone(
        "SELECT COUNT(*) AS c FROM llm_call_log WHERE job_id=? AND created_at >= datetime('now', ?)",
        (job_id, f"-{hours} hours"),
    )
    return int(row["c"] if row else 0)


def assert_within_rate_limit(job_id: str, *, calibration_run: bool = False) -> None:
    """Runaway guard: pause a job that is making an absurd number of calls per hour (a loop/bug),
    before it blows the budget. NOT a quality gate. High ceiling: normal operation never trips it."""
    if calibration_run:
        return
    ceiling = _runaway_ceiling()
    if ceiling <= 0:
        return
    recent = _calls_in_window(job_id, hours=1)
    if recent >= ceiling:
        try:  # loud, visible — a runaway is real money
            with LLM_INCIDENTS_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(
                    {"ts": now_iso(), "kind": "runaway_rate", "job_id": job_id,
                     "calls_last_hour": recent, "ceiling": ceiling}, sort_keys=True) + "\n")
        except Exception:  # noqa: BLE001
            pass
        raise RunawayRateExceeded(
            f"Job {job_id}: {recent} LLM calls in the last hour exceeds the runaway ceiling "
            f"{ceiling} — paused to prevent a cost blowout."
        )


def openrouter_call(
    *,
    job_id: str,
    user_prompt: str,
    schema: dict[str, Any] | None = None,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.2,
    max_tokens: int = 3000,
    timeout_s: float = 30.0,
    calibration_run: bool = False,
    images: list[dict[str, str]] | None = None,
    # Cohort metadata for pack_debriefs (all optional; populated where applicable)
    case_id: str | None = None,
    broker_id: str | None = None,
    firm_size_band: str | None = None,
    case_product: str | None = None,
    recipient_tier: str | None = None,
    signal_source: str | None = None,
) -> dict[str, Any]:
    assert_within_rate_limit(job_id, calibration_run=calibration_run)

    # Generate call_id upfront — needed for variant assignment before the call.
    call_id = f"llm_{uuid.uuid4().hex[:16]}"

    (
        system_prompt,
        domain_pack_version,
        job_pack_version,
        job_pack_id,
        _job_pack_ver,
        variant_id,
    ) = _build_system_prompt(job_id, call_id)

    # Wrap schema to require pack_debrief envelope.
    envelope_schema = _wrap_schema_for_debrief(schema)

    # Reasoning-model headroom: never run a call below the floor (reasoning + JSON).
    max_tokens = max(max_tokens, MIN_COMPLETION_TOKENS)

    phash = _prompt_hash(system_prompt, user_prompt)
    incident_id = f"llm_inc_{uuid.uuid4().hex[:12]}"
    attempts: list[dict[str, Any]] = []

    def run_attempt(attempt_no: int, candidate_model: str, prompt: str, target_schema: dict[str, Any] | None, *, attempt_images: list[dict[str, str]] | None = None) -> dict[str, Any]:
        started = time.time()
        usage: dict[str, Any] | None = None
        cost: float | None = None
        try:
            raw, usage, cost = _call_openrouter_raw(
                model=candidate_model,
                system_prompt=system_prompt,
                user_prompt=prompt,
                wants_json=bool(target_schema),
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
                images=attempt_images,
            )
            result = _parse_model_json(raw, target_schema)
            _log_call(
                call_id=call_id,
                job_id=job_id,
                model=candidate_model,
                domain_pack_version=domain_pack_version,
                job_pack_version=job_pack_version,
                prompt_hash=phash,
                usage=usage,
                cost_usd=cost,
                duration_ms=int((time.time() - started) * 1000),
                success=True,
                attempt_no=attempt_no,
                prior_attempts=attempts,
            )
            return result
        except (requests.RequestException, LLMCallError) as exc:
            _record_attempt_failure(
                incident_id=incident_id,
                attempts=attempts,
                attempt=attempt_no,
                call_id=call_id,
                job_id=job_id,
                model=candidate_model,
                domain_pack_version=domain_pack_version,
                job_pack_version=job_pack_version,
                prompt_hash=phash,
                started=started,
                exc=exc,
                usage=usage,
                cost_usd=cost,
            )
            raise

    first_raw: str | None = None
    first_error = "unknown"
    first_parsed: dict[str, Any] | None = None
    first_schema_error: SchemaValidationError | None = None
    try:
        full = run_attempt(1, model, user_prompt, envelope_schema, attempt_images=images)
    except (requests.RequestException, LLMCallError) as first_exc:
        first_raw = first_exc.raw_content if isinstance(first_exc, LLMCallError) else None
        first_error = str(first_exc)
        if isinstance(first_exc, SchemaValidationError) and first_raw:
            try:
                first_parsed = json.loads(_json_candidate(first_raw))
                first_schema_error = first_exc
            except json.JSONDecodeError:
                first_parsed = None
        full = None

    if full is not None:
        return _extract_and_persist_debrief(
            full=full,
            call_id=call_id,
            job_pack_id=job_pack_id,
            job_pack_version=_job_pack_ver,
            variant_id=variant_id,
            job_id=job_id,
            case_id=case_id,
            broker_id=broker_id,
            firm_size_band=firm_size_band,
            case_product=case_product,
            recipient_tier=recipient_tier,
            signal_source=signal_source,
            # Divergence QA: sample attempt-1 cheap-model successes (the dominant path)
            # for independent re-derivation on v4-pro. No-op unless images is None and
            # the model is the cheap default.
            task_model=None if images else model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            task_schema=schema,
        )

    if (
        first_parsed is not None
        and first_schema_error is not None
        and first_schema_error.keyword == "maxLength"
        and first_schema_error.path
    ):
        field_schema = _schema_for_path(envelope_schema, first_schema_error.path)
        current_value = _get_path_value(first_parsed, first_schema_error.path)
        if field_schema and current_value is not None:
            field_name = first_schema_error.path.split(".")[-1]
            try:
                repair = run_attempt(
                    2,
                    model,
                    _field_repair_prompt(
                        field_path=first_schema_error.path,
                        current_value=current_value,
                        error=first_error,
                        field_schema=field_schema,
                    ),
                    _field_repair_schema(field_name, field_schema),
                )
                patched = _set_path_value(first_parsed, first_schema_error.path, repair[field_name])
                _validate_json(patched, envelope_schema)
                return _extract_and_persist_debrief(
                    full=patched,
                    call_id=call_id,
                    job_pack_id=job_pack_id,
                    job_pack_version=_job_pack_ver,
                    variant_id=variant_id,
                    job_id=job_id,
                    case_id=case_id,
                    broker_id=broker_id,
                    firm_size_band=firm_size_band,
                    case_product=case_product,
                    recipient_tier=recipient_tier,
                    signal_source=signal_source,
                )
            except (requests.RequestException, LLMCallError, KeyError):
                pass

    try:
        full = run_attempt(2, model, _repair_prompt(raw_output=first_raw, error=first_error, schema=envelope_schema), envelope_schema)
        return _extract_and_persist_debrief(
            full=full,
            call_id=call_id,
            job_pack_id=job_pack_id,
            job_pack_version=_job_pack_ver,
            variant_id=variant_id,
            job_id=job_id,
            case_id=case_id,
            broker_id=broker_id,
            firm_size_band=firm_size_band,
            case_product=case_product,
            recipient_tier=recipient_tier,
            signal_source=signal_source,
        )
    except (requests.RequestException, LLMCallError):
        pass

    try:
        diagnosis = run_attempt(3, model, _diagnosis_prompt(original_task=user_prompt, schema=envelope_schema, attempts=attempts), DIAGNOSIS_SCHEMA)
        final_json = diagnosis.get("final_json")
        if isinstance(final_json, dict):
            try:
                _validate_json(final_json, envelope_schema)
                return _extract_and_persist_debrief(
                    full=final_json,
                    call_id=call_id,
                    job_pack_id=job_pack_id,
                    job_pack_version=_job_pack_ver,
                    variant_id=variant_id,
                    job_id=job_id,
                    case_id=case_id,
                    broker_id=broker_id,
                    firm_size_band=firm_size_band,
                    case_product=case_product,
                    recipient_tier=recipient_tier,
                    signal_source=signal_source,
                )
            except SchemaValidationError as exc:
                _record_attempt_failure(
                    incident_id=incident_id,
                    attempts=attempts,
                    attempt=3,
                    call_id=call_id,
                    job_id=job_id,
                    model=model,
                    domain_pack_version=domain_pack_version,
                    job_pack_version=job_pack_version,
                    prompt_hash=phash,
                    started=time.time(),
                    exc=exc,
                )
    except (requests.RequestException, LLMCallError):
        pass

    try:
        # ESCALATION_MODEL is text-only; a vision task must stay on its (multimodal) model.
        escalation_model = model if images else ESCALATION_MODEL
        full = run_attempt(4, escalation_model, _escalation_incident_prompt(original_task=user_prompt, schema=envelope_schema, attempts=attempts), envelope_schema, attempt_images=images)
        return _extract_and_persist_debrief(
            full=full,
            call_id=call_id,
            job_pack_id=job_pack_id,
            job_pack_version=_job_pack_ver,
            variant_id=variant_id,
            job_id=job_id,
            case_id=case_id,
            broker_id=broker_id,
            firm_size_band=firm_size_band,
            case_product=case_product,
            recipient_tier=recipient_tier,
            signal_source=signal_source,
        )
    except (requests.RequestException, LLMCallError) as sonnet_exc:
        _write_atlas_incident(
            incident_id=incident_id,
            job_id=job_id,
            prompt_hash=phash,
            attempts=attempts,
            final_error=str(sonnet_exc),
        )
        raise


_DIVERGENCE_SAMPLE_RATE: float | None = None


def _divergence_sample_rate() -> float:
    """Fraction of cheap-model calls to capture for divergence QA (0.0 = off). Cached."""
    global _DIVERGENCE_SAMPLE_RATE
    if _DIVERGENCE_SAMPLE_RATE is None:
        rate = 0.0
        try:
            from load_config import load_config
            cfg = load_config()
            rate = float((cfg.get("divergence_qa") or {}).get("sample_rate") or 0.0)
        except Exception:  # noqa: BLE001 - missing/invalid config => sampling off
            rate = 0.0
        _DIVERGENCE_SAMPLE_RATE = max(0.0, min(1.0, rate))
    return _DIVERGENCE_SAMPLE_RATE


def _maybe_capture_divergence_sample(
    *,
    call_id: str,
    job_id: str,
    task_model: str | None,
    system_prompt: str | None,
    user_prompt: str | None,
    task_schema: dict[str, Any] | None,
    result: dict[str, Any],
) -> None:
    """Persist a sample of cheap-model (DEFAULT_MODEL) calls for later independent
    re-derivation on v4-pro. Best-effort: never raises into the primary call path."""
    if task_model != DEFAULT_MODEL or system_prompt is None or user_prompt is None:
        return
    rate = _divergence_sample_rate()
    if rate <= 0.0 or random.random() >= rate:
        return
    try:
        db.execute(
            "INSERT OR IGNORE INTO llm_divergence_samples "
            "(sample_id, call_id, job_id, cheap_model, system_prompt, user_prompt, "
            " task_schema_json, cheap_result_json, captured_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
            (
                f"div_{uuid.uuid4().hex[:16]}",
                call_id,
                job_id,
                task_model,
                system_prompt,
                user_prompt,
                json.dumps(task_schema, ensure_ascii=False) if task_schema is not None else None,
                json.dumps(result, ensure_ascii=False),
                now_iso(),
            ),
        )
        db.conn.commit()
    except Exception:  # noqa: BLE001 - QA capture must never block the result
        pass


def _extract_and_persist_debrief(
    *,
    full: dict[str, Any],
    call_id: str,
    job_pack_id: str,
    job_pack_version: int,
    variant_id: str | None,
    job_id: str,
    case_id: str | None,
    broker_id: str | None,
    firm_size_band: str | None,
    case_product: str | None,
    recipient_tier: str | None,
    signal_source: str | None,
    task_model: str | None = None,
    system_prompt: str | None = None,
    user_prompt: str | None = None,
    task_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract pack_debrief from the envelope, persist it, return only result."""
    debrief = full.get("pack_debrief") or {}
    try:
        _persist_pack_debrief(
            call_id=call_id,
            pack_id=job_pack_id,
            pack_version=job_pack_version,
            variant_id=variant_id,
            job_id=job_id,
            debrief=debrief,
            case_id=case_id,
            broker_id=broker_id,
            firm_size_band=firm_size_band,
            case_product=case_product,
            recipient_tier=recipient_tier,
            signal_source=signal_source,
        )
    except Exception as persist_exc:
        # Debrief persistence failure must not block the primary result.
        # Log it but do not raise — the task output is valid.
        import logging
        logging.getLogger(__name__).warning("pack_debrief persist failed: %s", persist_exc)
    result = full.get("result")
    if not isinstance(result, dict):
        raise SchemaValidationError(
            "pack-governed call returned no 'result' key or result is not an object",
            raw_content=json.dumps(full, ensure_ascii=False),
            category="schema_validation_error",
        )
    _maybe_capture_divergence_sample(
        call_id=call_id,
        job_id=job_id,
        task_model=task_model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        task_schema=task_schema,
        result=result,
    )
    return result


def openrouter_call_batch(items: list[Any], *, job_id: str, **kwargs: Any) -> list[dict[str, Any]]:
    assert_calibration_or_small(job_id, len(items))
    return [openrouter_call(job_id=job_id, user_prompt=json.dumps(item, ensure_ascii=False), **kwargs) for item in items]

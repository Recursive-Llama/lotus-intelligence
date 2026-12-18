#!/usr/bin/env python3
"""Typed, sidecar-only Stage D sufficiency and bounded Stage C return boundary.

This module deliberately stops before buyer judgement.  It validates the evidence
that lets Stage D either judge, honestly decline to judge, or issue one bounded
question back to Stage C.  ``create_stage_c_continuation`` makes an immutable
child from an already frozen parent; ``execute_stage_c_continuation`` can only
record that child's one bounded, non-promoting result.  Neither reopens a
parent in place.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Mapping

from active_board_stage_c import ARTIFACT_VERSION, TERMINAL_STATUSES, _hash, _seal_revision
from active_board_stage_c_readiness import FREEZE_V2_VERSION, READINESS_V2_VERSION


HANDOFF_V2_VERSION = "stage_c_stage_d_handoff.v2"
ASSESSMENT_VERSION = "stage_d_sufficiency_assessment.v1"
RETURN_REQUEST_VERSION = "stage_d_return_request.v1"
CONTINUATION_VERSION = "stage_c_continuation.v1"
CALIBRATION_VERSION = "stage_d_return_calibration.v1"
CONTINUATION_EXECUTION_VERSION = "stage_c_continuation_execution.v1"
CONTINUATION_SOURCE_RECEIPT_VERSION = "stage_c_continuation_source_receipt.v1"
CONTINUATION_COVERAGE_RECEIPT_VERSION = "stage_c_continuation_coverage_receipt.v1"
CONTINUATION_RESULT_RECEIPT_VERSION = "stage_c_continuation_result_receipt.v1"

OUTCOMES = {
    "proceed_to_buyer_judgement", "return_bounded_request", "no_credible_field", "cannot_judge",
}
RESOURCE_KEYS = {"provider_calls", "source_fetches", "documents_or_pages", "human_review_requests"}
CONTINUATION_RESULT_STATES = {"answered", "not_found", "source_blocked", "exhausted", "inconclusive"}
PRESERVATION_ASSERTIONS = {
    "direct_adjacent_distinction_preserved",
    "public_private_distinction_preserved",
    "absence_source_blockage_distinction_preserved",
    "buyer_proximity_distinction_preserved",
    "temporal_posture_distinction_preserved",
    "coverage_distinction_preserved",
    "partnerability_distinction_preserved",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _text(value: Any, label: str) -> str:
    result = str(value or "").strip()
    if not result:
        raise ValueError(f"{label} is required")
    return result


def _sealed_identity(stage_c: Mapping[str, Any]) -> dict[str, Any]:
    if stage_c.get("artifact_version") != ARTIFACT_VERSION:
        raise ValueError("expected active_board_stage_c.v1")
    payload = dict(stage_c)
    snapshot_id, content_hash = payload.pop("snapshot_id", None), payload.pop("content_hash", None)
    expected_hash = _hash(payload, 64)
    expected_snapshot = "ACS-" + _hash([
        stage_c.get("board_id"), stage_c.get("revision"), stage_c.get("created_at"), expected_hash,
    ], 20)
    if content_hash != expected_hash or snapshot_id != expected_snapshot:
        raise ValueError("Stage C snapshot hash or identity mismatch")
    return {"board_id": stage_c.get("board_id"), "stage_c_snapshot_id": snapshot_id,
            "stage_c_content_hash": content_hash, "stage_c_revision": stage_c.get("revision")}


def _canonical_indexes(stage_c: Mapping[str, Any]) -> dict[str, set[str]]:
    state = stage_c.get("investigation_state") or {}
    return {
        "understanding_ids": {str(item.get("understanding_id")) for item in state.get("board_understandings") or [] if item.get("understanding_id")},
        "structure_ids": {str(item.get("structure_id")) for item in state.get("evidence_structures") or [] if item.get("structure_id")},
        "gap_ids": {str(item.get("gap_id")) for item in state.get("material_gaps") or [] if item.get("gap_id")},
        "question_ids": {str(item.get("question_id")) for item in state.get("downstream_questions") or [] if item.get("question_id")}
        | {str(item.get("question_id")) for item in state.get("uncertainties") or [] if item.get("question_id")},
        "buyer_frame_ids": {
            str(item.get("buyer_frame_id"))
            for item in ((stage_c.get("buyer_frame") or {}).get("items") or [])
            if item.get("buyer_frame_id")
        },
    }


def _ids(value: Any, label: str, allowed: set[str]) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    result = [str(item) for item in value]
    if len(result) != len(set(result)) or not set(result) <= allowed:
        raise ValueError(f"{label} contain unsupported canonical citations")
    return sorted(result)


def _citations(stage_c: Mapping[str, Any], value: Any) -> dict[str, list[str]]:
    indexes = _canonical_indexes(stage_c)
    legacy_keys = set(indexes) - {"buyer_frame_ids"}
    citation_keys = frozenset(value) if isinstance(value, Mapping) else frozenset()
    if not isinstance(value, Mapping) or citation_keys not in {
        frozenset(indexes), frozenset(legacy_keys),
    }:
        raise ValueError("canonical citations must name understanding/structure/gap/question lists")
    supplied = dict(value)
    supplied.setdefault("buyer_frame_ids", [])
    result = {key: _ids(supplied.get(key), key, allowed) for key, allowed in indexes.items()}
    if not any(result.values()):
        raise ValueError("assessment requires at least one canonical citation")
    return result


def _assertions(value: Any) -> dict[str, bool]:
    if not isinstance(value, Mapping) or set(value) != PRESERVATION_ASSERTIONS:
        raise ValueError("assessment preservation assertions are incomplete")
    if any(item is not True for item in value.values()):
        raise ValueError("assessment must preserve every epistemic distinction")
    return {key: True for key in sorted(PRESERVATION_ASSERTIONS)}


def _ceiling(value: Any, label: str = "route_resource_ceiling") -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != RESOURCE_KEYS | {"permitted_source_route"}:
        raise ValueError(f"{label} requires one route and all resource dimensions")
    route = _text(value.get("permitted_source_route"), f"{label} permitted_source_route")
    result = {"permitted_source_route": route}
    for key in sorted(RESOURCE_KEYS):
        amount = value.get(key)
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError(f"{label} {key} must be a non-negative integer")
        result[key] = amount
    return result


def _readiness_identity(readiness: Mapping[str, Any], identity: Mapping[str, Any], *, evaluated_identity: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(readiness, Mapping) or readiness.get("contract_version") != READINESS_V2_VERSION:
        raise ValueError("Stage D handoff v2 requires a readiness-v2 evaluation")
    expected_identity = evaluated_identity or identity
    for handoff_key, readiness_key in (("board_id", "board_id"), ("stage_c_snapshot_id", "stage_c_snapshot_id"),
                                       ("stage_c_content_hash", "stage_c_content_hash"), ("stage_c_revision", "stage_c_revision")):
        if readiness.get(readiness_key) != expected_identity.get(handoff_key):
            raise ValueError("readiness-v2 evaluation is stale for frozen Stage C snapshot")
    if not isinstance(readiness.get("stage_d_assessable"), bool) or not isinstance(readiness.get("stage_d_judgement_ready"), bool):
        raise ValueError("readiness-v2 flags must be booleans")
    return {"readiness_contract_version": READINESS_V2_VERSION,
            "readiness_evaluation_hash": _text(readiness.get("evaluation_hash"), "readiness evaluation_hash"),
            "stage_d_assessable": readiness.get("stage_d_assessable") is True,
            "stage_d_judgement_ready": readiness.get("stage_d_judgement_ready") is True}


def _v2_receipt_evaluated_identity(identity: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Require the v2 handoff's readiness sidecar to have a v2 frozen binding."""
    if receipt.get("contract_version") != FREEZE_V2_VERSION:
        raise ValueError("Stage D handoff v2 requires a stage_c_freeze_receipt.v2")
    return {
        "board_id": identity["board_id"],
        "stage_c_snapshot_id": _text(receipt.get("evaluated_snapshot_id"), "v2 freeze evaluated_snapshot_id"),
        "stage_c_content_hash": _text(receipt.get("evaluated_content_hash"), "v2 freeze evaluated_content_hash"),
        "stage_c_revision": int(identity["stage_c_revision"]) - 1,
    }


def _bind_readiness_to_freeze_receipt(receipt: Mapping[str, Any], readiness: Mapping[str, Any]) -> None:
    """Keep v2 readiness as a sidecar, but bind it to the frozen receipt's facts."""
    if receipt.get("readiness_contract_version") != READINESS_V2_VERSION:
        raise ValueError("Stage C freeze receipt v2 has no readiness-v2 identity")
    if receipt.get("readiness_evaluation_hash") != readiness.get("readiness_evaluation_hash"):
        raise ValueError("readiness-v2 evaluation hash does not match frozen receipt")
    for key in ("stage_d_assessable", "stage_d_judgement_ready"):
        if not isinstance(receipt.get(key), bool) or receipt.get(key) != readiness.get(key):
            raise ValueError("readiness-v2 flags do not match frozen receipt")


def build_stage_d_handoff_v2(stage_c: Mapping[str, Any], readiness_v2: Mapping[str, Any], *, created_at: str | None = None) -> dict[str, Any]:
    """Bind a v2 sufficiency boundary to an exact v2 frozen Stage C snapshot."""
    identity = _sealed_identity(stage_c)
    terminal = stage_c.get("terminal_state") or {}
    if terminal.get("status") not in {"ready_for_stage_d", "ready_for_stage_d_assessment"} or not terminal.get("freeze_receipt"):
        raise ValueError("Stage D handoff v2 requires a frozen Stage C assessment snapshot")
    receipt = terminal["freeze_receipt"]
    readiness = _readiness_identity(
        readiness_v2, identity, evaluated_identity=_v2_receipt_evaluated_identity(identity, receipt)
    )
    _bind_readiness_to_freeze_receipt(receipt, readiness)
    # Assessability admits D0 to make the sufficiency decision.  The readiness
    # sidecar must not pre-decide that cognitive operation merely because
    # classified public/private unknowns remain.  A judgement-ready board may
    # additionally support the substantive no-credible-field conclusion.
    allowed = (["proceed_to_buyer_judgement", "return_bounded_request", "no_credible_field", "cannot_judge"]
               if readiness["stage_d_judgement_ready"] else
               (["proceed_to_buyer_judgement", "return_bounded_request", "cannot_judge"]
                if readiness["stage_d_assessable"] else ["cannot_judge"]))
    result = {"contract_version": HANDOFF_V2_VERSION,
              "handoff_id": "SCD2-" + _hash([identity, readiness["readiness_evaluation_hash"]], 16),
              **identity,
              "terminal_status": terminal["status"],
              "freeze_receipt_id": ((stage_c.get("terminal_state") or {}).get("freeze_receipt") or {}).get("receipt_id"),
              "readiness_evaluated_stage_c_snapshot_id": readiness_v2["stage_c_snapshot_id"],
              "readiness_evaluated_stage_c_content_hash": readiness_v2["stage_c_content_hash"],
              **readiness, "allowed_stage_d_outcomes": allowed,
              "formal_buyer_judgement_included": False, "created_at": created_at or _now()}
    return result


def validate_stage_d_handoff_v2(stage_c: Mapping[str, Any], handoff: Mapping[str, Any], readiness_v2: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(handoff, Mapping) or handoff.get("contract_version") != HANDOFF_V2_VERSION:
        raise ValueError("unsupported Stage D handoff v2 contract")
    identity = _sealed_identity(stage_c)
    terminal = stage_c.get("terminal_state") or {}
    if terminal.get("status") not in {"ready_for_stage_d", "ready_for_stage_d_assessment"} or not terminal.get("freeze_receipt"):
        raise ValueError("Stage D handoff v2 requires a frozen Stage C assessment snapshot")
    if any(handoff.get(key) != value for key, value in identity.items()):
        raise ValueError("Stage D handoff v2 does not match exact frozen Stage C identity")
    receipt = terminal["freeze_receipt"]
    readiness = _readiness_identity(
        readiness_v2, identity, evaluated_identity=_v2_receipt_evaluated_identity(identity, receipt)
    )
    _bind_readiness_to_freeze_receipt(receipt, readiness)
    if any(handoff.get(key) != value for key, value in readiness.items()):
        raise ValueError("Stage D handoff v2 readiness identity does not match")
    if handoff.get("readiness_evaluated_stage_c_snapshot_id") != readiness_v2.get("stage_c_snapshot_id") or handoff.get("readiness_evaluated_stage_c_content_hash") != readiness_v2.get("stage_c_content_hash"):
        raise ValueError("Stage D handoff v2 readiness evaluation identity does not match")
    expected = build_stage_d_handoff_v2(stage_c, readiness_v2, created_at=handoff.get("created_at"))
    if dict(handoff) != expected:
        raise ValueError("Stage D handoff v2 is not canonical")
    return copy.deepcopy(expected)


def _return_request(stage_c: Mapping[str, Any], assessment: Mapping[str, Any], request: Mapping[str, Any] | None) -> dict[str, Any] | None:
    outcome = assessment.get("outcome")
    if "return_requests" in assessment or "linked_return_requests" in assessment:
        raise ValueError("an assessment may carry only one return request")
    if outcome != "return_bounded_request":
        if request is not None or assessment.get("return_request") is not None:
            raise ValueError("only return_bounded_request may carry a return request")
        return None
    embedded = assessment.get("return_request")
    if request is not None and embedded is not None and dict(request) != dict(embedded):
        raise ValueError("embedded and linked return request disagree")
    raw = request if request is not None else embedded
    if not isinstance(raw, Mapping) or raw.get("contract_version") != RETURN_REQUEST_VERSION:
        raise ValueError("return_bounded_request requires one stage_d_return_request.v1")
    result = copy.deepcopy(dict(raw))
    _text(result.get("request_id"), "return request_id")
    if result.get("assessment_id") != assessment.get("assessment_id"):
        raise ValueError("return request assessment_id does not bind its assessment")
    result["missing_proposition"] = _text(result.get("missing_proposition"), "return missing_proposition")
    coordinates = result.get("coordinates")
    if not isinstance(coordinates, Mapping) or not coordinates:
        raise ValueError("return coordinates are required")
    # Canonical gap validation already resolves coordinates; an assessment may name any
    # existing row/supplier/buyer-frame combination, not only an extant material gap.
    frozen_rows = {str(item.get("row_id")) for item in ((stage_c.get("field_state") or {}).get("requirement_rows") or [])}
    frozen_suppliers = {int(value) for value in ((stage_c.get("frozen_field") or {}).get("supplier_ids") or [])}
    frames = {str(item.get("buyer_frame_id")) for item in ((stage_c.get("buyer_frame") or {}).get("items") or [])}
    if set(coordinates) - {"row_id", "supplier_id", "buyer_frame_id"} or not any(key in coordinates for key in {"row_id", "supplier_id", "buyer_frame_id"}):
        raise ValueError("return coordinates are not exact board coordinates")
    if "row_id" in coordinates and str(coordinates["row_id"]) not in frozen_rows:
        raise ValueError("return coordinates leave frozen board")
    if "supplier_id" in coordinates and int(coordinates["supplier_id"]) not in frozen_suppliers:
        raise ValueError("return coordinates leave frozen field")
    if "buyer_frame_id" in coordinates and str(coordinates["buyer_frame_id"]) not in frames:
        raise ValueError("return coordinates do not resolve")
    result["coordinates"] = {key: (int(value) if key == "supplier_id" else str(value)) for key, value in coordinates.items()}
    for key in ("why_judgement_material", "minimum_sufficient_answer", "acceptable_evidence", "stop_condition", "prior_source_fingerprint", "prior_premise_fingerprint"):
        result[key] = _text(result.get(key), f"return {key}")
    result["permitted_route"] = _text(result.get("permitted_route"), "return permitted_route")
    result["route_resource_ceiling"] = _ceiling(result.get("route_resource_ceiling"))
    if result["route_resource_ceiling"]["permitted_source_route"] != result["permitted_route"]:
        raise ValueError("return ceiling route does not match permitted route")
    effects = result.get("possible_answer_effects")
    if not isinstance(effects, Mapping) or not effects or not all(str(key).strip() and str(value).strip() for key, value in effects.items()):
        raise ValueError("return possible_answer_effects are required")
    attempts = result.get("prior_attempts")
    if not isinstance(attempts, list) or any(not isinstance(item, Mapping) or not str(item.get("attempt_id") or "").strip() for item in attempts):
        raise ValueError("return prior_attempts must be an explicit list of attempts")
    return result


def validate_stage_d_sufficiency_assessment(stage_c: Mapping[str, Any], handoff: Mapping[str, Any], readiness_v2: Mapping[str, Any], assessment: Mapping[str, Any], *, return_request: Mapping[str, Any] | None = None) -> dict[str, Any]:
    handoff = validate_stage_d_handoff_v2(stage_c, handoff, readiness_v2)
    if not isinstance(assessment, Mapping) or assessment.get("contract_version") != ASSESSMENT_VERSION:
        raise ValueError("unsupported Stage D sufficiency assessment contract")
    result = copy.deepcopy(dict(assessment))
    _text(result.get("assessment_id"), "assessment_id")
    for key in ("board_id", "stage_c_snapshot_id", "stage_c_content_hash", "stage_c_revision"):
        if result.get(key) != handoff.get(key):
            raise ValueError("assessment does not bind exact frozen Stage C handoff")
    if result.get("handoff_id") != handoff.get("handoff_id") or result.get("readiness_evaluation_hash") != handoff.get("readiness_evaluation_hash"):
        raise ValueError("assessment handoff or readiness identity is stale")
    if result.get("readiness_contract_version") not in (None, READINESS_V2_VERSION):
        raise ValueError("assessment readiness contract is not stage_c_stop_readiness.v2")
    result["readiness_contract_version"] = READINESS_V2_VERSION
    outcome = str(result.get("outcome") or "")
    if outcome not in OUTCOMES or outcome not in handoff["allowed_stage_d_outcomes"]:
        raise ValueError("assessment outcome is not allowed by readiness")
    result["canonical_citations"] = _citations(stage_c, result.get("canonical_citations"))
    result["preservation_assertions"] = _assertions(result.get("preservation_assertions"))
    result["rationale"] = _text(result.get("rationale"), "assessment rationale")
    if outcome == "cannot_judge":
        result["evidence_insufficiency"] = _text(
            result.get("evidence_insufficiency"), "cannot_judge evidence_insufficiency"
        )
    elif result.get("evidence_insufficiency") not in (None, ""):
        raise ValueError("only cannot_judge may carry evidence_insufficiency")
    if outcome == "no_credible_field":
        understandings = {str(item.get("understanding_id")): item for item in ((stage_c.get("investigation_state") or {}).get("board_understandings") or [])}
        superseded = {str(item.get("supersedes_understanding_id")) for item in understandings.values()
                      if item.get("supersedes_understanding_id")}
        supported = result.get("supported_field_understanding_ids")
        if not isinstance(supported, list) or not supported or not set(map(str, supported)) <= set(result["canonical_citations"]["understanding_ids"]):
            raise ValueError("no_credible_field requires cited supported field understandings")
        if any(
            str(understandings.get(str(item), {}).get("epistemic_status") or "") not in {"supported", "settled"}
            or str(understandings.get(str(item), {}).get("scope") or "") not in {"comparative_field", "opportunity"}
            or str(item) in superseded
            for item in supported
        ):
            raise ValueError("no_credible_field requires active supported comparative-field or opportunity understandings")
    elif result.get("supported_field_understanding_ids") not in (None, []):
        raise ValueError("only no_credible_field may carry supported field understandings")
    result["return_request"] = _return_request(stage_c, result, return_request)
    return result


def _prior_same_question(stage_c: Mapping[str, Any], request: Mapping[str, Any]) -> bool:
    """A coordinate may return once unless typed new evidence or premise reopens it."""
    target = request["coordinates"]
    state = stage_c.get("investigation_state") or {}
    for item in state.get("stage_d_continuations") or []:
        if item.get("coordinates") == target:
            return True
    return False


def _continuation_receipts(stage_c: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        str(item.get("receipt_id")): item for item in ((stage_c.get("investigation_state") or {}).get("receipts") or [])
        if isinstance(item, Mapping) and item.get("receipt_id")
    }


def _reopen_authorization(stage_c: Mapping[str, Any], request: Mapping[str, Any], value: Mapping[str, Any] | None, *, repeated: bool) -> dict[str, Any]:
    """Require a prior typed receipt, never a free-text novelty assertion."""
    if not value:
        if repeated:
            raise ValueError("repeated return requires typed new-source or changed-premise authorization")
        return {"new_source": None, "changed_premise": None}
    if not isinstance(value, Mapping) or set(value) != {"new_source", "changed_premise"}:
        raise ValueError("reopen authorization must name typed new_source and changed_premise entries")
    receipts = _continuation_receipts(stage_c)
    result: dict[str, Any] = {"new_source": None, "changed_premise": None}
    for key, expected_contract, fingerprint_key, prior_key in (
        ("new_source", CONTINUATION_SOURCE_RECEIPT_VERSION, "source_fingerprint", "prior_source_fingerprint"),
        ("changed_premise", CONTINUATION_COVERAGE_RECEIPT_VERSION, "premise_fingerprint", "prior_premise_fingerprint"),
    ):
        item = value.get(key)
        if item is None:
            continue
        if not isinstance(item, Mapping) or set(item) != {"fingerprint", "receipt_id"}:
            raise ValueError("reopen authorization entry requires fingerprint and typed receipt_id")
        fingerprint = _text(item.get("fingerprint"), f"reopen {key} fingerprint")
        receipt = receipts.get(str(item.get("receipt_id") or ""))
        if receipt is None or receipt.get("contract_version") != expected_contract:
            raise ValueError("reopen authorization does not resolve to its typed receipt")
        receipt_fingerprints = (
            {str(record.get("source_fingerprint")) for record in receipt.get("source_records") or []}
            if expected_contract == CONTINUATION_SOURCE_RECEIPT_VERSION else {str(receipt.get(fingerprint_key) or "")}
        )
        if fingerprint not in receipt_fingerprints:
            raise ValueError("reopen authorization does not resolve to its typed receipt")
        if fingerprint == request[prior_key]:
            raise ValueError("reopen authorization does not establish a changed premise or new source")
        result[key] = {"fingerprint": fingerprint, "receipt_id": str(item["receipt_id"])}
    if repeated and not any(result.values()):
        raise ValueError("repeated return requires typed new-source or changed-premise authorization")
    return result


def create_stage_c_continuation(stage_c: Mapping[str, Any], handoff: Mapping[str, Any], readiness_v2: Mapping[str, Any], assessment: Mapping[str, Any], *, return_request: Mapping[str, Any] | None = None, reopen_authorization: Mapping[str, Any] | None = None, created_at: str | None = None) -> dict[str, Any]:
    """Create the sole permitted child of a frozen Stage C snapshot for one request."""
    assessment = validate_stage_d_sufficiency_assessment(stage_c, handoff, readiness_v2, assessment, return_request=return_request)
    request = assessment["return_request"]
    if request is None:
        raise ValueError("only a valid return_bounded_request can create a Stage C continuation")
    repeated = _prior_same_question(stage_c, request)
    authorization = _reopen_authorization(stage_c, request, reopen_authorization, repeated=repeated)
    identity = _sealed_identity(stage_c)
    child = copy.deepcopy(dict(stage_c))
    child.pop("snapshot_id", None)
    child.pop("content_hash", None)
    timestamp = created_at or _now()
    child["parent_stage_c_snapshot_id"] = stage_c["snapshot_id"]
    child["revision"] = int(stage_c.get("revision") or 0) + 1
    child["created_at"] = timestamp
    child["stage"] = "stage_d_authorised_continuation"
    child["status"] = "investigation_pending"
    child["terminal_state"]["status"] = "investigation_pending"
    child["terminal_state"]["freeze_receipt"] = None
    continuation = {"contract_version": CONTINUATION_VERSION,
                    "continuation_id": "SCC-" + _hash([identity, assessment["assessment_id"], request["request_id"], timestamp], 16),
                    **identity, "handoff_id": handoff["handoff_id"], "assessment_id": assessment["assessment_id"],
                    "parent_stage_c_snapshot_id": stage_c["snapshot_id"], "request_id": request["request_id"], "missing_proposition": request["missing_proposition"],
                    "assessment_canonical_citations": copy.deepcopy(assessment.get("canonical_citations") or {}),
                    "coordinates": copy.deepcopy(request["coordinates"]), "permitted_route": request["permitted_route"],
                    "route_resource_ceiling": copy.deepcopy(request["route_resource_ceiling"]),
                    "prior_source_fingerprint": request["prior_source_fingerprint"], "prior_premise_fingerprint": request["prior_premise_fingerprint"],
                    "reopen_authorization": authorization,
                    "parent_snapshot_preserved": True, "status": "active", "created_at": timestamp}
    child["investigation_state"].setdefault("stage_d_continuations", []).append(copy.deepcopy(continuation))
    child["investigation_state"].setdefault("receipts", []).append({"receipt_id": continuation["continuation_id"], "contract_version": CONTINUATION_VERSION, "status": "authorised", "created_at": timestamp})
    child["investigation_state"].setdefault("trail", []).append({"trail_id": "CTL-" + _hash([continuation["continuation_id"], child["revision"]], 16), "event": "stage_d_authorised_continuation", "finding": "A frozen Stage C snapshot was continued only for the named Stage D return request.", "source_refs": [request["request_id"], assessment["assessment_id"], handoff["handoff_id"], stage_c["snapshot_id"]], "created_at": timestamp})
    return _seal_revision(child)


def _execution_resources(value: Any, ceiling: Mapping[str, Any]) -> tuple[dict[str, int], dict[str, list[dict[str, str]]]]:
    if not isinstance(value, Mapping) or set(value) != {"actual_resources", "resource_events"}:
        raise ValueError("continuation execution requires actual_resources and resource_events")
    actual = value.get("actual_resources")
    if not isinstance(actual, Mapping) or set(actual) != RESOURCE_KEYS:
        raise ValueError("continuation actual_resources must name every resource dimension")
    normalized_actual: dict[str, int] = {}
    for key in RESOURCE_KEYS:
        amount = actual.get(key)
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0 or amount > ceiling[key]:
            raise ValueError("continuation execution cannot escalate the authorised resource ceiling")
        normalized_actual[key] = amount
    events = value.get("resource_events")
    if not isinstance(events, Mapping) or set(events) != RESOURCE_KEYS:
        raise ValueError("continuation resource_events must record every resource dimension")
    schemas = {
        "provider_calls": {"provider", "operation", "outcome"},
        "source_fetches": {"source_ref", "outcome"},
        "documents_or_pages": {"document_or_page_ref", "outcome"},
        "human_review_requests": {"review_ref", "outcome"},
    }
    normalized_events: dict[str, list[dict[str, str]]] = {}
    for key, fields in schemas.items():
        raw = events.get(key)
        if not isinstance(raw, list) or len(raw) != normalized_actual[key]:
            raise ValueError("continuation resource event count does not match actual resources")
        normalized: list[dict[str, str]] = []
        for event in raw:
            if not isinstance(event, Mapping) or set(event) != fields:
                raise ValueError("continuation resource event shape is invalid")
            normalized.append({field: _text(event.get(field), f"continuation {key} {field}") for field in sorted(fields)})
        normalized_events[key] = normalized
    return normalized_actual, normalized_events


def execute_stage_c_continuation(stage_c: Mapping[str, Any], execution: Mapping[str, Any], *, created_at: str | None = None) -> dict[str, Any]:
    """Record one bounded return result without promoting it into canonical board state."""
    identity = _sealed_identity(stage_c)
    if not isinstance(execution, Mapping) or set(execution) != {
        "contract_version", "continuation_id", "parent_stage_c_snapshot_id", "handoff_id", "assessment_id", "request_id",
        "coordinates", "permitted_route", "resources", "source_records", "coverage", "result",
    } or execution.get("contract_version") != CONTINUATION_EXECUTION_VERSION:
        raise ValueError("invalid Stage C continuation execution contract")
    continuations = (stage_c.get("investigation_state") or {}).get("stage_d_continuations") or []
    continuation = next((item for item in continuations if str(item.get("continuation_id")) == str(execution.get("continuation_id"))), None)
    if continuation is None or continuation.get("status") == "closed":
        raise ValueError("continuation is not active or has already been closed")
    for key in ("parent_stage_c_snapshot_id", "handoff_id", "assessment_id", "request_id", "coordinates", "permitted_route"):
        if execution.get(key) != continuation.get(key):
            raise ValueError("continuation execution leaves its authorised identity, coordinates, or route")
    actual, events = _execution_resources(execution.get("resources"), continuation["route_resource_ceiling"])
    source_records = execution.get("source_records")
    if not isinstance(source_records, list) or len(source_records) > actual["source_fetches"] + actual["documents_or_pages"]:
        raise ValueError("continuation source records exceed recorded source work")
    fetched_refs = {item["source_ref"] for item in events["source_fetches"]} | {item["document_or_page_ref"] for item in events["documents_or_pages"]}
    normalized_sources: list[dict[str, str]] = []
    for source in source_records:
        if not isinstance(source, Mapping) or set(source) != {"source_ref", "source_fingerprint", "disposition"}:
            raise ValueError("continuation source record shape is invalid")
        normalized = {key: _text(source.get(key), f"continuation source {key}") for key in ("source_ref", "source_fingerprint", "disposition")}
        if normalized["source_ref"] not in fetched_refs:
            raise ValueError("continuation source record has no recorded fetch or document")
        normalized_sources.append(normalized)
    coverage = execution.get("coverage")
    if not isinstance(coverage, Mapping) or set(coverage) != {"premise_fingerprint", "coverage_state", "detail"}:
        raise ValueError("continuation coverage record shape is invalid")
    normalized_coverage = {key: _text(coverage.get(key), f"continuation coverage {key}") for key in coverage}
    result = execution.get("result")
    if not isinstance(result, Mapping) or set(result) != {"state", "summary"} or result.get("state") not in CONTINUATION_RESULT_STATES:
        raise ValueError("continuation result must be one typed, non-promoting result state")
    normalized_result = {"state": result["state"], "summary": _text(result.get("summary"), "continuation result summary")}
    timestamp = created_at or _now()
    child = copy.deepcopy(dict(stage_c))
    child.pop("snapshot_id", None)
    child.pop("content_hash", None)
    child["parent_stage_c_snapshot_id"] = stage_c["snapshot_id"]
    child["revision"] = int(stage_c.get("revision") or 0) + 1
    child["created_at"] = timestamp
    child["stage"] = "stage_d_continuation_result_recorded"
    source_receipt = {
        "receipt_id": "SCCS-" + _hash([continuation["continuation_id"], normalized_sources, events], 16),
        "contract_version": CONTINUATION_SOURCE_RECEIPT_VERSION, "continuation_id": continuation["continuation_id"],
        "permitted_route": continuation["permitted_route"], "actual_resources": actual,
        "resource_events": events, "source_records": normalized_sources, "created_at": timestamp,
    }
    coverage_receipt = {
        "receipt_id": "SCCC-" + _hash([continuation["continuation_id"], normalized_coverage, source_receipt["receipt_id"]], 16),
        "contract_version": CONTINUATION_COVERAGE_RECEIPT_VERSION, "continuation_id": continuation["continuation_id"],
        **normalized_coverage, "source_receipt_id": source_receipt["receipt_id"], "created_at": timestamp,
    }
    result_receipt = {
        "receipt_id": "SCCR-" + _hash([continuation["continuation_id"], normalized_result, source_receipt["receipt_id"], coverage_receipt["receipt_id"]], 16),
        "contract_version": CONTINUATION_RESULT_RECEIPT_VERSION, "continuation_id": continuation["continuation_id"],
        **normalized_result, "source_receipt_id": source_receipt["receipt_id"], "coverage_receipt_id": coverage_receipt["receipt_id"], "created_at": timestamp,
    }
    for item in child["investigation_state"]["stage_d_continuations"]:
        if item.get("continuation_id") == continuation["continuation_id"]:
            item["status"] = "closed"
            item["closed_by_result_receipt_id"] = result_receipt["receipt_id"]
    child["investigation_state"].setdefault("receipts", []).extend([source_receipt, coverage_receipt, result_receipt])
    child["investigation_state"].setdefault("trail", []).append({
        "trail_id": "CTL-" + _hash([continuation["continuation_id"], result_receipt["receipt_id"], child["revision"]], 16),
        "event": "stage_d_continuation_result_recorded",
        "finding": "Recorded the sole bounded return result without promoting evidence, conclusions, or board state.",
        "source_refs": [continuation["continuation_id"], source_receipt["receipt_id"], coverage_receipt["receipt_id"], result_receipt["receipt_id"]],
        "created_at": timestamp,
    })
    return _seal_revision(child)


def build_stage_d_return_calibration(stage_c: Mapping[str, Any], assessment: Mapping[str, Any], request: Mapping[str, Any], *, actual_resources: Mapping[str, Any], evidence_outcome: str, later_buyer_judgement_changed: bool | None = None) -> dict[str, Any]:
    """Build a non-self-referential sidecar; no later judgement is invented."""
    request = _return_request(stage_c, assessment, request)
    if request is None:
        raise ValueError("return calibration requires a bounded return request")
    actual = _ceiling({"permitted_source_route": request["permitted_route"], **dict(actual_resources)}, "actual_resources")
    ceiling = request["route_resource_ceiling"]
    if actual["permitted_source_route"] != ceiling["permitted_source_route"] or any(actual[key] > ceiling[key] for key in RESOURCE_KEYS):
        raise ValueError("return calibration cannot escalate the authorised resource ceiling")
    if evidence_outcome not in {"answered", "not_found", "source_blocked", "exhausted", "inconclusive"}:
        raise ValueError("invalid return calibration evidence outcome")
    if later_buyer_judgement_changed is not None and not isinstance(later_buyer_judgement_changed, bool):
        raise ValueError("later_buyer_judgement_changed must be bool or null")
    identity = _sealed_identity(stage_c)
    result = {"contract_version": CALIBRATION_VERSION,
              "calibration_id": "SDRC-" + _hash([identity, assessment["assessment_id"], request["request_id"], actual, evidence_outcome], 16),
              **identity, "assessment_id": assessment["assessment_id"], "request_id": request["request_id"],
              "stage_c_readiness_belief": {"readiness_evaluation_hash": assessment["readiness_evaluation_hash"]},
              "stage_d_missing_fact": request["missing_proposition"], "planned_resources": copy.deepcopy(ceiling),
              "actual_resources": actual, "evidence_outcome": evidence_outcome,
              "later_buyer_judgement_changed": later_buyer_judgement_changed}
    return result


def validate_stage_d_return_calibration(stage_c: Mapping[str, Any], assessment: Mapping[str, Any], request: Mapping[str, Any], calibration: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(calibration, Mapping) or calibration.get("contract_version") != CALIBRATION_VERSION:
        raise ValueError("invalid Stage D return calibration contract")
    expected = build_stage_d_return_calibration(stage_c, assessment, request,
        actual_resources=(calibration.get("actual_resources") or {}), evidence_outcome=calibration.get("evidence_outcome"),
        later_buyer_judgement_changed=calibration.get("later_buyer_judgement_changed"))
    if dict(calibration) != expected:
        raise ValueError("return calibration is not input-derived")
    return copy.deepcopy(expected)

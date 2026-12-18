"""Versioned, deterministic Stage C material-gap and downstream-question contracts.

These contracts are deliberately separate from the v1 intelligence schemas.  They
describe what remains unknown and the bounded route for resolving it; they neither
select a supplier nor treat a private answer as evidence already held by the board.
"""

from __future__ import annotations

import copy
from typing import Any, Mapping, Sequence


MATERIAL_GAP_VERSION = "stage_c_material_gap.v1"
DOWNSTREAM_QUESTION_VERSION = "stage_c_downstream_question.v1"

EVIDENCE_STATES = {
    "publicly_supported", "publicly_contradicted", "conflicting", "not_established",
    "source_coverage_incomplete", "not_applicable",
}
INVESTIGATION_POSTURES = {
    "viable_public_route", "authoritative_register_required", "bounded_public_research_exhausted",
    "bidder_confirmation_required", "probably_private", "premature_until_prior_gate",
    "remediable_before_submission", "partnerable_or_consortium_route",
    "still_decision_critical", "no_longer_material",
}
GAP_STATUSES = {"open", "resolved", "exhausted", "blocked", "no_longer_material"}
MATERIALITIES = {"critical", "mandatory", "strategic", "useful"}
PRIVATE_POSTURES = {"bidder_confirmation_required", "probably_private"}


def _nonempty_text(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} is required")
    return text


def _nonempty_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError(f"{label} must be a non-empty object")
    return copy.deepcopy(dict(value))


def _canonical_coordinates(stage_c: Mapping[str, Any], value: Any) -> dict[str, Any]:
    coordinates = _nonempty_mapping(value, "canonical coordinates")
    allowed = {"row_id", "supplier_id", "buyer_frame_id"}
    if set(coordinates) - allowed:
        raise ValueError("canonical coordinates contain unsupported fields")
    if not coordinates:
        raise ValueError("canonical coordinates are required")
    row_ids = {
        str(row.get("row_id")) for row in ((stage_c.get("field_state") or {}).get("requirement_rows") or [])
        if row.get("row_id")
    }
    supplier_ids = {
        int(value) for value in ((stage_c.get("frozen_field") or {}).get("supplier_ids") or [])
    }
    buyer_frame_ids = {
        str(item.get("buyer_frame_id")) for item in ((stage_c.get("buyer_frame") or {}).get("items") or [])
        if item.get("buyer_frame_id")
    }
    if "row_id" in coordinates and str(coordinates["row_id"]) not in row_ids:
        raise ValueError("gap coordinate row_id does not resolve in frozen board")
    if "supplier_id" in coordinates:
        try:
            supplier_id = int(coordinates["supplier_id"])
        except (TypeError, ValueError):
            raise ValueError("gap coordinate supplier_id does not resolve in frozen field") from None
        if supplier_id not in supplier_ids:
            raise ValueError("gap coordinate supplier_id does not resolve in frozen field")
        coordinates["supplier_id"] = supplier_id
    if "buyer_frame_id" in coordinates and str(coordinates["buyer_frame_id"]) not in buyer_frame_ids:
        raise ValueError("gap coordinate buyer_frame_id does not resolve")
    if not any(key in coordinates for key in allowed):
        raise ValueError("canonical coordinates require a board coordinate")
    return coordinates


def _validate_effects(value: Any) -> dict[str, Any]:
    effects = _nonempty_mapping(value, "possible_answer_effects")
    if not all(str(key).strip() and _nonempty_text(item, "possible answer effect") for key, item in effects.items()):
        raise ValueError("possible_answer_effects must contain non-empty effects")
    return effects


def _validate_receipts(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or not value:
        raise ValueError("route receipts are required")
    receipts = []
    for receipt in value:
        if not isinstance(receipt, Mapping):
            raise ValueError("route receipt must be an object")
        normalized = copy.deepcopy(dict(receipt))
        _nonempty_text(normalized.get("receipt_id"), "route receipt_id")
        _nonempty_text(normalized.get("route"), "route receipt route")
        _nonempty_text(normalized.get("outcome"), "route receipt outcome")
        receipts.append(normalized)
    return receipts


def _validate_reopen_rule(value: Any) -> dict[str, Any]:
    rule = _nonempty_mapping(value, "reopen_rule")
    if rule.get("requires_new_source_or_changed_premise") is not True:
        raise ValueError("reopen_rule requires_new_source_or_changed_premise must be true")
    _nonempty_text(rule.get("condition"), "reopen_rule condition")
    return rule


def _validate_route_resource_ceiling(value: Any) -> dict[str, Any]:
    ceiling = _nonempty_mapping(value, "route_resource_ceiling")
    required = {"permitted_source_routes", "provider_calls", "source_fetches", "documents_or_pages", "human_review_requests"}
    missing = required - set(ceiling)
    if missing:
        raise ValueError("route_resource_ceiling missing: " + ", ".join(sorted(missing)))
    routes = ceiling["permitted_source_routes"]
    if not isinstance(routes, list) or not routes or not all(str(route).strip() for route in routes):
        raise ValueError("route_resource_ceiling permitted_source_routes is required")
    for key in required - {"permitted_source_routes"}:
        if isinstance(ceiling[key], bool) or not isinstance(ceiling[key], int) or ceiling[key] < 0:
            raise ValueError(f"route_resource_ceiling {key} must be a non-negative integer")
    return ceiling


def _base_contract(stage_c: Mapping[str, Any], item: Mapping[str, Any], *, version: str, id_key: str) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise ValueError("contract item must be an object")
    normalized = copy.deepcopy(dict(item))
    if normalized.get("contract_version") != version:
        raise ValueError(f"unsupported {id_key} contract")
    _nonempty_text(normalized.get(id_key), id_key)
    normalized["coordinates"] = _canonical_coordinates(stage_c, normalized.get("coordinates"))
    normalized["acceptable_proof"] = _nonempty_mapping(normalized.get("acceptable_proof"), "acceptable_proof")
    normalized["minimum_sufficient_answer"] = _nonempty_text(
        normalized.get("minimum_sufficient_answer"), "minimum_sufficient_answer"
    )
    materiality = str(normalized.get("materiality") or "")
    if materiality not in MATERIALITIES:
        raise ValueError("invalid materiality")
    normalized["possible_answer_effects"] = _validate_effects(normalized.get("possible_answer_effects"))
    normalized["source_premise_fingerprint"] = _nonempty_text(
        normalized.get("source_premise_fingerprint"), "source_premise_fingerprint"
    )
    normalized["route_receipts"] = _validate_receipts(normalized.get("route_receipts"))
    normalized["reopen_rule"] = _validate_reopen_rule(normalized.get("reopen_rule"))
    normalized["route_resource_ceiling"] = _validate_route_resource_ceiling(
        normalized.get("route_resource_ceiling")
    )
    return normalized


def validate_material_gap(stage_c: Mapping[str, Any], gap: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one material gap against the exact frozen Stage C board."""
    normalized = _base_contract(stage_c, gap, version=MATERIAL_GAP_VERSION, id_key="gap_id")
    if str(normalized.get("evidence_state") or "") not in EVIDENCE_STATES:
        raise ValueError("invalid evidence_state")
    if str(normalized.get("investigation_posture") or "") not in INVESTIGATION_POSTURES:
        raise ValueError("invalid investigation_posture")
    if str(normalized.get("status") or "") not in GAP_STATUSES:
        raise ValueError("invalid material gap status")
    normalized["why_material"] = _nonempty_text(normalized.get("why_material"), "why_material")
    return normalized


def validate_material_gaps(stage_c: Mapping[str, Any], gaps: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(gaps, Sequence) or isinstance(gaps, (str, bytes)):
        raise ValueError("material_gaps must be a list")
    normalized = [validate_material_gap(stage_c, gap) for gap in gaps]
    ids = [gap["gap_id"] for gap in normalized]
    if len(ids) != len(set(ids)):
        raise ValueError("material gap IDs must be unique")
    return normalized


def validate_downstream_question(
    stage_c: Mapping[str, Any], question: Mapping[str, Any], *, known_gaps: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate a private, supplier-addressable, Lotus-selection-neutral question."""
    normalized = _base_contract(stage_c, question, version=DOWNSTREAM_QUESTION_VERSION, id_key="question_id")
    gap_id = _nonempty_text(normalized.get("gap_id"), "gap_id")
    gap = known_gaps.get(gap_id)
    if gap is None:
        raise ValueError("downstream question gap_id does not resolve")
    if normalized["coordinates"] != gap["coordinates"]:
        raise ValueError("downstream question coordinates do not match its gap")
    normalized["question"] = _nonempty_text(normalized.get("question"), "downstream question")
    normalized["why_it_matters"] = _nonempty_text(normalized.get("why_it_matters"), "why_it_matters")
    if "opportunity_neutral" in normalized:
        raise ValueError("downstream question opportunity_neutral is not a supported field")
    if normalized.get("lotus_target_selection_neutral") is not True:
        raise ValueError("downstream question lotus_target_selection_neutral must be true")
    if normalized["materiality"] != gap["materiality"]:
        raise ValueError("downstream question materiality does not match its gap")
    held = normalized.get("public_evidence_held")
    if not isinstance(held, list):
        raise ValueError("public_evidence_held must be a list")
    if not isinstance(normalized.get("remediable"), bool) or not isinstance(normalized.get("partnerable"), bool):
        raise ValueError("downstream question requires remediable and partnerable booleans")
    normalized["confidentiality_expectation"] = _nonempty_text(
        normalized.get("confidentiality_expectation"), "confidentiality_expectation"
    )
    if normalized.get("outreach_target_selection_prohibited") is not True:
        raise ValueError("outreach_target_selection_prohibited must be true")
    return normalized


def validate_downstream_questions(
    stage_c: Mapping[str, Any], questions: Sequence[Mapping[str, Any]], *, gaps: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if not isinstance(questions, Sequence) or isinstance(questions, (str, bytes)):
        raise ValueError("downstream_questions must be a list")
    known_gaps = {str(gap.get("gap_id")): gap for gap in validate_material_gaps(stage_c, gaps)}
    normalized = [validate_downstream_question(stage_c, item, known_gaps=known_gaps) for item in questions]
    ids = [item["question_id"] for item in normalized]
    if len(ids) != len(set(ids)):
        raise ValueError("downstream question IDs must be unique")
    return normalized

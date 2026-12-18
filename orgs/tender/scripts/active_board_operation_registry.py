#!/usr/bin/env python3
"""Typed cognitive-operation registry for the active-board v2 reasoning path.

The registry admits work; it does not select work, compile context, call a model or
accept a state transition.  Every reasoning worker receives an immutable authority
envelope produced here rather than inventing its own stage permissions.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
from typing import Any, Mapping, Sequence


OPERATION_REQUEST_VERSION = "cognitive_operation_request.v1"
AUTHORITY_ENVELOPE_VERSION = "stage_authority_envelope.v1"
OPERATION_ADMISSION_VERSION = "cognitive_operation_admission.v1"


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _hash(value: Any, length: int = 20) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()[:length]


def _text(value: Any, label: str) -> str:
    result = str(value or "").strip()
    if not result:
        raise ValueError(f"{label} is required")
    return result


_SHARED_PROTECTED = (
    "authority_boundary",
    "canonical_identity",
    "material_contrary_evidence",
    "provenance_limitations",
    "coverage_limitations",
    "temporal_posture",
    "direct_adjacent_historical_distinction",
    "public_private_distinction",
    "material_dependencies",
)


OPERATION_REGISTRY: dict[str, dict[str, Any]] = {
    "stage_c_local_synthesis": {
        "stage": "stage_c",
        "required_artifact_types": ("active_board_stage_c.v1",),
        "output_contract": "stage_c_board_understanding.v1",
        "allowed_conclusions": (
            "observed_pattern",
            "reasoned_hypothesis",
            "provisionally_supported_understanding",
            "material_uncertainty",
            "next_research_question",
        ),
        "forbidden_conclusions": (
            "requirement_satisfied",
            "supplier_viability_transition",
            "buyer_preference",
            "supplier_ranking",
            "lotus_target_selection",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "supplier_identity_boundary",
            "active_requirement",
            "prior_understanding",
        ),
    },
    "stage_c_comparative_synthesis": {
        "stage": "stage_c",
        "required_artifact_types": ("active_board_stage_c.v1",),
        "output_contract": "stage_c_board_understanding.v1",
        "allowed_conclusions": (
            "coverage_qualified_field_pattern",
            "comparative_uncertainty",
            "comparative_research_question",
        ),
        "forbidden_conclusions": (
            "requirement_satisfied",
            "supplier_viability_transition",
            "buyer_preference",
            "supplier_ranking",
            "lotus_target_selection",
            "settled_edge",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "comparative_coverage",
            "complete_frozen_field",
            "active_local_understandings",
        ),
    },
    "stage_d_sufficiency": {
        "stage": "stage_d0",
        "required_artifact_types": (
            "active_board_stage_c.v1",
            "stage_c_stage_d_handoff.v2",
            "stage_c_stop_readiness.v2",
        ),
        "output_contract": "stage_d_sufficiency_assessment.v1",
        "allowed_conclusions": (
            "proceed_to_buyer_judgement",
            "return_bounded_request",
            "cannot_judge",
            "no_credible_field",
        ),
        "forbidden_conclusions": (
            "buyer_preference",
            "supplier_ranking",
            "lotus_target_selection",
            "pursuit_strategy",
            "card_prose",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "classified_material_gaps",
            "source_route_status",
            "field_stability",
        ),
    },
    "stage_d_sufficiency_thesis": {
        "stage": "stage_d0",
        "required_artifact_types": (
            "stage_c_thesis_stage_d_input.v1",
        ),
        "output_contract": "stage_d_sufficiency_assessment_thesis.v1",
        "allowed_conclusions": (
            "proceed_to_buyer_judgement",
            "return_bounded_request",
            "cannot_judge",
            "no_credible_field",
        ),
        "forbidden_conclusions": (
            "buyer_preference",
            "supplier_ranking",
            "lotus_target_selection",
            "pursuit_strategy",
            "card_prose",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "classified_material_gaps",
            "source_route_status",
            "field_stability",
        ),
    },
    "buyer_winning_bar": {
        "stage": "stage_d1",
        "required_artifact_types": (
            "active_board_stage_c.v1",
            "stage_d_sufficiency_assessment.v1",
        ),
        "required_parent_outcomes": {"stage_d_sufficiency_assessment.v1": ("proceed_to_buyer_judgement",)},
        "output_contract": "stage_d_buyer_winning_bar.v1",
        "allowed_conclusions": (
            "explicit_buyer_condition",
            "inferred_buyer_priority",
            "unknown_evaluation_factor",
            "evidence_expectation",
        ),
        "forbidden_conclusions": (
            "supplier_capability_verdict",
            "buyer_preference",
            "lotus_target_selection",
            "pursuit_strategy",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + ("buyer_frame", "requirement_satisfaction_routes"),
    },
    "buyer_winning_bar_thesis": {
        "stage": "stage_d1",
        "required_artifact_types": (
            "stage_c_thesis_stage_d_input.v2",
            "stage_d_sufficiency_assessment_thesis.v1",
        ),
        "required_parent_outcomes": {
            "stage_d_sufficiency_assessment_thesis.v1": ("proceed_to_buyer_judgement",),
        },
        "output_contract": "buyer_winning_bar_thesis.v1",
        "allowed_conclusions": (
            "explicit_buyer_condition",
            "inferred_buyer_priority",
            "unknown_evaluation_factor",
            "evidence_expectation",
        ),
        "forbidden_conclusions": (
            "supplier_capability_verdict",
            "buyer_preference",
            "lotus_target_selection",
            "pursuit_strategy",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + ("buyer_frame", "requirement_satisfaction_routes"),
    },
    "stage_d_condition_accounts_thesis": {
        "stage": "stage_d3",
        "required_artifact_types": (
            "stage_c_thesis_stage_d_input.v2",
            "buyer_winning_bar_thesis.v1",
        ),
        "output_contract": "condition_account_set_thesis.v1",
        "allowed_conclusions": (
            "condition_met",
            "condition_unmet",
            "condition_unknown",
            "condition_contested",
        ),
        "forbidden_conclusions": (
            "field_ranking",
            "buyer_preference",
            "lotus_target_selection",
            "pursuit_strategy",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "published_floor_conditions", "supplier_thesis_networks", "proof_obligations",
        ),
    },
    "stage_d_neutral_field_picture_thesis": {
        "stage": "stage_d4",
        "required_artifact_types": (
            "stage_c_thesis_stage_d_input.v2",
            "buyer_winning_bar_thesis.v1",
            "condition_account_set_thesis.v1",
        ),
        "output_contract": "neutral_field_picture_thesis.v1",
        "allowed_conclusions": (
            "neutral_field_matrix",
            "buyer_pov_viable_rank",
            "coverage_qualified_apparent_difference",
            "field_wide_proof_obligation",
        ),
        "forbidden_conclusions": (
            "lotus_target_selection",
            "pursuit_strategy",
            "commercial_engagement_state",
            "deterministic_supplier_score",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "complete_frozen_field", "sealed_two_state_floor", "condition_accounts",
            "severable_enrichment_receipts", "proof_obligations",
        ),
    },
    "local_buyer_judgement": {
        "stage": "stage_d1",
        "required_artifact_types": (
            "active_board_stage_c.v1",
            "stage_d_buyer_winning_bar.v1",
        ),
        "output_contract": "stage_d_local_supplier_judgement.v1",
        "allowed_conclusions": (
            "credibly_capable",
            "plausibly_capable_materially_unresolved",
            "unsupported_on_held_evidence",
            "contradicted_on_defined_requirement",
            "buyer_side_strength",
            "buyer_side_weakness",
            "reversal_condition",
        ),
        "forbidden_conclusions": (
            "field_ranking",
            "buyer_preference",
            "lotus_target_selection",
            "pursuit_strategy",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "supplier_identity_boundary",
            "requirement_proof_threshold",
            "private_confirmation_condition",
        ),
    },
    "comparative_buyer_judgement": {
        "stage": "stage_d1",
        "required_artifact_types": (
            "active_board_stage_c.v1",
            "stage_d_buyer_winning_bar.v1",
            "stage_d_local_supplier_judgement.v1",
        ),
        "output_contract": "stage_d_comparative_judgement.v1",
        "allowed_conclusions": (
            "leading_supplier",
            "leading_group",
            "insufficient_differentiation",
            "no_credible_field",
            "comparative_strength",
            "comparative_weakness",
            "comparative_edge",
            "reversal_condition",
        ),
        "forbidden_conclusions": (
            "lotus_target_selection",
            "icp_preference",
            "contactability_preference",
            "pursuit_strategy",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "comparative_coverage",
            "all_accepted_local_judgements",
            "field_identity_boundary",
        ),
    },
    "neutral_verdict_validation": {
        "stage": "stage_d1",
        "required_artifact_types": (
            "stage_d_buyer_winning_bar.v1",
            "stage_d_local_supplier_judgement.v1",
            "stage_d_comparative_judgement.v1",
        ),
        "output_contract": "stage_d_neutral_verdict.v1",
        "allowed_conclusions": ("accept_neutral_verdict", "reject_neutral_verdict"),
        "forbidden_conclusions": (
            "new_research",
            "lotus_target_selection",
            "pursuit_strategy",
            "card_prose",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + ("complete_verdict_dependency_ledger",),
    },
    "commercial_selection": {
        "stage": "seat2",
        "required_artifact_types": (
            "stage_d_neutral_verdict.v1",
            "lotus_commercial_state.v1",
        ),
        "output_contract": "seat2_commercial_selection.v1",
        "allowed_conclusions": ("selected_supplier", "no_suitable_supplier", "selection_blocked"),
        "forbidden_conclusions": (
            "rewrite_neutral_buyer_verdict",
            "new_supplier_capability_verdict",
            "pursuit_strategy",
            "card_prose",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "neutral_buyer_preference",
            "cap_one",
            "engagement_exclusivity",
            "contactability",
        ),
    },
    "pursuit_planning": {
        "stage": "pursuit_planner",
        "required_artifact_types": (
            "active_board_stage_c.v1",
            "stage_d_buyer_winning_bar.v1",
            "stage_d_local_supplier_judgement.v1",
            "stage_d_neutral_verdict.v1",
            "seat2_commercial_selection.v1",
        ),
        "required_parent_outcomes": {"seat2_commercial_selection.v1": ("selected_supplier",)},
        "output_contract": "pursuit_case.v1",
        "allowed_conclusions": (
            "primary_pursuit_thesis",
            "backup_pursuit_thesis",
            "win_theme",
            "proof_question",
            "mitigation_route",
            "do_not_pursue_condition",
        ),
        "forbidden_conclusions": (
            "change_selected_supplier",
            "rewrite_neutral_buyer_verdict",
            "new_supplier_capability_verdict",
            "card_prose",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "selected_supplier_identity",
            "neutral_verdict",
            "selection_rationale",
        ),
    },
    "pursuit_case_validation": {
        "stage": "pursuit_planner",
        "required_artifact_types": (
            "stage_d_neutral_verdict.v1",
            "seat2_commercial_selection.v1",
            "pursuit_case.v1",
        ),
        "output_contract": "pursuit_case_validation.v1",
        "allowed_conclusions": ("accept_pursuit_case", "reject_pursuit_case"),
        "forbidden_conclusions": ("new_strategy", "change_selected_supplier", "card_prose"),
        "protected_context_kinds": _SHARED_PROTECTED + ("sanctioned_claim_limits",),
    },
    "card_writing": {
        "stage": "writer",
        "required_artifact_types": ("pursuit_case.v1", "writer_view.v1"),
        "output_contract": "card_draft.v1",
        "allowed_conclusions": ("render_sanctioned_pursuit_case",),
        "forbidden_conclusions": (
            "new_buyer_judgement",
            "new_commercial_selection",
            "new_pursuit_thesis",
            "new_evidence",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "required_qualifiers",
            "citation_ledger",
            "content_floor",
        ),
    },
    "hook_writing": {
        "stage": "writer",
        "required_artifact_types": ("pursuit_case.v1", "hook_view.v1"),
        "output_contract": "hook_draft.v1",
        "allowed_conclusions": ("render_sanctioned_hook",),
        "forbidden_conclusions": (
            "card_summary",
            "new_buyer_judgement",
            "new_commercial_selection",
            "new_pursuit_thesis",
            "new_evidence",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "required_qualifiers",
            "shared_pursuit_case",
            "honest_catch",
        ),
    },
    "card_hook_criticism": {
        "stage": "critic",
        "required_artifact_types": (
            "pursuit_case.v1", "writer_view.v1", "hook_view.v1",
            "card_draft.v1", "hook_draft.v1",
        ),
        "output_contract": "card_hook_critic_report.v1",
        "allowed_conclusions": ("faithful", "needs_repair", "reject_pair"),
        "forbidden_conclusions": ("new_strategy", "new_evidence", "rewrite_upstream_artifact"),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "sanctioned_writer_contract", "sibling_output_distinction",
        ),
    },
    "card_criticism": {
        "stage": "critic",
        "required_artifact_types": ("pursuit_case.v1", "writer_view.v1", "card_draft.v1"),
        "output_contract": "card_critic_report.v1",
        "allowed_conclusions": ("faithful", "needs_repair", "reject_card"),
        "forbidden_conclusions": ("new_strategy", "new_evidence", "rewrite_upstream_artifact"),
        "protected_context_kinds": _SHARED_PROTECTED + ("sanctioned_writer_contract",),
    },
    "targeted_repair": {
        "stage": "runtime",
        "required_artifact_types": ("writer_view.v1", "card_draft.v1", "card_critic_report.v1"),
        "required_parent_outcomes": {"card_critic_report.v1": ("needs_repair",)},
        "output_contract": "card_repair_receipt.v1",
        "allowed_conclusions": ("bounded_correction", "repair_failed"),
        "forbidden_conclusions": (
            "full_regeneration",
            "new_strategy",
            "new_evidence",
            "rewrite_upstream_artifact",
        ),
        "protected_context_kinds": _SHARED_PROTECTED + (
            "immutable_unflagged_text",
            "failed_spans",
            "permitted_correction",
        ),
    },
}


# The registry declaration and the producer constant deliberately remain
# independent. Tests enumerate every thesis operation through this mapping, so
# adding a thesis registry row without declaring its emitting artifact fails
# closed rather than silently bypassing the string-pair check.
_THESIS_OPERATION_EMITTERS = {
    "stage_d_sufficiency_thesis": (
        "active_board_stage_d_thesis_winning_bar", "THESIS_D0_ASSESSMENT_VERSION",
    ),
    "buyer_winning_bar_thesis": (
        "active_board_stage_d_thesis_winning_bar", "THESIS_WINNING_BAR_VERSION",
    ),
    "stage_d_condition_accounts_thesis": (
        "active_board_stage_d_thesis_accounts", "CONDITION_ACCOUNT_SET_VERSION",
    ),
    "stage_d_neutral_field_picture_thesis": (
        "active_board_stage_d_thesis_comparative", "NEUTRAL_FIELD_PICTURE_VERSION",
    ),
}


def thesis_operation_emitted_contract_versions() -> dict[str, str]:
    """Return producer-declared artifact versions for every thesis operation."""
    thesis_operations = sorted(name for name in OPERATION_REGISTRY if name.endswith("_thesis"))
    if set(thesis_operations) != set(_THESIS_OPERATION_EMITTERS):
        missing = sorted(set(thesis_operations) - set(_THESIS_OPERATION_EMITTERS))
        extra = sorted(set(_THESIS_OPERATION_EMITTERS) - set(thesis_operations))
        raise ValueError(
            "thesis operation emitter registry is incomplete: "
            + ", ".join(missing or extra)
        )
    versions: dict[str, str] = {}
    for operation in thesis_operations:
        module_name, attribute = _THESIS_OPERATION_EMITTERS[operation]
        version = getattr(importlib.import_module(module_name), attribute, None)
        if not isinstance(version, str) or not version:
            raise ValueError(f"thesis operation emitter has no contract version: {operation}")
        versions[operation] = version
    return versions


def operation_definition(operation: str) -> dict[str, Any]:
    name = _text(operation, "operation")
    if name not in OPERATION_REGISTRY:
        raise ValueError(f"unknown cognitive operation: {name}")
    return copy.deepcopy(OPERATION_REGISTRY[name])


def _artifact_refs(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or not value:
        raise ValueError("source_artifacts must be a non-empty list")
    result: list[dict[str, str]] = []
    identities: set[tuple[str, str]] = set()
    for item in value:
        if not isinstance(item, Mapping):
            raise ValueError("source artifact reference must be an object")
        ref = {
            "artifact_type": _text(item.get("artifact_type"), "source artifact_type"),
            "artifact_id": _text(item.get("artifact_id"), "source artifact_id"),
            "content_hash": _text(item.get("content_hash"), "source content_hash"),
        }
        key = (ref["artifact_type"], ref["artifact_id"])
        if key in identities:
            raise ValueError("source artifact references must be unique")
        identities.add(key)
        result.append(ref)
    return sorted(result, key=lambda item: (item["artifact_type"], item["artifact_id"]))


def admit_operation(
    operation: str,
    source_artifacts: Sequence[Mapping[str, Any]],
    *,
    parent_outcomes: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Deterministically determine whether one operation is structurally available."""
    definition = operation_definition(operation)
    refs = _artifact_refs(source_artifacts)
    present = {item["artifact_type"] for item in refs}
    required = set(definition["required_artifact_types"])
    missing = sorted(required - present)
    extra = sorted(present - required)
    reasons: list[str] = []
    if missing:
        reasons.append("missing required canonical artifact types: " + ", ".join(missing))
    if extra:
        reasons.append("operation request includes unauthorised artifact types: " + ", ".join(extra))
    outcomes = {str(key): str(value) for key, value in (parent_outcomes or {}).items()}
    for artifact_type, allowed in (definition.get("required_parent_outcomes") or {}).items():
        actual = outcomes.get(artifact_type)
        if actual not in allowed:
            reasons.append(
                f"{artifact_type} outcome must be one of {', '.join(allowed)}; got {actual or 'none'}"
            )
    result = {
        "contract_version": OPERATION_ADMISSION_VERSION,
        "operation": operation,
        "stage": definition["stage"],
        "admitted": not reasons,
        "reasons": reasons or ["all required canonical artefacts and parent outcomes are present"],
        "source_artifacts": refs,
        "parent_outcomes": {key: outcomes[key] for key in sorted(outcomes)},
    }
    result["admission_id"] = "COA-" + _hash(result, 16)
    return result


def build_authority_envelope(operation: str, admission: Mapping[str, Any]) -> dict[str, Any]:
    definition = operation_definition(operation)
    if (
        not isinstance(admission, Mapping)
        or admission.get("contract_version") != OPERATION_ADMISSION_VERSION
        or admission.get("operation") != operation
        or admission.get("admitted") is not True
    ):
        raise ValueError("authority envelope requires an admitted matching operation")
    result = {
        "contract_version": AUTHORITY_ENVELOPE_VERSION,
        "operation": operation,
        "stage": definition["stage"],
        "admission_id": _text(admission.get("admission_id"), "admission_id"),
        "required_artifact_types": list(definition["required_artifact_types"]),
        "output_contract": definition["output_contract"],
        "allowed_conclusions": list(definition["allowed_conclusions"]),
        "forbidden_conclusions": list(definition["forbidden_conclusions"]),
        "protected_context_kinds": list(definition["protected_context_kinds"]),
        "same_snapshot_navigation_permitted": True,
        "canonical_transition_permitted": False,
        "model_may_change_authority": False,
    }
    result["envelope_id"] = "SAE-" + _hash(result, 16)
    return result


def build_operation_request(
    operation: str,
    source_artifacts: Sequence[Mapping[str, Any]],
    *,
    focus: Mapping[str, Any],
    request_id: str,
    created_at: str,
    parent_outcomes: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    admission = admit_operation(operation, source_artifacts, parent_outcomes=parent_outcomes)
    if not admission["admitted"]:
        raise ValueError("operation is not admitted: " + "; ".join(admission["reasons"]))
    if not isinstance(focus, Mapping) or not focus:
        raise ValueError("operation focus must be a non-empty object")
    envelope = build_authority_envelope(operation, admission)
    result = {
        "contract_version": OPERATION_REQUEST_VERSION,
        "request_id": _text(request_id, "request_id"),
        "operation": operation,
        "stage": envelope["stage"],
        "source_artifacts": copy.deepcopy(admission["source_artifacts"]),
        "focus": copy.deepcopy(dict(focus)),
        "admission": admission,
        "authority_envelope": envelope,
        "created_at": _text(created_at, "created_at"),
    }
    result["content_hash"] = _hash(result, 64)
    validate_operation_request(result)
    return result


def validate_operation_request(request: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(request, Mapping) or request.get("contract_version") != OPERATION_REQUEST_VERSION:
        raise ValueError("unsupported cognitive operation request")
    payload = copy.deepcopy(dict(request))
    supplied_hash = payload.pop("content_hash", None)
    if supplied_hash != _hash(payload, 64):
        raise ValueError("operation request content hash is invalid")
    operation = _text(request.get("operation"), "operation")
    definition = operation_definition(operation)
    persisted_admission = request.get("admission")
    if not isinstance(persisted_admission, Mapping):
        raise ValueError("operation request has no admission")
    admission = admit_operation(
        operation,
        request.get("source_artifacts") or [],
        parent_outcomes=persisted_admission.get("parent_outcomes") or None,
    )
    if admission != persisted_admission or admission.get("admitted") is not True:
        raise ValueError("operation request admission is not canonical")
    envelope = build_authority_envelope(operation, persisted_admission)
    if request.get("authority_envelope") != envelope:
        raise ValueError("operation request authority envelope is not canonical")
    if request.get("stage") != definition["stage"]:
        raise ValueError("operation request stage does not match registry")
    if not isinstance(request.get("focus"), Mapping) or not request["focus"]:
        raise ValueError("operation request focus is invalid")
    _text(request.get("request_id"), "request_id")
    _text(request.get("created_at"), "created_at")
    return copy.deepcopy(dict(request))

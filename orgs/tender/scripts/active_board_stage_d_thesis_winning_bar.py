#!/usr/bin/env python3
"""Thesis-native deterministic D0 seam and two-lane D1 buyer winning bar.

The published orientation rows are an immutable floor.  B1c keeps thesis
material in a distinct, initially empty enrichment lane: P3 seals accounts
and the two-state floor before anything may be attached to that lane.
"""
from __future__ import annotations

import copy
from typing import Any, Mapping

import active_board_stage_d_thesis_entry as entry
from active_board_stage_c_field_projection import assert_no_field_pattern


THESIS_D0_ASSESSMENT_VERSION = "stage_d_sufficiency_assessment_thesis.v1"
THESIS_WINNING_BAR_VERSION = "buyer_winning_bar_thesis.v1"
_THESIS_WINNING_BAR_DOWNSTREAM_OPERATIONS = (
    "local_buyer_judgement_thesis",
    "comparative_buyer_judgement_thesis",
)


def build_thesis_d0_assessment(
        envelope: Mapping[str, Any], proposed_outcome: str,
) -> dict[str, Any]:
    """Record a validated thesis D0 outcome; proposing it is later work."""
    validated = _validate_d0_envelope(envelope)
    outcome = _validate_d0_outcome(validated, proposed_outcome)
    assessment: dict[str, Any] = {
        "contract_version": THESIS_D0_ASSESSMENT_VERSION,
        "envelope_content_hash": validated["content_hash"],
        "lineage": copy.deepcopy(dict(validated["lineage"])),
        "outcome": outcome,
        "allowed_stage_d_outcomes": copy.deepcopy(validated["allowed_stage_d_outcomes"]),
    }
    assert_no_field_pattern(assessment)
    entry._no_key(assessment, entry._LEGACY_KEYS)
    assessment["content_hash"] = entry._hash(assessment)
    validate_thesis_d0_assessment(assessment, validated)
    return assessment


def validate_thesis_d0_assessment(
        assessment: Mapping[str, Any], envelope: Mapping[str, Any],
) -> dict[str, Any]:
    """Independently bind a thesis D0 assessment to its sealed envelope."""
    validated = _validate_d0_envelope(envelope)
    if not isinstance(assessment, Mapping):
        raise ValueError("thesis D0 assessment must be an object")
    entry._no_key(assessment, entry._LEGACY_KEYS)
    assert_no_field_pattern(assessment)
    required = {
        "contract_version", "envelope_content_hash", "lineage", "outcome",
        "allowed_stage_d_outcomes", "content_hash",
    }
    if set(assessment) != required:
        raise ValueError("thesis D0 assessment fields are invalid")
    if assessment.get("contract_version") != THESIS_D0_ASSESSMENT_VERSION:
        raise ValueError("unsupported thesis D0 assessment")
    if assessment.get("envelope_content_hash") != validated["content_hash"]:
        raise ValueError("thesis D0 assessment is bound to a different envelope")
    if assessment.get("lineage") != validated["lineage"]:
        raise ValueError("thesis D0 assessment lineage is stale")
    if assessment.get("allowed_stage_d_outcomes") != validated["allowed_stage_d_outcomes"]:
        raise ValueError("thesis D0 assessment outcomes do not match envelope")
    payload = {key: value for key, value in assessment.items() if key != "content_hash"}
    if assessment.get("content_hash") != entry._hash(payload):
        raise ValueError("thesis D0 assessment content_hash is invalid")
    _validate_d0_outcome(validated, str(assessment.get("outcome") or ""))
    return copy.deepcopy(dict(assessment))


def _validate_d0_envelope(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """D0 is neutral to the v1/v2 projection width; P2 itself is v2-only."""
    if envelope.get("contract_version") == entry.THESIS_ENTRY_V2_VERSION:
        return entry.validate_stage_d_thesis_entry_v2(envelope)
    return entry.validate_stage_d_thesis_entry(envelope)


def _validate_d0_outcome(envelope: Mapping[str, Any], proposed_outcome: str) -> str:
    """Apply D0's existing outcome gate without downcasting a C7 envelope."""
    validated = _validate_d0_envelope(envelope)
    outcome = str(proposed_outcome or "")
    if outcome not in validated["allowed_stage_d_outcomes"]:
        raise ValueError("thesis D0 outcome is not allowed by readiness")
    if outcome != "no_credible_field":
        return outcome
    account_hash = str((validated.get("comparative_account") or {}).get("content_hash") or "")
    receipt = (validated.get("reconciliation_receipts") or {}).get("comparative_accounts") or {}
    if account_hash not in receipt.get("included_ids", []):
        raise ValueError("no_credible_field requires a hash-accounted comparative account")
    for manifest in validated.get("local_account_manifests") or []:
        understandings = manifest.get("active_promoted_understandings") or []
        if validated.get("contract_version") == entry.THESIS_ENTRY_V2_VERSION:
            understandings = [item.get("understanding", {}) for item in understandings
                              if isinstance(item, Mapping)]
        if not any(str(item.get("epistemic_status")) in {"supported", "challenged", "weakened"}
                   for item in understandings if isinstance(item, Mapping)):
            raise ValueError(
                "no_credible_field requires every frozen supplier to carry an active "
                "promoted v2 understanding with a supported/challenged disposition")
    return outcome


def _thesis_winning_bar_core(envelope: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Map orientation items exactly as legacy D1 maps its buyer-frame items."""
    conditions: list[dict[str, Any]] = []
    open_questions: list[dict[str, Any]] = []
    orientation = envelope.get("buyer_frame_orientation") or {}
    for item in orientation.get("items") or []:
        item_type = item.get("item_type")
        if item_type in {"binding_requirement", "contextual_priority", "observed_pattern"}:
            data = item.get("data") or {}
            conditions.append({
                "criterion_id": "WBC-" + entry._hash(item["buyer_frame_id"], 20),
                "classification": "explicit",
                "materiality": (
                    "mandatory" if item_type == "binding_requirement"
                    else "scored" if item_type == "contextual_priority"
                    else "contextual"
                ),
                "proposition": item["proposition"],
                "buyer_frame_ids": [item["buyer_frame_id"]],
                "requirement_row_ids": list(item.get("requirement_row_ids") or []),
                "satisfaction_routes": copy.deepcopy(data.get("satisfaction_routes")),
                "weighting": {"status": "unknown", "value": None},
                "evidence_expectation": data.get("evidence_bar") or "contextual buyer evidence",
                "temporal_posture": copy.deepcopy(item.get("temporal_posture") or {}),
                "source_refs": list(item.get("source_refs") or []),
            })
        elif item_type == "open_question":
            open_questions.append({
                "buyer_frame_id": item["buyer_frame_id"],
                "question": item["proposition"],
                "materiality": item.get("materiality"),
                "status": "unknown",
            })
    return conditions, open_questions


def _buyer_understanding_qualifications(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Expose buyer understandings as evidence-reachable context, never conditions."""
    manifest = envelope.get("buyer_account_manifest") or {}
    qualifications: list[dict[str, Any]] = []
    for item in manifest.get("active_promoted_understandings") or []:
        if not isinstance(item, Mapping):
            raise ValueError("buyer manifest understanding is invalid")
        # C7 v2 preserves the full node inside a hash-bearing wrapper.
        item = item.get("understanding", item)
        if not isinstance(item, Mapping):
            raise ValueError("buyer manifest embedded understanding is invalid")
        evidence_ids = sorted({
            *map(str, item.get("supporting_evidence_ids") or []),
            *map(str, item.get("contrary_evidence_ids") or []),
            *map(str, item.get("disconfirming_evidence_ids") or []),
        })
        qualifications.append({
            "understanding_id": item.get("understanding_id"),
            "epistemic_status": item.get("epistemic_status"),
            "evidence_ids": evidence_ids,
            "cited_requirement_row_ids": sorted(map(
                str, item.get("cited_requirement_row_ids") or [])),
        })
    qualifications.sort(key=lambda item: str(item["understanding_id"]))
    return {
        "active_understandings": qualifications,
        "open_question_ids": sorted(map(str, manifest.get("open_question_ids") or [])),
    }


def build_buyer_winning_bar_thesis(
        envelope: Mapping[str, Any], assessment: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the thesis-native D1 bar after independent envelope and D0 gates."""
    validated_envelope = entry.validate_stage_d_thesis_entry_for_operation(
        envelope, "buyer_winning_bar_thesis")
    validated_assessment = validate_thesis_d0_assessment(assessment, validated_envelope)
    if validated_assessment["outcome"] != "proceed_to_buyer_judgement":
        raise ValueError("thesis winning bar requires D0 proceed_to_buyer_judgement")
    conditions, open_questions = _thesis_winning_bar_core(validated_envelope)
    winning_bar: dict[str, Any] = {
        "contract_version": THESIS_WINNING_BAR_VERSION,
        "envelope_content_hash": validated_envelope["content_hash"],
        "lineage": copy.deepcopy(dict(validated_envelope["lineage"])),
        "assessment_content_hash": validated_assessment["content_hash"],
        "conditions": conditions,
        # Retain ``conditions`` for the B1b deterministic-core regression;
        # consumers must use this named immutable lane from B1c onward.
        "published_floor_conditions": copy.deepcopy(conditions),
        "thesis_enrichments": [],
        "open_questions": open_questions,
        "buyer_understanding_qualifications": _buyer_understanding_qualifications(
            validated_envelope),
        "allowed_downstream_operations": list(_THESIS_WINNING_BAR_DOWNSTREAM_OPERATIONS),
    }
    assert_no_field_pattern(winning_bar)
    entry._no_key(winning_bar, entry._LEGACY_KEYS)
    winning_bar["content_hash"] = entry._hash(winning_bar)
    validate_buyer_winning_bar_thesis(winning_bar, validated_envelope, validated_assessment)
    return winning_bar


def validate_buyer_winning_bar_thesis(
        winning_bar: Mapping[str, Any], envelope: Mapping[str, Any],
        assessment: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate immutable D1 core and prove qualifications cannot enrich it."""
    validated_envelope = entry.validate_stage_d_thesis_entry_for_operation(
        envelope, "buyer_winning_bar_thesis")
    validated_assessment = validate_thesis_d0_assessment(assessment, validated_envelope)
    if validated_assessment.get("outcome") != "proceed_to_buyer_judgement":
        raise ValueError("thesis winning bar requires D0 proceed_to_buyer_judgement")
    if not isinstance(winning_bar, Mapping):
        raise ValueError("thesis winning bar must be an object")
    entry._no_key(winning_bar, entry._LEGACY_KEYS)
    assert_no_field_pattern(winning_bar)
    required = {
        "contract_version", "envelope_content_hash", "lineage", "assessment_content_hash",
        "conditions", "published_floor_conditions", "thesis_enrichments", "open_questions",
        "buyer_understanding_qualifications",
        "allowed_downstream_operations", "content_hash",
    }
    if set(winning_bar) != required:
        raise ValueError("thesis winning bar fields are invalid")
    if winning_bar.get("contract_version") != THESIS_WINNING_BAR_VERSION:
        raise ValueError("unsupported thesis winning bar")
    if winning_bar.get("envelope_content_hash") != validated_envelope["content_hash"]:
        raise ValueError("thesis winning bar is bound to a different envelope")
    if winning_bar.get("lineage") != validated_envelope["lineage"]:
        raise ValueError("thesis winning bar lineage is stale")
    if winning_bar.get("assessment_content_hash") != validated_assessment["content_hash"]:
        raise ValueError("thesis winning bar assessment is stale")
    conditions, open_questions = _thesis_winning_bar_core(validated_envelope)
    if (winning_bar.get("conditions") != conditions
            or winning_bar.get("published_floor_conditions") != conditions
            or winning_bar.get("open_questions") != open_questions):
        raise ValueError("thesis winning bar changed deterministic orientation conditions")
    if winning_bar.get("thesis_enrichments") != []:
        raise ValueError("floor_sealed_before_enrichment: base winning bar enrichment lane must be empty")
    if winning_bar.get("buyer_understanding_qualifications") != _buyer_understanding_qualifications(
            validated_envelope):
        raise ValueError("thesis winning bar qualifications do not match buyer manifest")
    if winning_bar.get("allowed_downstream_operations") != list(_THESIS_WINNING_BAR_DOWNSTREAM_OPERATIONS):
        raise ValueError("thesis winning bar downstream operations are invalid")
    payload = {key: value for key, value in winning_bar.items() if key != "content_hash"}
    if winning_bar.get("content_hash") != entry._hash(payload):
        raise ValueError("thesis winning bar content_hash is invalid")
    return copy.deepcopy(dict(winning_bar))

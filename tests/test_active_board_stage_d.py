from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "orgs" / "tender" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from active_board_stage_c import _next_revision, _seal_revision
from active_board_stage_c_readiness import build_stage_d_handoff, freeze_stage_c_for_stage_d
from active_board_stage_d import (
    ASSESSMENT_VERSION, RETURN_REQUEST_VERSION, build_stage_d_handoff_v2,
    build_stage_d_return_calibration, create_stage_c_continuation,
    execute_stage_c_continuation, validate_stage_d_return_calibration,
    validate_stage_d_sufficiency_assessment,
)


def _frozen(*, supported: bool = False) -> dict:
    status = "supported" if supported else "source_blocked"
    parent = {
        "artifact_version": "active_board_stage_c.v1", "board_id": "AB-D", "stage_b_snapshot_id": "ABS-D",
        "stage_b_content_hash": "b" * 64, "field_fingerprint": "field-D", "parent_stage_c_snapshot_id": None,
        "revision": 1, "created_at": "2026-07-13T10:00:00Z", "stage": "test", "status": "investigation_pending",
        "frozen_field": {"supplier_ids": [1]}, "buyer_frame": {"items": [{"buyer_frame_id": "BF-1", "item_type": "binding_requirement"}]},
        "field_state": {"requirement_rows": [{"row_id": "ROW-1", "mandatory": True, "cells": {"1": {"status": "source_blocked"}}}],
                        "suppliers": [{"supplier_id": 1, "capability_state": "source_blocked"}]},
        "investigation_state": {"evidence_structures": [{"structure_id": "ES-1", "structure_type": "opportunity_provenance", "computed_values": {"authoritative_enrichment_status": "complete"}}],
                                "board_understandings": [
                                    {"understanding_id": "U-1", "scope": "supplier_requirement", "understanding_type": "capability_posture", "subjects": {"supplier_id": 1}, "epistemic_status": status, "supporting_structure_ids": ["ES-1"], "temporal_posture": {"as_of": "2026-07-13"}},
                                    {"understanding_id": "U-F", "scope": "comparative_field", "understanding_type": "field_pattern", "subjects": {"opportunity": "AB-D"}, "epistemic_status": "supported", "supporting_structure_ids": ["ES-1"], "temporal_posture": {"as_of": "2026-07-13"}},
                                ],
                                "uncertainties": [], "candidate_edges": [], "research_tasks": [], "investigator_handoff_notes": [], "receipts": [], "budgets": {"status": "complete"}, "trail": [{"trail_id": "T-1"}]},
        "terminal_state": {"status": "investigation_pending", "material_unresolved_questions": [], "readiness_checks": {}, "freeze_receipt": None},
        "boundary": {"buyer_relative_interpretation_performed": True},
    }
    return freeze_stage_c_for_stage_d(_seal_revision(parent), created_at="2026-07-13T11:00:00Z")[0]


def _readiness(stage_c: dict, *, assessable: bool = True, judgement_ready: bool = True) -> dict:
    receipt = stage_c["terminal_state"]["freeze_receipt"]
    evaluated = receipt if receipt["contract_version"] == "stage_c_freeze_receipt.v2" else stage_c
    return {"contract_version": "stage_c_stop_readiness.v2", "board_id": stage_c["board_id"],
            "stage_c_snapshot_id": evaluated["evaluated_snapshot_id"] if evaluated is receipt else evaluated["snapshot_id"],
            "stage_c_content_hash": evaluated["evaluated_content_hash"] if evaluated is receipt else evaluated["content_hash"],
            "stage_c_revision": stage_c["revision"] - 1 if evaluated is receipt else stage_c["revision"],
            "stage_d_assessable": assessable, "stage_d_judgement_ready": judgement_ready,
            "evaluation_hash": receipt.get("readiness_evaluation_hash", "eval-" + stage_c["snapshot_id"])}


def _assessment(stage_c: dict, handoff: dict, *, outcome: str = "return_bounded_request") -> dict:
    return {"contract_version": ASSESSMENT_VERSION, "assessment_id": "SDA-1", "board_id": stage_c["board_id"],
            "stage_c_snapshot_id": stage_c["snapshot_id"], "stage_c_content_hash": stage_c["content_hash"], "stage_c_revision": stage_c["revision"],
            "handoff_id": handoff["handoff_id"], "readiness_evaluation_hash": handoff["readiness_evaluation_hash"], "outcome": outcome,
            "canonical_citations": {"understanding_ids": ["U-1"], "structure_ids": ["ES-1"], "gap_ids": [], "question_ids": []},
            "preservation_assertions": {"direct_adjacent_distinction_preserved": True, "public_private_distinction_preserved": True,
                "absence_source_blockage_distinction_preserved": True, "buyer_proximity_distinction_preserved": True,
                "temporal_posture_distinction_preserved": True, "coverage_distinction_preserved": True, "partnerability_distinction_preserved": True},
            "rationale": "The named fact is material to a responsible buyer judgement."}


def _request(assessment: dict, *, proposition: str = "Confirm current registration scope.") -> dict:
    return {"contract_version": RETURN_REQUEST_VERSION, "request_id": "SDR-1", "assessment_id": assessment["assessment_id"],
            "missing_proposition": proposition, "coordinates": {"row_id": "ROW-1", "supplier_id": 1},
            "why_judgement_material": "It could change the capability boundary.", "minimum_sufficient_answer": "Dated regulator evidence.",
            "acceptable_evidence": "Current authoritative register extract.", "permitted_route": "authoritative_register",
            "route_resource_ceiling": {"permitted_source_route": "authoritative_register", "provider_calls": 0, "source_fetches": 1, "documents_or_pages": 1, "human_review_requests": 0},
            "possible_answer_effects": {"supported": "Reassess capability boundary.", "not_found": "Retain the boundary."},
            "prior_attempts": [], "stop_condition": "Stop after the configured register release.",
            "prior_source_fingerprint": "source-v1", "prior_premise_fingerprint": "premise-v1"}


def _with_v2_freeze_receipt(frozen: dict, *, assessable: bool = True, judgement_ready: bool = True) -> dict:
    """Convert a sealed v1 test fixture into a sealed, exact v2 assessment freeze."""
    frozen = copy.deepcopy(frozen)
    frozen.pop("snapshot_id")
    frozen.pop("content_hash")
    receipt = frozen["terminal_state"]["freeze_receipt"]
    receipt.update({"contract_version": "stage_c_freeze_receipt.v2", "readiness_contract_version": "stage_c_stop_readiness.v2",
                    "readiness_evaluation_hash": "eval-" + receipt["evaluated_snapshot_id"],
                    "stage_d_assessable": assessable, "stage_d_judgement_ready": judgement_ready})
    frozen["terminal_state"]["status"] = "ready_for_stage_d_assessment"
    frozen["status"] = "ready_for_stage_d_assessment"
    return _seal_revision(frozen)


def _bound(*, assessable: bool = True, judgement_ready: bool = True, supported: bool = False):
    frozen = _with_v2_freeze_receipt(
        _frozen(supported=supported), assessable=assessable, judgement_ready=judgement_ready
    )
    readiness = _readiness(frozen, assessable=assessable, judgement_ready=judgement_ready)
    return frozen, readiness, build_stage_d_handoff_v2(frozen, readiness, created_at="2026-07-13T11:01:00Z")


def _execution(child: dict, *, state: str = "not_found", premise_fingerprint: str = "premise-v2") -> dict:
    continuation = child["investigation_state"]["stage_d_continuations"][-1]
    return {"contract_version": "stage_c_continuation_execution.v1", "continuation_id": continuation["continuation_id"],
            "parent_stage_c_snapshot_id": continuation["parent_stage_c_snapshot_id"], "handoff_id": continuation["handoff_id"],
            "assessment_id": continuation["assessment_id"], "request_id": continuation["request_id"],
            "coordinates": copy.deepcopy(continuation["coordinates"]), "permitted_route": continuation["permitted_route"],
            "resources": {"actual_resources": {"provider_calls": 0, "source_fetches": 1, "documents_or_pages": 0, "human_review_requests": 0},
                          "resource_events": {"provider_calls": [], "source_fetches": [{"source_ref": "register:1", "outcome": state}],
                                              "documents_or_pages": [], "human_review_requests": []}},
            "source_records": [{"source_ref": "register:1", "source_fingerprint": "source-v2", "disposition": state}],
            "coverage": {"premise_fingerprint": premise_fingerprint, "coverage_state": "bounded_route_complete", "detail": "The named register route was recorded without a board inference."},
            "result": {"state": state, "summary": "The bounded route produced only the typed operational result."}}


def test_forged_stale_handoff_and_missing_epistemic_assertion_are_rejected():
    frozen, readiness, handoff = _bound()
    forged = copy.deepcopy(handoff)
    forged["stage_c_snapshot_id"] = "ACS-forged"
    with pytest.raises(ValueError, match="exact frozen"):
        validate_stage_d_sufficiency_assessment(frozen, forged, readiness, _assessment(frozen, handoff))
    assessment = _assessment(frozen, handoff)
    assessment["preservation_assertions"].pop("coverage_distinction_preserved")
    with pytest.raises(ValueError, match="assertions are incomplete"):
        validate_stage_d_sufficiency_assessment(frozen, handoff, readiness, assessment)


def test_v2_handoff_rejects_readiness_hash_or_flags_that_disagree_with_freeze_receipt():
    legacy = _frozen()
    legacy_readiness = _readiness(legacy)
    assert build_stage_d_handoff(legacy)["contract_version"] == "stage_c_stage_d_handoff.v1"
    with pytest.raises(ValueError, match="freeze_receipt.v2"):
        build_stage_d_handoff_v2(legacy, legacy_readiness)
    frozen, readiness, _ = _bound()
    forged_hash = copy.deepcopy(readiness)
    forged_hash["evaluation_hash"] = "fabricated-evaluation"
    with pytest.raises(ValueError, match="evaluation hash"):
        build_stage_d_handoff_v2(frozen, forged_hash)
    forged_flags = copy.deepcopy(readiness)
    forged_flags["stage_d_judgement_ready"] = False
    with pytest.raises(ValueError, match="flags"):
        build_stage_d_handoff_v2(frozen, forged_flags)


def test_assessable_handoff_allows_d0_to_proceed_with_classified_unknowns():
    frozen, readiness, handoff = _bound(judgement_ready=False)
    assert handoff["allowed_stage_d_outcomes"] == [
        "proceed_to_buyer_judgement", "return_bounded_request", "cannot_judge",
    ]
    assessment = _assessment(frozen, handoff, outcome="proceed_to_buyer_judgement")
    assessment["return_request"] = None
    assert validate_stage_d_sufficiency_assessment(
        frozen, handoff, readiness, assessment,
    )["outcome"] == "proceed_to_buyer_judgement"


def test_rejects_unsupported_citations_multiple_or_vague_requests_and_resource_escalation():
    frozen, readiness, handoff = _bound()
    assessment = _assessment(frozen, handoff)
    bad_citation = copy.deepcopy(assessment)
    bad_citation["canonical_citations"]["structure_ids"] = ["not-held"]
    with pytest.raises(ValueError, match="unsupported canonical"):
        validate_stage_d_sufficiency_assessment(frozen, handoff, readiness, bad_citation, return_request=_request(assessment))
    multiple = copy.deepcopy(assessment)
    multiple["return_requests"] = [_request(assessment), _request(assessment)]
    with pytest.raises(ValueError, match="only one"):
        validate_stage_d_sufficiency_assessment(frozen, handoff, readiness, multiple, return_request=_request(assessment))
    vague = _request(assessment)
    vague["missing_proposition"] = ""
    with pytest.raises(ValueError, match="missing_proposition"):
        validate_stage_d_sufficiency_assessment(frozen, handoff, readiness, assessment, return_request=vague)
    request = _request(assessment)
    with pytest.raises(ValueError, match="cannot escalate"):
        build_stage_d_return_calibration(frozen, assessment, request, actual_resources={"provider_calls": 0, "source_fetches": 2, "documents_or_pages": 1, "human_review_requests": 0}, evidence_outcome="exhausted")


def test_generic_frozen_child_is_forbidden_and_valid_first_continuation_preserves_parent():
    frozen, readiness, handoff = _bound()
    parent = copy.deepcopy(frozen)
    with pytest.raises(ValueError, match="typed Stage D-authorised continuation"):
        _next_revision(frozen, created_at="2026-07-13T11:02:00Z", stage="unsafe")
    assessment, request = _assessment(frozen, handoff), _request(_assessment(frozen, handoff))
    child = create_stage_c_continuation(frozen, handoff, readiness, assessment, return_request=request, created_at="2026-07-13T11:03:00Z")
    assert child["parent_stage_c_snapshot_id"] == frozen["snapshot_id"]
    assert child["terminal_state"]["freeze_receipt"] is None
    assert child["investigation_state"]["stage_d_continuations"][0]["parent_snapshot_preserved"] is True
    with pytest.raises(ValueError, match="scope-aware continuation writer"):
        _next_revision(child, created_at="2026-07-13T11:03:30Z", stage="unscoped_write")
    assert frozen == parent


def test_same_premise_second_cycle_fails_but_changed_premise_cycle_is_allowed():
    frozen, readiness, handoff = _bound()
    assessment, request = _assessment(frozen, handoff), _request(_assessment(frozen, handoff))
    child = create_stage_c_continuation(frozen, handoff, readiness, assessment, return_request=request, created_at="2026-07-13T11:03:00Z")
    completed = execute_stage_c_continuation(child, _execution(child), created_at="2026-07-13T11:03:30Z")
    frozen_child = _with_v2_freeze_receipt(
        freeze_stage_c_for_stage_d(completed, created_at="2026-07-13T11:04:00Z")[0]
    )
    readiness_child = _readiness(frozen_child)
    handoff_child = build_stage_d_handoff_v2(frozen_child, readiness_child, created_at="2026-07-13T11:05:00Z")
    later = _assessment(frozen_child, handoff_child)
    later["assessment_id"] = "SDA-2"
    later_request = _request(later)
    later_request["request_id"] = "SDR-2"
    with pytest.raises(ValueError, match="repeated return"):
        create_stage_c_continuation(frozen_child, handoff_child, readiness_child, later, return_request=later_request)
    relabelled_request = copy.deepcopy(later_request)
    relabelled_request["request_id"] = "SDR-2-relabelled"
    relabelled_request["missing_proposition"] = "Establish whether the current registration still covers the named activity."
    with pytest.raises(ValueError, match="repeated return"):
        create_stage_c_continuation(frozen_child, handoff_child, readiness_child, later, return_request=relabelled_request)
    coverage_receipt = next(item for item in frozen_child["investigation_state"]["receipts"]
                            if item["contract_version"] == "stage_c_continuation_coverage_receipt.v1")
    with pytest.raises(ValueError, match="typed receipt"):
        create_stage_c_continuation(frozen_child, handoff_child, readiness_child, later, return_request=later_request,
            reopen_authorization={"new_source": None, "changed_premise": {"fingerprint": "premise-v2", "receipt_id": "U-1"}})
    continued = create_stage_c_continuation(frozen_child, handoff_child, readiness_child, later, return_request=later_request,
        reopen_authorization={"new_source": None, "changed_premise": {"fingerprint": "premise-v2", "receipt_id": coverage_receipt["receipt_id"]}})
    assert continued["investigation_state"]["stage_d_continuations"][-1]["reopen_authorization"]["changed_premise"]["fingerprint"] == "premise-v2"


def test_cannot_judge_and_no_credible_field_remain_distinct():
    frozen, readiness, handoff = _bound(assessable=False, judgement_ready=False)
    cannot = _assessment(frozen, handoff, outcome="cannot_judge")
    cannot["evidence_insufficiency"] = "The frozen record does not support a responsible substantive field conclusion."
    assert validate_stage_d_sufficiency_assessment(frozen, handoff, readiness, cannot)["outcome"] == "cannot_judge"
    no_credible = _assessment(frozen, handoff, outcome="no_credible_field")
    no_credible["supported_field_understanding_ids"] = ["U-1"]
    with pytest.raises(ValueError, match="not allowed"):
        validate_stage_d_sufficiency_assessment(frozen, handoff, readiness, no_credible)
    ready_frozen, ready_readiness, ready_handoff = _bound(supported=True)
    no_credible = _assessment(ready_frozen, ready_handoff, outcome="no_credible_field")
    no_credible["canonical_citations"]["understanding_ids"] = ["U-F"]
    no_credible["supported_field_understanding_ids"] = ["U-F"]
    assert validate_stage_d_sufficiency_assessment(ready_frozen, ready_handoff, ready_readiness, no_credible)["outcome"] == "no_credible_field"
    supplier_only = copy.deepcopy(ready_frozen)
    supplier_only.pop("snapshot_id")
    supplier_only.pop("content_hash")
    supplier_only["investigation_state"]["board_understandings"][1]["scope"] = "supplier_requirement"
    supplier_only = _seal_revision(supplier_only)
    supplier_readiness = _readiness(supplier_only)
    supplier_handoff = build_stage_d_handoff_v2(supplier_only, supplier_readiness)
    supplier_assessment = _assessment(supplier_only, supplier_handoff, outcome="no_credible_field")
    supplier_assessment["canonical_citations"]["understanding_ids"] = ["U-F"]
    supplier_assessment["supported_field_understanding_ids"] = ["U-F"]
    with pytest.raises(ValueError, match="comparative-field or opportunity"):
        validate_stage_d_sufficiency_assessment(supplier_only, supplier_handoff, supplier_readiness, supplier_assessment)


def test_continuation_execution_is_scope_bound_once_only_and_preserves_unknown():
    frozen, readiness, handoff = _bound()
    assessment, request = _assessment(frozen, handoff), _request(_assessment(frozen, handoff))
    child = create_stage_c_continuation(frozen, handoff, readiness, assessment, return_request=request, created_at="2026-07-13T11:03:00Z")
    coordinate_escape = _execution(child)
    coordinate_escape["coordinates"]["supplier_id"] = 2
    with pytest.raises(ValueError, match="identity, coordinates, or route"):
        execute_stage_c_continuation(child, coordinate_escape)
    resource_escape = _execution(child)
    resource_escape["resources"]["actual_resources"]["source_fetches"] = 2
    resource_escape["resources"]["resource_events"]["source_fetches"].append({"source_ref": "register:2", "outcome": "not_found"})
    with pytest.raises(ValueError, match="cannot escalate"):
        execute_stage_c_continuation(child, resource_escape)
    cells_before = copy.deepcopy(child["field_state"]["requirement_rows"][0]["cells"])
    supplier_before = copy.deepcopy(child["field_state"]["suppliers"])
    completed = execute_stage_c_continuation(child, _execution(child), created_at="2026-07-13T11:03:30Z")
    assert completed["field_state"]["requirement_rows"][0]["cells"] == cells_before
    assert completed["field_state"]["suppliers"] == supplier_before
    assert completed["investigation_state"]["stage_d_continuations"][-1]["status"] == "closed"
    assert {item["contract_version"] for item in completed["investigation_state"]["receipts"]} >= {
        "stage_c_continuation_source_receipt.v1", "stage_c_continuation_coverage_receipt.v1", "stage_c_continuation_result_receipt.v1",
    }
    with pytest.raises(ValueError, match="already been closed"):
        execute_stage_c_continuation(completed, _execution(completed))


def test_return_calibration_is_a_sidecar_and_does_not_fabricate_a_later_judgement():
    frozen, readiness, handoff = _bound()
    assessment, request = _assessment(frozen, handoff), _request(_assessment(frozen, handoff))
    calibration = build_stage_d_return_calibration(frozen, assessment, request,
        actual_resources={"provider_calls": 0, "source_fetches": 1, "documents_or_pages": 1, "human_review_requests": 0},
        evidence_outcome="answered")
    assert calibration["later_buyer_judgement_changed"] is None
    assert validate_stage_d_return_calibration(frozen, assessment, request, calibration) == calibration
    assert "stage_d_return_calibrations" not in frozen["investigation_state"]

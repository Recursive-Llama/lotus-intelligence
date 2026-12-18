from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "orgs" / "tender" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from active_board_stage_c import _next_revision, _seal_revision, persist_stage_c_snapshot
from active_board_stage_c_readiness import (
    build_stage_d_handoff,
    build_stage_d_handoff_v2,
    evaluate_stage_c_readiness,
    evaluate_stage_c_readiness_v2,
    finalize_stage_c_without_responsible_judgement,
    freeze_stage_c_for_stage_d,
    freeze_stage_c_for_stage_d_v2,
    material_gap_inventory_coordinate_hash,
    unresolved_mandatory_cell_coordinates,
    validate_stage_d_handoff,
    validate_stage_d_handoff_v2,
)
from active_board_stage_c_readiness_receipts import (
    build_comparative_coverage_receipt,
    build_field_stability_receipt,
)
from active_board_stage_c_postures import validate_downstream_question, validate_material_gap


def _base(*, ready: bool) -> dict:
    suppliers = [1, 2]
    cells = {str(value): {"status": "source_blocked" if ready else "unknown", "evidence_refs": []}
             for value in suppliers}
    artifact = {
        "artifact_version": "active_board_stage_c.v1", "board_id": "ABV2-test",
        "stage_b_snapshot_id": "ABS-test", "stage_b_content_hash": "b" * 64,
        "field_fingerprint": "field-test", "parent_stage_c_snapshot_id": None,
        "revision": 3, "created_at": "2026-07-13T10:00:00Z", "stage": "test",
        "status": "investigation_pending", "frozen_field": {"supplier_ids": suppliers},
        "buyer_frame": {"items": [{"buyer_frame_id": "BFI-1", "item_type": "binding_requirement"}]},
        "field_state": {"requirement_rows": [{"row_id": "ROW-1", "mandatory": True, "cells": cells}]},
        "investigation_state": {
            "evidence_structures": [{
                "structure_id": "ES-PROV", "structure_type": "opportunity_provenance",
                "computed_values": {"authoritative_enrichment_status": "complete"},
            }],
            "board_understandings": [{
                "understanding_id": f"U-{supplier_id}", "understanding_type": "capability_posture",
                "scope": "supplier", "subjects": {"supplier_id": supplier_id},
                "epistemic_status": "source_blocked", "temporal_posture": {"as_of": "2026-07-13"},
            } for supplier_id in suppliers],
            "uncertainties": [] if ready else [{
                "question_id": "Q-1", "status": "open", "priority": "load_bearing",
                "why_material": "Could change capability posture.",
            }],
            "candidate_edges": [], "research_tasks": [], "investigator_handoff_notes": [],
            "receipts": [], "budgets": {"status": "complete" if ready else "not_started"},
            "trail": [{"trail_id": "T-1"}],
        },
        "terminal_state": {"status": "investigation_pending", "material_unresolved_questions": [],
                           "readiness_checks": {}, "freeze_receipt": None},
        "boundary": {"buyer_relative_interpretation_performed": True},
    }
    return _seal_revision(artifact)


def _v2_gap(*, status: str = "exhausted", posture: str = "probably_private") -> dict:
    return {
        "gap_id": "GAP-private-registration", "contract_version": "stage_c_material_gap.v1",
        "coordinates": {"row_id": "ROW-1", "supplier_id": 1},
        "evidence_state": "not_established", "investigation_posture": posture,
        "status": status, "materiality": "critical",
        "why_material": "The buyer-critical registration position can change the responsible judgement.",
        "acceptable_proof": {"classes": ["current_registration_or_bidder_confirmation"]},
        "minimum_sufficient_answer": "A current registration record or a dated bidder confirmation with the named scope.",
        "possible_answer_effects": {"if_supported": "Reassess capability posture."},
        "source_premise_fingerprint": "sha256:gap-private-registration-v1",
        "route_receipts": [{"receipt_id": "R-gap-1", "route": "public_register", "outcome": "exhausted"}],
        "reopen_rule": {"requires_new_source_or_changed_premise": True, "condition": "A new register release or changed legal entity."},
        "route_resource_ceiling": {
            "permitted_source_routes": ["public_register", "bidder_confirmation"],
            "provider_calls": 0, "source_fetches": 2, "documents_or_pages": 2, "human_review_requests": 0,
        },
    }


def _v2_question() -> dict:
    return {
        "question_id": "DQ-private-registration", "contract_version": "stage_c_downstream_question.v1",
        "gap_id": "GAP-private-registration", "coordinates": {"row_id": "ROW-1", "supplier_id": 1},
        "question": "Can you provide current proof of the named registration for this service scope?",
        "why_it_matters": "It determines whether the critical public gap can be resolved or remains a boundary.",
        "lotus_target_selection_neutral": True,
        "materiality": "critical", "acceptable_proof": {"classes": ["current_registration"]},
        "minimum_sufficient_answer": "A dated registration certificate or regulator record naming the relevant entity and scope.",
        "public_evidence_held": [], "remediable": False, "partnerable": False,
        "possible_answer_effects": {"if_supported": "Stage D may consider the proof.", "if_not_supported": "Retain the boundary."},
        "confidentiality_expectation": "confidential_bidder_evidence",
        "outreach_target_selection_prohibited": True,
        "source_premise_fingerprint": "sha256:downstream-private-registration-v1",
        "route_receipts": [{"receipt_id": "R-question-1", "route": "downstream_definition", "outcome": "defined"}],
        "reopen_rule": {"requires_new_source_or_changed_premise": True, "condition": "New public evidence changes the question."},
        "route_resource_ceiling": {
            "permitted_source_routes": ["bidder_confirmation"],
            "provider_calls": 0, "source_fetches": 0, "documents_or_pages": 0, "human_review_requests": 1,
        },
    }


def _v2_base(*, include_question: bool = True, unresolved_cells: bool = False) -> dict:
    artifact = _base(ready=True)
    artifact.pop("snapshot_id")
    artifact.pop("content_hash")
    artifact["field_state"]["suppliers"] = [
        {"supplier_id": supplier_id, "capability_state": "unassessed"}
        for supplier_id in artifact["frozen_field"]["supplier_ids"]
    ]
    for understanding in artifact["investigation_state"]["board_understandings"]:
        understanding["supporting_structure_ids"] = ["ES-PROV"]
    if unresolved_cells:
        for cell in artifact["field_state"]["requirement_rows"][0]["cells"].values():
            cell["status"] = "unknown"
    gap = _v2_gap()
    state = artifact["investigation_state"]
    state["material_gaps"] = [gap]
    state["downstream_questions"] = [_v2_question()] if include_question else []
    state["material_gap_inventory_receipt"] = _inventory_receipt(artifact, [gap])
    state["uncertainties"] = [{"question_id": "Q-stop", "status": "answered"}]
    return _seal_revision(artifact)


def _v2_prior(stage_c: dict) -> dict:
    prior = copy.deepcopy(stage_c)
    prior.pop("snapshot_id")
    prior.pop("content_hash")
    prior["revision"] = stage_c["revision"] - 1
    prior["created_at"] = "2026-07-13T09:00:00Z"
    return _seal_revision(prior)


def _v2_receipts(stage_c: dict) -> tuple[dict, dict, list[dict], dict]:
    from active_board_stage_c_intelligence import build_comparative_coverage_profile

    profile = build_comparative_coverage_profile(stage_c, created_revision=stage_c["revision"])
    coverage = build_comparative_coverage_receipt(
        stage_c, material_families=[], strong_comparative_claims=[],
        non_material_family_reasons={
            item["dimension_id"]: "No strong comparative claim is asserted by this fixture."
            for item in profile["computed_values"]["dimensions"]
        },
    )
    prior = _v2_prior(stage_c)
    stability = build_field_stability_receipt(
        stage_c, plausibly_capable_supplier_ids=[], unknown_supplier_ids=[], prior_stage_c=prior,
        prior_plausibly_capable_supplier_ids=[], material_routes_or_questions=[],
    )
    checkpoint = {
        "contract_version": "stage_c_reorientation_checkpoint.v1",
        **{key: stage_c[key] for key in ("board_id", "snapshot_id", "content_hash", "revision")},
        "recommended_action": "stop_for_stage_d_assessment", "material_changes": ["Fixture gaps have a defined downstream proof route."],
        "active_question_id": "Q-stop", "active_route": "bounded_fixture_route",
        "alternative_question_or_route": "No alternative route is active in this fixture.",
        "source_availability": "exhausted", "expected_decision_effect": "Permit Stage D sufficiency assessment.",
        "diminishing_return_evidence": "All fixture routes are receipted.",
        "resource_budget": {"source_fetches": 1}, "resource_usage": {"source_fetches": 1},
        "rationale": "The fixture establishes receipt validation only.", "supporting_canonical_ids": ["Q-stop"],
    }
    return coverage, stability, [checkpoint], prior


def _v2_evaluate(stage_c: dict, **overrides) -> dict:
    coverage, stability, checkpoints, prior = _v2_receipts(stage_c)
    return evaluate_stage_c_readiness_v2(
        stage_c,
        comparative_coverage_receipt=overrides.get("comparative_coverage_receipt", coverage),
        field_stability_receipt=overrides.get("field_stability_receipt", stability),
        reorientation_checkpoints=overrides.get("reorientation_checkpoints", checkpoints),
        prior_stage_c=overrides.get("prior_stage_c", prior),
        prior_plausibly_capable_supplier_ids=overrides.get("prior_plausibly_capable_supplier_ids", []),
    )


def _inventory_receipt(artifact: dict, gaps: list[dict], *, dispositions: list[dict] | None = None) -> dict:
    coordinates = unresolved_mandatory_cell_coordinates(artifact)
    if dispositions is None:
        dispositions = []
        for coordinate in coordinates:
            matching_gap = next((
                gap for gap in gaps if gap["coordinates"] == coordinate
            ), None)
            dispositions.append({
                **coordinate,
                "disposition": "covered_by_gap" if matching_gap else "source_blocked",
                **({"gap_id": matching_gap["gap_id"]} if matching_gap else {}),
            })
    return {
        "contract_version": "stage_c_material_gap_inventory.v1", "status": "complete",
        "classification_complete": True, "gap_ids": [gap["gap_id"] for gap in gaps],
        "unresolved_mandatory_cell_count": len(coordinates),
        "unresolved_mandatory_cell_coordinate_hash": material_gap_inventory_coordinate_hash(coordinates),
        "unresolved_mandatory_cell_dispositions": dispositions,
    }


def test_readiness_reports_concrete_blockers_and_refuses_freeze():
    stage_c = _base(ready=False)
    result = evaluate_stage_c_readiness(stage_c)
    assert result["ready_for_stage_d"] is False
    assert len(result["blockers"]["unresolved_mandatory_cells"]) == 2
    assert result["blockers"]["unresolved_material_question_ids"] == ["Q-1"]
    with pytest.raises(ValueError, match="not ready"):
        freeze_stage_c_for_stage_d(stage_c)
    with pytest.raises(ValueError, match="frozen terminal"):
        build_stage_d_handoff(stage_c)


def test_open_load_bearing_buyer_question_blocks_an_otherwise_ready_frame():
    stage_c = _base(ready=True)
    stage_c.pop("snapshot_id"); stage_c.pop("content_hash")
    stage_c["buyer_frame"]["items"].append({
        "buyer_frame_id": "BFI-open", "item_type": "open_question",
        "materiality": "load_bearing", "proposition": "What is the evaluation weighting?",
    })
    stage_c = _seal_revision(stage_c)
    result = evaluate_stage_c_readiness(stage_c)
    assert result["checks"]["buyer_frame_adequate"] is False
    assert result["blockers"]["open_load_bearing_buyer_frame_ids"] == ["BFI-open"]


def test_ready_revision_freezes_and_handoff_is_exact_identity():
    stage_c = _base(ready=True)
    assert evaluate_stage_c_readiness(stage_c)["ready_for_stage_d"] is True
    frozen, handoff = freeze_stage_c_for_stage_d(stage_c, created_at="2026-07-13T11:00:00Z")
    assert frozen["terminal_state"]["status"] == "ready_for_stage_d"
    assert frozen["terminal_state"]["freeze_receipt"]["status"] == "frozen_for_stage_d"
    assert handoff["stage_c_snapshot_id"] == frozen["snapshot_id"]
    assert handoff["allowed_stage_d_outcome"] == "buyer_judgement"
    assert validate_stage_d_handoff(frozen, handoff) == handoff
    assert build_stage_d_handoff(frozen) == handoff
    wrong = copy.deepcopy(handoff)
    wrong["stage_c_content_hash"] = "wrong"
    with pytest.raises(ValueError, match="exact frozen"):
        validate_stage_d_handoff(frozen, wrong)


def test_terminal_snapshot_without_freeze_receipt_is_rejected_before_store(tmp_path):
    terminal = copy.deepcopy(_base(ready=True))
    terminal.pop("snapshot_id")
    terminal.pop("content_hash")
    terminal["status"] = "ready_for_stage_d"
    terminal["terminal_state"]["status"] = "ready_for_stage_d"
    terminal["terminal_state"]["freeze_receipt"] = None
    terminal = _seal_revision(terminal)
    with pytest.raises(ValueError, match="requires freeze receipt"):
        persist_stage_c_snapshot(tmp_path / "boards.db", terminal)


def test_non_ready_terminal_handoff_can_only_authorize_no_responsible_judgement():
    stage_c = _base(ready=False)
    frozen, handoff = finalize_stage_c_without_responsible_judgement(
        stage_c,
        terminal_status="budget_exhausted_provisional",
        reason="The bounded research budget ended with the named mandatory cells unresolved.",
        created_at="2026-07-13T11:30:00Z",
    )
    assert frozen["terminal_state"]["material_unresolved_questions"] == ["Q-1"]
    assert handoff["allowed_stage_d_outcome"] == "no_responsible_buyer_judgement_only"
    assert validate_stage_d_handoff(frozen, handoff) == handoff
    unsafe = copy.deepcopy(handoff)
    unsafe["allowed_stage_d_outcome"] = "buyer_judgement"
    with pytest.raises(ValueError, match="outcome permission"):
        validate_stage_d_handoff(frozen, unsafe)


def test_ready_revision_cannot_be_mislabeled_as_non_ready():
    with pytest.raises(ValueError, match="ready Stage C"):
        finalize_stage_c_without_responsible_judgement(
            _base(ready=True), terminal_status="source_blocked", reason="wrong"
        )


def test_v2_private_critical_gap_requires_downstream_proof_definition():
    failed = _v2_evaluate(_v2_base(include_question=False))
    assert failed["stage_d_assessable"] is True
    assert failed["stage_d_judgement_ready"] is False
    assert failed["blockers"]["private_gap_ids_without_downstream_proof"] == ["GAP-private-registration"]

    passed = _v2_evaluate(_v2_base(include_question=True))
    assert passed["stage_d_assessable"] is True
    assert passed["stage_d_judgement_ready"] is True
    assert passed["unresolved_cell_count"] == 0


def test_v2_reports_unresolved_cells_without_using_them_as_a_gate():
    result = _v2_evaluate(_v2_base(unresolved_cells=True))
    assert result["unresolved_cell_count"] == 2
    assert result["stage_d_judgement_ready"] is True
    assert "mandatory_cells_resolved" not in result["judgement_checks"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("unresolved_mandatory_cell_count", 99),
        ("unresolved_mandatory_cell_coordinate_hash", "stale-coordinate-hash"),
    ],
)
def test_v2_inventory_receipt_rejects_stale_coordinate_count_or_hash(field, value):
    stage_c = _v2_base(unresolved_cells=True)
    stage_c.pop("snapshot_id")
    stage_c.pop("content_hash")
    stage_c["investigation_state"]["material_gap_inventory_receipt"][field] = value
    result = _v2_evaluate(_seal_revision(stage_c))
    assert result["assessability_checks"]["material_gap_inventory_receipted"] is False
    assert result["stage_d_assessable"] is False


def test_v2_inventory_cannot_hide_unresolved_cells_with_an_empty_gap_list():
    stage_c = _v2_base(unresolved_cells=True)
    stage_c.pop("snapshot_id")
    stage_c.pop("content_hash")
    state = stage_c["investigation_state"]
    state["material_gaps"] = []
    state["downstream_questions"] = []
    state["material_gap_inventory_receipt"] = _inventory_receipt(stage_c, [], dispositions=[])
    result = _v2_evaluate(_seal_revision(stage_c))
    assert result["unresolved_cell_count"] == 2
    assert result["assessability_checks"]["material_gap_inventory_receipted"] is False


def test_v2_empty_gap_inventory_can_pass_only_with_complete_coordinate_dispositions():
    stage_c = _v2_base(unresolved_cells=True)
    stage_c.pop("snapshot_id")
    stage_c.pop("content_hash")
    state = stage_c["investigation_state"]
    state["material_gaps"] = []
    state["downstream_questions"] = []
    state["material_gap_inventory_receipt"] = _inventory_receipt(stage_c, [])
    result = evaluate_stage_c_readiness_v2(_seal_revision(stage_c))
    assert result["unresolved_cell_count"] == 2
    assert result["assessability_checks"]["material_gap_inventory_receipted"] is True
    assert result["stage_d_assessable"] is True


@pytest.mark.parametrize(
    ("field", "value", "failed_check"),
    [
        ("comparative_coverage_receipt", {
            "contract_version": "stage_c_comparative_coverage_receipt.v1", "comparable_coverage": False,
            "strong_comparative_claims_coverage_passed": False,
        }, "comparable_coverage_and_strong_claim_floors_receipted"),
        ("field_stability_receipt", {
            "contract_version": "stage_c_field_stability_receipt.v1", "status": "unstable",
        }, "credible_field_stability_receipted"),
        ("reorientation_checkpoints", [], "latest_reorientation_checkpoint_recommends_stop"),
    ],
)
def test_v2_judgement_readiness_requires_coverage_stability_and_stop_posture(field, value, failed_check):
    stage_c = _v2_base()
    result = _v2_evaluate(stage_c, **{field: value})
    assert result["stage_d_assessable"] is True
    assert result["stage_d_judgement_ready"] is False
    assert result["judgement_checks"][failed_check] is False


def test_v2_prior_stability_receipt_requires_explicit_trusted_prior_snapshot():
    stage_c = _v2_base()
    coverage, stability, checkpoints, _prior = _v2_receipts(stage_c)
    result = evaluate_stage_c_readiness_v2(
        stage_c, comparative_coverage_receipt=coverage, field_stability_receipt=stability,
        reorientation_checkpoints=checkpoints,
    )
    assert result["judgement_checks"]["credible_field_stability_receipted"] is False
    assert any("explicit trusted prior Stage C snapshot" in error
               for error in result["blockers"]["invalid_v2_readiness_receipts"])


def test_v2_allows_no_responsible_judgement_checkpoint_without_assessability():
    stage_c = _v2_base()
    stage_c.pop("snapshot_id")
    stage_c.pop("content_hash")
    stage_c["buyer_frame"]["items"] = []
    stage_c["investigation_state"]["receipts"] = [{"receipt_id": "R-terminal"}]
    stage_c = _seal_revision(stage_c)
    coverage, stability, _checkpoints, prior = _v2_receipts(stage_c)
    checkpoint = {
        "contract_version": "stage_c_reorientation_checkpoint.v1",
        **{key: stage_c[key] for key in ("board_id", "snapshot_id", "content_hash", "revision")},
        "recommended_action": "stop_no_responsible_judgement",
        "material_changes": ["The public source route is blocked."],
        "active_question_id": "Q-stop", "active_route": "bounded_fixture_route",
        "alternative_question_or_route": "No public route remains within the declared ceiling.",
        "source_availability": "blocked",
        "expected_decision_effect": "Record an evidence-environment boundary only.",
        "diminishing_return_evidence": "The cited route receipt is blocked.",
        "resource_budget": {"source_fetches": 1}, "resource_usage": {"source_fetches": 1},
        "rationale": "The evidence environment cannot support a responsible buyer judgement.",
        "supporting_canonical_ids": ["Q-stop"], "terminal_basis": "source_blocked",
        "terminal_canonical_blocker_ids": ["Q-stop"], "terminal_receipt_ids": ["R-terminal"],
        "no_viable_material_source_route_within_ceiling": True,
        "terminal_reason": "The cited blocker and receipt establish that the remaining material source is blocked.",
    }
    result = evaluate_stage_c_readiness_v2(
        stage_c, comparative_coverage_receipt=coverage, field_stability_receipt=stability,
        reorientation_checkpoints=[checkpoint], prior_stage_c=prior,
        prior_plausibly_capable_supplier_ids=[],
    )
    assert result["stage_d_assessable"] is False
    assert result["judgement_checks"]["latest_reorientation_checkpoint_recommends_stop"] is True
    assert not any(error.startswith("reorientation_checkpoint:")
                   for error in result["blockers"]["invalid_v2_readiness_receipts"])


def test_v1_evaluator_is_unchanged_and_v2_does_not_reinterpret_old_artifacts():
    legacy = _base(ready=True)
    assert evaluate_stage_c_readiness(legacy)["ready_for_stage_d"] is True
    v2 = evaluate_stage_c_readiness_v2(legacy)
    assert v2["contract_version"] == "stage_c_stop_readiness.v2"
    assert v2["stage_d_assessable"] is False
    assert v2["assessability_checks"]["material_gap_inventory_receipted"] is False


def test_v2_freeze_allows_honest_unresolved_cells_without_reinterpreting_v1_handoffs():
    stage_c = _v2_base(unresolved_cells=True)
    coverage, stability, checkpoints, prior = _v2_receipts(stage_c)
    assert evaluate_stage_c_readiness(stage_c)["ready_for_stage_d"] is False
    frozen, evaluation = freeze_stage_c_for_stage_d_v2(
        stage_c, comparative_coverage_receipt=coverage, field_stability_receipt=stability,
        reorientation_checkpoints=checkpoints, prior_stage_c=prior,
        prior_plausibly_capable_supplier_ids=[], created_at="2026-07-13T12:30:00Z",
    )
    assert evaluation["stage_d_assessable"] is True
    assert frozen["terminal_state"]["status"] == "ready_for_stage_d_assessment"
    assert frozen["terminal_state"]["freeze_receipt"]["contract_version"] == "stage_c_freeze_receipt.v2"
    with pytest.raises(ValueError, match="v1 freeze receipt"):
        build_stage_d_handoff(frozen)
    handoff = build_stage_d_handoff_v2(frozen, evaluation, created_at="2026-07-13T12:31:00Z")
    assert handoff["terminal_status"] == "ready_for_stage_d_assessment"
    assert validate_stage_d_handoff_v2(frozen, handoff, evaluation) == handoff


def test_generic_stage_c_child_is_rejected_from_a_frozen_terminal_parent():
    frozen, _ = freeze_stage_c_for_stage_d(_base(ready=True), created_at="2026-07-13T12:00:00Z")
    with pytest.raises(ValueError, match="typed Stage D-authorised continuation"):
        _next_revision(frozen, created_at="2026-07-13T12:01:00Z", stage="unsafe_generic_child")


def test_v2_posture_contracts_bind_exact_coordinates_and_forbid_target_selection():
    stage_c = _v2_base()
    gap = _v2_gap()
    with pytest.raises(ValueError, match="frozen field"):
        invalid_coordinate = copy.deepcopy(gap)
        invalid_coordinate["coordinates"]["supplier_id"] = 999
        validate_material_gap(stage_c, invalid_coordinate)

    normalized_gap = validate_material_gap(stage_c, gap)
    invalid_question = _v2_question()
    invalid_question["outreach_target_selection_prohibited"] = False
    with pytest.raises(ValueError, match="outreach_target_selection_prohibited"):
        validate_downstream_question(
            stage_c, invalid_question, known_gaps={normalized_gap["gap_id"]: normalized_gap},
        )

    misleading_alias = _v2_question()
    misleading_alias["opportunity_neutral"] = True
    with pytest.raises(ValueError, match="opportunity_neutral is not a supported"):
        validate_downstream_question(
            stage_c, misleading_alias, known_gaps={normalized_gap["gap_id"]: normalized_gap},
        )

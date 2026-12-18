#!/usr/bin/env python3
"""Deterministic Stage C stop-readiness, freeze and Stage D handoff.

This is deliberately model-free.  It does not decide which supplier a buyer would
choose; it proves whether the frozen Stage C record is responsible enough for Stage D
to make that judgement, or records why it is not.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Mapping

from active_board_stage_c import TERMINAL_STATUSES, _hash, _next_revision, _seal_revision
from active_board_stage_c_postures import (
    PRIVATE_POSTURES,
    validate_downstream_questions,
    validate_material_gaps,
)
from active_board_stage_c_readiness_receipts import (
    validate_comparative_coverage_receipt,
    validate_field_stability_receipt,
    validate_reorientation_checkpoint,
)


READINESS_VERSION = "stage_c_stop_readiness.v1"
READINESS_V2_VERSION = "stage_c_stop_readiness.v2"
FREEZE_VERSION = "stage_c_freeze_receipt.v1"
FREEZE_V2_VERSION = "stage_c_freeze_receipt.v2"
HANDOFF_VERSION = "stage_c_stage_d_handoff.v1"
NON_READY_TERMINALS = TERMINAL_STATUSES - {"ready_for_stage_d"}

RESOLVED_QUESTION_STATES = {
    "answered", "source_blocked", "exhausted", "superseded", "no_longer_material",
}
UNRESOLVED_CELL_STATES = {"", "unknown", "unresolved", "not_started", "pending"}
SETTLED_EDGE_STATES = {"settled", "supported"}
CELL_DISPOSITIONS = {
    "covered_by_gap", "not_material", "not_applicable", "source_blocked",
    "publicly_supported", "publicly_contradicted",
}


def unresolved_mandatory_cell_coordinates(stage_c: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the canonical unresolved mandatory-cell coordinate set for v2 receipts."""
    coordinates = []
    suppliers = list((stage_c.get("frozen_field") or {}).get("supplier_ids") or [])
    for row in (stage_c.get("field_state") or {}).get("requirement_rows") or []:
        if row.get("mandatory") is not True:
            continue
        row_id = str(row.get("row_id") or "")
        if not row_id:
            continue
        for supplier_id in suppliers:
            cell = (row.get("cells") or {}).get(str(supplier_id))
            status = str((cell or {}).get("status") or "")
            if cell is None or status in UNRESOLVED_CELL_STATES:
                coordinates.append({"row_id": row_id, "supplier_id": int(supplier_id)})
    return sorted(coordinates, key=lambda item: (item["row_id"], item["supplier_id"]))


def material_gap_inventory_coordinate_hash(coordinates: list[Mapping[str, Any]]) -> str:
    """Content-hash a canonical mandatory-cell coordinate set for inventory binding."""
    normalized = sorted(
        [{"row_id": str(item.get("row_id") or ""), "supplier_id": int(item["supplier_id"])} for item in coordinates],
        key=lambda item: (item["row_id"], item["supplier_id"]),
    )
    return _hash(normalized, 32)


def _v2_provenance_complete_or_limited(stage_c: Mapping[str, Any]) -> bool:
    """Accept explicit complete, blocked, or partial authoritative provenance."""
    provenance = [
        item for item in ((stage_c.get("investigation_state") or {}).get("evidence_structures") or [])
        if item.get("structure_type") == "opportunity_provenance"
    ]
    if not provenance:
        return False
    status_receipts = {
        str(item.get("opportunity_provenance_structure_id")): item
        for item in ((stage_c.get("investigation_state") or {}).get("receipts") or [])
        if item.get("contract_version") == "stage_c_opportunity_provenance_status.v1"
    }
    for item in provenance:
        computed = item.get("computed_values") or {}
        coverage = item.get("coverage") or {}
        status = str(computed.get("authoritative_enrichment_status") or coverage.get("status") or "").lower()
        if not status:
            receipt = status_receipts.get(str(item.get("structure_id") or "")) or {}
            status = str(receipt.get("authoritative_enrichment_status") or "").lower()
        if status not in {"complete", "blocked", "partial", "partial_blocked"}:
            return False
    return True


def _v2_supplier_posture_blockers(stage_c: Mapping[str, Any]) -> tuple[list[Any], list[str]]:
    suppliers = list((stage_c.get("frozen_field") or {}).get("supplier_ids") or [])
    state = stage_c.get("investigation_state") or {}
    by_supplier = {
        int(item.get("supplier_id")): item for item in ((stage_c.get("field_state") or {}).get("suppliers") or [])
        if item.get("supplier_id") is not None
    }
    postures: dict[int, bool] = {int(supplier_id): False for supplier_id in suppliers}
    temporal_missing: list[str] = []
    understandings = list(state.get("board_understandings") or [])
    superseded = {
        str(item.get("supersedes_understanding_id"))
        for item in understandings if item.get("supersedes_understanding_id")
    }
    for item in understandings:
        if str(item.get("understanding_id") or "") in superseded:
            continue
        if item.get("understanding_type") not in {"capability_posture", "field_pattern"}:
            continue
        supplier_id = (item.get("subjects") or {}).get("supplier_id")
        if supplier_id is None or int(supplier_id) not in postures:
            continue
        status = str(item.get("epistemic_status") or "")
        temporal = item.get("temporal_posture") or {}
        evidence_based = bool(
            item.get("supporting_evidence_ids") or item.get("supporting_structure_ids")
            or item.get("supporting_understanding_ids")
        )
        classified_boundary = status in {"source_blocked", "challenged"}
        if status not in {"", "proposed", "superseded", "retired_immaterial"} and (evidence_based or classified_boundary):
            postures[int(supplier_id)] = True
            if not any(value not in (None, "", [], {}) for value in temporal.values()):
                temporal_missing.append(str(item.get("understanding_id") or supplier_id))
    for supplier_id, supplier in by_supplier.items():
        if supplier_id in postures and str(supplier.get("capability_state") or "") in {
            "source_blocked", "classified_boundary", "not_applicable",
        }:
            postures[supplier_id] = True
    return [supplier_id for supplier_id, present in postures.items() if not present], temporal_missing


def _v2_unsupported_transition_ids(stage_c: Mapping[str, Any]) -> list[str]:
    """Reject only explicit unsupported judgement-like transitions in the held state."""
    bad: list[str] = []
    boundary = stage_c.get("boundary") or {}
    if boundary.get("ranking_or_selection_performed") is True:
        bad.append("boundary:ranking_or_selection_performed")
    state = stage_c.get("investigation_state") or {}
    for item in state.get("board_understandings") or []:
        if item.get("requirement_satisfaction") is True and not item.get("satisfaction_receipt"):
            bad.append(str(item.get("understanding_id") or "understanding:satisfaction"))
        if item.get("negative_conclusion") is True and not (
            item.get("supporting_evidence_ids") or item.get("supporting_structure_ids")
        ):
            bad.append(str(item.get("understanding_id") or "understanding:negative"))
    for edge in state.get("candidate_edges") or []:
        if str(edge.get("status") or "") in SETTLED_EDGE_STATES:
            coverage = edge.get("comparative_coverage") or edge.get("coverage") or {}
            if coverage.get("floor_passed") is not True:
                bad.append(str(edge.get("edge_id") or edge.get("understanding_id") or "edge"))
    return bad


def _v2_gap_inventory_receipted(
    state: Mapping[str, Any], gaps: list[Mapping[str, Any]],
    unresolved_coordinates: list[Mapping[str, Any]],
) -> bool:
    receipt = state.get("material_gap_inventory_receipt") or {}
    gap_ids = {str(gap["gap_id"]) for gap in gaps}
    if not (
        receipt.get("contract_version") == "stage_c_material_gap_inventory.v1"
        and receipt.get("status") == "complete"
        and receipt.get("classification_complete") is True
        and sorted(str(value) for value in receipt.get("gap_ids") or []) == sorted(gap_ids)
        and receipt.get("unresolved_mandatory_cell_count") == len(unresolved_coordinates)
        and receipt.get("unresolved_mandatory_cell_coordinate_hash")
        == material_gap_inventory_coordinate_hash(unresolved_coordinates)
    ):
        return False
    dispositions = receipt.get("unresolved_mandatory_cell_dispositions")
    if not isinstance(dispositions, list) or len(dispositions) != len(unresolved_coordinates):
        return False
    expected = {(item["row_id"], item["supplier_id"]) for item in unresolved_coordinates}
    seen: set[tuple[str, int]] = set()
    gap_by_id = {str(gap["gap_id"]): gap for gap in gaps}
    for item in dispositions:
        if not isinstance(item, Mapping):
            return False
        try:
            coordinate = (str(item.get("row_id") or ""), int(item["supplier_id"]))
        except (KeyError, TypeError, ValueError):
            return False
        if coordinate not in expected or coordinate in seen:
            return False
        seen.add(coordinate)
        disposition = str(item.get("disposition") or "")
        if disposition not in CELL_DISPOSITIONS:
            return False
        if disposition == "covered_by_gap":
            gap = gap_by_id.get(str(item.get("gap_id") or ""))
            if gap is None:
                return False
            coordinates = gap.get("coordinates") or {}
            if (str(coordinates.get("row_id") or ""), coordinates.get("supplier_id")) != coordinate:
                return False
        elif item.get("gap_id") not in (None, ""):
            return False
    return seen == expected


def evaluate_stage_c_readiness_v2(
    stage_c: Mapping[str, Any], *, comparative_coverage_receipt: Mapping[str, Any] | None = None,
    field_stability_receipt: Mapping[str, Any] | None = None,
    reorientation_checkpoints: list[Mapping[str, Any]] | None = None,
    reorientation_packet: Mapping[str, Any] | None = None,
    prior_stage_c: Mapping[str, Any] | None = None,
    prior_plausibly_capable_supplier_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Evaluate the new neutral-judgement handoff contract without changing v1.

    V2 is intentionally opt-in: a v1 artifact with no v2 gap inventory is reported
    as not v2-assessable, rather than being reinterpreted as a failed or complete v2
    investigation.
    """
    state = stage_c.get("investigation_state") or {}
    rows = list((stage_c.get("field_state") or {}).get("requirement_rows") or [])
    unresolved_coordinates = unresolved_mandatory_cell_coordinates(stage_c)
    unresolved_cells = []
    for coordinate in unresolved_coordinates:
        cell = next(
            (row for row in rows if str(row.get("row_id") or "") == coordinate["row_id"]), {}
        )
        value = ((cell.get("cells") or {}).get(str(coordinate["supplier_id"])) or {})
        unresolved_cells.append({**coordinate, "status": str(value.get("status") or "") or "missing"})

    gap_errors: list[str] = []
    try:
        gaps = validate_material_gaps(stage_c, state.get("material_gaps") or [])
    except ValueError as exc:
        gaps = []
        gap_errors.append(str(exc))
    try:
        questions = validate_downstream_questions(
            stage_c, state.get("downstream_questions") or [], gaps=gaps,
        ) if not gap_errors else []
    except ValueError as exc:
        questions = []
        gap_errors.append(str(exc))
    questions_by_gap: dict[str, list[Mapping[str, Any]]] = {}
    for question in questions:
        questions_by_gap.setdefault(str(question["gap_id"]), []).append(question)

    critical_gaps = [gap for gap in gaps if gap["materiality"] in {"critical", "mandatory"}]
    missing_supplier_postures, temporal_missing = _v2_supplier_posture_blockers(stage_c)
    buyer_items = list((stage_c.get("buyer_frame") or {}).get("items") or [])
    buyer_frame_typed = bool(buyer_items) and any(
        item.get("item_type") == "binding_requirement" for item in buyer_items
    )
    unsupported = _v2_unsupported_transition_ids(stage_c)
    gap_inventory = not gap_errors and _v2_gap_inventory_receipted(
        state, gaps, unresolved_coordinates,
    )
    assessability_checks = {
        "authoritative_opportunity_provenance_complete_blocked_or_partial": _v2_provenance_complete_or_limited(stage_c),
        "typed_buyer_frame_present": buyer_frame_typed,
        "supplier_capability_posture_or_classified_boundary_present": not missing_supplier_postures,
        "supplier_capability_postures_have_temporal_basis": not temporal_missing,
        "material_gap_inventory_receipted": gap_inventory,
        "critical_gaps_classified_with_proof_route": not gap_errors,
        "no_unsupported_negative_satisfaction_edge_or_ranking_transition": not unsupported,
        "immutable_evidence_revision_and_trail_lineage_present": bool(state.get("trail")) and bool(stage_c.get("snapshot_id")),
    }
    critical_not_ready: list[str] = []
    private_without_downstream: list[str] = []
    for gap in critical_gaps:
        if gap["status"] == "resolved":
            continue
        linked_questions = questions_by_gap.get(gap["gap_id"], [])
        if gap["status"] == "exhausted" and linked_questions:
            continue
        if gap["investigation_posture"] in PRIVATE_POSTURES:
            private_without_downstream.append(gap["gap_id"])
        critical_not_ready.append(gap["gap_id"])
    receipt_errors: list[str] = []
    try:
        comparative_receipt = validate_comparative_coverage_receipt(
            stage_c, comparative_coverage_receipt or {},
        )
    except ValueError as exc:
        comparative_receipt = None
        receipt_errors.append(f"comparative_coverage_receipt: {exc}")
    try:
        stability_receipt = validate_field_stability_receipt(
            stage_c, field_stability_receipt or {},
            prior_stage_c=prior_stage_c,
            prior_plausibly_capable_supplier_ids=prior_plausibly_capable_supplier_ids,
        )
    except ValueError as exc:
        stability_receipt = None
        receipt_errors.append(f"field_stability_receipt: {exc}")

    stage_d_assessable = all(assessability_checks.values())
    checkpoints = reorientation_checkpoints or []
    checkpoint = checkpoints[-1] if isinstance(checkpoints, list) and checkpoints else None
    valid_stop_checkpoint = False
    if checkpoint is None:
        receipt_errors.append("reorientation_checkpoint: missing latest checkpoint")
    else:
        try:
            if checkpoint.get("contract_version") == "stage_c_reorientation_checkpoint.v2":
                from active_board_stage_c_reorientation import validate_reorientation_checkpoint_v2
                if reorientation_packet is None:
                    raise ValueError("reorientation checkpoint v2 requires its exact packet sidecar")
                normalized_checkpoint = validate_reorientation_checkpoint_v2(
                    stage_c, checkpoint, packet=reorientation_packet,
                )
                declared = normalized_checkpoint.get("readiness_inputs") or {}
                exact = {
                    "stage_d_assessable": stage_d_assessable,
                    "comparative_coverage_adequate": bool(comparative_receipt and comparative_receipt["status"] == "adequate"),
                    "field_stable": bool(stability_receipt and stability_receipt["status"] == "stable"),
                }
                if declared != exact:
                    raise ValueError("reorientation checkpoint v2 readiness inputs do not match current exact sidecars")
            else:
                normalized_checkpoint = validate_reorientation_checkpoint(
                    stage_c, checkpoint,
                    stage_d_assessable=stage_d_assessable,
                    comparative_coverage_adequate=bool(comparative_receipt and comparative_receipt["status"] == "adequate"),
                    field_stable=bool(stability_receipt and stability_receipt["status"] == "stable"),
                )
            valid_stop_checkpoint = normalized_checkpoint["recommended_action"] in {
                "stop_for_stage_d_assessment", "stop_no_responsible_judgement",
            }
        except ValueError as exc:
            receipt_errors.append(f"reorientation_checkpoint: {exc}")

    judgement_checks = {
        "stage_d_assessable": stage_d_assessable,
        "comparable_coverage_and_strong_claim_floors_receipted": bool(comparative_receipt and comparative_receipt["status"] == "adequate"),
        "credible_field_stability_receipted": bool(stability_receipt and stability_receipt["status"] == "stable"),
        "critical_gaps_resolved_or_exhausted_with_downstream_proof": not critical_not_ready,
        "private_or_bidder_critical_gaps_have_downstream_proof_definition": not private_without_downstream,
        "latest_reorientation_checkpoint_recommends_stop": valid_stop_checkpoint,
        "route_resource_ceilings_and_remaining_uncertainties_explicit": gap_inventory and not gap_errors,
    }
    judgement_ready = all(judgement_checks.values())
    blockers = {
        "invalid_v2_contracts": gap_errors,
        "invalid_v2_readiness_receipts": receipt_errors,
        "missing_supplier_posture_ids": missing_supplier_postures,
        "understanding_ids_missing_temporal_basis": temporal_missing,
        "unsupported_transition_ids": unsupported,
        "critical_gap_ids_not_judgement_ready": critical_not_ready,
        "private_gap_ids_without_downstream_proof": private_without_downstream,
        "unresolved_cells_honesty_metric": unresolved_cells,
    }
    return {
        "contract_version": READINESS_V2_VERSION,
        "board_id": stage_c.get("board_id"),
        "stage_c_snapshot_id": stage_c.get("snapshot_id"),
        "stage_c_content_hash": stage_c.get("content_hash"),
        "stage_c_revision": stage_c.get("revision"),
        "stage_d_assessable": stage_d_assessable,
        "stage_d_judgement_ready": judgement_ready,
        "unresolved_cell_count": len(unresolved_cells),
        "unresolved_cells": unresolved_cells,
        "assessability_checks": assessability_checks,
        "judgement_checks": judgement_checks,
        "blockers": blockers,
        "evaluation_hash": _hash([
            assessability_checks, judgement_checks, blockers, stage_c.get("snapshot_id"),
        ], 32),
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _active(items: list[Mapping[str, Any]], state_field: str) -> list[Mapping[str, Any]]:
    return [item for item in items if str(item.get(state_field) or "") not in {
        "superseded", "retired_immaterial", "no_longer_material",
    }]


def evaluate_stage_c_readiness(stage_c: Mapping[str, Any]) -> dict[str, Any]:
    """Return a complete, reproducible readiness receipt without changing state."""
    state = stage_c.get("investigation_state") or {}
    terminal = stage_c.get("terminal_state") or {}
    suppliers = list((stage_c.get("frozen_field") or {}).get("supplier_ids") or [])
    rows = list((stage_c.get("field_state") or {}).get("requirement_rows") or [])
    mandatory_rows = [row for row in rows if row.get("mandatory") is True]
    uncertainties = _active(list(state.get("uncertainties") or []), "status")
    understandings = _active(list(state.get("board_understandings") or []), "epistemic_status")
    edges = _active(list(state.get("candidate_edges") or []), "status")

    unresolved_cells = []
    for row in mandatory_rows:
        cells = row.get("cells") or {}
        for supplier_id in suppliers:
            cell = cells.get(str(supplier_id))
            status = str((cell or {}).get("status") or "")
            if cell is None or status in UNRESOLVED_CELL_STATES:
                unresolved_cells.append({"row_id": row.get("row_id"), "supplier_id": supplier_id,
                                         "status": status or "missing"})

    unresolved_questions = [
        str(item.get("question_id")) for item in uncertainties
        if str(item.get("status") or "") not in RESOLVED_QUESTION_STATES
        and (item.get("priority") in {"high", "load_bearing"}
             or item.get("expected_decision_value") in {"high", "material"}
             or item.get("why_material"))
    ]
    terminal_material_questions = [
        str(value) for value in terminal.get("material_unresolved_questions") or []
        if str(value)
    ]
    unresolved_questions = list(dict.fromkeys([*unresolved_questions, *terminal_material_questions]))
    supplier_posture = set()
    temporal_missing = []
    for item in understandings:
        subjects = item.get("subjects") or {}
        supplier_id = subjects.get("supplier_id")
        if supplier_id in suppliers and item.get("understanding_type") in {
            "capability_posture", "requirement_posture", "delivery_posture",
        }:
            supplier_posture.add(supplier_id)
            temporal = item.get("temporal_posture") or {}
            if not temporal or not any(value not in (None, "", [], {}) for value in temporal.values()):
                temporal_missing.append(str(item.get("understanding_id")))
    missing_supplier_postures = [value for value in suppliers if value not in supplier_posture]

    unsettled_edges = []
    for edge in edges:
        if str(edge.get("status") or "") in SETTLED_EDGE_STATES:
            coverage = edge.get("comparative_coverage") or edge.get("coverage") or {}
            if coverage.get("floor_passed") is not True:
                unsettled_edges.append(str(edge.get("edge_id") or edge.get("understanding_id")))

    budgets = state.get("budgets") or {}
    budget_complete = str(budgets.get("status") or "") in {"complete", "exhausted", "closed"}
    provenance = [item for item in state.get("evidence_structures") or []
                  if item.get("structure_type") == "opportunity_provenance"]
    def provenance_is_receipted(item: Mapping[str, Any]) -> bool:
        computed = item.get("computed_values") or {}
        coverage = item.get("coverage") or {}
        explicit = str(computed.get("authoritative_enrichment_status")
                       or coverage.get("status") or "").lower()
        if explicit in {"complete", "blocked", "partial_blocked"}:
            return True
        # Early v1 provenance structures predate the explicit aggregate status.  An
        # authoritative release reference plus fully-known core-field coverage is
        # the replayable equivalent; mere notice metadata without that receipt is not.
        core = [value for value in coverage.values() if isinstance(value, Mapping)]
        return bool(computed.get("official_release_source_refs")) and bool(core) and all(
            value.get("known") is True for value in core
        )

    provenance_complete = bool(provenance) and all(provenance_is_receipted(item) for item in provenance)
    buyer_items = list((stage_c.get("buyer_frame") or {}).get("items") or [])
    open_load_bearing_buyer_items = [
        str(item.get("buyer_frame_id")) for item in buyer_items
        if item.get("item_type") == "open_question" and item.get("materiality") == "load_bearing"
    ]
    buyer_frame_adequate = bool(buyer_items) and not open_load_bearing_buyer_items and any(
        item.get("item_type") == "binding_requirement" for item in buyer_items
    )

    checks = {
        "authoritative_opportunity_provenance_complete_or_blocked": provenance_complete,
        "buyer_frame_adequate": buyer_frame_adequate,
        "every_supplier_has_capability_posture": not missing_supplier_postures,
        "mandatory_cells_resolved_or_source_blocked": not unresolved_cells,
        "load_bearing_unknowns_resolved_or_receipted": not unresolved_questions,
        "settled_edges_pass_coverage_floor": not unsettled_edges,
        "capability_conclusions_have_temporal_basis": not temporal_missing,
        "budgets_and_coverage_complete": budget_complete,
        "immutable_trail_present": bool(state.get("trail")) and bool(stage_c.get("snapshot_id")),
    }
    blockers = {
        "missing_supplier_posture_ids": missing_supplier_postures,
        "unresolved_mandatory_cells": unresolved_cells,
        "unresolved_material_question_ids": unresolved_questions,
        "settled_edge_ids_below_floor": unsettled_edges,
        "understanding_ids_missing_temporal_basis": temporal_missing,
        "open_load_bearing_buyer_frame_ids": open_load_bearing_buyer_items,
    }
    ready = all(checks.values())
    return {
        "contract_version": READINESS_VERSION,
        "board_id": stage_c.get("board_id"),
        "stage_c_snapshot_id": stage_c.get("snapshot_id"),
        "stage_c_content_hash": stage_c.get("content_hash"),
        "stage_c_revision": stage_c.get("revision"),
        "ready_for_stage_d": ready,
        "checks": checks,
        "blockers": blockers,
        "existing_terminal_status": terminal.get("status"),
        "evaluation_hash": _hash([checks, blockers, stage_c.get("snapshot_id")], 32),
    }


def freeze_stage_c_for_stage_d(
    stage_c: Mapping[str, Any], *, created_at: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Freeze a ready revision and return it with an exact-identity Stage D handoff."""
    readiness = evaluate_stage_c_readiness(stage_c)
    if not readiness["ready_for_stage_d"]:
        failed = [key for key, value in readiness["checks"].items() if not value]
        raise ValueError("Stage C is not ready for Stage D: " + ", ".join(failed))
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="frozen_for_stage_d")
    revised["status"] = "ready_for_stage_d"
    revised["terminal_state"]["status"] = "ready_for_stage_d"
    revised["terminal_state"]["material_unresolved_questions"] = []
    revised["terminal_state"]["readiness_checks"] = copy.deepcopy(readiness["checks"])
    receipt = {
        "receipt_id": "SCF-" + _hash([stage_c.get("snapshot_id"), readiness["evaluation_hash"], created_at], 16),
        "contract_version": FREEZE_VERSION,
        "evaluated_snapshot_id": stage_c.get("snapshot_id"),
        "evaluated_content_hash": stage_c.get("content_hash"),
        "readiness_evaluation_hash": readiness["evaluation_hash"],
        "status": "frozen_for_stage_d",
        "model_calls": 0,
        "created_at": created_at,
    }
    revised["terminal_state"]["freeze_receipt"] = receipt
    revised["investigation_state"].setdefault("receipts", []).append(receipt)
    revised["investigation_state"].setdefault("trail", []).append({
        "trail_id": "CTL-" + _hash([receipt["receipt_id"], revised["revision"]], 16),
        "event": "frozen_for_stage_d",
        "finding": "Deterministic readiness checks passed; the exact sealed Stage C revision is frozen for Stage D.",
        "source_refs": [receipt["receipt_id"], stage_c.get("snapshot_id")],
        "created_at": created_at,
    })
    frozen = _seal_revision(revised)
    handoff = build_stage_d_handoff(frozen, created_at=created_at)
    return frozen, handoff


def freeze_stage_c_for_stage_d_v2(
    stage_c: Mapping[str, Any], *, comparative_coverage_receipt: Mapping[str, Any] | None = None,
    field_stability_receipt: Mapping[str, Any] | None = None,
    reorientation_checkpoints: list[Mapping[str, Any]] | None = None,
    reorientation_packet: Mapping[str, Any] | None = None,
    prior_stage_c: Mapping[str, Any] | None = None,
    prior_plausibly_capable_supplier_ids: list[int] | None = None,
    created_at: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Recompute v2 assessability and freeze an assessment-ready, not v1-ready, map.

    This intentionally does not reinterpret v1: the distinct terminal status and
    receipt make the v2 handoff the only valid consumer of this freeze.
    """
    readiness = evaluate_stage_c_readiness_v2(
        stage_c, comparative_coverage_receipt=comparative_coverage_receipt,
        field_stability_receipt=field_stability_receipt,
        reorientation_checkpoints=reorientation_checkpoints, reorientation_packet=reorientation_packet,
        prior_stage_c=prior_stage_c,
        prior_plausibly_capable_supplier_ids=prior_plausibly_capable_supplier_ids,
    )
    if readiness["stage_d_assessable"] is not True:
        failed = [key for key, value in readiness["assessability_checks"].items() if not value]
        raise ValueError("Stage C is not v2-assessable for Stage D: " + ", ".join(failed))
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="frozen_for_stage_d_assessment_v2")
    revised["status"] = "ready_for_stage_d_assessment"
    revised["terminal_state"]["status"] = "ready_for_stage_d_assessment"
    revised["terminal_state"]["readiness_checks"] = copy.deepcopy(readiness["assessability_checks"])
    readiness_tasks = [
        item for item in revised["investigation_state"].get("research_tasks") or []
        if item.get("task_kind") == "stage_c_stop_readiness_assessment" and item.get("status") == "queued"
    ]
    if len(readiness_tasks) > 1:
        raise ValueError("Stage C v2 freeze found multiple queued readiness tasks")
    if readiness_tasks:
        readiness_task = readiness_tasks[0]
        readiness_task.update({"status": "completed", "completed_in_revision": revised["revision"]})
        for question in revised["investigation_state"].get("uncertainties") or []:
            if question.get("question_id") == readiness_task.get("uncertainty_id"):
                question.update({
                    "status": "answered", "last_reassessed_revision": revised["revision"],
                    "current_posture": "Deterministic Stage C assessability passed; Stage D may judge sufficiency, issue one bounded return request or decline responsibly under the handoff permissions.",
                })
                break
    receipt = {
        "receipt_id": "SCF2-" + _hash([stage_c.get("snapshot_id"), readiness["evaluation_hash"], created_at], 16),
        "contract_version": FREEZE_V2_VERSION,
        "evaluated_snapshot_id": stage_c.get("snapshot_id"),
        "evaluated_content_hash": stage_c.get("content_hash"),
        "readiness_contract_version": READINESS_V2_VERSION,
        "readiness_evaluation_hash": readiness["evaluation_hash"],
        "stage_d_assessable": True,
        "stage_d_judgement_ready": readiness["stage_d_judgement_ready"],
        "comparative_coverage_receipt_id": (comparative_coverage_receipt or {}).get("receipt_id"),
        "field_stability_receipt_id": (field_stability_receipt or {}).get("receipt_id"),
        "reorientation_checkpoint_id": ((reorientation_checkpoints or [{}])[-1]).get("checkpoint_id"),
        "critical_gap_count": len(readiness["blockers"]["critical_gap_ids_not_judgement_ready"]),
        "status": "frozen_for_stage_d_assessment_v2", "model_calls": 0, "created_at": created_at,
    }
    revised["terminal_state"]["freeze_receipt"] = receipt
    revised["investigation_state"].setdefault("receipts", []).append(receipt)
    revised["investigation_state"].setdefault("trail", []).append({
        "trail_id": "CTL-" + _hash([receipt["receipt_id"], revised["revision"]], 16),
        "event": "frozen_for_stage_d_assessment_v2",
        "finding": "Deterministic readiness-v2 assessability passed; the exact sealed Stage C revision is frozen for Stage D sufficiency assessment.",
        "source_refs": [receipt["receipt_id"], stage_c.get("snapshot_id")], "created_at": created_at,
    })
    return _seal_revision(revised), readiness


def build_stage_d_handoff(
    stage_c: Mapping[str, Any], *, created_at: str | None = None,
) -> dict[str, Any]:
    """Build a handoff only for an already frozen, exactly identified snapshot."""
    terminal = stage_c.get("terminal_state") or {}
    receipt = terminal.get("freeze_receipt") or {}
    if terminal.get("status") not in TERMINAL_STATUSES or not receipt:
        raise ValueError("Stage D handoff requires a frozen terminal Stage C snapshot")
    if receipt.get("contract_version") != FREEZE_VERSION:
        raise ValueError("Stage D handoff v1 requires a v1 freeze receipt")
    created_at = created_at or receipt.get("created_at") or _now()
    handoff = {
        "contract_version": HANDOFF_VERSION,
        "handoff_id": "SCD-" + _hash([stage_c["snapshot_id"], stage_c["content_hash"]], 16),
        "board_id": stage_c["board_id"],
        "stage_c_snapshot_id": stage_c["snapshot_id"],
        "stage_c_content_hash": stage_c["content_hash"],
        "stage_c_revision": stage_c["revision"],
        "terminal_status": terminal["status"],
        "freeze_receipt_id": receipt["receipt_id"],
        "allowed_stage_d_outcome": (
            "buyer_judgement" if terminal["status"] == "ready_for_stage_d"
            else "no_responsible_buyer_judgement_only"
        ),
        "formal_buyer_judgement_included": False,
        "created_at": created_at,
    }
    return validate_stage_d_handoff(stage_c, handoff)


def finalize_stage_c_without_responsible_judgement(
    stage_c: Mapping[str, Any], *, terminal_status: str,
    reason: str, created_at: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Freeze an honest non-ready terminal and permit only a no-judgement Stage D outcome."""
    if terminal_status not in NON_READY_TERMINALS:
        raise ValueError("non-ready Stage C finalization requires a non-ready terminal status")
    if not str(reason or "").strip():
        raise ValueError("non-ready Stage C finalization requires an explicit reason")
    readiness = evaluate_stage_c_readiness(stage_c)
    if readiness["ready_for_stage_d"]:
        raise ValueError("a ready Stage C revision cannot be finalized as non-ready")
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="frozen_without_responsible_judgement")
    revised["status"] = terminal_status
    revised["terminal_state"]["status"] = terminal_status
    unresolved = list(readiness["blockers"]["unresolved_material_question_ids"])
    revised["terminal_state"]["material_unresolved_questions"] = unresolved
    revised["terminal_state"]["readiness_checks"] = copy.deepcopy(readiness["checks"])
    receipt = {
        "receipt_id": "SCF-" + _hash([stage_c.get("snapshot_id"), readiness["evaluation_hash"], terminal_status, created_at], 16),
        "contract_version": FREEZE_VERSION,
        "evaluated_snapshot_id": stage_c.get("snapshot_id"),
        "evaluated_content_hash": stage_c.get("content_hash"),
        "readiness_evaluation_hash": readiness["evaluation_hash"],
        "status": terminal_status,
        "reason": str(reason).strip(),
        "failed_checks": [key for key, value in readiness["checks"].items() if not value],
        "model_calls": 0,
        "created_at": created_at,
    }
    revised["terminal_state"]["freeze_receipt"] = receipt
    revised["investigation_state"].setdefault("receipts", []).append(receipt)
    revised["investigation_state"].setdefault("trail", []).append({
        "trail_id": "CTL-" + _hash([receipt["receipt_id"], revised["revision"]], 16),
        "event": "frozen_without_responsible_judgement",
        "finding": str(reason).strip(),
        "source_refs": [receipt["receipt_id"], stage_c.get("snapshot_id")],
        "created_at": created_at,
    })
    frozen = _seal_revision(revised)
    handoff = {
        "contract_version": HANDOFF_VERSION,
        "handoff_id": "SCD-" + _hash([frozen["snapshot_id"], frozen["content_hash"]], 16),
        "board_id": frozen["board_id"],
        "stage_c_snapshot_id": frozen["snapshot_id"],
        "stage_c_content_hash": frozen["content_hash"],
        "stage_c_revision": frozen["revision"],
        "terminal_status": terminal_status,
        "freeze_receipt_id": receipt["receipt_id"],
        "allowed_stage_d_outcome": "no_responsible_buyer_judgement_only",
        "formal_buyer_judgement_included": False,
        "created_at": created_at,
    }
    return frozen, handoff


def validate_stage_d_handoff(stage_c: Mapping[str, Any], handoff: Mapping[str, Any]) -> dict[str, Any]:
    """Require Stage D to consume the exact frozen snapshot, never mutable latest."""
    if handoff.get("contract_version") != HANDOFF_VERSION:
        raise ValueError("unsupported Stage D handoff contract")
    terminal = stage_c.get("terminal_state") or {}
    receipt = terminal.get("freeze_receipt") or {}
    expected = {
        "board_id": stage_c.get("board_id"), "stage_c_snapshot_id": stage_c.get("snapshot_id"),
        "stage_c_content_hash": stage_c.get("content_hash"), "stage_c_revision": stage_c.get("revision"),
        "terminal_status": terminal.get("status"), "freeze_receipt_id": receipt.get("receipt_id"),
    }
    if terminal.get("status") not in TERMINAL_STATUSES or not receipt:
        raise ValueError("Stage D handoff requires a frozen terminal Stage C snapshot")
    if receipt.get("contract_version") != FREEZE_VERSION:
        raise ValueError("Stage D handoff v1 requires a v1 freeze receipt")
    if any(handoff.get(key) != value for key, value in expected.items()):
        raise ValueError("Stage D handoff does not match exact frozen Stage C identity")
    if handoff.get("formal_buyer_judgement_included") is not False:
        raise ValueError("Stage C handoff cannot contain a formal buyer judgement")
    expected_outcome = (
        "buyer_judgement" if terminal.get("status") == "ready_for_stage_d"
        else "no_responsible_buyer_judgement_only"
    )
    if handoff.get("allowed_stage_d_outcome") != expected_outcome:
        raise ValueError("Stage D handoff outcome permission does not match terminal readiness")
    return copy.deepcopy(dict(handoff))


def build_stage_d_handoff_v2(stage_c: Mapping[str, Any], readiness_v2: Mapping[str, Any], *, created_at: str | None = None) -> dict[str, Any]:
    """Compatibility entry point for the additive v2 sufficiency handoff."""
    from active_board_stage_d import build_stage_d_handoff_v2 as _build
    return _build(stage_c, readiness_v2, created_at=created_at)


def validate_stage_d_handoff_v2(stage_c: Mapping[str, Any], handoff: Mapping[str, Any], readiness_v2: Mapping[str, Any]) -> dict[str, Any]:
    """Validate an additive v2 handoff without changing v1 replay semantics."""
    from active_board_stage_d import validate_stage_d_handoff_v2 as _validate
    return _validate(stage_c, handoff, readiness_v2)

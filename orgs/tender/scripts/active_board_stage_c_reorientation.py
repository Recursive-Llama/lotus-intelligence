#!/usr/bin/env python3
"""Full-field Stage C reorientation packets and guarded checkpoint sidecars.

This module is deliberately read-only.  It compiles the current investigation
frontier, route history, movement, source boundaries and resource posture into a
small full-field map.  A model may propose only continue/switch.  Stop actions are
derived from exact readiness sidecars, never from model prose.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[3] / "kernel"))
from flash_json import flash_json

from active_board_stage_c import _hash
from active_board_stage_c_context_compiler import validate_compiled_context
from active_board_stage_c_decision_packet import compute_revision_delta, validate_revision_pair
from active_board_stage_c_readiness_receipts import (
    validate_comparative_coverage_receipt,
    validate_field_stability_receipt,
)


PACKET_VERSION = "stage_c_full_field_reorientation_packet.v1"
CHECKPOINT_VERSION = "stage_c_reorientation_checkpoint.v2"
INDEX_VERSION = "stage_c_reorientation_sidecar_index.v1"
PLANNER_ATTEMPT_VERSION = "stage_c_planner_attempt_receipt.v1"

NON_TERMINAL_ACTIONS = {"continue_current_route", "switch_question_or_route"}
CHECKPOINT_ACTIONS = NON_TERMINAL_ACTIONS | {
    "await_guarded_proposal", "stop_for_stage_d_assessment",
    "stop_no_responsible_judgement",
}
SOURCE_AVAILABILITY = {
    "available", "blocked", "exhausted", "private_or_bidder_only", "unknown",
}
TERMINAL_TASK_STATES = {"answered", "completed", "source_blocked", "exhausted", "superseded", "cancelled"}
FORBIDDEN_WORDS = (
    "winner", "ranking", "ranked", "buyer should pick", "buyer should select",
    "select supplier", "not viable", "icp", "contactability", "outreach",
)
MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")


def _text(value: Any, label: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise ValueError(f"{label} is required")
    return value


def _identity(stage_c: Mapping[str, Any]) -> dict[str, Any]:
    values = {key: stage_c.get(key) for key in ("board_id", "snapshot_id", "content_hash", "revision")}
    if any(value in (None, "") for value in values.values()):
        raise ValueError("reorientation requires a sealed Stage C snapshot")
    return values


def _assert_stage_c_boundary(value: Any) -> None:
    if isinstance(value, Mapping):
        text = " ".join(str(value.get(key) or "") for key in ("rationale", "why_now", "expected_decision_effect")).lower()
        if any(word in text for word in FORBIDDEN_WORDS):
            raise ValueError("reorientation crosses the neutral Stage C boundary")
        for child in value.values():
            _assert_stage_c_boundary(child)
    elif isinstance(value, list):
        for child in value:
            _assert_stage_c_boundary(child)


def _route_fingerprint(value: Mapping[str, Any]) -> dict[str, Any]:
    cohort = sorted({int(item) for item in value.get("supplier_ids") or value.get("eligible_supplier_ids") or []})
    premise = {
        "candidate_id": str(value.get("candidate_id") or ""),
        "source_route": _text(value.get("source_route"), "source_route"),
        "question_id": str(value.get("question_id") or ""),
        "buyer_frame_ids": sorted(map(str, value.get("buyer_frame_ids") or [])),
        "requirement_row_ids": sorted(map(str, value.get("requirement_row_ids") or [])),
        "proof_test": _text(value.get("proof_test"), "proof_test"),
        "stop_condition": _text(value.get("stop_condition"), "stop_condition"),
    }
    return {
        "route": premise["source_route"], "question_id": premise["question_id"],
        "cohort_supplier_ids": cohort, "cohort_hash": _hash(cohort, 32),
        "source_premise_hash": _hash(premise, 32),
        "fingerprint": _hash([premise, cohort], 32),
    }


def build_planner_attempt_receipt(stage_c: Mapping[str, Any], planner_result: Mapping[str, Any]) -> dict[str, Any]:
    """Reduce a two-look planner artifact to a replayable, exact-snapshot receipt."""
    identity = _identity(stage_c)
    if planner_result.get("contract_version") != "stage_c_full_field_planner.v1":
        raise ValueError("planner attempt has an unsupported contract")
    trace = planner_result.get("planning_trace") or {}
    looks = []
    for name in ("first_look", "second_look"):
        raw = trace.get(name)
        if not isinstance(raw, Mapping) or not isinstance(raw.get("proposal"), Mapping):
            continue
        proposal = raw["proposal"]
        supplier_ids = sorted({int(item) for item in proposal.get("supplier_ids") or []})
        frozen = {int(item) for item in (stage_c.get("frozen_field") or {}).get("supplier_ids") or []}
        if not set(supplier_ids) <= frozen:
            raise ValueError("planner attempt leaves the frozen supplier field")
        fingerprint = _route_fingerprint(proposal)
        looks.append({
            "look": name, "context_id": _text(raw.get("context_id"), "planner context_id"),
            "candidate_id": _text(proposal.get("candidate_id"), "planner candidate_id"),
            **fingerprint,
            "requested_expansion_handles": sorted(map(str, raw.get("requested_expansion_handles") or [])),
            "status": _text(raw.get("status"), "planner look status"),
        })
    if not looks:
        raise ValueError("planner attempt contains no validated look")
    repeated = len(looks) > 1 and looks[-1]["fingerprint"] == looks[-2]["fingerprint"]
    same_expansion = repeated and looks[-1]["requested_expansion_handles"] == looks[-2]["requested_expansion_handles"]
    receipt = {
        "receipt_id": None, "contract_version": PLANNER_ATTEMPT_VERSION, **identity,
        "commit_status": _text(planner_result.get("commit_status"), "planner commit_status"),
        "terminal_status": str(planner_result.get("status") or ""),
        "error": str(planner_result.get("error") or ""), "looks": looks,
        "derived": {
            "same_route_premise_and_cohort_repeated": repeated,
            "same_expansion_requested_again": same_expansion,
            "canonical_write_performed": planner_result.get("commit_status") not in {"no_write", "rejected"},
        },
    }
    if receipt["derived"]["canonical_write_performed"]:
        raise ValueError("a committed planner result is not a no-write reorientation attempt")
    receipt["receipt_id"] = "PAR-" + _hash({key: value for key, value in receipt.items() if key != "receipt_id"}, 16)
    return receipt


def validate_planner_attempt_receipt(stage_c: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
    if receipt.get("contract_version") != PLANNER_ATTEMPT_VERSION:
        raise ValueError("invalid planner attempt receipt")
    if any(receipt.get(key) != value for key, value in _identity(stage_c).items()):
        raise ValueError("planner attempt receipt is stale")
    payload = copy.deepcopy(dict(receipt))
    supplied = payload.pop("receipt_id", None)
    if supplied != "PAR-" + _hash(payload, 16):
        raise ValueError("planner attempt receipt identity is invalid")
    if (receipt.get("derived") or {}).get("canonical_write_performed") is not False:
        raise ValueError("planner attempt receipt is not a no-write attempt")
    return copy.deepcopy(dict(receipt))


def _resource_ledger(ceiling: Mapping[str, Any], used: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(ceiling, Mapping) or not ceiling or set(ceiling) != set(used):
        raise ValueError("resource ceiling and used ledger must have identical non-empty units")
    normalized_ceiling, normalized_used, remaining = {}, {}, {}
    for unit in sorted(ceiling):
        maximum, consumed = ceiling[unit], used[unit]
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in (maximum, consumed)):
            raise ValueError("resource values must be non-negative integers")
        if consumed > maximum:
            raise ValueError("resource usage exceeds its declared ceiling")
        normalized_ceiling[str(unit)], normalized_used[str(unit)] = maximum, consumed
        remaining[str(unit)] = maximum - consumed
    return {"ceiling": normalized_ceiling, "used": normalized_used, "remaining": remaining}


def _frontier(stage_c: Mapping[str, Any]) -> dict[str, Any]:
    state = stage_c.get("investigation_state") or {}
    questions = [{
        "question_id": str(item.get("question_id")), "status": str(item.get("status") or ""),
        "scope": str(item.get("scope") or ""), "supplier_ids": list(item.get("supplier_ids") or []),
        "requirement_row_ids": list(item.get("requirement_row_ids") or []),
        "supersedes_question_id": item.get("supersedes_question_id"),
    } for item in state.get("uncertainties") or [] if str(item.get("status") or "") not in TERMINAL_TASK_STATES]
    tasks = [{
        "task_id": str(item.get("task_id")), "status": str(item.get("status") or ""),
        "task_kind": str(item.get("task_kind") or ""), "source_route": str(item.get("source_route") or ""),
        "uncertainty_id": str(item.get("uncertainty_id") or item.get("question_id") or ""),
        "supplier_ids": list(item.get("supplier_ids") or []),
    } for item in state.get("research_tasks") or [] if str(item.get("status") or "") not in TERMINAL_TASK_STATES]
    full_field = [item for item in tasks if item.get("task_kind") == "full_field_investigation_planning"]
    focus_question_id = str(full_field[-1].get("uncertainty_id") or "") if full_field else None
    return {"active_questions": questions, "active_tasks": tasks,
            "checkpoint_focus_question_id": focus_question_id}


def _normalized_route_lineage(stage_c: Mapping[str, Any], planner_attempts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    state = stage_c.get("investigation_state") or {}
    receipt_by_task: dict[str, list[str]] = {}
    for receipt in state.get("receipts") or []:
        task_id = str(receipt.get("task_id") or "")
        if task_id and receipt.get("receipt_id"):
            receipt_by_task.setdefault(task_id, []).append(str(receipt["receipt_id"]))
    lineage = []
    attempts: dict[str, int] = {}
    for task in state.get("research_tasks") or []:
        route = str(task.get("source_route") or task.get("task_kind") or "")
        if not route:
            continue
        fingerprint = _route_fingerprint({
            "candidate_id": task.get("task_kind"), "source_route": route,
            "question_id": task.get("uncertainty_id") or task.get("question_id"),
            "supplier_ids": task.get("supplier_ids") or [], "buyer_frame_ids": task.get("buyer_frame_ids") or [],
            "requirement_row_ids": task.get("requirement_row_ids") or [],
            "proof_test": task.get("proof_test") or "not_recorded",
            "stop_condition": task.get("stop_condition") or "not_recorded",
        })
        attempts[fingerprint["fingerprint"]] = attempts.get(fingerprint["fingerprint"], 0) + 1
        lineage.append({
            "task_id": str(task.get("task_id") or ""), **fingerprint,
            "result": str(task.get("status") or "unknown"),
            "receipt_ids": sorted(receipt_by_task.get(str(task.get("task_id") or ""), [])),
            "attempt": attempts[fingerprint["fingerprint"]],
        })
    for receipt in planner_attempts:
        for look in receipt.get("looks") or []:
            fingerprint = str(look["fingerprint"])
            attempts[fingerprint] = attempts.get(fingerprint, 0) + 1
            lineage.append({
                "task_id": "", "planner_attempt_receipt_id": receipt["receipt_id"],
                "candidate_id": str(look.get("candidate_id") or ""),
                **{key: copy.deepcopy(look[key]) for key in (
                    "route", "question_id", "cohort_supplier_ids", "cohort_hash",
                    "source_premise_hash", "fingerprint",
                )},
                "result": str(look.get("status") or "unknown"), "receipt_ids": [receipt["receipt_id"]],
                "attempt": attempts[fingerprint],
            })
    return lineage


def _source_boundary_counts(stage_c: Mapping[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for receipt in (stage_c.get("investigation_state") or {}).get("receipts") or []:
        status = str(receipt.get("terminal_status") or receipt.get("status") or receipt.get("outcome") or "").lower()
        if not any(marker in status for marker in ("blocked", "boundary", "unavailable", "no_exact", "no_record")):
            continue
        route = str(receipt.get("source_route") or receipt.get("contract_version") or "unknown")
        counts[route] = counts.get(route, 0) + 1
    return dict(sorted(counts.items()))


def _global_movement_ids(previous_stage_c: Mapping[str, Any], stage_c: Mapping[str, Any], delta: Mapping[str, Any]) -> list[str]:
    state = stage_c.get("investigation_state") or {}
    added = set(delta.get("added_evidence_structure_ids") or [])
    global_ids = set(delta.get("new_evidence_ids") or [])
    for structure in state.get("evidence_structures") or []:
        if str(structure.get("structure_id")) not in added:
            continue
        scope = str(structure.get("scope") or "")
        # Supplier-local structures commonly carry the opportunity merely as a
        # coordinate.  That does not make their contents a new global premise.
        if scope in {"buyer", "opportunity", "buyer_opportunity", "comparative_field"}:
            global_ids.add(str(structure["structure_id"]))
    before = {str(item.get("buyer_frame_id")): item for item in (previous_stage_c.get("buyer_frame") or {}).get("items") or []}
    after = {str(item.get("buyer_frame_id")): item for item in (stage_c.get("buyer_frame") or {}).get("items") or []}
    global_ids.update(f"buyer_frame:{key}" for key in set(after) if before.get(key) != after.get(key))
    return sorted(global_ids)


def _question_reformulation_fingerprints(stage_c: Mapping[str, Any]) -> list[str]:
    fingerprints: dict[str, int] = {}
    for item in (stage_c.get("investigation_state") or {}).get("uncertainties") or []:
        plan = item.get("research_plan") or {}
        value = {
            "scope": item.get("scope"), "supplier_ids": sorted(item.get("supplier_ids") or []),
            "requirement_row_ids": sorted(item.get("requirement_row_ids") or []),
            "buyer_frame_ids": sorted(item.get("buyer_frame_ids") or []),
            "route": plan.get("route"), "proof_test": item.get("proof_test"),
        }
        fingerprint = _hash(value, 32)
        fingerprints[fingerprint] = fingerprints.get(fingerprint, 0) + 1
    return sorted(key for key, count in fingerprints.items() if count > 1)


def _candidate_vectors(
    candidates: Sequence[Mapping[str, Any]], resource_costs: Mapping[str, Mapping[str, Any]],
    ledger: Mapping[str, Any], repeated_fingerprints: set[str], repeated_candidate_ids: set[str],
    new_global_fact: bool,
) -> list[dict[str, Any]]:
    result = []
    for candidate in candidates:
        candidate_id = _text(candidate.get("candidate_id"), "candidate_id")
        if candidate_id not in resource_costs:
            raise ValueError("every route candidate requires a declared resource cost vector")
        cost = resource_costs[candidate_id]
        if set(cost) != set(ledger["ceiling"]):
            raise ValueError("candidate cost vector must use the resource-ledger units")
        normalized_cost = {}
        for unit, value in cost.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("candidate resource costs must be non-negative integers")
            normalized_cost[unit] = value
        fingerprint = _route_fingerprint(candidate)
        affordable = all(normalized_cost[unit] <= ledger["remaining"][unit] for unit in normalized_cost)
        repeated = (
            fingerprint["fingerprint"] in repeated_fingerprints or candidate_id in repeated_candidate_ids
        ) and not new_global_fact
        result.append({
            "candidate_id": candidate_id, "source_route": candidate["source_route"],
            "scope": candidate.get("scope"), "eligible_supplier_ids": list(candidate.get("eligible_supplier_ids") or []),
            "buyer_frame_ids": list(candidate.get("buyer_frame_ids") or []),
            "requirement_row_ids": list(candidate.get("requirement_row_ids") or []),
            "question": candidate.get("question"), "proof_test": candidate.get("proof_test"),
            "stop_condition": candidate.get("stop_condition"), **fingerprint,
            "decision_value_vector": {
                "materiality": "load_bearing" if candidate.get("buyer_frame_ids") else "field_material",
                "possible_effects": ["refine_coverage", "update_understanding_or_uncertainty"],
                "affected_scope": str(candidate.get("scope") or "unknown"),
                "cohort_effect": "may_refine_coverage_not_supplier_judgement",
                "source_availability": "available" if affordable else "exhausted",
                "coverage_gap_supplier_ids": list(candidate.get("eligible_supplier_ids") or []),
                "route_cost_vector": normalized_cost,
                "marginal_return_signals": {
                    "same_fingerprint_repeated": repeated,
                    "new_global_fact": new_global_fact,
                    "within_resource_ceiling": affordable,
                },
            },
            "admission": "withheld_repeat_without_new_input" if repeated else ("included" if affordable else "withheld_resource_ceiling"),
        })
    return result


def compile_reorientation_packet(
    previous_stage_c: Mapping[str, Any], stage_c: Mapping[str, Any], compiled_context: Mapping[str, Any], *,
    comparative_coverage_receipt: Mapping[str, Any], field_stability_receipt: Mapping[str, Any],
    plausibly_capable_supplier_ids: Sequence[int], unknown_supplier_ids: Sequence[int],
    resource_ceiling: Mapping[str, Any], resource_used: Mapping[str, Any],
    candidate_resource_costs: Mapping[str, Mapping[str, Any]],
    planner_attempt_receipts: Sequence[Mapping[str, Any]] = (),
    previous_checkpoint: Mapping[str, Any] | None = None,
    previous_packet: Mapping[str, Any] | None = None,
    previous_checkpoint_stage_c: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile an exact-snapshot full-field reorientation map without model/network/write."""
    validate_revision_pair(previous_stage_c, stage_c)
    validate_compiled_context(compiled_context)
    current_integrity = (compiled_context.get("integrity") or {}).get("current_revision") or {}
    if any(current_integrity.get(key) != stage_c.get(key) for key in ("snapshot_id", "content_hash", "revision")):
        raise ValueError("compiled context is stale for the reorientation snapshot")
    coverage = validate_comparative_coverage_receipt(stage_c, comparative_coverage_receipt)
    stability = validate_field_stability_receipt(
        stage_c, field_stability_receipt, prior_stage_c=previous_stage_c,
        prior_plausibly_capable_supplier_ids=(field_stability_receipt.get("prior_checkpoint") or {}).get("plausibly_capable_supplier_ids"),
    )
    frozen = sorted({int(item) for item in (stage_c.get("frozen_field") or {}).get("supplier_ids") or []})
    plausible = sorted({int(item) for item in plausibly_capable_supplier_ids})
    unknown = sorted({int(item) for item in unknown_supplier_ids})
    if not set(plausible + unknown) <= set(frozen) or set(plausible) & set(unknown):
        raise ValueError("investigation posture leaves or overlaps the frozen field")
    if plausible != sorted(stability["plausibly_capable_investigation_posture"]["supplier_ids"]) or unknown != sorted(stability["unknown_supplier_ids"]):
        raise ValueError("investigation posture does not match field-stability sidecar")
    attempts = [validate_planner_attempt_receipt(stage_c, item) for item in planner_attempt_receipts]
    if (previous_checkpoint is None) != (previous_packet is None):
        raise ValueError("previous checkpoint and packet sidecars must be supplied together")
    prior_repeat_candidate_ids: set[str] = set()
    if previous_checkpoint is not None and previous_packet is not None:
        checkpoint_stage = previous_checkpoint_stage_c or previous_stage_c
        validate_reorientation_packet(checkpoint_stage, previous_packet)
        validate_reorientation_checkpoint_v2(checkpoint_stage, previous_checkpoint, packet=previous_packet)
        if (
            checkpoint_stage.get("board_id") != stage_c.get("board_id")
            or int(checkpoint_stage.get("revision") or 0) >= int(stage_c.get("revision") or 0)
            or (checkpoint_stage.get("frozen_field") or {}).get("supplier_ids") != (stage_c.get("frozen_field") or {}).get("supplier_ids")
        ):
            raise ValueError("previous checkpoint is not an earlier sidecar for the same frozen board")
        prior_repeat_candidate_ids = {
            str(item["candidate_id"]) for item in previous_packet.get("route_candidates") or []
            if item.get("admission") == "withheld_repeat_without_new_input"
        }
    ledger = _resource_ledger(resource_ceiling, resource_used)
    delta = compute_revision_delta(previous_stage_c, stage_c)
    new_global_ids = _global_movement_ids(previous_stage_c, stage_c, delta)
    new_global_fact = bool(new_global_ids)
    repeated_fingerprints = {
        look["fingerprint"] for receipt in attempts for look in receipt.get("looks") or []
        if (receipt.get("derived") or {}).get("same_route_premise_and_cohort_repeated")
    }
    repeated_candidate_ids = {
        str(look["candidate_id"]) for receipt in attempts for look in receipt.get("looks") or []
        if (receipt.get("derived") or {}).get("same_route_premise_and_cohort_repeated")
    }
    repeated_candidate_ids.update(prior_repeat_candidate_ids)
    raw_candidates = (((compiled_context.get("context_map") or {}).get("full_field_planner_candidates") or {}).get("candidates") or [])
    candidates = _candidate_vectors(
        raw_candidates, candidate_resource_costs, ledger, repeated_fingerprints,
        repeated_candidate_ids, new_global_fact,
    )
    triggers = []
    if any((item.get("derived") or {}).get("same_route_premise_and_cohort_repeated") and
           (item.get("derived") or {}).get("same_expansion_requested_again") for item in attempts):
        triggers.append("planner_repeat_without_new_canonical_input")
    if new_global_fact:
        triggers.append("new_global_fact_reopens_route_choice")
    material_movement = bool(
        delta.get("added_evidence_structure_ids") or delta.get("added_understanding_ids")
        or delta.get("new_evidence_ids") or delta.get("changed_cells")
    )
    if not material_movement:
        triggers.append("no_material_board_movement")
    boundary_counts = _source_boundary_counts(stage_c)
    if any(value > 1 for value in boundary_counts.values()):
        triggers.append("repeated_source_boundary")
    reformulations = _question_reformulation_fingerprints(stage_c)
    if reformulations:
        triggers.append("same_uncertainty_coordinate_reformulated")
    if stability.get("prior_checkpoint") and not stability.get("added_supplier_ids") and not stability.get("removed_supplier_ids"):
        triggers.append("plausibly_capable_cohort_unchanged")
    if any(item.get("result") in TERMINAL_TASK_STATES for item in _normalized_route_lineage(stage_c, attempts)):
        triggers.append("bounded_route_or_cohort_completed")
    if any(item["admission"] == "withheld_resource_ceiling" for item in candidates):
        triggers.append("route_resource_ceiling_reached")
    inclusion = [{"candidate_id": item["candidate_id"], "reason": "compiler-admitted and within ceiling"}
                 for item in candidates if item["admission"] == "included"]
    withholding = [{"candidate_id": item["candidate_id"], "reason": item["admission"]}
                   for item in candidates if item["admission"] != "included"]
    lineage = _normalized_route_lineage(stage_c, attempts)
    current_route_candidate_id = next((
        str(look.get("candidate_id"))
        for receipt in reversed(attempts) for look in reversed(receipt.get("looks") or [])
        if look.get("candidate_id")
    ), None)
    if current_route_candidate_id is None and previous_checkpoint is not None:
        current_route_candidate_id = previous_checkpoint.get("selected_candidate_id") or previous_packet.get("current_route_candidate_id")
    packet = {
        "packet_id": None, "contract_version": PACKET_VERSION, **_identity(stage_c),
        "parent_snapshot": _identity(previous_stage_c),
        "frozen_field": copy.deepcopy(stage_c.get("frozen_field") or {}),
        "frontier": _frontier(stage_c),
        "route_lineage": lineage, "current_route_candidate_id": current_route_candidate_id,
        "movement_delta": delta,
        "triggers": sorted(triggers), "new_global_evidence_ids": new_global_ids,
        "source_boundary_counts": boundary_counts,
        "reformulated_question_fingerprints": reformulations,
        "route_candidates": candidates,
        "comparative_coverage_sidecar": {"receipt_id": coverage["receipt_id"], "status": coverage["status"]},
        "field_stability_sidecar": {"receipt_id": stability["receipt_id"], "status": stability["status"]},
        "investigation_posture": {"plausibly_capable_supplier_ids": plausible, "unknown_supplier_ids": unknown,
                                  "stage_d_viability_asserted": False},
        "resource_ledger": ledger,
        "inclusion_receipt": {"included": inclusion, "withheld": withholding, "overflow": []},
        "previous_checkpoint": ({"checkpoint_id": previous_checkpoint.get("checkpoint_id"),
                                 "packet_id": previous_checkpoint.get("packet_id"),
                                 "carried_repeat_candidate_ids": sorted(prior_repeat_candidate_ids)}
                                if previous_checkpoint else None),
        "projection_guards": {"read_only": True, "model_calls": 0, "board_writes": 0,
                              "supplier_conclusions": 0, "stage_d_judgement": False},
    }
    packet["packet_id"] = "RPK-" + _hash({key: value for key, value in packet.items() if key != "packet_id"}, 16)
    packet["packet_hash"] = _hash(packet, 64)
    validate_reorientation_packet(stage_c, packet)
    return packet


def validate_reorientation_packet(stage_c: Mapping[str, Any], packet: Mapping[str, Any]) -> dict[str, Any]:
    if packet.get("contract_version") != PACKET_VERSION:
        raise ValueError("invalid reorientation packet contract")
    if any(packet.get(key) != value for key, value in _identity(stage_c).items()):
        raise ValueError("reorientation packet is stale")
    payload = copy.deepcopy(dict(packet))
    supplied_hash = payload.pop("packet_hash", None)
    if supplied_hash != _hash(payload, 64):
        raise ValueError("reorientation packet content hash is invalid")
    supplied_id = payload.pop("packet_id", None)
    if supplied_id != "RPK-" + _hash(payload, 16):
        raise ValueError("reorientation packet identity is invalid")
    if (packet.get("projection_guards") or {}).get("board_writes") != 0:
        raise ValueError("reorientation packet is not read-only")
    _assert_stage_c_boundary(packet)
    return copy.deepcopy(dict(packet))


def validate_reorientation_proposal(packet: Mapping[str, Any], proposal: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {"action", "candidate_id", "active_question_id", "rationale", "supporting_canonical_ids"}
    if not isinstance(proposal, Mapping) or set(proposal) - allowed:
        raise ValueError("reorientation proposal has unsupported fields")
    action = str(proposal.get("action") or "")
    if action not in NON_TERMINAL_ACTIONS:
        raise ValueError("model may propose only continue or switch")
    candidates = {item["candidate_id"]: item for item in packet.get("route_candidates") or [] if item.get("admission") == "included"}
    candidate_id = _text(proposal.get("candidate_id"), "proposal candidate_id")
    if candidate_id not in candidates:
        raise ValueError("proposal candidate is not compiler-admitted")
    active_ids = {str(item.get("question_id")) for item in (packet.get("frontier") or {}).get("active_questions") or []}
    frontier = packet.get("frontier") or {}
    focus_question_id = str(frontier.get("checkpoint_focus_question_id") or next((
        item.get("uncertainty_id") for item in reversed(frontier.get("active_tasks") or [])
        if item.get("task_kind") == "full_field_investigation_planning"
    ), ""))
    if str(proposal.get("active_question_id") or "") not in active_ids or str(proposal.get("active_question_id")) != focus_question_id:
        raise ValueError("proposal active question is not the checkpoint focus")
    unknown = set(map(int, (packet.get("investigation_posture") or {}).get("unknown_supplier_ids") or []))
    candidate_cohort = set(map(int, candidates[candidate_id].get("eligible_supplier_ids") or []))
    rationale = str(proposal.get("rationale") or "")
    if unknown - candidate_cohort and re.search(r"\blast remaining\b.{0,80}\bsupplier", rationale, re.I):
        raise ValueError("proposal overstates its bounded candidate cohort as the remaining field")
    if re.search(r"\b\d+\s+(?:model turns?|supplier source scopes?)\b.{0,60}\bremaining\b", rationale, re.I):
        raise ValueError("proposal restates compiler-owned resource quantities")
    if re.search(r"\bnot (?:been )?covered by any completed route\b", rationale, re.I):
        previously_covered = {
            int(supplier_id)
            for item in packet.get("route_lineage") or []
            if item.get("result") == "completed"
            for supplier_id in item.get("cohort_supplier_ids") or []
        }
        if candidate_cohort & previously_covered:
            raise ValueError("proposal overstates prior route absence for its selected cohort")
    supporting = list(map(str, proposal.get("supporting_canonical_ids") or []))
    required = {candidate_id, str(proposal["active_question_id"])}
    known = required | {
        str(item.get("task_id")) for item in (packet.get("frontier") or {}).get("active_tasks") or []
        if item.get("task_id")
    } | {
        str(value) for item in packet.get("route_lineage") or []
        for value in [item.get("task_id"), item.get("candidate_id"), *(item.get("receipt_ids") or [])]
        if value
    } | {
        str((packet.get(key) or {}).get("receipt_id"))
        for key in ("comparative_coverage_sidecar", "field_stability_sidecar")
        if (packet.get(key) or {}).get("receipt_id")
    } | set(map(str, packet.get("new_global_evidence_ids") or []))
    if len(supporting) != len(set(supporting)) or not set(supporting) <= known:
        raise ValueError("proposal supporting canonical IDs do not resolve")
    _assert_stage_c_boundary(proposal)
    normalized = copy.deepcopy(dict(proposal))
    normalized["supporting_canonical_ids"] = sorted(set(supporting) | required)
    return normalized


def repair_reorientation_proposal_from_compiler(
    packet: Mapping[str, Any], raw_proposal: Mapping[str, Any], *, rejected_reason: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Keep a valid model route choice while replacing only unsafe scope prose."""
    if not isinstance(raw_proposal, Mapping):
        raise ValueError("repair requires a structured raw proposal")
    action = str(raw_proposal.get("action") or "")
    candidate_id = str(raw_proposal.get("candidate_id") or "")
    focus = str((packet.get("frontier") or {}).get("checkpoint_focus_question_id") or "")
    candidates = {str(item.get("candidate_id")): item for item in packet.get("route_candidates") or []
                  if item.get("admission") == "included"}
    if action not in NON_TERMINAL_ACTIONS or candidate_id not in candidates or str(raw_proposal.get("active_question_id") or "") != focus:
        raise ValueError("repair cannot alter an invalid action, candidate or focus coordinate")
    candidate = candidates[candidate_id]
    cohort = list(map(int, candidate.get("eligible_supplier_ids") or []))
    unknown = list(map(int, (packet.get("investigation_posture") or {}).get("unknown_supplier_ids") or []))
    other = sorted(set(unknown) - set(cohort))
    rows = list(map(str, candidate.get("requirement_row_ids") or []))
    route_effect = (
        "integrate already-held deterministic evidence into board understandings"
        if candidate.get("source_route") == "field_evidence_synthesis"
        else "compose all current local understandings into one coverage-qualified field understanding"
        if candidate.get("source_route") == "comparative_field_synthesis"
        else "refine public source coverage"
    )
    rationale = (
        f"{action} with compiler-admitted route {candidate_id} ({candidate.get('source_route')}) for supplier IDs {cohort}. "
        f"The route can {route_effect} only for those suppliers"
        + (f" against requirement rows {rows}" if rows else "")
        + f"; other unknown supplier IDs {other} remain unchanged. The deterministic ledger records this route within its declared ceiling."
    )
    repaired = {
        "action": action, "candidate_id": candidate_id, "active_question_id": focus,
        "rationale": rationale, "supporting_canonical_ids": [focus, candidate_id],
    }
    normalized = validate_reorientation_proposal(packet, repaired)
    receipt = {
        "receipt_id": None, "contract_version": "stage_c_reorientation_scope_repair.v1",
        "packet_id": packet["packet_id"], "candidate_id": candidate_id,
        "rejected_reason": _text(rejected_reason, "rejected_reason"),
        "repair_basis": "compiler_owned_candidate_scope_unknown_cohort_and_resource_posture",
        "model_route_choice_preserved": True, "model_rationale_preserved_as_accepted_state": False,
        "raw_proposal_hash": _hash(raw_proposal, 64),
    }
    receipt["receipt_id"] = "RPR-" + _hash({key: value for key, value in receipt.items() if key != "receipt_id"}, 16)
    return normalized, receipt


def reorientation_prompt(packet: Mapping[str, Any]) -> str:
    """Describe one bounded attention decision over the compiled full-field map."""
    admitted = [item for item in packet.get("route_candidates") or [] if item.get("admission") == "included"]
    if not admitted:
        raise ValueError("reorientation prompt requires at least one compiler-admitted route")
    active = [str((packet.get("frontier") or {}).get("checkpoint_focus_question_id") or "")]
    unknown = list((packet.get("investigation_posture") or {}).get("unknown_supplier_ids") or [])
    boundaries = {
        str(item["candidate_id"]): {
            "this_route_can_change_supplier_ids": list(item.get("eligible_supplier_ids") or []),
            "other_unknown_supplier_ids_remain_unchanged": sorted(
                set(map(int, unknown)) - set(map(int, item.get("eligible_supplier_ids") or []))
            ),
        }
        for item in admitted
    }
    return (
        "You are the neutral Stage C full-field investigation lead. Choose the one admitted route that most improves "
        "the board's ability to understand the buyer, requirement and credible supplier field. The initial packet "
        "optimises for choosing the next investigation question, not answering every supplier question or reaching "
        "a buyer verdict. Use the decision-value vectors, current coverage, route history, resource ledger and "
        "diminishing-return triggers. Preserve unknown and unequal coverage. Your action is only continue_current_route "
        "or switch_question_or_route; use the action word that best describes your investigation strategy. Return no ranking, supplier selection, ICP/contactability consideration, "
        "requirement verdict or Stage D stop. Cite the active question ID and selected compiler candidate ID. "
        "Return strict JSON with exactly: "
        '{"action":"continue_current_route|switch_question_or_route","candidate_id":str,'
        '"active_question_id":str,"rationale":str,"supporting_canonical_ids":[str]}. '
        f"Active question IDs: {json.dumps(active)}. Candidate coverage boundaries: {json.dumps(boundaries, sort_keys=True)}. "
        "Describe effects only inside the selected candidate's named supplier IDs and state that its other unknown supplier IDs remain unchanged.\n\n"
        "Describe resource posture only as within or outside the declared ceiling; the compiler-owned numeric quantities need not be restated.\n\n"
        f"FULL-FIELD REORIENTATION MAP:\n{json.dumps(packet, ensure_ascii=False, sort_keys=True, default=str)}"
    )


def run_reorientation_proposal(
    packet: Mapping[str, Any], *, call: Callable[..., dict] = flash_json,
) -> dict[str, Any]:
    """Run one proposal call; return a sealed no-write result on every failure."""
    admitted = [item for item in packet.get("route_candidates") or [] if item.get("admission") == "included"]
    if not admitted:
        return {
            "contract_version": "stage_c_reorientation_proposal_result.v1", "status": "no_admitted_route",
            "packet_id": packet.get("packet_id"), "commit_status": "no_write", "model": MODEL,
        }
    raw = call(
        reorientation_prompt(packet), model=MODEL, temperature=0.0, attempts=2,
        timeout=None, max_tokens=1200, stage="stage_c_full_field_reorientation",
    )
    if raw.get("error"):
        return {
            "contract_version": "stage_c_reorientation_proposal_result.v1", "status": "provider_failed",
            "packet_id": packet.get("packet_id"), "commit_status": "no_write", "model": MODEL,
            "error": str(raw["error"]),
        }
    try:
        proposal = validate_reorientation_proposal(packet, raw)
    except ValueError as exc:
        return {
            "contract_version": "stage_c_reorientation_proposal_result.v1", "status": "validation_failed",
            "packet_id": packet.get("packet_id"), "commit_status": "no_write", "model": MODEL,
            "error": str(exc), "raw_proposal": copy.deepcopy(dict(raw)),
        }
    return {
        "contract_version": "stage_c_reorientation_proposal_result.v1", "status": "completed",
        "packet_id": packet.get("packet_id"), "commit_status": "validated_proposal_not_committed",
        "model": MODEL, "proposal": proposal,
    }


def adapt_reorientation_to_full_field_proposal(
    stage_c: Mapping[str, Any], compiled_context: Mapping[str, Any], packet: Mapping[str, Any],
    checkpoint: Mapping[str, Any], proposal: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Map an accepted attention choice onto the existing bounded-task contract."""
    from active_board_stage_c_full_field_planner import validate_full_field_planner_proposal

    validate_reorientation_packet(stage_c, packet)
    validate_reorientation_checkpoint_v2(stage_c, checkpoint, packet=packet)
    normalized = validate_reorientation_proposal(packet, proposal)
    if checkpoint.get("recommended_action") != normalized["action"] or checkpoint.get("selected_candidate_id") != normalized["candidate_id"]:
        raise ValueError("reorientation proposal does not match its checkpoint")
    validate_compiled_context(compiled_context)
    focus = next(
        item for item in (compiled_context.get("context_map") or {}).get("active_decision_surface") or []
        if item.get("kind") == "active_focus"
    )
    question, task = focus["uncertainty"], focus["research_task"]
    candidate = next(
        item for item in (((compiled_context.get("context_map") or {}).get("full_field_planner_candidates") or {}).get("candidates") or [])
        if item.get("candidate_id") == normalized["candidate_id"]
    )
    supplier_ids = list(candidate.get("eligible_supplier_ids") or [])
    max_cohort = int((((compiled_context.get("context_map") or {}).get("full_field_planner_candidates") or {}).get("policy") or {}).get("max_supplier_cohort") or 3)
    if candidate.get("source_route") != "comparative_field_synthesis" and len(supplier_ids) > max_cohort:
        raise ValueError("reorientation route requires a separate bounded cohort choice")
    expected = {
        "authoritative_tender_documents": "buyer_frame_enriched",
        "identity_resolution": "identity_coverage_recorded",
        "official_register": "supplier_source_coverage_recorded",
        "official_register_legal_form_alias": "supplier_source_coverage_recorded",
        "field_evidence_synthesis": "board_understanding_updated",
        "comparative_field_synthesis": "comparative_understanding_updated",
    }[candidate["source_route"]]
    raw = {
        "candidate_id": candidate["candidate_id"], "question_id": question["question_id"],
        "task_id": task["task_id"], "source_route": candidate["source_route"],
        "question": candidate["question"], "why_now": normalized["rationale"][:600],
        "supporting_ids": [question["question_id"], task["task_id"], candidate["candidate_id"], *(candidate.get("buyer_frame_ids") or [])],
        "supplier_ids": supplier_ids, "buyer_frame_ids": list(candidate.get("buyer_frame_ids") or []),
        "requirement_row_ids": list(candidate.get("requirement_row_ids") or []),
        "proof_test": candidate["proof_test"], "stop_condition": candidate["stop_condition"],
        "expected_state_change": expected, "requested_expansion_handles": [],
        "packet_feedback": {
            "use": "used_decisively", "signals": [], "global_adequacy": "adequate",
            "comparative_adequacy": "inadequate" if (packet.get("comparative_coverage_sidecar") or {}).get("status") != "adequate" else "adequate",
            "requested_handles": [],
        },
    }
    validated = validate_full_field_planner_proposal(raw, compiled_context, stage_c)
    validated.update({
        "status": "completed", "model": MODEL,
        "raw_model_output": copy.deepcopy(dict(proposal)),
        "planning_trace": {"reorientation_checkpoint_id": checkpoint["checkpoint_id"],
                           "reorientation_packet_id": packet["packet_id"]},
    })
    control = {
        "contract_version": "stage_c_reorientation_route_control.v1",
        "checkpoint_id": checkpoint["checkpoint_id"], "packet_id": packet["packet_id"],
        "stage_c_snapshot_id": stage_c["snapshot_id"], "stage_c_content_hash": stage_c["content_hash"],
        "selected_candidate_id": candidate["candidate_id"], "action": normalized["action"],
    }
    return validated, control


def derive_reorientation_checkpoint(
    stage_c: Mapping[str, Any], packet: Mapping[str, Any], *,
    stage_d_assessable: bool, comparative_coverage_adequate: bool, field_stable: bool,
    proposal: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    validate_reorientation_packet(stage_c, packet)
    available = [item for item in packet.get("route_candidates") or [] if item.get("admission") == "included"]
    source_states = [str((item.get("decision_value_vector") or {}).get("source_availability"))
                     for item in packet.get("route_candidates") or []]
    if stage_d_assessable and comparative_coverage_adequate and field_stable:
        action, selected = "stop_for_stage_d_assessment", None
        basis = "Exact readiness, comparative-coverage and field-stability sidecars permit Stage D assessment."
    elif not available and source_states and all(value in {"blocked", "exhausted", "private_or_bidder_only"} for value in source_states):
        action, selected = "stop_no_responsible_judgement", None
        basis = "Every compiler-known material route is unavailable within the declared resource ceiling."
    elif proposal is None:
        action, selected = "await_guarded_proposal", None
        basis = "A guarded continue/switch proposal is required; no task or conclusion is created by this checkpoint."
    else:
        normalized = validate_reorientation_proposal(packet, proposal)
        action, selected, basis = normalized["action"], normalized["candidate_id"], normalized["rationale"]
    checkpoint = {
        "checkpoint_id": None, "contract_version": CHECKPOINT_VERSION, **_identity(stage_c),
        "packet_id": packet["packet_id"], "packet_content_hash": packet["packet_hash"],
        "recommended_action": action, "selected_candidate_id": selected,
        "trigger_ids": list(packet.get("triggers") or []), "basis": basis,
        "readiness_inputs": {"stage_d_assessable": bool(stage_d_assessable),
                             "comparative_coverage_adequate": bool(comparative_coverage_adequate),
                             "field_stable": bool(field_stable)},
        "no_task_created": True, "no_supplier_or_field_conclusion": True,
    }
    checkpoint["checkpoint_id"] = "RCP-" + _hash({key: value for key, value in checkpoint.items() if key != "checkpoint_id"}, 16)
    return validate_reorientation_checkpoint_v2(stage_c, checkpoint, packet=packet)


def validate_reorientation_checkpoint_v2(
    stage_c: Mapping[str, Any], checkpoint: Mapping[str, Any], *, packet: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if checkpoint.get("contract_version") != CHECKPOINT_VERSION:
        raise ValueError("invalid reorientation checkpoint v2 contract")
    if any(checkpoint.get(key) != value for key, value in _identity(stage_c).items()):
        raise ValueError("reorientation checkpoint v2 is stale")
    if checkpoint.get("recommended_action") not in CHECKPOINT_ACTIONS:
        raise ValueError("reorientation checkpoint v2 action is invalid")
    if checkpoint.get("no_task_created") is not True or checkpoint.get("no_supplier_or_field_conclusion") is not True:
        raise ValueError("reorientation checkpoint v2 crosses its no-write/no-conclusion boundary")
    payload = copy.deepcopy(dict(checkpoint))
    supplied = payload.pop("checkpoint_id", None)
    if supplied != "RCP-" + _hash(payload, 16):
        raise ValueError("reorientation checkpoint v2 identity is invalid")
    if packet is not None:
        validate_reorientation_packet(stage_c, packet)
        if checkpoint.get("packet_id") != packet.get("packet_id") or checkpoint.get("packet_content_hash") != packet.get("packet_hash"):
            raise ValueError("reorientation checkpoint v2 does not bind the supplied packet")
    readiness = checkpoint.get("readiness_inputs") or {}
    if checkpoint["recommended_action"] == "stop_for_stage_d_assessment" and not all(
        readiness.get(key) is True for key in ("stage_d_assessable", "comparative_coverage_adequate", "field_stable")
    ):
        raise ValueError("Stage D stop lacks exact readiness preconditions")
    _assert_stage_c_boundary(checkpoint)
    return copy.deepcopy(dict(checkpoint))


def build_reorientation_sidecar_index(
    stage_c: Mapping[str, Any], packet: Mapping[str, Any], checkpoint: Mapping[str, Any], *,
    comparative_coverage_receipt: Mapping[str, Any], field_stability_receipt: Mapping[str, Any],
) -> dict[str, Any]:
    validate_reorientation_packet(stage_c, packet)
    validate_reorientation_checkpoint_v2(stage_c, checkpoint, packet=packet)
    coverage = validate_comparative_coverage_receipt(stage_c, comparative_coverage_receipt)
    index = {
        "index_id": None, "contract_version": INDEX_VERSION, **_identity(stage_c),
        "packet": {"packet_id": packet["packet_id"], "packet_hash": packet["packet_hash"]},
        "checkpoint": {"checkpoint_id": checkpoint["checkpoint_id"], "action": checkpoint["recommended_action"]},
        "comparative_coverage_receipt_id": coverage["receipt_id"],
        "field_stability_receipt_id": str(field_stability_receipt.get("receipt_id") or ""),
        "embedded_in_attested_snapshot": False,
    }
    index["index_id"] = "RSI-" + _hash({key: value for key, value in index.items() if key != "index_id"}, 16)
    return index

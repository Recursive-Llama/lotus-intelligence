#!/usr/bin/env python3
"""Guarded full-field question selection over a compiled Stage C map."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[3] / "kernel"))
from flash_json import flash_json

from active_board_stage_c_context_compiler import (
    PACKET_FEEDBACK_VERSION,
    augment_compiled_context,
    validate_compiled_context,
    validate_packet_feedback,
)
from active_board_stage_c import (
    INVESTIGATOR_HANDOFF_NOTE_VERSION,
    _next_revision,
    _seal_revision,
    validate_investigator_handoff_note,
    validate_research_task,
)
from active_board_stage_c_intelligence import UNCERTAINTY_VERSION, validate_uncertainties


CONTRACT_VERSION = "stage_c_full_field_planner.v1"
MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")
FORBIDDEN = re.compile(r"\b(winner|rank(?:ed|ing)?|not viable|buyer should (?:pick|select)|requirement (?:is )?satisfied|stage d|comparative edge)\b", re.I)
PROPOSAL_FIELDS = {
    "candidate_id", "question_id", "task_id", "source_route", "question", "why_now", "supporting_ids",
    "supplier_ids", "buyer_frame_ids", "requirement_row_ids", "proof_test", "stop_condition",
    "expected_state_change", "requested_expansion_handles", "packet_feedback",
}


def _hash(value: Any, length: int = 16) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:length]


def _focus(compiled: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    surface = (compiled.get("context_map") or {}).get("active_decision_surface") or []
    focus = next((item for item in surface if item.get("kind") == "active_focus"), None)
    if not focus:
        raise ValueError("full-field planner context lacks active focus")
    question, task = focus.get("uncertainty"), focus.get("research_task")
    if (not isinstance(question, Mapping) or not isinstance(task, Mapping)
            or task.get("task_kind") != "full_field_investigation_planning"):
        raise ValueError("compiled context is not a full-field planning turn")
    return dict(question), dict(task)


def _candidates(compiled: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    value = (compiled.get("context_map") or {}).get("full_field_planner_candidates") or {}
    candidates = {str(item.get("candidate_id")): dict(item) for item in value.get("candidates") or []}
    if not candidates or "policy" not in value:
        raise ValueError("full-field planner context lacks deterministic route candidates")
    return candidates


def full_field_planner_prompt(compiled: Mapping[str, Any], *, final_look: bool = False) -> str:
    question, task = _focus(compiled)
    candidates = _candidates(compiled)
    prefix = (
        "You are the Stage C buyer-side investigation planner. Choose the single available question whose answer "
        "would most improve responsible buyer confidence now. Compare authoritative buyer-document gaps with "
        "supplier evidence gaps; do not continue the previous route merely because it ran last. Select exactly one "
        "deterministic candidate. For a buyer route use no suppliers. For a supplier route, supplier_ids defines "
        "one bounded cohort: choose exactly one, two, or three suppliers from that candidate's eligible_supplier_ids, "
        "even when more are eligible. The remaining eligible suppliers stay available for later equal-route cohorts. "
        "For comparative_field_synthesis, retain the candidate's complete eligible_supplier_ids exactly; composition requires the whole frozen field. "
        "Request expansion handles only for the suppliers in this bounded cohort. Each selected supplier receives "
        "the same route and an individual receipt. The "
        "candidate owns the proof test and stop condition. Your role is to choose and explain, not rewrite them. "
        "Set expected_state_change from the selected route: authoritative_tender_documents -> buyer_frame_enriched "
        "or source_boundary_recorded; identity_resolution -> identity_coverage_recorded or source_boundary_recorded; "
        "official_register -> supplier_source_coverage_recorded or source_boundary_recorded; "
        "field_evidence_synthesis -> board_understanding_updated or source_boundary_recorded; "
        "comparative_field_synthesis -> comparative_understanding_updated. "
        "Ground why_now in the recent_completed_route_orientation and current candidate objects. If referring to "
        "the immediately previous route, copy its source_route and completion result accurately. "
        "Keep why_now to one concise action rationale of at most 500 characters so it can become the next-run handoff note. "
    )
    final_look_instruction = (
        "This is the second and final model look. The supplied map includes only the requested canonical "
        "expansions. Retain the first look's exact candidate, source route, and supplier cohort; use the expansion "
        "to confirm and explain that bounded action, not to jump to an unexpanded cohort. "
        "Set requested_expansion_handles and packet_feedback.requested_handles to []. "
        "Do not request any further expansion. " if final_look else ""
    )
    return prefix + final_look_instruction + (
        "Packet feedback is calibration telemetry and cannot change compiler policy. Do not make a supplier, "
        "requirement, ranking, viability, edge, winner, or Stage D judgement.\n\n"
        "When requested_expansion_handles is non-empty, copy that exact same list into "
        "packet_feedback.requested_handles and include requested_expansion in packet_feedback.signals. "
        "When no expansion is requested, both handle lists are empty. "
        "For an official_register candidate, request only SCX:source_coverage handles; those show whether the "
        "selected supplier already has relevant held register evidence. For identity_resolution, request only "
        "SCX:supplier or SCX:source_coverage handles. "
        "Describe source coverage only for the selected suppliers whose expansions are present. Treat every other "
        "eligible supplier as uninspected in this turn; the selected cohort cannot establish field-wide absence. "
        "Controlled expansions are planning context only: source_coverage shows what evidence is already held, not "
        "a new regulator result. For an official_register action, explain that the coverage gap funds a subsequent "
        "authoritative register lookup which will record a current result or source boundary; interpretation later "
        "decides what that result means for the requirement. "
        "Describe an available alternative route as deferred for this turn and state why the selected question has "
        "higher decision value now; planning does not invalidate or close the alternative. "
        "For packet_feedback.use choose one exact schema label; use used_decisively when the packet determines the route. "
        "Return strict JSON with exactly: "
        '{"candidate_id":str,"question_id":str,"task_id":str,"source_route":str,"question":str,'
        '"why_now":str,"supporting_ids":[str],"supplier_ids":[int],"buyer_frame_ids":[str],'
        '"requirement_row_ids":[str],"proof_test":str,"stop_condition":str,'
        '"expected_state_change":"buyer_frame_enriched|supplier_source_coverage_recorded|identity_coverage_recorded|board_understanding_updated|comparative_understanding_updated|source_boundary_recorded",'
        '"requested_expansion_handles":[str],"packet_feedback":{"use":"used_decisively|orientation_only|redundant|missing_but_available|too_shallow",'
        '"signals":["requested_expansion|arrived_too_early|arrived_too_late|contradiction_visibility"],'
        '"global_adequacy":"adequate|inadequate|unknown","comparative_adequacy":"adequate|inadequate|unknown","requested_handles":[str]}}. '
        f"question_id={question['question_id']}; task_id={task['task_id']}. "
        "Copy source_route, question, buyer_frame_ids, requirement_row_ids, proof_test and stop_condition exactly "
        "from the selected candidate. supporting_ids must include the question ID, task ID, candidate ID and every "
        "selected buyer-frame ID.\n\n"
        f"DETERMINISTIC CANDIDATES:\n{json.dumps(list(candidates.values()), ensure_ascii=False, sort_keys=True)}\n\n"
        f"COMPILED MAP:\n{json.dumps(compiled['context_map'], ensure_ascii=False, sort_keys=True, default=str)}"
    )


def validate_full_field_planner_proposal(
    raw: Mapping[str, Any], compiled: Mapping[str, Any], current: Mapping[str, Any],
) -> dict[str, Any]:
    validate_compiled_context(compiled)
    question, task = _focus(compiled)
    candidates = _candidates(compiled)
    if not isinstance(raw, Mapping) or set(raw) != PROPOSAL_FIELDS:
        raise ValueError("full-field planner proposal fields are invalid")
    candidate = candidates.get(str(raw.get("candidate_id")))
    if not candidate:
        raise ValueError("full-field planner candidate does not resolve")
    if raw.get("question_id") != question["question_id"] or raw.get("task_id") != task["task_id"]:
        raise ValueError("full-field planner focus does not resolve")
    for field in ("source_route", "question", "buyer_frame_ids", "requirement_row_ids", "proof_test", "stop_condition"):
        if raw.get(field) != candidate[field]:
            raise ValueError(f"full-field planner alters candidate {field}")
    why = str(raw.get("why_now") or "").strip()
    if not why or len(why) > 600 or FORBIDDEN.search(why):
        raise ValueError("full-field planner rationale is empty, too long, or crosses a judgement boundary")
    supplier_ids = [int(value) for value in raw.get("supplier_ids") or []]
    eligible = {int(value) for value in candidate["eligible_supplier_ids"]}
    if candidate["scope"] == "buyer_opportunity":
        if supplier_ids:
            raise ValueError("buyer-document route cannot select suppliers")
    elif candidate["scope"] == "comparative_field":
        if supplier_ids != list(candidate["eligible_supplier_ids"]):
            raise ValueError("comparative field route must retain the complete frozen field")
    elif (not supplier_ids or len(supplier_ids) > 3 or len(supplier_ids) != len(set(supplier_ids))
          or not set(supplier_ids) <= eligible):
        raise ValueError("supplier route cohort is invalid")
    allowed_changes = {
        "authoritative_tender_documents": {"buyer_frame_enriched", "source_boundary_recorded"},
        "identity_resolution": {"identity_coverage_recorded", "source_boundary_recorded"},
        "official_register": {"supplier_source_coverage_recorded", "source_boundary_recorded"},
        "official_register_legal_form_alias": {"supplier_source_coverage_recorded", "source_boundary_recorded"},
        "field_evidence_synthesis": {"board_understanding_updated", "source_boundary_recorded"},
        "comparative_field_synthesis": {"comparative_understanding_updated"},
    }[candidate["source_route"]]
    if raw.get("expected_state_change") not in allowed_changes:
        raise ValueError("full-field planner expected state change is incompatible with route")
    supporting = [str(value) for value in raw.get("supporting_ids") or []]
    needed = {question["question_id"], task["task_id"], candidate["candidate_id"], *candidate["buyer_frame_ids"]}
    if len(supporting) != len(set(supporting)) or not needed <= set(supporting):
        raise ValueError("full-field planner omits canonical support")
    canonical = {
        str(item.get("buyer_frame_id")) for item in (current.get("buyer_frame") or {}).get("items") or []
    } | {
        str(item.get("row_id")) for item in (current.get("field_state") or {}).get("requirement_rows") or []
    } | {question["question_id"], task["task_id"], candidate["candidate_id"]}
    if not set(supporting) <= canonical:
        raise ValueError("full-field planner supporting IDs do not resolve")
    advertised_handles = {
        str(item.get("handle")): item
        for item in (compiled.get("context_map") or {}).get("controlled_expansion_handles") or []
    }
    handles = set(advertised_handles)
    requested = [str(value) for value in raw.get("requested_expansion_handles") or []]
    if len(requested) != len(set(requested)) or not set(requested) <= handles:
        raise ValueError("full-field planner expansion handle does not resolve")
    if candidate["scope"] == "buyer_opportunity" and requested:
        raise ValueError("buyer-document route cannot request supplier expansion handles")
    if candidate["scope"] == "supplier_cohort" and any(
        str(advertised_handles[handle].get("canonical_id")) not in set(map(str, supplier_ids))
        for handle in requested
    ):
        raise ValueError("full-field planner expansion handle leaves the selected supplier cohort")
    allowed_expansion_kinds = {
        "identity_resolution": {"supplier", "source_coverage"},
        "official_register": {"source_coverage"},
        "official_register_legal_form_alias": {"source_coverage"},
        "field_evidence_synthesis": {"supplier", "award_relationship", "source_coverage"},
        "comparative_field_synthesis": set(),
        "authoritative_tender_documents": set(),
    }[candidate["source_route"]]
    if any(str(advertised_handles[handle].get("kind")) not in allowed_expansion_kinds for handle in requested):
        raise ValueError("full-field planner expansion handle is irrelevant to the selected source route")
    feedback_raw = raw.get("packet_feedback")
    if not isinstance(feedback_raw, Mapping):
        raise ValueError("full-field planner packet feedback is invalid")
    feedback = validate_packet_feedback({
        "feedback_id": "PFB-" + _hash([compiled["context_id"], feedback_raw]),
        "contract_version": PACKET_FEEDBACK_VERSION, "context_id": compiled["context_id"],
        **copy.deepcopy(dict(feedback_raw)), "automatic_rule_change": False,
    }, compiled)
    if set(feedback["requested_handles"] or []) != set(requested):
        raise ValueError("full-field planner packet feedback expansion handles do not match the proposal")
    value = copy.deepcopy(dict(raw))
    value.update({
        "contract_version": CONTRACT_VERSION, "proposal_id": "FFP-" + _hash([compiled["context_id"], raw]),
        "context_id": compiled["context_id"], "supplier_ids": supplier_ids,
        "requested_expansion_handles": requested, "packet_feedback": feedback,
        "commit_status": "validated_proposal_not_committed",
    })
    return value


def _trace_proposal(proposal: Mapping[str, Any]) -> dict[str, Any]:
    """Keep exactly the strict, validated model schema; never opaque reasoning."""
    return {key: copy.deepcopy(proposal[key]) for key in PROPOSAL_FIELDS}


def _first_look_trace(proposal: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "context_id": proposal["context_id"], "proposal_id": proposal["proposal_id"],
        "requested_expansion_handles": list(proposal["requested_expansion_handles"]),
        "proposal": _trace_proposal(proposal),
    }


def _no_write(
    status: str, context: Mapping[str, Any], *, error: str | None = None, raw: Mapping[str, Any] | None = None,
    planning_trace: Mapping[str, Any] | None = None, expanded_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    result = {
        "contract_version": CONTRACT_VERSION, "status": status, "model": MODEL,
        "context_id": context["context_id"], "commit_status": "no_write",
    }
    if error:
        result["error"] = error
    if raw is not None:
        result["raw_proposal"] = copy.deepcopy(dict(raw))
    if planning_trace is not None:
        result["planning_trace"] = copy.deepcopy(dict(planning_trace))
    if expanded_context is not None:
        result["expanded_context"] = copy.deepcopy(dict(expanded_context))
    return result


def run_full_field_planner(
    compiled: Mapping[str, Any], current: Mapping[str, Any], *, previous_revision: Mapping[str, Any] | None = None,
    call: Callable[..., dict] = flash_json,
) -> dict[str, Any]:
    """Run a compact first look and, only when needed, one sealed expanded look.

    Legacy callers remain valid for no-expansion proposals.  They receive a
    no-write result if a first look asks for expansion without supplying the
    previous sealed revision needed by the compiler.
    """
    raw = call(full_field_planner_prompt(compiled), model=MODEL, temperature=0.0, attempts=2,
               timeout=150, max_tokens=3500, stage="stage_c_full_field_planner")
    if raw.get("error"):
        return _no_write("provider_failed", compiled, error=str(raw["error"]), raw=raw,
                         planning_trace={"look_count": 1, "first_look": {"context_id": compiled["context_id"], "status": "provider_failed"}})
    try:
        first = validate_full_field_planner_proposal(raw, compiled, current)
    except ValueError as exc:
        return _no_write("validation_failed", compiled, error=str(exc), raw=raw,
                         planning_trace={"look_count": 1, "first_look": {"context_id": compiled["context_id"], "status": "validation_failed"}})

    first_trace = _first_look_trace(first)
    if not first["requested_expansion_handles"]:
        first_trace["status"] = "validated_final"
        first["planning_trace"] = {"look_count": 1, "first_look": first_trace}
        first.update({"status": "completed", "model": MODEL, "raw_model_output": copy.deepcopy(raw)})
        return first
    if previous_revision is None:
        first_trace["status"] = "validated_expansion_requested"
        return _no_write(
            "augmentation_unavailable", compiled,
            error="full-field planner requires previous_revision for controlled expansion",
            planning_trace={"look_count": 1, "first_look": first_trace},
        )

    try:
        expanded = augment_compiled_context(
            compiled, previous_revision, current, first["requested_expansion_handles"],
        )
    except ValueError as exc:
        first_trace["status"] = "augmentation_failed"
        return _no_write("augmentation_failed", compiled, error=str(exc),
                         planning_trace={"look_count": 1, "first_look": first_trace})

    planning_trace = {
        "look_count": 1,
        "first_look": {**first_trace, "status": "validated_expansion_requested"},
        "augmentation": {
            "base_context_id": expanded["base_context_id"], "context_id": expanded["context_id"],
            "requested_handles": list(expanded["augmentation"]["requested_handles"]),
            "inclusion_receipt": copy.deepcopy(expanded["augmentation"]["inclusion_receipt"]),
        },
    }
    if expanded["compiler_status"] != "ready":
        return _no_write("augmentation_overflow", expanded,
                         error="controlled expansion exceeded its explicit compiler budget",
                         planning_trace=planning_trace, expanded_context=expanded)

    raw_second = call(full_field_planner_prompt(expanded, final_look=True), model=MODEL, temperature=0.0, attempts=2,
                      timeout=150, max_tokens=3500, stage="stage_c_full_field_planner_second_look")
    planning_trace["look_count"] = 2
    if raw_second.get("error"):
        planning_trace["second_look"] = {"context_id": expanded["context_id"], "status": "provider_failed"}
        return _no_write("provider_failed", expanded, error=str(raw_second["error"]), raw=raw_second,
                         planning_trace=planning_trace, expanded_context=expanded)
    try:
        second = validate_full_field_planner_proposal(raw_second, expanded, current)
    except ValueError as exc:
        planning_trace["second_look"] = {"context_id": expanded["context_id"], "status": "validation_failed"}
        return _no_write("validation_failed", expanded, error=str(exc), raw=raw_second,
                         planning_trace=planning_trace, expanded_context=expanded)
    if (
        second["candidate_id"] != first["candidate_id"]
        or second["source_route"] != first["source_route"]
        or set(second["supplier_ids"]) != set(first["supplier_ids"])
    ):
        planning_trace["second_look"] = {
            "context_id": second["context_id"], "proposal_id": second["proposal_id"],
            "status": "changed_bounded_scope", "proposal": _trace_proposal(second),
        }
        return _no_write(
            "second_look_changed_scope", expanded,
            error="second model look changed the candidate, source route, or supplier cohort",
            planning_trace=planning_trace, expanded_context=expanded,
        )
    planning_trace["second_look"] = {
        "context_id": second["context_id"], "proposal_id": second["proposal_id"],
        "requested_expansion_handles": list(second["requested_expansion_handles"]),
    }
    if second["requested_expansion_handles"]:
        planning_trace["second_look"]["status"] = "requested_further_expansion"
        planning_trace["second_look"]["proposal"] = _trace_proposal(second)
        return _no_write("second_look_requested_expansion", expanded,
                         error="second model look requested further controlled expansion",
                         planning_trace=planning_trace, expanded_context=expanded)

    planning_trace["second_look"]["status"] = "validated_final"
    second.update({
        "status": "completed", "model": MODEL, "raw_model_output": copy.deepcopy(raw_second),
        "planning_trace": planning_trace, "expanded_context": copy.deepcopy(expanded),
    })
    return second


def append_full_field_planner_transition(
    current: Mapping[str, Any], compiled: Mapping[str, Any], proposal: Mapping[str, Any], *, created_at: str,
    reorientation_control: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist one selected question/task plus feedback and a concise handoff."""
    if proposal.get("context_id") != compiled.get("context_id"):
        raise ValueError("full-field planner proposal is not bound to the supplied context")
    raw = {key: copy.deepcopy(proposal[key]) for key in PROPOSAL_FIELDS}
    # Feedback is already normalized in a completed proposal; validate using
    # its original five model-owned fields.
    feedback = raw["packet_feedback"]
    raw["packet_feedback"] = {
        key: feedback[key] for key in ("use", "signals", "global_adequacy", "comparative_adequacy", "requested_handles")
    }
    validated = validate_full_field_planner_proposal(raw, compiled, current)
    control = None
    if reorientation_control is not None:
        allowed = {
            "contract_version", "checkpoint_id", "packet_id", "stage_c_snapshot_id",
            "stage_c_content_hash", "selected_candidate_id", "action",
        }
        if not isinstance(reorientation_control, Mapping) or set(reorientation_control) != allowed:
            raise ValueError("reorientation control receipt fields are invalid")
        if (
            reorientation_control.get("contract_version") != "stage_c_reorientation_route_control.v1"
            or reorientation_control.get("stage_c_snapshot_id") != current.get("snapshot_id")
            or reorientation_control.get("stage_c_content_hash") != current.get("content_hash")
            or reorientation_control.get("selected_candidate_id") != validated["candidate_id"]
            or reorientation_control.get("action") not in {"continue_current_route", "switch_question_or_route"}
            or not str(reorientation_control.get("checkpoint_id") or "").startswith("RCP-")
            or not str(reorientation_control.get("packet_id") or "").startswith("RPK-")
        ):
            raise ValueError("reorientation control receipt does not bind the selected route")
        control = copy.deepcopy(dict(reorientation_control))
    route_candidate = _candidates(compiled)[validated["candidate_id"]]
    augmentation = copy.deepcopy((proposal.get("planning_trace") or {}).get("augmentation"))
    if augmentation is not None:
        compiled_augmentation = compiled.get("augmentation") or {}
        if (
            not isinstance(augmentation, Mapping)
            or compiled.get("base_context_id") != augmentation.get("base_context_id")
            or compiled.get("context_id") != augmentation.get("context_id")
            or list(compiled_augmentation.get("requested_handles") or [])
            != list(augmentation.get("requested_handles") or [])
            or compiled_augmentation.get("inclusion_receipt") != augmentation.get("inclusion_receipt")
        ):
            raise ValueError("full-field planner expansion lineage does not match the supplied context")
    question, focus_task = _focus(compiled)
    if compiled.get("integrity", {}).get("current_revision", {}).get("snapshot_id") != current.get("snapshot_id"):
        raise ValueError("full-field planner context is stale")
    next_revision = int(current["revision"]) + 1
    successor = {
        "question_id": "UNQ-" + _hash([validated["proposal_id"], "successor"]),
        "contract_version": UNCERTAINTY_VERSION,
        "scope": "buyer" if not validated["supplier_ids"] else "comparative_field",
        "question": validated["question"], "linked_understanding_ids": [],
        "buyer_frame_ids": list(validated["buyer_frame_ids"]),
        "requirement_row_ids": list(validated["requirement_row_ids"]),
        "supplier_ids": list(validated["supplier_ids"]), "why_material": validated["why_now"],
        "current_posture": "The complete-field planner selected one canonical route; no evidence conclusion follows from that selection.",
        "possible_answer_effects": {
            "if_supported": "Record only the source-backed answer and reassess the buyer frame or selected evidence posture.",
            "if_not_supported": "Preserve the question and record the inspected route's source boundary.",
            "if_conflicting": "Preserve the conflict with source receipts before any interpretation.",
            "if_source_blocked": "Record an explicit route boundary without treating it as supplier weakness or a buyer fact.",
        },
        "proof_test": validated["proof_test"],
        "acceptable_evidence": {"preferred": [validated["source_route"]], "excluded": ["uncited_summary", "private_model_memory"]},
        "research_plan": {"route": validated["source_route"], "stop_condition": validated["stop_condition"],
                          "individual_receipts_required": True, "no_judgement_transition": True},
        "priority": "high", "expected_decision_value": "high", "estimated_cost": "bounded_route_not_yet_executed",
        "status": "funded", "coverage": {"planner_candidate_id": validated["candidate_id"], "route_executed": False},
        "attempt_ids": [], "created_revision": next_revision, "last_reassessed_revision": next_revision,
        "supersedes_question_id": question["question_id"],
    }
    existing_understandings = {
        str(item["understanding_id"]) for item in (current.get("investigation_state") or {}).get("board_understandings") or []
    }
    validate_uncertainties([successor], known_understanding_ids=existing_understandings)
    revised = _next_revision(current, created_at=created_at, stage="full_field_planner_successor_committed")
    state = revised["investigation_state"]
    next(item for item in state["uncertainties"] if item["question_id"] == question["question_id"]).update(
        {"status": "superseded", "last_reassessed_revision": next_revision}
    )
    next(item for item in state["research_tasks"] if item["task_id"] == focus_task["task_id"]).update(
        {"status": "completed", "completed_in_revision": next_revision}
    )
    state["uncertainties"].append(successor)
    task = {
        "task_id": "CRT-" + _hash([successor["question_id"], validated["source_route"]]),
        "task_kind": (
            "authoritative_tender_document_retrieval"
            if validated["source_route"] == "authoritative_tender_documents"
            else "field_evidence_synthesis"
            if validated["source_route"] == "field_evidence_synthesis"
            else "comparative_field_synthesis"
            if validated["source_route"] == "comparative_field_synthesis"
            else "bounded_supplier_source_retrieval"
        ),
        "uncertainty_id": successor["question_id"], "question": successor["question"],
        "expected_decision_effect": validated["expected_state_change"], "proof_test": successor["proof_test"],
        "buyer_frame_ids": list(successor["buyer_frame_ids"]), "requirement_row_ids": list(successor["requirement_row_ids"]),
        "supplier_ids": list(successor["supplier_ids"]),
        "allowed_write_targets": {"buyer_frame_item_ids": list(successor["buyer_frame_ids"])},
        "source_route": validated["source_route"], "stop_condition": validated["stop_condition"],
        **({"source_budget": {
                "max_sources": int(route_candidate["source_budget"]["max_sources"]),
                "max_supplier_scopes": len(validated["supplier_ids"]),
            }} if validated["source_route"] == "identity_resolution" else {}),
        "planner_receipt": {
            "proposal_id": validated["proposal_id"], "context_id": compiled["context_id"],
            "candidate_id": validated["candidate_id"], "supporting_ids": list(validated["supporting_ids"]),
            **({"reorientation_control": control} if control is not None else {}),
            **({
                "context_lineage": {
                    "base_context_id": augmentation["base_context_id"],
                    "expanded_context_id": augmentation["context_id"],
                    "requested_handles": list(augmentation["requested_handles"]),
                },
            } if augmentation is not None else {}),
        },
        "status": "queued", "created_in_revision": next_revision,
    }
    state["research_tasks"].append(validate_research_task(revised, task))
    state["receipts"].append({
        "receipt_id": "PFR-" + _hash([validated["proposal_id"], next_revision]),
        "contract_version": PACKET_FEEDBACK_VERSION, "receipt_type": "planner_packet_feedback",
        "proposal_id": validated["proposal_id"], "task_id": task["task_id"],
        "feedback": validated["packet_feedback"], "created_at": created_at,
    })
    if control is not None:
        state["receipts"].append({
            "receipt_id": "ROR-" + _hash([control, validated["proposal_id"], next_revision]),
            "contract_version": "stage_c_reorientation_route_control.v1",
            **{key: value for key, value in control.items() if key != "contract_version"},
            "proposal_id": validated["proposal_id"], "task_id": task["task_id"],
            "created_at": created_at,
        })
    if augmentation is not None:
        state["receipts"].append({
            "receipt_id": "PCR-" + _hash([validated["proposal_id"], augmentation, next_revision]),
            "contract_version": CONTRACT_VERSION,
            "receipt_type": "planner_controlled_expansion",
            "proposal_id": validated["proposal_id"], "task_id": task["task_id"],
            "base_context_id": augmentation["base_context_id"],
            "expanded_context_id": augmentation["context_id"],
            "requested_handles": list(augmentation["requested_handles"]),
            "inclusion_receipt": copy.deepcopy(augmentation["inclusion_receipt"]),
            "created_at": created_at,
        })
    note = {
        "note_id": "IHN-" + _hash([validated["proposal_id"], next_revision]),
        "contract_version": INVESTIGATOR_HANDOFF_NOTE_VERSION, "board_id": revised["board_id"],
        "stage_c_revision": next_revision, "turn_id": question["question_id"],
        "scope": {"supplier_ids": list(successor["supplier_ids"]), "requirement_row_ids": list(successor["requirement_row_ids"]),
                  "understanding_ids": [], "uncertainty_ids": [question["question_id"], successor["question_id"]]},
        "decision_action": "retrieve", "rationale": validated["why_now"],
        "decisive_object_ids": [question["question_id"], successor["question_id"], task["task_id"]],
        "alternatives_considered": [{"action": "reassess", "deferred_reason": "Other advertised routes remain available after this bounded question is receipted.",
                                     "object_ids": [question["question_id"]]}],
        "changed_understanding_ids": [], "changed_uncertainty_ids": [question["question_id"], successor["question_id"]],
        "remaining_uncertainty": successor["question"],
        "recommended_next_inspection": {"canonical_id": task["task_id"], "reason": "Execute the selected bounded route and preserve its stop receipt."},
        "confidence": {"level": "moderate", "basis_object_ids": [successor["question_id"]]},
        "limitations": ["This is a question-selection rationale, not evidence or a buyer judgement."],
        "materiality": "material", "created_revision": next_revision, "created_at": created_at, "supersedes_note_id": None,
    }
    state.setdefault("investigator_handoff_notes", []).append(
        validate_investigator_handoff_note(revised, note, expected_revision=next_revision)
    )
    state["trail"].append({
        "trail_id": "CTL-" + _hash([validated["proposal_id"], next_revision]),
        "event": "full_field_planner_successor_committed",
        "finding": "Selected one bounded buyer-confidence question from deterministic full-field route candidates.",
        "source_refs": [validated["candidate_id"], successor["question_id"], task["task_id"]], "created_at": created_at,
    })
    return _seal_revision(revised)


def append_full_field_replanning_transition(
    current: Mapping[str, Any], *, completed_question_id: str, created_at: str,
) -> dict[str, Any]:
    """Return a completed bounded route to full-field question selection."""
    state = current.get("investigation_state") or {}
    completed = next((item for item in state.get("uncertainties") or []
                      if item.get("question_id") == completed_question_id), None)
    if not completed or completed.get("status") not in {"answered", "source_blocked", "exhausted"}:
        raise ValueError("full-field replanning requires one completed bounded uncertainty")
    if any(item.get("supersedes_question_id") == completed_question_id
           for item in state.get("uncertainties") or []):
        raise ValueError("completed uncertainty already has a successor")
    frozen_ids = [int(value) for value in (current.get("frozen_field") or {}).get("supplier_ids") or []]
    if not frozen_ids:
        raise ValueError("full-field replanning requires the frozen supplier field")
    next_revision = int(current["revision"]) + 1
    question_text = "Which unresolved buyer question should be investigated next across an evidence-comparable frozen-field cohort?"
    successor = {
        "question_id": "UNQ-" + _hash([completed_question_id, current["snapshot_id"], "full_field_replan"]),
        "contract_version": UNCERTAINTY_VERSION, "scope": "comparative_field", "question": question_text,
        "linked_understanding_ids": [], "buyer_frame_ids": list(completed.get("buyer_frame_ids") or []),
        "requirement_row_ids": [], "supplier_ids": frozen_ids,
        "why_material": "The bounded route is complete; the whole field must be reconsidered before funding another question.",
        "current_posture": "The previous route is receipted. Its result is context for planning, not permission to repeat or broaden that route automatically.",
        "possible_answer_effects": {
            "if_supported": "Fund one bounded field question and source route; planning alone changes no supplier judgement.",
            "if_not_supported": "Choose a different material uncertainty from the complete field.",
            "if_conflicting": "Surface the canonical conflict before choosing a source route.",
            "if_source_blocked": "Record the planning boundary without treating it as supplier evidence.",
        },
        "proof_test": "The next question cites canonical field evidence, can materially refine buyer confidence, names an available route for its selected cohort, and has individual receipt stop conditions.",
        "acceptable_evidence": {"preferred": ["canonical_board_state", "deterministic_route_candidates"],
                                "excluded": ["private_model_memory", "automatic_previous_route_extension"]},
        "research_plan": {"route": "full_field_context_planning", "max_successor_tasks": 1,
                          "stop_condition": "Stop after selecting one bounded question with a route, proof test and individual receipts.",
                          "no_judgement_transition": True},
        "priority": "high", "expected_decision_value": "high", "estimated_cost": "one_context_compiled_planner_turn",
        "status": "open", "coverage": {"returned_from_question_id": completed_question_id}, "attempt_ids": [],
        "created_revision": next_revision, "last_reassessed_revision": next_revision,
        "supersedes_question_id": completed_question_id,
    }
    existing_understandings = {str(item["understanding_id"]) for item in state.get("board_understandings") or []}
    validate_uncertainties([successor], known_understanding_ids=existing_understandings)
    revised = _next_revision(current, created_at=created_at, stage="full_field_replanning_queued")
    revised_state = revised["investigation_state"]
    completed_revised = next(
        item for item in revised_state["uncertainties"]
        if item.get("question_id") == completed_question_id
    )
    completion_reason = str((completed_revised.get("coverage") or {}).get("completion_reason") or "").strip()
    completed_revised.update({
        "current_posture": (
            "The bounded route answered this question with receipted evidence."
            if completed_revised["status"] == "answered" else
            "The bounded route is source-blocked after receipting every identified route; absence of an answer is not negative evidence."
            if completed_revised["status"] == "source_blocked" else
            "The bounded route is exhausted with its attempts and source coverage preserved."
        ),
        "estimated_cost": "bounded_route_completed",
        "last_reassessed_revision": next_revision,
        "coverage": {
            **completed_revised.get("coverage", {}),
            "returned_to_full_field_planning": True,
            **({"completion_reason": completion_reason} if completion_reason else {}),
        },
    })
    revised_state["uncertainties"].append(successor)
    task = {
        "task_id": "CRT-" + _hash([successor["question_id"], "full_field_context_planning"]),
        "task_kind": "full_field_investigation_planning", "uncertainty_id": successor["question_id"],
        "question": question_text, "expected_decision_effect": "Choose one bounded next investigation question and route; do not assess or select suppliers.",
        "proof_test": successor["proof_test"], "buyer_frame_ids": list(successor["buyer_frame_ids"]),
        "requirement_row_ids": [], "supplier_ids": frozen_ids,
        "allowed_write_targets": {"buyer_frame_item_ids": list(successor["buyer_frame_ids"])},
        "planning_bounds": {"full_field_required": True, "max_successor_tasks": 1,
                            "returned_from_question_id": completed_question_id},
        "source_route": "compiled_board_context", "stop_condition": successor["research_plan"]["stop_condition"],
        "status": "queued", "created_in_revision": next_revision,
    }
    revised_state["research_tasks"].append(validate_research_task(revised, task))
    note = {
        "note_id": "IHN-" + _hash([successor["question_id"], next_revision]),
        "contract_version": INVESTIGATOR_HANDOFF_NOTE_VERSION, "board_id": revised["board_id"],
        "stage_c_revision": next_revision, "turn_id": completed_question_id,
        "scope": {"supplier_ids": [], "requirement_row_ids": [], "understanding_ids": [],
                  "uncertainty_ids": [completed_question_id, successor["question_id"]]},
        "decision_action": "reassess", "rationale": "The bounded route is complete and control returns to full-field question selection.",
        "decisive_object_ids": [completed_question_id, successor["question_id"], task["task_id"]],
        "alternatives_considered": [{"action": "retrieve", "deferred_reason": "No prior route is extended before a fresh field comparison.",
                                     "object_ids": [completed_question_id]}],
        "changed_understanding_ids": [],
        "changed_uncertainty_ids": [completed_question_id, successor["question_id"]],
        "remaining_uncertainty": question_text,
        "recommended_next_inspection": {"canonical_id": task["task_id"], "reason": "Compile the current field map and choose one material route."},
        "confidence": {"level": "high", "basis_object_ids": [completed_question_id]},
        "limitations": ["This lifecycle transition adds no evidence and makes no buyer or supplier judgement."],
        "materiality": "material", "created_revision": next_revision, "created_at": created_at, "supersedes_note_id": None,
    }
    revised_state.setdefault("investigator_handoff_notes", []).append(
        validate_investigator_handoff_note(revised, note, expected_revision=next_revision)
    )
    revised_state["trail"].append({
        "trail_id": "CTL-" + _hash([successor["question_id"], next_revision]), "event": "full_field_replanning_queued",
        "finding": "Returned a completed bounded route to context-compiled full-field planning.",
        "source_refs": [completed_question_id, successor["question_id"], task["task_id"]], "created_at": created_at,
    })
    return _seal_revision(revised)

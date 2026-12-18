#!/usr/bin/env python3
"""Stage C thesis-test admission — the minimal control loop for the thesis-led redesign.

Implements the smallest schema surface needed to make the Phase 0 oracle's T1 loop
real (controller admits a thesis test → route chosen afterward → evidence updates
the thesis → the changed thesis changes the next controller decision), per
ops/active_board_stage_c_thesis_investigator_contract.md §5 and
lab/2026-07-14_stage_c_thesis_phase0/phase1_order.md steps 2–4.

Additive only: v2 understandings retain every v1 field; `thesis_tests` is a new
`investigation_state` key; nothing here edits frozen Stage D/compiler behaviour.
All functions are deterministic and side-effect-free (state in, new state out).
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Mapping

import active_board_stage_c_critic as critic

UNDERSTANDING_V2 = "stage_c_board_understanding.v2"
THESIS_TEST_V1 = "stage_c_thesis_test.v1"
TRANSITION_RECEIPT_V1 = "stage_c_thesis_transition_receipt.v1"

BUYER_FAMILIES = {
    "procurement_rationale", "service_architecture", "supplier_archetype",
    "market_structure", "relationship_behaviour", "scale_posture",
    "geographic_posture", "continuity_change", "specification_evaluation",
    "institutional_context",
}
SUPPLIER_FAMILIES = {
    "appointment_network", "capability_scope", "portfolio_shape_specialism",
    "population_service_context", "delivery_model_partnership",
    "buyer_relationship", "scale_complexity", "geography_footprint",
    "trajectory_currentness", "requirement_relative_scope",
    "buyer_relative_alignment", "current_evidence", "field_topology",
}
PROPOSITION_KINDS = {"buyer", "supplier", "comparative"}
INTERPRETATION_LAYERS = {
    "buyer", "intrinsic_supplier", "buyer_relative", "supplier_requirement",
    "comparative_field",
}
THESIS_STATUSES = {
    "reasoned_hypothesis", "under_test", "provisionally_supported",
    "source_blocked", "challenged", "supported", "weakened", "narrowed",
    "split", "superseded", "retired_immaterial",
}
TEST_TYPES = {
    "form", "strengthen", "weaken", "falsify", "qualify",
    "distinguish_alternatives", "test_currentness", "test_trajectory",
    "test_buyer_applicability", "test_differentiation", "propagate",
}
TEST_STATUSES = {
    "admitted", "compiled", "researching", "answered", "unchanged",
    "source_blocked", "exhausted", "rejected",
}
# held board/evidence → graph → cached → official → identity-confirmed own site
# → entity-qualified open web last (contract §5.3).
ROUTE_CLASS_ORDER = {
    "held_substrate": 0, "graph_reusable": 1, "cached_source": 2,
    "official_source": 3, "own_site_identity_confirmed": 4,
    # bounded candidate discovery: the only site-shaped option while identity is
    # unconfirmed (contract §3.3); same tier as own-site work, before open web
    "identity_candidate_discovery": 4, "open_web": 5,
}
# Conclusions Stage C may never hold (contract §7); rejected wherever they appear.
FORBIDDEN_KEYS = {
    "rank", "ranking", "pick", "winner", "viable", "viability", "icp",
    "commercial_selection", "score", "shortlist_position", "stage_d_outcome",
    "preference", "buyer_preference", "requirement_satisfied", "buyer_pick",
}

_TEST_REQUIRED = [
    "test_id", "linked_thesis_ids", "test_type", "question_id", "question",
    "why_now", "possible_transitions", "minimum_sufficient_answer",
    "proof_standard", "temporal_scope", "acceptable_evidence_classes",
    "permitted_source_routes", "resource_ceiling", "stop_condition",
    "allowed_write_targets", "status",
]
_THESIS_REQUIRED = [
    "family", "proposition_kind", "interpretation_layer",
    "applicability_boundary", "competing_interpretations",
    "disconfirming_evidence_ids", "testable_predictions",
    "investigation_consequences", "validation",
]
# v1 fields every v2 understanding must still carry (contract §2.1).
_V1_REQUIRED = [
    "understanding_id", "statement", "epistemic_status", "scope", "subjects",
    "supporting_evidence_ids", "supporting_structure_ids", "missing_evidence",
    "coverage_context", "temporal_posture", "material_effect", "reversal_test",
    "created_from_question_id", "opportunity_specific", "created_revision",
]


def _hash(value: Any, length: int = 20) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _find_forbidden(obj: Any, path: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            where = f"{path}.{k}" if path else str(k)
            if str(k).lower() in FORBIDDEN_KEYS:
                hits.append(where)
            hits.extend(_find_forbidden(v, where))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hits.extend(_find_forbidden(v, f"{path}[{i}]"))
    return hits


def validate_thesis_understanding_v2(und: Mapping[str, Any]) -> list[str]:
    """Return validation errors for a v2 thesis understanding (empty = valid)."""
    errs = [f"missing v1 field: {f}" for f in _V1_REQUIRED if f not in und]
    if "statement" in und and not und.get("statement"):
        errs.append("statement is empty")
    if und.get("contract_version") != UNDERSTANDING_V2:
        errs.append(f"contract_version must be {UNDERSTANDING_V2}")
    if not und.get("opportunity_specific", False):
        errs.append("thesis must be opportunity_specific (board-only)")
    thesis = und.get("thesis")
    if not isinstance(thesis, Mapping):
        return errs + ["missing thesis block"]
    errs += [f"thesis missing: {f}" for f in _THESIS_REQUIRED if f not in thesis]
    kind = thesis.get("proposition_kind")
    if kind not in PROPOSITION_KINDS:
        errs.append(f"invalid proposition_kind: {kind}")
    family = thesis.get("family")
    valid_families = BUYER_FAMILIES if kind == "buyer" else SUPPLIER_FAMILIES
    if kind in ("buyer", "supplier") and family not in valid_families:
        errs.append(f"family {family!r} not a typed {kind} family")
    if thesis.get("interpretation_layer") not in INTERPRETATION_LAYERS:
        errs.append(f"invalid interpretation_layer: {thesis.get('interpretation_layer')}")
    if und.get("epistemic_status") not in THESIS_STATUSES:
        errs.append(f"invalid epistemic_status: {und.get('epistemic_status')}")
    if not (und.get("supporting_evidence_ids") or und.get("supporting_structure_ids")):
        errs.append("thesis must cite at least one evidence or structure id")
    cons = thesis.get("investigation_consequences") or {}
    if not (cons.get("question_ids") or cons.get("propagation_targets")
            or cons.get("narrowing_conditions")):
        errs.append("thesis must carry a question consequence")
    # Formation rule (contract §4.3): every thesis — buyer, supplier or
    # comparative — keeps at least one live competing explanation unless it
    # explicitly states why the evidence uniquely explains it. Fresh-eyes
    # finding #2 (2026-07-15): this was previously scoped to kind == "buyer"
    # only, so intrinsic/supplier theses had zero enforcement of the rule.
    live_alts = any(ci.get("status") == "live"
                    for ci in thesis.get("competing_interpretations") or [])
    if not live_alts and not thesis.get("uniquely_explained_basis"):
        errs.append(f"{kind} thesis requires a live competing interpretation "
                    "or an explicit uniquely_explained_basis (contract §4.3)")
    errs += [f"forbidden conclusion field: {p}" for p in _find_forbidden(und)]
    return errs


def validate_thesis_test(test: Mapping[str, Any]) -> list[str]:
    """Contract §5.2. The admission-shaped test object, before any route runs."""
    errs = [f"missing field: {f}" for f in _TEST_REQUIRED if f not in test]
    if test.get("contract_version") != THESIS_TEST_V1:
        errs.append(f"contract_version must be {THESIS_TEST_V1}")
    if test.get("test_type") not in TEST_TYPES:
        errs.append(f"invalid test_type: {test.get('test_type')}")
    if test.get("status") not in TEST_STATUSES | {"proposed"}:
        errs.append(f"invalid status: {test.get('status')}")
    if not test.get("linked_thesis_ids"):
        errs.append("test must link at least one thesis (generic tasks are invalid)")
    if not test.get("possible_transitions"):
        errs.append("test must declare its possible transitions")
    for route in test.get("permitted_source_routes", []):
        if route.get("route_class") not in ROUTE_CLASS_ORDER:
            errs.append(f"unknown route_class: {route.get('route_class')}")
    errs += [f"forbidden conclusion field: {p}" for p in _find_forbidden(test)]
    return errs


_QUESTION_REQUIRED = ["question_id", "route_class", "expected_decision_value"]
_VALUE_LEVELS = {"high", "medium", "low"}


def validate_open_question(q: Mapping[str, Any]) -> list[str]:
    """Schema validity for a queue entry. NOTE (fresh-eyes finding 2, accepted):
    these fields are still self-declared; making them derived consequences of the
    linked thesis/uncertainty/materiality is phase1_order.md step 5. This validator
    guarantees shape, not truthfulness."""
    errs = [f"open question missing: {f}" for f in _QUESTION_REQUIRED if f not in q]
    if q.get("route_class") is not None and q.get("route_class") not in ROUTE_CLASS_ORDER:
        errs.append(f"unknown route_class: {q.get('route_class')}")
    if q.get("expected_decision_value") is not None \
            and q.get("expected_decision_value") not in _VALUE_LEVELS:
        errs.append(f"unknown expected_decision_value: {q.get('expected_decision_value')}")
    errs += [f"forbidden conclusion field: {p}" for p in _find_forbidden(q)]
    return errs


def admit_thesis_test(state: Mapping[str, Any], test: Mapping[str, Any],
                      revision: int) -> dict[str, Any]:
    """Controller admission: question first, source route second.

    Returns a new investigation_state with the admitted test and an admission
    receipt appended. Raises ValueError with every defect when admission fails.
    """
    errs = validate_thesis_test(test)
    questions = {q.get("question_id"): q for q in state.get("open_questions", [])}
    if test.get("question_id") not in questions:
        errs.append(f"test question_id not in open_questions: {test.get('question_id')}")
    for q in state.get("open_questions", []):
        errs += validate_open_question(q)
    understandings = {u.get("understanding_id"): u
                      for u in state.get("board_understandings", [])}
    for tid in test.get("linked_thesis_ids", []):
        linked = understandings.get(tid)
        if linked is None:
            errs.append(f"linked thesis not on board: {tid}")
        elif linked.get("contract_version") != UNDERSTANDING_V2:
            errs.append(f"linked thesis {tid} is not a v2 thesis understanding")
        elif linked.get("epistemic_status") in ("superseded", "retired_immaterial"):
            errs.append(f"linked thesis {tid} is no longer active")
    existing = {t.get("test_id") for t in state.get("thesis_tests", [])}
    if test.get("test_id") in existing:
        errs.append(f"duplicate test_id: {test.get('test_id')}")
    if errs:
        raise ValueError("thesis test admission rejected: " + "; ".join(errs))

    new_state = copy.deepcopy(dict(state))
    admitted = dict(test)
    admitted["status"] = "admitted"
    admitted["admitted_revision"] = revision
    new_state.setdefault("thesis_tests", []).append(admitted)
    new_state.setdefault("receipts", []).append({
        "receipt_type": "thesis_test_admission",
        "receipt_id": "TTA-" + _hash([test["test_id"], revision]),
        "test_id": test["test_id"],
        "question_id": test["question_id"],
        "linked_thesis_ids": list(test["linked_thesis_ids"]),
        "revision": revision,
    })
    # D0 receipt-coverage model: admission carries no transition, so this is
    # always the deterministic no-model-call receipt — but it is minted for
    # EVERY admission, because readiness condition 7 counts every supplier
    # whose provenance shows a `thesis_test_admission` receipt with no
    # "where required" filter (active_board_stage_c_critic.py docstring).
    new_state.setdefault("receipts", []).append(critic.not_required_receipt(
        admission_or_transition_id=test["test_id"], revision=revision,
        trigger_ids=["admission_no_transition"],
        basis={"path": "admission_no_transition"},
        **critic.state_subject_ref(new_state)))
    return new_state


def apply_thesis_transition(state: Mapping[str, Any], proposal: Mapping[str, Any],
                            revision: int) -> dict[str, Any]:
    """Apply one validated thesis transition for one answered/unchanged test.

    proposal: {test_id, result: answered|unchanged|source_blocked, cited_evidence_ids,
               transition: {kind: narrowed|strengthened|weakened|split|unchanged,
                            successor_understanding: <v2 understanding>|None},
               answers_question_ids: [...]}
    History is never edited: a narrowing appends a successor and marks the prior
    thesis superseded via supersedes linkage on the successor.
    """
    errs: list[str] = []
    tests = {t.get("test_id"): t for t in state.get("thesis_tests", [])}
    test = tests.get(proposal.get("test_id"))
    if test is None:
        raise ValueError(f"no admitted test: {proposal.get('test_id')}")
    if test.get("status") not in ("admitted", "compiled", "researching"):
        raise ValueError(f"test {test['test_id']} not open (status={test.get('status')})")
    result = proposal.get("result")
    if result not in ("answered", "unchanged", "source_blocked"):
        errs.append(f"invalid result: {result}")

    transition = proposal.get("transition") or {}
    successor = transition.get("successor_understanding")
    if result == "answered":
        if not proposal.get("cited_evidence_ids"):
            errs.append("an answered test must cite evidence ids")
        if transition.get("kind") in ("narrowed", "strengthened", "weakened", "split"):
            if not isinstance(successor, Mapping):
                errs.append("semantic transition requires a successor understanding")
            else:
                errs += validate_thesis_understanding_v2(successor)
                target_id = successor.get("supersedes_understanding_id")
                if target_id not in test["linked_thesis_ids"]:
                    errs.append("successor must supersede a linked thesis")
                target = next((u for u in state.get("board_understandings", [])
                               if u.get("understanding_id") == target_id), None)
                if target is not None and target.get("epistemic_status") in (
                        "superseded", "retired_immaterial"):
                    errs.append(f"cannot re-supersede inactive thesis {target_id}")
                cited = set(proposal.get("cited_evidence_ids", []))
                if not cited & set(successor.get("supporting_evidence_ids", [])):
                    errs.append("successor must be supported by the cited evidence")
    elif successor is not None:
        errs.append(f"result {result} cannot carry a successor understanding")
    # A task answers exactly one question/attempt (contract §5.3): closure is
    # bounded to the test's own question plus the linked theses' declared
    # question consequences — never an arbitrary id.
    understandings = {u.get("understanding_id"): u
                      for u in state.get("board_understandings", [])}
    permitted_closures = {test.get("question_id")}
    for tid in test.get("linked_thesis_ids", []):
        cons = ((understandings.get(tid) or {}).get("thesis") or {}) \
            .get("investigation_consequences") or {}
        permitted_closures.update(cons.get("question_ids") or [])
    out_of_scope = set(proposal.get("answers_question_ids", [])) - permitted_closures
    if out_of_scope:
        errs.append(f"answers_question_ids outside test scope: {sorted(out_of_scope)}")

    # D0/D6: every applied transition mints a critic receipt (receipt-coverage
    # model — see active_board_stage_c_critic.py docstring). A transition with
    # no successor (unchanged/source_blocked, or an answered task that carries
    # no semantic transition) has nothing for the critic predicate to test and
    # is deterministically not-required. A transition WITH a successor is
    # tested for real; when required, the gate (D6) refuses admission unless
    # the proposal already carries a bound, non-stale, non-`call_failed`
    # critic receipt AND a disposition for every material challenge item.
    has_successor = result == "answered" and isinstance(successor, Mapping)
    if has_successor:
        critic_required, critic_trigger_ids, critic_predicate_basis = critic.critic_predicate(
            proposal, successor, state)
    else:
        critic_required, critic_trigger_ids, critic_predicate_basis = (
            False, [], {"path": "no_successor_transition"})
    if critic_required:
        errs += critic.validate_critic_gate(proposal, successor, state)

    if errs:
        raise ValueError("thesis transition rejected: " + "; ".join(errs))

    new_state = copy.deepcopy(dict(state))
    for t in new_state["thesis_tests"]:
        if t["test_id"] == test["test_id"]:
            t["status"] = result if result != "answered" else "answered"
            t["resolved_revision"] = revision
    if result == "answered" and isinstance(successor, Mapping):
        for u in new_state.get("board_understandings", []):
            if u.get("understanding_id") == successor["supersedes_understanding_id"]:
                u["epistemic_status"] = "superseded"
                u["superseded_by_understanding_id"] = successor["understanding_id"]
                u["last_reassessed_revision"] = revision
        new_state.setdefault("board_understandings", []).append(dict(successor))
    # close the question(s) this attempt answers; a failed/blocked task never does.
    closed = set(proposal.get("answers_question_ids", []) if result == "answered" else [])
    for q in new_state.get("open_questions", []):
        if q.get("question_id") in closed:
            q["open"] = False
            q["closed_by_test_id"] = test["test_id"]
            q["closed_revision"] = revision
    new_state.setdefault("receipts", []).append({
        "receipt_type": "thesis_transition",
        "contract_version": TRANSITION_RECEIPT_V1,
        "receipt_id": "TTR-" + _hash([test["test_id"], result, revision]),
        "test_id": test["test_id"],
        "result": result,
        "transition_kind": transition.get("kind"),
        "cited_evidence_ids": sorted(proposal.get("cited_evidence_ids", [])),
        "successor_understanding_id": (successor or {}).get("understanding_id"),
        "closed_question_ids": sorted(closed),
        "revision": revision,
    })
    subject_ref = critic.state_subject_ref(new_state)
    if critic_required:
        # gate already validated this receipt is bound, fresh and fully
        # dispositioned above -- appending it here is what "mints one per
        # applied transition" means for the required path (D0): the critic's
        # OWN model call happens earlier, outside this pure function, when the
        # proposal was prepared (active_board_stage_c_critic.run_critic).
        new_state["receipts"].append(dict(proposal["critic_receipt"]))
    else:
        new_state["receipts"].append(critic.not_required_receipt(
            admission_or_transition_id=test["test_id"], revision=revision,
            trigger_ids=[], basis=critic_predicate_basis, **subject_ref))
    return new_state


def has_open_admitted_test(state: Mapping[str, Any]) -> bool:
    return any(t.get("status") in ("admitted", "compiled", "researching")
               for t in state.get("thesis_tests", []))


def full_field_planner_permitted(state: Mapping[str, Any]) -> tuple[bool, str]:
    """Phase 1 step 3 guard: once thesis-test admission is live for a board, the
    generic route-bucket planner is unreachable. Loud refusal (raise at the call
    site), not a silent fallback; the refusal receipt lands with the caller's
    revision, not here (this function is pure).

    Key PRESENCE decides: a board that has a `thesis_tests` key — even an empty
    list — is thesis-enabled and never falls back (fresh-eyes finding 5). Only a
    board with no such key at all is a legacy v1 board."""
    if "thesis_tests" in state:
        return False, ("thesis-test admission is active for this board: the generic "
                       "field_pattern/route-bucket planner is not a permitted "
                       "question source (phase1_order.md step 3)")
    return True, "no thesis-test state present (legacy v1 board)"


def next_question(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """Deterministic cheapest-material-unresolved-question selection.

    Question objects (investigation_state.open_questions) carry their own declared
    basis: {question_id, open, gate_decisive, expected_decision_value
    (high|medium|low), route_class, cost_rank (int, lower = cheaper)}.
    Order: open → decision value → source-route order (held substrate is always
    cheapest; open web always last) → gate-decisive as tiebreak → declared cost →
    question_id (total order, replayable). Route order before gate-decisiveness is
    deliberate: exhausting held/official evidence for a high-value interpretation
    precedes register lookups of equal value, and both precede any website work.
    """
    value_rank = {"high": 0, "medium": 1, "low": 2}
    candidates = [q for q in state.get("open_questions", []) if q.get("open", True)]
    if not candidates:
        return None
    return min(candidates, key=lambda q: (
        value_rank.get(q.get("expected_decision_value", "low"), 2),
        ROUTE_CLASS_ORDER.get(q.get("route_class"), 9),
        0 if q.get("gate_decisive") else 1,
        q.get("cost_rank", 9),
        str(q.get("question_id")),
    ))

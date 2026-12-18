#!/usr/bin/env python3
"""Promotion: validated formation theses become typed v2 board understandings.

Closes the formation → investigation loop: view/composed theses (formation-local
proposals that passed validation) are deterministically mapped into
`stage_c_board_understanding.v2` objects and the composition's prioritised
questions become open questions — at which point the existing thesis-test
admission machinery (T1 loop) takes over. Composed theses cite their promoted
view theses via supporting_understanding_ids: the thesis levels, canonical.

Deterministic and replayable; every promoted object passes
validate_thesis_understanding_v2 or promotion raises.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Mapping

import active_board_stage_c_critic as critic
from active_board_stage_c_thesis_admission import (
    ROUTE_CLASS_ORDER,
    UNDERSTANDING_V2,
    validate_thesis_understanding_v2,
)

# view kind → (supplier thesis family, interpretation layer)
FAMILY_BY_VIEW_KIND = {
    "buyer_relationship": ("buyer_relationship", "intrinsic_supplier"),
    "service_line": ("capability_scope", "intrinsic_supplier"),
    "trajectory": ("trajectory_currentness", "intrinsic_supplier"),
    "housing_support_population": ("population_service_context", "intrinsic_supplier"),
    "requirement_gates": ("requirement_relative_scope", "supplier_requirement"),
}
_ROUTE_MAP = {"held_substrate": "held_substrate",
              "official_source": "official_source", "other": "open_web"}


def _hash(value: Any, length: int = 14) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _question_objects(formation: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Composition prioritised questions → open questions (bootstrap basis:
    route validated against the route order; full derived basis arrives when
    these are admitted as thesis tests through the existing machinery)."""
    comp = formation.get("composition_output") or {}
    answered = {json.dumps(q, sort_keys=True)
                for q in formation.get("zoom_answered_questions") or []}
    out = []
    for q in comp.get("prioritised_questions", []):
        if json.dumps(q, sort_keys=True) in answered:
            continue  # already resolved by a zoom during formation
        route = _ROUTE_MAP.get(q.get("route_suggestion"), "open_web")
        out.append({
            "question_id": "FQ-" + _hash([q.get("question")]),
            "question": q.get("question"),
            "open": True,
            "route_class": route,
            "cost_rank": ROUTE_CLASS_ORDER.get(route, 8),
            "expected_decision_value": "high" if (q.get("rank") or 9) <= 2 else "medium",
            "gate_decisive": False,
            "derived": False,  # bootstrap: full derivation at test admission
            "source": "thesis_formation_composition",
            "event_ids": list(q.get("event_ids") or []),
        })
    return out


def _base_understanding(t: Mapping[str, Any], *, uid: str, family: str,
                        layer: str, supplier_id: Any, revision: int,
                        question_ids: list[str], view_kind: str | None,
                        supporting_understanding_ids: list[str]) -> dict[str, Any]:
    missing = list(t.get("missing_evidence") or [])
    basis = t.get("uniquely_explained_basis")
    raw_alts = t.get("competing_interpretations") or []
    if raw_alts:
        alts = [dict(a) for a in raw_alts]
    elif basis:
        # the worker explicitly stated why no alternative is plausible
        # (contract §4.3 "where plausible") — nothing to synthesize.
        alts = []
    else:
        # fresh-eyes finding #2 (2026-07-15): this used to fire silently for
        # ANY empty competing_interpretations, including from a worker that
        # simply never supplied one — that gap is now closed upstream at
        # validate_view_output for view theses. This path is now reachable
        # only for composed theses, which do not collect their own
        # alternative from the worker (they build on already-alternative-
        # bearing view theses) — flagged `synthesized` so it is never
        # mistaken for a worker-declared claim, and for any pre-existing
        # recorded formation state from before the upstream gate landed.
        alts = [{
            "interpretation_id": "ALT-" + _hash([uid]),
            "statement": "The held records may not support this reading once the "
                         "named missing evidence is obtained.",
            "status": "live", "supporting_evidence_ids": [], "contrary_evidence_ids": [],
            "synthesized": True,
        }]
    for i, a in enumerate(alts):
        a.setdefault("interpretation_id", f"ALT-{_hash([uid, i])}")
        a.setdefault("supporting_evidence_ids", [])
        a.setdefault("contrary_evidence_ids", [])
        a.setdefault("status", "live")
    return {
        "understanding_id": uid,
        "contract_version": UNDERSTANDING_V2,
        "statement": t.get("statement"),
        "epistemic_status": "reasoned_hypothesis",
        "scope": "supplier_capability" if layer != "supplier_requirement"
                 else "supplier_requirement",
        "subjects": {"supplier_id": supplier_id},
        "supporting_evidence_ids": sorted(t.get("supporting_event_ids") or []),
        "supporting_structure_ids": [],
        "supporting_understanding_ids": supporting_understanding_ids,
        "contrary_evidence_ids": sorted(t.get("contrary_or_neutral_event_ids") or []),
        "missing_evidence": missing,
        "coverage_context": {"origin": "thesis_formation",
                             "view_kind": view_kind,
                             "formation_thesis_id": t.get("thesis_id"),
                             "render_variant": t.get("render_variant", "base")},
        "temporal_posture": {"note": t.get("temporal_note") or "unassessed",
                             "currentness": "unresolved"},
        "material_effect": ("funds_material_uncertainty" if question_ids
                            else "context"),
        "reversal_test": (missing[0] if missing else
                          "Direct authoritative evidence contradicting the "
                          "cited records."),
        "created_from_question_id": None,
        "opportunity_specific": True,
        "created_revision": revision,
        "supersedes_understanding_id": None,
        "thesis": {
            "family": family,
            "proposition_kind": "supplier",
            "interpretation_layer": layer,
            "applicability_boundary": {"supplier_ids": [supplier_id],
                                       "buyer_ids": [], "requirement_row_ids": [],
                                       "time_window": {}},
            "competing_interpretations": alts,
            "uniquely_explained_basis": basis,
            "disconfirming_evidence_ids": [],
            "testable_predictions": [],
            "investigation_consequences": {"question_ids": question_ids,
                                           "propagation_targets": [],
                                           "narrowing_conditions": []},
            "validation": {"proof_standard": "held official award records",
                           # D8: computed, not asserted -- proposal=None is the
                           # promotion-no-transition path, deterministically
                           # False (active_board_stage_c_critic.critic_predicate).
                           "critic_required": critic.critic_predicate(None, None, {})[0],
                           "deterministic_transition_receipt_id": None},
        },
    }


def promote_formation_theses(state: Mapping[str, Any], *, supplier_id: Any,
                             frozen_supplier_ids: Iterable[Any],
                             revision: int,
                             coverage_structure_id: str | None = None
                             ) -> dict[str, Any]:
    """Promote all validated formation theses + register open questions.

    Returns a new state with board_understandings extended (view theses first,
    then composed theses citing them), open_questions extended, and a promotion
    receipt appended to thesis_formation. Raises if any promoted object fails
    v2 validation — promotion never writes a partially valid batch.

    `frozen_supplier_ids` is required and checked before anything else writes:
    fresh-eyes finding #1 (2026-07-15) found promotion would happily canonicalize
    a reference-entity/historical-winner supplier_id with full typed supplier
    thesis status, directly violating contract §2.3 ("a reference entity can
    never be silently promoted by a thesis transition").
    """
    frozen = {int(s) for s in frozen_supplier_ids}
    if int(supplier_id) not in frozen:
        raise ValueError(
            f"promotion refused: supplier_id {supplier_id} is not in the "
            "frozen field — a reference entity/historical winner can never be "
            "promoted into canonical board state (contract §2.3)")
    formation = state.get("thesis_formation") or {}
    if not formation.get("view_outputs"):
        raise ValueError("nothing to promote: no formation view outputs")
    already = [r for r in formation.get("receipts") or []
              if r.get("receipt_type") == "formation_promoted"]
    if already:
        # fresh-eyes finding #10 (2026-07-15): promotion appended
        # unconditionally, so calling it twice on the same formation state
        # would duplicate every understanding on the board.
        raise ValueError(
            "promotion refused: this formation state was already promoted "
            f"(receipt {already[-1]['receipt_id']}) — promote_formation_theses "
            "is not idempotent and must not be called twice on the same state")
    questions = _question_objects(formation)
    qids = [q["question_id"] for q in questions]

    promoted: list[dict[str, Any]] = []
    by_formation_id: dict[str, str] = {}
    for tag in sorted(formation["view_outputs"]):
        view_kind = tag.split(":")[0]
        family, layer = FAMILY_BY_VIEW_KIND.get(
            view_kind, ("capability_scope", "intrinsic_supplier"))
        for t in formation["view_outputs"][tag].get("view_theses", []):
            uid = "UND-" + _hash(["formation", tag, t.get("thesis_id")])
            und = _base_understanding(
                t, uid=uid, family=family, layer=layer, supplier_id=supplier_id,
                revision=revision, question_ids=qids, view_kind=view_kind,
                supporting_understanding_ids=[])
            if not und["supporting_evidence_ids"]:
                # an absence/coverage claim rests on the materiality inventory
                if not coverage_structure_id:
                    raise ValueError(
                        f"{uid}: thesis cites no events — promotion needs the "
                        "coverage_structure_id (materiality inventory) to carry "
                        "absence claims")
                und["supporting_structure_ids"] = [coverage_structure_id]
            promoted.append(und)
            by_formation_id[f"{tag}::{t.get('thesis_id')}"] = uid
            by_formation_id[str(t.get("thesis_id"))] = uid

    comp = formation.get("composition_output") or {}
    for t in comp.get("composed_theses", []):
        built = [by_formation_id[ref] for ref in (t.get("built_on") or [])
                 if ref in by_formation_id]
        uid = "UND-" + _hash(["composed", t.get("thesis_id")])
        und = _base_understanding(
            {**t, "supporting_event_ids": [], "contrary_or_neutral_event_ids": [],
             "competing_interpretations": [], "temporal_note": None},
            uid=uid, family="capability_scope", layer="intrinsic_supplier",
            supplier_id=supplier_id, revision=revision, question_ids=qids,
            view_kind=None, supporting_understanding_ids=sorted(built))
        # composed theses rest on their promoted view theses, not directly on
        # events — but v2 requires an evidence OR structure citation; carry the
        # union of the built-on view theses' evidence for reachability
        union_evidence = sorted({
            e for u in promoted if u["understanding_id"] in built
            for e in u["supporting_evidence_ids"]})
        und["supporting_evidence_ids"] = union_evidence
        # a composed thesis built purely on absence-claim view theses inherits
        # their structure citations (full-field finding, supplier 589 C-T3:
        # evidence union was empty but lineage resolved, so neither the
        # evidence union nor the cites-nothing fallback gave it a citation)
        und["supporting_structure_ids"] = sorted({
            s for u in promoted if u["understanding_id"] in built
            for s in u.get("supporting_structure_ids") or []})
        unresolved = [ref for ref in (t.get("built_on") or [])
                      if ref not in by_formation_id]
        if unresolved:
            und["coverage_context"]["unresolved_built_on"] = unresolved
        if not union_evidence and not built:
            # composed thesis whose lineage could not be resolved: it may still
            # be material — carry it on the coverage structure, audit-flagged
            if not coverage_structure_id:
                raise ValueError(f"{uid}: composed thesis cites nothing and no "
                                 "coverage_structure_id was provided")
            und["supporting_structure_ids"] = [coverage_structure_id]
        promoted.append(und)

    errors = []
    for u in promoted:
        errs = validate_thesis_understanding_v2(u)
        errors += [f'{u["understanding_id"]}: {e}' for e in errs]
    if errors:
        raise ValueError("promotion rejected: " + "; ".join(errors[:10]))

    new_state = json.loads(json.dumps(dict(state)))
    new_state["board_understandings"] = (
        list(new_state.get("board_understandings") or []) + promoted)
    new_state["open_questions"] = (
        list(new_state.get("open_questions") or []) + questions)
    tf = dict(new_state.get("thesis_formation") or {})
    tf["receipts"] = list(tf.get("receipts") or []) + [{
        "receipt_type": "formation_promoted",
        "receipt_id": "TPR-" + _hash([len(promoted), revision]),
        "promoted_understanding_ids": [u["understanding_id"] for u in promoted],
        "registered_question_ids": qids,
        "revision": revision,
    }]
    new_state["thesis_formation"] = tf
    return new_state

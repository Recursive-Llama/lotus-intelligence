#!/usr/bin/env python3
"""Phase 5 / Slice 0 — unified field projection.

Per-supplier lab exports (`orgs/tender/lab/2026-07-15_stage_c_full_field_
formation/supplier_*/promoted_state.json`, the LIVE2 Cyrenians state, the
Slice B buyer-promoted state, and the register-live artifacts) are
independent revisions in separate evidence namespaces — they are NOT a
shared board state. This module builds ONE immutable, content-hashed
projection over them for Slices A/C/D to read.

The projection is a VIEW: deterministic and rebuildable from its inputs,
never a store. It never edits a source state and never does file I/O —
callers assemble `supplier_states`/`buyer_state`/`register_artifacts` from
whichever files are canonical for their run (including post-register
supersession: the 2026-07-15 register-live run's `post_register_state_*.json`
supersedes the formation `promoted_state.json` for the suppliers it covers —
that selection is the CALLER's job, not this module's, so this module stays
pure and file-path free; callers may attach a literal `source_labels` string
per supplier purely for human-readable provenance).
"""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from typing import Any, Mapping, Sequence

from active_board_stage_c_critic import CRITIC_RECEIPT_TYPE
from active_board_stage_c_meu import (
    build_materiality_inventory, derive_meus, derive_question_basis)
from active_board_stage_c_thesis_admission import ROUTE_CLASS_ORDER
from requirement_evidence import requirement_rows_hash

FIELD_PROJECTION_VERSION = "stage_c_field_projection.v1"

_LINEAGE_FIELDS = (
    "board_id",
    "board_revision",
    "stage_b_substrate_id",
    "stage_b_content_hash",
    "frozen_field_supplier_ids",
    "requirement_rows_hash",
)

# Route class -> acceptable evidence classes.  2026-07-16 condition-9 route
# derivation brief / route-gap diagnosis supersedes the earlier Phase 5 lock:
# this table is the exact inverse of `active_board_stage_c_meu._EVIDENCE_ROUTES`.
# The legacy `official_register` row is deliberately absent: no derivation path
# emits it and admission rejects it as an unknown route_class.
ACCEPTABLE_EVIDENCE_CLASSES_BY_ROUTE: dict[str, list[str]] = {
    "held_substrate": ["award_event", "official_document_fact", "accounts_fact",
                       "identity_fact"],
    "official_source": ["award_event", "official_document_fact", "register_fact",
                        "accounts_fact", "identity_fact"],
    "own_site_identity_confirmed": ["website_fact"],
    "open_web": ["published_source_fact", "identity_fact"],
}

_VALUE_SEVERITY = {"high": 0, "medium": 1, "low": 2}
_WHITESPACE_RE = re.compile(r"\s+")


def _hash(value: Any, length: int = 16) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


# ---------------------------------------------------------------------------
# field_pattern structural exclusion (Terra finding 11: the old "read-tracing"
# guard was unenforceable over plain dicts; this is the enforceable version —
# exclusion at construction + a walker validator).
# ---------------------------------------------------------------------------

def _strip_field_pattern(value: Any) -> Any:
    """Deep-copy `value`, dropping any dict key literally named `field_pattern`
    at every level. Applied to every input structure before it is copied into
    the projection — the projection never CONTAINS one, regardless of what an
    input state carries."""
    if isinstance(value, Mapping):
        return {k: _strip_field_pattern(v) for k, v in value.items()
                if k != "field_pattern"}
    if isinstance(value, list):
        return [_strip_field_pattern(v) for v in value]
    return value


def assert_no_field_pattern(value: Any, path: str = "$") -> None:
    """Walk `value` and raise if a `field_pattern` key appears anywhere.
    Called on every projection this module builds (belt-and-suspenders over
    `_strip_field_pattern`), and callable directly by tests/consumers to
    re-check a projection after the fact (acceptance test 4: injecting one
    post-hoc must raise)."""
    if isinstance(value, Mapping):
        if "field_pattern" in value:
            raise ValueError(f"field_pattern key found at {path}.field_pattern")
        for k, v in value.items():
            assert_no_field_pattern(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            assert_no_field_pattern(v, f"{path}[{i}]")


# ---------------------------------------------------------------------------
# framework_identity: exact (buyer_id, normalized title) clustering over
# substrate award events — makes "same PEF framework" machine-checkable when
# the award ids differ per supplier (verified fact: AWE-111547/-111553/
# -111557/-111590 are four sibling awards of ONE West Lothian Council PEF
# framework, cited by different suppliers).
# ---------------------------------------------------------------------------

def _normalize_framework_title(title: Any) -> str:
    return _WHITESPACE_RE.sub(" ", str(title or "").strip()).casefold()


def derive_framework_identity(substrate: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Group every held `framework_ceiling`-valued award event by exact
    (buyer_id, normalized title). Every event already carries its own
    buyer_id/supplier_id regardless of whether it is read off a supplier
    column or the buyer profile, so consuming both event lists and letting
    the per-key sets dedupe is sufficient — no separate buyer/supplier
    branch is needed."""
    groups: dict[tuple[Any, str], dict[str, Any]] = {}

    def _consume(events: Sequence[Mapping[str, Any]]) -> None:
        for e in events:
            if e.get("value_kind") != "framework_ceiling":
                continue
            title = e.get("title")
            if not title:
                continue
            buyer_id = e.get("buyer_id")
            key = (buyer_id, _normalize_framework_title(title))
            g = groups.setdefault(key, {
                "buyer_id": buyer_id,
                "normalized_title": _normalize_framework_title(title),
                "raw_titles": set(),
                "member_award_ids": set(),
                "member_supplier_ids": set(),
            })
            g["raw_titles"].add(str(title))
            if e.get("event_id"):
                g["member_award_ids"].add(str(e["event_id"]))
            if e.get("supplier_id") is not None:
                g["member_supplier_ids"].add(int(e["supplier_id"]))

    for col in substrate.get("supplier_columns") or []:
        _consume((col.get("appointment_history_overall") or {}).get("events") or [])
    buyer_profile = substrate.get("buyer_profile") or {}
    _consume((buyer_profile.get("appointment_history_overall") or {}).get("events") or [])

    out: dict[str, dict[str, Any]] = {}
    for (buyer_id, norm_title), g in sorted(
            groups.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        fid = "FWI-" + _hash([buyer_id, norm_title])
        out[fid] = {
            "framework_id": fid,
            "buyer_id": buyer_id,
            "normalized_title": norm_title,
            "raw_titles": sorted(g["raw_titles"]),
            "member_award_ids": sorted(g["member_award_ids"]),
            "member_supplier_ids": sorted(g["member_supplier_ids"]),
        }
    return out


# ---------------------------------------------------------------------------
# questions_annotated: derived basis at the projection layer (closes known-
# limit #6 here; promotion-native wiring stays a tracked limit per brief).
# ---------------------------------------------------------------------------

def _acceptable_evidence_classes_for_route(route_class: str | None) -> list[str]:
    return list(ACCEPTABLE_EVIDENCE_CLASSES_BY_ROUTE.get(route_class, []))


def _citing_understandings(understandings: Sequence[Mapping[str, Any]],
                           question_id: str) -> list[Mapping[str, Any]]:
    out = []
    for u in understandings:
        cons = ((u.get("thesis") or {}).get("investigation_consequences") or {})
        if question_id in (cons.get("question_ids") or []):
            out.append(u)
    return out


def _union_basis(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Conservative union over every citing understanding's derived basis
    (DISSENT: resolution rule for linked_thesis multiplicity, per the brief's
    stop condition — promotion attaches every question id to every promoted
    understanding, so a question is routinely cited by many understandings).
    gate_decisive and expected_decision_value take the most-material value
    seen (never under-state materiality); route_class/cost_rank are in
    practice identical across every call for the same question (they depend
    only on acceptable_evidence_classes/meus/identity_confirmed, which are
    constant per question here, not on the linked thesis) — the min-cost_rank
    pick is a no-op tie-break, kept for explicitness."""
    gate_decisive = any(r["gate_decisive"] for r in results)
    value = min((r["expected_decision_value"] for r in results),
                key=lambda v: _VALUE_SEVERITY[v])
    cheapest = min(results, key=lambda r: r["cost_rank"])
    mandatory_rows = sorted({rid for r in results
                             for rid in r["basis"]["mandatory_rows_at_stake"]})
    linked_ids = sorted({r["basis"]["linked_understanding_id"] for r in results
                         if r["basis"].get("linked_understanding_id")})
    route_exclusions = sorted(
        {(x["route"], x["excluded_by"])
         for r in results for x in r["basis"].get("route_exclusions", [])},
        key=lambda x: (ROUTE_CLASS_ORDER.get(x[0], 8), x[1]))
    return {
        "gate_decisive": gate_decisive,
        "expected_decision_value": value,
        "route_class": cheapest["route_class"],
        "cost_rank": cheapest["cost_rank"],
        "linked_understanding_ids": linked_ids,
        "mandatory_rows_at_stake": mandatory_rows,
        "route_basis": "derived",
        "route_exclusions": [
            {"route": route, "excluded_by": excluded_by}
            for route, excluded_by in route_exclusions],
        "acceptable_evidence_classes": list(
            results[0]["basis"].get("acceptable_evidence_classes", [])),
    }


_BOOTSTRAP_FLOOR_ROUTES = {
    "held_substrate", "official_source", "own_site_identity_confirmed",
}
_FLOOR_BLOCKING_EXCLUSIONS = {
    "no_linked_held_evidence", "identity_unconfirmed",
}


def _apply_conditional_bootstrap_floor(basis: dict[str, Any],
                                      bootstrap_route: str | None) -> dict[str, Any]:
    """Keep an admissible bootstrap route only after normal derivation empties.

    Mapping absence does not itself make official-source work, held evidence, or
    identity-confirmed own-site work impossible.  The two factual exclusion
    limbs do; they must remain an explicit ceiling rather than be resurrected.
    """
    if basis.get("route_class") is not None or bootstrap_route not in _BOOTSTRAP_FLOOR_ROUTES:
        return basis
    bootstrap_exclusions = {x.get("excluded_by") for x in basis.get("route_exclusions", [])
                            if x.get("route") == bootstrap_route}
    if bootstrap_exclusions & _FLOOR_BLOCKING_EXCLUSIONS:
        return basis
    floored = dict(basis)
    floored["route_class"] = bootstrap_route
    floored["cost_rank"] = ROUTE_CLASS_ORDER[bootstrap_route]
    floored["route_basis"] = "bootstrap_floor"
    return floored


def _annotate_question(q: Mapping[str, Any], *, understandings: Sequence[Mapping[str, Any]],
                       meus: Sequence[Mapping[str, Any]],
                       requirement_rows: Sequence[Mapping[str, Any]],
                       identity_confirmed: bool, subject_type: str,
                       subject_id: Any) -> dict[str, Any]:
    qid = q.get("question_id")
    citing = _citing_understandings(understandings, qid)
    acceptable_classes = _acceptable_evidence_classes_for_route(q.get("route_class"))
    calls: list[dict[str, Any]] = []
    for u in citing:
        result = derive_question_basis(
            qid, linked_thesis=u, requirement_rows=list(requirement_rows),
            meus=list(meus), acceptable_evidence_classes=acceptable_classes,
            identity_confirmed=identity_confirmed,
            bootstrap_route=q.get("route_class"))
        calls.append({"understanding_id": u.get("understanding_id"), "result": result})

    entry = {
        "subject_type": subject_type,
        "subject_id": subject_id,
        "question_id": qid,
        "question": q.get("question"),
        "route_class": q.get("route_class"),
        # fresh-eyes finding #4 (2026-07-16): carry the question's own `open`
        # flag through so readiness conditions can tell a live gap from one
        # `apply_propagation` already closed -- default True (open) when a
        # source question omits the field, matching every other consumer's
        # `q.get("open", True)` convention in this stack.
        "open": q.get("open", True),
        "basis_calls": calls,
    }
    if not calls:
        # closes known-limit #6 AT THE PROJECTION LAYER: never silently
        # passed — flagged with a cited reason.
        entry["basis_underivable"] = True
        entry["underivable_reason"] = (
            "no board understanding cites this question_id via "
            "thesis.investigation_consequences.question_ids")
        entry["derived_basis"] = None
    else:
        entry["basis_underivable"] = False
        entry["underivable_reason"] = None
        basis = _union_basis([c["result"] for c in calls])
        entry["derived_basis"] = _apply_conditional_bootstrap_floor(
            basis, q.get("route_class"))
        if entry["derived_basis"].get("route_class") is None:
            entry["route_ceiling"] = {
                "reason": "no_admissible_route",
                "limbs": list(entry["derived_basis"].get("route_exclusions", [])),
                "acceptable_evidence_classes": list(
                    entry["derived_basis"].get("acceptable_evidence_classes", [])),
            }
    return entry


# ---------------------------------------------------------------------------
# provenance (PROVENANCE ONLY — never affects the projection's own identity
# beyond being carried as metadata; the projection assigns its own single
# `projection_revision`, passed in by the caller).
# ---------------------------------------------------------------------------

_REGISTER_ROUTE_RECEIPT_TYPES = {"thesis_test_admission", "thesis_transition",
                                 "external_plan"}


def _revisions_and_receipts(state: Mapping[str, Any]) -> tuple[list[Any], list[str]]:
    revisions: set[Any] = set()
    receipt_types: set[str] = set()
    for u in state.get("board_understandings") or []:
        if u.get("created_revision") is not None:
            revisions.add(u["created_revision"])
    for container_key in ("thesis_formation", "buyer_formation"):
        tf = state.get(container_key) or {}
        for r in tf.get("receipts") or []:
            if r.get("revision") is not None:
                revisions.add(r["revision"])
            if r.get("receipt_type"):
                receipt_types.add(r["receipt_type"])
    for r in state.get("receipts") or []:  # register-live loop appends top-level receipts
        if r.get("revision") is not None:
            revisions.add(r["revision"])
        if r.get("receipt_type"):
            receipt_types.add(r["receipt_type"])
    for t in state.get("thesis_tests") or []:
        for key in ("admitted_revision", "resolved_revision"):
            if t.get(key) is not None:
                revisions.add(t[key])
    return sorted(revisions, key=str), sorted(receipt_types)


def _register_route_executed(receipt_types: Sequence[str], state: Mapping[str, Any]) -> bool:
    return bool(set(receipt_types) & _REGISTER_ROUTE_RECEIPT_TYPES
                or state.get("thesis_tests"))


# ---------------------------------------------------------------------------
# critic receipts (D7): ingest `stage_c_critic_receipt.v1` entries minted by
# `active_board_stage_c_thesis_admission.admit_thesis_test`/
# `apply_thesis_transition` into `projection["critic_receipts"]`, unconditionally
# (an empty list, not an absent key) -- this is what flips readiness condition 7
# from `not_evaluable` to a real evaluation (active_board_stage_c_thesis_
# readiness.py:442-502, not edited by this module).
# ---------------------------------------------------------------------------

def _critic_receipts(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [dict(r) for r in (state.get("receipts") or [])
            if r.get("receipt_type") == CRITIC_RECEIPT_TYPE]


# ---------------------------------------------------------------------------
# register dispositions (Grok finding: dispositions live in the register-live
# lab artifacts, not the promoted states — the projection ingests them
# explicitly; absent = "not_run", never silently missing).
# ---------------------------------------------------------------------------

def _register_dispositions_for_supplier(
        open_questions: Sequence[Mapping[str, Any]],
        artifacts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_qid: dict[str, dict[str, Any]] = {}
    for art in artifacts or []:
        qid = art.get("question_id")
        if not qid:
            continue
        by_qid[qid] = {
            "disposition": art.get("disposition"),
            "test_id": art.get("test_id"),
            "execution_id": art.get("execution_id"),
        }
    # uniform dict shape (worker dissent #4 adjudicated: consumers must never
    # branch on type — absent is a disposition, not a different shape)
    return {q.get("question_id"): by_qid.get(
                q.get("question_id"),
                {"disposition": "not_run", "test_id": None, "execution_id": None})
            for q in open_questions or []}


# ---------------------------------------------------------------------------
# build_field_projection / projection_hash
# ---------------------------------------------------------------------------

def build_field_projection(
        supplier_states: Mapping[int, Mapping[str, Any]],
        buyer_state: Mapping[str, Any] | None,
        register_artifacts: Mapping[int, Sequence[Mapping[str, Any]]] | None,
        substrate: Mapping[str, Any],
        requirement_rows: Sequence[Mapping[str, Any]],
        *, as_of: str, projection_revision: int,
        lineage: Mapping[str, Any],
        source_labels: Mapping[int, str] | None = None,
        buyer_source_label: str | None = None,
) -> dict[str, Any]:
    """Build ONE immutable, content-hashed field projection. Pure and
    replayable: identical inputs (including `projection_revision`) produce a
    byte-identical `projection_hash`. Never edits any source state.

    `supplier_states` / `buyer_state` are exactly the shapes
    `active_board_stage_c_thesis_promotion.promote_formation_theses` /
    `active_board_stage_c_buyer_promotion.promote_buyer_formation` produce —
    per-supplier revisions on those states are PROVENANCE ONLY here.
    """
    if not isinstance(lineage, Mapping):
        raise ValueError("lineage manifest must be a mapping")
    missing_lineage_fields = [field for field in _LINEAGE_FIELDS
                              if field not in lineage]
    if missing_lineage_fields:
        raise ValueError(
            "lineage manifest missing required fields: "
            + ", ".join(missing_lineage_fields))

    lineage_out = deepcopy(dict(lineage))
    frozen_supplier_ids = lineage_out["frozen_field_supplier_ids"]
    if not isinstance(frozen_supplier_ids, (list, tuple)):
        raise ValueError("lineage frozen_field_supplier_ids must be ordered")
    if not frozen_supplier_ids:
        raise ValueError("lineage frozen field must not be empty")
    try:
        supplied_supplier_ids = [int(supplier_id) for supplier_id in supplier_states]
        lineage_supplier_ids = [int(supplier_id)
                                for supplier_id in frozen_supplier_ids]
    except (TypeError, ValueError) as exc:
        raise ValueError("lineage frozen_field_supplier_ids must contain supplier ids") from exc
    if supplied_supplier_ids != lineage_supplier_ids:
        raise ValueError(
            "lineage frozen field supplier ids must exactly match supplier_states")

    source_labels = source_labels or {}
    register_artifacts = register_artifacts or {}
    substrate = _strip_field_pattern(dict(substrate))
    requirement_rows = _strip_field_pattern(list(requirement_rows))
    actual_requirement_rows_hash = requirement_rows_hash(requirement_rows)
    if lineage_out["requirement_rows_hash"] != actual_requirement_rows_hash:
        raise ValueError(
            "lineage requirement_rows_hash does not match requirement_rows")

    columns_by_id: dict[int, Mapping[str, Any]] = {
        int(c["supplier_id"]): c for c in (substrate.get("supplier_columns") or [])
        if c.get("supplier_id") is not None}

    # fresh-eyes finding #2 (2026-07-16): opportunity CPVs are already an
    # input via `substrate["opportunity"]` -- derive them the same
    # deterministic way the formation runner does (run_full_field.py) so the
    # projection can carry `materiality_inventories` per supplier without
    # inventing a new input.
    opportunity = substrate.get("opportunity") or {}
    opportunity_cpvs = sorted({
        str(c) for c in ([opportunity.get("primary_cpv")]
                         + list(opportunity.get("additional_cpvs") or []))
        if c})
    source_coverage_for_inventory = substrate.get("source_coverage") or {
        "level": "notice_only"}

    suppliers_out: dict[str, Any] = {}
    materiality_inventories: dict[str, Any] = {}
    annotations: list[dict[str, Any]] = []
    critic_receipts: list[dict[str, Any]] = []

    for sid, raw_state in supplier_states.items():
        state = _strip_field_pattern(dict(raw_state))
        col = columns_by_id.get(int(sid)) or {}
        identity_confirmed = (
            (col.get("identity_readiness") or {}).get("supplier_anchor_status") == "strong")
        meus = (derive_meus(col, subject="supplier", as_of=as_of,
                            opportunity_cpvs=opportunity_cpvs)
                if col else [])
        understandings = list(state.get("board_understandings") or [])
        open_questions = list(state.get("open_questions") or [])
        artifacts = list(register_artifacts.get(sid) or [])
        register_dispositions = _register_dispositions_for_supplier(open_questions, artifacts)
        revisions, receipt_types = _revisions_and_receipts(state)
        coverage_ids = sorted({s for u in understandings
                               for s in (u.get("supporting_structure_ids") or [])})

        suppliers_out[str(sid)] = {
            "supplier_id": int(sid),
            "name": col.get("name"),
            "board_understandings": understandings,
            "open_questions": open_questions,
            "coverage_structure_ids": coverage_ids,
            "register_dispositions": register_dispositions,
            "provenance": {
                "source_label": source_labels.get(sid),
                "revisions_seen": revisions,
                "receipt_types_seen": receipt_types,
                "register_route_executed": _register_route_executed(receipt_types, state),
            },
        }
        materiality_inventories[str(sid)] = build_materiality_inventory(
            meus, source_coverage_for_inventory, subject_id=int(sid),
            created_revision=projection_revision, as_of=as_of)
        critic_receipts.extend(_critic_receipts(state))
        for q in open_questions:
            annotations.append(_annotate_question(
                q, understandings=understandings, meus=meus,
                requirement_rows=requirement_rows, identity_confirmed=identity_confirmed,
                subject_type="supplier", subject_id=int(sid)))

    buyer_state_clean = _strip_field_pattern(dict(buyer_state or {}))
    critic_receipts.extend(_critic_receipts(buyer_state_clean))
    buyer_understandings = list(buyer_state_clean.get("board_understandings") or [])
    buyer_open_questions = list(buyer_state_clean.get("open_questions") or [])
    b_revisions, b_receipt_types = _revisions_and_receipts(buyer_state_clean)
    buyer_out = {
        "buyer_id": (substrate.get("buyer_profile") or {}).get("buyer_id"),
        "board_understandings": buyer_understandings,
        "open_questions": buyer_open_questions,
        "provenance": {
            "source_label": buyer_source_label,
            "revisions_seen": b_revisions,
            "receipt_types_seen": b_receipt_types,
        },
    }
    for q in buyer_open_questions:
        annotations.append(_annotate_question(
            q, understandings=buyer_understandings, meus=[],
            requirement_rows=requirement_rows, identity_confirmed=False,
            subject_type="buyer", subject_id=buyer_out["buyer_id"]))

    projection = {
        "contract_version": FIELD_PROJECTION_VERSION,
        "projection_revision": projection_revision,
        "as_of": as_of,
        "lineage": lineage_out,
        "suppliers": suppliers_out,
        "buyer": buyer_out,
        "framework_identity": derive_framework_identity(substrate),
        "questions_annotated": annotations,
        "materiality_inventories": materiality_inventories,
        # D7: always present (possibly empty), never absent -- absence is what
        # readiness condition 7 reads as "no producing module exists yet"; this
        # module now unconditionally builds the real list.
        "critic_receipts": sorted(
            critic_receipts, key=lambda r: str(r.get("receipt_id"))),
    }
    assert_no_field_pattern(projection)
    projection["projection_hash"] = projection_hash(projection)
    return projection


def projection_hash(projection: Mapping[str, Any]) -> str:
    """Canonical content hash — excludes its own field, so rebuilding from
    identical inputs is byte-identical."""
    material = {k: v for k, v in projection.items() if k != "projection_hash"}
    return _hash(material, 64)

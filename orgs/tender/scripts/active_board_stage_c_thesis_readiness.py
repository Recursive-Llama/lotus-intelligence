#!/usr/bin/env python3
"""Phase 5 / Slice D (RUNS LAST) — full contract §6.4 thesis-led readiness.

Consumes Slice 0's unified field projection (`active_board_stage_c_field_
projection.build_field_projection`), Slice C's comparative account
(`active_board_stage_c_comparative.build_comparative_account`) and Slice A's
active-research-field posture receipts (`active_board_stage_c_propagation.
posture_receipts`). Never touches a raw supplier/buyer state directly, never
does file I/O, never calls a model. Readiness is deterministically recomputed
from a named revision over these three artifacts — it is NEVER asserted by a
model or inferred from cell completion (contract §6.4 opening sentence).

PRE-ADJUDICATED SEAM (do not re-decide, do not import, do not edit):
`active_board_stage_c_readiness_preparation.py` denominates readiness via
active `field_pattern` accounts (its lines 45-61) — that is exactly the
denomination contract §4.3 retired ("not one generic `field_pattern`"; see
`active_board_stage_c_field_projection._strip_field_pattern` /
`assert_no_field_pattern`, which structurally exclude that key from every
projection this module reads). That module and this module are two
INCOMPATIBLE lineages answering the same question for two different Stage C
generations. This module REPLACES `readiness_preparation`'s computation for
the thesis-led path; `readiness_preparation` stays untouched and continues to
serve whatever legacy path still calls it.

Contract §6.4 (`orgs/tender/ops/active_board_stage_c_thesis_investigator_
contract.md` :491-523) lists TEN conditions, "readiness never requires a
fixed count of thesis objects" (:504) and sparse-material language, never a
fixed view-kind checklist (§4.3 :292-305). This module honours that: no
condition here hardcodes a family/view-kind list. Where a condition needs an
artifact none of Slices 0/A/C produce (MEU materiality-inventory structures;
a critic receipt type), it is receipted `not_evaluable` with the named
missing artifact rather than silently skipped or faked as passing — per the
brief, a non-ready terminal is the honest, expected real-field result today
(unresolved register identities; no critic module built yet).

`ready_for_stage_d` only when ALL TEN conditions are `passed`. Any `failed`
or `not_evaluable` limb yields `not_ready` with the enumerated gaps, which is
the only basis for a formal no-responsible-judgement Stage D outcome
(contract §6.4 :519-523). This module does not decide viability, quality or
rank of any supplier — only the MAP's sufficiency to hand off.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any, Mapping, Sequence

from active_board_stage_c_thesis_admission import ROUTE_CLASS_ORDER

THESIS_READINESS_VERSION = "stage_c_thesis_readiness.v1"

_CONTRACT_PATH = (
    "orgs/tender/ops/active_board_stage_c_thesis_investigator_contract.md")

# The full §6.4 condition table (contract :491-523), one row per condition,
# in the contract's own order. `contract_anchor` cites the exact line range
# for that numbered limb. This tuple is authoritative: `evaluate_readiness`
# emits exactly one receipt per row, in this order, and nothing else.
CONDITION_TABLE: tuple[dict[str, str], ...] = (
    {
        "condition_id": 1,
        "name": "authoritative_opportunity_provenance",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.1 :497",
        "summary": "authoritative opportunity provenance is complete or "
                   "source-blocked",
    },
    {
        "condition_id": 2,
        "name": "buyer_topology_and_material_buyer_theses",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.2 :498-499",
        "summary": "the buyer topology and every material buyer thesis have "
                   "typed evidence, alternatives, time/currentness and "
                   "unresolved limits",
    },
    {
        "condition_id": 3,
        "name": "sparse_material_supplier_networks",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.3 :500-504",
        "summary": "each frozen supplier's material questions are covered "
                   "by a promoted thesis or an explicit typed receipt "
                   "explaining why immaterial/unavailable/source-blocked; "
                   "no fixed count or view-kind checklist",
    },
    {
        "condition_id": 4,
        "name": "mandatory_coordinates_resolved_or_blocked",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.4 :505-506",
        "summary": "each mandatory coordinate is resolved, classified as "
                   "private/bidder-only, or has a material source-block/"
                   "exhaustion receipt; unknown is never silently negative",
    },
    {
        "condition_id": 5,
        "name": "meu_dispositions",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.5 :507",
        "summary": "every material MEU is integrated, explicitly "
                   "non-material, queued or blocked",
    },
    {
        "condition_id": 6,
        "name": "comparative_common_floor_support",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.6 :508",
        "summary": "every comparative thesis is supported by its common "
                   "coverage floor or visibly remains provisional",
    },
    {
        "condition_id": 7,
        "name": "transition_and_critic_receipts",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.7 :510-511",
        "summary": "all material thesis transitions and propagated "
                   "dependents have deterministic validation/critic "
                   "receipts where required",
    },
    {
        "condition_id": 8,
        "name": "active_research_field_postures",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.8 :512-513",
        "summary": "every frozen supplier has an explicit active-research-"
                   "field posture with evidence basis, expected-change "
                   "reasoning and re-entry condition",
    },
    {
        "condition_id": 9,
        "name": "budgets_and_routes",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.9 :514-515",
        "summary": "remaining questions are unlikely to change a Stage D "
                   "load-bearing buyer proposition, or their materiality/"
                   "source ceiling is explicit",
    },
    {
        "condition_id": 10,
        "name": "freeze_binding",
        "contract_anchor": f"{_CONTRACT_PATH} §6.4.10 :516-517",
        "summary": "the exact snapshot/hash, field fingerprint, budget, "
                   "route coverage and terminal reason are frozen in a "
                   "receipt",
    },
)
_CONDITION_IDS = tuple(c["condition_id"] for c in CONDITION_TABLE)

# Register dispositions that count as a typed, receipted outcome (an
# affirmative found/absent/blocked result the field can point to) rather than
# silence. `identity_unresolved` and `not_run` are deliberately excluded —
# neither is a receipt; both are the honest gaps this module must surface.
_TYPED_RECEIPT_DISPOSITIONS = {"source_blocked", "no_register_presence"}

# Contract §7 vocabulary ban (this module never judges viability/quality/
# rank — only the map's sufficiency). Superset of the comparative/propagation
# modules' banned terms plus the brief's own "no viability labels" language.
FORBIDDEN_VOCABULARY = (
    "viable", "viability", "winner", "front-runner", "frontrunner",
    "stronger", "better fit", "advantage", "weak candidate",
    "pick", "score", "shortlist", "icp", "commercial_selection",
    "buyer_pick", "preference", "best fit", "strongest candidate",
)
# NOTE: "rank"/"ranking" are deliberately NOT banned here (unlike
# propagation.py's posture vocabulary ban) -- this module's own domain
# legitimately uses `cost_rank` (a route-cost ordinal from
# active_board_stage_c_meu.derive_route_options), which is not a viability
# ranking of suppliers.


def _hash(value: Any, length: int = 32) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def assert_no_viability_vocabulary(value: Any, path: str = "$") -> None:
    """Walk `value` and raise if a §7-forbidden term appears in any string
    leaf (case-insensitive substring match). Applied to every receipt this
    module builds; callable directly by tests/consumers."""
    if isinstance(value, str):
        low = value.lower()
        for term in FORBIDDEN_VOCABULARY:
            if term in low:
                raise ValueError(
                    f"forbidden viability vocabulary '{term}' found at "
                    f"{path}: {value!r}")
    elif isinstance(value, Mapping):
        for k, v in value.items():
            assert_no_viability_vocabulary(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            assert_no_viability_vocabulary(v, f"{path}[{i}]")


def _receipt(condition_id: int, status: str, detail: Mapping[str, Any]) -> dict[str, Any]:
    row = next(c for c in CONDITION_TABLE if c["condition_id"] == condition_id)
    return {
        "condition_id": condition_id,
        "name": row["name"],
        "contract_anchor": row["contract_anchor"],
        "status": status,  # "passed" | "failed" | "not_evaluable"
        "detail": dict(detail),
    }


# ---------------------------------------------------------------------------
# condition 1 — authoritative opportunity provenance complete or source-blocked
# ---------------------------------------------------------------------------

def _condition_1(projection: Mapping[str, Any]) -> dict[str, Any]:
    """A question's register disposition is either a typed outcome
    (evidence_found / no_register_presence / source_blocked) or the supplier's
    identity itself is unresolved -- the latter blocks establishing any
    authoritative fact for that question and is named here, never silently
    passed through."""
    unresolved: list[dict[str, Any]] = []
    for sid_str, entry in sorted(projection.get("suppliers", {}).items(), key=lambda kv: str(kv[0])):
        for qid, disp in sorted((entry.get("register_dispositions") or {}).items()):
            if disp.get("disposition") == "identity_unresolved":
                unresolved.append({"supplier_id": int(sid_str), "question_id": qid})
    if unresolved:
        return _receipt(1, "failed", {
            "reason": "one or more suppliers carry a register-route "
                      "identity_unresolved disposition -- authoritative "
                      "provenance cannot be established for those questions",
            "identity_unresolved_suppliers": sorted({u["supplier_id"] for u in unresolved}),
            "identity_unresolved_questions": unresolved,
        })
    return _receipt(1, "passed", {
        "reason": "no supplier carries an identity_unresolved register "
                  "disposition -- every register-routed question is either "
                  "typed found/absent/blocked or was never register-routed",
    })


# ---------------------------------------------------------------------------
# condition 2 — buyer topology + material buyer theses
# ---------------------------------------------------------------------------

def _condition_2(projection: Mapping[str, Any]) -> dict[str, Any]:
    buyer = projection.get("buyer") or {}
    understandings = buyer.get("board_understandings") or []
    if not understandings:
        return _receipt(2, "failed", {
            "reason": "buyer carries no promoted board understandings -- no "
                      "material buyer thesis has been formed",
            "buyer_id": buyer.get("buyer_id"),
        })
    gaps: list[dict[str, Any]] = []
    for u in understandings:
        thesis = u.get("thesis") or {}
        alternatives = thesis.get("competing_interpretations") or []
        currentness = (u.get("temporal_posture") or {}).get("currentness")
        missing = "missing_evidence" in u  # unresolved limits key present at all
        problems = []
        if not (u.get("supporting_evidence_ids") or u.get("supporting_structure_ids")):
            problems.append("no typed evidence or structure citation")
        if not alternatives:
            problems.append("no live alternative recorded")
        if not currentness:
            problems.append("no time/currentness posture recorded")
        if not missing:
            problems.append("no unresolved-limits (missing_evidence) field recorded")
        if problems:
            gaps.append({"understanding_id": u.get("understanding_id"), "problems": problems})
    if gaps:
        return _receipt(2, "failed", {
            "reason": "one or more buyer theses lack typed evidence, "
                      "alternatives, time/currentness or unresolved limits",
            "gaps": gaps,
        })
    return _receipt(2, "passed", {
        "reason": f"{len(understandings)} buyer thesis(es), each carrying "
                  "typed evidence/structure, >=1 live alternative, a "
                  "time/currentness posture and an unresolved-limits field",
        "buyer_id": buyer.get("buyer_id"),
        "understanding_ids": sorted(u.get("understanding_id") for u in understandings),
    })


# ---------------------------------------------------------------------------
# condition 3 — sparse material supplier networks
# ---------------------------------------------------------------------------

def _condition_3(projection: Mapping[str, Any]) -> dict[str, Any]:
    """Reuses the projection's own `questions_annotated.basis_underivable`
    (Slice 0's citation-derived basis, contract §4.3's "material" test at
    this layer -- a question is covered exactly when a promoted thesis cites
    it): `basis_underivable is False` means a promoted thesis already covers
    the question; a `True` question is only excused when its register
    disposition is itself a typed immaterial/unavailable/source-blocked
    receipt (`no_register_presence` / `source_blocked`). No fixed family or
    view-kind list is ever consulted -- purely per-question citation state."""
    gaps: dict[int, list[dict[str, Any]]] = {}
    for a in projection.get("questions_annotated", []):
        if a.get("subject_type") != "supplier" or not a.get("basis_underivable"):
            continue
        # fresh-eyes finding #4 (2026-07-16): a question apply_propagation
        # legitimately CLOSED (open=False) is resolved, not a live gap --
        # never counted here even if it was never citable by a promoted
        # thesis. Mirrors condition 4's existing `q.get("open", True)` check.
        if a.get("open") is False:
            continue
        sid = int(a["subject_id"])
        entry = (projection.get("suppliers") or {}).get(str(sid)) or {}
        disp = ((entry.get("register_dispositions") or {}).get(a["question_id"]) or {}).get(
            "disposition", "not_run")
        if disp in _TYPED_RECEIPT_DISPOSITIONS:
            continue
        gaps.setdefault(sid, []).append({
            "question_id": a["question_id"],
            "register_disposition": disp,
            "underivable_reason": a.get("underivable_reason"),
        })
    if gaps:
        return _receipt(3, "failed", {
            "reason": "one or more suppliers carry a question with no "
                      "promoted-thesis citation and no typed immaterial/"
                      "unavailable/source-blocked register receipt",
            "supplier_gaps": {str(sid): rows for sid, rows in sorted(gaps.items())},
        })
    return _receipt(3, "passed", {
        "reason": "every supplier's open questions are either cited by a "
                  "promoted thesis or carry a typed immaterial/unavailable/"
                  "source-blocked register receipt",
    })


# ---------------------------------------------------------------------------
# condition 4 — mandatory coordinates resolved / private / receipted-blocked
# ---------------------------------------------------------------------------

def _condition_4(projection: Mapping[str, Any]) -> dict[str, Any]:
    gaps: list[dict[str, Any]] = []
    gate_decisive_total = 0
    for a in projection.get("questions_annotated", []):
        basis = a.get("derived_basis") or {}
        if not basis.get("gate_decisive"):
            continue
        gate_decisive_total += 1
        subject_type = a.get("subject_type")
        sid = a.get("subject_id")
        qid = a["question_id"]
        if subject_type == "supplier":
            entry = (projection.get("suppliers") or {}).get(str(sid)) or {}
            open_qs = {q.get("question_id"): q for q in entry.get("open_questions") or []}
            disp = ((entry.get("register_dispositions") or {}).get(qid) or {}).get(
                "disposition", "not_run")
        else:
            open_qs = {q.get("question_id"): q for q in
                       (projection.get("buyer") or {}).get("open_questions") or []}
            disp = "not_run"
        q = open_qs.get(qid) or {}
        resolved = q.get("open", True) is False
        receipted_blocked = disp == "source_blocked"
        if resolved or receipted_blocked:
            continue
        gaps.append({
            "subject_type": subject_type, "subject_id": sid,
            "question_id": qid, "register_disposition": disp,
        })
    if gaps:
        return _receipt(4, "failed", {
            "reason": "one or more gate-decisive mandatory-row questions "
                      "are neither resolved (closed) nor receipted "
                      "source-blocked",
            "gate_decisive_total": gate_decisive_total,
            "unresolved": gaps,
        })
    return _receipt(4, "passed", {
        "reason": "every gate-decisive mandatory-row question is either "
                  "resolved (closed) or receipted source-blocked",
        "gate_decisive_total": gate_decisive_total,
    })


# ---------------------------------------------------------------------------
# condition 5 — MEU dispositions
# ---------------------------------------------------------------------------

def _condition_5(projection: Mapping[str, Any]) -> dict[str, Any]:
    """MEU integration state (contract §6.4.5, `active_board_stage_c_meu.
    INTEGRATION_STATES` / `build_materiality_inventory`) lives on the MEU set
    and its materiality-inventory structure -- neither is a field this
    module's inputs (Slice 0 projection / Slice C comparative account / Slice
    A posture receipts) ever carry. The real-field projection built by
    `build_field_projection` exposes only `coverage_structure_ids` (structure
    ID references), never the structures themselves. A caller MAY attach an
    optional `projection["materiality_inventories"]` map (supplier_id ->
    `build_materiality_inventory` output) when it holds one; absent that key
    entirely, this condition is honestly `not_evaluable`, never faked as
    passing."""
    inventories = projection.get("materiality_inventories")
    if not inventories:
        return _receipt(5, "not_evaluable", {
            "missing_artifact": "materiality_inventory structures "
                                 "(active_board_stage_c_meu."
                                 "build_materiality_inventory) -- not "
                                 "produced/carried by any Slice 0/A/C "
                                 "output consumed here",
        })
    missing_suppliers = [
        sid for sid in sorted((projection.get("suppliers") or {}).keys(), key=str)
        if sid not in inventories and int(sid) not in inventories
    ]
    if missing_suppliers:
        return _receipt(5, "failed", {
            "reason": "one or more frozen suppliers have no materiality "
                      "inventory at all",
            "missing_supplier_ids": missing_suppliers,
        })
    return _receipt(5, "passed", {
        "reason": "every frozen supplier has a materiality inventory; each "
                  "MEU it retains carries one of "
                  "integrated/explicitly_non_material/queued_for_inspection/"
                  "source_blocked by construction "
                  "(build_materiality_inventory validates this)",
        "supplier_ids_with_inventory": sorted(str(k) for k in inventories),
    })


# ---------------------------------------------------------------------------
# condition 6 — comparative common-floor support
# ---------------------------------------------------------------------------

def _condition_6(comparative_account: Mapping[str, Any]) -> dict[str, Any]:
    dimensions = comparative_account.get("dimensions") or []
    if not dimensions:
        return _receipt(6, "failed", {
            "reason": "the comparative account carries no dimensions -- no "
                      "comparative thesis has a common coverage floor",
        })
    unsupported = [
        d["dimension_id"] for d in dimensions if not d.get("participant_supplier_ids")
    ]
    if unsupported:
        return _receipt(6, "failed", {
            "reason": "one or more comparative dimensions resolved zero "
                      "participants -- no common floor for that dimension",
            "unsupported_dimension_ids": unsupported,
        })
    return _receipt(6, "passed", {
        "reason": f"{len(dimensions)} comparative dimension(s), each with "
                  ">=1 resolved participant on its common coverage floor; "
                  "every excluded supplier is receipted (visibly "
                  "provisional), never silent",
        "dimension_ids": sorted(d["dimension_id"] for d in dimensions),
    })


# ---------------------------------------------------------------------------
# condition 7 — transition + critic receipts
# ---------------------------------------------------------------------------

_TRANSITION_RECEIPT_TYPES = {"thesis_test_admission", "thesis_transition", "external_plan"}


def _condition_7(projection: Mapping[str, Any]) -> dict[str, Any]:
    """Transition receipts (per-state `receipt_types_seen`, carried into the
    projection's provenance -- see `active_board_stage_c_field_projection.
    _revisions_and_receipts`) are evaluable directly from the projection.

    Critic receipts are a SEPARATE artifact this module does not itself
    produce: no module in Slices 0/A/C (nor thesis_admission, nor
    investigator_turn) emits a `critic`-typed receipt today -- the critic
    described at contract §5.1 ("A critic is mandatory for...") is not
    built. Rather than hard-code that gap, this condition looks for an
    OPTIONAL `projection["critic_receipts"]` list (one entry per supplier
    carrying a critic-mandatory transition, `{"supplier_id": ...}` at
    minimum) a caller may attach when a critic module eventually exists.
    Its total ABSENCE (key not present at all) is the real-field case today
    and is honestly `not_evaluable` with the named missing artifact -- never
    faked as passing. When present, every supplier whose provenance shows a
    transition-shaped receipt type must be covered by >=1 critic receipt."""
    transition_receipt_suppliers = sorted(
        int(sid) for sid, entry in (projection.get("suppliers") or {}).items()
        if set(entry.get("provenance", {}).get("receipt_types_seen") or [])
        & _TRANSITION_RECEIPT_TYPES)
    critic_receipts = projection.get("critic_receipts")
    if critic_receipts is None:
        return _receipt(7, "not_evaluable", {
            "missing_artifact": "critic receipt (contract §5.1: 'A critic "
                                 "is mandatory for a direct mandatory-"
                                 "condition negative, a proposed precise "
                                 "blocker, a supported comparative "
                                 "difference, a thesis that would "
                                 "materially alter readiness, a source "
                                 "conflict, or a high-impact supersession') "
                                 "-- no producing module exists yet in this "
                                 "codebase; projection carries no "
                                 "`critic_receipts` key at all",
            "transition_receipts_seen_suppliers": transition_receipt_suppliers,
            "note": "transition receipts themselves ARE evaluable from "
                    "projection provenance (see transition_receipts_seen_"
                    "suppliers above); only the critic-receipt half of this "
                    "condition is the missing artifact",
        })
    covered = {r.get("supplier_id") for r in critic_receipts}
    missing = [sid for sid in transition_receipt_suppliers if sid not in covered]
    if missing:
        return _receipt(7, "failed", {
            "reason": "one or more suppliers with a material thesis "
                      "transition carry no critic receipt",
            "transition_receipts_seen_suppliers": transition_receipt_suppliers,
            "missing_critic_receipt_suppliers": missing,
        })
    return _receipt(7, "passed", {
        "reason": "every supplier with a material thesis transition (per "
                  "provenance receipt_types_seen) carries >=1 critic "
                  "receipt; transition-receipt coverage is itself evaluable "
                  "from projection provenance",
        "transition_receipts_seen_suppliers": transition_receipt_suppliers,
    })


# ---------------------------------------------------------------------------
# condition 8 — active-research-field postures
# ---------------------------------------------------------------------------

def _condition_8(projection: Mapping[str, Any],
                  propagation_postures: Mapping[str, Any]) -> dict[str, Any]:
    supplier_ids = sorted(int(s) for s in (projection.get("suppliers") or {}).keys())
    receipts = propagation_postures.get("posture_receipts") or []
    by_supplier = {r["supplier_id"]: r for r in receipts}
    missing = [sid for sid in supplier_ids if sid not in by_supplier]
    incomplete = []
    for sid in supplier_ids:
        r = by_supplier.get(sid)
        if r is None:
            continue
        if not (r.get("evidence_basis") and r.get("expected_change_reasoning")
                and r.get("re_entry_condition")):
            incomplete.append(sid)
    hash_mismatch = (propagation_postures.get("projection_hash")
                     != projection.get("projection_hash"))
    if missing or incomplete or hash_mismatch:
        return _receipt(8, "failed", {
            "reason": "one or more frozen suppliers lack a complete "
                      "active-research-field posture receipt bound to this "
                      "projection",
            "missing_supplier_ids": missing,
            "incomplete_supplier_ids": incomplete,
            "projection_hash_mismatch": hash_mismatch,
        })
    return _receipt(8, "passed", {
        "reason": f"all {len(supplier_ids)} frozen supplier(s) carry a "
                  "posture receipt with evidence basis, expected-change "
                  "reasoning and re-entry condition, bound to this "
                  "projection_hash",
        "supplier_ids": supplier_ids,
    })


# ---------------------------------------------------------------------------
# condition 9 — budgets and routes
# ---------------------------------------------------------------------------

def _condition_9(projection: Mapping[str, Any]) -> dict[str, Any]:
    """A derived question basis is evaluable in one of two honest ways: it
    carries a route_class/cost_rank (an actual declared budget/route), or it
    is basis_underivable with a named underivable_reason, or has a valid
    derivation-level route_ceiling receipt. This implements contract §6.4.9:
    “their materiality/source ceiling is explicit.” A derivable question with
    no route_class remains a real gap unless that ceiling is complete."""
    ceiling_reasons = {"no_admissible_route"}
    exclusion_reasons = {
        "no_evidence_class_mapping", "no_linked_held_evidence",
        "identity_unconfirmed",
    }

    def valid_ceiling(value: Any) -> bool:
        if not isinstance(value, Mapping) or value.get("reason") not in ceiling_reasons:
            return False
        limbs = value.get("limbs")
        if not isinstance(limbs, list) or not limbs:
            return False
        if "acceptable_evidence_classes" not in value:
            return False
        return all(isinstance(limb, Mapping)
                   and limb.get("route") in ROUTE_CLASS_ORDER
                   and limb.get("excluded_by") in exclusion_reasons
                   for limb in limbs)

    gaps = []
    route_ceiled_question_ids = []
    malformed_ceiling_question_ids = []
    for a in projection.get("questions_annotated", []):
        if a.get("basis_underivable"):
            continue  # explicit ceiling via underivable_reason -- condition satisfied
        # fresh-eyes finding #4 (2026-07-16): a propagation-closed question
        # (open=False) is resolved -- never a live budgets/routes gap.
        if a.get("open") is False:
            continue
        basis = a.get("derived_basis") or {}
        if basis.get("route_class") is None or basis.get("cost_rank") is None:
            ceiling = a.get("route_ceiling")
            if basis.get("route_class") is None and valid_ceiling(ceiling):
                route_ceiled_question_ids.append(a["question_id"])
                continue
            if "route_ceiling" in a:
                malformed_ceiling_question_ids.append(a["question_id"])
            gaps.append({"subject_type": a.get("subject_type"),
                        "subject_id": a.get("subject_id"),
                        "question_id": a["question_id"]})
    if gaps:
        return _receipt(9, "failed", {
            "reason": "one or more derivable questions carry no route_class/"
                      "cost_rank -- budget/route is neither declared nor "
                      "explicitly ceiled",
            "gaps": gaps,
            "route_ceiled_question_ids": sorted(route_ceiled_question_ids),
            "malformed_ceiling_question_ids": sorted(malformed_ceiling_question_ids),
        })
    total = len(projection.get("questions_annotated", []))
    return _receipt(9, "passed", {
        "reason": f"all {total} annotated question(s) carry either a "
                  "derived route_class/cost_rank or an explicit "
                  "basis_underivable materiality/source ceiling",
        "questions_annotated_total": total,
        "route_ceiled_question_ids": sorted(route_ceiled_question_ids),
        "malformed_ceiling_question_ids": sorted(malformed_ceiling_question_ids),
    })


# ---------------------------------------------------------------------------
# condition 10 — freeze binding
# ---------------------------------------------------------------------------

def _condition_10(projection: Mapping[str, Any], comparative_account: Mapping[str, Any],
                   propagation_postures: Mapping[str, Any], revision: int) -> tuple[dict[str, Any], dict[str, Any]]:
    posture_receipt_ids = sorted(
        r.get("receipt_id") for r in propagation_postures.get("posture_receipts") or [])
    binding = {
        "projection_hash": projection.get("projection_hash"),
        "comparative_account_content_hash": comparative_account.get("content_hash"),
        "posture_receipt_ids": posture_receipt_ids,
        "revision": revision,
        "lineage": deepcopy(dict(projection["lineage"])),
    }
    missing = [k for k in ("projection_hash", "comparative_account_content_hash")
               if not binding.get(k)]
    if missing or not posture_receipt_ids:
        receipt = _receipt(10, "failed", {
            "reason": "one or more freeze-binding fields are missing",
            "missing_fields": missing,
            "posture_receipt_id_count": len(posture_receipt_ids),
        })
    else:
        receipt = _receipt(10, "passed", {
            "reason": "projection_hash, comparative account content_hash "
                      "and every posture receipt id are all bound in the "
                      "freeze",
            **binding,
        })
    return receipt, binding


# ---------------------------------------------------------------------------
# evaluate_readiness / readiness_replay
# ---------------------------------------------------------------------------

def evaluate_readiness(projection: Mapping[str, Any],
                        comparative_account: Mapping[str, Any],
                        propagation_postures: Mapping[str, Any], *,
                        revision: int) -> dict[str, Any]:
    """Deterministically recompute the full §6.4 readiness receipt from a
    named revision over the three Slice 0/C/A artifacts. Same inputs +
    revision -> byte-identical receipt. `ready_for_stage_d` only when every
    one of the ten conditions is `passed`; any `failed`/`not_evaluable` limb
    yields `not_ready` with the enumerated gaps (contract §6.4)."""
    if not isinstance(projection.get("lineage"), Mapping):
        raise ValueError("readiness requires a projection lineage manifest")
    c1 = _condition_1(projection)
    c2 = _condition_2(projection)
    c3 = _condition_3(projection)
    c4 = _condition_4(projection)
    c5 = _condition_5(projection)
    c6 = _condition_6(comparative_account)
    c7 = _condition_7(projection)
    c8 = _condition_8(projection, propagation_postures)
    c9 = _condition_9(projection)
    c10, freeze_binding = _condition_10(projection, comparative_account, propagation_postures, revision)

    conditions = [c1, c2, c3, c4, c5, c6, c7, c8, c9, c10]
    assert [c["condition_id"] for c in conditions] == list(_CONDITION_IDS), (
        "internal error: condition receipts must cover every §6.4 condition "
        "id exactly once, in order")

    gaps = [c for c in conditions if c["status"] != "passed"]
    ready = not gaps
    outcome = "ready_for_stage_d" if ready else "not_ready"

    receipt: dict[str, Any] = {
        "contract_version": THESIS_READINESS_VERSION,
        "revision": revision,
        "outcome": outcome,
        "ready_for_stage_d": ready,
        "conditions": conditions,
        "gaps": [{"condition_id": c["condition_id"], "name": c["name"],
                  "status": c["status"]} for c in gaps],
        "freeze_binding": freeze_binding,
    }
    assert_no_viability_vocabulary(receipt)
    receipt["receipt_hash"] = _hash(receipt, 64)
    return receipt


def readiness_replay(receipt: Mapping[str, Any], projection: Mapping[str, Any],
                      comparative_account: Mapping[str, Any],
                      propagation_postures: Mapping[str, Any]) -> bool:
    """Recompute the readiness receipt from `receipt["revision"]` over the
    given artifacts and byte-compare against `receipt`. A receipt that does
    not replay is invalid -- this is the only validity test this module
    offers for a previously-emitted receipt."""
    revision = receipt.get("revision")
    recomputed = evaluate_readiness(
        projection, comparative_account, propagation_postures, revision=revision)
    return (json.dumps(recomputed, sort_keys=True, separators=(",", ":"))
            == json.dumps(dict(receipt), sort_keys=True, separators=(",", ":")))

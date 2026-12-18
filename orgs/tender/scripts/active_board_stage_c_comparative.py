#!/usr/bin/env python3
"""Phase 5 / Slice C — comparative layer over the unified field projection.

Consumes a `active_board_stage_c_field_projection.build_field_projection`
output (Slice 0) plus a set of typed comparison dimensions (LOCKED, main-loop
design decision — see
`orgs/tender/ops/active_board_stage_c_thesis_investigator_contract.md`
§4.2/§6.3/§7). It never retrieves, never judges, never ranks. It is the
deterministic layer a later semantic pass may interpret; on its own it never
concludes who is ahead.

A comparison dimension is a plain dict:
    {dimension_id, subject: {requirement_row_ids | evidence_class |
     framework_id}, resolution_rule}

Per supplier, a dimension resolves to exactly one coverage state (names match
contract §6.3 exactly):
  - supported                     -- >=1 promoted thesis bears on the subject
                                      via a deterministic predicate
  - searched_not_found_with_receipt -- an absence thesis or a receipted
                                      complete search
  - contradicted                  -- promoted contrary evidence on the
                                      subject
  - not_applicable_with_basis     -- a receipted immateriality disposition
  - unknown                       -- none of the above (incl. register
                                      identity_unresolved)

Only the four non-unknown states are RESOLVED for the common floor. `unknown`
is an explicit, non-pejorative exclusion -- never counted against a supplier.

AMENDED SCHEMA (main-loop adjudication of Slice C DISSENT #1 -- the original
LOCKED `supported` predicate was a pure topicality test that could not
distinguish an affirmative row citation from an absence claim citing the same
row token, a defect realized in the real fixtures): a row-subject topical
match (via `applicability_boundary.requirement_row_ids` or an exact
`B-<12 hex>` token in the statement -- exact token equality, never
fuzzy/semantic) now classifies per bearing thesis:
  - non-empty `supporting_evidence_ids`  -> supported
  - empty evidence ids AND non-empty `supporting_structure_ids`
                                          -> searched_not_found_with_receipt
    (an absence claim on the coverage structure, per this codebase's own
    promotion semantics -- the structure id IS the receipt)
  - neither                               -> unknown, flagged
    `citation_defect: true` (a thesis that mentions a row but cites nothing
    is a defect signal, never resolved)
and aggregates per supplier by precedence contradicted > supported >
searched_not_found_with_receipt > unknown. Still fully deterministic: no
negation detection, no semantics.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping, Sequence

COMPARATIVE_ACCOUNT_VERSION = "stage_c_comparative_account.v1"

RESOLVED_STATES = (
    "supported",
    "searched_not_found_with_receipt",
    "contradicted",
    "not_applicable_with_basis",
)
UNKNOWN_STATE = "unknown"
ALL_STATES = RESOLVED_STATES + (UNKNOWN_STATE,)

# §7 vocabulary ban -- checked over every emitted structure by
# `assert_no_forbidden_vocabulary` (and by the test suite, independently).
FORBIDDEN_VOCABULARY = (
    "stronger",
    "better fit",
    "front-runner",
    "frontrunner",
    "advantage",
    "weak candidate",
    "viable",
    "winner",
)

_ROW_TOKEN_RE = re.compile(r"B-[0-9a-f]{12}")

# Register-route dispositions that count as a resolved, non-unknown state for
# an `evidence_class`-subject dimension (contract §6.3: register evidence_found
# / no_register_presence are the receipted register outcomes; identity_unresolved
# and source_blocked are named unknown; not_run carries no evidence at all).
_REGISTER_SUPPORTED_DISPOSITIONS = {"evidence_found"}
_REGISTER_ABSENCE_DISPOSITIONS = {"no_register_presence"}

# FIX (fresh-eyes finding #1, 2026-07-16): `contradicted` must key on direct
# conflicting evidence about the SUBJECT (contract §5.3), never on a bearing
# thesis's own `competing_interpretations` status -- a `weakened`/`rejected`
# alternative is the thesis's internal uncertainty bookkeeping being
# down-weighted (§5.1 normal lifecycle output), not contrary evidence. The
# deterministic marker for direct conflicting evidence is the thesis's own
# non-empty `thesis.disconfirming_evidence_ids` (contract §2.1 schema). The
# prior `_rejected_bearing` path (keyed on competing-interpretation status)
# has been removed.


def _hash(value: Any, length: int = 32) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def assert_no_forbidden_vocabulary(value: Any, path: str = "$") -> None:
    """Walk `value` and raise if any §7-forbidden term appears in any string
    leaf (case-insensitive substring match). Applied to every account this
    module builds, and callable directly by tests/consumers."""
    if isinstance(value, str):
        low = value.lower()
        for term in FORBIDDEN_VOCABULARY:
            if term in low:
                raise ValueError(
                    f"forbidden vocabulary '{term}' found at {path}: {value!r}")
    elif isinstance(value, Mapping):
        for k, v in value.items():
            assert_no_forbidden_vocabulary(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            assert_no_forbidden_vocabulary(v, f"{path}[{i}]")


# ---------------------------------------------------------------------------
# per-subject-type resolution
# ---------------------------------------------------------------------------

def _bearing_theses_for_rows(
        supplier: Mapping[str, Any],
        row_ids: set[str]) -> list[tuple[Mapping[str, Any], list[str]]]:
    """Every promoted thesis (board_understanding) that bears on >=1 of
    `row_ids` via the LOCKED deterministic predicate: `applicability_boundary.
    requirement_row_ids` containing a subject row, OR an exact `B-<12 hex>`
    subject-row token in the thesis `statement` (exact token equality, never
    fuzzy/semantic matching)."""
    out: list[tuple[Mapping[str, Any], list[str]]] = []
    for u in supplier.get("board_understandings") or []:
        thesis = u.get("thesis") or {}
        boundary = thesis.get("applicability_boundary") or {}
        boundary_rows = set(boundary.get("requirement_row_ids") or [])
        statement_tokens = set(_ROW_TOKEN_RE.findall(u.get("statement") or ""))
        matched = sorted((boundary_rows | statement_tokens) & row_ids)
        if matched:
            out.append((u, matched))
    return out


def _classify_bearing_thesis(u: Mapping[str, Any]) -> str:
    """AMENDED per-thesis classification of a topical row match (main-loop
    adjudicated repair of DISSENT #1, further repaired by fresh-eyes finding
    #1): a bearing thesis carrying its own non-empty
    `thesis.disconfirming_evidence_ids` -> contradicted (direct conflicting
    evidence about the subject, contract §5.3) -- checked FIRST, ahead of the
    evidence-backed/structure-only/defect ladder, since disconfirming
    evidence on an otherwise-supporting thesis is still direct conflicting
    evidence about the subject. evidence-backed -> supported; structure-only
    -> searched_not_found_with_receipt (the structure id IS the receipt for
    an absence claim on the coverage structure); neither -> citation_defect
    (never resolved). Deterministic -- no semantics, no reliance on
    competing_interpretations status."""
    if (u.get("thesis") or {}).get("disconfirming_evidence_ids"):
        return "contradicted"
    if u.get("supporting_evidence_ids"):
        return "supported"
    if u.get("supporting_structure_ids"):
        return "searched_not_found_with_receipt"
    return "citation_defect"


def _resolve_row_subject(supplier: Mapping[str, Any], row_ids: set[str],
                          linkage_gap_probe: str | None) -> dict[str, Any]:
    bearing = _bearing_theses_for_rows(supplier, row_ids)
    if bearing:
        matched_rows = sorted({r for _, rows in bearing for r in rows})
        by_class: dict[str, list[Mapping[str, Any]]] = {
            "contradicted": [], "supported": [], "searched_not_found_with_receipt": [],
            "citation_defect": []}
        for u, _ in bearing:
            by_class[_classify_bearing_thesis(u)].append(u)

        def _receipts(theses: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
            return {
                "matched_row_ids": matched_rows,
                "thesis_ids": sorted({u["understanding_id"] for u in theses}),
                "evidence_ids": sorted({e for u in theses
                                        for e in (u.get("supporting_evidence_ids") or [])}),
                "structure_ids": sorted({s for u in theses
                                         for s in (u.get("supporting_structure_ids") or [])}),
                "contrary_evidence_ids": sorted({c for u in theses
                                                 for c in (u.get("contrary_evidence_ids") or [])}),
                "disconfirming_evidence_ids": sorted({
                    d for u in theses
                    for d in ((u.get("thesis") or {}).get("disconfirming_evidence_ids") or [])}),
            }

        if by_class["contradicted"]:
            theses = by_class["contradicted"]
            return {
                "state": "contradicted",
                "reason": (
                    f"promoted thesis(es) bearing on row(s) {matched_rows} carry "
                    "direct conflicting evidence about the subject "
                    "(non-empty thesis.disconfirming_evidence_ids)"),
                "receipts": _receipts(theses),
            }
        if by_class["supported"]:
            theses = by_class["supported"]
            return {
                "state": "supported",
                "reason": (
                    f"{len(theses)} promoted thesis(es) bear on row(s) {matched_rows} "
                    "via a topical match AND cite supporting evidence "
                    "(amended schema: evidence-backed topical match)"),
                "receipts": _receipts(theses),
            }
        if by_class["searched_not_found_with_receipt"]:
            theses = by_class["searched_not_found_with_receipt"]
            return {
                "state": "searched_not_found_with_receipt",
                "reason": (
                    f"{len(theses)} promoted thesis(es) bear on row(s) {matched_rows} "
                    "with empty supporting_evidence_ids and a coverage-structure "
                    "citation -- a receipted absence claim (the structure id is "
                    "the receipt; amended schema)"),
                "receipts": _receipts(theses),
            }
        # topical match citing neither evidence nor structure: a defect
        # signal, never resolved (amended schema).
        theses = by_class["citation_defect"]
        receipts = _receipts(theses)
        receipts["citation_defect"] = True
        return {
            "state": UNKNOWN_STATE,
            "reason": (
                f"promoted thesis(es) mention row(s) {matched_rows} but cite no "
                "supporting evidence or structure (citation_defect -- a defect "
                "signal, never resolved; excluded as unknown, not counted "
                "against the supplier)"),
            "receipts": receipts,
        }

    # No bearing thesis -- excluded as unknown. `linkage_gap_probe` is an
    # optional, diagnostic-only literal substring (never used to decide the
    # coverage state) that surfaces the named case where a supplier's board
    # carries subject-adjacent prose that cites no row structurally (contract
    # gap this account must name, not paper over -- see the field_initializer/
    # formation layer, not this slice, for the fix).
    linkage_gap_ids: list[str] = []
    if linkage_gap_probe:
        needle = linkage_gap_probe.lower()
        for u in supplier.get("board_understandings") or []:
            if needle in (u.get("statement") or "").lower():
                linkage_gap_ids.append(u["understanding_id"])
    linkage_gap = bool(linkage_gap_ids)
    reason = (
        "no promoted thesis cites a subject row for this supplier "
        "(excluded as unknown -- not counted against the supplier)")
    if linkage_gap:
        reason += (
            "; subject-adjacent prose exists with no structured row "
            "citation (linkage_gap -- a formation-layer gap, not a defect "
            "of this comparison)")
    return {
        "state": UNKNOWN_STATE,
        "reason": reason,
        "receipts": {
            "matched_row_ids": [],
            "linkage_gap": linkage_gap,
            "linkage_gap_understanding_ids": sorted(linkage_gap_ids),
        },
    }


def _resolve_evidence_class_subject(supplier: Mapping[str, Any],
                                     evidence_class: str) -> dict[str, Any]:
    dispositions = supplier.get("register_dispositions") or {}
    entries = [
        {"question_id": qid, **d} for qid, d in dispositions.items()
    ]
    found = [e for e in entries if e.get("disposition") in _REGISTER_SUPPORTED_DISPOSITIONS]
    absent = [e for e in entries if e.get("disposition") in _REGISTER_ABSENCE_DISPOSITIONS]

    if found:
        return {
            "state": "supported",
            "reason": f"register route returned evidence_found for evidence_class {evidence_class}",
            "receipts": {
                "register_test_ids": sorted({e["test_id"] for e in found if e.get("test_id")}),
                "register_question_ids": sorted({e["question_id"] for e in found}),
            },
        }
    if absent:
        return {
            "state": "searched_not_found_with_receipt",
            "reason": f"register route returned a receipted no_register_presence for evidence_class {evidence_class}",
            "receipts": {
                "register_test_ids": sorted({e["test_id"] for e in absent if e.get("test_id")}),
                "register_question_ids": sorted({e["question_id"] for e in absent}),
            },
        }

    dispositions_seen = sorted({e.get("disposition") for e in entries})
    if "identity_unresolved" in dispositions_seen:
        reason = (
            "register disposition identity_unresolved -- excluded as unknown "
            "per contract §6.3, not counted against the supplier")
    elif "source_blocked" in dispositions_seen:
        reason = "register disposition source_blocked -- excluded as unknown"
    else:
        reason = "no register route executed for this supplier (not_run) -- excluded as unknown"
    return {
        "state": UNKNOWN_STATE,
        "reason": reason,
        "receipts": {"dispositions_seen": dispositions_seen},
    }


def _resolve_framework_subject(projection: Mapping[str, Any], sid: int,
                                framework_id: str) -> dict[str, Any]:
    entry = (projection.get("framework_identity") or {}).get(framework_id)
    if entry and sid in (entry.get("member_supplier_ids") or []):
        return {
            "state": "supported",
            "reason": f"supplier is a member of framework_identity {framework_id}",
            "receipts": {
                "framework_id": framework_id,
                "member_award_ids": list(entry.get("member_award_ids") or []),
            },
        }
    return {
        "state": UNKNOWN_STATE,
        "reason": (
            "supplier is not a member of this framework_identity entry -- "
            "excluded as unknown"),
        "receipts": {"framework_id": framework_id},
    }


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------

def resolve_dimension(projection: Mapping[str, Any],
                       dimension: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
    """Deterministic per-supplier coverage-state resolution for `dimension`
    over `projection`. Returns {supplier_id: {state, reason, receipts}}."""
    subject = dimension.get("subject") or {}
    row_ids = set(subject.get("requirement_row_ids") or [])
    evidence_class = subject.get("evidence_class")
    framework_id = subject.get("framework_id")
    linkage_gap_probe = dimension.get("linkage_gap_probe")

    out: dict[int, dict[str, Any]] = {}
    for sid_str, supplier in sorted((projection.get("suppliers") or {}).items(),
                                     key=lambda kv: str(kv[0])):
        sid = int(sid_str)
        if evidence_class is not None:
            out[sid] = _resolve_evidence_class_subject(supplier, evidence_class)
        elif framework_id is not None:
            out[sid] = _resolve_framework_subject(projection, sid, framework_id)
        else:
            out[sid] = _resolve_row_subject(supplier, row_ids, linkage_gap_probe)
    return out


def common_floor(projection: Mapping[str, Any],
                  dimension: Mapping[str, Any]) -> dict[str, Any]:
    """Who is RESOLVED on `dimension`. Excluded suppliers are listed with
    their coverage state and a non-pejorative reason -- excluded-as-unknown is
    always explicit, never silent."""
    coverage = resolve_dimension(projection, dimension)
    resolved = {sid: c for sid, c in coverage.items() if c["state"] in RESOLVED_STATES}
    excluded = {sid: {"state": c["state"], "reason": c["reason"]}
                for sid, c in coverage.items() if c["state"] == UNKNOWN_STATE}
    return {
        "dimension_id": dimension.get("dimension_id"),
        "resolved_supplier_ids": sorted(resolved),
        "resolved": resolved,
        "excluded_supplier_ids": sorted(excluded),
        "excluded": excluded,
    }


def admissible_comparisons(projection: Mapping[str, Any],
                            dimensions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Dimensions where >=2 (frozen -- i.e. present-in-projection) suppliers
    are resolved, each carrying its floor receipt. A dimension with <2
    resolved suppliers has no common floor and is not admissible."""
    out: list[dict[str, Any]] = []
    for dimension in dimensions:
        floor = common_floor(projection, dimension)
        if len(floor["resolved_supplier_ids"]) >= 2:
            out.append({
                "dimension_id": dimension.get("dimension_id"),
                "dimension": dimension,
                "floor_receipt": floor,
            })
    return out


def build_comparative_account(projection: Mapping[str, Any],
                               comparisons: Sequence[Mapping[str, Any]], *,
                               revision: int) -> dict[str, Any]:
    """Per admissible dimension: participating suppliers' relevant promoted
    thesis ids + evidence handles + coverage states, ordered by supplier_id
    ONLY -- no ranking, no scoring, no viability language anywhere (incl.
    receipts). The deterministic layer never concludes; this account is what
    a later semantic pass may interpret. Content-hash bound to
    `projection_hash`."""
    dimensions_out: list[dict[str, Any]] = []
    for comp in comparisons:
        floor = comp["floor_receipt"]
        participants = []
        for sid in sorted(floor["resolved_supplier_ids"]):
            c = floor["resolved"][sid]
            participants.append({
                "supplier_id": sid,
                "coverage_state": c["state"],
                "reason": c["reason"],
                "receipts": c["receipts"],
            })
        dimensions_out.append({
            "dimension_id": comp["dimension_id"],
            "subject": (comp.get("dimension") or {}).get("subject"),
            "participant_supplier_ids": sorted(floor["resolved_supplier_ids"]),
            "participants": participants,
            "excluded": floor["excluded"],
        })

    account: dict[str, Any] = {
        "contract_version": COMPARATIVE_ACCOUNT_VERSION,
        "revision": revision,
        "projection_hash": projection.get("projection_hash"),
        "dimensions": dimensions_out,
    }
    assert_no_forbidden_vocabulary(account)
    account["content_hash"] = _hash(account)
    return account

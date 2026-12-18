#!/usr/bin/env python3
"""Material evidence units, temporal envelopes and derived question priorities.

Build-plan Phase 1 (thesis-led Stage C redesign) / phase1_order.md step 5:
deterministic, non-interpretive derivation from the frozen Stage B v2 substrate.

Hard rules encoded here (contract §3.1–3.3, Bruce guardrails 2026-07-15):
- an MEU retains its bounded text-bearing content — a title/description can never
  be replaced by a count (the Cyrenians AWE-144264 correction);
- derivation never manufactures meaning: no cohort, capability, preference,
  repetition-confidence or delivery claim; `change_posture` stays `unresolved`
  until a thesis cites it;
- every MEU must end up integrated / explicitly non-material (cited reason) /
  queued / source-blocked — structures cannot silently drop one;
- reference entities are typed context and structurally barred from the frozen
  field and every readiness/comparative denominator;
- question priority fields are DERIVED (route options after question admission,
  then ranked) — declared metadata was the step-2 bootstrap only.

Everything is pure and replayable: same inputs → byte-identical outputs and hashes.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterable, Mapping

from active_board_stage_c_thesis_admission import ROUTE_CLASS_ORDER

MEU_VERSION = "stage_c_meu.v1"
REFERENCE_ENTITY_VERSION = "stage_c_reference_entity.v1"

MEU_KINDS = {
    "award_event", "appointment_episode", "event_cluster",
    "relationship_trajectory", "anomaly", "contradiction",
    "official_document_fact", "register_fact", "website_fact", "accounts_fact",
    "source_coverage", "identity_fact",
}
INTEGRATION_STATES = {
    "integrated", "explicitly_non_material", "queued_for_inspection",
    "source_blocked",
}
CURRENTNESS = {"current", "historical", "expired", "future", "undated", "unresolved"}
# bounded text lane cap: enough for any held description, small enough to stay a
# lane rather than a document dump
TEXT_LANE_MAX_CHARS = 2000


def _hash(value: Any, length: int = 16) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _bounded(text: Any) -> str | None:
    if text is None:
        return None
    text = str(text)
    return text if len(text) <= TEXT_LANE_MAX_CHARS else text[:TEXT_LANE_MAX_CHARS]


def temporal_envelope(event: Mapping[str, Any], as_of: str) -> dict[str, Any]:
    """Contract §3.2, deterministic subset. Dates in, posture out — nothing more.

    currentness: undated (no award date), expired (contract_end passed), current
    (inside contract dates), future (contract_start ahead), else historical (a
    dated past appointment is a historical fact; with no end date it is NOT
    claimed current). change_posture is a cited interpretation and therefore
    always `unresolved` at this layer.
    """
    award_date = event.get("award_date")
    start = event.get("contract_start")
    end = event.get("contract_end")
    if not award_date and not start and not end:
        currentness = "undated"
    elif end is not None and end < as_of:
        currentness = "expired"
    elif start is not None and start > as_of:
        currentness = "future"
    elif start is not None and start <= as_of and (end is None or end >= as_of):
        currentness = "current"
    else:
        currentness = "historical"
    return {
        "observed_at": None,
        "source_published_at": None,
        "effective_from": start or award_date,
        "effective_to": end,
        "describes_period": {"start": award_date or start, "end": end},
        "currentness": currentness,
        "freshness_status": "not_applicable",
        "change_posture": "unresolved",
        "reassessment_trigger": [],
        "as_of": as_of,
    }


def _award_event_meu(event: Mapping[str, Any], subject: str, subject_id: Any,
                     as_of: str, opportunity_cpvs: set[str]) -> dict[str, Any]:
    cpvs = list(event.get("cpvs") or [])
    materiality_basis = ["held_award_event"]
    if event.get("description"):
        materiality_basis.append("text_bearing_description")
    if opportunity_cpvs & set(cpvs):
        materiality_basis.append("opportunity_cpv_overlap")
    if event.get("framework_status") not in (None, "not_framework"):
        materiality_basis.append("framework_ambiguity")
    return {
        "meu_version": MEU_VERSION,
        "meu_id": "MEU-" + _hash(["award_event", subject, subject_id,
                                  event.get("event_id")]),
        "kind": "award_event",
        "subject": subject,
        "subject_id": subject_id,
        "canonical_evidence_ids": [event.get("event_id")],
        "member_meu_ids": [],
        "source_ids": [s for s in [event.get("source")] if s],
        "literal_or_structured_content": {
            "title": _bounded(event.get("title")),
            "description": _bounded(event.get("description")),
            "award_date": event.get("award_date"),
            "buyer": event.get("buyer"),
            "buyer_id": event.get("buyer_id"),
            "value": event.get("value"),
            "value_kind": event.get("value_kind"),
            "cpvs": cpvs,
            "framework_status": event.get("framework_status"),
            "ocid": event.get("ocid"),
        },
        "provenance_class": "held",
        "temporal": temporal_envelope(event, as_of),
        "scope": {"cpv": cpvs, "buyer": event.get("buyer_id"),
                  "requirement_row_ids": [], "service": None, "geography": None},
        "directness": "historical",
        "materiality_basis": materiality_basis,
        "integration_state": "queued_for_inspection",
        "integrated_via_structure_id": None,
        "integration_receipt_id": None,
    }


def derive_meus(column: Mapping[str, Any], *, subject: str, as_of: str,
                opportunity_cpvs: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Derive the MEU set for one Stage B v2 supplier column or buyer profile.

    Atomic award-event MEUs for every held `overall` event (the bounded
    text-bearing lane), plus deterministic grouped relationship-trajectory MEUs
    per buyer with >=2 events. Grouping never removes the atoms: members remain
    individually dispositionable, so a material exception cannot vanish inside an
    aggregate (contract §3.1).
    """
    subject_id = column.get("supplier_id") or column.get("buyer_id")
    events = list((column.get("appointment_history_overall") or {}).get("events") or [])
    opp_cpvs = set(opportunity_cpvs)
    meus = [_award_event_meu(e, subject, subject_id, as_of, opp_cpvs) for e in events]
    by_event_id = {m["canonical_evidence_ids"][0]: m["meu_id"] for m in meus}

    groups: dict[Any, list[Mapping[str, Any]]] = {}
    for e in events:
        groups.setdefault(e.get("buyer_id"), []).append(e)
    for buyer_id, group in sorted(groups.items(), key=lambda kv: str(kv[0])):
        if buyer_id is None or len(group) < 2:
            continue
        group = sorted(group, key=lambda e: (e.get("award_date") or "", e.get("event_id")))
        dates = [e.get("award_date") for e in group]
        meus.append({
            "meu_version": MEU_VERSION,
            "meu_id": "MEU-" + _hash(["relationship_trajectory", subject,
                                      subject_id, buyer_id,
                                      [e.get("event_id") for e in group]]),
            "kind": "relationship_trajectory",
            "subject": subject,
            "subject_id": subject_id,
            "canonical_evidence_ids": [e.get("event_id") for e in group],
            "member_meu_ids": [by_event_id[e.get("event_id")] for e in group],
            "source_ids": sorted({e.get("source") for e in group if e.get("source")}),
            "literal_or_structured_content": {
                "buyer": group[0].get("buyer"),
                "buyer_id": buyer_id,
                "event_count": len(group),
                "award_dates": dates,
                # the bounded text lane survives grouping: titles stay readable
                "titles": [_bounded(e.get("title")) for e in group],
            },
            "provenance_class": "held",
            "temporal": {
                **temporal_envelope({"award_date": (dates[0] or None)}, as_of),
                "describes_period": {"start": next((d for d in dates if d), None),
                                     "end": next((d for d in reversed(dates) if d), None)},
            },
            "scope": {"cpv": sorted({c for e in group for c in (e.get("cpvs") or [])}),
                      "buyer": buyer_id, "requirement_row_ids": [],
                      "service": None, "geography": None},
            "directness": "historical",
            "materiality_basis": ["held_award_events_same_buyer"],
            "integration_state": "queued_for_inspection",
            "integrated_via_structure_id": None,
            "integration_receipt_id": None,
        })
    return meus


def apply_meu_dispositions(meus: list[Mapping[str, Any]],
                           dispositions: Mapping[str, Mapping[str, Any]],
                           revision: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply an accountable disposition per MEU; return (new_meus, receipt).

    Rules: unknown MEU ids are rejected; `explicitly_non_material` requires a
    cited reason; `integrated` requires the integrating structure id;
    `source_blocked` requires a route/reason; undispositioned MEUs stay queued —
    they never disappear.
    """
    known = {m["meu_id"] for m in meus}
    errs = [f"unknown meu_id: {mid}" for mid in dispositions if mid not in known]
    for mid, d in dispositions.items():
        state = d.get("state")
        if state not in INTEGRATION_STATES:
            errs.append(f"{mid}: invalid state {state}")
        elif state == "explicitly_non_material" and not d.get("reason"):
            errs.append(f"{mid}: explicitly_non_material requires a cited reason")
        elif state == "integrated" and not d.get("structure_id"):
            errs.append(f"{mid}: integrated requires the integrating structure_id")
        elif state == "source_blocked" and not d.get("reason"):
            errs.append(f"{mid}: source_blocked requires the blocked route/reason")
    if errs:
        raise ValueError("meu disposition rejected: " + "; ".join(errs))
    out = []
    for m in meus:
        m2 = dict(m)
        d = dispositions.get(m["meu_id"])
        if d:
            m2["integration_state"] = d["state"]
            m2["integrated_via_structure_id"] = d.get("structure_id")
            m2["disposition_reason"] = d.get("reason")
            m2["disposition_question_id"] = d.get("question_id")
            m2["integration_receipt_id"] = "MIR-" + _hash([m["meu_id"], d["state"], revision])
        out.append(m2)
    receipt = {
        "receipt_type": "meu_disposition",
        "receipt_id": "MDR-" + _hash([sorted(dispositions), revision]),
        "revision": revision,
        "counts": {s: sum(1 for m in out if m["integration_state"] == s)
                   for s in sorted(INTEGRATION_STATES)},
        "meu_ids": sorted(known),
    }
    return out, receipt


def verify_structure_retains_meus(structure: Mapping[str, Any],
                                  meus: list[Mapping[str, Any]]) -> list[str]:
    """No-silent-drop check: every derived MEU must be either retained by the
    structure or set aside with a cited reason. Returns violations (empty = ok)."""
    retained = set(structure.get("retained_meu_ids") or [])
    set_aside = {s.get("meu_id"): s.get("reason")
                 for s in (structure.get("set_aside") or [])}
    errs = []
    for m in meus:
        mid = m["meu_id"]
        if mid in retained:
            continue
        if mid in set_aside:
            if not set_aside[mid]:
                errs.append(f"{mid}: set aside without a cited reason")
            continue
        errs.append(f"{mid}: silently dropped (neither retained nor set aside)")
    return errs


# ---------------------------------------------------------------------------
# Reference entities (contract §2.3): typed context, never contenders.
# ---------------------------------------------------------------------------

def derive_reference_entities(buyer_profile: Mapping[str, Any],
                              frozen_supplier_ids: Iterable[int],
                              as_of: str) -> list[dict[str, Any]]:
    """Historical winners in the buyer's held appointment history that are NOT
    frozen contenders. Non-interpretive: role is `historical_winner`, identity is
    whatever the substrate holds (usually supplier_id only)."""
    frozen = {int(s) for s in frozen_supplier_ids}
    events = list((buyer_profile.get("appointment_history_overall") or {}).get("events") or [])
    by_supplier: dict[int, list[Mapping[str, Any]]] = {}
    for e in events:
        sid = e.get("supplier_id")
        if sid is None or int(sid) in frozen:
            continue
        by_supplier.setdefault(int(sid), []).append(e)
    refs = []
    for sid, evs in sorted(by_supplier.items()):
        dates = sorted(d for d in (e.get("award_date") for e in evs) if d)
        refs.append({
            "contract_version": REFERENCE_ENTITY_VERSION,
            "reference_entity_id": "REF-" + _hash(["historical_winner", sid]),
            "role": "historical_winner",
            "identity": {"supplier_id": sid, "name": None},
            "evidence_event_ids": sorted(e.get("event_id") for e in evs),
            "temporal": {"first_award_date": dates[0] if dates else None,
                         "last_award_date": dates[-1] if dates else None,
                         "as_of": as_of},
            "provenance": "held_buyer_appointment_history",
        })
    return refs


def assert_reference_exclusion(reference_entities: list[Mapping[str, Any]],
                               denominator_supplier_ids: Iterable[Any],
                               denominator_name: str) -> None:
    """Reject any reference entity appearing in a frozen-field, readiness or
    comparative denominator. Raises — this is a structural bar, not a warning."""
    ref_ids = {r["identity"]["supplier_id"] for r in reference_entities}
    overlap = ref_ids & {int(s) for s in denominator_supplier_ids}
    if overlap:
        raise ValueError(
            f"reference entities {sorted(overlap)} illegally present in "
            f"denominator '{denominator_name}' (contract §2.3)")


# ---------------------------------------------------------------------------
# Derived question priorities (guardrail 1: routes derived AFTER admission).
# ---------------------------------------------------------------------------

# which route classes can carry which evidence class — availability, not licence
_EVIDENCE_ROUTES = {
    "award_event": ["held_substrate", "official_source"],
    "official_document_fact": ["held_substrate", "official_source"],
    "register_fact": ["official_source"],
    "accounts_fact": ["held_substrate", "official_source"],
    "website_fact": ["own_site_identity_confirmed"],
    "identity_fact": ["held_substrate", "official_source", "open_web"],
    "published_source_fact": ["open_web"],
}


def derive_route_options_with_exclusions(
        test: Mapping[str, Any], meus: list[Mapping[str, Any]],
        identity_confirmed: bool, *, bootstrap_route: str | None = None
        ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Return admissible routes plus receipts for candidates excluded on a limb.

    The question precedes the route: this consumes an admitted test's declared
    acceptable evidence classes and the held MEU set; it never invents a question.
    The optional bootstrap route is included only in the exclusion receipt when
    its evidence mapping is absent.  The projection layer alone may apply the
    conditional bootstrap floor after it has unioned every citing basis.
    """
    held_evidence = {eid for m in meus for eid in m.get("canonical_evidence_ids", [])}
    wanted = set()
    for cls in test.get("acceptable_evidence_classes", []):
        for route in _EVIDENCE_ROUTES.get(cls, []):
            wanted.add(route)
    linked_held = held_evidence & set(test.get("held_candidate_evidence_ids")
                                      or held_evidence)
    candidates = set(wanted)
    if bootstrap_route in ROUTE_CLASS_ORDER:
        candidates.add(bootstrap_route)

    admitted: set[str] = set()
    exclusions: list[dict[str, str]] = []
    for route in sorted(candidates, key=lambda r: ROUTE_CLASS_ORDER.get(r, 8)):
        if route == "held_substrate" and not linked_held:
            exclusions.append({"route": route,
                               "excluded_by": "no_linked_held_evidence"})
        elif route == "own_site_identity_confirmed" and not identity_confirmed:
            exclusions.append({"route": route, "excluded_by": "identity_unconfirmed"})
            admitted.add("identity_candidate_discovery")
        elif route not in wanted:
            exclusions.append({"route": route,
                               "excluded_by": "no_evidence_class_mapping"})
        else:
            admitted.add(route)
    ranked = sorted(admitted, key=lambda r: ROUTE_CLASS_ORDER.get(r, 8))
    return ([{"route_class": r, "order": i} for i, r in enumerate(ranked)],
            exclusions)


def derive_route_options(test: Mapping[str, Any], meus: list[Mapping[str, Any]],
                         identity_confirmed: bool) -> list[dict[str, Any]]:
    """Derive and rank the route classes able to answer an ADMITTED test.

    This preserves the long-standing public return shape.  Callers that need
    an auditable ceiling receipt use ``derive_route_options_with_exclusions``.
    """
    routes, _ = derive_route_options_with_exclusions(test, meus, identity_confirmed)
    return routes


def derive_question_basis(question_id: str, *, linked_thesis: Mapping[str, Any],
                          requirement_rows: list[Mapping[str, Any]],
                          meus: list[Mapping[str, Any]],
                          acceptable_evidence_classes: list[str],
                          identity_confirmed: bool,
                          bootstrap_route: str | None = None) -> dict[str, Any]:
    """Compute the comparator fields for one open question from the thesis
    network — replacing the step-2 declared metadata (fresh-eyes finding 2 exit).

    Deterministic rules, each named in `basis`:
    - gate_decisive: the question bears on a mandatory requirement row named in
      the thesis applicability boundary;
    - expected_decision_value: high when the linked thesis funds a material
      uncertainty or a mandatory row is at stake; medium when live competing
      interpretations exist; low otherwise;
    - route_class: cheapest derived route able to carry the evidence;
    - cost_rank: that route's source-order rank.
    """
    boundary = ((linked_thesis.get("thesis") or {}).get("applicability_boundary") or {})
    row_ids = set(boundary.get("requirement_row_ids") or [])
    rows = {r.get("row_id"): r for r in requirement_rows}
    gate_decisive = any((rows.get(rid) or {}).get("mandatory") for rid in row_ids)

    if gate_decisive or linked_thesis.get("material_effect") == "funds_material_uncertainty":
        value = "high"
    elif any(ci.get("status") == "live" for ci in
             ((linked_thesis.get("thesis") or {}).get("competing_interpretations") or [])):
        value = "medium"
    else:
        value = "low"

    routes, exclusions = derive_route_options_with_exclusions(
        {"acceptable_evidence_classes": acceptable_evidence_classes},
        meus, identity_confirmed, bootstrap_route=bootstrap_route)
    route_class = routes[0]["route_class"] if routes else None
    return {
        "question_id": question_id,
        "open": True,
        "gate_decisive": gate_decisive,
        "expected_decision_value": value,
        "route_class": route_class,
        "cost_rank": ROUTE_CLASS_ORDER.get(route_class, 8),
        "derived": True,
        "basis": {
            "linked_understanding_id": linked_thesis.get("understanding_id"),
            "mandatory_rows_at_stake": sorted(
                rid for rid in row_ids if (rows.get(rid) or {}).get("mandatory")),
            "value_rule": ("mandatory_row_or_material_uncertainty" if value == "high"
                           else "live_competing_interpretations" if value == "medium"
                           else "default_low"),
            "route_options": routes,
            "route_exclusions": exclusions,
            "acceptable_evidence_classes": list(acceptable_evidence_classes),
        },
    }


# ---------------------------------------------------------------------------
# v2 evidence structures: MEU-retaining projections of the held substrate.
# Same skeleton, hashing and lineage rules as v1 (active_board_stage_c_
# intelligence.py); additive fields carry MEU accountability and the bounded
# text-bearing lane.
# ---------------------------------------------------------------------------

from active_board_stage_c_intelligence import (  # noqa: E402
    _contains_interpretive_language as _interpretive,
    _ordered_ids,
    _require,
    _structure_id,
)

EVIDENCE_STRUCTURE_V2 = "stage_c_evidence_structure.v2"
STRUCTURE_TYPES_V2 = {
    "overall_appointment_history_v2", "reference_entity_network",
    "materiality_inventory",
}
# held literal source text (title/description lanes) is quoted evidence with
# provenance, not a derived assertion — exempt from the interpretive-language
# check that guards everything the derivation itself writes
_LITERAL_LANE_KEYS = {"title", "description", "titles"}


def _strip_literal_lanes(value):
    if isinstance(value, Mapping):
        return {k: _strip_literal_lanes(v) for k, v in value.items()
                if k not in _LITERAL_LANE_KEYS}
    if isinstance(value, list):
        return [_strip_literal_lanes(v) for v in value]
    return value


def validate_evidence_structure_v2(structure: Mapping[str, Any],
                                   meus: list[Mapping[str, Any]],
                                   *, known_evidence_ids: set[str] | None = None
                                   ) -> dict[str, Any]:
    """v1 lineage rules + MEU accountability. Raises on any violation."""
    _require(structure, {
        "structure_id", "contract_version", "structure_type", "scope", "subjects",
        "requirement_row_ids", "input_evidence_ids", "input_episode_ids",
        "computed_values", "coverage", "temporal_bounds", "derivation_method",
        "derivation_version", "source_state_hash", "created_revision",
        "retained_meu_ids", "set_aside",
    }, "v2 evidence structure")
    if structure.get("contract_version") != EVIDENCE_STRUCTURE_V2:
        raise ValueError("unsupported v2 evidence structure contract")
    if structure.get("structure_type") not in STRUCTURE_TYPES_V2:
        raise ValueError("unsupported v2 evidence structure type")
    evidence_ids = _ordered_ids(structure.get("input_evidence_ids") or [])
    if known_evidence_ids is not None and not set(evidence_ids) <= known_evidence_ids:
        raise ValueError("v2 evidence structure input evidence does not resolve")
    drops = verify_structure_retains_meus(structure, meus)
    if drops:
        raise ValueError("v2 evidence structure MEU accountability: " + "; ".join(drops))
    known_meus = {m["meu_id"] for m in meus}
    unknown = set(structure.get("retained_meu_ids") or []) - known_meus
    if unknown:
        raise ValueError(f"v2 evidence structure retains unknown MEUs: {sorted(unknown)}")
    if _interpretive(_strip_literal_lanes({
        "computed_values": structure.get("computed_values"),
        "coverage": structure.get("coverage"),
        "temporal_bounds": structure.get("temporal_bounds"),
    })):
        raise ValueError("v2 evidence structure contains interpretive language")
    if structure.get("structure_id") != _structure_id(structure):
        raise ValueError("v2 evidence structure ID does not match its content")
    normalized = json.loads(json.dumps(dict(structure)))
    normalized["content_hash"] = _hash(
        {k: v for k, v in normalized.items() if k != "content_hash"}, 64)
    return normalized


def build_overall_appointment_structure_v2(
    column: Mapping[str, Any], meus: list[Mapping[str, Any]], *,
    stage_b_content_hash: str, created_revision: int, as_of: str,
) -> dict[str, Any]:
    """The bounded text-bearing `overall` appointment lane (build plan Phase 1
    item 3, the Cyrenians correction): every held overall event appears with its
    title/description verbatim; every derived MEU is retained by ID."""
    subject_id = column.get("supplier_id") or column.get("buyer_id")
    history = column.get("appointment_history_overall") or {}
    events = list(history.get("events") or [])
    event_meus = [m for m in meus if m.get("subject_id") == subject_id]
    lane = [{
        "event_id": e.get("event_id"),
        "award_date": e.get("award_date"),
        "buyer": e.get("buyer"), "buyer_id": e.get("buyer_id"),
        "title": _bounded(e.get("title")),
        "description": _bounded(e.get("description")),
        "value": e.get("value"), "value_kind": e.get("value_kind"),
        "cpvs": list(e.get("cpvs") or []),
        "framework_status": e.get("framework_status"),
    } for e in sorted(events, key=lambda e: (e.get("award_date") or "", str(e.get("event_id"))))]
    dates = [x["award_date"] for x in lane if x["award_date"]]
    structure = {
        "structure_id": "",
        "contract_version": EVIDENCE_STRUCTURE_V2,
        "structure_type": "overall_appointment_history_v2",
        "scope": "supplier" if column.get("supplier_id") else "buyer",
        "subjects": {"subject_id": subject_id, "name": column.get("name")},
        "requirement_row_ids": [],
        "input_evidence_ids": _ordered_ids(e.get("event_id") for e in events),
        "input_episode_ids": _ordered_ids(
            e.get("episode_id") for e in (history.get("episodes") or [])),
        "computed_values": {
            "stage_b_content_hash": stage_b_content_hash,
            "event_count": len(lane),
            "text_bearing_event_count": sum(1 for x in lane if x["description"]),
            "overall_appointment_lane": lane,
        },
        "coverage": json.loads(json.dumps(history.get("coverage") or {})),
        "temporal_bounds": {
            "first_recorded_award_date": min(dates) if dates else None,
            "latest_recorded_award_date": max(dates) if dates else None,
            "as_of": as_of,
        },
        "derivation_method": "held_stage_b_overall_event_projection_with_text_lane",
        "derivation_version": "v2",
        "source_state_hash": _hash({
            "stage_b_content_hash": stage_b_content_hash, "subject_id": subject_id,
            "event_ids": _ordered_ids(e.get("event_id") for e in events)}, 64),
        "created_revision": created_revision,
        "retained_meu_ids": sorted(m["meu_id"] for m in event_meus),
        "set_aside": [],
    }
    structure["structure_id"] = _structure_id(structure)
    return validate_evidence_structure_v2(
        structure, event_meus,
        known_evidence_ids={str(e.get("event_id")) for e in events})


def build_reference_entity_network_structure(
    buyer_profile: Mapping[str, Any], reference_entities: list[Mapping[str, Any]],
    frozen_supplier_ids: Iterable[int], *, created_revision: int, as_of: str,
) -> dict[str, Any]:
    """Non-interpretive buyer appointment network over reference entities
    (build plan Phase 1 item 4). Context only: no capability/preference language,
    and the frozen field never appears among its subjects."""
    ref_ids = sorted(r["reference_entity_id"] for r in reference_entities)
    frozen = {int(s) for s in frozen_supplier_ids}
    overlap = {r["identity"]["supplier_id"] for r in reference_entities} & frozen
    if overlap:
        raise ValueError(f"reference network may not contain frozen contenders: {sorted(overlap)}")
    evidence_ids = _ordered_ids(
        eid for r in reference_entities for eid in r.get("evidence_event_ids") or [])
    structure = {
        "structure_id": "",
        "contract_version": EVIDENCE_STRUCTURE_V2,
        "structure_type": "reference_entity_network",
        "scope": "buyer",
        "subjects": {"buyer_id": buyer_profile.get("buyer_id"),
                     "buyer": buyer_profile.get("buyer")},
        "requirement_row_ids": [],
        "input_evidence_ids": evidence_ids,
        "input_episode_ids": [],
        "computed_values": {
            "reference_entity_count": len(reference_entities),
            "reference_entity_ids": ref_ids,
            "appointments_by_reference_entity": {
                r["reference_entity_id"]: {
                    "supplier_id": r["identity"]["supplier_id"],
                    "event_ids": list(r.get("evidence_event_ids") or []),
                    "first_award_date": (r.get("temporal") or {}).get("first_award_date"),
                    "last_award_date": (r.get("temporal") or {}).get("last_award_date"),
                } for r in reference_entities},
        },
        "coverage": {"basis": "held buyer appointment history rows only"},
        "temporal_bounds": {"as_of": as_of},
        "derivation_method": "held_buyer_history_reference_entity_projection",
        "derivation_version": "v2",
        "source_state_hash": _hash({"buyer_id": buyer_profile.get("buyer_id"),
                                    "reference_entity_ids": ref_ids}, 64),
        "created_revision": created_revision,
        "retained_meu_ids": [],
        "set_aside": [],
    }
    structure["structure_id"] = _structure_id(structure)
    return validate_evidence_structure_v2(structure, [])


def build_materiality_inventory(
    meus: list[Mapping[str, Any]], source_coverage: Mapping[str, Any], *,
    subject_id: Any, created_revision: int, as_of: str,
) -> dict[str, Any]:
    """Deterministic materiality inventory + source/coverage linkage (build plan
    Phase 1 item 5): what is held, what bears text, what is dispositioned how —
    counts with named members, never judgements."""
    basis_index: dict[str, list[str]] = {}
    for m in meus:
        for b in m.get("materiality_basis") or []:
            basis_index.setdefault(b, []).append(m["meu_id"])
    structure = {
        "structure_id": "",
        "contract_version": EVIDENCE_STRUCTURE_V2,
        "structure_type": "materiality_inventory",
        "scope": "supplier",
        "subjects": {"subject_id": subject_id},
        "requirement_row_ids": [],
        "input_evidence_ids": _ordered_ids(
            eid for m in meus for eid in m.get("canonical_evidence_ids") or []),
        "input_episode_ids": [],
        "computed_values": {
            "meu_count": len(meus),
            "meu_ids": sorted(m["meu_id"] for m in meus),
            "by_materiality_basis": {k: sorted(v) for k, v in sorted(basis_index.items())},
            "by_integration_state": {
                s: sorted(m["meu_id"] for m in meus if m["integration_state"] == s)
                for s in sorted(INTEGRATION_STATES)},
            "source_coverage": json.loads(json.dumps(dict(source_coverage))),
        },
        "coverage": {"basis": "derived MEU set for this subject"},
        "temporal_bounds": {"as_of": as_of},
        "derivation_method": "meu_materiality_inventory",
        "derivation_version": "v2",
        "source_state_hash": _hash({"subject_id": subject_id,
                                    "meu_ids": sorted(m["meu_id"] for m in meus)}, 64),
        "created_revision": created_revision,
        "retained_meu_ids": sorted(m["meu_id"] for m in meus),
        "set_aside": [],
    }
    structure["structure_id"] = _structure_id(structure)
    return validate_evidence_structure_v2(structure, meus)


# ---------------------------------------------------------------------------
# Fact atomization (compiler design §6 / build-plan staged-formation amendment
# item 1): held prose is split into atomic claim facts BEFORE any thesis
# formation. Deterministic sentence-level v1; claim-level model extraction may
# refine later at the graph layer under its own calibration.
# ---------------------------------------------------------------------------

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z“\"(])")


def atomize_description(event: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Split one event's held description into atomic text facts.

    Each sentence becomes its own accountable item so a trailing qualifier can
    never hide inside a paragraph (the eight-organisations lesson: fact-level
    completeness, not record-level). No description → no facts, never invented.
    """
    text = event.get("description")
    if not text:
        return []
    sentences = [s.strip() for s in _SENTENCE_SPLIT.split(str(text).strip()) if s.strip()]
    facts = []
    for i, sentence in enumerate(sentences):
        facts.append({
            "fact_id": "ATF-" + _hash([event.get("event_id"), i, sentence], 12),
            "kind": "held_text_claim",
            "parent_event_id": event.get("event_id"),
            "sentence_index": i,
            "verbatim_text": _bounded(sentence),
            "provenance_class": "held",
            "source_field": "description",
        })
    return facts


def atomize_event_facts(event: Mapping[str, Any]) -> list[dict[str, Any]]:
    """All held facts for one event: the TITLE (a held fact of what was
    commissioned — live-verification finding: labelling it outside the fact
    lane taught the worker to discount it) plus atomized description sentences."""
    facts = []
    if event.get("title"):
        facts.append({
            "fact_id": "TTF-" + _hash([event.get("event_id"), "title"], 12),
            "kind": "held_title_fact",
            "parent_event_id": event.get("event_id"),
            "sentence_index": None,
            "verbatim_text": _bounded(event.get("title")),
            "provenance_class": "held",
            "source_field": "title",
        })
    return facts + atomize_description(event)

#!/usr/bin/env python3
"""Clean active-board v2 Stage C foundation.

This module creates the first immutable ``active_board_stage_c.v1`` state from a
Stage B v2 snapshot.  It owns schema/lineage validation, the deterministic C0
enrichment request adapter, the typed buyer-frame bootstrap, and the buyer-first
research-task guard.  It does not perform live research, judge suppliers, rank the
field, or make a buyer/Lotus pick.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from active_board_stage_c_intelligence import (
    EVIDENCE_STRUCTURE_VERSION,
    UNDERSTANDING_VERSION,
    UNCERTAINTY_VERSION,
    validate_evidence_structure,
    validate_understandings,
    validate_uncertainties,
)


ARTIFACT_VERSION = "active_board_stage_c.v1"
PROJECTION_VERSION = "buyer_led_investigation_v1"
REQUIRED_STAGE_B_VERSION = "active_board_stage_b.v2"
INVESTIGATOR_HANDOFF_NOTE_VERSION = "stage_c_investigator_handoff_note.v1"
BUYER_FRAME_TYPES = {
    "binding_requirement",
    "observed_pattern",
    "contextual_priority",
    "reasoned_hypothesis",
    "open_question",
}
TERMINAL_STATUSES = {
    "ready_for_stage_d",
    "ready_for_stage_d_assessment",
    "source_blocked",
    "unseeable_field",
    "no_responsible_buyer_judgement",
    "budget_exhausted_provisional",
}
HANDOFF_ACTIONS = {"inspect", "retrieve", "reassess", "defer", "stop"}
HANDOFF_MATERIALITIES = {"material", "orientation"}
HANDOFF_FORBIDDEN_FIELDS = {
    "chain_of_thought", "hidden_reasoning", "private_reasoning", "scratchpad",
    "thoughts", "analysis", "factual_claims", "evidence_claims",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _hash(value: Any, length: int = 20) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _coverage(known: int, total: int) -> dict[str, Any]:
    return {
        "known": int(known),
        "total": int(total),
        "ratio": round(known / total, 3) if total else None,
    }


def _buyer_frame_item(
    item_type: str,
    proposition: str,
    *,
    source_refs: Sequence[str] = (),
    requirement_row_ids: Sequence[str] = (),
    temporal_posture: Mapping[str, Any] | None = None,
    data: Any = None,
    materiality: str = "contextual",
) -> dict[str, Any]:
    if item_type not in BUYER_FRAME_TYPES:
        raise ValueError(f"invalid buyer-frame item type: {item_type}")
    identity = [
        item_type,
        proposition,
        sorted(str(value) for value in source_refs),
        sorted(str(value) for value in requirement_row_ids),
    ]
    return {
        "buyer_frame_id": "BFI-" + _hash(identity, 16),
        "item_type": item_type,
        "proposition": proposition,
        "source_refs": list(dict.fromkeys(str(value) for value in source_refs if value)),
        "requirement_row_ids": list(dict.fromkeys(
            str(value) for value in requirement_row_ids if value
        )),
        "temporal_posture": dict(temporal_posture or {
            "observed_at": None,
            "period": None,
            "interpretation": "not_yet_interpreted",
        }),
        "data": copy.deepcopy(data),
        "materiality": materiality,
    }


def _requirement_frame_items(stage_b: Mapping[str, Any]) -> list[dict[str, Any]]:
    items = []
    for row in stage_b.get("requirement_rows") or []:
        row_id = str(row.get("row_id") or "")
        proposition = str(row.get("text") or "").strip()
        if not row_id or not proposition:
            continue
        mandatory = bool(row.get("mandatory"))
        item_type = "binding_requirement" if mandatory else "contextual_priority"
        items.append(_buyer_frame_item(
            item_type,
            proposition,
            source_refs=row.get("source_refs") or [],
            requirement_row_ids=[row_id],
            data={
                "classification": row.get("classification"),
                "constraint_status": row.get("constraint_status"),
                "mandatory": mandatory,
                "evidence_bar": row.get("evidence_bar"),
                "satisfaction_routes": copy.deepcopy(row.get("satisfaction_routes")),
            },
            materiality="load_bearing" if mandatory else "contextual",
        ))
    return items


def _buyer_observation_items(stage_b: Mapping[str, Any]) -> list[dict[str, Any]]:
    buyer = stage_b.get("buyer_profile") or {}
    overall = buyer.get("appointment_history_overall") or {}
    exact_primary = buyer.get("appointment_history_exact_primary_8") or {}
    exact_additional = buyer.get("appointment_history_exact_additional_8") or {}
    six = buyer.get("appointment_history_six_digit_family") or {}
    opportunity = stage_b.get("opportunity") or {}
    created_at = stage_b.get("created_at")

    def history_data(history: Mapping[str, Any]) -> dict[str, Any]:
        sequence = history.get("sequence") or {}
        eligibility = history.get("episode_eligibility") or {}
        return {
            "event_count": len(history.get("events") or []),
            "eligible_episode_count": sequence.get("eligible_episode_count", 0),
            "dated_eligible_episode_count": eligibility.get("dated_eligible", 0),
            "ambiguous_episode_count": eligibility.get("ambiguous", 0),
            "first_recorded_award_date": sequence.get("first_eligible_award_date"),
            "latest_recorded_award_date": sequence.get("latest_eligible_award_date"),
            "coverage": copy.deepcopy(history.get("coverage") or {}),
            "event_ids": [event.get("event_id") for event in history.get("events") or []],
        }

    specs = [
        (
            "buyer_overall_recorded_appointments",
            f"The held graph contains {len(overall.get('events') or [])} non-duplicate recorded buyer award events overall.",
            overall,
        ),
        (
            "buyer_exact_primary_recorded_appointments",
            f"The held graph contains {len(exact_primary.get('events') or [])} recorded buyer award events with the opportunity primary CPV as an exact membership.",
            exact_primary,
        ),
        (
            "buyer_exact_additional_recorded_appointments",
            f"The held graph contains {len(exact_additional.get('events') or [])} recorded buyer award events with an opportunity additional CPV as an exact membership.",
            exact_additional,
        ),
        (
            "buyer_six_digit_recorded_appointments",
            f"The held graph contains {len(six.get('events') or [])} recorded buyer award events in the opportunity six-digit CPV families, including exact memberships.",
            six,
        ),
    ]
    items = []
    for code, proposition, history in specs:
        data = history_data(history)
        data.update({
            "code": code,
            "primary_cpv": opportunity.get("primary_cpv"),
            "additional_cpvs": opportunity.get("additional_cpvs") or [],
            "interpretation_boundary": (
                "Recorded appointment evidence only; no delivery, preference, retention, "
                "performance or current-capability inference."
            ),
        })
        items.append(_buyer_frame_item(
            "observed_pattern",
            proposition,
            source_refs=[value for value in data["event_ids"] if value],
            temporal_posture={
                "observed_at": created_at,
                "period": [data["first_recorded_award_date"], data["latest_recorded_award_date"]],
                "interpretation": "neutral_recorded_history",
            },
            data=data,
            materiality="contextual",
        ))

    concentration = buyer.get("overall_supplier_concentration") or {}
    if concentration:
        items.append(_buyer_frame_item(
            "observed_pattern",
            "The held buyer history has a recorded supplier-distribution pattern that may inform later buyer research.",
            source_refs=[
                event.get("event_id") for event in overall.get("events") or []
                if event.get("event_id")
            ],
            temporal_posture={
                "observed_at": created_at,
                "period": [
                    (overall.get("sequence") or {}).get("first_eligible_award_date"),
                    (overall.get("sequence") or {}).get("latest_eligible_award_date"),
                ],
                "interpretation": "neutral_recorded_row_distribution",
            },
            data={
                "concentration": copy.deepcopy(concentration),
                "interpretation_boundary": "Recorded-row distribution; not buyer preference or retention.",
            },
        ))
    return items


def _handoff_frame_items(stage_b: Mapping[str, Any]) -> list[dict[str, Any]]:
    handoff = stage_b.get("stage_c_handoff") or {}
    items = []
    for fact in handoff.get("observed_facts") or []:
        statement = str(fact.get("statement") or "").strip()
        if not statement:
            continue
        items.append(_buyer_frame_item(
            "observed_pattern",
            statement,
            source_refs=[fact.get("fact_id")],
            temporal_posture={
                "observed_at": stage_b.get("created_at"),
                "period": None,
                "interpretation": "deterministic_stage_b_observation",
            },
            data=copy.deepcopy(fact),
        ))
    for need in handoff.get("buyer_information_needs") or []:
        question = str(need.get("question") or "").strip()
        if not question:
            continue
        items.append(_buyer_frame_item(
            "open_question",
            question,
            source_refs=need.get("observed_fact_ids") or [],
            data=copy.deepcopy(need),
            materiality="load_bearing" if need.get("need_id") in {
                "full_specification",
                "evaluation_method_weightings_and_procurement_detail",
            } else "contextual",
        ))
    return items


def bootstrap_buyer_frame(stage_b: Mapping[str, Any]) -> dict[str, Any]:
    """Create the typed, evidence-addressable buyer frame before supplier research."""
    items = [
        *_requirement_frame_items(stage_b),
        *_buyer_observation_items(stage_b),
        *_handoff_frame_items(stage_b),
    ]
    unique: dict[str, dict[str, Any]] = {}
    for item in items:
        unique[item["buyer_frame_id"]] = item
    ordered = sorted(unique.values(), key=lambda item: item["buyer_frame_id"])
    counts: dict[str, int] = {item_type: 0 for item_type in sorted(BUYER_FRAME_TYPES)}
    for item in ordered:
        counts[item["item_type"]] += 1
    binding_count = counts["binding_requirement"]
    return {
        "schema": "buyer_frame.v1",
        "revision": 1,
        "items": ordered,
        "counts_by_type": counts,
        "buyer_first": True,
        "supplier_research_allowed": binding_count > 0,
        "supplier_research_gate": {
            "allowed": binding_count > 0,
            "reason": (
                "binding_requirements_available"
                if binding_count > 0
                else "complete_or_atomise_opportunity_requirements_before_supplier_research"
            ),
        },
        "interpretation_status": "deterministic_bootstrap_only",
    }


def build_c0_enrichment_requests(
    stage_b: Mapping[str, Any], buyer_frame: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Describe missing deterministic enrichment without performing external writes."""
    frame_items = buyer_frame.get("items") or []
    requirement_frame_by_row = {
        row_id: item["buyer_frame_id"]
        for item in frame_items
        for row_id in item.get("requirement_row_ids") or []
    }
    open_question_ids = [
        item["buyer_frame_id"] for item in frame_items
        if item.get("item_type") == "open_question"
    ]
    requests = []

    def add(
        request_type: str,
        subject_type: str,
        subject_id: str | int,
        reason: str,
        *,
        buyer_frame_ids: Sequence[str] = (),
        requirement_row_ids: Sequence[str] = (),
        inputs: Mapping[str, Any] | None = None,
    ) -> None:
        payload = [request_type, subject_type, str(subject_id), reason, sorted(requirement_row_ids)]
        requests.append({
            "request_id": "C0R-" + _hash(payload, 16),
            "request_type": request_type,
            "subject_type": subject_type,
            "subject_id": subject_id,
            "reason": reason,
            "buyer_frame_ids": list(dict.fromkeys(buyer_frame_ids)),
            "requirement_row_ids": list(dict.fromkeys(requirement_row_ids)),
            "inputs": copy.deepcopy(dict(inputs or {})),
            "status": "pending",
            "write_policy": "return_observations_and_promotion_proposals_only",
        })

    buyer = stage_b.get("buyer_profile") or {}
    buyer_identity = buyer.get("identity") or {}
    if not buyer_identity.get("website_domain") or not buyer_identity.get("organisation_type"):
        add(
            "buyer_identity_and_official_site",
            "buyer",
            buyer.get("buyer_id") or buyer.get("buyer") or "unknown",
            "Held buyer identity or official-site data is incomplete.",
            buyer_frame_ids=open_question_ids,
            inputs={"buyer": buyer.get("buyer"), "buyer_id": buyer.get("buyer_id")},
        )

    opportunity = stage_b.get("opportunity") or {}
    handoff_needs = {
        str(item.get("need_id")): item
        for item in (stage_b.get("stage_c_handoff") or {}).get("buyer_information_needs") or []
    }
    if opportunity.get("source") == "fts" and any(
        need_id in handoff_needs for need_id in {
            "full_specification", "evaluation_method_weightings_and_procurement_detail",
        }
    ):
        add(
            "opportunity_official_release",
            "opportunity",
            opportunity.get("ocid") or "unknown",
            "Held Stage B notice detail is incomplete; retrieve the authoritative structured FTS release before web research.",
            buyer_frame_ids=open_question_ids,
            inputs={"ocid": opportunity.get("ocid"), "source": opportunity.get("source")},
        )

    direct_record_rows = [
        row for row in stage_b.get("requirement_rows") or []
        if row.get("mandatory") and row.get("evidence_bar") == "direct_record"
    ]
    for supplier in stage_b.get("supplier_columns") or []:
        sid = supplier.get("supplier_id")
        identity = supplier.get("identity") or {}
        readiness = supplier.get("identity_readiness") or {}
        website = readiness.get("cached_website") or {}
        shape = supplier.get("company_shape") or {}
        financials = shape.get("structured_financials") or {}
        if not identity.get("crn"):
            add(
                "supplier_identity_resolution",
                "supplier",
                sid,
                "No held Companies House number anchors the contender.",
                buyer_frame_ids=open_question_ids,
                inputs={"name": supplier.get("name"), **identity},
            )
        if identity.get("crn") and (
            shape.get("accounting_size_band") == "unknown"
            or financials.get("turnover") is None
            or financials.get("average_employee_count") is None
        ):
            add(
                "companies_house_accounts",
                "supplier",
                sid,
                "Held structured company/account data is incomplete.",
                buyer_frame_ids=open_question_ids,
                inputs={"crn": identity.get("crn"), "name": supplier.get("name")},
            )
        if website.get("status") != "identity_confirmed":
            add(
                "supplier_website_identity",
                "supplier",
                sid,
                "No identity-confirmed official website is held.",
                buyer_frame_ids=open_question_ids,
                inputs={"name": supplier.get("name"), **identity},
            )
        for row in direct_record_rows:
            row_id = str(row.get("row_id") or "")
            add(
                "requirement_official_record",
                "supplier",
                sid,
                "A mandatory direct-record requirement needs a current official source.",
                buyer_frame_ids=[requirement_frame_by_row[row_id]] if row_id in requirement_frame_by_row else [],
                requirement_row_ids=[row_id],
                inputs={
                    "supplier_name": supplier.get("name"),
                    "supplier_identity": identity,
                    "requirement_text": row.get("text"),
                    "evidence_bar": row.get("evidence_bar"),
                },
            )
    return sorted(requests, key=lambda item: item["request_id"])


def validate_c0_result(stage_c: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one externally produced C0 result before it can enter board state."""
    requests = {
        item["request_id"]: item
        for item in (stage_c.get("c0_enrichment") or {}).get("requests") or []
    }
    request_id = str(result.get("request_id") or "")
    if request_id not in requests:
        raise ValueError("C0 result request_id does not resolve")
    status = str(result.get("status") or "")
    if status not in {"completed", "not_found", "blocked", "failed"}:
        raise ValueError("invalid C0 result status")
    receipts = result.get("receipts") or []
    if not isinstance(receipts, list) or not receipts:
        raise ValueError("C0 result requires receipts")
    receipt_sources = set()
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            raise ValueError("invalid C0 receipt")
        source_id = receipt.get("source_id")
        source_version = receipt.get("source_version")
        content_hash = receipt.get("content_hash")
        if source_id and source_version not in (None, "") and content_hash:
            receipt_sources.add((str(source_id), str(source_version)))
    observations = result.get("observations") or []
    if not isinstance(observations, list):
        raise ValueError("C0 observations must be a list")
    for observation in observations:
        if not isinstance(observation, Mapping):
            raise ValueError("invalid C0 observation")
        if not observation.get("observation_id") or not observation.get("source_refs"):
            raise ValueError("C0 observation requires identity and source refs")
        subject = observation.get("subject") or {}
        if (
            str(subject.get("subject_type") or "") != str(requests[request_id]["subject_type"])
            or str(subject.get("subject_id") or "") != str(requests[request_id]["subject_id"])
        ):
            raise ValueError("C0 observation subject does not match request")
        observation_sources = set()
        for ref in observation.get("source_refs") or []:
            if not isinstance(ref, Mapping):
                raise ValueError("C0 source refs must be versioned objects")
            if ref.get("source_id") and ref.get("source_version") not in (None, ""):
                observation_sources.add((str(ref["source_id"]), str(ref["source_version"])))
        if not observation_sources or not observation_sources <= receipt_sources:
            raise ValueError("C0 observation source refs do not resolve to receipts")
        if observation.get("board_conclusion") is True:
            raise ValueError("C0 cannot write board conclusions")
    normalized = copy.deepcopy(dict(result))
    normalized["request"] = copy.deepcopy(requests[request_id])
    normalized["graph_write_performed"] = False
    normalized["promotion_status"] = "proposal_only"
    return normalized


def _next_revision(
    stage_c: Mapping[str, Any], *, created_at: str, stage: str
) -> dict[str, Any]:
    if stage_c.get("artifact_version") != ARTIFACT_VERSION:
        raise ValueError(f"expected {ARTIFACT_VERSION}")
    if not stage_c.get("snapshot_id") or not stage_c.get("content_hash"):
        raise ValueError("Stage C revision requires persisted parent identity")
    parent_payload = dict(stage_c)
    supplied_snapshot_id = parent_payload.pop("snapshot_id", None)
    supplied_content_hash = parent_payload.pop("content_hash", None)
    expected_content_hash = _hash(parent_payload, 64)
    expected_snapshot_id = "ACS-" + _hash([
        stage_c.get("board_id"), stage_c.get("revision"), stage_c.get("created_at"),
        expected_content_hash,
    ], 20)
    if supplied_content_hash != expected_content_hash or supplied_snapshot_id != expected_snapshot_id:
        raise ValueError("Stage C parent hash or identity mismatch")
    terminal = stage_c.get("terminal_state") or {}
    if terminal.get("status") in TERMINAL_STATUSES and terminal.get("freeze_receipt"):
        raise ValueError(
            "generic Stage C revision cannot descend from a frozen terminal parent; "
            "a typed Stage D-authorised continuation is required"
        )
    # A Stage-D continuation is deliberately narrower than a normal investigation
    # revision.  Until a scope-aware continuation writer exists, ordinary Stage C
    # writers cannot silently use this child to alter another question, coordinate,
    # route, or resource ceiling.  Re-freezing is allowed because it adds only the
    # normal terminal receipt and does not consume the authorised research scope.
    active_stage_d_continuations = [
        item for item in (stage_c.get("investigation_state") or {}).get("stage_d_continuations") or []
        if item.get("status") == "active"
    ]
    if active_stage_d_continuations and stage not in {
        "frozen_for_stage_d", "frozen_without_responsible_judgement",
    }:
        raise ValueError(
            "generic Stage C revision cannot write an active Stage D continuation; "
            "a scope-aware continuation writer is required"
        )
    revised = copy.deepcopy(dict(stage_c))
    revised.pop("snapshot_id", None)
    revised.pop("content_hash", None)
    revised["parent_stage_c_snapshot_id"] = stage_c["snapshot_id"]
    revised["revision"] = int(stage_c.get("revision") or 0) + 1
    revised["created_at"] = created_at
    revised["stage"] = stage
    revised["status"] = "investigation_pending"
    revised["terminal_state"]["status"] = "investigation_pending"
    revised["terminal_state"]["freeze_receipt"] = None
    # The formal buyer judgement is Stage D-only.  Older calibration artifacts
    # may contain this key, but no new Stage C revision may carry it forward.
    revised["boundary"].pop("buyer_judgement_performed", None)
    revised["boundary"].setdefault("buyer_relative_interpretation_performed", False)
    return revised


def _seal_revision(artifact: dict[str, Any]) -> dict[str, Any]:
    content_hash = _hash(artifact, 64)
    artifact["content_hash"] = content_hash
    artifact["snapshot_id"] = "ACS-" + _hash([
        artifact["board_id"], artifact["revision"], artifact["created_at"], content_hash
    ], 20)
    return artifact


def _stage_c_canonical_ids(stage_c: Mapping[str, Any]) -> set[str]:
    """Return IDs that a handoff note may cite without becoming evidence itself."""
    state = stage_c.get("investigation_state") or {}
    ids = {
        str(item.get(key))
        for collection, key in (
            ("evidence_structures", "structure_id"),
            ("board_understandings", "understanding_id"),
            ("uncertainties", "question_id"),
            ("research_tasks", "task_id"),
        )
        for item in state.get(collection) or []
        if item.get(key)
    }
    ids.update(
        str(item.get("buyer_frame_id"))
        for item in (stage_c.get("buyer_frame") or {}).get("items") or []
        if item.get("buyer_frame_id")
    )
    ids.update(
        str(item.get("row_id"))
        for item in (stage_c.get("field_state") or {}).get("requirement_rows") or []
        if item.get("row_id")
    )
    ids.update(
        f"supplier:{item.get('supplier_id')}"
        for item in (stage_c.get("field_state") or {}).get("suppliers") or []
        if item.get("supplier_id") is not None
    )
    return ids


def _bounded_note_text(value: Any, field: str, maximum: int = 600) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ValueError(f"handoff note {field} must be a concise non-empty string")
    return value.strip()


def validate_investigator_handoff_note(
    stage_c: Mapping[str, Any], note: Mapping[str, Any], *, expected_revision: int | None = None,
    allow_existing: bool = False,
) -> dict[str, Any]:
    """Validate an auditable decision rationale, never model-private reasoning.

    The note may explain an action and point to canonical objects, but cannot carry
    uncited evidence claims or become an understanding/evidence record.
    """
    if not isinstance(note, Mapping):
        raise ValueError("handoff note must be an object")
    forbidden = HANDOFF_FORBIDDEN_FIELDS & {str(key) for key in note}
    if forbidden:
        raise ValueError(f"handoff note contains forbidden field(s): {', '.join(sorted(forbidden))}")
    required = {
        "note_id", "contract_version", "board_id", "stage_c_revision", "turn_id", "scope",
        "decision_action", "rationale", "decisive_object_ids", "alternatives_considered",
        "changed_understanding_ids", "changed_uncertainty_ids", "remaining_uncertainty",
        "recommended_next_inspection", "confidence", "limitations", "materiality",
        "created_revision", "created_at", "supersedes_note_id",
    }
    missing = sorted(required - set(note))
    unknown = sorted(set(note) - required)
    if missing or unknown:
        detail = ([] if not missing else [f"missing {', '.join(missing)}"]) + ([] if not unknown else [f"unsupported {', '.join(unknown)}"])
        raise ValueError("handoff note fields are invalid: " + "; ".join(detail))
    normalized = copy.deepcopy(dict(note))
    if normalized["contract_version"] != INVESTIGATOR_HANDOFF_NOTE_VERSION:
        raise ValueError("unsupported handoff note contract")
    if not isinstance(normalized["note_id"], str) or not normalized["note_id"].startswith("IHN-"):
        raise ValueError("handoff note_id must be a stable IHN identifier")
    if normalized["board_id"] != stage_c.get("board_id"):
        raise ValueError("handoff note board_id does not match Stage C board")
    revision = expected_revision if expected_revision is not None else int(stage_c.get("revision") or 0)
    if allow_existing:
        if (not isinstance(normalized["stage_c_revision"], int) or not isinstance(normalized["created_revision"], int)
                or normalized["stage_c_revision"] != normalized["created_revision"]
                or normalized["created_revision"] > revision):
            raise ValueError("historical handoff note revision identity is invalid")
    elif normalized["stage_c_revision"] != revision or normalized["created_revision"] != revision:
        raise ValueError("handoff note revision identity is invalid")
    canonical_ids = _stage_c_canonical_ids(stage_c)
    if normalized["turn_id"] not in canonical_ids:
        raise ValueError("handoff note turn_id does not resolve")
    scope = normalized["scope"]
    if not isinstance(scope, Mapping) or set(scope) != {
        "supplier_ids", "requirement_row_ids", "understanding_ids", "uncertainty_ids",
    }:
        raise ValueError("handoff note scope is invalid")
    scope_ids = {
        *(f"supplier:{value}" for value in scope["supplier_ids"]),
        *map(str, scope["requirement_row_ids"]),
        *map(str, scope["understanding_ids"]),
        *map(str, scope["uncertainty_ids"]),
    }
    if not scope_ids <= canonical_ids:
        raise ValueError("handoff note scope does not resolve")
    for field in ("decisive_object_ids", "changed_understanding_ids", "changed_uncertainty_ids"):
        values = normalized[field]
        if not isinstance(values, list) or len(values) != len(set(map(str, values))):
            raise ValueError(f"handoff note {field} must be a unique list")
        if not {str(value) for value in values} <= canonical_ids:
            raise ValueError(f"handoff note {field} does not resolve")
        normalized[field] = [str(value) for value in values]
    if normalized["decision_action"] not in HANDOFF_ACTIONS or normalized["materiality"] not in HANDOFF_MATERIALITIES:
        raise ValueError("handoff note action or materiality is invalid")
    for field in ("rationale", "remaining_uncertainty"):
        normalized[field] = _bounded_note_text(normalized[field], field)
    if not isinstance(normalized["limitations"], list) or not normalized["limitations"]:
        raise ValueError("handoff note limitations must be a non-empty list")
    normalized["limitations"] = [_bounded_note_text(value, "limitations", 240) for value in normalized["limitations"]]
    recommendation = normalized["recommended_next_inspection"]
    if not isinstance(recommendation, Mapping) or set(recommendation) != {"canonical_id", "reason"}:
        raise ValueError("handoff note recommended_next_inspection is invalid")
    if recommendation["canonical_id"] is not None and str(recommendation["canonical_id"]) not in canonical_ids:
        raise ValueError("handoff note recommended inspection does not resolve")
    normalized["recommended_next_inspection"] = {
        "canonical_id": None if recommendation["canonical_id"] is None else str(recommendation["canonical_id"]),
        "reason": _bounded_note_text(recommendation["reason"], "recommended inspection reason", 240),
    }
    confidence = normalized["confidence"]
    if not isinstance(confidence, Mapping) or set(confidence) != {"level", "basis_object_ids"}:
        raise ValueError("handoff note confidence is invalid")
    if confidence["level"] not in {"limited", "moderate", "high"}:
        raise ValueError("handoff note confidence level is invalid")
    if not set(map(str, confidence["basis_object_ids"] or [])) <= canonical_ids:
        raise ValueError("handoff note confidence basis does not resolve")
    normalized["confidence"] = {
        "level": confidence["level"], "basis_object_ids": [str(value) for value in confidence["basis_object_ids"]],
    }
    alternatives = normalized["alternatives_considered"]
    if not isinstance(alternatives, list):
        raise ValueError("handoff note alternatives must be a list")
    cleaned_alternatives = []
    for alternative in alternatives:
        if not isinstance(alternative, Mapping) or set(alternative) != {"action", "deferred_reason", "object_ids"}:
            raise ValueError("handoff note alternative is invalid")
        if alternative["action"] not in HANDOFF_ACTIONS or not set(map(str, alternative["object_ids"] or [])) <= canonical_ids:
            raise ValueError("handoff note alternative does not resolve")
        cleaned_alternatives.append({
            "action": alternative["action"],
            "deferred_reason": _bounded_note_text(alternative["deferred_reason"], "alternative deferred reason", 240),
            "object_ids": [str(value) for value in alternative["object_ids"]],
        })
    normalized["alternatives_considered"] = cleaned_alternatives
    existing_notes = {
        str(item.get("note_id"))
        for item in (stage_c.get("investigation_state") or {}).get("investigator_handoff_notes") or []
        if item.get("note_id")
    }
    superseded = normalized["supersedes_note_id"]
    if superseded is not None and str(superseded) not in existing_notes:
        raise ValueError("handoff note supersession does not resolve")
    if normalized["note_id"] in existing_notes and not allow_existing:
        raise ValueError("handoff note_id already exists")
    if not isinstance(normalized["created_at"], str) or not normalized["created_at"]:
        raise ValueError("handoff note created_at is invalid")
    return normalized


def append_investigator_handoff_note(
    stage_c: Mapping[str, Any], note: Mapping[str, Any], *, created_at: str | None = None,
) -> dict[str, Any]:
    """Persist one validated decision-rationale note in a new immutable revision."""
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="investigator_handoff_noted")
    prepared = copy.deepcopy(dict(note))
    prepared["board_id"] = revised["board_id"]
    prepared["stage_c_revision"] = revised["revision"]
    prepared["created_revision"] = revised["revision"]
    prepared["created_at"] = created_at
    normalized = validate_investigator_handoff_note(stage_c, prepared, expected_revision=revised["revision"])
    revised["investigation_state"].setdefault("investigator_handoff_notes", []).append(normalized)
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash([normalized["note_id"], revised["revision"]], 16),
        "event": "investigator_handoff_noted",
        "finding": "Persisted a bounded investigator action rationale with canonical references.",
        "source_refs": sorted(set(normalized["decisive_object_ids"]) | {normalized["turn_id"]}),
        "created_at": created_at,
    })
    return _seal_revision(revised)


def append_c0_result(
    stage_c: Mapping[str, Any], result: Mapping[str, Any], *, created_at: str | None = None
) -> dict[str, Any]:
    """Apply one validated C0 result as a new immutable Stage C revision."""
    normalized = validate_c0_result(stage_c, result)
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="c0_enrichment_result")
    requests = revised["c0_enrichment"]["requests"]
    for request in requests:
        if request["request_id"] == normalized["request_id"]:
            request["status"] = normalized["status"]
            request["completed_in_revision"] = revised["revision"]
            break
    revised["c0_enrichment"]["results"].append(normalized)
    revised["c0_enrichment"]["execution_status"] = "partially_executed"
    revised["c0_enrichment"]["promotion_proposals"].extend(
        copy.deepcopy(normalized.get("promotion_proposals") or [])
    )
    revised["investigation_state"]["receipts"].extend(
        copy.deepcopy(normalized.get("receipts") or [])
    )
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash([normalized["request_id"], revised["revision"]], 16),
        "event": "c0_enrichment_result_committed",
        "finding": f"C0 request {normalized['request_id']} completed as {normalized['status']}.",
        "source_refs": [normalized["request_id"]],
        "created_at": created_at,
    })
    return _seal_revision(revised)


def append_c0_results(
    stage_c: Mapping[str, Any], results: Sequence[Mapping[str, Any]], *,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Commit a governed C0 batch in one immutable revision.

    The whole batch validates before the parent is copied, so one malformed result
    cannot leave a partially advanced in-memory board.
    """
    if not results:
        raise ValueError("C0 result batch cannot be empty")
    normalized = [validate_c0_result(stage_c, result) for result in results]
    request_ids = [item["request_id"] for item in normalized]
    if len(set(request_ids)) != len(request_ids):
        raise ValueError("C0 result batch contains duplicate request IDs")
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="c0_enrichment_batch")
    by_id = {item["request_id"]: item for item in normalized}
    for request in revised["c0_enrichment"]["requests"]:
        result = by_id.get(request["request_id"])
        if result:
            request["status"] = result["status"]
            request["completed_in_revision"] = revised["revision"]
    revised["c0_enrichment"]["results"].extend(normalized)
    revised["c0_enrichment"]["promotion_proposals"].extend(
        proposal for item in normalized for proposal in copy.deepcopy(
            item.get("promotion_proposals") or []
        )
    )
    revised["investigation_state"]["receipts"].extend(
        receipt for item in normalized for receipt in copy.deepcopy(item.get("receipts") or [])
    )
    remaining = sum(
        item.get("status") == "pending"
        for item in revised["c0_enrichment"]["requests"]
    )
    revised["c0_enrichment"]["execution_status"] = (
        "executed" if remaining == 0 else "partially_executed"
    )
    revised["boundary"]["live_research_performed"] = True
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash([request_ids, revised["revision"]], 16),
        "event": "c0_enrichment_batch_committed",
        "finding": f"Committed {len(normalized)} governed C0 results; {remaining} requests remain pending.",
        "source_refs": request_ids,
        "created_at": created_at,
    })
    return _seal_revision(revised)


def append_c0_request(
    stage_c: Mapping[str, Any], request: Mapping[str, Any], *,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Add a newly supported enrichment request without rewriting an old snapshot."""
    normalized = copy.deepcopy(dict(request))
    required = {"request_id", "request_type", "subject_type", "subject_id", "reason"}
    if not required <= set(normalized):
        raise ValueError("C0 request is missing required fields")
    existing = {
        str(item.get("request_id"))
        for item in (stage_c.get("c0_enrichment") or {}).get("requests") or []
    }
    if str(normalized["request_id"]) in existing:
        raise ValueError("C0 request_id already exists")
    normalized.setdefault("buyer_frame_ids", [])
    normalized.setdefault("requirement_row_ids", [])
    normalized.setdefault("inputs", {})
    normalized["status"] = "pending"
    normalized["write_policy"] = "return_observations_and_promotion_proposals_only"
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="c0_enrichment_request_added")
    revised["c0_enrichment"]["requests"].append(normalized)
    revised["c0_enrichment"]["requests"].sort(key=lambda item: item["request_id"])
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash([normalized["request_id"], revised["revision"]], 16),
        "event": "c0_enrichment_request_added",
        "finding": normalized["reason"],
        "source_refs": normalized["buyer_frame_ids"],
        "created_at": created_at,
    })
    return _seal_revision(revised)


def append_buyer_research(
    stage_c: Mapping[str, Any], research: Mapping[str, Any],
    interpretation: Mapping[str, Any], *, created_at: str | None = None,
) -> dict[str, Any]:
    """Commit grounded buyer-document evidence and its cited interpretation."""
    if interpretation.get("status") != "completed":
        raise ValueError("buyer research interpretation did not complete")
    evidence = list(research.get("web_evidence") or [])
    evidence_ids = {str(item.get("evidence_id")) for item in evidence if item.get("evidence_id")}
    items = copy.deepcopy(list(interpretation.get("items") or []))
    existing_ids = {
        str(item.get("buyer_frame_id"))
        for item in (stage_c.get("buyer_frame") or {}).get("items") or []
    }
    for item in items:
        if item.get("item_type") not in BUYER_FRAME_TYPES - {"binding_requirement", "observed_pattern"}:
            raise ValueError("buyer research contains unsupported frame type")
        if not item.get("buyer_frame_id") or item["buyer_frame_id"] in existing_ids:
            raise ValueError("buyer research frame identity is missing or duplicate")
        if not set(str(value) for value in item.get("source_refs") or []) <= evidence_ids:
            raise ValueError("buyer research frame refs do not resolve to admitted evidence")
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="buyer_research_interpreted")
    revised["buyer_frame"].setdefault("research_evidence", []).extend(copy.deepcopy(evidence))
    revised["buyer_frame"]["items"].extend(items)
    revised["buyer_frame"]["items"].sort(key=lambda item: item["buyer_frame_id"])
    counts = {item_type: 0 for item_type in sorted(BUYER_FRAME_TYPES)}
    for item in revised["buyer_frame"]["items"]:
        counts[item["item_type"]] += 1
    revised["buyer_frame"]["counts_by_type"] = counts
    revised["buyer_frame"]["revision"] = int(revised["buyer_frame"].get("revision") or 0) + 1
    revised["buyer_frame"]["interpretation_status"] = "buyer_documents_interpreted"
    revised["buyer_frame"]["research_receipt"] = {
        "identity": copy.deepcopy(research.get("identity") or {}),
        "research": copy.deepcopy(research.get("research") or {}),
        "evidence_ids": sorted(evidence_ids),
        "model": interpretation.get("model"),
        "rejected_item_count": len(interpretation.get("rejected_items") or []),
        "research_gaps": copy.deepcopy(interpretation.get("research_gaps") or []),
    }
    revised["boundary"]["live_research_performed"] = True
    revised["boundary"]["buyer_relative_interpretation_performed"] = True
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash(["buyer_research", revised["revision"]], 16),
        "event": "buyer_document_research_interpreted",
        "finding": f"Added {len(items)} cited buyer-frame interpretations from {len(evidence)} evidence items.",
        "source_refs": sorted(evidence_ids),
        "created_at": created_at,
    })
    return _seal_revision(revised)


def append_official_buyer_evidence(
    stage_c: Mapping[str, Any], evidence: Sequence[Mapping[str, Any]],
    frame_items: Sequence[Mapping[str, Any]], *, created_at: str | None = None,
) -> dict[str, Any]:
    """Commit authoritative notice observations without an LLM judgement step."""
    evidence = copy.deepcopy(list(evidence))
    items = copy.deepcopy(list(frame_items))
    evidence_ids = {str(item.get("evidence_id")) for item in evidence if item.get("evidence_id")}
    existing_ids = {
        str(item.get("buyer_frame_id"))
        for item in (stage_c.get("buyer_frame") or {}).get("items") or []
    }
    for item in items:
        if item.get("item_type") != "observed_pattern":
            raise ValueError("official evidence can append observed patterns only")
        if item.get("buyer_frame_id") in existing_ids:
            raise ValueError("official buyer-frame identity is duplicate")
        if not set(str(value) for value in item.get("source_refs") or []) <= evidence_ids:
            raise ValueError("official buyer-frame refs do not resolve")
        if (item.get("data") or {}).get("origin") != "official_release_projection":
            raise ValueError("official buyer-frame item has wrong origin")
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="official_buyer_evidence_admitted")
    revised["buyer_frame"].setdefault("research_evidence", []).extend(evidence)
    revised["buyer_frame"]["items"].extend(items)
    revised["buyer_frame"]["items"].sort(key=lambda item: item["buyer_frame_id"])
    counts = {item_type: 0 for item_type in sorted(BUYER_FRAME_TYPES)}
    for item in revised["buyer_frame"]["items"]:
        counts[item["item_type"]] += 1
    revised["buyer_frame"]["counts_by_type"] = counts
    revised["buyer_frame"]["revision"] = int(revised["buyer_frame"].get("revision") or 0) + 1
    revised["buyer_frame"]["interpretation_status"] = "official_notice_observations_added_interpretation_pending"
    revised["boundary"]["live_research_performed"] = True
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash(["official_buyer_evidence", revised["revision"]], 16),
        "event": "official_buyer_evidence_admitted",
        "finding": f"Added {len(items)} authoritative current-tender observations without model interpretation.",
        "source_refs": sorted(evidence_ids), "created_at": created_at,
    })
    return _seal_revision(revised)


def append_reusable_supplier_evidence(
    stage_c: Mapping[str, Any], supplier_id: int,
    observations: Sequence[Mapping[str, Any]], *, created_at: str | None = None,
) -> dict[str, Any]:
    """Project reusable graph observations into one frozen supplier column."""
    frozen_ids = set((stage_c.get("frozen_field") or {}).get("supplier_ids") or [])
    if int(supplier_id) not in frozen_ids:
        raise ValueError("supplier evidence leaves the frozen field")
    normalized = copy.deepcopy(list(observations))
    observation_ids = []
    for item in normalized:
        observation_id = str(item.get("observation_id") or "")
        if not observation_id or not item.get("source_ref") or not item.get("observed_at"):
            raise ValueError("reusable supplier evidence lacks provenance or time")
        if item.get("predicate") in {
            "buyer_preference", "edge", "fit", "viability", "ranking", "winner",
        }:
            raise ValueError("board judgement is not reusable supplier evidence")
        observation_ids.append(observation_id)
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="reusable_supplier_evidence_projected")
    supplier = next(
        item for item in revised["field_state"]["suppliers"]
        if int(item["supplier_id"]) == int(supplier_id)
    )
    prior_index_ids = set(
        str(value)
        for value in (supplier.get("reusable_evidence_index") or {}).get("observation_ids") or []
    )
    # The graph can be rich; the initial board column must stay compact. Specific
    # observations are pulled into requirement cells by later buyer-led tasks.
    supplier.pop("reusable_evidence", None)
    by_predicate: dict[str, int] = {}
    by_temporal_posture: dict[str, int] = {}
    by_source_strength: dict[str, int] = {}
    for item in normalized:
        for bucket, value in (
            (by_predicate, str(item.get("predicate") or "unknown")),
            (by_temporal_posture, str(item.get("temporal_posture") or "undated")),
            (by_source_strength, str(item.get("source_strength") or "unknown")),
        ):
            bucket[value] = bucket.get(value, 0) + 1
    supplier["reusable_evidence_index"] = {
        "available_count": len(normalized),
        "counts_by_predicate": by_predicate,
        "counts_by_temporal_posture": by_temporal_posture,
        "counts_by_source_strength": by_source_strength,
        "observation_set_hash": _hash(sorted(observation_ids), 32),
        "graph_query": {"entity_type": "supplier", "entity_id": str(supplier_id)},
        "projection_status": "indexed_not_yet_interpreted",
    }
    graph_only_ids = prior_index_ids | set(observation_ids)
    supplier["current_evidence_refs"] = [
        value for value in supplier.get("current_evidence_refs", [])
        if str(value) not in graph_only_ids
    ]
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash(["reusable_supplier_evidence", supplier_id, observation_ids, revised["revision"]], 16),
        "event": "reusable_supplier_evidence_projected",
        "finding": f"Indexed {len(normalized)} reusable graph observations for supplier {supplier_id}; specific facts remain graph-side until selected by a buyer-led task.",
        "source_refs": observation_ids, "created_at": created_at,
    })
    return _seal_revision(revised)


def append_task_selected_reusable_evidence(
    stage_c: Mapping[str, Any], retrieval: Mapping[str, Any], *,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Project bounded graph evidence without changing requirement-cell meaning.

    The retrieval module resolves source and supplier identity while reading the
    graph.  This immutable projection rechecks all board coordinates and preserves
    the existing cell status (normally ``unknown``) for later interpretation.
    """
    if retrieval.get("contract_version") != "stage_c_task_selected_reusable_evidence.v1":
        raise ValueError("unsupported task-selected reusable evidence contract")
    task = validate_research_task(stage_c, retrieval.get("task") or {})
    mappings = copy.deepcopy(list(retrieval.get("mappings") or []))
    if not mappings:
        raise ValueError("task-selected reusable evidence requires mappings")
    targets = {
        (int(cell["supplier_id"]), str(cell["row_id"]))
        for cell in (task.get("allowed_write_targets") or {}).get("requirement_cells") or []
    }
    seen = set()
    for mapping in mappings:
        try:
            coordinate = (int(mapping.get("supplier_id")), str(mapping.get("row_id") or ""))
        except (TypeError, ValueError):
            raise ValueError("retrieval mapping coordinate does not resolve") from None
        if coordinate not in targets or coordinate in seen:
            raise ValueError("retrieval mapping leaves frozen task targets")
        seen.add(coordinate)
        if not set(str(value) for value in mapping.get("buyer_frame_ids") or []) <= set(task["buyer_frame_ids"]):
            raise ValueError("retrieval mapping buyer-frame driver does not resolve")
        if mapping.get("disposition") not in {"relevant", "possibly_relevant"}:
            raise ValueError("retrieval mapping disposition is invalid")
        observations = mapping.get("observations") or []
        if not observations or len(observations) > 3:
            raise ValueError("retrieval mapping observation count is invalid")
        for observation in observations:
            required = {
                "observation_id", "source_ref", "source_receipt", "source_strength",
                "observed_at", "temporal_posture", "predicate", "excerpt",
            }
            if not required <= set(observation):
                raise ValueError("retrieval observation lacks source/time provenance")
            ref = observation["source_ref"] or {}
            receipt = observation["source_receipt"] or {}
            if any(not ref.get(key) for key in ("source_id", "source_version", "chunk_id")):
                raise ValueError("retrieval observation source ref is incomplete")
            if any(not receipt.get(key) for key in ("source_id", "source_version", "chunk_id", "content_hash")):
                raise ValueError("retrieval observation source receipt is incomplete")
            if any(str(ref.get(key)) != str(receipt.get(key)) for key in ("source_id", "source_version", "chunk_id")):
                raise ValueError("retrieval observation source receipt disagrees with ref")
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="task_selected_reusable_evidence_projected")
    rows = {str(row.get("row_id")): row for row in revised["field_state"]["requirement_rows"]}
    for mapping in mappings:
        cell = rows[str(mapping["row_id"])]["cells"][str(mapping["supplier_id"])]
        if cell.get("reusable_graph_retrieval"):
            raise ValueError("requirement cell already has a reusable graph retrieval")
        prior_status = cell.get("status")
        cell["reusable_graph_retrieval"] = {
            "task_id": task["task_id"],
            "buyer_frame_ids": mapping["buyer_frame_ids"],
            "disposition": mapping["disposition"],
            "selection_basis": mapping.get("selection_basis"),
            "projection_status": "selected_pending_interpretation",
            "observations": mapping["observations"],
        }
        cell["status"] = prior_status
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash([task["task_id"], "task_selected_reusable", revised["revision"]], 16),
        "event": "task_selected_reusable_evidence_projected",
        "finding": f"Projected {sum(len(item['observations']) for item in mappings)} supplier-primary observations to {len(mappings)} frozen requirement cells pending interpretation.",
        "source_refs": [
            observation["observation_id"]
            for mapping in mappings for observation in mapping["observations"]
        ],
        "created_at": created_at,
    })
    return _seal_revision(revised)


def validate_research_task(stage_c: Mapping[str, Any], task: Mapping[str, Any]) -> dict[str, Any]:
    """Enforce that every supplier/field task is driven by the buyer frame."""
    frame_ids = {
        item["buyer_frame_id"]
        for item in (stage_c.get("buyer_frame") or {}).get("items") or []
    }
    row_ids = set((stage_c.get("frozen_field") or {}).get("requirement_row_ids") or [])
    supplier_ids = set((stage_c.get("frozen_field") or {}).get("supplier_ids") or [])
    hypothesis_ids = {
        str(item.get("hypothesis_id"))
        for item in (stage_c.get("investigation_state") or {}).get("hypotheses") or []
        if item.get("hypothesis_id")
    }
    edge_ids = {
        str(item.get("edge_id"))
        for item in (stage_c.get("investigation_state") or {}).get("candidate_edges") or []
        if item.get("edge_id")
    }
    uncertainty_id = task.get("uncertainty_id")
    if uncertainty_id is not None:
        uncertainty_ids = {
            str(item.get("question_id"))
            for item in (stage_c.get("investigation_state") or {}).get("uncertainties") or []
            if item.get("question_id")
        }
        if not isinstance(uncertainty_id, str) or not uncertainty_id or uncertainty_id not in uncertainty_ids:
            raise ValueError("research task uncertainty_id does not resolve")
    if task.get("uncertainty_ids") is not None:
        raise ValueError("research task must reference exactly one uncertainty_id, not uncertainty_ids")
    task_frame_ids = [str(value) for value in task.get("buyer_frame_ids") or []]
    if not task_frame_ids or not set(task_frame_ids) <= frame_ids:
        raise ValueError("research task requires resolving buyer_frame_ids")
    task_row_ids = [str(value) for value in task.get("requirement_row_ids") or []]
    task_hypothesis_ids = [str(value) for value in task.get("hypothesis_ids") or []]
    task_edge_ids = [str(value) for value in task.get("edge_ids") or []]
    if not (task_row_ids or task_hypothesis_ids or task_edge_ids or uncertainty_id):
        raise ValueError("research task requires a requirement, hypothesis, edge, or uncertainty driver")
    if not set(task_row_ids) <= row_ids:
        raise ValueError("research task requirement_row_ids do not resolve")
    if not set(task_hypothesis_ids) <= hypothesis_ids:
        raise ValueError("research task hypothesis_ids do not resolve")
    if not set(task_edge_ids) <= edge_ids:
        raise ValueError("research task edge_ids do not resolve")
    task_supplier_ids = [int(value) for value in task.get("supplier_ids") or []]
    if task_supplier_ids and not set(task_supplier_ids) <= supplier_ids:
        raise ValueError("research task supplier_ids leave the frozen field")
    if not str(task.get("question") or "").strip():
        raise ValueError("research task requires a question")
    if not str(task.get("expected_decision_effect") or "").strip():
        raise ValueError("research task requires expected_decision_effect")
    if not str(task.get("proof_test") or "").strip():
        raise ValueError("research task requires a proof_test")
    write_targets = task.get("allowed_write_targets")
    if not isinstance(write_targets, Mapping) or not write_targets:
        raise ValueError("research task requires allowed_write_targets")
    allowed_target_keys = {
        "requirement_cells", "buyer_frame_item_ids", "hypothesis_ids", "edge_ids",
    }
    if not set(write_targets) <= allowed_target_keys:
        raise ValueError("research task contains unsupported write targets")
    target_count = sum(len(write_targets.get(key) or []) for key in allowed_target_keys)
    if target_count == 0:
        raise ValueError("research task requires at least one concrete write target")
    for cell in write_targets.get("requirement_cells") or []:
        if not isinstance(cell, Mapping):
            raise ValueError("invalid requirement-cell write target")
        if str(cell.get("row_id") or "") not in row_ids:
            raise ValueError("write target row_id does not resolve")
        try:
            target_supplier_id = int(cell.get("supplier_id"))
        except (TypeError, ValueError):
            raise ValueError("write target supplier_id does not resolve") from None
        if target_supplier_id not in supplier_ids:
            raise ValueError("write target supplier_id leaves the frozen field")
        if task_supplier_ids and target_supplier_id not in task_supplier_ids:
            raise ValueError("write target supplier_id leaves the task scope")
        if str(cell.get("row_id")) not in set(task_row_ids):
            raise ValueError("write target row_id is not a task driver")
    target_frame_ids = set(str(value) for value in write_targets.get("buyer_frame_item_ids") or [])
    if not target_frame_ids <= frame_ids:
        raise ValueError("buyer-frame write target does not resolve")
    if not target_frame_ids <= set(task_frame_ids):
        raise ValueError("buyer-frame write target is not a task driver")
    target_hypothesis_ids = set(str(value) for value in write_targets.get("hypothesis_ids") or [])
    if not target_hypothesis_ids <= hypothesis_ids:
        raise ValueError("hypothesis write target does not resolve")
    if not target_hypothesis_ids <= set(task_hypothesis_ids):
        raise ValueError("hypothesis write target is not a task driver")
    target_edge_ids = set(str(value) for value in write_targets.get("edge_ids") or [])
    if not target_edge_ids <= edge_ids:
        raise ValueError("edge write target does not resolve")
    if not target_edge_ids <= set(task_edge_ids):
        raise ValueError("edge write target is not a task driver")
    normalized = copy.deepcopy(dict(task))
    normalized.setdefault("task_id", "CRT-" + _hash(normalized, 16))
    normalized["guard_status"] = "buyer_frame_and_driver_refs_validated"
    return normalized


def append_intelligence_state(
    stage_c: Mapping[str, Any], evidence_structures: Sequence[Mapping[str, Any]],
    understandings: Sequence[Mapping[str, Any]], uncertainties: Sequence[Mapping[str, Any]],
    research_tasks: Sequence[Mapping[str, Any]] = (), *, created_at: str | None = None,
) -> dict[str, Any]:
    """Append deterministic evidence structures and bounded Stage C reasoning.

    All pieces are admitted atomically: a task can only point to an uncertainty
    created in the same revision once that uncertainty has passed schema and
    lineage validation.  This path never updates requirement-cell status.
    """
    if not evidence_structures or not understandings or not uncertainties:
        raise ValueError("intelligence-state commit requires structures, understandings and uncertainties")
    next_revision = int(stage_c.get("revision") or 0) + 1
    existing_structures = {
        str(item.get("structure_id"))
        for item in (stage_c.get("investigation_state") or {}).get("evidence_structures") or []
        if item.get("structure_id")
    }
    existing_understandings = {
        str(item.get("understanding_id")): item
        for item in (stage_c.get("investigation_state") or {}).get("board_understandings") or []
        if item.get("understanding_id")
    }
    known_evidence_ids = set()
    for result in (stage_c.get("c0_enrichment") or {}).get("results") or []:
        for observation in result.get("observations") or []:
            if observation.get("observation_id"):
                known_evidence_ids.add(str(observation["observation_id"]))
    for row in (stage_c.get("field_state") or {}).get("requirement_rows") or []:
        for cell in (row.get("cells") or {}).values():
            for observation in ((cell.get("reusable_graph_retrieval") or {}).get("observations") or []):
                if observation.get("observation_id"):
                    known_evidence_ids.add(str(observation["observation_id"]))
    for supplier in (stage_c.get("field_state") or {}).get("suppliers") or []:
        known_evidence_ids.update(str(value) for value in supplier.get("historical_basis_refs") or [])
    normalized_structures = []
    for structure in evidence_structures:
        if (structure.get("structure_type") == "cpv_appointment_history" and
                (structure.get("computed_values") or {}).get("stage_b_content_hash") != stage_c.get("stage_b_content_hash")):
            raise ValueError("appointment structure does not resolve to the Stage B parent")
        # Stage-B award event/episode IDs are validated by the deterministic builder
        # against the exact persisted Stage-B parent; they are not duplicated into the
        # Stage-C observation store. Other structures must resolve to held Stage-C evidence.
        item = validate_evidence_structure(
            structure,
            known_evidence_ids=None if structure.get("structure_type") == "cpv_appointment_history"
            else known_evidence_ids,
        )
        if item["created_revision"] != next_revision or item["structure_id"] in existing_structures:
            raise ValueError("evidence structure revision or identity is invalid")
        normalized_structures.append(item)
    structure_ids = {item["structure_id"] for item in normalized_structures}
    if len(structure_ids) != len(normalized_structures):
        raise ValueError("evidence structure IDs must be unique")
    requirement_rows = {
        str(item.get("row_id")): item
        for item in (stage_c.get("field_state") or {}).get("requirement_rows") or []
        if item.get("row_id")
    }
    normalized_understandings = validate_understandings(
        understandings,
        known_evidence_ids=known_evidence_ids,
        known_structure_ids=existing_structures | structure_ids,
        existing_understandings=existing_understandings,
        requirement_rows=requirement_rows,
    )
    if any(item["created_revision"] != next_revision for item in normalized_understandings):
        raise ValueError("understanding created_revision is invalid")
    understanding_ids = {item["understanding_id"] for item in normalized_understandings}
    if understanding_ids & set(existing_understandings):
        raise ValueError("understanding ID already exists")
    normalized_uncertainties = validate_uncertainties(
        uncertainties, known_understanding_ids=set(existing_understandings) | understanding_ids,
    )
    if any(item["created_revision"] != next_revision for item in normalized_uncertainties):
        raise ValueError("uncertainty created_revision is invalid")
    uncertainty_ids = {item["question_id"] for item in normalized_uncertainties}
    existing_uncertainty_ids = {
        str(item.get("question_id"))
        for item in (stage_c.get("investigation_state") or {}).get("uncertainties") or []
        if item.get("question_id")
    }
    if uncertainty_ids & existing_uncertainty_ids:
        raise ValueError("uncertainty ID already exists")
    candidate = copy.deepcopy(dict(stage_c))
    candidate.setdefault("investigation_state", {}).setdefault("uncertainties", []).extend(normalized_uncertainties)
    normalized_tasks = [validate_research_task(candidate, item) for item in research_tasks]
    if research_tasks and any(item.get("uncertainty_id") is None for item in normalized_tasks):
        raise ValueError("intelligence-state task must reference exactly one uncertainty")
    task_ids = [item["task_id"] for item in normalized_tasks]
    if len(set(task_ids)) != len(task_ids):
        raise ValueError("research task IDs must be unique")
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="intelligence_state_committed")
    state = revised["investigation_state"]
    state.setdefault("evidence_structures", []).extend(normalized_structures)
    state.setdefault("board_understandings", []).extend(normalized_understandings)
    state.setdefault("uncertainties", []).extend(normalized_uncertainties)
    for task in normalized_tasks:
        task["status"] = "queued"
        task["created_in_revision"] = revised["revision"]
    state["research_tasks"].extend(normalized_tasks)
    receipt = {
        "receipt_id": "SIR-" + _hash([revised["revision"], sorted(structure_ids), sorted(understanding_ids), sorted(uncertainty_ids), sorted(task_ids)], 16),
        "contract_version": "stage_c_intelligence_state_commit.v1",
        "structure_ids": sorted(structure_ids),
        "understanding_ids": sorted(understanding_ids),
        "uncertainty_ids": sorted(uncertainty_ids),
        "task_ids": sorted(task_ids),
        "model_calls": 0,
        "created_at": created_at,
    }
    state["receipts"].append(receipt)
    revised["boundary"]["buyer_relative_interpretation_performed"] = True
    state["trail"].append({
        "trail_id": "CTL-" + _hash([receipt["receipt_id"], revised["revision"]], 16),
        "event": "intelligence_state_committed",
        "finding": "Committed deterministic evidence structures, one or more bounded understandings, material uncertainties and linked tasks.",
        "source_refs": sorted(structure_ids | understanding_ids | uncertainty_ids | set(task_ids)),
        "created_at": created_at,
    })
    return _seal_revision(revised)


def append_research_task(
    stage_c: Mapping[str, Any], task: Mapping[str, Any], *, created_at: str | None = None
) -> dict[str, Any]:
    """Queue one guarded buyer-led task as a new immutable Stage C revision."""
    normalized = validate_research_task(stage_c, task)
    existing_ids = {
        str(item.get("task_id"))
        for item in (stage_c.get("investigation_state") or {}).get("research_tasks") or []
        if item.get("task_id")
    }
    if normalized["task_id"] in existing_ids:
        raise ValueError("research task_id already exists")
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="buyer_led_task_queued")
    normalized["status"] = "queued"
    normalized["created_in_revision"] = revised["revision"]
    revised["investigation_state"]["research_tasks"].append(normalized)
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash([normalized["task_id"], revised["revision"]], 16),
        "event": "buyer_led_research_task_queued",
        "finding": normalized["question"],
        "source_refs": normalized["buyer_frame_ids"],
        "created_at": created_at,
    })
    return _seal_revision(revised)


def run_stage_c0(
    stage_b: Mapping[str, Any], *, created_at: str | None = None
) -> dict[str, Any]:
    """Create the initial clean Stage C state without executing live research."""
    if stage_b.get("artifact_version") != REQUIRED_STAGE_B_VERSION:
        raise ValueError(f"Stage C requires {REQUIRED_STAGE_B_VERSION}")
    lineage = stage_b.get("stage_a_lineage") or {}
    supplier_ids = [int(value) for value in lineage.get("shortlist_supplier_ids") or []]
    actual_supplier_ids = [
        int(item["supplier_id"]) for item in stage_b.get("supplier_columns") or []
    ]
    if not supplier_ids or supplier_ids != actual_supplier_ids:
        raise ValueError("Stage C requires exact Stage B frozen supplier ordering")
    if len(set(supplier_ids)) != len(supplier_ids):
        raise ValueError("Stage C frozen field contains duplicate suppliers")
    requirement_row_ids = [
        str(row.get("row_id")) for row in stage_b.get("requirement_rows") or []
        if row.get("row_id")
    ]
    if len(set(requirement_row_ids)) != len(requirement_row_ids):
        raise ValueError("Stage C requires unique Stage B requirement row IDs")
    if not stage_b.get("snapshot_id") or not stage_b.get("content_hash"):
        raise ValueError("Stage C requires persisted Stage B snapshot identity")

    created_at = created_at or _now()
    buyer_frame = bootstrap_buyer_frame(stage_b)
    requests = build_c0_enrichment_requests(stage_b, buyer_frame)
    field_state_suppliers = []
    for supplier in stage_b.get("supplier_columns") or []:
        field_state_suppliers.append({
            "supplier_id": int(supplier["supplier_id"]),
            "name": supplier.get("name"),
            "identity": copy.deepcopy(supplier.get("identity") or {}),
            "identity_readiness": copy.deepcopy(supplier.get("identity_readiness") or {}),
            "capability_state": "unassessed",
            "viability_state": "unassessed",
            "historical_basis_refs": [
                event.get("event_id")
                for event in (supplier.get("appointment_history_exact_primary_8") or {}).get("events") or []
                if event.get("event_id")
            ],
            "current_evidence_refs": [],
            "temporal_posture": "not_yet_interpreted",
            "relationship_view_status": "not_yet_interpreted",
            "strengths": [],
            "risks": [],
            "blockers": [],
            "unknowns": requirement_row_ids.copy(),
        })

    artifact: dict[str, Any] = {
        "artifact_version": ARTIFACT_VERSION,
        "projection_version": PROJECTION_VERSION,
        "board_id": stage_b.get("board_id"),
        "stage_b_snapshot_id": stage_b.get("snapshot_id"),
        "stage_b_content_hash": stage_b.get("content_hash"),
        "field_fingerprint": lineage.get("field_fingerprint"),
        "parent_stage_c_snapshot_id": None,
        "revision": 1,
        "created_at": created_at,
        "stage": "c0_buyer_frame_bootstrap",
        "status": "investigation_pending",
        "frozen_field": {
            "supplier_ids": supplier_ids,
            "requirement_row_ids": requirement_row_ids,
            "field_changes_performed": False,
            "reference_context_suppliers": [],
        },
        "opportunity": copy.deepcopy(stage_b.get("opportunity") or {}),
        "buyer_frame": buyer_frame,
        "c0_enrichment": {
            "schema": "stage_c_c0_enrichment.v1",
            "execution_status": "requests_built_not_executed",
            "requests": requests,
            "results": [],
            "graph_writes_performed": False,
            "promotion_proposals": [],
        },
        "field_state": {
            "requirement_rows": copy.deepcopy(stage_b.get("requirement_rows") or []),
            "suppliers": field_state_suppliers,
            "comparative_coverage": {
                "website": copy.deepcopy(
                    ((stage_b.get("coverage_diagnostics") or {}).get("identity_source_coverage") or {}).get(
                        "identity_confirmed_cached_website"
                    ) or _coverage(0, len(supplier_ids))
                ),
                "website_comparison_status": "coverage_degraded" if (
                    (((stage_b.get("coverage_diagnostics") or {}).get("identity_source_coverage") or {}).get(
                        "identity_confirmed_cached_website"
                    ) or {}).get("ratio") or 0.0
                ) < 0.60 else "coverage_available",
                "edge_specific_coverage": {},
            },
        },
        "investigation_state": {
            "hypotheses": [],
            "candidate_edges": [],
            "evidence_structures": [],
            "board_understandings": [],
            "uncertainties": [],
            "research_tasks": [],
            "investigator_handoff_notes": [],
            "receipts": [],
            "budgets": {"planned": None, "used": None, "status": "not_started"},
            "trail": [{
                "trail_id": "CTL-" + _hash([stage_b.get("snapshot_id"), "bootstrap"], 16),
                "event": "stage_c_bootstrap",
                "finding": "Typed buyer frame and C0 enrichment requests created from Stage B v2.",
                "source_refs": [stage_b.get("snapshot_id")],
                "created_at": created_at,
            }],
        },
        "terminal_state": {
            "status": "investigation_pending",
            "material_unresolved_questions": [
                item["buyer_frame_id"] for item in buyer_frame["items"]
                if item["item_type"] == "open_question"
            ],
            "readiness_checks": {
                "buyer_frame_typed": True,
                "mandatory_cells_mapped": False,
                "load_bearing_unknowns_resolved_or_receipted": False,
                "settled_edges_pass_floor": True,
                "budgets_complete": False,
            },
            "freeze_receipt": None,
        },
        "boundary": {
            "live_research_performed": False,
            "graph_or_supplier_write_performed": False,
            "buyer_relative_interpretation_performed": False,
            "ranking_or_selection_performed": False,
            "seat_2_applied": False,
            "legacy_board_or_selector_used": False,
        },
    }
    return _seal_revision(artifact)


def persist_stage_c_snapshot(path: Path | str, artifact: Mapping[str, Any]) -> str:
    """Append a validated immutable Stage C snapshot to the board-learning store."""
    if artifact.get("artifact_version") != ARTIFACT_VERSION:
        raise ValueError(f"expected {ARTIFACT_VERSION}")
    payload = dict(artifact)
    supplied_snapshot_id = payload.pop("snapshot_id", None)
    supplied_content_hash = payload.pop("content_hash", None)
    expected_content_hash = _hash(payload, 64)
    expected_snapshot_id = "ACS-" + _hash([
        artifact.get("board_id"), artifact.get("revision"), artifact.get("created_at"),
        expected_content_hash,
    ], 20)
    if supplied_content_hash != expected_content_hash or supplied_snapshot_id != expected_snapshot_id:
        raise ValueError("Stage C snapshot hash or identity mismatch")
    if (artifact.get("terminal_state") or {}).get("status") in TERMINAL_STATUSES and not (
        artifact.get("terminal_state") or {}
    ).get("freeze_receipt"):
        raise ValueError("terminal Stage C snapshot requires freeze receipt")

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS active_board_stage_c_snapshots (
              snapshot_id TEXT PRIMARY KEY,
              board_id TEXT NOT NULL,
              stage_b_snapshot_id TEXT NOT NULL,
              field_fingerprint TEXT NOT NULL,
              revision INTEGER NOT NULL,
              parent_stage_c_snapshot_id TEXT,
              status TEXT NOT NULL,
              artifact_version TEXT NOT NULL,
              created_at TEXT NOT NULL,
              content_hash TEXT NOT NULL,
              artifact_json TEXT NOT NULL,
              UNIQUE(stage_b_snapshot_id, revision)
            );
            CREATE TRIGGER IF NOT EXISTS active_board_stage_c_snapshots_no_update
            BEFORE UPDATE ON active_board_stage_c_snapshots
            BEGIN SELECT RAISE(ABORT, 'active board Stage C snapshots are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS active_board_stage_c_snapshots_no_delete
            BEFORE DELETE ON active_board_stage_c_snapshots
            BEGIN SELECT RAISE(ABORT, 'active board Stage C snapshots are immutable'); END;
            """
        )
        stage_b_row = conn.execute(
            "SELECT board_id,content_hash FROM active_board_snapshots WHERE snapshot_id=?",
            (artifact.get("stage_b_snapshot_id"),),
        ).fetchone()
        if not stage_b_row:
            raise ValueError("Stage C Stage B parent snapshot is not persisted")
        if stage_b_row != (artifact.get("board_id"), artifact.get("stage_b_content_hash")):
            raise ValueError("Stage C Stage B lineage does not match persisted snapshot")
        parent = artifact.get("parent_stage_c_snapshot_id")
        if int(artifact.get("revision") or 0) == 1:
            if parent is not None:
                raise ValueError("Stage C revision 1 cannot have a Stage C parent")
        else:
            parent_row = conn.execute(
                "SELECT board_id,revision FROM active_board_stage_c_snapshots WHERE snapshot_id=?",
                (parent,),
            ).fetchone()
            if parent_row != (artifact.get("board_id"), int(artifact.get("revision")) - 1):
                raise ValueError("Stage C parent revision does not resolve")
        encoded = json.dumps(artifact, sort_keys=True, separators=(",", ":"), default=str)
        conn.execute(
            "INSERT INTO active_board_stage_c_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                artifact["snapshot_id"], artifact["board_id"], artifact["stage_b_snapshot_id"],
                artifact["field_fingerprint"], artifact["revision"], parent,
                artifact["status"], artifact["artifact_version"], artifact["created_at"],
                artifact["content_hash"], encoded,
            ),
        )
        conn.commit()
    return str(supplied_snapshot_id)


def load_stage_c_snapshot(path: Path | str, snapshot_id: str) -> dict[str, Any]:
    """Load and verify one explicitly named immutable Stage C snapshot.

    There is deliberately no implicit ``latest`` mode: callers resuming Stage C or
    handing it to Stage D must name the exact revision they intend to consume.
    """
    if not str(snapshot_id or "").strip():
        raise ValueError("an exact Stage C snapshot_id is required")
    path = Path(path)
    if not path.exists():
        raise ValueError("Stage C board store does not exist")
    with sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True) as conn:
        try:
            row = conn.execute(
                "SELECT artifact_json,content_hash FROM active_board_stage_c_snapshots "
                "WHERE snapshot_id=?",
                (str(snapshot_id),),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            raise ValueError("Stage C snapshot store is not initialized") from exc
    if row is None:
        raise ValueError(f"Stage C snapshot not found: {snapshot_id}")
    try:
        artifact = json.loads(row[0])
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("persisted Stage C snapshot JSON is invalid") from exc
    if not isinstance(artifact, dict):
        raise ValueError("persisted Stage C snapshot must be an object")
    payload = dict(artifact)
    supplied_snapshot_id = payload.pop("snapshot_id", None)
    supplied_content_hash = payload.pop("content_hash", None)
    expected_content_hash = _hash(payload, 64)
    expected_snapshot_id = "ACS-" + _hash([
        artifact.get("board_id"), artifact.get("revision"), artifact.get("created_at"),
        expected_content_hash,
    ], 20)
    if (
        supplied_snapshot_id != str(snapshot_id)
        or supplied_snapshot_id != expected_snapshot_id
        or supplied_content_hash != expected_content_hash
        or row[1] != expected_content_hash
    ):
        raise ValueError("persisted Stage C snapshot hash or identity mismatch")
    return artifact

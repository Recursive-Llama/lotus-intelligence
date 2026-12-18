#!/usr/bin/env python3
"""Deterministic, read-only context maps for Stage C investigator planning.

The compiler is deliberately a projection over two sealed Stage C revisions.  It
does not retrieve, infer, mutate, or call a model.  Full canonical objects are
either included, represented by an explicit deterministic summary, made
expandable by a stable handle, excluded with a reason, or reported as overflow.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Mapping, Sequence

from active_board_care_inspectorate import DISCOVERY_VERSION, resolve_provider_legal_form_alias

from active_board_stage_c import (
    HANDOFF_FORBIDDEN_FIELDS,
    INVESTIGATOR_HANDOFF_NOTE_VERSION,
    validate_investigator_handoff_note,
)
from active_board_stage_c_decision_packet import (
    FORBIDDEN_PACKET_FIELDS,
    build_decision_packet,
    compute_revision_delta,
    validate_revision_pair,
)
from active_board_stage_c_intelligence import build_comparative_coverage_profile


CONTEXT_COMPILER_VERSION = "stage_c_context_compiler.v1"
PACKET_FEEDBACK_VERSION = "stage_c_packet_feedback.v1"
HANDLE_PREFIX = "SCX"
DEFAULT_BUDGETS = {
    "orientation_items": 8,
    "decision_surface_items": 12,
    "expansion_items": 16,
    "serialized_bytes": 42_000,
    "expansion_serialized_bytes": 24_000,
}


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _hash(value: Any, length: int = 20) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()[:length]


def _bytes(value: Any) -> int:
    return len(_json(value).encode("utf-8"))


def _state(revision: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    value = ((revision.get("investigation_state") or {}).get(key) or [])
    if not isinstance(value, list):
        raise ValueError(f"Stage C {key} must be a list")
    return copy.deepcopy(value)


def _index(values: Sequence[Mapping[str, Any]], key: str, label: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for item in values:
        identity = str(item.get(key) or "")
        if not identity or identity in result:
            raise ValueError(f"Stage C {label} must contain unique {key}")
        result[identity] = copy.deepcopy(dict(item))
    return result


def _active(values: Sequence[Mapping[str, Any]], identity_key: str, supersedes_key: str) -> list[dict[str, Any]]:
    displaced = {str(item[supersedes_key]) for item in values if item.get(supersedes_key)}
    return [copy.deepcopy(dict(item)) for item in values if str(item.get(identity_key)) not in displaced]


def _handle(kind: str, canonical_id: str) -> str:
    return f"{HANDLE_PREFIX}:{kind}:{canonical_id}"


def _parse_handle(handle: str) -> tuple[str, str]:
    if not isinstance(handle, str) or not handle.startswith(HANDLE_PREFIX + ":"):
        raise ValueError("unknown controlled expansion handle")
    parts = handle.split(":", 2)
    if len(parts) != 3 or not parts[1] or not parts[2]:
        raise ValueError("malformed controlled expansion handle")
    return parts[1], parts[2]


def _normalise_budgets(budgets: Mapping[str, Any] | None, *, expansion: bool = False) -> dict[str, int]:
    result = dict(DEFAULT_BUDGETS)
    if budgets:
        unknown = set(budgets) - set(result)
        if unknown:
            raise ValueError(f"unknown context budget(s): {', '.join(sorted(unknown))}")
        result.update(budgets)
    for key, value in result.items():
        if not isinstance(value, int) or value < 1:
            raise ValueError(f"context budget {key} must be a positive integer")
    if expansion:
        result["decision_surface_items"] = result["expansion_items"]
        result["serialized_bytes"] = result["expansion_serialized_bytes"]
    return result


def _receipt_entry(record: Mapping[str, Any], disposition: str, reason: str, *, byte_size: int | None = None) -> dict[str, Any]:
    entry = {
        "canonical_id": record["canonical_id"], "object_type": record["object_type"],
        "disposition": disposition, "reason": reason,
    }
    if byte_size is not None:
        entry["serialized_bytes"] = byte_size
    if record.get("handle"):
        entry["handle"] = record["handle"]
    return entry


def _budget_records(
    records: Sequence[Mapping[str, Any]], *, item_limit: int, byte_limit: int,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], int]:
    """Select whole records only; a non-fitting record is always receipted."""
    sorted_records = sorted(
        (copy.deepcopy(dict(item)) for item in records),
        key=lambda item: (not bool(item.get("required")), -int(item.get("priority") or 0), item["canonical_id"]),
    )
    included: list[dict[str, Any]] = []
    receipt = {key: [] for key in ("included", "summarized", "expandable", "excluded", "overflow")}
    used = 0
    for record in sorted_records:
        value = record["value"]
        size = _bytes(value)
        reason = str(record.get("reason") or "decision-relevant canonical projection")
        if len(included) < item_limit and used + size <= byte_limit:
            included.append(value)
            used += size
            receipt["included"].append(_receipt_entry(record, "included", reason, byte_size=size))
        elif record.get("required"):
            receipt["overflow"].append(_receipt_entry(
                record, "overflow", f"required object exceeds remaining explicit budget: {reason}", byte_size=size,
            ))
        elif record.get("summary") is not None:
            summary_size = _bytes(record["summary"])
            if len(included) < item_limit and used + summary_size <= byte_limit:
                included.append(record["summary"])
                used += summary_size
                receipt["summarized"].append(_receipt_entry(record, "summarized", reason, byte_size=summary_size))
            else:
                receipt["expandable"].append(_receipt_entry(record, "expandable", f"budgeted out; {reason}", byte_size=size))
        elif record.get("handle"):
            receipt["expandable"].append(_receipt_entry(record, "expandable", f"budgeted out; {reason}", byte_size=size))
        else:
            receipt["excluded"].append(_receipt_entry(record, "excluded", f"not eligible for expansion; {reason}", byte_size=size))
    return included, receipt, used


def _compact_orientation(packet: Mapping[str, Any], current: Mapping[str, Any]) -> list[dict[str, Any]]:
    opportunity = packet["opportunity_and_buyer_frame"]["opportunity"]
    comparative = packet["comparative_overview"]
    load_bearing_buyer_items = [
        item for item in packet["opportunity_and_buyer_frame"]["buyer_frame"]
        if item.get("materiality") == "load_bearing"
    ]
    orientation = [
        {
            "kind": "opportunity_orientation", "canonical_id": str(opportunity.get("ocid") or current.get("board_id")),
            "opportunity": {key: opportunity.get(key) for key in ("ocid", "title", "buyer", "buyer_id", "primary_cpv", "deadline", "value")},
            "authoritative_provenance_ids": [item.get("structure_id") for item in packet["opportunity_and_buyer_frame"]["authoritative_opportunity_provenance"]],
        },
        {
            "kind": "field_orientation", "canonical_id": "frozen_field",
            "supplier_count": comparative["supplier_count"], "suppliers": [
                {
                    **{key: supplier.get(key) for key in (
                        "supplier_id", "name", "identity_anchor_status", "capability_state",
                        "unknown_requirement_count", "active_understanding_ids",
                    )},
                    **({key: supplier.get(key) for key in (
                        "identity_investigation_state", "identity_binding_state",
                        "identity_attribution_safe", "identity_group_only",
                        "identity_coverage_state",
                    )} if supplier.get("identity_investigation_state") is not None else {}),
                    **({"award_profile_summary": supplier.get("award_profile_summary")}
                       if supplier.get("award_profile_summary") is not None else {}),
                }
                for supplier in comparative["suppliers"]
            ],
        },
        {
            "kind": "buyer_question_orientation", "canonical_id": "load_bearing_buyer_frame",
            "items": load_bearing_buyer_items,
            "purpose": (
                "Expose the unresolved and observed load-bearing buyer questions together so the planner can "
                "compare buyer-document retrieval against supplier research before choosing a route."
            ),
        },
        {
            "kind": "coverage_budget_stop_orientation", "canonical_id": "coverage_budget_stop",
            "coverage": comparative["coverage"],
            "budget": packet["trail_coverage_budget_stop_context"]["budget"],
            "terminal_state": packet["trail_coverage_budget_stop_context"]["terminal_state"],
        },
        {
            "kind": "revision_orientation", "canonical_id": f"revision:{current['revision']}",
            "from_revision": packet["revision_delta"]["from_revision"], "to_revision": packet["revision_delta"]["to_revision"],
            "additions": packet["revision_delta"]["additions"],
            "question_transitions": packet["revision_delta"]["question_transitions"],
        },
    ]
    tasks = list((current.get("investigation_state") or {}).get("research_tasks") or [])
    questions = list((current.get("investigation_state") or {}).get("uncertainties") or [])
    planning_task = next((item for item in reversed(tasks)
                          if item.get("task_kind") == "full_field_investigation_planning"
                          and item.get("status") == "queued"), None)
    returned_question_id = str(((planning_task or {}).get("planning_bounds") or {}).get("returned_from_question_id") or "")
    if returned_question_id:
        returned_question = next((item for item in questions if item.get("question_id") == returned_question_id), None)
        returned_task = next((item for item in reversed(tasks)
                              if item.get("uncertainty_id") == returned_question_id
                              and item.get("status") == "completed"), None)
        if returned_question and returned_task:
            receipts = list((current.get("investigation_state") or {}).get("receipts") or [])
            route_receipt = next((item for item in reversed(receipts)
                                  if item.get("task_id") == returned_task.get("task_id")
                                  and item.get("source_route") == returned_task.get("source_route")), None)
            supplier_receipt_ids = set((route_receipt or {}).get("supplier_receipt_ids") or [])
            supplier_results = sorted((
                {
                    "supplier_id": int(item["supplier_id"]),
                    "terminal_status": item.get("terminal_status"),
                }
                for item in receipts
                if item.get("receipt_id") in supplier_receipt_ids
                and item.get("supplier_id") is not None
            ), key=lambda item: item["supplier_id"])
            orientation.insert(-1, {
                "kind": "recent_completed_route_orientation",
                "canonical_id": returned_question_id,
                "question_id": returned_question_id,
                "question": returned_question.get("question"),
                "question_status": returned_question.get("status"),
                "task_id": returned_task.get("task_id"),
                "source_route": returned_task.get("source_route"),
                "selected_supplier_ids": list(returned_task.get("supplier_ids") or []),
                "supplier_results": supplier_results,
                "completion_reason": (returned_question.get("coverage") or {}).get("completion_reason"),
                "current_posture": returned_question.get("current_posture"),
                "purpose": "Ground why-now reasoning in the immediately completed canonical route and result.",
            })
    return orientation


def _planning_cohort(packet: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any] | None:
    """Bound official-award planning without changing the frozen comparison field.

    Stable frozen-field order is only a deterministic overflow tie-break.  The
    held counts are exposed as coverage context and never used as a ranking.
    """
    task = (packet.get("focused_context") or {}).get("research_task") or {}
    if task.get("task_kind") != "comparative_planning" or "official_award_scope" not in set((task.get("planning_bounds") or {}).get("source_route_options") or []):
        return None
    from active_board_stage_c_thesis_admission import full_field_planner_permitted
    permitted, reason = full_field_planner_permitted(
        (current.get("investigation_state") or {})
    )
    if not permitted:
        raise ValueError(f"comparative route-bucket planning refused: {reason}")
    profile = build_comparative_coverage_profile(current, created_revision=int(current.get("revision") or 0))
    dimensions = {item["dimension_id"]: item.get("values_by_supplier") or {} for item in profile["computed_values"]["dimensions"]}
    suppliers = {int(item["supplier_id"]): item for item in ((current.get("field_state") or {}).get("suppliers") or []) if item.get("supplier_id") is not None}
    frozen_ids = [int(value) for value in ((current.get("frozen_field") or {}).get("supplier_ids") or [])]
    receipt = {key: [] for key in ("included", "excluded", "overflow")}
    eligible: list[int] = []
    for supplier_id in frozen_ids:
        exact = dimensions["exact_primary_recorded_episode_count"].get(str(supplier_id))
        identity = dimensions["identity_anchor_status"].get(str(supplier_id))
        same_buyer = dimensions["same_buyer_recorded_award_count"].get(str(supplier_id))
        context = {"exact_primary_episode_count": exact, "identity_anchor_status": identity, "same_buyer_award_count": same_buyer}
        if isinstance(exact, int) and exact > 0 and identity == "strong" and isinstance(same_buyer, int) and same_buyer > 0:
            eligible.append(supplier_id)
        else:
            reasons = []
            if not isinstance(exact, int) or exact <= 0:
                reasons.append("no positive held exact-primary episode count")
            if identity != "strong":
                reasons.append("identity anchor is not strong")
            if not isinstance(same_buyer, int) or same_buyer <= 0:
                reasons.append("no positive held same-buyer award count")
            receipt["excluded"].append({"supplier_id": supplier_id, "name": suppliers.get(supplier_id, {}).get("name"), "reason": "; ".join(reasons), "coverage_context": context})
    selected = eligible[:3]
    for supplier_id in selected:
        receipt["included"].append({"supplier_id": supplier_id, "name": suppliers.get(supplier_id, {}).get("name"), "reason": "positive exact-primary, strong identity, and positive same-buyer anchors", "coverage_context": {
            "exact_primary_episode_count": dimensions["exact_primary_recorded_episode_count"].get(str(supplier_id)),
            "identity_anchor_status": dimensions["identity_anchor_status"].get(str(supplier_id)),
            "same_buyer_award_count": dimensions["same_buyer_recorded_award_count"].get(str(supplier_id)),
        }})
    for supplier_id in eligible[3:]:
        receipt["overflow"].append({"supplier_id": supplier_id, "name": suppliers.get(supplier_id, {}).get("name"), "reason": "eligible but beyond the three-supplier planning cap; retained in complete orientation", "coverage_context": {
            "exact_primary_episode_count": dimensions["exact_primary_recorded_episode_count"].get(str(supplier_id)),
            "identity_anchor_status": dimensions["identity_anchor_status"].get(str(supplier_id)),
            "same_buyer_award_count": dimensions["same_buyer_recorded_award_count"].get(str(supplier_id)),
        }})
    canonical_profile = next((item.get("structure_id") for item in _state(current, "evidence_structures") if item.get("structure_type") == "comparative_coverage_profile"), None)
    return {
        "kind": "planning_cohort", "route": "official_award_scope", "supplier_ids": selected,
        "criteria": "positive exact-primary count, strong identity anchor, and positive same-buyer count; unequal counts are context, not ranking",
        "canonical_profile_id": canonical_profile, "receipt": receipt,
    }


def _full_field_planner_candidates(packet: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any] | None:
    """Expose executable route choices without making the planner infer availability."""
    task = (packet.get("focused_context") or {}).get("research_task") or {}
    if task.get("task_kind") != "full_field_investigation_planning":
        return None
    from active_board_stage_c_thesis_admission import full_field_planner_permitted
    permitted, reason = full_field_planner_permitted(
        (current.get("investigation_state") or {})
    )
    if not permitted:
        raise ValueError(f"full-field route-bucket planning refused: {reason}")
    buyer_items = packet["opportunity_and_buyer_frame"]["buyer_frame"]
    suppliers = packet["comparative_overview"]["suppliers"]
    strong_ids = [int(item["supplier_id"]) for item in suppliers if item.get("identity_anchor_status") == "strong"]
    unresolved_ids = [
        int(item["supplier_id"]) for item in suppliers
        if item.get("identity_anchor_status") in {"partial", "unresolved"}
        and item.get("identity_investigation_state") in {None, "not_investigated"}
    ]
    candidates: list[dict[str, Any]] = []
    for item in buyer_items:
        if (item.get("materiality") == "load_bearing" and item.get("item_type") == "open_question"
                and item.get("resolution_status") not in {"answered", "source_blocked", "exhausted"}):
            candidates.append({
                "candidate_id": "FFR-" + _hash(["authoritative_tender_documents", item["buyer_frame_id"]], 12),
                "source_route": "authoritative_tender_documents", "scope": "buyer_opportunity",
                "buyer_frame_ids": [item["buyer_frame_id"]], "requirement_row_ids": [], "eligible_supplier_ids": [],
                "question": item["proposition"],
                "proof_test": "An authoritative current procurement document answers the named buyer question, or every identified official document route has an individual blocked or unavailable receipt.",
                "stop_condition": "Stop when the named buyer question is answered by authoritative current procurement material or all identified official document routes are individually receipted as unavailable or blocked.",
            })
    if unresolved_ids:
        candidates.append({
            "candidate_id": "FFR-" + _hash(["identity_resolution", unresolved_ids], 12),
            "source_route": "identity_resolution", "scope": "supplier_cohort", "buyer_frame_ids": list(task.get("buyer_frame_ids") or []),
            "requirement_row_ids": [], "eligible_supplier_ids": unresolved_ids,
            "question": "Which unresolved supplier identities can be bound to a legal entity and authoritative website before evidence is attributed?",
            "proof_test": "Each selected supplier receives either an authoritative legal-entity and website binding or an individual identity-boundary receipt.",
            "stop_condition": "Stop after every selected supplier has an authoritative identity binding or an individual identity-boundary receipt.",
            "source_budget": {"max_sources": 3, "max_supplier_scopes": "selected_cohort_size"},
        })
    register_items = [
        item for item in buyer_items if item.get("item_type") == "binding_requirement"
        and "care inspectorate" in str(item.get("proposition") or "").casefold()
    ]
    register_row_ids = sorted({row for item in register_items for row in item.get("requirement_row_ids") or []})
    # Terminal route receipts are coverage/scheduling state only.  They never
    # say that a supplier passed, failed, or is weak; they just prevent sending
    # the same frozen row cohort through the same official source again.
    covered_register_ids = {
        int(receipt["supplier_id"])
        for receipt in ((current.get("investigation_state") or {}).get("receipts") or [])
        if receipt.get("contract_version") in {
            "stage_c_official_register_supplier_receipt.v1",
            "stage_c_official_register_supplier_receipt.v2",
        }
        and receipt.get("terminal_status") in {
            "register_recorded", "no_exact_provider_match_receipted",
            "identity_ambiguous_receipted", "source_boundary_receipted",
        }
        and set(receipt.get("requirement_row_ids") or []) >= set(register_row_ids)
        and str(receipt.get("source_route") or "official_register") == "official_register"
    }
    # A complete registration profile predating the route-receipt contract is
    # also terminal source coverage.  Treat it only as scheduling state: it
    # does not imply that either requirement is satisfied.
    covered_register_ids.update({
        int(((structure.get("subjects") or {}).get("supplier") or {})["supplier_id"])
        for structure in ((current.get("investigation_state") or {}).get("evidence_structures") or [])
        if structure.get("structure_type") == "registration_profile"
        and ((structure.get("subjects") or {}).get("supplier") or {}).get("supplier_id") is not None
        and set(structure.get("requirement_row_ids") or []) >= set(register_row_ids)
        and (structure.get("coverage") or {}).get("exact_provider_lookup") is True
        and (structure.get("coverage") or {}).get("all_pages_retrieved") is True
    })
    register_eligible = [supplier_id for supplier_id in strong_ids if supplier_id not in covered_register_ids]
    if register_eligible and register_items:
        candidates.append({
            "candidate_id": "FFR-" + _hash(["official_register", [item["buyer_frame_id"] for item in register_items]], 12),
            "source_route": "official_register", "scope": "supplier_cohort",
            "buyer_frame_ids": [item["buyer_frame_id"] for item in register_items],
            "requirement_row_ids": register_row_ids,
            "eligible_supplier_ids": register_eligible,
            "question": "What do current official registers establish for the identity-confirmed suppliers against the named registration and inspection requirements?",
            "proof_test": "Each selected legal entity has current official register evidence or an individual no-record, mismatch, or source-boundary receipt.",
            "stop_condition": "Stop after every selected supplier has a current official-register result or an individual source-boundary receipt.",
        })
    alias_completed = {
        int(receipt["supplier_id"])
        for receipt in ((current.get("investigation_state") or {}).get("receipts") or [])
        if receipt.get("contract_version") == "stage_c_official_register_supplier_receipt.v2"
        and receipt.get("source_route") == "official_register_legal_form_alias"
        and receipt.get("terminal_status") in {
            "register_recorded", "identity_ambiguous_receipted", "source_boundary_receipted",
        }
    }
    alias_eligible = []
    alias_receipt_ids = {}
    for receipt in ((current.get("investigation_state") or {}).get("receipts") or []):
        if (
            receipt.get("contract_version") != "stage_c_official_register_supplier_receipt.v2"
            or receipt.get("source_route") != "official_register"
            or receipt.get("terminal_status") not in {"identity_ambiguous_receipted", "no_exact_provider_match_receipted"}
        ):
            continue
        supplier_id = int(receipt.get("supplier_id") or -1)
        if supplier_id in alias_completed or supplier_id not in strong_ids:
            continue
        discovery = receipt.get("discovery") or {}
        if (
            (discovery.get("coverage") or {}).get("all_pages_retrieved") is not True
            or not discovery.get("query_original")
            or not discovery.get("non_exact_candidates")
        ):
            continue
        alias = resolve_provider_legal_form_alias({
            "contract_version": DISCOVERY_VERSION,
            "receipt_id": discovery.get("receipt_id"),
            "query_original": discovery.get("query_original"),
            "coverage": discovery.get("coverage") or {},
            "returned_candidates": discovery.get("non_exact_candidates") or [],
        })
        if alias["status"] == "unique_legal_form_alias":
            alias_eligible.append(supplier_id)
            alias_receipt_ids[str(supplier_id)] = receipt.get("receipt_id")
    if alias_eligible and register_items:
        candidates.append({
            "candidate_id": "FFR-" + _hash(["official_register_legal_form_alias", alias_eligible], 12),
            "source_route": "official_register_legal_form_alias", "scope": "supplier_cohort",
            "buyer_frame_ids": [item["buyer_frame_id"] for item in register_items],
            "requirement_row_ids": register_row_ids, "eligible_supplier_ids": alias_eligible,
            "question": "Can a unique regulator candidate that differs only by a named trailing legal form be bound and inspected for the selected supplier?",
            "proof_test": "The complete prior regulator search yields one candidate with an exact legal-name core after removing only a recognized trailing legal form, followed by a complete exact provider-number register receipt or an individual source boundary.",
            "stop_condition": "Stop after each selected supplier has either a complete exact provider-number register receipt or an individual alias/source-boundary receipt.",
            "prior_register_receipt_ids_by_supplier": alias_receipt_ids,
        })

    # Retrieval is not the only legitimate next action.  Newly appended
    # deterministic structures must be interpreted into stable board
    # understandings before another broad source pass is funded.  A supplier
    # remains eligible until its active understanding has been reassessed at or
    # after the newest material structure revision and any recorded register
    # receipt is cited in that active account.
    material_structure_types = {
        "award_relationship_value_temporal_profile",
        "official_award_scope_profile",
        "delivery_geography_evidence_profile",
        "registration_profile",
        "website_capability_portfolio",
        "service_example_set",
    }
    understandings = list((current.get("investigation_state") or {}).get("board_understandings") or [])
    superseded_understandings = {
        str(item.get("supersedes_understanding_id"))
        for item in understandings if item.get("supersedes_understanding_id")
    }
    active_understandings = [
        item for item in understandings
        if str(item.get("understanding_id")) not in superseded_understandings
    ]
    structures_by_supplier: dict[int, list[dict[str, Any]]] = {}
    for structure in (current.get("investigation_state") or {}).get("evidence_structures") or []:
        supplier = ((structure.get("subjects") or {}).get("supplier") or {})
        supplier_id = supplier.get("supplier_id")
        if supplier_id is None or structure.get("structure_type") not in material_structure_types:
            continue
        structures_by_supplier.setdefault(int(supplier_id), []).append(structure)
    register_receipts_by_supplier: dict[int, list[dict[str, Any]]] = {}
    for receipt in (current.get("investigation_state") or {}).get("receipts") or []:
        if (
            receipt.get("contract_version") == "stage_c_official_register_supplier_receipt.v2"
            and receipt.get("terminal_status") == "register_recorded"
            and receipt.get("supplier_id") is not None
        ):
            register_receipts_by_supplier.setdefault(int(receipt["supplier_id"]), []).append(receipt)
    synthesis_eligible: list[int] = []
    structure_ids_by_supplier: dict[str, list[str]] = {}
    register_ids_by_supplier: dict[str, list[str]] = {}
    for supplier_id in [int(item["supplier_id"]) for item in suppliers]:
        supplier_structures = structures_by_supplier.get(supplier_id, [])
        supplier_understandings = [
            item for item in active_understandings
            if int(((item.get("subjects") or {}).get("supplier_id") or -1)) == supplier_id
        ]
        newest_structure_revision = max(
            (int(item.get("created_revision") or 0) for item in supplier_structures),
            default=0,
        )
        newest_understanding_revision = max(
            (int(item.get("last_reassessed_revision") or item.get("created_revision") or 0)
             for item in supplier_understandings),
            default=0,
        )
        active_blob = json.dumps(supplier_understandings, sort_keys=True, default=str)
        unintegrated_registers = [
            receipt for receipt in register_receipts_by_supplier.get(supplier_id, [])
            if str(receipt.get("receipt_id")) not in active_blob
        ]
        if newest_structure_revision > newest_understanding_revision or unintegrated_registers:
            synthesis_eligible.append(supplier_id)
            structure_ids_by_supplier[str(supplier_id)] = sorted(
                str(item["structure_id"]) for item in supplier_structures
            )
            register_ids_by_supplier[str(supplier_id)] = sorted(
                str(item["receipt_id"]) for item in unintegrated_registers
            )
    if synthesis_eligible:
        # Split by frozen-field order before model selection.  This gives the
        # reorientation layer executable choices without letting cohort size or
        # an LLM silently drop suppliers.
        for offset in range(0, len(synthesis_eligible), 3):
            cohort = synthesis_eligible[offset:offset + 3]
            candidates.append({
                "candidate_id": "FFR-" + _hash(["field_evidence_synthesis", cohort], 12),
                "source_route": "field_evidence_synthesis", "scope": "supplier_cohort",
                "buyer_frame_ids": list(task.get("buyer_frame_ids") or []), "requirement_row_ids": [],
                "eligible_supplier_ids": cohort,
                "question": "What grounded capability, relationship, value, time, geography and register postures emerge from the newly held deterministic evidence structures?",
                "proof_test": "Each selected supplier receives one evidence-backed current board understanding that integrates every named material structure and register receipt, preserves contrary or missing evidence, and makes no requirement, viability, ranking or winner judgement.",
                "stop_condition": "Stop after every selected supplier has either one validated synthesized understanding with complete cited inputs or an individual interpretation-boundary receipt.",
                "evidence_structure_ids_by_supplier": {
                    str(supplier_id): structure_ids_by_supplier[str(supplier_id)] for supplier_id in cohort
                },
                "unintegrated_register_receipt_ids_by_supplier": {
                    str(supplier_id): register_ids_by_supplier[str(supplier_id)] for supplier_id in cohort
                },
                "cohort_partition": {"offset": offset, "size": len(cohort), "ordering": "frozen_field"},
            })
    # Once every frozen supplier has one current local field-pattern account,
    # the next useful action is composition rather than another local crawl.
    # The comparative route depends on the exact active local IDs so any later
    # local correction automatically makes the comparison stale and reopens it.
    current_local_by_supplier: dict[int, dict[str, Any]] = {}
    for supplier_id in [int(item["supplier_id"]) for item in suppliers]:
        matches = [
            item for item in active_understandings
            if item.get("scope") == "supplier"
            and item.get("understanding_type") == "field_pattern"
            and int(((item.get("subjects") or {}).get("supplier_id") or -1)) == supplier_id
        ]
        if len(matches) == 1:
            current_local_by_supplier[supplier_id] = matches[0]
    if len(current_local_by_supplier) == len(suppliers):
        dependency_ids = {
            str(item["understanding_id"]) for item in current_local_by_supplier.values()
        }
        current_comparison = any(
            item.get("scope") == "comparative_field"
            and item.get("understanding_type") == "field_pattern"
            and set(map(str, item.get("supporting_understanding_ids") or [])) == dependency_ids
            for item in active_understandings
        )
        if not current_comparison:
            full_field_ids = [int(item["supplier_id"]) for item in suppliers]
            candidates.append({
                "candidate_id": "FFR-" + _hash(["comparative_field_synthesis", sorted(dependency_ids)], 12),
                "source_route": "comparative_field_synthesis", "scope": "comparative_field",
                "buyer_frame_ids": list(task.get("buyer_frame_ids") or []), "requirement_row_ids": [],
                "eligible_supplier_ids": full_field_ids,
                "question": "What coverage-qualified comparative field pattern emerges from the twelve current local supplier understandings?",
                "proof_test": "One comparative understanding depends on every current local field-pattern understanding, preserves coverage asymmetry and unknown, and makes no viability, ranking, winner or requirement judgement.",
                "stop_condition": "Stop after the comparative understanding cites all twelve current local understanding IDs and records the highest-value remaining field uncertainty or a readiness boundary.",
                "local_understanding_ids_by_supplier": {
                    str(supplier_id): current_local_by_supplier[supplier_id]["understanding_id"]
                    for supplier_id in full_field_ids
                },
            })
    return {"kind": "full_field_planner_candidates", "candidates": candidates,
            "policy": {"max_supplier_cohort": 3, "buyer_route_supplier_count": 0,
                       "unequal_coverage_is_not_comparative_evidence": True}}


def _scope_relevant(note: Mapping[str, Any], focused: Mapping[str, Any]) -> bool:
    scope = note.get("scope") or {}
    question = focused["uncertainty"]
    return bool(
        set(map(str, scope.get("supplier_ids") or [])) & set(map(str, question.get("supplier_ids") or []))
        or set(map(str, scope.get("requirement_row_ids") or [])) & set(map(str, question.get("requirement_row_ids") or []))
        or question.get("question_id") in set(scope.get("uncertainty_ids") or [])
        or focused["focus_id"] == note.get("turn_id")
    )


def _note_summary(note: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind": "investigator_handoff_note_summary", "note_id": note["note_id"],
        "turn_id": note["turn_id"], "decision_action": note["decision_action"],
        "materiality": note["materiality"], "created_revision": note["created_revision"],
        "recommended_next_inspection": note["recommended_next_inspection"],
    }


def _structure_authority(structure: Mapping[str, Any]) -> tuple[str, int]:
    """Use only declared source class/derivation, never a model authority guess."""
    if structure.get("structure_type") in {"opportunity_provenance", "registration_profile"}:
        return "authoritative_or_regulator_derived", 4
    method = str(structure.get("derivation_method") or "")
    if "official" in method or "register" in method:
        return "official_or_register_derived", 3
    if "website" in method:
        return "supplier_or_website_derived", 1
    return "source_class_not_declared", 0


def _surface_records(packet: Mapping[str, Any], current: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    focus = packet["focused_context"]
    question = focus["uncertainty"]
    records: list[dict[str, Any]] = [{
        "canonical_id": question["question_id"], "object_type": "uncertainty", "required": True, "priority": 100,
        "reason": "active material question is required for the next investigator turn", "value": {
            "kind": "active_focus", "focus_id": focus["focus_id"], "uncertainty": question,
            "research_task": focus["research_task"], "requirement_cells": focus["requirement_cells"],
            "buyer_frame": focus["buyer_frame"], "repeated_search_guard": packet["trail_coverage_budget_stop_context"]["repeated_search_guard"],
        },
    }]
    delta = packet["revision_delta"]
    changed = set(delta["added_understanding_ids"]) | set(delta["added_evidence_structure_ids"])
    for understanding in focus["active_understandings"]:
        contrary = bool(understanding.get("contrary_evidence_ids")) or understanding.get("understanding_type") == "evidence_conflict"
        status = understanding.get("epistemic_status")
        canonical_id = str(understanding["understanding_id"])
        records.append({
            "canonical_id": canonical_id, "object_type": "board_understanding", "required": contrary,
            "priority": 95 if contrary else 80 + (5 if canonical_id in changed else 0) + min(2, len(understanding.get("supporting_understanding_ids") or [])),
            "handle": _handle("understanding", canonical_id),
            "reason": (
                "mandatory contrary or conflict account; cannot be crowded out by supporting material"
                if contrary else f"active, focus-scoped understanding; material_effect={understanding.get('material_effect')}; dependencies={len(understanding.get('supporting_understanding_ids') or [])}; status={status}; revision_delta={canonical_id in changed}"
            ),
            "value": {"kind": "understanding", "understanding": understanding},
            "summary": {"kind": "understanding_summary", "understanding_id": canonical_id, "scope": understanding.get("scope"), "epistemic_status": status, "material_effect": understanding.get("material_effect")},
        })
        if contrary:
            records.append({
                "canonical_id": f"contrary:{canonical_id}", "object_type": "contrary_evidence", "required": True,
                "priority": 96, "handle": _handle("contrary_evidence", canonical_id),
                "reason": "mandatory contrary evidence references and missing-evidence posture", "value": {
                    "kind": "contrary_evidence", "understanding_id": canonical_id,
                    "contrary_evidence_ids": understanding.get("contrary_evidence_ids") or [],
                    "missing_evidence": understanding.get("missing_evidence") or [],
                    "coverage_context": understanding.get("coverage_context") or {},
                },
            })
    for structure in focus["relevant_evidence_structures"]:
        canonical_id = str(structure["structure_id"])
        coverage = structure.get("coverage") or {}
        authority, authority_weight = _structure_authority(structure)
        records.append({
            "canonical_id": canonical_id, "object_type": "evidence_structure", "required": False,
            "priority": 65 + authority_weight + (5 if canonical_id in changed else 0), "handle": _handle("evidence_structure", canonical_id),
            "reason": f"focus-scoped deterministic structure; authority={authority}; coverage={bool(coverage)}; revision_delta={canonical_id in changed}",
            "value": {"kind": "evidence_structure", "evidence_structure": structure},
            "summary": {"kind": "evidence_structure_summary", "structure_id": canonical_id, "structure_type": structure.get("structure_type"), "scope": structure.get("scope"), "input_evidence_ids": structure.get("input_evidence_ids") or []},
        })
    notes = _active(_state(current, "investigator_handoff_notes"), "note_id", "supersedes_note_id")
    for note in notes:
        validate_investigator_handoff_note(current, note, allow_existing=True)
    material = [note for note in notes if note.get("materiality") == "material" and _scope_relevant(note, focus)]
    selected = max(material, key=lambda item: (int(item["created_revision"]), item["created_at"], item["note_id"])) if material else None
    note_receipts: list[dict[str, Any]] = []
    for note in notes:
        canonical_id = str(note["note_id"])
        if selected and canonical_id == selected["note_id"]:
            records.append({
                "canonical_id": canonical_id, "object_type": "investigator_handoff_note", "required": False, "priority": 90,
                "handle": _handle("handoff_note", canonical_id),
                "reason": "latest material handoff note relevant to active scope", "value": {"kind": "investigator_handoff_note", "note": note},
            })
        else:
            note_receipts.append({
                "canonical_id": canonical_id, "object_type": "investigator_handoff_note", "disposition": "expandable",
                "reason": "older, non-material, superseded, or out-of-scope handoff remains available through history expansion",
                "handle": _handle("handoff_note", canonical_id),
            })
    return records, note_receipts


def _handles(current: Mapping[str, Any], packet: Mapping[str, Any]) -> list[dict[str, str]]:
    state = current.get("investigation_state") or {}
    handles = [
        ("comparison", "field", "comparative frozen-field state"),
        ("source_coverage", "field", "field-level source coverage"),
        ("revision_history", "current", "revision delta and investigation trail"),
        ("handoff_history", "all", "all persisted investigator handoff notes"),
    ]
    for supplier in (current.get("field_state") or {}).get("suppliers") or []:
        supplier_id = str(supplier.get("supplier_id"))
        handles.extend((("supplier", supplier_id, "supplier state"), ("award_relationship", supplier_id, "award and relationship structures"), ("source_coverage", supplier_id, "supplier coverage")))
    for row in (current.get("field_state") or {}).get("requirement_rows") or []:
        handles.append(("requirement", str(row.get("row_id")), "requirement state across frozen field"))
    focus_task = (packet.get("focused_context") or {}).get("research_task") or {}
    if focus_task.get("task_kind") == "full_field_investigation_planning":
        # The initial full-field map advertises coordinates, not every leaf in
        # the board. A supplier/requirement expansion can expose the deeper
        # evidence handles on the next focused turn.
        return [
            {"handle": _handle(kind, identifier), "kind": kind, "canonical_id": identifier, "description": description}
            for kind, identifier, description in sorted(set(handles))
        ]
    for understanding in state.get("board_understandings") or []:
        identifier = str(understanding.get("understanding_id"))
        handles.extend((("understanding", identifier, "full understanding"), ("understanding_dependencies", identifier, "understanding dependency chain"), ("contrary_evidence", identifier, "contrary evidence references")))
    for structure in state.get("evidence_structures") or []:
        handles.append(("evidence_structure", str(structure.get("structure_id")), "deterministic evidence structure"))
    for note in state.get("investigator_handoff_notes") or []:
        handles.append(("handoff_note", str(note.get("note_id")), "persisted action rationale"))
    return [
        {"handle": _handle(kind, identifier), "kind": kind, "canonical_id": identifier, "description": description}
        for kind, identifier, description in sorted(set(handles))
    ]


def _assert_boundary(value: Any) -> None:
    if isinstance(value, Mapping):
        forbidden = FORBIDDEN_PACKET_FIELDS & {str(key) for key in value}
        if forbidden:
            raise ValueError(f"compiled context crosses Stage C boundary: {', '.join(sorted(forbidden))}")
        forbidden_note = HANDOFF_FORBIDDEN_FIELDS & {str(key) for key in value}
        if forbidden_note:
            raise ValueError(f"compiled context exposes prohibited handoff content: {', '.join(sorted(forbidden_note))}")
        for child in value.values():
            _assert_boundary(child)
    elif isinstance(value, list):
        for child in value:
            _assert_boundary(child)


def compile_stage_c_context(
    previous_revision: Mapping[str, Any], current_revision: Mapping[str, Any], focus: str | Mapping[str, Any], *,
    budgets: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile the three-resolution pre-planner context surface."""
    validate_revision_pair(previous_revision, current_revision)
    budget = _normalise_budgets(budgets)
    packet = build_decision_packet(previous_revision, current_revision, focus)
    orientation_values = _compact_orientation(packet, current_revision)
    orientation_records = [{
        "canonical_id": item["canonical_id"], "object_type": item["kind"], "required": True, "priority": 100,
        "reason": "always-required investigator orientation", "value": item,
    } for item in orientation_values]
    orientation, orientation_receipt, orientation_bytes = _budget_records(
        orientation_records, item_limit=budget["orientation_items"], byte_limit=budget["serialized_bytes"],
    )
    surface_records, withheld_notes = _surface_records(packet, current_revision)
    surface, surface_receipt, surface_bytes = _budget_records(
        surface_records, item_limit=budget["decision_surface_items"],
        byte_limit=max(1, budget["serialized_bytes"] - orientation_bytes),
    )
    for item in withheld_notes:
        surface_receipt["expandable"].append(item)
    receipt = {key: orientation_receipt[key] + surface_receipt[key] for key in orientation_receipt}
    overflow = receipt["overflow"]
    planning_cohort = _planning_cohort(packet, current_revision)
    full_field_candidates = _full_field_planner_candidates(packet, current_revision)
    compiled = {
        "context_id": None, "schema": CONTEXT_COMPILER_VERSION, "contract_version": CONTEXT_COMPILER_VERSION,
        "decision_packet_id": packet["packet_id"],
        "integrity": copy.deepcopy(packet["integrity"]),
        "budgets": {**budget, "orientation_serialized_bytes": orientation_bytes, "decision_surface_serialized_bytes": surface_bytes},
        "compiler_status": "overflow" if overflow else "ready",
        "context_map": {
            "always_required_orientation": orientation,
            "active_decision_surface": surface,
            "controlled_expansion_handles": _handles(current_revision, packet),
            **({"planning_cohort": planning_cohort} if planning_cohort is not None else {}),
            **({"full_field_planner_candidates": full_field_candidates} if full_field_candidates is not None else {}),
        },
        "inclusion_receipt": receipt,
        "projection_guards": {"read_only": True, "model_calls": 0, "board_writes": 0, "graph_writes": 0, "stage_d": "not_included"},
    }
    compiled["context_id"] = "SCC-" + _hash({key: value for key, value in compiled.items() if key != "context_id"}, 16)
    compiled["content_hash"] = _hash(compiled, 64)
    validate_compiled_context(compiled)
    return compiled


def validate_compiled_context(compiled: Mapping[str, Any]) -> None:
    if compiled.get("schema") != CONTEXT_COMPILER_VERSION or compiled.get("contract_version") != CONTEXT_COMPILER_VERSION:
        raise ValueError("unsupported Stage C context compiler contract")
    payload = copy.deepcopy(dict(compiled))
    supplied_hash = payload.pop("content_hash", None)
    if supplied_hash != _hash(payload, 64):
        raise ValueError("compiled context content hash is invalid")
    supplied_id = payload.pop("context_id", None)
    if supplied_id != "SCC-" + _hash(payload, 16):
        raise ValueError("compiled context identity is invalid")
    if compiled.get("compiler_status") not in {"ready", "overflow"}:
        raise ValueError("compiled context status is invalid")
    _assert_boundary(compiled)


def augment_compiled_context(
    base_context: Mapping[str, Any], previous_revision: Mapping[str, Any], current_revision: Mapping[str, Any],
    requested_handles: Sequence[str], *, budgets: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Append advertised canonical expansions to an already sealed context map.

    This is intentionally composition, not a second compiler policy.  The base
    compact map is copied verbatim; every requested object must already have an
    advertised handle in that map and is resolved only from the supplied sealed
    revision pair.  It cannot retrieve, infer, or write board state.
    """
    validate_compiled_context(base_context)
    validate_revision_pair(previous_revision, current_revision)
    expected_packet = build_decision_packet(previous_revision, current_revision, _focus_id(base_context))
    if base_context.get("decision_packet_id") != expected_packet.get("packet_id"):
        raise ValueError("base compiled context does not resolve to the supplied revision pair")
    if base_context.get("compiler_status") != "ready":
        raise ValueError("cannot augment an overflowing compiled context")
    if not isinstance(requested_handles, Sequence) or isinstance(requested_handles, (str, bytes)):
        raise ValueError("requested expansion handles must be a list")
    handles = [str(handle) for handle in requested_handles]
    if not handles:
        raise ValueError("at least one controlled expansion handle is required")
    if len(handles) != len(set(handles)):
        raise ValueError("duplicate controlled expansion handles are not permitted")
    advertised = {
        str(item.get("handle"))
        for item in (base_context.get("context_map") or {}).get("controlled_expansion_handles") or []
    }
    unadvertised = sorted(set(handles) - advertised)
    if unadvertised:
        raise ValueError(f"controlled expansion handle was not advertised by the base context: {unadvertised[0]}")

    budget = _normalise_budgets(budgets, expansion=True)
    records: list[dict[str, Any]] = []
    for handle in sorted(handles):
        values = _expansion_value(previous_revision, current_revision, handle)
        if not values:
            raise ValueError("advertised controlled expansion handle resolved to no canonical state")
        for item in values:
            records.append({
                "canonical_id": item["canonical_id"], "object_type": item["object_type"],
                "required": True, "priority": 100, "handle": handle,
                "reason": "explicit requested controlled expansion from the base context",
                "value": {
                    "kind": "controlled_expansion_item", "handle": handle,
                    "canonical_id": item["canonical_id"], "object_type": item["object_type"],
                    "canonical_object": item["value"],
                },
            })
    items, receipt, used = _budget_records(
        records, item_limit=budget["expansion_items"], byte_limit=budget["expansion_serialized_bytes"],
    )
    augmented = {
        "context_id": None, "schema": CONTEXT_COMPILER_VERSION, "contract_version": CONTEXT_COMPILER_VERSION,
        "decision_packet_id": base_context["decision_packet_id"], "integrity": copy.deepcopy(base_context["integrity"]),
        "base_context_id": base_context["context_id"],
        "compiler_status": "overflow" if receipt["overflow"] else "ready",
        "budgets": {
            **copy.deepcopy(dict(base_context["budgets"])),
            "expansion_items": budget["expansion_items"],
            "expansion_serialized_bytes": budget["expansion_serialized_bytes"],
            "expansion_actual_serialized_bytes": used,
        },
        "context_map": {
            **copy.deepcopy(dict(base_context["context_map"])),
            "controlled_expansion_items": items,
        },
        "inclusion_receipt": copy.deepcopy(base_context["inclusion_receipt"]),
        "augmentation": {
            "requested_handles": sorted(handles), "inclusion_receipt": receipt,
            "base_compact_map_preserved": True,
        },
        "projection_guards": {
            "read_only": True, "model_calls": 0, "board_writes": 0, "graph_writes": 0,
            "stage_d": "not_included",
        },
    }
    augmented["context_id"] = "SCC-" + _hash({key: value for key, value in augmented.items() if key != "context_id"}, 16)
    augmented["content_hash"] = _hash(augmented, 64)
    validate_augmented_compiled_context(augmented)
    return augmented


def _focus_id(compiled: Mapping[str, Any]) -> str:
    surface = (compiled.get("context_map") or {}).get("active_decision_surface") or []
    focus = next((item for item in surface if item.get("kind") == "active_focus"), None)
    if not isinstance(focus, Mapping) or not isinstance(focus.get("focus_id"), str):
        raise ValueError("base compiled context does not contain an active focus")
    return str(focus["focus_id"])


def validate_augmented_compiled_context(compiled: Mapping[str, Any]) -> None:
    """Validate the augmentation-specific provenance and labelled additions."""
    validate_compiled_context(compiled)
    if not isinstance(compiled.get("base_context_id"), str) or not compiled["base_context_id"]:
        raise ValueError("augmented context omits its base context identity")
    augmentation = compiled.get("augmentation")
    if not isinstance(augmentation, Mapping) or augmentation.get("base_compact_map_preserved") is not True:
        raise ValueError("augmented context lacks its controlled expansion receipt")
    requested = augmentation.get("requested_handles")
    if not isinstance(requested, list) or not requested or requested != sorted(set(map(str, requested))):
        raise ValueError("augmented context requested handles are invalid")
    receipt = augmentation.get("inclusion_receipt")
    if not isinstance(receipt, Mapping) or set(receipt) != {"included", "summarized", "expandable", "excluded", "overflow"}:
        raise ValueError("augmented context expansion receipt is invalid")
    items = (compiled.get("context_map") or {}).get("controlled_expansion_items")
    if not isinstance(items, list) or any(
        not isinstance(item, Mapping) or item.get("kind") != "controlled_expansion_item" for item in items
    ):
        raise ValueError("augmented context expansion items are not explicitly labelled")


def _expansion_value(previous: Mapping[str, Any], current: Mapping[str, Any], handle: str) -> list[dict[str, Any]]:
    kind, identifier = _parse_handle(handle)
    state = current.get("investigation_state") or {}
    suppliers = _index((current.get("field_state") or {}).get("suppliers") or [], "supplier_id", "suppliers")
    rows = _index((current.get("field_state") or {}).get("requirement_rows") or [], "row_id", "requirement rows")
    understandings = _index(state.get("board_understandings") or [], "understanding_id", "board understandings")
    structures = _index(state.get("evidence_structures") or [], "structure_id", "evidence structures")
    notes = _index(state.get("investigator_handoff_notes") or [], "note_id", "handoff notes")
    if kind == "supplier" and identifier in suppliers:
        return [{"canonical_id": f"supplier:{identifier}", "object_type": "supplier_state", "value": suppliers[identifier]}]
    if kind == "requirement" and identifier in rows:
        return [{"canonical_id": identifier, "object_type": "requirement_state", "value": rows[identifier]}]
    if kind == "understanding" and identifier in understandings:
        return [{"canonical_id": identifier, "object_type": "board_understanding", "value": understandings[identifier]}]
    if kind == "understanding_dependencies" and identifier in understandings:
        item = understandings[identifier]
        dependencies = [understandings[value] for value in item.get("supporting_understanding_ids") or [] if value in understandings]
        return [{"canonical_id": f"dependencies:{identifier}", "object_type": "understanding_dependencies", "value": {"understanding_id": identifier, "dependencies": dependencies}}]
    if kind == "contrary_evidence" and identifier in understandings:
        item = understandings[identifier]
        return [{"canonical_id": f"contrary:{identifier}", "object_type": "contrary_evidence", "value": {"understanding_id": identifier, "contrary_evidence_ids": item.get("contrary_evidence_ids") or [], "missing_evidence": item.get("missing_evidence") or [], "coverage_context": item.get("coverage_context") or {}}}]
    if kind == "evidence_structure" and identifier in structures:
        return [{"canonical_id": identifier, "object_type": "evidence_structure", "value": structures[identifier]}]
    if kind == "award_relationship" and identifier in suppliers:
        records = [item for item in structures.values() if str(((item.get("subjects") or {}).get("supplier") or {}).get("supplier_id")) == identifier]
        return [{"canonical_id": f"award_relationship:{identifier}", "object_type": "award_relationship", "value": {"supplier": suppliers[identifier], "structures": records}}]
    if kind == "source_coverage":
        value = (current.get("field_state") or {}).get("comparative_coverage") if identifier == "field" else {"supplier_id": identifier, "supplier": suppliers.get(identifier), "coverage": (current.get("field_state") or {}).get("comparative_coverage")}
        if value is not None:
            return [{"canonical_id": f"source_coverage:{identifier}", "object_type": "source_coverage", "value": value}]
    if kind == "comparison" and identifier == "field":
        canonical_profile = next((item for item in structures.values() if item.get("structure_type") == "comparative_coverage_profile"), None)
        normalized = build_comparative_coverage_profile(current, created_revision=int(current.get("revision") or 0))
        return [{"canonical_id": "comparison:field", "object_type": "comparison", "value": {
            "suppliers": list(suppliers.values()), "coverage": (current.get("field_state") or {}).get("comparative_coverage") or {},
            "normalized_comparative_coverage": {
                "canonical_profile_id": (canonical_profile or {}).get("structure_id"),
                "dimensions": normalized["computed_values"]["dimensions"],
                "structure_types_by_supplier": normalized["computed_values"]["structure_types_by_supplier"],
                "derivation": "deterministic normalization of accepted Stage C structure variants and held field state",
            },
        }}]
    if kind == "revision_history" and identifier == "current":
        return [{"canonical_id": "revision_history:current", "object_type": "revision_history", "value": {"revision_delta": compute_revision_delta(previous, current), "trail": state.get("trail") or []}}]
    if kind == "handoff_note" and identifier in notes:
        validate_investigator_handoff_note(current, notes[identifier], allow_existing=True)
        return [{"canonical_id": identifier, "object_type": "investigator_handoff_note", "value": notes[identifier]}]
    if kind == "handoff_history" and identifier == "all":
        for note in notes.values():
            validate_investigator_handoff_note(current, note, allow_existing=True)
        return [{"canonical_id": "handoff_history:all", "object_type": "investigator_handoff_history", "value": list(notes.values())}]
    raise ValueError("controlled expansion handle does not resolve to canonical state")


def expand_context_handle(
    previous_revision: Mapping[str, Any], current_revision: Mapping[str, Any], handle: str, *, budgets: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve one stable canonical handle to a bounded, read-only projection."""
    validate_revision_pair(previous_revision, current_revision)
    budget = _normalise_budgets(budgets, expansion=True)
    records = _expansion_value(previous_revision, current_revision, handle)
    normalized = [{
        "canonical_id": item["canonical_id"], "object_type": item["object_type"], "required": True, "priority": 100,
        "reason": "explicit controlled expansion", "value": item, "handle": handle,
    } for item in records]
    included, receipt, used = _budget_records(normalized, item_limit=budget["expansion_items"], byte_limit=budget["expansion_serialized_bytes"])
    result = {
        "schema": CONTEXT_COMPILER_VERSION, "contract_version": CONTEXT_COMPILER_VERSION,
        "handle": handle, "compiler_status": "overflow" if receipt["overflow"] else "ready",
        "budgets": {**budget, "actual_serialized_bytes": used}, "items": included, "inclusion_receipt": receipt,
        "projection_guards": {"read_only": True, "model_calls": 0, "board_writes": 0, "graph_writes": 0},
    }
    _assert_boundary(result)
    return result


def validate_packet_feedback(feedback: Mapping[str, Any], compiled_context: Mapping[str, Any]) -> dict[str, Any]:
    """Validate calibration telemetry; it is intentionally not canonical board state."""
    required = {"feedback_id", "contract_version", "context_id", "use", "signals", "global_adequacy", "comparative_adequacy", "requested_handles", "automatic_rule_change"}
    if not isinstance(feedback, Mapping) or set(feedback) != required:
        raise ValueError("packet feedback fields are invalid")
    if feedback["contract_version"] != PACKET_FEEDBACK_VERSION or feedback["context_id"] != compiled_context.get("context_id"):
        raise ValueError("packet feedback contract or context identity is invalid")
    if feedback["use"] not in {"used_decisively", "orientation_only", "redundant", "missing_but_available", "too_shallow"}:
        raise ValueError("packet feedback use is invalid")
    allowed_signals = {"requested_expansion", "arrived_too_early", "arrived_too_late", "contradiction_visibility"}
    if not set(feedback["signals"] or []) <= allowed_signals:
        raise ValueError("packet feedback signals are invalid")
    if feedback["global_adequacy"] not in {"adequate", "inadequate", "unknown"} or feedback["comparative_adequacy"] not in {"adequate", "inadequate", "unknown"}:
        raise ValueError("packet feedback adequacy is invalid")
    handles = {item["handle"] for item in compiled_context["context_map"]["controlled_expansion_handles"]}
    if not set(feedback["requested_handles"] or []) <= handles:
        raise ValueError("packet feedback requested handle does not resolve")
    if feedback["automatic_rule_change"] is not False:
        raise ValueError("packet feedback cannot alter compiler rules automatically")
    return copy.deepcopy(dict(feedback))

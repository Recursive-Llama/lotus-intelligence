#!/usr/bin/env python3
"""Operation-specific working-memory compiler for the active-board v2 path.

The safety kernel in this module is deterministic.  Bounded model workers may
propose a semantic relevance plan or a representation plan, but every referenced
object, change of resolution, focus and placement is validated here before rendering.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter, defaultdict
from typing import Any, Mapping, Sequence

from active_board_operation_registry import validate_operation_request
from active_board_stage_c import ARTIFACT_VERSION
from active_board_stage_d_thesis_entry import (
    THESIS_ENTRY_VERSION, validate_stage_d_thesis_entry,
)


COMPILER_VERSION = "compiled_working_view.v2"
SEMANTIC_PLAN_VERSION = "semantic_relevance_plan.v2"
REPRESENTATION_PLAN_VERSION = "representation_plan.v1"
NAVIGATION_REQUEST_VERSION = "working_memory_navigation_request.v1"
REASONING_SESSION_VERSION = "reasoning_session_receipt.v1"
STABILITY_REPORT_VERSION = "representation_stability_report.v1"

REPRESENTATION_FAMILIES = {
    "situation_map",
    "proposition_centred",
    "supplier_centred",
    "requirement_centred",
    "chronology_centred",
    "conflict_first",
    "relationship_centred",
}

DEFAULT_BUDGET = {"max_items": 80, "max_serialized_bytes": 110_000}

# Comparative D1 needs a consistent answer to a narrow presentation question:
# which local requirement accounts deserve direct, supplier-by-supplier attention?
# These coordinates are a frozen-case focus policy, not a claim that any supplier
# satisfies them.  In particular, an account can remain a bidder-confirmation
# unknown while still being a high-value public comparison coordinate.
COMPARATIVE_PUBLIC_DIFFERENTIATING_ROW_IDS = frozenset({
    "B-19335d653fab",  # core delivery capability
    "B-9b2891f62d7b",  # two relevant examples
    "B-edac907c6976",  # dual registration
    "B-abf6b15b93fc",  # inspection grades
})
COMPARATIVE_FOCUS_POLICY_VERSION = "comparative_local_focus.v1"
COMPARATIVE_TEXT_SAMPLE_LIMIT = 3
_BIDDER_CONFIRMATION_SEMANTICS = (
    "Routine private mandatory requirements remain bidder-confirmation unknowns; "
    "they are not evidence of supplier weakness or inability."
)


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _hash(value: Any, length: int = 20) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()[:length]


def _bytes(value: Any) -> int:
    return len(_json(value).encode("utf-8"))


def _text(value: Any, label: str) -> str:
    result = str(value or "").strip()
    if not result:
        raise ValueError(f"{label} is required")
    return result


def _artifact_identity(artifact_type: str, artifact: Mapping[str, Any]) -> tuple[str, str]:
    if artifact_type == THESIS_ENTRY_VERSION:
        return artifact_type, _text(artifact.get("content_hash"), "thesis entry content_hash")
    if artifact_type == ARTIFACT_VERSION:
        return _text(artifact.get("snapshot_id"), "Stage C snapshot_id"), _text(
            artifact.get("content_hash"), "Stage C content_hash"
        )
    type_identifier = {
        "stage_d_buyer_winning_bar.v1": "winning_bar_id",
        "stage_d_local_supplier_judgement.v1": "judgement_id",
        "stage_d_comparative_judgement.v1": "judgement_id",
        "stage_d_neutral_verdict.v1": "verdict_id",
        "seat2_commercial_selection.v1": "selection_id",
        "pursuit_case.v1": "pursuit_case_id",
        "writer_view.v1": "writer_view_id",
        "hook_view.v1": "hook_view_id",
        "card_draft.v1": "card_id",
        "hook_draft.v1": "hook_id",
        "card_hook_critic_report.v1": "critic_id",
    }.get(artifact_type)
    if type_identifier and artifact.get(type_identifier):
        return str(artifact[type_identifier]), str(artifact.get("content_hash") or _hash(artifact, 64))
    identifiers = (
        "handoff_id", "evaluation_hash", "assessment_id", "winning_bar_id",
        "judgement_id", "verdict_id", "selection_id", "pursuit_case_id",
        "writer_view_id", "card_id", "critic_id", "receipt_id", "artifact_id",
    )
    artifact_id = next((str(artifact[key]) for key in identifiers if artifact.get(key)), None)
    if not artifact_id:
        artifact_id = f"{artifact_type}:{_hash(artifact, 16)}"
    content_hash = str(artifact.get("content_hash") or _hash(artifact, 64))
    return artifact_id, content_hash


def build_artifact_ref(artifact_type: str, artifact: Mapping[str, Any]) -> dict[str, str]:
    if not isinstance(artifact, Mapping):
        raise ValueError("canonical artifact must be an object")
    identity, content_hash = _artifact_identity(_text(artifact_type, "artifact_type"), artifact)
    return {"artifact_type": artifact_type, "artifact_id": identity, "content_hash": content_hash}


def _validate_stage_c(stage_c: Mapping[str, Any]) -> None:
    if stage_c.get("artifact_version") != ARTIFACT_VERSION:
        raise ValueError("compiler expected active_board_stage_c.v1")
    payload = copy.deepcopy(dict(stage_c))
    snapshot_id = payload.pop("snapshot_id", None)
    content_hash = payload.pop("content_hash", None)
    expected_hash = _hash(payload, 64)
    expected_snapshot = "ACS-" + _hash(
        [stage_c.get("board_id"), stage_c.get("revision"), stage_c.get("created_at"), expected_hash], 20
    )
    if content_hash != expected_hash or snapshot_id != expected_snapshot:
        raise ValueError("Stage C snapshot hash or identity mismatch")


def _validate_thesis_input(envelope: Mapping[str, Any]) -> None:
    """Dedicated thesis D0 validation; never route this artifact through the
    generic unknown-artifact path."""
    validate_stage_d_thesis_entry(envelope)


def _normalise_artifacts(
    request: Mapping[str, Any], artifacts: Sequence[Mapping[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    validate_operation_request(request)
    if not isinstance(artifacts, Sequence) or isinstance(artifacts, (str, bytes)) or not artifacts:
        raise ValueError("authorised artifacts must be a non-empty list")
    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    actual_refs: list[dict[str, str]] = []
    for entry in artifacts:
        if not isinstance(entry, Mapping):
            raise ValueError("authorised artifact entry must be an object")
        artifact_type = _text(entry.get("artifact_type"), "authorised artifact_type")
        artifact = entry.get("artifact")
        if not isinstance(artifact, Mapping):
            raise ValueError("authorised artifact value must be an object")
        if artifact_type == THESIS_ENTRY_VERSION:
            _validate_thesis_input(artifact)
        if artifact_type == ARTIFACT_VERSION:
            _validate_stage_c(artifact)
        actual_refs.append(build_artifact_ref(artifact_type, artifact))
        result[artifact_type].append(copy.deepcopy(dict(artifact)))
    expected = sorted(request["source_artifacts"], key=lambda item: (item["artifact_type"], item["artifact_id"]))
    actual = sorted(actual_refs, key=lambda item: (item["artifact_type"], item["artifact_id"]))
    if actual != expected:
        raise ValueError("authorised artifacts do not match operation request")
    return dict(result)


def _active(values: Sequence[Mapping[str, Any]], identity_key: str, supersedes_key: str) -> list[dict[str, Any]]:
    displaced = {str(item[supersedes_key]) for item in values if item.get(supersedes_key)}
    return [copy.deepcopy(dict(item)) for item in values if str(item.get(identity_key)) not in displaced]


def _record(
    canonical_id: str,
    object_type: str,
    value: Any,
    *,
    summary: Any | None = None,
    focus: Any | None = None,
    scope_type: str = "artifact",
    scope_id: str = "global",
    roles: Sequence[str] = (),
    protected: bool = False,
    materiality: str = "context",
    temporal_posture: Any | None = None,
    reason: str = "canonical operation context",
) -> dict[str, Any]:
    return {
        "canonical_id": _text(canonical_id, "canonical_id"),
        "object_type": _text(object_type, "object_type"),
        "scope": {"scope_type": scope_type, "scope_id": str(scope_id)},
        "roles": sorted(set(map(str, roles))),
        "protected": bool(protected),
        "materiality": materiality,
        "temporal_posture": copy.deepcopy(temporal_posture),
        "reason": reason,
        "value": copy.deepcopy(value),
        "summary": copy.deepcopy(summary if summary is not None else value),
        "focus": copy.deepcopy(focus if focus is not None else value),
    }


def _comparative_requirement_focus(account: Mapping[str, Any]) -> tuple[bool, list[str]]:
    """Return whether a local account needs deep comparative rendering.

    This is deliberately a projection policy rather than a local-judgement
    validator: it never changes the account's posture or evidence.  The explicit
    frozen-case rows provide the shared comparison geometry; any held positive,
    held contrary, or defined contradiction remains visible even outside them.
    """
    row_id = str(account.get("row_id") or "")
    reasons: list[str] = []
    if row_id in COMPARATIVE_PUBLIC_DIFFERENTIATING_ROW_IDS:
        reasons.append("public_comparative_row")
    if account.get("supporting_ids"):
        reasons.append("held_supporting_evidence")
    if account.get("contrary_ids"):
        reasons.append("held_contrary_evidence")
    if account.get("posture") == "contradicted_on_defined_requirement":
        reasons.append("defined_contradiction")
    return bool(reasons), reasons


def _comparative_local_judgement_summary(value: Mapping[str, Any]) -> dict[str, Any]:
    """Project one immutable local judgement for comparative working memory."""
    summary = {
        key: copy.deepcopy(value.get(key)) for key in (
            "contract_version", "judgement_id", "content_hash", "board_id",
            "stage_c_snapshot_id", "stage_c_content_hash", "stage_c_revision",
            "winning_bar_id", "winning_bar_content_hash", "supplier",
            "overall_posture", "buyer_side_strengths", "buyer_side_weaknesses",
            "risks", "relationship_posture", "trajectory_posture",
            "geography_posture", "scale_posture", "commercial_size_posture",
        ) if key in value
    }
    detailed_accounts: list[dict[str, Any]] = []
    bidder_row_ids: list[str] = []
    bidder_postures: Counter[str] = Counter()
    for raw_account in value.get("requirement_accounts") or []:
        if not isinstance(raw_account, Mapping):
            continue
        account = {
            key: copy.deepcopy(raw_account.get(key)) for key in (
                "row_id", "posture", "statement", "supporting_ids", "contrary_ids",
                "private_confirmation_required",
            ) if key in raw_account
        }
        focused, reasons = _comparative_requirement_focus(raw_account)
        if focused:
            account["comparative_focus_reasons"] = reasons
            detailed_accounts.append(account)
        else:
            bidder_row_ids.append(str(raw_account.get("row_id")))
            bidder_postures[str(raw_account.get("posture") or "unknown")] += 1
    summary["requirement_accounts"] = detailed_accounts
    summary["bidder_confirmation_summary"] = {
        "policy_version": COMPARATIVE_FOCUS_POLICY_VERSION,
        "semantics": _BIDDER_CONFIRMATION_SEMANTICS,
        "row_ids": sorted(bidder_row_ids),
        "row_count": len(bidder_row_ids),
        "posture_counts": dict(sorted(bidder_postures.items())),
    }
    coverage = list(value.get("coverage_limitations") or [])
    reversals = list(value.get("reversal_conditions") or [])
    summary["coverage_limitations"] = coverage[:COMPARATIVE_TEXT_SAMPLE_LIMIT]
    summary["coverage_limitation_count"] = len(coverage)
    summary["reversal_conditions"] = reversals[:COMPARATIVE_TEXT_SAMPLE_LIMIT]
    summary["reversal_condition_count"] = len(reversals)
    return summary


def _bounded_structure_value(value: Any, *, depth: int = 3, list_limit: int = 8, key_limit: int = 24) -> Any:
    """Retain deterministic shape while bounding large evidence-structure branches."""
    if depth < 1:
        if isinstance(value, Mapping):
            return {"available_keys": sorted(map(str, value.keys()))[:key_limit], "truncated": True}
        if isinstance(value, list):
            return {"item_count": len(value), "truncated": True}
        return copy.deepcopy(value)
    if isinstance(value, Mapping):
        keys = sorted(value, key=str)
        result = {
            str(key): _bounded_structure_value(value[key], depth=depth - 1, list_limit=list_limit, key_limit=key_limit)
            for key in keys[:key_limit]
        }
        if len(keys) > key_limit:
            result["_omitted_key_count"] = len(keys) - key_limit
        return result
    if isinstance(value, list):
        result = [
            _bounded_structure_value(item, depth=depth - 1, list_limit=list_limit, key_limit=key_limit)
            for item in value[:list_limit]
        ]
        if len(value) > list_limit:
            result.append({"_omitted_item_count": len(value) - list_limit})
        return result
    return copy.deepcopy(value)


def _registration_focus(item: Mapping[str, Any]) -> dict[str, Any]:
    computed = item.get("computed_values") or {}
    services = list(computed.get("active_services") or [])
    class_counts = Counter(str(service.get("service_class") or "unknown") for service in services)
    type_counts = Counter(str(service.get("service_type") or "unknown") for service in services)
    grade_values: list[int] = []
    grade_labels_by_value: dict[int, set[str]] = defaultdict(set)
    below_good = []
    below_adequate = []
    report_dates = []
    for service in services:
        assessed = [
            int(value) for value in service.get("assessed_grade_values") or []
            if isinstance(value, (int, float)) and int(value) > 0
        ]
        grade_values.extend(assessed)
        for grade in service.get("current_grades") or []:
            value = grade.get("grade_value")
            label = str(grade.get("grade_label") or "").strip()
            if isinstance(value, (int, float)) and int(value) > 0 and label:
                grade_labels_by_value[int(value)].add(label)
        if assessed and min(assessed) < 4:
            below_good.append({
                "name": service.get("name"), "service_type": service.get("service_type"),
                "minimum_assessed_grade": min(assessed), "latest_report_date": service.get("latest_report_date"),
                "care_service_number": service.get("care_service_number"),
            })
        if assessed and min(assessed) < 3:
            below_adequate.append({
                "name": service.get("name"), "service_type": service.get("service_type"),
                "minimum_assessed_grade": min(assessed), "latest_report_date": service.get("latest_report_date"),
                "care_service_number": service.get("care_service_number"),
            })
        if service.get("latest_report_date"):
            report_dates.append(str(service["latest_report_date"]))
    relevant = [
        service for service in services
        if str(service.get("service_class") or "") in {"housing_support", "care_at_home"}
    ]
    examples = [
        {
            "name": service.get("name"), "service_class": service.get("service_class"),
            "service_type": service.get("service_type"),
            "assessed_grade_values": service.get("assessed_grade_values") or [],
            "latest_report_date": service.get("latest_report_date"),
            "care_service_number": service.get("care_service_number"),
        }
        for service in relevant[:8]
    ]
    return {
        "structure_id": item.get("structure_id"), "structure_type": item.get("structure_type"),
        "subjects": item.get("subjects"), "provider_number": computed.get("provider_number"),
        "provider_names": computed.get("provider_names") or [], "observed_at": computed.get("observed_at"),
        "active_service_count": len(services), "active_service_class_counts": dict(sorted(class_counts.items())),
        "active_service_type_counts": dict(sorted(type_counts.items())),
        "assessed_grade_count": len(grade_values),
        "minimum_assessed_grade": min(grade_values) if grade_values else None,
        "assessed_grade_labels_by_value": {
            str(value): sorted(labels) for value, labels in sorted(grade_labels_by_value.items())
        },
        "services_below_adequate_count": len(below_adequate),
        "services_below_adequate": below_adequate[:8],
        "services_below_good_count": len(below_good), "services_below_good": below_good[:8],
        "latest_report_date_range": [min(report_dates), max(report_dates)] if report_dates else None,
        "relevant_service_examples": examples,
        "coverage": item.get("coverage") or {}, "temporal_bounds": item.get("temporal_bounds"),
        "input_evidence_count": len(item.get("input_evidence_ids") or []),
        "input_evidence_sample": list(item.get("input_evidence_ids") or [])[:8],
    }


def _event_projection(event: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: copy.deepcopy(event.get(key)) for key in (
            "event_id", "episode_id", "title", "buyer", "buyer_id", "award_date",
            "contract_start", "contract_end", "cpvs", "value", "value_kind",
            "framework_status", "classification_family", "ocid",
        ) if key in event
    }


def _evidence_structure_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    """Create a task-usable deterministic evidence structure, not a key manifest.

    Generic recursive truncation is safe for storage but cognitively poor: it can
    preserve that a relationship object has keys while dropping the one same-buyer
    episode that changes its meaning.  These projections retain the load-bearing
    coordinates and an explicit interpretation boundary without creating a new fact.
    """
    structure_type = str(item.get("structure_type") or "unknown")
    computed = item.get("computed_values") or {}
    base = {
        "structure_id": item.get("structure_id"),
        "structure_type": structure_type,
        "scope": item.get("scope"),
        "subjects": copy.deepcopy(item.get("subjects") or {}),
        "input_evidence_count": len(item.get("input_evidence_ids") or []),
        "input_evidence_sample": list(item.get("input_evidence_ids") or [])[:8],
        "coverage": _bounded_structure_value(item.get("coverage") or {}, depth=3),
        "temporal_posture": copy.deepcopy(item.get("temporal_posture")),
    }
    if structure_type == "registration_profile":
        return _registration_focus(item)
    if structure_type in {
        "official_register_receipt_profile", "official_register_coverage_receipt_profile",
    }:
        return {
            **base,
            "computed_values": copy.deepcopy(computed),
            "interpretation_boundary": (
                "A recorded official-register provider establishes current authoritative "
                "register presence and the recorded active-service counts at the receipt "
                "time. It does not establish service relevance, grades, formal requirement "
                "satisfaction, delivery quality or capability. Ambiguous or no-match receipts "
                "are source-coverage evidence only and are not supplier absence."
            ),
        }
    if structure_type == "website_capability_portfolio":
        return {
            **base,
            "computed_values": copy.deepcopy(computed),
            "interpretation_boundary": (
                "Supplier-described current activity is distinct from official appointment, "
                "registration, delivery-quality and formal requirement evidence. The explicit "
                "distinct_qualifying_example_count controls any two-example inference."
            ),
        }
    if structure_type == "service_example_set":
        services = [
            {"service_id": value.get("service_id"), "service_name": value.get("service_name"),
             "evidence_ids": list(value.get("evidence_ids") or [])}
            for value in computed.get("services") or []
        ]
        return {
            **base,
            "computed_values": {
                "recorded_service_count": computed.get("recorded_service_count"),
                "services": services,
                "counsel_selected_evidence_ids": list(computed.get("counsel_selected_evidence_ids") or []),
            },
            "interpretation_boundary": (
                "This structure records distinct named service identities only. It does not by "
                "itself establish that either service is a qualifying example, direct delivery, "
                "or satisfaction of a formal requirement."
            ),
        }
    if structure_type == "award_relationship_value_temporal_profile":
        classifications = {}
        for family, payload in (computed.get("classification_and_appointments") or {}).items():
            classifications[str(family)] = {
                "recorded_event_count": payload.get("recorded_event_count"),
                "recorded_episode_ids": (
                    list(payload.get("recorded_episode_ids") or []) if family != "overall" else []
                ),
                "service_proximity": payload.get("service_proximity"),
                "events": [_event_projection(value) for value in (
                    (payload.get("events") or [])[:2 if family == "overall" else 4]
                )],
            }
        relationships = list((computed.get("relationship_chronology") or {}).get("relationships") or [])
        this_buyer = [
            copy.deepcopy(value) for value in relationships if value.get("buyer_proximity") == "this"
        ]
        repeated = [
            copy.deepcopy(value) for value in relationships
            if int(value.get("recorded_episode_count") or 0) > 1
        ]
        return {
            **base,
            "computed_values": {
                "as_of": computed.get("as_of"),
                "classification_and_appointments": classifications,
                "this_buyer_relationships": this_buyer,
                "repeated_other_buyer_relationships": [
                    {
                        "buyer": value.get("buyer"), "buyer_id": value.get("buyer_id"),
                        "recorded_episode_count": value.get("recorded_episode_count"),
                        "award_dates": list(value.get("award_dates") or [])[-3:],
                        "buyer_proximity": value.get("buyer_proximity"),
                    }
                    for value in repeated[:4]
                ],
                "relationship_count": len(relationships),
                "value_windows": _bounded_structure_value(computed.get("value_windows") or {}, depth=3),
                "lot_and_framework_caveats": copy.deepcopy(computed.get("lot_and_framework_caveats") or {}),
            },
            "interpretation_boundary": (
                "Appointments record buyer selection at the award date. Award dates are not "
                "contract start/end dates; classification is not exact delivery scope; repeat "
                "appointments are relationship evidence, not independent performance proof."
            ),
        }
    if structure_type in {"cpv_appointment_history", "appointment_sequence"}:
        episodes = computed.get("episodes") or []
        return {
            **base,
            "computed_values": {
                key: copy.deepcopy(computed.get(key)) for key in (
                    "exact_primary_cpv", "eligible_episode_count", "episode_count",
                    "first_award_date", "latest_award_date", "trajectory",
                ) if key in computed
            } | {"episodes": [_bounded_structure_value(value, depth=3) for value in episodes[:5]]},
            "interpretation_boundary": "CPV appointment history is historical classification and selection evidence, not delivery proof.",
        }
    if structure_type == "relationship_chronology":
        return {
            **base,
            "computed_values": copy.deepcopy(computed),
            "interpretation_boundary": "Buyer relationship history remains service-relative and does not prove delivery quality.",
        }
    if structure_type == "delivery_geography_evidence_profile":
        return {
            **base,
            "computed_values": {
                "explicit_delivery_locations": copy.deepcopy(computed.get("explicit_delivery_locations") or []),
                "organisational_presence": copy.deepcopy(computed.get("organisational_presence") or []),
                "buyer_location_used_as_delivery_evidence": computed.get("buyer_location_used_as_delivery_evidence"),
                "office_presence_used_as_delivery_evidence": computed.get("office_presence_used_as_delivery_evidence"),
                "geography_inference_performed": computed.get("geography_inference_performed"),
                "appointment_buyer_context": _bounded_structure_value(
                    computed.get("appointment_buyer_context") or [], depth=3, list_limit=6
                ),
            },
            "interpretation_boundary": "Buyer and office locations are not demonstrated delivery footprint.",
        }
    if structure_type == "source_coverage_profile":
        return {
            **base,
            "computed_values": {
                key: _bounded_structure_value(computed.get(key), depth=3, list_limit=5)
                for key in (
                    "identity", "identity_anchor_status", "cached_pack", "cached_website",
                    "reusable_evidence", "official_register", "supplier_site",
                ) if key in computed
            },
            "interpretation_boundary": "Unavailable or uninspected sources qualify coverage; they are not negative supplier evidence.",
        }
    if structure_type == "temporal_evidence_profile":
        return {
            **base,
            "computed_values": _bounded_structure_value(computed, depth=4, list_limit=8),
            "interpretation_boundary": "Award-date coverage remains distinct from contract-period and current-capability evidence.",
        }
    return {**base, "computed_values": _bounded_structure_value(computed, depth=3, list_limit=8)}


def _subject_supplier_id(item: Mapping[str, Any]) -> int | None:
    subjects = item.get("subjects") or {}
    for key in ("supplier_id", "supplier"):
        value = subjects.get(key)
        if isinstance(value, Mapping):
            value = value.get("supplier_id")
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                return None
    return None


def _subject_row_ids(item: Mapping[str, Any]) -> list[str]:
    subjects = item.get("subjects") or {}
    values = item.get("requirement_row_ids") or subjects.get("requirement_row_ids") or []
    if subjects.get("row_id"):
        values = list(values) + [subjects["row_id"]]
    return sorted(set(map(str, values)))


def _stage_c_catalogue(stage_c: Mapping[str, Any]) -> list[dict[str, Any]]:
    _validate_stage_c(stage_c)
    records: list[dict[str, Any]] = []
    state = stage_c.get("investigation_state") or {}
    field = stage_c.get("field_state") or {}
    opportunity = stage_c.get("opportunity") or {}
    board_id = str(stage_c.get("board_id"))

    records.append(_record(
        f"opportunity:{opportunity.get('ocid') or board_id}", "opportunity_orientation", opportunity,
        scope_type="opportunity", scope_id=str(opportunity.get("ocid") or board_id),
        roles=("orientation", "buyer_context"), protected=True, materiality="load_bearing",
        reason="authoritative opportunity orientation",
    ))

    buyer_items = list((stage_c.get("buyer_frame") or {}).get("items") or [])
    buyer_summary = {
        "schema": (stage_c.get("buyer_frame") or {}).get("schema"),
        "buyer_first": (stage_c.get("buyer_frame") or {}).get("buyer_first"),
        "interpretation_status": (stage_c.get("buyer_frame") or {}).get("interpretation_status"),
        "item_count": len(buyer_items),
        "counts_by_type": (stage_c.get("buyer_frame") or {}).get("counts_by_type") or {},
        "load_bearing_item_ids": [
            item.get("buyer_frame_id") for item in buyer_items if item.get("materiality") == "load_bearing"
        ],
    }
    records.append(_record(
        "buyer_frame:overview", "buyer_frame_overview", buyer_summary,
        scope_type="buyer", scope_id=str(opportunity.get("buyer_id") or "buyer"),
        roles=("orientation", "buyer_context", "sufficiency"), protected=True,
        materiality="load_bearing", reason="compact buyer-frame orientation",
    ))
    for item in buyer_items:
        item_id = str(item.get("buyer_frame_id") or _hash(item, 16))
        is_load = item.get("materiality") == "load_bearing"
        item_summary = {
            key: item.get(key) for key in (
                "buyer_frame_id", "item_type", "proposition", "materiality",
                "resolution_status", "requirement_row_ids", "evidence_ids",
                "source_ids", "temporal_posture", "confidence",
            ) if key in item
        }
        records.append(_record(
            item_id, "buyer_frame_item", item, summary=item_summary,
            scope_type="buyer", scope_id=str(opportunity.get("buyer_id") or "buyer"),
            roles=("buyer_context", "requirement_context"), protected=is_load,
            materiality="load_bearing" if is_load else "context",
            temporal_posture=item.get("temporal_posture"),
            reason="typed buyer-frame proposition",
        ))

    suppliers = list(field.get("suppliers") or [])
    supplier_overview = []
    for supplier in suppliers:
        summary = {
            key: supplier.get(key) for key in (
                "supplier_id", "name", "identity_anchor_status", "identity_binding_state",
                "identity_attribution_safe", "capability_state", "unknown_requirement_count",
                "active_understanding_ids", "website", "company_number",
            ) if key in supplier
        }
        supplier_overview.append(summary)
        records.append(_record(
            f"supplier:{supplier.get('supplier_id')}", "supplier_state", supplier,
            summary=summary, scope_type="supplier", scope_id=str(supplier.get("supplier_id")),
            roles=("field_context", "supplier_context"), protected=False,
            reason="frozen supplier state and identity boundary",
        ))
    records.append(_record(
        "field:suppliers", "frozen_field_overview",
        {"supplier_count": len(suppliers), "suppliers": supplier_overview},
        scope_type="field", scope_id="frozen_field", roles=("orientation", "field_context", "sufficiency"),
        protected=True, materiality="load_bearing", reason="complete frozen-field orientation",
    ))

    rows = list(field.get("requirement_rows") or [])
    row_summaries = []
    for row in rows:
        cells = row.get("cells") or {}
        status_counts = Counter(str(cell.get("status") or "unknown") for cell in cells.values())
        summary = {
            "row_id": row.get("row_id"), "label": row.get("label") or row.get("requirement"),
            "mandatory": bool(row.get("mandatory")), "status_counts": dict(sorted(status_counts.items())),
            "supplier_count": len(cells), "satisfaction_routes": row.get("satisfaction_routes") or [],
            "evidence_bar": row.get("evidence_bar"),
        }
        row_summaries.append(summary)
        records.append(_record(
            str(row.get("row_id")), "requirement_state", row, summary=summary,
            scope_type="requirement", scope_id=str(row.get("row_id")),
            roles=("requirement_context", "sufficiency"), protected=bool(row.get("mandatory")),
            materiality="load_bearing" if row.get("mandatory") else "material",
            reason="complete requirement state with field status counts",
        ))
    records.append(_record(
        "field:requirements", "requirement_field_overview",
        {"requirement_count": len(rows), "rows": [
            {
                "row_id": value["row_id"], "label": value["label"],
                "mandatory": value["mandatory"], "status_counts": value["status_counts"],
            }
            for value in row_summaries
        ]},
        scope_type="field", scope_id="requirements", roles=("orientation", "requirement_context", "sufficiency"),
        protected=True, materiality="load_bearing", reason="compact requirement-field orientation",
    ))

    understandings = _active(state.get("board_understandings") or [], "understanding_id", "supersedes_understanding_id")
    for item in understandings:
        canonical_id = str(item.get("understanding_id"))
        supplier_id = _subject_supplier_id(item)
        scope = str(item.get("scope") or "understanding")
        scope_type = "supplier" if supplier_id is not None else ("field" if scope in {"comparative_field", "opportunity"} else "understanding")
        scope_id = str(supplier_id) if supplier_id is not None else scope
        contrary = bool(item.get("contrary_evidence_ids") or item.get("understanding_type") == "evidence_conflict")
        local_account = item.get("understanding_type") == "field_pattern" and supplier_id is not None
        field_account = scope in {"comparative_field", "opportunity"}
        coverage_context = item.get("coverage_context") or {}
        coverage_summary = {
            key: coverage_context.get(key) for key in (
                "coverage_qualification", "identity_anchor_counts", "source_coverage_state",
                "source_families_attempted", "source_families_exhausted",
            ) if key in coverage_context
        }
        if field_account and coverage_context.get("observations"):
            coverage_summary["observation_summaries"] = [
                {
                    key: observation.get(key) for key in (
                        "observation_type", "statement", "coverage_boundary", "supplier_ids",
                    ) if key in observation
                }
                for observation in coverage_context["observations"]
            ]
        summary = {
            key: item.get(key) for key in (
                "understanding_id", "scope", "understanding_type", "statement",
                "epistemic_status", "material_effect", "supporting_structure_ids",
                "supporting_understanding_ids", "contrary_evidence_ids", "missing_evidence",
                "temporal_posture", "subjects",
            )
        }
        summary["coverage_context"] = coverage_summary
        records.append(_record(
            canonical_id, "board_understanding", item, summary=summary,
            scope_type=scope_type, scope_id=scope_id,
            roles=("understanding",) + (("local_supplier_account",) if local_account else ()) + (("field_understanding",) if field_account else ()),
            protected=contrary or local_account or field_account,
            materiality="load_bearing" if local_account or field_account or contrary else str(item.get("material_effect") or "material"),
            temporal_posture=item.get("temporal_posture"),
            reason="active board understanding with evidence and contrary dependencies",
        ))

    structures = list(state.get("evidence_structures") or [])
    structure_type_counts = Counter(str(item.get("structure_type") or "unknown") for item in structures)
    records.append(_record(
        "evidence_structures:inventory", "evidence_structure_inventory",
        {"structure_count": len(structures), "counts_by_type": dict(sorted(structure_type_counts.items()))},
        scope_type="field", scope_id="evidence_structures", roles=("coverage", "sufficiency"),
        protected=True, materiality="material", reason="coverage inventory of deterministic evidence structures",
    ))
    for item in structures:
        canonical_id = str(item.get("structure_id"))
        supplier_id = _subject_supplier_id(item)
        row_ids = _subject_row_ids(item)
        structure_type = str(item.get("structure_type") or "unknown")
        provenance = structure_type in {"opportunity_provenance", "identity_evidence_structure"}
        coverage = "coverage" in structure_type or bool(item.get("coverage"))
        summary = _evidence_structure_summary(item)
        focus_projection = (
            _registration_focus(item) if structure_type == "registration_profile"
            else {**summary, "computed_values": _bounded_structure_value(item.get("computed_values"), depth=4, list_limit=12)}
        )
        records.append(_record(
            canonical_id, "evidence_structure", item, summary=summary, focus=focus_projection,
            scope_type="supplier" if supplier_id is not None else ("requirement" if row_ids else "field"),
            scope_id=str(supplier_id) if supplier_id is not None else (row_ids[0] if len(row_ids) == 1 else structure_type),
            roles=("evidence_structure",) + (("provenance",) if provenance else ()) + (("coverage",) if coverage else ()),
            # Individual coverage-bearing structures remain canonical and reachable,
            # but are not globally non-omissible.  The protected coverage inventory
            # and comparative coverage profile carry the initial-map boundary.
            protected=provenance, materiality="load_bearing" if provenance else "context",
            temporal_posture=item.get("temporal_posture"),
            reason="deterministic evidence structure; full object is expandable",
        ))

    # Official-register transitions intentionally persist source receipts without
    # interpreting service relevance.  They are nevertheless canonical held evidence
    # and must not disappear merely because no later board understanding projected them
    # into an evidence structure.  Compile a lossless, typed view projection here.
    official_register_receipts = [
        item for item in state.get("receipts") or []
        if item.get("contract_version") == "stage_c_official_register_supplier_receipt.v2"
        and item.get("receipt_id") and item.get("supplier_id") is not None
    ]
    for receipt in official_register_receipts:
        provider = receipt.get("provider_register") or {}
        discovery = receipt.get("discovery") or {}
        structure_type = (
            "official_register_receipt_profile"
            if receipt.get("terminal_status") == "register_recorded"
            else "official_register_coverage_receipt_profile"
        )
        projection = {
            "contract_version": "compiler_official_register_receipt_projection.v1",
            "structure_id": str(receipt["receipt_id"]),
            "structure_type": structure_type,
            "scope": "supplier",
            "subjects": {
                "supplier": {
                    "supplier_id": int(receipt["supplier_id"]),
                    "name": (receipt.get("supplier_anchor") or {}).get("name_original"),
                }
            },
            "computed_values": {
                "terminal_status": receipt.get("terminal_status"),
                "source_route": receipt.get("source_route"),
                "assessment_posture": receipt.get("assessment_posture"),
                "discovery_status": discovery.get("status"),
                "identity_rule": discovery.get("identity_rule"),
                "provider_number": provider.get("provider_number"),
                "provider_name_original": provider.get("provider_name_original"),
                "register_receipt_id": provider.get("register_receipt_id"),
                "active_service_counts": copy.deepcopy(provider.get("counts") or {}),
                "requirement_row_ids": list(receipt.get("requirement_row_ids") or []),
            },
            "coverage": {
                "discovery": copy.deepcopy(discovery.get("coverage") or {}),
                "register_recorded": receipt.get("terminal_status") == "register_recorded",
                "persisted_graph_lineage": bool(receipt.get("persisted_graph_lineage")),
            },
            "temporal_posture": None,
            "source_receipt": copy.deepcopy(receipt),
        }
        summary = _evidence_structure_summary(projection)
        records.append(_record(
            str(receipt["receipt_id"]), "evidence_structure", projection,
            summary=summary, focus=summary,
            scope_type="supplier", scope_id=str(receipt["supplier_id"]),
            roles=("evidence_structure", "coverage"), protected=False,
            materiality="load_bearing" if receipt.get("terminal_status") == "register_recorded" else "material",
            reason="typed deterministic projection of a canonical official-register source receipt",
        ))

    gaps = list(state.get("material_gaps") or [])
    gap_postures = Counter(str(item.get("investigation_posture") or item.get("status") or "unknown") for item in gaps)
    gap_materiality = Counter(str(item.get("materiality") or "unknown") for item in gaps)
    records.append(_record(
        "material_gaps:inventory", "material_gap_inventory",
        {
            "gap_count": len(gaps), "counts_by_posture": dict(sorted(gap_postures.items())),
            "counts_by_materiality": dict(sorted(gap_materiality.items())),
            "inventory_receipt": {
                key: (state.get("material_gap_inventory_receipt") or {}).get(key)
                for key in ("receipt_id", "contract_version", "gap_count", "critical_gap_count", "private_gap_count")
                if key in (state.get("material_gap_inventory_receipt") or {})
            },
        },
        scope_type="field", scope_id="material_gaps", roles=("uncertainty", "sufficiency"),
        protected=True, materiality="load_bearing", reason="classified residual-gap inventory",
    ))
    for item in gaps:
        gap_id = str(item.get("gap_id"))
        coordinates = item.get("coordinates") or {}
        supplier_id = item.get("supplier_id") if item.get("supplier_id") is not None else coordinates.get("supplier_id")
        row_id = item.get("row_id") or coordinates.get("row_id")
        scope_type = "supplier" if supplier_id is not None else ("requirement" if row_id else "field")
        scope_id = str(supplier_id if supplier_id is not None else row_id or "material_gaps")
        records.append(_record(
            gap_id, "material_gap", item,
            scope_type=scope_type, scope_id=scope_id, roles=("uncertainty",),
            protected=str(item.get("materiality") or "").casefold() in {"critical", "load_bearing"},
            materiality=str(item.get("materiality") or "material"),
            reason="typed residual gap; unknown remains distinct from failure",
        ))

    downstream = list(state.get("downstream_questions") or [])
    question_types = Counter(str(item.get("question_type") or item.get("question_kind") or "unknown") for item in downstream)
    records.append(_record(
        "downstream_questions:inventory", "downstream_question_inventory",
        {"question_count": len(downstream), "counts_by_type": dict(sorted(question_types.items()))},
        scope_type="field", scope_id="downstream_questions", roles=("uncertainty", "sufficiency"),
        protected=True, materiality="material", reason="private and downstream confirmation-question inventory",
    ))

    uncertainty_history = list(state.get("uncertainties") or [])
    uncertainties = _active(uncertainty_history, "question_id", "supersedes_question_id")
    for item in uncertainties:
        question_id = str(item.get("question_id"))
        supplier_ids = list(map(str, item.get("supplier_ids") or []))
        row_ids = list(map(str, item.get("requirement_row_ids") or []))
        summary = {
            key: item.get(key) for key in (
                "question_id", "question", "why_material", "proof_test", "status",
                "current_posture", "priority", "expected_decision_value", "estimated_cost",
                "supplier_ids", "requirement_row_ids", "buyer_frame_ids", "acceptable_evidence",
                "possible_answer_effects", "coverage", "linked_understanding_ids",
            ) if key in item
        }
        records.append(_record(
            question_id, "investigation_question", item, summary=summary,
            scope_type="supplier" if len(supplier_ids) == 1 else ("requirement" if len(row_ids) == 1 else "field"),
            scope_id=supplier_ids[0] if len(supplier_ids) == 1 else (row_ids[0] if len(row_ids) == 1 else "investigation"),
            roles=("uncertainty", "investigation_focus"), protected=False,
            materiality="material", reason="first-class active investigation question",
        ))

    comparative_coverage = field.get("comparative_coverage") or {}
    records.append(_record(
        "field:comparative_coverage", "comparative_coverage", comparative_coverage,
        scope_type="field", scope_id="coverage", roles=("coverage", "sufficiency", "field_context"),
        protected=True, materiality="load_bearing", reason="field comparison must remain coverage-qualified",
    ))
    website_known = int(((comparative_coverage.get("website") or {}).get("known") or 0))
    website_structure_count = int(structure_type_counts.get("website_capability_portfolio") or 0)
    if website_structure_count > website_known:
        records.append(_record(
            "compiler:coverage_website_structure_divergence",
            "compiler_consistency_warning",
            {
                "warning_type": "coverage_projection_below_held_structure_count",
                "coverage_metric": "website.known",
                "coverage_metric_value": website_known,
                "held_structure_type": "website_capability_portfolio",
                "held_structure_count": website_structure_count,
                "interpretation_boundary": (
                    "The comparative coverage projection and held evidence-structure inventory "
                    "use different or stale measurement surfaces. The zero website-known metric "
                    "must not be interpreted as universal absence while a held website capability "
                    "portfolio remains in canonical state."
                ),
            },
            scope_type="field", scope_id="coverage_consistency",
            roles=("coverage", "conflict", "field_context"), protected=True,
            materiality="load_bearing",
            reason="protected cross-surface consistency warning prevents universal absence inference",
        ))
    records.append(_record(
        "stage_c:terminal_state", "stage_c_terminal_state", stage_c.get("terminal_state") or {},
        scope_type="field", scope_id="terminal", roles=("orientation", "sufficiency"),
        protected=True, materiality="load_bearing", reason="frozen Stage C readiness and unresolved state",
    ))
    tasks = list(state.get("research_tasks") or [])
    receipts = list(state.get("receipts") or [])
    for item in tasks:
        task_id = str(item.get("task_id"))
        supplier_ids = list(map(str, item.get("supplier_ids") or []))
        row_ids = list(map(str, item.get("requirement_row_ids") or []))
        summary = {
            key: item.get(key) for key in (
                "task_id", "uncertainty_id", "question", "proof_test", "status",
                "expected_decision_effect", "supplier_ids", "requirement_row_ids",
                "buyer_frame_ids", "source_order", "completion_disposition", "guard_status",
                "task_kind", "continuation_id", "return_request_id", "completion_outcome",
            ) if key in item
        }
        records.append(_record(
            task_id, "research_task", item, summary=summary,
            scope_type="supplier" if len(supplier_ids) == 1 else ("requirement" if len(row_ids) == 1 else "field"),
            scope_id=supplier_ids[0] if len(supplier_ids) == 1 else (row_ids[0] if len(row_ids) == 1 else "investigation"),
            roles=("investigation_focus", "trail"), protected=False,
            materiality="material", reason="bounded research task and proof contract",
        ))
    d0_route_questions = []
    for item in uncertainty_history:
        coverage = item.get("coverage") or {}
        if not item.get("buyer_frame_ids") or not (
            coverage.get("route_executed") or coverage.get("completion_reason")
        ):
            continue
        d0_route_questions.append({
            "question_id": item.get("question_id"),
            "question": item.get("question"),
            "buyer_frame_ids": list(item.get("buyer_frame_ids") or []),
            "attempt_ids": list(item.get("attempt_ids") or []),
            "current_posture": item.get("current_posture"),
            "coverage": copy.deepcopy(coverage),
            "estimated_cost": item.get("estimated_cost"),
        })
    d0_route_tasks = [
        {
            key: item.get(key) for key in (
                "task_id", "question", "buyer_frame_ids", "source_route", "status",
                "stop_condition", "completed_in_revision", "guard_status",
                "task_kind", "continuation_id", "return_request_id", "completion_outcome",
            ) if key in item
        }
        for item in tasks if item.get("buyer_frame_ids")
    ]
    continuation_contracts = {
        "stage_c_stage_d_return_collection_rejection.v1",
        "stage_c_continuation_source_receipt.v1",
        "stage_c_continuation_coverage_receipt.v1",
        "stage_c_continuation_result_receipt.v1",
    }
    continuation_receipts = [
        {
            key: copy.deepcopy(item.get(key)) for key in (
                "receipt_id", "contract_version", "continuation_id", "task_id",
                "return_request_id", "status", "state", "summary", "coverage_state",
                "detail", "actual_resources", "rejection_reasons", "evidence_admitted",
                "understanding_admitted", "requirement_cell_transition", "created_at",
            ) if key in item
        }
        for item in receipts if item.get("contract_version") in continuation_contracts
    ]
    continuations = [
        {
            key: copy.deepcopy(item.get(key)) for key in (
                "continuation_id", "request_id", "assessment_id", "handoff_id", "status",
                "missing_proposition", "coordinates", "permitted_route",
                "route_resource_ceiling", "closed_by_result_receipt_id", "created_at",
            ) if key in item
        }
        for item in state.get("stage_d_continuations") or []
    ]
    provenance_boundaries = [
        {
            "receipt_id": item.get("receipt_id"),
            "authoritative_enrichment_status": item.get("authoritative_enrichment_status"),
            "coverage_boundary": item.get("coverage_boundary"),
            "attachments": copy.deepcopy(item.get("attachments") or {}),
            "blocked_route_receipt_ids": list(item.get("blocked_route_receipt_ids") or []),
        }
        for item in receipts
        if item.get("contract_version") == "stage_c_opportunity_provenance_status.v1"
    ]
    records.append(_record(
        "investigation:d0_route_state", "stage_d0_route_state",
        {
            "buyer_frame_route_questions": d0_route_questions,
            "buyer_frame_route_tasks": d0_route_tasks,
            "opportunity_provenance_boundaries": provenance_boundaries,
            "stage_d_continuations": continuations,
            "continuation_receipts": continuation_receipts,
        },
        scope_type="field", scope_id="d0_routes", roles=("trail", "sufficiency"),
        protected=True, materiality="load_bearing",
        reason="D0 must see completed, exhausted and blocked routes before returning a question",
    ))
    records.append(_record(
        "investigation:route_summary", "investigation_route_summary",
        {
            "task_count": len(tasks), "task_status_counts": dict(sorted(Counter(str(item.get("status") or "unknown") for item in tasks).items())),
            "receipt_count": len(receipts),
            "receipt_contract_counts": dict(sorted(Counter(str(item.get("contract_version") or "unknown") for item in receipts).items())),
            "budgets": state.get("budgets") or {},
        },
        scope_type="field", scope_id="trail", roles=("trail", "sufficiency"),
        protected=True, materiality="material", reason="bounded route, coverage and budget summary",
    ))
    return records


def _thesis_input_catalogue(envelope: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Orientation-only D0 catalogue for the thesis-native entry seam."""
    _validate_thesis_input(envelope)
    receipt = envelope.get("thesis_readiness_receipt") or {}
    cohort = list(envelope.get("frozen_cohort") or [])
    rows = list(envelope.get("requirement_rows") or [])
    buyer_frame = envelope.get("buyer_frame_orientation") or {}
    reconciliation = envelope.get("reconciliation_receipts") or {}
    digest = str(envelope.get("content_hash"))
    records = [
        _record(
            f"thesis_entry:{digest}", "thesis_stage_d_input_overview",
            {"content_hash": digest, "projection_hash": envelope.get("projection_hash"),
             "allowed_stage_d_outcomes": envelope.get("allowed_stage_d_outcomes")},
            scope_type="field", scope_id="frozen_field",
            roles=("orientation", "thesis_d0"), protected=True, materiality="load_bearing",
            reason="thesis-native Stage D0 entry orientation",
        ),
        _record(
            "thesis_readiness:summary", "thesis_readiness_receipt_summary",
            {key: receipt.get(key) for key in ("receipt_hash", "outcome", "ready_for_stage_d", "gaps")},
            scope_type="field", scope_id="frozen_field",
            roles=("orientation", "sufficiency", "thesis_d0"), protected=True,
            materiality="load_bearing", reason="readiness receipt and named gaps",
        ),
        _record(
            "thesis_cohort:overview", "frozen_cohort_overview",
            {"supplier_count": len(cohort), "suppliers": cohort},
            scope_type="field", scope_id="frozen_field",
            roles=("orientation", "sufficiency", "thesis_d0"), protected=True,
            materiality="load_bearing", reason="ordered frozen thesis cohort",
        ),
        _record(
            "thesis_requirements:overview", "requirement_overview",
            {"requirement_count": len(rows), "row_ids": [row.get("row_id") for row in rows]},
            scope_type="field", scope_id="requirements",
            roles=("orientation", "requirement_context", "thesis_d0"), protected=True,
            materiality="load_bearing", reason="lineage-bound full requirement rows",
        ),
        _record(
            "thesis_buyer_frame:overview", "buyer_frame_overview",
            {"schema": buyer_frame.get("schema"), "item_count": len(buyer_frame.get("items") or []),
             "counts_by_type": buyer_frame.get("counts_by_type") or {},
             "interpretation_status": buyer_frame.get("interpretation_status")},
            scope_type="buyer", scope_id="buyer",
            roles=("orientation", "buyer_context", "thesis_d0"), protected=True,
            materiality="load_bearing", reason="Stage-B-derived buyer-frame orientation",
        ),
        _record(
            "thesis_reconciliation:receipts", "set_reconciliation_receipts",
            reconciliation,
            scope_type="field", scope_id="frozen_field",
            roles=("orientation", "sufficiency", "thesis_d0"), protected=True,
            materiality="load_bearing", reason="complete inclusion and omission accounting",
        ),
    ]
    return records


def build_canonical_catalogue(
    request: Mapping[str, Any], artifacts: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    grouped = _normalise_artifacts(request, artifacts)
    records: list[dict[str, Any]] = []
    for artifact_type, values in grouped.items():
        if artifact_type == THESIS_ENTRY_VERSION:
            for value in values:
                records.extend(_thesis_input_catalogue(value))
            continue
        if artifact_type == ARTIFACT_VERSION:
            for value in values:
                records.extend(_stage_c_catalogue(value))
        else:
            for value in values:
                artifact_id, _ = _artifact_identity(artifact_type, value)
                if artifact_type == "stage_c_stage_d_handoff.v2":
                    summary = {
                        key: value.get(key) for key in (
                            "handoff_id", "stage_c_snapshot_id", "stage_c_content_hash",
                            "stage_c_revision", "stage_d_assessable", "stage_d_judgement_ready",
                            "allowed_stage_d_outcomes", "formal_buyer_judgement_included",
                        ) if key in value
                    }
                elif artifact_type == "stage_c_stop_readiness.v2":
                    def check_summary(values: Any) -> list[dict[str, Any]]:
                        if isinstance(values, Mapping):
                            return [
                                {"check_id": str(key), "passed": bool(item)}
                                for key, item in sorted(values.items())
                            ]
                        return [
                            {
                                key: item.get(key) for key in (
                                    "check_id", "name", "status", "passed", "reason", "materiality",
                                ) if key in item
                            }
                            for item in (values or []) if isinstance(item, Mapping)
                        ]
                    blockers = value.get("blockers") or {}
                    blocker_summary = {
                        str(key): ({"count": len(item), "sample_ids": list(item)[:3]} if isinstance(item, list) else item)
                        for key, item in blockers.items()
                    } if isinstance(blockers, Mapping) else blockers
                    summary = {
                        key: value.get(key) for key in (
                            "evaluation_hash", "stage_c_snapshot_id", "stage_c_content_hash",
                            "stage_c_revision", "stage_d_assessable", "stage_d_judgement_ready",
                            "unresolved_cell_count",
                        ) if key in value
                    }
                    summary["blockers"] = blocker_summary
                    summary["assessability_checks"] = check_summary(value.get("assessability_checks"))
                    summary["judgement_checks"] = check_summary(value.get("judgement_checks"))
                elif artifact_type == "stage_d_buyer_winning_bar.v1":
                    # A local buyer judgement needs the bar itself, rather than a
                    # second copy of the full D0/Stage-C route.  Keep every
                    # condition coordinate that controls the judgement, while
                    # replacing raw source-ref payloads with an auditable count.
                    # The immutable full artifact remains a navigation target.
                    conditions = []
                    for condition in value.get("conditions") or []:
                        if not isinstance(condition, Mapping):
                            continue
                        conditions.append({
                            key: copy.deepcopy(condition.get(key)) for key in (
                                "criterion_id", "proposition", "classification", "materiality",
                                "buyer_frame_ids", "requirement_row_ids", "satisfaction_routes",
                                "weighting", "evidence_expectation", "temporal_posture",
                            ) if key in condition
                        } | {"source_ref_count": len(condition.get("source_refs") or [])})
                    open_questions = [
                        {
                            key: copy.deepcopy(question.get(key)) for key in (
                                "buyer_frame_id", "question", "materiality", "status",
                            ) if key in question
                        }
                        for question in value.get("open_questions") or []
                        if isinstance(question, Mapping)
                    ]
                    considerations = [
                        {
                            key: copy.deepcopy(consideration.get(key)) for key in (
                                "consideration_id", "classification", "materiality", "proposition",
                                "evidence_expectation", "basis_ids", "confidence", "reversal_condition",
                            ) if key in consideration
                        }
                        for consideration in value.get("interpretive_considerations") or []
                        if isinstance(consideration, Mapping)
                    ]
                    coverage = list(value.get("coverage_limitations") or [])
                    reversals = list(value.get("reversal_conditions") or [])
                    summary = {
                        key: copy.deepcopy(value.get(key)) for key in (
                            "contract_version", "winning_bar_id", "content_hash", "board_id",
                            "stage_c_snapshot_id", "stage_c_content_hash", "stage_c_revision",
                            "assessment_id", "decision_sequence", "provenance_limitations",
                            "reversal_conditions", "canonical_citations",
                        ) if key in value
                    }
                    summary.update({
                        "conditions": conditions,
                        "open_questions": open_questions,
                        "interpretive_considerations": considerations,
                    })
                elif artifact_type == "stage_d_local_supplier_judgement.v1":
                    # Comparative reasoning needs every accepted local account as
                    # first-class working memory, but not ten repeated private
                    # confirmation rows per supplier. The focus policy preserves
                    # the shared differentiators and every held/contrary account;
                    # routine private rows contract into a neutral summary.
                    summary = _comparative_local_judgement_summary(value)
                elif artifact_type == "stage_d_neutral_verdict.v1":
                    summary = {
                        key: copy.deepcopy(value.get(key)) for key in (
                            "contract_version", "verdict_id", "content_hash", "outcome",
                            "leading_supplier_ids", "field_account", "supplier_comparisons",
                            "common_capabilities", "meaningful_differences",
                            "coverage_qualified_apparent_differences",
                            "unresolved_field_ambiguity", "reversal_conditions",
                        ) if key in value
                    }
                    stability = value.get("representation_stability") or {}
                    summary["representation_stability"] = {
                        key: copy.deepcopy(stability.get(key)) for key in (
                            "stable", "overall_outcome", "recommended_action",
                        ) if key in stability
                    }
                elif artifact_type == "lotus_commercial_state.v1":
                    summary = {
                        key: copy.deepcopy(value.get(key)) for key in (
                            "contract_version", "state_id", "content_hash", "as_of",
                            "opportunity_key", "policy", "cap_one", "supplier_states",
                            "limitations", "source_receipts",
                        ) if key in value
                    }
                elif artifact_type == "seat2_commercial_selection.v1":
                    summary = {
                        key: copy.deepcopy(value.get(key)) for key in (
                            "contract_version", "selection_id", "content_hash", "outcome",
                            "selected_supplier_id", "neutral_outcome_acknowledged",
                            "selection_reason", "selected_commercial_archetype",
                            "content_planning_permitted", "contact_status", "outreach_ready",
                            "blocking_condition", "candidate_assessments", "why_not_others",
                            "neutral_verdict_preserved", "canonical_citations",
                        ) if key in value
                    }
                else:
                    summary = value
                supplier = value.get("supplier") if isinstance(value, Mapping) else None
                supplier_id = (
                    supplier.get("supplier_id")
                    if artifact_type == "stage_d_local_supplier_judgement.v1"
                    and isinstance(supplier, Mapping)
                    else None
                )
                records.append(_record(
                    f"artifact:{artifact_type}:{artifact_id}", artifact_type, value, summary=summary,
                    scope_type="supplier" if supplier_id is not None else "artifact",
                    scope_id=supplier_id if supplier_id is not None else artifact_id,
                    roles=(
                        "authorised_parent_artifact", "local_supplier_judgement"
                    ) if supplier_id is not None else ("authorised_parent_artifact",),
                    protected=True,
                    materiality="load_bearing", reason="authorised immutable parent artefact",
                ))
    result: dict[str, dict[str, Any]] = {}
    for item in records:
        if item["canonical_id"] in result:
            raise ValueError(f"compiler catalogue has duplicate canonical_id: {item['canonical_id']}")
        result[item["canonical_id"]] = item
    return result


def _focus_matches(record: Mapping[str, Any], focus: Mapping[str, Any]) -> bool:
    scope = record["scope"]
    supplier_ids = {str(value) for value in focus.get("supplier_ids") or []}
    if focus.get("supplier_id") is not None:
        supplier_ids.add(str(focus["supplier_id"]))
    row_ids = {str(value) for value in focus.get("requirement_row_ids") or []}
    if focus.get("row_id") is not None:
        row_ids.add(str(focus["row_id"]))
    if scope["scope_type"] == "supplier" and supplier_ids:
        return scope["scope_id"] in supplier_ids
    if scope["scope_type"] == "requirement" and row_ids:
        return scope["scope_id"] in row_ids
    return scope["scope_type"] in {"opportunity", "buyer", "field"}


def _mandatory_ids(operation: str, catalogue: Mapping[str, Mapping[str, Any]], focus: Mapping[str, Any]) -> set[str]:
    if operation == "local_buyer_judgement":
        # Protected is a canonical-state property, not a command to materialise
        # every protected Stage-C/D0 orientation object in each supplier
        # judgement.  This is the compact local map; all omitted canonical
        # objects retain stable navigation handles below.
        supplier_id = str(focus.get("supplier_id") or "")
        if not supplier_id:
            raise ValueError("local buyer judgement requires supplier_id focus")
        mandatory: set[str] = set()
        for canonical_id, item in catalogue.items():
            object_type = item["object_type"]
            roles = set(item["roles"])
            scope = item["scope"]
            if object_type == "stage_d_buyer_winning_bar.v1":
                mandatory.add(canonical_id)
            elif canonical_id in {
                "buyer_frame:overview", "field:suppliers", "field:requirements",
                "field:comparative_coverage",
            }:
                mandatory.add(canonical_id)
            elif object_type == "opportunity_orientation":
                mandatory.add(canonical_id)
            elif (
                object_type == "supplier_state"
                and scope["scope_type"] == "supplier"
                and str(scope["scope_id"]) == supplier_id
            ):
                mandatory.add(canonical_id)
            elif (
                "local_supplier_account" in roles
                and scope["scope_type"] == "supplier"
                and str(scope["scope_id"]) == supplier_id
            ):
                mandatory.add(canonical_id)
        return mandatory

    if operation == "comparative_buyer_judgement":
        mandatory: set[str] = set()
        for canonical_id, item in catalogue.items():
            if item["object_type"] in {
                "stage_d_buyer_winning_bar.v1",
                "stage_d_local_supplier_judgement.v1",
                "opportunity_orientation",
            } or canonical_id in {
                "buyer_frame:overview", "field:suppliers", "field:requirements",
                "field:comparative_coverage",
            }:
                mandatory.add(canonical_id)
        return mandatory

    if operation == "pursuit_planning":
        supplier_id = str(focus.get("supplier_id") or "")
        if not supplier_id:
            raise ValueError("pursuit planning requires supplier_id focus")
        mandatory: set[str] = set()
        for canonical_id, item in catalogue.items():
            object_type = item["object_type"]
            roles = set(item["roles"])
            scope = item["scope"]
            if "authorised_parent_artifact" in roles:
                mandatory.add(canonical_id)
            elif canonical_id in {
                "buyer_frame:overview", "field:requirements", "field:comparative_coverage",
            } or object_type == "opportunity_orientation":
                mandatory.add(canonical_id)
            elif (
                scope.get("scope_type") == "supplier"
                and str(scope.get("scope_id")) == supplier_id
                and object_type in {
                    "supplier_state", "board_understanding",
                }
            ):
                mandatory.add(canonical_id)
        return mandatory

    mandatory: set[str] = set()
    focus_question_ids = {str(value) for value in focus.get("question_ids") or []}
    if focus.get("question_id"):
        focus_question_ids.add(str(focus["question_id"]))
    focus_task_ids = {str(value) for value in focus.get("task_ids") or []}
    if focus.get("task_id"):
        focus_task_ids.add(str(focus["task_id"]))
    linked_buyer_frame_ids: set[str] = set()
    linked_row_ids: set[str] = set()
    local_primary_structures = {
        "award_relationship_value_temporal_profile",
        "official_award_scope_profile",
        "delivery_geography_evidence_profile",
        "registration_profile",
        "official_register_receipt_profile",
        "official_register_coverage_receipt_profile",
        "website_capability_portfolio",
        "service_example_set",
        "source_coverage_profile",
        "identity_evidence_structure",
    }
    local_award_fallbacks = {
        "cpv_appointment_history", "appointment_sequence", "award_value_profile",
        "temporal_evidence_profile", "relationship_chronology",
    }
    consolidated_award_suppliers = {
        str(item["scope"]["scope_id"])
        for item in catalogue.values()
        if item["object_type"] == "evidence_structure"
        and str((item.get("value") or {}).get("structure_type") or "")
        == "award_relationship_value_temporal_profile"
    }
    for canonical_id in focus_question_ids | focus_task_ids:
        item = catalogue.get(canonical_id)
        if not item or not isinstance(item.get("value"), Mapping):
            continue
        linked_buyer_frame_ids.update(map(str, item["value"].get("buyer_frame_ids") or []))
        linked_row_ids.update(map(str, item["value"].get("requirement_row_ids") or []))
    for canonical_id, item in catalogue.items():
        roles = set(item["roles"])
        if "authorised_parent_artifact" in roles or "orientation" in roles:
            mandatory.add(canonical_id)
        if operation == "stage_d_sufficiency" and roles & {"sufficiency", "local_supplier_account", "field_understanding"}:
            mandatory.add(canonical_id)
        if operation == "stage_d_sufficiency_thesis" and roles & {"orientation", "thesis_d0"}:
            mandatory.add(canonical_id)
        elif operation == "stage_c_local_synthesis":
            if canonical_id in focus_question_ids | focus_task_ids:
                mandatory.add(canonical_id)
            elif item["object_type"] == "buyer_frame_item" and canonical_id in linked_buyer_frame_ids:
                mandatory.add(canonical_id)
            elif item["object_type"] == "requirement_state" and canonical_id in linked_row_ids:
                mandatory.add(canonical_id)
            elif _focus_matches(item, focus) and item["object_type"] not in {
                "buyer_frame_item", "investigation_question",
            }:
                if roles & {"supplier_context", "understanding", "uncertainty"}:
                    mandatory.add(canonical_id)
                elif item["object_type"] == "evidence_structure":
                    structure_type = str((item.get("value") or {}).get("structure_type") or "")
                    if structure_type in local_primary_structures:
                        mandatory.add(canonical_id)
                    elif (
                        structure_type in local_award_fallbacks
                        and item["scope"]["scope_id"] not in consolidated_award_suppliers
                    ):
                        mandatory.add(canonical_id)
        elif operation == "stage_c_comparative_synthesis":
            if roles & {"field_context", "local_supplier_account", "field_understanding"}:
                mandatory.add(canonical_id)
            elif item["object_type"] in {"comparative_coverage", "evidence_structure_inventory"}:
                mandatory.add(canonical_id)
            elif item["object_type"] == "evidence_structure" and str(
                (item.get("value") or {}).get("structure_type") or ""
            ) in {
                "registration_profile",
                "official_register_receipt_profile",
                "official_register_coverage_receipt_profile",
                "website_capability_portfolio",
                "service_example_set",
            }:
                mandatory.add(canonical_id)
        if item["protected"] and _focus_matches(item, focus):
            if not (
                operation == "stage_c_local_synthesis"
                and item["object_type"] == "buyer_frame_item"
                and canonical_id not in linked_buyer_frame_ids
            ):
                mandatory.add(canonical_id)
    return mandatory


def validate_semantic_relevance_plan(
    plan: Mapping[str, Any], request: Mapping[str, Any], catalogue: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    required = {
        "contract_version", "plan_id", "request_id", "proposed_context",
        "strongest_omitted_candidate", "limitations", "automatic_truth_change",
    }
    if not isinstance(plan, Mapping) or set(plan) != required:
        raise ValueError("semantic relevance plan fields are invalid")
    if plan.get("contract_version") != SEMANTIC_PLAN_VERSION or plan.get("request_id") != request.get("request_id"):
        raise ValueError("semantic relevance plan does not bind operation request")
    _text(plan.get("plan_id"), "semantic plan_id")
    proposals = plan.get("proposed_context")
    if not isinstance(proposals, list):
        raise ValueError("semantic proposed_context must be a list")
    seen: set[str] = set()
    for item in proposals:
        if not isinstance(item, Mapping) or set(item) != {"canonical_id", "reason", "material_relation", "disposition"}:
            raise ValueError("semantic context proposal fields are invalid")
        canonical_id = _text(item.get("canonical_id"), "semantic canonical_id")
        if canonical_id not in catalogue or canonical_id in seen:
            raise ValueError("semantic plan cites unknown or duplicate canonical object")
        seen.add(canonical_id)
        _text(item.get("reason"), "semantic proposal reason")
        _text(item.get("material_relation"), "semantic material_relation")
        if item.get("disposition") not in {"landmark", "focus", "expandable"}:
            raise ValueError("semantic proposal disposition is invalid")
    omitted = plan.get("strongest_omitted_candidate")
    if omitted is not None:
        if not isinstance(omitted, Mapping) or set(omitted) != {"canonical_id", "reason"}:
            raise ValueError("strongest omitted candidate is invalid")
        if omitted.get("canonical_id") not in catalogue or omitted.get("canonical_id") in seen:
            raise ValueError("strongest omitted candidate must be a held unselected object")
        _text(omitted.get("reason"), "strongest omitted reason")
    if not isinstance(plan.get("limitations"), list):
        raise ValueError("semantic limitations must be a list")
    if plan.get("automatic_truth_change") is not False:
        raise ValueError("semantic relevance plan cannot change canonical truth")
    return copy.deepcopy(dict(plan))


def build_default_representation_plan(request: Mapping[str, Any]) -> dict[str, Any]:
    validate_operation_request(request)
    operation = request["operation"]
    family = {
        "stage_c_local_synthesis": "proposition_centred",
        "stage_c_comparative_synthesis": "supplier_centred",
        "stage_d_sufficiency": "situation_map",
        "stage_d_sufficiency_thesis": "situation_map",
        "local_buyer_judgement": "proposition_centred",
        "comparative_buyer_judgement": "requirement_centred",
        "commercial_selection": "supplier_centred",
        "pursuit_planning": "proposition_centred",
    }.get(operation, "situation_map")
    collapse_types = ["evidence_structure"]
    if operation == "stage_d_sufficiency":
        collapse_types.extend([
            "board_understanding", "requirement_state", "buyer_frame_item", "material_gap",
            "stage_c_stage_d_handoff.v2", "stage_c_stop_readiness.v2",
        ])
    if operation == "stage_d_sufficiency_thesis":
        collapse_types.extend([
            "thesis_stage_d_input_overview", "thesis_readiness_receipt_summary",
            "frozen_cohort_overview", "requirement_overview", "buyer_frame_overview",
            "set_reconciliation_receipts",
        ])
    elif operation == "local_buyer_judgement":
        # The compact winning-bar projection is the initial local-judgement
        # memory.  Explicit focus remains the route to the full immutable bar.
        collapse_types.append("stage_d_buyer_winning_bar.v1")
    elif operation == "comparative_buyer_judgement":
        collapse_types.extend([
            "stage_d_buyer_winning_bar.v1",
            "stage_d_local_supplier_judgement.v1",
        ])
    elif operation == "commercial_selection":
        collapse_types.extend([
            "stage_d_neutral_verdict.v1",
            "lotus_commercial_state.v1",
        ])
    elif operation == "pursuit_planning":
        collapse_types.extend([
            "stage_d_buyer_winning_bar.v1",
            "stage_d_local_supplier_judgement.v1",
            "stage_d_neutral_verdict.v1",
            "seat2_commercial_selection.v1",
            "requirement_state", "buyer_frame_item", "material_gap",
        ])
    elif operation in {"stage_c_local_synthesis", "stage_c_comparative_synthesis"}:
        collapse_types.extend(["requirement_state", "buyer_frame_item", "material_gap"])
        if operation == "stage_c_local_synthesis":
            collapse_types.append("board_understanding")
    plan = {
        "contract_version": REPRESENTATION_PLAN_VERSION,
        "plan_id": "RPL-" + _hash([request["request_id"], family], 16),
        "request_id": request["request_id"],
        "family": family,
        "primary_grouping": family.replace("_centred", ""),
        "secondary_grouping": "materiality_then_canonical_id",
        "ordering": "protected_then_load_bearing_then_material_then_context",
        "protected_adjacencies": [],
        "collapse_object_types": collapse_types,
        "repeat_canonical_ids": [],
        "rationale": "Deterministic default representation for the admitted cognitive operation.",
        "automatic_evidence_rewrite": False,
    }
    return plan


def validate_representation_plan(
    plan: Mapping[str, Any], request: Mapping[str, Any], catalogue: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    required = {
        "contract_version", "plan_id", "request_id", "family", "primary_grouping",
        "secondary_grouping", "ordering", "protected_adjacencies",
        "collapse_object_types", "repeat_canonical_ids", "rationale",
        "automatic_evidence_rewrite",
    }
    if not isinstance(plan, Mapping) or set(plan) != required:
        raise ValueError("representation plan fields are invalid")
    if plan.get("contract_version") != REPRESENTATION_PLAN_VERSION or plan.get("request_id") != request.get("request_id"):
        raise ValueError("representation plan does not bind operation request")
    _text(plan.get("plan_id"), "representation plan_id")
    if plan.get("family") not in REPRESENTATION_FAMILIES:
        raise ValueError("representation family is invalid")
    for key in ("primary_grouping", "secondary_grouping", "ordering", "rationale"):
        _text(plan.get(key), f"representation {key}")
    adjacencies = plan.get("protected_adjacencies")
    if not isinstance(adjacencies, list):
        raise ValueError("protected adjacencies must be a list")
    for pair in adjacencies:
        if not isinstance(pair, list) or len(pair) != 2 or any(value not in catalogue for value in pair):
            raise ValueError("protected adjacency cites unknown canonical object")
    collapse = plan.get("collapse_object_types")
    if not isinstance(collapse, list) or len(collapse) != len(set(map(str, collapse))):
        raise ValueError("collapse object types are invalid")
    # A representation may request summary-mode for a broad object type, but the
    # renderer always keeps protected instances full.  This lets ordinary evidence
    # structures contract without flattening provenance or coverage structures.
    repeats = plan.get("repeat_canonical_ids")
    if not isinstance(repeats, list) or len(repeats) != len(set(map(str, repeats))) or not set(repeats) <= set(catalogue):
        raise ValueError("representation repeat IDs are invalid")
    if plan.get("automatic_evidence_rewrite") is not False:
        raise ValueError("representation plan cannot rewrite evidence")
    return copy.deepcopy(dict(plan))


def _sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    materiality = {"load_bearing": 0, "critical": 0, "material": 1, "context": 2}.get(str(item["materiality"]), 2)
    return (not item["protected"], materiality, item["object_type"], item["canonical_id"])


def _render_item(
    item: Mapping[str, Any], collapse_types: set[str], full_content_ids: set[str] | None = None,
) -> dict[str, Any]:
    # Protected means non-omissible, not necessarily verbatim.  A type-specific
    # canonical summary may contract it while retaining the statement, status,
    # dependency, contrary, coverage and temporal fields needed by the operation.
    focused = item["canonical_id"] in (full_content_ids or set())
    collapsed = item["object_type"] in collapse_types and not focused
    return {
        "canonical_id": item["canonical_id"], "object_type": item["object_type"],
        "scope": copy.deepcopy(item["scope"]), "materiality": item["materiality"],
        "protected": item["protected"], "temporal_posture": copy.deepcopy(item["temporal_posture"]),
        "content_mode": "focused" if focused else ("summary" if collapsed else "full"),
        "content": copy.deepcopy(item["focus"] if focused else (item["summary"] if collapsed else item["value"])),
    }


def _render_sections(
    selected: Sequence[Mapping[str, Any]], plan: Mapping[str, Any], *,
    full_content_ids: set[str] | None = None, operation: str | None = None,
) -> list[dict[str, Any]]:
    family = plan["family"]
    collapse = set(map(str, plan["collapse_object_types"]))
    values = [_render_item(item, collapse, full_content_ids) for item in sorted(selected, key=_sort_key)]
    by_id = {item["canonical_id"]: item for item in values}
    sections: list[dict[str, Any]] = []
    local_type = "stage_d_local_supplier_judgement.v1"
    local_values = [item for item in values if item["object_type"] == local_type]
    if operation == "comparative_buyer_judgement" and family == "requirement_centred":
        shared = [item for item in values if item["object_type"] != local_type]
        rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        local_navigation = []
        bidder_summaries = []
        for item in local_values:
            content = item.get("content") or {}
            supplier = copy.deepcopy(content.get("supplier") or {})
            bidder_summary = copy.deepcopy(content.get("bidder_confirmation_summary") or {})
            local_navigation.append({
                "canonical_id": item["canonical_id"],
                "object_type": "local_judgement_landmark",
                "scope": copy.deepcopy(item["scope"]),
                "materiality": "load_bearing",
                "protected": True,
                "temporal_posture": copy.deepcopy(item.get("temporal_posture")),
                "content_mode": "comparative_landmark",
                "content": {
                    "judgement_id": content.get("judgement_id"),
                    "supplier": supplier,
                    "overall_posture": content.get("overall_posture"),
                    "buyer_side_strengths": copy.deepcopy(
                        (content.get("buyer_side_strengths") or [])[:2]
                    ),
                    "buyer_side_weaknesses": copy.deepcopy(
                        (content.get("buyer_side_weaknesses") or [])[:2]
                    ),
                    "relationship_posture": content.get("relationship_posture"),
                    "trajectory_posture": content.get("trajectory_posture"),
                    "geography_posture": content.get("geography_posture"),
                    "scale_posture": content.get("scale_posture"),
                    "coverage_limitation_count": content.get("coverage_limitation_count", 0),
                    "focused_requirement_row_ids": sorted(
                        str(account.get("row_id"))
                        for account in content.get("requirement_accounts") or []
                    ),
                    "bidder_confirmation_row_count": bidder_summary.get("row_count", 0),
                    "canonical_navigation_id": item["canonical_id"],
                },
            })
            bidder_summaries.append({
                "supplier_id": supplier.get("supplier_id"),
                "row_ids": copy.deepcopy(bidder_summary.get("row_ids") or []),
                "row_count": bidder_summary.get("row_count", 0),
            })
            for account in content.get("requirement_accounts") or []:
                row_id = str(account.get("row_id") or "unknown")
                rows[row_id].append({
                    "canonical_id": item["canonical_id"],
                    "object_type": "local_requirement_comparison",
                    "scope": {"scope_type": "supplier", "scope_id": str(supplier.get("supplier_id"))},
                    "materiality": "load_bearing" if account.get("mandatory") else "material",
                    "protected": True,
                    "temporal_posture": copy.deepcopy(item.get("temporal_posture")),
                    "content_mode": "comparative_projection",
                    "content": {"supplier": supplier, **copy.deepcopy(account)},
                })
        shared.append({
            "canonical_id": "compiler:bidder_confirmation_posture",
            "object_type": "bidder_confirmation_posture",
            "scope": {"scope_type": "field", "scope_id": "comparative_field"},
            "materiality": "load_bearing",
            "protected": True,
            "temporal_posture": None,
            "content_mode": "comparative_projection",
            "content": {
                "policy_version": COMPARATIVE_FOCUS_POLICY_VERSION,
                "semantics": _BIDDER_CONFIRMATION_SEMANTICS,
                "supplier_count": len(bidder_summaries),
                "routine_row_ids": sorted({
                    row_id for item in bidder_summaries for row_id in item["row_ids"]
                }),
                "supplier_summaries": sorted(bidder_summaries, key=lambda item: int(item["supplier_id"])),
            },
        })
        sections = [{"section_id": "shared_orientation", "items": shared}]
        sections.append({
            "section_id": "local_supplier_landmarks",
            "items": sorted(local_navigation, key=lambda item: int(item["scope"]["scope_id"])),
        })
        sections.extend({
            "section_id": f"requirement:{row_id}",
            "items": sorted(rows[row_id], key=lambda value: int(value["scope"]["scope_id"])),
        } for row_id in sorted(rows))
    elif operation == "commercial_selection" and family == "supplier_centred":
        neutral = next(
            (item for item in values if item["object_type"] == "stage_d_neutral_verdict.v1"),
            None,
        )
        commercial = next(
            (item for item in values if item["object_type"] == "lotus_commercial_state.v1"),
            None,
        )
        if neutral is None or commercial is None:
            sections = [{"section_id": "situation", "items": values}]
        else:
            neutral_content = neutral.get("content") or {}
            commercial_content = commercial.get("content") or {}
            buyer_by_supplier = {
                int(item.get("supplier_id")): copy.deepcopy(item)
                for item in neutral_content.get("supplier_comparisons") or []
                if item.get("supplier_id") is not None
            }
            commercial_by_supplier = {
                int(item.get("supplier_id")): copy.deepcopy(item)
                for item in commercial_content.get("supplier_states") or []
                if item.get("supplier_id") is not None
            }
            supplier_ids = sorted(set(buyer_by_supplier) | set(commercial_by_supplier))
            orientation = [{
                "canonical_id": neutral["canonical_id"],
                "object_type": "seat2_neutral_orientation",
                "scope": {"scope_type": "field", "scope_id": "neutral_verdict"},
                "materiality": "load_bearing", "protected": True,
                "temporal_posture": None, "content_mode": "seat2_projection",
                "content": {
                    key: copy.deepcopy(neutral_content.get(key)) for key in (
                        "verdict_id", "outcome", "leading_supplier_ids", "field_account",
                        "meaningful_differences", "coverage_qualified_apparent_differences",
                        "unresolved_field_ambiguity", "reversal_conditions",
                        "representation_stability",
                    )
                },
            }, {
                "canonical_id": commercial["canonical_id"],
                "object_type": "seat2_policy_orientation",
                "scope": {"scope_type": "field", "scope_id": "commercial_policy"},
                "materiality": "load_bearing", "protected": True,
                "temporal_posture": commercial_content.get("as_of"),
                "content_mode": "seat2_projection",
                "content": {
                    key: copy.deepcopy(commercial_content.get(key)) for key in (
                        "state_id", "as_of", "policy", "cap_one", "limitations",
                    )
                },
            }]
            supplier_items = []
            for supplier_id in supplier_ids:
                supplier_items.append({
                    "canonical_id": f"compiler:seat2_supplier:{supplier_id}",
                    "object_type": "seat2_supplier_alignment",
                    "scope": {"scope_type": "supplier", "scope_id": str(supplier_id)},
                    "materiality": "load_bearing", "protected": True,
                    "temporal_posture": commercial_content.get("as_of"),
                    "content_mode": "seat2_projection",
                    "content": {
                        "supplier_id": supplier_id,
                        "neutral_buyer_account": buyer_by_supplier.get(supplier_id),
                        "lotus_commercial_account": commercial_by_supplier.get(supplier_id),
                        "boundary": (
                            "The neutral buyer account is immutable. Commercial admissibility may "
                            "change Lotus selection but cannot rewrite buyer truth."
                        ),
                    },
                })
            sections = [
                {"section_id": "seat2_orientation", "items": orientation},
                {"section_id": "seat2_supplier_map", "items": supplier_items},
            ]
    elif operation == "pursuit_planning" and family in {
        "proposition_centred", "supplier_centred", "conflict_first", "situation_map",
    }:
        by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in values:
            by_type[item["object_type"]].append(item)
        selection = next(iter(by_type.get("seat2_commercial_selection.v1") or []), None)
        neutral = next(iter(by_type.get("stage_d_neutral_verdict.v1") or []), None)
        winning_bar = next(iter(by_type.get("stage_d_buyer_winning_bar.v1") or []), None)
        local = next(iter(by_type.get("stage_d_local_supplier_judgement.v1") or []), None)
        selected_supplier_id = None
        if selection is not None:
            selected_supplier_id = (selection.get("content") or {}).get("selected_supplier_id")

        selected_supplier_context = []
        remaining_stage_c_context = []
        parent_ids = {
            item["canonical_id"] for item in (selection, neutral, winning_bar, local) if item is not None
        }
        for item in values:
            if item["canonical_id"] in parent_ids:
                continue
            scope = item.get("scope") or {}
            if (
                selected_supplier_id is not None
                and scope.get("scope_type") == "supplier"
                and str(scope.get("scope_id")) == str(selected_supplier_id)
            ):
                selected_supplier_context.append(item)
            else:
                remaining_stage_c_context.append(item)

        selection_items = [item for item in (selection,) if item is not None]
        buyer_items = [item for item in (winning_bar,) if item is not None]
        supplier_items = [item for item in (local,) if item is not None] + selected_supplier_context
        comparative_items = [item for item in (neutral,) if item is not None]
        # Remaining protected Stage-C orientation is kept visible after the core
        # thesis geometry. It supplies provenance, requirements and coverage
        # boundaries without forcing the planner to reconstruct the route from a
        # flat dossier.
        sections = [
            {"section_id": "commercial_authority_and_selected_supplier", "items": selection_items},
            {"section_id": "buyer_winning_bar", "items": buyer_items},
            {"section_id": "selected_supplier_truth_and_limits", "items": supplier_items},
            {"section_id": "comparative_opening_and_field_limits", "items": comparative_items},
            {"section_id": "canonical_orientation_and_expandable_dependencies", "items": remaining_stage_c_context},
        ]
    elif operation == "comparative_buyer_judgement" and family == "conflict_first":
        shared = [item for item in values if item["object_type"] != local_type]
        tensions = []
        for item in local_values:
            content = item.get("content") or {}
            projected = {
                "canonical_id": item["canonical_id"],
                "object_type": "local_comparative_tension",
                "scope": copy.deepcopy(item["scope"]),
                "materiality": "load_bearing",
                "protected": True,
                "temporal_posture": copy.deepcopy(item.get("temporal_posture")),
                "content_mode": "comparative_projection",
                "content": {
                    "supplier": copy.deepcopy(content.get("supplier")),
                    "overall_posture": content.get("overall_posture"),
                    "buyer_side_strengths": copy.deepcopy(content.get("buyer_side_strengths") or []),
                    "buyer_side_weaknesses": copy.deepcopy(content.get("buyer_side_weaknesses") or []),
                    "risks": copy.deepcopy(content.get("risks") or []),
                    "contradicted_rows": [
                        copy.deepcopy(account) for account in content.get("requirement_accounts") or []
                        if account.get("posture") == "contradicted_on_defined_requirement"
                        or account.get("contrary_ids")
                    ],
                    "requirement_accounts": copy.deepcopy(content.get("requirement_accounts") or []),
                    "bidder_confirmation_summary": copy.deepcopy(content.get("bidder_confirmation_summary") or {}),
                    "coverage_limitations": copy.deepcopy(content.get("coverage_limitations") or []),
                    "relationship_posture": content.get("relationship_posture"),
                    "reversal_conditions": copy.deepcopy(content.get("reversal_conditions") or []),
                },
            }
            tensions.append(projected)
        sections = [{"section_id": "conflicts_uncertainty_and_coverage", "items": shared + tensions}]
    elif family == "supplier_centred":
        shared = [item for item in values if item["scope"]["scope_type"] != "supplier"]
        sections.append({"section_id": "shared_orientation", "items": shared})
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in values:
            if item["scope"]["scope_type"] == "supplier":
                groups[item["scope"]["scope_id"]].append(item)
        sections.extend({"section_id": f"supplier:{key}", "items": groups[key]} for key in sorted(groups, key=lambda value: int(value) if value.isdigit() else value))
    elif family == "requirement_centred":
        shared = [item for item in values if item["scope"]["scope_type"] != "requirement"]
        sections.append({"section_id": "shared_orientation", "items": shared})
        groups = defaultdict(list)
        for item in values:
            if item["scope"]["scope_type"] == "requirement":
                groups[item["scope"]["scope_id"]].append(item)
        sections.extend({"section_id": f"requirement:{key}", "items": groups[key]} for key in sorted(groups))
    elif family == "conflict_first":
        conflict = [item for item in values if item["object_type"] in {"material_gap", "comparative_coverage"} or item["protected"] and item["scope"]["scope_type"] == "understanding"]
        conflict_ids = {item["canonical_id"] for item in conflict}
        sections = [
            {"section_id": "conflicts_uncertainty_and_coverage", "items": conflict},
            {"section_id": "remaining_context", "items": [item for item in values if item["canonical_id"] not in conflict_ids]},
        ]
    elif family == "proposition_centred" and operation == "stage_c_local_synthesis":
        # A local synthesis needs a task landmark and then a deep, supplier-by-
        # supplier evidence map.  Keeping every canonical object while placing
        # current claims, register facts, appointment meaning, geography and
        # coverage beside one another prevents a flat evidence list from hiding
        # contradictions such as "two named services" versus "one qualifying
        # example established".
        task_types = {"investigation_question", "research_task"}
        task_items = [item for item in values if item["object_type"] in task_types]
        task_ids = {item["canonical_id"] for item in task_items}
        supplier_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        supplier_ids = set()
        for item in values:
            if item["scope"]["scope_type"] == "supplier":
                supplier_groups[item["scope"]["scope_id"]].append(item)
                supplier_ids.add(item["canonical_id"])
        evidence_order = {
            "supplier_summary": 0,
            "supplier": 0,
            "identity_evidence_structure": 1,
            "website_capability_portfolio": 2,
            "service_example_set": 3,
            "registration_profile": 4,
            "official_register_receipt_profile": 4,
            "official_register_coverage_receipt_profile": 11,
            "official_award_scope_profile": 5,
            "award_relationship_value_temporal_profile": 6,
            "cpv_appointment_history": 7,
            "relationship_chronology": 8,
            "temporal_evidence_profile": 9,
            "delivery_geography_evidence_profile": 10,
            "source_coverage_profile": 11,
        }

        def local_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
            content = item.get("content") or {}
            structure_type = str(content.get("structure_type") or item["object_type"])
            return (evidence_order.get(structure_type, 50), item["canonical_id"])

        grouped_ids = task_ids | supplier_ids
        for group in supplier_groups.values():
            grouped_ids.update(item["canonical_id"] for item in group)
        shared = [item for item in values if item["canonical_id"] not in grouped_ids]
        sections = [
            {"section_id": "active_question_and_proof_test", "items": task_items},
            {"section_id": "shared_orientation_and_boundaries", "items": shared},
        ]
        sections.extend({
            "section_id": f"supplier:{key}:integrated_evidence_map",
            "items": sorted(supplier_groups[key], key=local_key),
        } for key in sorted(supplier_groups, key=lambda value: int(value) if value.isdigit() else value))
    elif family == "proposition_centred":
        focus_ids = set(map(str, plan.get("repeat_canonical_ids") or []))
        focus_items = [item for item in values if item["canonical_id"] in focus_ids]
        rest = [item for item in values if item["canonical_id"] not in focus_ids]
        sections = [
            {"section_id": "active_proposition", "items": focus_items},
            {"section_id": "evidence_dependencies_and_limits", "items": rest},
        ]
    elif family == "chronology_centred":
        sections = [{"section_id": "temporal_evidence_map", "items": sorted(values, key=lambda item: (_json(item.get("temporal_posture")), item["canonical_id"]))}]
    elif family == "relationship_centred":
        relationship = [item for item in values if "relationship" in item["object_type"] or "award" in item["object_type"]]
        relationship_ids = {item["canonical_id"] for item in relationship}
        sections = [
            {"section_id": "relationship_map", "items": relationship},
            {"section_id": "capability_and_context", "items": [item for item in values if item["canonical_id"] not in relationship_ids]},
        ]
    else:
        groups = defaultdict(list)
        for item in values:
            groups[item["scope"]["scope_type"]].append(item)
        order = ("opportunity", "buyer", "field", "supplier", "requirement", "understanding", "artifact")
        sections = [{"section_id": f"map:{key}", "items": groups[key]} for key in order if groups.get(key)]
        sections.extend({"section_id": f"map:{key}", "items": groups[key]} for key in sorted(set(groups) - set(order)))
    for canonical_id in plan.get("repeat_canonical_ids") or []:
        if canonical_id in by_id and all(canonical_id not in {item["canonical_id"] for item in section["items"]} for section in sections[:1]):
            sections[0]["items"].append(copy.deepcopy(by_id[canonical_id]))
    return sections


def _operation_coordinates(
    request: Mapping[str, Any], included: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Expose mechanical coordinates so workers interpret rather than recount."""
    if request.get("operation") != "stage_c_local_synthesis":
        return {}
    dimensions = {
        "appointment": {
            "award_relationship_value_temporal_profile", "cpv_appointment_history",
            "appointment_sequence", "official_award_scope_profile",
        },
        "current_supplier_evidence": {"website_capability_portfolio", "service_example_set"},
        "official_registration": {"registration_profile", "official_register_receipt_profile"},
        "buyer_relationship": {"award_relationship_value_temporal_profile", "relationship_chronology"},
        "delivery_geography": {"delivery_geography_evidence_profile"},
        "source_coverage": {"source_coverage_profile", "official_register_coverage_receipt_profile"},
    }
    supplier_types: dict[int, set[str]] = defaultdict(set)
    supplier_ids = [int(value) for value in (request.get("focus") or {}).get("supplier_ids") or []]
    for item in included:
        if item.get("object_type") != "evidence_structure":
            continue
        value = item.get("value") or {}
        supplier_id = _subject_supplier_id(value)
        if supplier_id is not None:
            supplier_types[supplier_id].add(str(value.get("structure_type") or "unknown"))
    return {
        "coordinate_type": "local_evidence_availability",
        "state_semantics": {
            "held": "at least one typed evidence structure for this dimension is visible in the compiled view",
            "not_present_in_view": "no typed evidence structure for this dimension is visible; this is not supplier absence",
        },
        "suppliers": [
            {
                "supplier_id": supplier_id,
                "visible_structure_types": sorted(supplier_types.get(supplier_id) or set()),
                "posture_states": {
                    dimension: (
                        "held" if families & (supplier_types.get(supplier_id) or set())
                        else "not_present_in_view"
                    )
                    for dimension, families in dimensions.items()
                },
            }
            for supplier_id in supplier_ids
        ],
    }


def compile_working_view(
    request: Mapping[str, Any],
    artifacts: Sequence[Mapping[str, Any]],
    *,
    semantic_plan: Mapping[str, Any] | None = None,
    representation_plan: Mapping[str, Any] | None = None,
    budgets: Mapping[str, int] | None = None,
    forced_include_ids: Sequence[str] = (),
    deep_focus_ids: Sequence[str] = (),
    parent_view_id: str | None = None,
) -> dict[str, Any]:
    validate_operation_request(request)
    catalogue = build_canonical_catalogue(request, artifacts)
    budget = dict(DEFAULT_BUDGET)
    if budgets:
        if set(budgets) - set(budget):
            raise ValueError("unknown compiler budget")
        budget.update(budgets)
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in budget.values()):
        raise ValueError("compiler budgets must be positive integers")

    semantic = validate_semantic_relevance_plan(semantic_plan, request, catalogue) if semantic_plan else None
    representation = validate_representation_plan(
        representation_plan or build_default_representation_plan(request), request, catalogue
    )
    # An intelligent representation planner may add further summary-mode types,
    # but it cannot silently expand task-profile summaries back into full objects.
    # Full content is obtained through an explicit focus request instead.
    default_representation = build_default_representation_plan(request)
    representation = copy.deepcopy(representation)
    representation["collapse_object_types"] = sorted(set(
        map(str, representation["collapse_object_types"])
    ) | set(map(str, default_representation["collapse_object_types"])))
    mandatory = _mandatory_ids(request["operation"], catalogue, request["focus"])
    forced = set(map(str, forced_include_ids))
    if not forced <= set(catalogue):
        raise ValueError("forced compiler inclusion cites unknown canonical object")
    deep_focus = set(map(str, deep_focus_ids))
    if not deep_focus <= set(catalogue):
        raise ValueError("deep focus cites unknown canonical object")
    semantic_landmarks = {
        item["canonical_id"] for item in (semantic or {}).get("proposed_context") or []
        if item["disposition"] == "landmark"
    }
    semantic_focus = {
        item["canonical_id"] for item in (semantic or {}).get("proposed_context") or []
        if item["disposition"] == "focus"
    }
    deep_focus |= semantic_focus
    selected_ids = mandatory | forced | semantic_landmarks | deep_focus
    missing_protected = mandatory - selected_ids
    if missing_protected:
        raise ValueError("compiler selection omitted protected context")

    # Semantic landmarks/focus are not advisory decoration.  Before rendering,
    # reserve the exact compact-core-plus-selected-context footprint.  This
    # prevents the historical behaviour where protected orientation consumed the
    # budget first and the worker received a view that claimed to focus something
    # it could only reach through a handle.
    visible_semantic_ids = semantic_landmarks | semantic_focus
    required_initial_ids = mandatory | forced | visible_semantic_ids
    reservation_rendered = [
        _render_item(
            catalogue[canonical_id],
            set(representation["collapse_object_types"]) | {
                catalogue[item_id]["object_type"] for item_id in semantic_landmarks
            },
            deep_focus,
        )
        for canonical_id in sorted(required_initial_ids, key=lambda value: _sort_key(catalogue[value]))
    ]
    reservation_bytes = sum(_bytes(item) for item in reservation_rendered)
    reservation_fits = (
        len(reservation_rendered) <= budget["max_items"]
        and reservation_bytes <= budget["max_serialized_bytes"]
    )
    focus_reservation = {
        "status": (
            "not_requested" if not visible_semantic_ids
            else "reserved" if reservation_fits else "failed"
        ),
        "semantic_visible_ids": sorted(visible_semantic_ids),
        "required_initial_ids": sorted(required_initial_ids),
        "required_initial_items": len(reservation_rendered),
        "required_initial_serialized_bytes": reservation_bytes,
        "budget": copy.deepcopy(budget),
    }

    ordered = [catalogue[canonical_id] for canonical_id in sorted(selected_ids, key=lambda value: _sort_key(catalogue[value]))]
    included: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    used = 0
    for item in ordered:
        rendered = _render_item(
            item,
            set(representation["collapse_object_types"]) | {
                catalogue[canonical_id]["object_type"] for canonical_id in semantic_landmarks
            },
            deep_focus,
        )
        size = _bytes(rendered)
        if len(included) < budget["max_items"] and used + size <= budget["max_serialized_bytes"]:
            included.append(item)
            used += size
        else:
            overflow.append({
                "canonical_id": item["canonical_id"], "object_type": item["object_type"],
                "protected": item["protected"], "reason": "selected object exceeded working-memory budget",
                "serialized_bytes": size,
            })
    semantic_overflow = {
        item["canonical_id"] for item in overflow
    } & visible_semantic_ids
    if semantic_overflow:
        # The receipt exposes exactly why this is unusable.  Callers must not
        # treat it as an ordinary bounded-overflow view and run the judgement.
        focus_reservation["overflowed_semantic_ids"] = sorted(semantic_overflow)
        status = "focus_reservation_failed"
    elif any(item["protected"] for item in overflow):
        status = "unsafe_overflow"
    else:
        status = "ready" if not overflow else "bounded_overflow"

    semantic_expandable = {
        item["canonical_id"] for item in (semantic or {}).get("proposed_context") or [] if item["disposition"] == "expandable"
    }
    excluded_ids = set(catalogue) - {item["canonical_id"] for item in included} - {item["canonical_id"] for item in overflow}
    handles = [
        {"handle": f"ACX:{canonical_id}", "canonical_id": canonical_id, "object_type": catalogue[canonical_id]["object_type"]}
        for canonical_id in sorted(excluded_ids | semantic_expandable)
    ]
    receipt = {
        "mandatory_ids": sorted(mandatory),
        "semantic_landmark_ids": sorted(semantic_landmarks),
        "semantic_focus_ids": sorted(semantic_focus),
        "forced_included_ids": sorted(forced),
        "deep_focus_ids": sorted(deep_focus),
        "focus_reservation": focus_reservation,
        "included": [
            {"canonical_id": item["canonical_id"], "object_type": item["object_type"], "protected": item["protected"], "reason": item["reason"]}
            for item in included
        ],
        "expandable": handles,
        "excluded": [
            {"canonical_id": canonical_id, "object_type": catalogue[canonical_id]["object_type"], "reason": "not selected for this operation view"}
            for canonical_id in sorted(excluded_ids - semantic_expandable)
        ],
        "overflow": overflow,
    }
    result = {
        "contract_version": COMPILER_VERSION,
        "view_id": None,
        "request_id": request["request_id"],
        "operation": request["operation"],
        "stage": request["stage"],
        "operation_focus": copy.deepcopy(request.get("focus") or {}),
        "source_artifacts": copy.deepcopy(request["source_artifacts"]),
        "authority_envelope_id": request["authority_envelope"]["envelope_id"],
        "parent_view_id": parent_view_id,
        "compiler_status": status,
        "budgets": {**budget, "actual_items": len(included), "actual_serialized_bytes": used},
        "semantic_plan": copy.deepcopy(semantic),
        "representation_plan": representation,
        "operation_coordinates": _operation_coordinates(request, included),
        "working_memory": _render_sections(
            included, representation, full_content_ids=deep_focus,
            operation=request["operation"],
        ),
        "navigation": {"handles": handles, "same_snapshot_only": True},
        "inclusion_receipt": receipt,
        "projection_guards": {
            "canonical_read_only": True,
            "authority_preserved": True,
            "protected_context_omitted": False,
            "model_truth_changes": 0,
            "canonical_writes": 0,
        },
    }
    result["view_id"] = "CWV-" + _hash({key: value for key, value in result.items() if key != "view_id"}, 16)
    result["content_hash"] = _hash(result, 64)
    validate_compiled_working_view(result, request)
    return result


def validate_compiled_working_view(view: Mapping[str, Any], request: Mapping[str, Any]) -> dict[str, Any]:
    validate_operation_request(request)
    if not isinstance(view, Mapping) or view.get("contract_version") != COMPILER_VERSION:
        raise ValueError("unsupported compiled working view")
    payload = copy.deepcopy(dict(view))
    supplied_hash = payload.pop("content_hash", None)
    if supplied_hash != _hash(payload, 64):
        raise ValueError("compiled working view content hash is invalid")
    supplied_id = payload.pop("view_id", None)
    if supplied_id != "CWV-" + _hash(payload, 16):
        raise ValueError("compiled working view identity is invalid")
    if view.get("request_id") != request.get("request_id") or view.get("operation") != request.get("operation"):
        raise ValueError("compiled working view does not bind operation request")
    if view.get("operation_focus") != (request.get("focus") or {}):
        raise ValueError("compiled working view operation focus is stale")
    if view.get("source_artifacts") != request.get("source_artifacts"):
        raise ValueError("compiled working view source artifacts are stale")
    if view.get("authority_envelope_id") != request["authority_envelope"]["envelope_id"]:
        raise ValueError("compiled working view authority envelope is stale")
    if view.get("compiler_status") not in {
        "ready", "bounded_overflow", "unsafe_overflow", "focus_reservation_failed",
    }:
        raise ValueError("compiled working view status is invalid")
    if view.get("compiler_status") == "unsafe_overflow" and not any(
        item.get("protected") for item in (view.get("inclusion_receipt") or {}).get("overflow") or []
    ):
        raise ValueError("unsafe overflow lacks a protected overflow object")
    reservation = (view.get("inclusion_receipt") or {}).get("focus_reservation") or {}
    if view.get("compiler_status") == "focus_reservation_failed":
        overflow_ids = {
            str(item.get("canonical_id"))
            for item in (view.get("inclusion_receipt") or {}).get("overflow") or []
        }
        semantic_ids = set(map(str, reservation.get("semantic_visible_ids") or []))
        if reservation.get("status") != "failed" or not (overflow_ids & semantic_ids):
            raise ValueError("focus reservation failure lacks an explicit semantic-overflow receipt")
    guards = view.get("projection_guards") or {}
    if guards != {
        "canonical_read_only": True,
        "authority_preserved": True,
        "protected_context_omitted": False,
        "model_truth_changes": 0,
        "canonical_writes": 0,
    }:
        raise ValueError("compiled working view projection guards are invalid")
    return copy.deepcopy(dict(view))


def build_navigation_request(
    base_view: Mapping[str, Any], request: Mapping[str, Any], *, action: str,
    canonical_ids: Sequence[str] = (), object_types: Sequence[str] = (),
    representation_plan: Mapping[str, Any] | None = None, reason: str,
) -> dict[str, Any]:
    validate_compiled_working_view(base_view, request)
    if action not in {"expand", "focus", "alternate_view"}:
        raise ValueError("working-memory navigation action is invalid")
    ids = sorted(set(map(str, canonical_ids)))
    types = sorted(set(map(str, object_types)))
    if action == "expand" and not ids:
        raise ValueError("expansion requires canonical IDs")
    if action == "focus" and not ids:
        raise ValueError("focus requires canonical IDs")
    if action == "alternate_view" and representation_plan is None:
        raise ValueError("alternate view requires a representation plan")
    result = {
        "contract_version": NAVIGATION_REQUEST_VERSION,
        "navigation_id": None,
        "request_id": request["request_id"],
        "base_view_id": base_view["view_id"],
        "source_artifacts": copy.deepcopy(base_view["source_artifacts"]),
        "action": action,
        "canonical_ids": ids,
        "object_types": types,
        "representation_plan": copy.deepcopy(representation_plan),
        "reason": _text(reason, "navigation reason"),
        "same_snapshot_only": True,
    }
    result["navigation_id"] = "WMN-" + _hash({key: value for key, value in result.items() if key != "navigation_id"}, 16)
    return result


def apply_navigation_request(
    navigation: Mapping[str, Any], base_view: Mapping[str, Any], request: Mapping[str, Any],
    artifacts: Sequence[Mapping[str, Any]], *, semantic_plan: Mapping[str, Any] | None = None,
    budgets: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    validate_compiled_working_view(base_view, request)
    if not isinstance(navigation, Mapping) or navigation.get("contract_version") != NAVIGATION_REQUEST_VERSION:
        raise ValueError("unsupported working-memory navigation request")
    payload = {key: value for key, value in navigation.items() if key != "navigation_id"}
    if navigation.get("navigation_id") != "WMN-" + _hash(payload, 16):
        raise ValueError("working-memory navigation identity is invalid")
    if navigation.get("request_id") != request["request_id"] or navigation.get("base_view_id") != base_view["view_id"]:
        raise ValueError("working-memory navigation does not bind base view")
    if navigation.get("source_artifacts") != base_view.get("source_artifacts") or navigation.get("same_snapshot_only") is not True:
        raise ValueError("working-memory navigation attempted to change canonical snapshot")
    action = navigation.get("action")
    representation = navigation.get("representation_plan") if action == "alternate_view" else base_view["representation_plan"]
    forced = navigation.get("canonical_ids") or [] if action in {"expand", "focus"} else []
    deep_focus = navigation.get("canonical_ids") or [] if action == "focus" else []
    return compile_working_view(
        request, artifacts, semantic_plan=semantic_plan or base_view.get("semantic_plan"),
        representation_plan=representation, budgets=budgets,
        forced_include_ids=forced, deep_focus_ids=deep_focus,
        parent_view_id=base_view["view_id"],
    )


def build_reasoning_session_receipt(
    request: Mapping[str, Any], views: Sequence[Mapping[str, Any]], *,
    worker: Mapping[str, Any], proposal: Mapping[str, Any], validation: Mapping[str, Any],
    accepted_transition_id: str | None = None,
) -> dict[str, Any]:
    validate_operation_request(request)
    if not isinstance(views, Sequence) or isinstance(views, (str, bytes)) or not views:
        raise ValueError("reasoning session requires at least one compiled view")
    previous_id: str | None = None
    normalized_views = []
    for view in views:
        validate_compiled_working_view(view, request)
        if previous_id is None and view.get("parent_view_id") is not None:
            raise ValueError("first reasoning-session view cannot have a parent")
        if previous_id is not None and view.get("parent_view_id") != previous_id:
            raise ValueError("reasoning-session view lineage is discontinuous")
        normalized_views.append({
            "view_id": view["view_id"], "content_hash": view["content_hash"],
            "representation_family": view["representation_plan"]["family"],
            "compiler_status": view["compiler_status"],
        })
        previous_id = view["view_id"]
    if not isinstance(worker, Mapping) or not worker.get("model") or not worker.get("prompt_contract"):
        raise ValueError("reasoning session worker identity is incomplete")
    if not isinstance(proposal, Mapping) or not isinstance(validation, Mapping):
        raise ValueError("reasoning session proposal and validation must be objects")
    result = {
        "contract_version": REASONING_SESSION_VERSION,
        "session_id": None,
        "request_id": request["request_id"],
        "operation": request["operation"],
        "source_artifacts": copy.deepcopy(request["source_artifacts"]),
        "views": normalized_views,
        "final_view_id": normalized_views[-1]["view_id"],
        "worker": copy.deepcopy(dict(worker)),
        "proposal": copy.deepcopy(dict(proposal)),
        "validation": copy.deepcopy(dict(validation)),
        "accepted_transition_id": accepted_transition_id,
    }
    result["session_id"] = "RSR-" + _hash({key: value for key, value in result.items() if key != "session_id"}, 16)
    result["content_hash"] = _hash(result, 64)
    return result


def _normalise_material_propositions(values: Any, catalogue_ids: set[str]) -> dict[str, dict[str, Any]]:
    if not isinstance(values, list):
        raise ValueError("material propositions must be a list")
    result: dict[str, dict[str, Any]] = {}
    required = {
        "proposition_key", "proposition_type", "subjects", "conclusion",
        "epistemic_status", "dependency_ids", "materiality",
    }
    for item in values:
        if not isinstance(item, Mapping) or set(item) != required:
            raise ValueError("material proposition fields are invalid")
        key = _text(item.get("proposition_key"), "proposition_key")
        if key in result:
            raise ValueError("material proposition keys must be unique per representation")
        if not isinstance(item.get("subjects"), Mapping) or not item["subjects"]:
            raise ValueError("material proposition subjects are required")
        dependencies = item.get("dependency_ids")
        if not isinstance(dependencies, list) or len(dependencies) != len(set(map(str, dependencies))):
            raise ValueError("material proposition dependencies are invalid")
        if not set(map(str, dependencies)) <= catalogue_ids:
            raise ValueError("material proposition cites unknown compiler dependency")
        result[key] = {
            "proposition_key": key,
            "proposition_type": _text(item.get("proposition_type"), "proposition_type"),
            "subjects": copy.deepcopy(dict(item["subjects"])),
            "conclusion": _text(item.get("conclusion"), "proposition conclusion"),
            "epistemic_status": _text(item.get("epistemic_status"), "proposition epistemic_status"),
            "dependency_ids": sorted(map(str, dependencies)),
            "materiality": _text(item.get("materiality"), "proposition materiality"),
        }
    return result


def build_representation_stability_report(
    request: Mapping[str, Any], artifacts: Sequence[Mapping[str, Any]],
    variants: Sequence[Mapping[str, Any]], *, diagnoses: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Compare load-bearing propositions across legitimate views without voting.

    The comparison is structural.  A diagnosis may explain a divergence, but the
    report never selects a winning view or treats a majority as truth.
    """
    validate_operation_request(request)
    catalogue = build_canonical_catalogue(request, artifacts)
    if not isinstance(variants, Sequence) or isinstance(variants, (str, bytes)) or len(variants) < 2:
        raise ValueError("representation stability requires at least two variants")
    normalized: list[dict[str, Any]] = []
    seen_views: set[str] = set()
    seen_families: set[str] = set()
    for variant in variants:
        if not isinstance(variant, Mapping) or set(variant) != {"view", "material_propositions"}:
            raise ValueError("representation variant fields are invalid")
        view = validate_compiled_working_view(variant["view"], request)
        if view["view_id"] in seen_views:
            raise ValueError("representation stability variants require distinct views")
        seen_views.add(view["view_id"])
        family = str(view["representation_plan"]["family"])
        seen_families.add(family)
        normalized.append({
            "view_id": view["view_id"], "representation_family": family,
            "propositions": _normalise_material_propositions(
                variant["material_propositions"], set(catalogue)
            ),
        })
    if len(seen_families) < 2:
        raise ValueError("representation stability requires distinct legitimate layouts")

    keys = sorted(set().union(*(set(item["propositions"]) for item in normalized)))
    stable: list[str] = []
    divergent: list[dict[str, Any]] = []
    for key in keys:
        present = [item for item in normalized if key in item["propositions"]]
        missing_view_ids = [item["view_id"] for item in normalized if key not in item["propositions"]]
        values = [
            {
                "view_id": item["view_id"], "representation_family": item["representation_family"],
                **item["propositions"][key],
            }
            for item in present
        ]
        signatures = {
            _json({
                "proposition_type": value["proposition_type"], "subjects": value["subjects"],
                "conclusion": value["conclusion"], "epistemic_status": value["epistemic_status"],
                "dependency_ids": value["dependency_ids"], "materiality": value["materiality"],
            })
            for value in values
        }
        if not missing_view_ids and len(signatures) == 1:
            stable.append(key)
        else:
            dependency_sets = {tuple(value["dependency_ids"]) for value in values}
            detected = (
                "representation_omission"
                if missing_view_ids or len(dependency_sets) > 1 else
                "requires_diagnosis"
            )
            divergent.append({
                "proposition_key": key, "variants": values,
                "missing_view_ids": missing_view_ids,
                "detected_cause": detected,
                "diagnosis": None,
            })

    allowed_causes = {
        "representation_omission", "representation_salience", "model_variance",
        "genuine_evidential_instability",
    }
    diagnosis_by_key: dict[str, dict[str, Any]] = {}
    for item in diagnoses:
        if not isinstance(item, Mapping) or set(item) != {
            "proposition_key", "cause", "reason", "evidence_or_relationship_ids",
        }:
            raise ValueError("representation stability diagnosis fields are invalid")
        key = _text(item.get("proposition_key"), "stability diagnosis proposition_key")
        if key in diagnosis_by_key or item.get("cause") not in allowed_causes:
            raise ValueError("representation stability diagnosis cause or key is invalid")
        ids = item.get("evidence_or_relationship_ids")
        if not isinstance(ids, list) or not set(map(str, ids)) <= set(catalogue):
            raise ValueError("representation stability diagnosis cites unknown canonical object")
        diagnosis_by_key[key] = {
            "cause": item["cause"], "reason": _text(item.get("reason"), "stability diagnosis reason"),
            "evidence_or_relationship_ids": sorted(map(str, ids)),
        }
    divergent_keys = {item["proposition_key"] for item in divergent}
    if not set(diagnosis_by_key) <= divergent_keys:
        raise ValueError("stability diagnosis names a non-divergent proposition")
    for item in divergent:
        if item["proposition_key"] in diagnosis_by_key:
            item["diagnosis"] = diagnosis_by_key[item["proposition_key"]]

    unresolved = [item["proposition_key"] for item in divergent if item["diagnosis"] is None]
    result = {
        "contract_version": STABILITY_REPORT_VERSION,
        "report_id": None,
        "request_id": request["request_id"],
        "operation": request["operation"],
        "source_artifacts": copy.deepcopy(request["source_artifacts"]),
        "views": [
            {"view_id": item["view_id"], "representation_family": item["representation_family"]}
            for item in normalized
        ],
        "stable_proposition_keys": stable,
        "divergent_propositions": divergent,
        "unresolved_diagnosis_keys": unresolved,
        "materially_stable": not divergent,
        "requires_reconciliation": bool(divergent),
        "majority_vote_used": False,
        "selected_view_id": None,
    }
    result["report_id"] = "RSRPT-" + _hash({key: value for key, value in result.items() if key != "report_id"}, 16)
    result["content_hash"] = _hash(result, 64)
    return result

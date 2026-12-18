#!/usr/bin/env python3
"""Deterministic intelligence-state primitives for clean active-board Stage C.

The module is deliberately proposal/model free.  It builds and validates the
first canonical Stage C evidence structures, opportunity-relative
understandings, and material uncertainties before ``active_board_stage_c``
appends them to an immutable investigation revision.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Mapping, Sequence


EVIDENCE_STRUCTURE_VERSION = "stage_c_evidence_structure.v1"
UNDERSTANDING_VERSION = "stage_c_board_understanding.v1"
UNCERTAINTY_VERSION = "stage_c_uncertainty.v1"

STRUCTURE_TYPES = {
    "opportunity_provenance", "cpv_appointment_history", "appointment_sequence",
    "relationship_chronology", "award_value_profile", "temporal_evidence_profile",
    "source_coverage_profile", "website_capability_portfolio", "registration_profile",
    "buyer_category_history", "comparative_coverage_profile", "service_example_set",
    "award_relationship_value_temporal_profile", "official_award_scope_profile",
    "delivery_geography_evidence_profile",
}
UNDERSTANDING_TYPES = {
    "capability_posture", "requirement_posture", "relationship_posture",
    "trajectory_posture", "delivery_posture", "scale_posture", "geographic_posture",
    "buyer_pattern", "evidence_conflict", "absolute_strength", "absolute_risk",
    "blocker_hypothesis", "comparative_edge", "field_pattern", "opportunity_readiness",
}
UNDERSTANDING_STATUSES = {
    "proposed", "reasoned_hypothesis", "provisionally_supported", "supported",
    "challenged", "source_blocked", "superseded", "retired_immaterial",
}
UNCERTAINTY_STATUSES = {
    "open", "funded", "researching", "partially_answered", "answered",
    "source_blocked", "exhausted", "superseded", "no_longer_material",
}
LOCAL_SCOPES = {"buyer", "supplier", "supplier_buyer", "supplier_requirement", "temporal"}
HIGHER_SCOPES = {"comparative_field", "opportunity"}
INTERPRETIVE_STRUCTURE_TERMS = {
    "capability", "preference", "success", "fit", "edge", "weakness", "blocker", "winner",
}


def _hash(value: Any, length: int = 20) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _ordered_ids(values: Sequence[Any]) -> list[str]:
    return sorted({str(value) for value in values if value not in (None, "")})


def _require(mapping: Mapping[str, Any], fields: set[str], label: str) -> None:
    missing = sorted(field for field in fields if field not in mapping)
    if missing:
        raise ValueError(f"{label} missing required fields: {', '.join(missing)}")


def _contains_interpretive_language(value: Any) -> bool:
    if isinstance(value, str):
        words = set(value.lower().replace("-", " ").replace("/", " ").split())
        return bool(words & INTERPRETIVE_STRUCTURE_TERMS)
    if isinstance(value, Mapping):
        return any(_contains_interpretive_language(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_interpretive_language(item) for item in value)
    return False


def _official_release_observation(stage_c: Mapping[str, Any]) -> Mapping[str, Any]:
    ocid = str((stage_c.get("opportunity") or {}).get("ocid") or "")
    for result in (stage_c.get("c0_enrichment") or {}).get("results") or []:
        for observation in result.get("observations") or []:
            subject = observation.get("subject") or {}
            if (
                observation.get("predicate") == "official_opportunity_release"
                and str(subject.get("subject_type")) == "opportunity"
                and str(subject.get("subject_id")) == ocid
            ):
                return observation
    raise ValueError("opportunity provenance requires a held official opportunity-release observation")


def _supplier(stage_b: Mapping[str, Any], supplier_id: int) -> Mapping[str, Any]:
    for item in stage_b.get("supplier_columns") or []:
        if int(item.get("supplier_id")) == int(supplier_id):
            return item
    raise ValueError("supplier does not resolve in Stage B frozen field")


def _held_observation_ids(stage_c: Mapping[str, Any], supplier_id: int) -> set[str]:
    values: set[str] = set()
    for row in (stage_c.get("field_state") or {}).get("requirement_rows") or []:
        cell = (row.get("cells") or {}).get(str(supplier_id)) or {}
        for observation in ((cell.get("reusable_graph_retrieval") or {}).get("observations") or []):
            if observation.get("observation_id"):
                values.add(str(observation["observation_id"]))
    # Stage C retains the exact award event IDs in the frozen supplier column even
    # when its compact reusable-evidence index intentionally omits raw observations.
    # These are valid historical evidence references; the index itself remains only
    # coverage context, never a fabricated individual claim citation.
    supplier = next(
        (item for item in (stage_c.get("field_state") or {}).get("suppliers") or []
         if int(item.get("supplier_id")) == int(supplier_id)), None,
    )
    if supplier:
        values.update(str(value) for value in supplier.get("historical_basis_refs") or [])
    return values


def _structure_id(structure: Mapping[str, Any]) -> str:
    """Content-address a replayable structure, excluding only its revision coordinate."""
    return "EFS-" + _hash([
        structure["structure_type"], structure["subjects"],
        _ordered_ids(structure.get("input_evidence_ids") or []),
        _ordered_ids(structure.get("input_episode_ids") or []),
        structure["derivation_version"], structure["source_state_hash"],
    ], 16)


def build_opportunity_provenance(
    stage_c: Mapping[str, Any], *, created_revision: int,
) -> dict[str, Any]:
    """Build an authoritative, non-interpretive opportunity provenance structure."""
    observation = _official_release_observation(stage_c)
    opportunity = copy.deepcopy(stage_c.get("opportunity") or {})
    source_refs = observation.get("source_refs") or []
    source_state_hash = _hash({
        "stage_b_content_hash": stage_c.get("stage_b_content_hash"),
        "official_release": observation,
    }, 64)
    structure = {
        "structure_id": "",
        "contract_version": EVIDENCE_STRUCTURE_VERSION,
        "structure_type": "opportunity_provenance",
        "scope": "opportunity",
        "subjects": {"opportunity": {"ocid": opportunity.get("ocid")}, "buyer": {
            "buyer_id": opportunity.get("buyer_id"), "name": opportunity.get("buyer"),
        }},
        "requirement_row_ids": [],
        "input_evidence_ids": [str(observation["observation_id"])],
        "input_episode_ids": [],
        "computed_values": {
            "ocid": opportunity.get("ocid"), "title": opportunity.get("title"),
            "buyer": opportunity.get("buyer"), "buyer_id": opportunity.get("buyer_id"),
            "primary_cpv": opportunity.get("primary_cpv"),
            "additional_cpvs": list(opportunity.get("additional_cpvs") or []),
            "source": opportunity.get("source"), "notice_url": opportunity.get("notice_url"),
            "value": opportunity.get("value"), "deadline": opportunity.get("deadline"),
            "official_release_source_refs": copy.deepcopy(source_refs),
        },
        "coverage": {field: {"known": opportunity.get(field) is not None} for field in (
            "title", "buyer", "primary_cpv", "source", "notice_url", "value", "deadline",
        )},
        "temporal_bounds": {"deadline": opportunity.get("deadline"), "observed_at": observation.get("observed_at")},
        "derivation_method": "held_stage_c_official_release_projection",
        "derivation_version": "v1",
        "source_state_hash": source_state_hash,
        "created_revision": created_revision,
    }
    structure["structure_id"] = _structure_id(structure)
    return validate_evidence_structure(structure, known_evidence_ids={str(observation["observation_id"])})


def build_exact_primary_appointment_history(
    stage_b: Mapping[str, Any], stage_c: Mapping[str, Any], supplier_id: int, *, created_revision: int,
) -> dict[str, Any]:
    """Build a reproducible exact-primary appointment view for one frozen supplier."""
    supplier = _supplier(stage_b, supplier_id)
    frozen = set((stage_c.get("frozen_field") or {}).get("supplier_ids") or [])
    if int(supplier_id) not in {int(value) for value in frozen}:
        raise ValueError("appointment structure supplier leaves Stage C frozen field")
    history = supplier.get("appointment_history_exact_primary_8") or {}
    episodes = copy.deepcopy(history.get("episodes") or [])
    events = copy.deepcopy(history.get("events") or [])
    if not episodes:
        raise ValueError("exact-primary appointment structure requires held episodes")
    episode_ids = _ordered_ids(item.get("episode_id") for item in episodes)
    evidence_ids = _ordered_ids(item.get("event_id") for item in events)
    coverage = copy.deepcopy(history.get("coverage") or {})
    source_state_hash = _hash({
        "stage_b_content_hash": stage_b.get("content_hash"), "supplier_id": supplier_id,
        "episode_ids": episode_ids, "event_ids": evidence_ids,
    }, 64)
    compact_episodes = [{
        "episode_id": item.get("episode_id"), "eligible_for_sequence": item.get("eligible_for_sequence"),
        "buyer": list(item.get("buyers") or []), "award_dates": list(item.get("award_dates") or []),
        "cpvs": list(item.get("cpvs") or []), "titles": list(item.get("titles") or []),
        "coverage": {
            "description_held": False,
            "value_held": bool(item.get("known_values")),
            "procurement_route_held": False,
            "contract_dates_held": bool(item.get("earliest_contract_start") or item.get("latest_contract_end")),
            "buyer_type_held": False,
        },
    } for item in episodes]
    structure = {
        "structure_id": "",
        "contract_version": EVIDENCE_STRUCTURE_VERSION,
        "structure_type": "cpv_appointment_history",
        "scope": "supplier",
        "subjects": {"supplier": {"supplier_id": int(supplier_id), "name": supplier.get("name")}, "opportunity": {
            "ocid": (stage_b.get("opportunity") or {}).get("ocid"),
            "primary_cpv": (stage_b.get("opportunity") or {}).get("primary_cpv"),
        }},
        "requirement_row_ids": [],
        "input_evidence_ids": evidence_ids,
        "input_episode_ids": episode_ids,
        "computed_values": {
            "stage_b_content_hash": stage_b.get("content_hash"),
            "exact_primary_cpv": (stage_b.get("opportunity") or {}).get("primary_cpv"),
            "episode_count": len(episodes),
            "eligible_episode_count": sum(bool(item.get("eligible_for_sequence")) for item in episodes),
            "episodes": compact_episodes,
        },
        "coverage": coverage,
        "temporal_bounds": {
            "first_recorded_award_date": (history.get("sequence") or {}).get("first_eligible_award_date"),
            "latest_recorded_award_date": (history.get("sequence") or {}).get("latest_eligible_award_date"),
        },
        "derivation_method": "held_stage_b_exact_primary_episode_projection",
        "derivation_version": "v1",
        "source_state_hash": source_state_hash,
        "created_revision": created_revision,
    }
    structure["structure_id"] = _structure_id(structure)
    return validate_evidence_structure(
        structure, known_evidence_ids=set(evidence_ids), known_episode_ids=set(episode_ids),
    )


def validate_evidence_structure(
    structure: Mapping[str, Any], *, known_evidence_ids: set[str] | None = None,
    known_episode_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Validate the deterministic evidence-structure contract and input lineage."""
    _require(structure, {
        "structure_id", "contract_version", "structure_type", "scope", "subjects",
        "requirement_row_ids", "input_evidence_ids", "input_episode_ids", "computed_values",
        "coverage", "temporal_bounds", "derivation_method", "derivation_version",
        "source_state_hash", "created_revision",
    }, "evidence structure")
    if structure.get("contract_version") != EVIDENCE_STRUCTURE_VERSION:
        raise ValueError("unsupported evidence structure contract")
    if structure.get("structure_type") not in STRUCTURE_TYPES:
        raise ValueError("unsupported evidence structure type")
    if structure.get("scope") not in LOCAL_SCOPES | HIGHER_SCOPES:
        raise ValueError("invalid evidence structure scope")
    if not isinstance(structure.get("subjects"), Mapping) or not structure["subjects"]:
        raise ValueError("evidence structure requires subjects")
    if not isinstance(structure.get("created_revision"), int) or structure["created_revision"] < 1:
        raise ValueError("evidence structure created_revision is invalid")
    evidence_ids = _ordered_ids(structure.get("input_evidence_ids") or [])
    episode_ids = _ordered_ids(structure.get("input_episode_ids") or [])
    if evidence_ids != list(structure.get("input_evidence_ids") or []):
        raise ValueError("evidence structure input evidence IDs must be unique and ordered")
    if episode_ids != list(structure.get("input_episode_ids") or []):
        raise ValueError("evidence structure input episode IDs must be unique and ordered")
    if known_evidence_ids is not None and not set(evidence_ids) <= known_evidence_ids:
        raise ValueError("evidence structure input evidence does not resolve")
    if known_episode_ids is not None and not set(episode_ids) <= known_episode_ids:
        raise ValueError("evidence structure input episode does not resolve")
    if _contains_interpretive_language({
        "computed_values": structure.get("computed_values"), "coverage": structure.get("coverage"),
        "temporal_bounds": structure.get("temporal_bounds"),
    }):
        raise ValueError("evidence structure contains interpretive language")
    if structure.get("structure_id") != _structure_id(structure):
        raise ValueError("evidence structure ID does not match its content")
    normalized = copy.deepcopy(dict(structure))
    normalized["content_hash"] = _hash({key: value for key, value in normalized.items() if key != "content_hash"}, 64)
    return normalized


def build_comparative_coverage_profile(
    stage_c: Mapping[str, Any], *, created_revision: int,
) -> dict[str, Any]:
    """Project comparable held-record coverage across the immutable field.

    This is deliberately a map of record presence, counts, dates and source
    availability.  It is not a supplier assessment and must remain usable even
    where a supplier has an older, narrower structure family.
    """
    supplier_ids = [int(value) for value in (stage_c.get("frozen_field") or {}).get("supplier_ids") or []]
    structures = (stage_c.get("investigation_state") or {}).get("evidence_structures") or []
    by_supplier: dict[int, dict[str, Mapping[str, Any]]] = {supplier_id: {} for supplier_id in supplier_ids}
    field_suppliers = {
        int(item["supplier_id"]): item for item in ((stage_c.get("field_state") or {}).get("suppliers") or [])
        if item.get("supplier_id") is not None
    }
    for structure in structures:
        supplier_id = ((structure.get("subjects") or {}).get("supplier") or {}).get("supplier_id")
        if supplier_id is not None and int(supplier_id) in by_supplier:
            by_supplier[int(supplier_id)][str(structure.get("structure_type"))] = structure

    def history_value(supplier_id: int, family: str, field: str) -> Any:
        computed = ((by_supplier[supplier_id].get("cpv_appointment_history") or {}).get("computed_values") or {})
        history = computed.get("history_scopes") or {}
        value = ((history.get(family) or {}).get(field))
        if value is not None:
            return value
        # r11 Penumbra uses the accepted compact exact-primary episode variant,
        # before the multi-family initializer projection existed.  Derive only
        # dimensions explicitly present in those held episodes; do not fabricate
        # additional-family evidence from their absence.
        episodes = computed.get("episodes") or []
        primary = str(computed.get("exact_primary_cpv") or "")
        if field != "recorded_episode_count" or not episodes or not primary:
            return None
        eligible = [item for item in episodes if item.get("eligible_for_sequence")]
        if family == "exact_primary":
            return sum(primary in {str(cpv) for cpv in item.get("cpvs") or []} for item in eligible)
        if family == "six_digit_family":
            return sum(any(str(cpv).startswith(primary[:6]) for cpv in item.get("cpvs") or []) for item in eligible)
        return None

    def relationship_value(supplier_id: int, field: str) -> Any:
        value = (((by_supplier[supplier_id].get("relationship_chronology") or {}).get("computed_values") or {}).get(field))
        if value is not None:
            return value
        # The older compact episode variant retains buyer names.  A known
        # non-match is a receipted zero, not missing relationship coverage.
        if field != "recorded_same_buyer_award_count":
            return None
        computed = ((by_supplier[supplier_id].get("cpv_appointment_history") or {}).get("computed_values") or {})
        episodes = computed.get("episodes") or []
        buyer = str((stage_c.get("opportunity") or {}).get("buyer") or "").casefold()
        if not episodes or not buyer:
            return None
        names = [str(name).casefold() for item in episodes for name in item.get("buyer") or []]
        return sum(name == buyer for name in names) if names else None

    def source_value(supplier_id: int, field: str) -> Any:
        value = (((by_supplier[supplier_id].get("source_coverage_profile") or {}).get("computed_values") or {}).get(field))
        if value is not None:
            return value
        identity = (field_suppliers.get(supplier_id, {}).get("identity_readiness") or {})
        if field == "identity_anchor_status":
            return identity.get("supplier_anchor_status")
        if field == "cached_website":
            return copy.deepcopy(identity.get("cached_website") or {})
        return None

    dimensions = []
    for family in ("exact_primary", "exact_additional", "six_digit_family"):
        values = {str(supplier_id): history_value(supplier_id, family, "recorded_episode_count") for supplier_id in supplier_ids}
        dimensions.append({
            "dimension_id": f"{family}_recorded_episode_count",
            "source_structure_type": "cpv_appointment_history",
            "values_by_supplier": values,
            "coverage": {"present_supplier_ids": sorted(int(key) for key, value in values.items() if value is not None),
                         "absent_supplier_ids": sorted(int(key) for key, value in values.items() if value is None)},
        })
    relationship_values = {str(supplier_id): relationship_value(supplier_id, "recorded_same_buyer_award_count") for supplier_id in supplier_ids}
    dimensions.append({
        "dimension_id": "same_buyer_recorded_award_count", "source_structure_type": "relationship_chronology",
        "values_by_supplier": relationship_values,
        "coverage": {"present_supplier_ids": sorted(int(key) for key, value in relationship_values.items() if value is not None),
                     "absent_supplier_ids": sorted(int(key) for key, value in relationship_values.items() if value is None)},
    })
    identity_values = {str(supplier_id): source_value(supplier_id, "identity_anchor_status") for supplier_id in supplier_ids}
    dimensions.append({
        "dimension_id": "identity_anchor_status", "source_structure_type": "source_coverage_profile",
        "values_by_supplier": identity_values,
        "coverage": {"present_supplier_ids": sorted(int(key) for key, value in identity_values.items() if value is not None),
                     "absent_supplier_ids": sorted(int(key) for key, value in identity_values.items() if value is None)},
    })
    website_values = {
        str(supplier_id): ((source_value(supplier_id, "cached_website") or {}).get("status"))
        for supplier_id in supplier_ids
    }
    dimensions.append({
        "dimension_id": "cached_website_status", "source_structure_type": "source_coverage_profile",
        "values_by_supplier": website_values,
        "coverage": {"present_supplier_ids": sorted(int(key) for key, value in website_values.items() if value is not None),
                     "absent_supplier_ids": sorted(int(key) for key, value in website_values.items() if value is None)},
    })
    source_structure_ids = sorted(str(item.get("structure_id")) for item in structures if item.get("structure_id"))
    structure_types_by_supplier = {
        str(supplier_id): sorted(by_supplier[supplier_id]) for supplier_id in supplier_ids
    }
    structure_type_sets = {tuple(value) for value in structure_types_by_supplier.values()}
    structure = {
        "structure_id": "",
        "contract_version": EVIDENCE_STRUCTURE_VERSION,
        "structure_type": "comparative_coverage_profile",
        "scope": "comparative_field",
        "subjects": {"opportunity": {"ocid": (stage_c.get("opportunity") or {}).get("ocid")},
                     "frozen_field": {"supplier_ids": supplier_ids}},
        "requirement_row_ids": [], "input_evidence_ids": [], "input_episode_ids": [],
        "computed_values": {
            "frozen_supplier_ids": supplier_ids,
            "dimensions": dimensions,
            "structure_types_by_supplier": structure_types_by_supplier,
            "source_structure_ids": source_structure_ids,
            "source_route_options": ["official_award_scope", "official_register", "identity_resolution", "identity_confirmed_website"],
        },
        "coverage": {
            "supplier_count": len(supplier_ids), "dimension_count": len(dimensions),
            "structure_family_count": len(structure_type_sets),
            "all_supplier_ids_present": sorted(by_supplier),
        },
        "temporal_bounds": {"initialized_through_revision": int(stage_c.get("revision") or 0)},
        "derivation_method": "held_stage_c_supplier_structure_coverage_projection",
        "derivation_version": "v1", "source_state_hash": _hash({
            "snapshot_id": stage_c.get("snapshot_id"), "source_structure_ids": source_structure_ids,
            "structure_types_by_supplier": structure_types_by_supplier,
        }, 64), "created_revision": created_revision,
    }
    structure["structure_id"] = _structure_id(structure)
    return validate_evidence_structure(structure)


def build_comparative_planning_task(stage_c: Mapping[str, Any], profile: Mapping[str, Any]) -> dict[str, Any]:
    """Create the one bounded planner task for the canonical field question."""
    question = next((item for item in (stage_c.get("investigation_state") or {}).get("uncertainties") or []
                     if item.get("question_id") == "UNQ-1cba84477ae3ef99"), None)
    if not question or question.get("scope") != "comparative_field":
        raise ValueError("comparative planner requires its canonical field uncertainty")
    return {
        "task_id": "CRT-" + _hash([question["question_id"], profile["structure_id"], "comparative_planning"], 16),
        "task_kind": "comparative_planning", "uncertainty_id": question["question_id"],
        "question": question["question"], "expected_decision_effect": "Select one bounded next investigation question and source route from held field coverage; do not assess suppliers or make a buyer judgement.",
        "proof_test": question["proof_test"], "buyer_frame_ids": list(question["buyer_frame_ids"]),
        "requirement_row_ids": [], "supplier_ids": list(question["supplier_ids"]),
        "allowed_write_targets": {"buyer_frame_item_ids": list(question["buyer_frame_ids"])},
        "planning_bounds": {"max_successor_tasks": 1, "profile_id": profile["structure_id"],
                            "source_route_options": list((profile.get("computed_values") or {}).get("source_route_options") or [])},
        "status": "queued",
    }


def append_comparative_planning_state(
    stage_c: Mapping[str, Any], profile: Mapping[str, Any], task: Mapping[str, Any], *, created_at: str | None = None,
) -> dict[str, Any]:
    """Append only a deterministic profile and its bounded planner task.

    The initialized uncertainty already exists.  Forcing a new understanding or
    uncertainty merely to use the generic intelligence commit would turn this
    structural projection into an interpretation, so this narrow immutable path
    validates and appends the two intended canonical objects directly.
    """
    from active_board_stage_c import _next_revision, _now, _seal_revision, validate_research_task

    next_revision = int(stage_c.get("revision") or 0) + 1
    normalized_profile = validate_evidence_structure(profile)
    if normalized_profile["structure_type"] != "comparative_coverage_profile" or normalized_profile["created_revision"] != next_revision:
        raise ValueError("comparative profile revision or type is invalid")
    existing_structures = {str(item.get("structure_id")) for item in (stage_c.get("investigation_state") or {}).get("evidence_structures") or []}
    if normalized_profile["structure_id"] in existing_structures:
        raise ValueError("comparative profile already exists")
    normalized_task = validate_research_task(stage_c, task)
    if normalized_task.get("task_kind") != "comparative_planning" or normalized_task.get("uncertainty_id") != "UNQ-1cba84477ae3ef99":
        raise ValueError("comparative planning task is invalid")
    existing_tasks = {str(item.get("task_id")) for item in (stage_c.get("investigation_state") or {}).get("research_tasks") or []}
    if normalized_task["task_id"] in existing_tasks:
        raise ValueError("comparative planning task already exists")
    created_at = created_at or _now()
    revised = _next_revision(stage_c, created_at=created_at, stage="comparative_planning_state_committed")
    normalized_task["status"] = "queued"
    normalized_task["created_in_revision"] = revised["revision"]
    revised["investigation_state"]["evidence_structures"].append(normalized_profile)
    revised["investigation_state"]["research_tasks"].append(normalized_task)
    receipt = {
        "receipt_id": "CPR-" + _hash([revised["revision"], normalized_profile["structure_id"], normalized_task["task_id"]], 16),
        "contract_version": "stage_c_comparative_planning_state.v1", "profile_id": normalized_profile["structure_id"],
        "task_id": normalized_task["task_id"], "model_calls": 0, "created_at": created_at,
    }
    revised["investigation_state"]["receipts"].append(receipt)
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash([receipt["receipt_id"], revised["revision"]], 16),
        "event": "comparative_planning_state_committed",
        "finding": "Recorded deterministic field coverage and queued one bounded comparative planning task.",
        "source_refs": [normalized_profile["structure_id"], normalized_task["task_id"], "UNQ-1cba84477ae3ef99"],
        "created_at": created_at,
    })
    return _seal_revision(revised)


def validate_understandings(
    understandings: Sequence[Mapping[str, Any]], *, known_evidence_ids: set[str],
    known_structure_ids: set[str], existing_understandings: Mapping[str, Mapping[str, Any]] | None = None,
    requirement_rows: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Validate material understanding schema, ancestry and acyclic dependencies."""
    existing = dict(existing_understandings or {})
    normalized = [copy.deepcopy(dict(item)) for item in understandings]
    by_id = {str(item.get("understanding_id")): item for item in normalized}
    if len(by_id) != len(normalized) or "" in by_id:
        raise ValueError("understanding IDs must be unique")
    all_ids = set(existing) | set(by_id)
    for item in normalized:
        _require(item, {
            "understanding_id", "contract_version", "scope", "understanding_type", "statement",
            "epistemic_status", "subjects", "requirement_row_ids", "supporting_evidence_ids",
            "supporting_structure_ids", "supporting_understanding_ids", "contrary_evidence_ids",
            "missing_evidence", "coverage_context", "temporal_posture", "confidence_basis",
            "opportunity_specific", "material_effect", "reversal_test", "created_from_question_id",
            "created_revision", "last_reassessed_revision", "supersedes_understanding_id",
        }, "understanding")
        if item["contract_version"] != UNDERSTANDING_VERSION or item["understanding_type"] not in UNDERSTANDING_TYPES:
            raise ValueError("understanding contract or type is invalid")
        if item["scope"] not in LOCAL_SCOPES | HIGHER_SCOPES or item["epistemic_status"] not in UNDERSTANDING_STATUSES:
            raise ValueError("understanding scope or epistemic status is invalid")
        if item["epistemic_status"] == "proposed":
            raise ValueError("proposed understandings are transient and cannot be committed")
        if item["epistemic_status"] == "supported" and item.get("missing_evidence"):
            raise ValueError("supported understanding retains material unknowns")
        if item["opportunity_specific"] is not True:
            raise ValueError("Stage C understanding must be opportunity specific")
        if not str(item["statement"]).strip() or not str(item["material_effect"]).strip() or not str(item["reversal_test"]).strip():
            raise ValueError("understanding requires statement, material effect and reversal test")
        if not set(_ordered_ids(item["supporting_evidence_ids"])) <= known_evidence_ids:
            raise ValueError("understanding supporting evidence does not resolve")
        if not set(_ordered_ids(item["contrary_evidence_ids"])) <= known_evidence_ids:
            raise ValueError("understanding contrary evidence does not resolve")
        if not set(_ordered_ids(item["supporting_structure_ids"])) <= known_structure_ids:
            raise ValueError("understanding supporting structure does not resolve")
        if not set(_ordered_ids(item["supporting_understanding_ids"])) <= all_ids:
            raise ValueError("understanding dependencies do not resolve")
        if item["scope"] in HIGHER_SCOPES and not item["supporting_understanding_ids"]:
            raise ValueError("higher understanding requires lower understanding dependency")
        if (item.get("supersedes_understanding_id") and
                str(item["supersedes_understanding_id"]) not in all_ids - {item["understanding_id"]}):
            raise ValueError("superseded understanding does not resolve")
        for row_id in item["requirement_row_ids"]:
            row = (requirement_rows or {}).get(str(row_id))
            if row and row.get("evidence_bar") == "direct_record" and item.get("requirement_satisfaction"):
                raise ValueError("supplier claim cannot satisfy a direct-record requirement")
        if str(item.get("material_effect")) in {"requirement_satisfied", "not_viable", "settled_edge", "buyer_pick"}:
            raise ValueError("Stage C understanding material effect crosses a forbidden boundary")
    graph = {item["understanding_id"]: _ordered_ids(item["supporting_understanding_ids"]) for item in normalized}
    visiting: set[str] = set()
    visited: set[str] = set()
    def walk(node: str) -> None:
        if node in visiting:
            raise ValueError("understanding dependency cycle")
        if node in visited or node not in graph:
            return
        visiting.add(node)
        for dependency in graph[node]:
            walk(dependency)
        visiting.remove(node)
        visited.add(node)
    for understanding_id in graph:
        walk(understanding_id)
    return normalized


def validate_uncertainties(
    uncertainties: Sequence[Mapping[str, Any]], *, known_understanding_ids: set[str],
) -> list[dict[str, Any]]:
    normalized = [copy.deepcopy(dict(item)) for item in uncertainties]
    ids = [str(item.get("question_id") or "") for item in normalized]
    if len(set(ids)) != len(ids) or "" in ids:
        raise ValueError("uncertainty IDs must be unique")
    for item in normalized:
        _require(item, {
            "question_id", "contract_version", "scope", "question", "linked_understanding_ids",
            "buyer_frame_ids", "requirement_row_ids", "supplier_ids", "why_material",
            "current_posture", "possible_answer_effects", "proof_test", "acceptable_evidence",
            "research_plan", "priority", "expected_decision_value", "estimated_cost", "status",
            "coverage", "attempt_ids", "created_revision", "last_reassessed_revision",
            "supersedes_question_id",
        }, "uncertainty")
        if item["contract_version"] != UNCERTAINTY_VERSION or item["scope"] not in LOCAL_SCOPES | HIGHER_SCOPES:
            raise ValueError("uncertainty contract or scope is invalid")
        if item["status"] not in UNCERTAINTY_STATUSES:
            raise ValueError("uncertainty status is invalid")
        if not str(item["question"]).strip() or not str(item["why_material"]).strip():
            raise ValueError("uncertainty requires question and materiality")
        effects = item["possible_answer_effects"]
        if not isinstance(effects, Mapping) or set(effects) != {
            "if_supported", "if_not_supported", "if_conflicting", "if_source_blocked",
        } or not all(str(value).strip() for value in effects.values()):
            raise ValueError("uncertainty possible answer effects are incomplete")
        if not set(_ordered_ids(item["linked_understanding_ids"])) <= known_understanding_ids:
            raise ValueError("uncertainty linked understanding does not resolve")
    return normalized


def penumbra_vertical_slice(
    stage_b: Mapping[str, Any], stage_c: Mapping[str, Any], *, created_revision: int,
) -> dict[str, Any]:
    """Build the specified no-model Penumbra slice; it does not commit or persist it."""
    penumbra = next((item for item in stage_b.get("supplier_columns") or [] if item.get("name") == "Penumbra"), None)
    if not penumbra:
        raise ValueError("Penumbra does not resolve in Stage B frozen field")
    supplier_id = int(penumbra["supplier_id"])
    structures = [
        build_opportunity_provenance(stage_c, created_revision=created_revision),
        build_exact_primary_appointment_history(stage_b, stage_c, supplier_id, created_revision=created_revision),
    ]
    evidence_ids = _held_observation_ids(stage_c, supplier_id)
    if not evidence_ids:
        raise ValueError("Penumbra understanding requires held supplier evidence")
    row = next((item for item in (stage_c.get("field_state") or {}).get("requirement_rows") or []
                if "specialised forensic care" in str(item.get("text") or "").lower()), None)
    if not row:
        raise ValueError("Penumbra slice requires the specialised-forensic requirement row")
    buyer_frame_ids = [
        item.get("buyer_frame_id")
        for item in (stage_c.get("buyer_frame") or {}).get("items") or []
        if row["row_id"] in (item.get("requirement_row_ids") or [])
    ]
    if not buyer_frame_ids:
        raise ValueError("Penumbra slice requires a buyer-frame driver for the requirement row")
    exact = structures[1]
    understanding = {
        "understanding_id": "UND-" + _hash([supplier_id, row["row_id"], exact["structure_id"], sorted(evidence_ids)], 16),
        "contract_version": UNDERSTANDING_VERSION,
        "scope": "supplier_requirement",
        "understanding_type": "capability_posture",
        "statement": "Penumbra has a recorded exact-primary appointment and current justice-adjacent and community mental-health evidence, supporting category proximity. The held exact-code episode is titled as mental-health peer support and lacks scope detail, so specialised forensic delivery, the two-example threshold and mandatory current registrations remain unresolved.",
        "epistemic_status": "reasoned_hypothesis",
        "subjects": {"supplier_id": supplier_id, "requirement_row_id": row["row_id"]},
        "requirement_row_ids": [row["row_id"]],
        "supporting_evidence_ids": sorted(evidence_ids),
        "supporting_structure_ids": [exact["structure_id"]],
        "supporting_understanding_ids": [],
        "contrary_evidence_ids": [],
        "missing_evidence": ["award_or_release_scope", "two_recent_relevant_examples", "current_mandatory_registrations"],
        "coverage_context": {"held_exact_primary_episode_count": 1, "current_evidence_count": len(evidence_ids)},
        "temporal_posture": {"historical_appointment_date": "2023-04-14", "current_supplier_evidence": "held_not_requirement_satisfying"},
        "confidence_basis": {"status_reason": "bounded_synthesis_with_material_missing_direct_evidence"},
        "opportunity_specific": True,
        "material_effect": "funds_material_uncertainty",
        "reversal_test": "Direct award/release scope or recent source-backed work could establish or limit the forensic-service-user link.",
        "created_from_question_id": None,
        "created_revision": created_revision,
        "last_reassessed_revision": created_revision,
        "supersedes_understanding_id": None,
    }
    question = {
        "question_id": "UNQ-" + _hash([supplier_id, row["row_id"], exact["structure_id"]], 16),
        "contract_version": UNCERTAINTY_VERSION,
        "scope": "supplier_requirement",
        "question": "Does the exact-primary appointment, or any other source-backed recent work, establish community-based support for forensic service users involving criminal-justice, public-protection or secure-setting transition?",
        "linked_understanding_ids": [understanding["understanding_id"]],
        "buyer_frame_ids": buyer_frame_ids,
        "requirement_row_ids": [row["row_id"]],
        "supplier_ids": [supplier_id],
        "why_material": "The answer could change the bounded category-proximity account and what evidence should be investigated next, without satisfying the requirement on its own.",
        "current_posture": "Held material is category-adjacent but does not establish the required forensic-service-user scope.",
        "possible_answer_effects": {
            "if_supported": "Reassess the bounded understanding with direct scope evidence; keep requirement satisfaction separate.",
            "if_not_supported": "Retain the appointment as historical category evidence and investigate other relevant work.",
            "if_conflicting": "Record the conflict and keep the requirement unresolved.",
            "if_source_blocked": "Record the unavailable source route and retain the material uncertainty.",
        },
        "proof_test": "An official award/release scope or identity-confirmed, dated source explicitly links work to the named forensic-service-user context.",
        "acceptable_evidence": {"first": ["official_award_or_release_scope"], "second": ["identity_confirmed_official_site_case_study"]},
        "research_plan": {"order": ["official_award_or_release_scope", "cached_or_official_site_case_study"], "no_requirement_satisfaction": True},
        "priority": "high",
        "expected_decision_value": "high",
        "estimated_cost": "bounded_two_source_routes",
        "status": "funded",
        "coverage": {"official_award_scope": "uninspected", "case_study_scope": "uninspected"},
        "attempt_ids": [],
        "created_revision": created_revision,
        "last_reassessed_revision": created_revision,
        "supersedes_question_id": None,
    }
    task = {
        "task_id": "CRT-" + _hash([question["question_id"], "official_then_case_study"], 16),
        "uncertainty_id": question["question_id"],
        "question": question["question"],
        "expected_decision_effect": "Bounded reassessment of Penumbra category proximity; it cannot satisfy the row, rank Penumbra or decide viability.",
        "proof_test": question["proof_test"],
        "buyer_frame_ids": buyer_frame_ids,
        "requirement_row_ids": [row["row_id"]],
        "supplier_ids": [supplier_id],
        "allowed_write_targets": {"requirement_cells": [{"row_id": row["row_id"], "supplier_id": supplier_id}]},
        "source_order": ["official_award_or_release_scope", "cached_or_official_site_case_study"],
        "status": "queued",
    }
    return {"structures": structures, "understandings": [understanding], "uncertainties": [question], "research_tasks": [task]}

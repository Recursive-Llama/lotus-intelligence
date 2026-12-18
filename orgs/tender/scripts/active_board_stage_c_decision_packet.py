#!/usr/bin/env python3
"""Read-only, deterministic investigator packets for immutable Stage C revisions.

This module deliberately does not retrieve evidence, call a model, or alter a
Stage C artifact.  It verifies two adjacent sealed revisions, derives their
delta from those artifacts, and projects only the context needed for one
canonical uncertainty or research task.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Mapping


PACKET_VERSION = "stage_c_decision_packet.v1"
STAGE_C_ARTIFACT_VERSION = "active_board_stage_c.v1"

# These fields belong to an adjudication or a state-changing commit, never to
# this read-only investigator orientation packet.  Keep this check structural:
# it protects future projection edits as well as the current implementation.
FORBIDDEN_PACKET_FIELDS = {
    "ranking", "rank", "buyer_pick", "buyer_selection", "selection",
    "requirement_satisfaction", "viability_change", "stage_d_judgement",
    "buyer_judgement",
}


def _hash(value: Any, length: int = 20) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _items(revision: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    """Return a copied state collection, including the pre-intelligence shape."""
    values = ((revision.get("investigation_state") or {}).get(key) or [])
    if not isinstance(values, list):
        raise ValueError(f"Stage C {key} must be a list")
    return copy.deepcopy(values)


def _identity_index(values: list[dict[str, Any]], identity_key: str, label: str) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for value in values:
        identity = str(value.get(identity_key) or "")
        if not identity:
            raise ValueError(f"Stage C {label} is missing {identity_key}")
        if identity in indexed:
            raise ValueError(f"Stage C {label} contains duplicate {identity_key}")
        indexed[identity] = value
    return indexed


def _validate_seal(revision: Mapping[str, Any], label: str) -> None:
    if revision.get("artifact_version") != STAGE_C_ARTIFACT_VERSION:
        raise ValueError(f"{label} is not {STAGE_C_ARTIFACT_VERSION}")
    payload = copy.deepcopy(dict(revision))
    supplied_snapshot_id = payload.pop("snapshot_id", None)
    supplied_content_hash = payload.pop("content_hash", None)
    if not supplied_snapshot_id or not supplied_content_hash:
        raise ValueError(f"{label} is missing sealed identity")
    expected_content_hash = _hash(payload, 64)
    expected_snapshot_id = "ACS-" + _hash([
        revision.get("board_id"), revision.get("revision"), revision.get("created_at"),
        expected_content_hash,
    ], 20)
    if supplied_content_hash != expected_content_hash or supplied_snapshot_id != expected_snapshot_id:
        raise ValueError(f"{label} hash or identity mismatch")
    if (revision.get("boundary") or {}).get("ranking_or_selection_performed") is not False:
        raise ValueError(f"{label} is not a non-ranking Stage C revision")
    # The old calibration revision uses this retired name.  It is admissible only
    # as a false historical boundary; a true formal judgement is Stage D state.
    if (revision.get("boundary") or {}).get("buyer_judgement_performed") is True:
        raise ValueError(f"{label} contains a formal buyer judgement")
def validate_revision_pair(
    previous_revision: Mapping[str, Any], current_revision: Mapping[str, Any],
) -> None:
    """Verify self-seals and the one-hop immutable lineage used by a packet."""
    _validate_seal(previous_revision, "previous Stage C revision")
    _validate_seal(current_revision, "current Stage C revision")
    _assert_no_forbidden_fields(previous_revision.get("investigation_state") or {})
    _assert_no_forbidden_fields(current_revision.get("investigation_state") or {})
    for field in ("board_id", "stage_b_snapshot_id", "stage_b_content_hash", "field_fingerprint"):
        if previous_revision.get(field) != current_revision.get(field):
            raise ValueError(f"Stage C revision pair changes immutable {field}")
    previous_frozen = previous_revision.get("frozen_field") or {}
    current_frozen = current_revision.get("frozen_field") or {}
    for field in ("supplier_ids", "requirement_row_ids"):
        if previous_frozen.get(field) != current_frozen.get(field):
            raise ValueError(f"Stage C revision pair changes frozen {field}")
    if current_revision.get("parent_stage_c_snapshot_id") != previous_revision.get("snapshot_id"):
        raise ValueError("Stage C revisions are not direct parent lineage")
    if int(current_revision.get("revision") or 0) != int(previous_revision.get("revision") or 0) + 1:
        raise ValueError("Stage C revisions are not consecutive")


def _delta_entries(
    previous: list[dict[str, Any]], current: list[dict[str, Any]], identity_key: str, label: str,
) -> dict[str, list[Any]]:
    before = _identity_index(previous, identity_key, label)
    after = _identity_index(current, identity_key, label)
    removed = before.keys() - after.keys()
    if removed:
        raise ValueError(f"Stage C immutable {label} were removed")
    added = sorted(after.keys() - before.keys())
    changed = [
        {"id": key, "before": copy.deepcopy(before[key]), "after": copy.deepcopy(after[key])}
        for key in sorted(before.keys() & after.keys()) if before[key] != after[key]
    ]
    return {"added": added, "changed": changed}


def _superseded_ids(values: list[dict[str, Any]], field: str) -> set[str]:
    """Return canonical identities displaced by immutable successor records."""
    return {str(value[field]) for value in values if value.get(field)}


def _active_successor_records(
    values: list[dict[str, Any]], *, identity_key: str, supersedes_key: str,
) -> list[dict[str, Any]]:
    superseded = _superseded_ids(values, supersedes_key)
    return [value for value in values if str(value.get(identity_key)) not in superseded]


def _cell_index(revision: Mapping[str, Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
    indexed: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in ((revision.get("field_state") or {}).get("requirement_rows") or []):
        row_id = str(row.get("row_id") or "")
        for supplier_id, cell in (row.get("cells") or {}).items():
            indexed[(row_id, str(supplier_id))] = cell
    return indexed


def _held_evidence_ids(revision: Mapping[str, Any]) -> set[str]:
    """Return evidence held by the canonical field, not later citations to it."""
    values: set[str] = set()
    for supplier in ((revision.get("field_state") or {}).get("suppliers") or []):
        values.update(str(value) for value in supplier.get("historical_basis_refs") or [])
        values.update(str(value) for value in supplier.get("current_evidence_refs") or [])
    for row in ((revision.get("field_state") or {}).get("requirement_rows") or []):
        for cell in (row.get("cells") or {}).values():
            values.update(str(value) for value in cell.get("evidence_refs") or [])
            for observation in ((cell.get("reusable_graph_retrieval") or {}).get("observations") or []):
                if observation.get("observation_id"):
                    values.add(str(observation["observation_id"]))
    for result in ((revision.get("c0_enrichment") or {}).get("results") or []):
        for observation in result.get("observations") or []:
            if observation.get("observation_id"):
                values.add(str(observation["observation_id"]))
    return values


def _changed_mapping(before: Any, after: Any, path: str = "") -> list[dict[str, Any]]:
    """Return deterministic leaf changes without treating coverage as inference."""
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        changes: list[dict[str, Any]] = []
        for key in sorted(set(before) | set(after)):
            child_path = f"{path}.{key}" if path else str(key)
            changes.extend(_changed_mapping(before.get(key), after.get(key), child_path))
        return changes
    if before != after:
        return [{"path": path, "before": copy.deepcopy(before), "after": copy.deepcopy(after)}]
    return []


def compute_revision_delta(
    previous_revision: Mapping[str, Any], current_revision: Mapping[str, Any],
) -> dict[str, Any]:
    """Recompute the structured delta from canonical adjacent revisions only."""
    validate_revision_pair(previous_revision, current_revision)
    collection_specs = {
        "evidence_structures": "structure_id",
        "board_understandings": "understanding_id",
        "uncertainties": "question_id",
        "research_tasks": "task_id",
        "hypotheses": "hypothesis_id",
        "candidate_edges": "edge_id",
    }
    collections = {
        key: _delta_entries(
            _items(previous_revision, key), _items(current_revision, key), identity, key,
        )
        for key, identity in collection_specs.items()
    }
    before_cells, after_cells = _cell_index(previous_revision), _cell_index(current_revision)
    if set(before_cells) != set(after_cells):
        raise ValueError("Stage C direct revisions change frozen requirement cells")
    for identity in sorted(before_cells):
        before_status = str((before_cells[identity] or {}).get("status") or "").lower()
        after_status = str((after_cells[identity] or {}).get("status") or "").lower()
        if after_status in {"satisfied", "requirement_satisfied", "met"} and after_status != before_status:
            raise ValueError("Stage C packet cannot contain a new requirement satisfaction")
    changed_cells = [
        {
            "row_id": row_id,
            "supplier_id": int(supplier_id) if supplier_id.isdigit() else supplier_id,
            "before": copy.deepcopy(before_cells.get((row_id, supplier_id))),
            "after": copy.deepcopy(after_cells.get((row_id, supplier_id))),
        }
        for row_id, supplier_id in sorted(set(before_cells) | set(after_cells))
        if before_cells.get((row_id, supplier_id)) != after_cells.get((row_id, supplier_id))
    ]
    before_state, after_state = previous_revision.get("investigation_state") or {}, current_revision.get("investigation_state") or {}
    new_evidence_ids = sorted(_held_evidence_ids(current_revision) - _held_evidence_ids(previous_revision))
    question_before = _identity_index(_items(previous_revision, "uncertainties"), "question_id", "uncertainties")
    question_after = _identity_index(_items(current_revision, "uncertainties"), "question_id", "uncertainties")
    answered_questions = [
        question_id for question_id in sorted(question_before.keys() & question_after.keys())
        if question_before[question_id].get("status") != "answered"
        and question_after[question_id].get("status") == "answered"
    ]
    added_questions = [question_after[item] for item in collections["uncertainties"]["added"]]
    answered_questions.extend(
        str(item["question_id"]) for item in added_questions if item.get("status") == "answered"
    )
    understanding_after = _identity_index(
        _items(current_revision, "board_understandings"), "understanding_id", "board_understandings",
    )
    added_understanding_supersessions = [
        {"successor_id": identity, "superseded_id": understanding_after[identity]["supersedes_understanding_id"]}
        for identity in collections["board_understandings"]["added"]
        if understanding_after[identity].get("supersedes_understanding_id")
    ]
    added_uncertainty_supersessions = [
        {"successor_id": item["question_id"], "superseded_id": item["supersedes_question_id"]}
        for item in added_questions if item.get("supersedes_question_id")
    ]
    trail_delta = _delta_entries(
        _items(previous_revision, "trail"), _items(current_revision, "trail"), "trail_id", "trail",
    )["added"]
    return {
        "from_revision": int(previous_revision["revision"]),
        "to_revision": int(current_revision["revision"]),
        "additions": {key: value["added"] for key, value in collections.items()},
        "added_evidence_structure_ids": list(collections["evidence_structures"]["added"]),
        "added_understanding_ids": list(collections["board_understandings"]["added"]),
        "added_uncertainty_ids": list(collections["uncertainties"]["added"]),
        "added_task_ids": list(collections["research_tasks"]["added"]),
        "changes": {
            "structures": collections["evidence_structures"]["changed"],
            "understandings": collections["board_understandings"]["changed"],
            "uncertainties": collections["uncertainties"]["changed"],
            "tasks": collections["research_tasks"]["changed"],
            "hypotheses": collections["hypotheses"]["changed"],
            "candidate_edges": collections["candidate_edges"]["changed"],
            "requirement_cells": changed_cells,
            "coverage": _changed_mapping(
                (previous_revision.get("field_state") or {}).get("comparative_coverage") or {},
                (current_revision.get("field_state") or {}).get("comparative_coverage") or {},
            ),
            "budget": _changed_mapping(before_state.get("budgets") or {}, after_state.get("budgets") or {}),
        },
        "question_transitions": {
            "opened": [str(item["question_id"]) for item in added_questions if item.get("status") != "answered"],
            "answered": sorted(set(answered_questions)),
            "changed": [item["id"] for item in collections["uncertainties"]["changed"]],
        },
        "supersessions": {
            "understandings": added_understanding_supersessions,
            "uncertainties": added_uncertainty_supersessions,
        },
        "new_evidence_ids": new_evidence_ids,
        "changed_cells": changed_cells,
        "coverage_changes": _changed_mapping(
            (previous_revision.get("field_state") or {}).get("comparative_coverage") or {},
            (current_revision.get("field_state") or {}).get("comparative_coverage") or {},
        ),
        "trail_entries": trail_delta,
        "budget_before": copy.deepcopy(before_state.get("budgets") or {}),
        "budget_after": copy.deepcopy(after_state.get("budgets") or {}),
    }


def _focused_records(current_revision: Mapping[str, Any], focused_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    questions = _identity_index(_items(current_revision, "uncertainties"), "question_id", "uncertainties")
    tasks = _identity_index(_items(current_revision, "research_tasks"), "task_id", "research_tasks")
    if focused_id in tasks:
        task = tasks[focused_id]
        question_id = str(task.get("uncertainty_id") or "")
        if question_id not in questions:
            raise ValueError("focused task does not resolve to a canonical uncertainty")
        return questions[question_id], task
    if focused_id in questions:
        return questions[focused_id], None
    raise ValueError("focused question or task does not resolve in current Stage C revision")


def _relevant_structures(revision: Mapping[str, Any], supplier_ids: set[int], row_ids: set[str]) -> list[dict[str, Any]]:
    results = []
    for structure in _items(revision, "evidence_structures"):
        subjects = structure.get("subjects") or {}
        subject_supplier = ((subjects.get("supplier") or {}).get("supplier_id"))
        structure_rows = {str(value) for value in structure.get("requirement_row_ids") or []}
        if (subject_supplier is not None and int(subject_supplier) in supplier_ids) or structure_rows & row_ids:
            results.append(structure)
    return results


def _relevant_understandings(revision: Mapping[str, Any], supplier_ids: set[int], row_ids: set[str]) -> list[dict[str, Any]]:
    results = []
    understandings = _active_successor_records(
        _items(revision, "board_understandings"), identity_key="understanding_id",
        supersedes_key="supersedes_understanding_id",
    )
    for understanding in understandings:
        subjects = understanding.get("subjects") or {}
        subject_supplier = subjects.get("supplier_id")
        understanding_rows = {str(value) for value in understanding.get("requirement_row_ids") or []}
        if (subject_supplier is not None and int(subject_supplier) in supplier_ids) or understanding_rows & row_ids:
            results.append(understanding)
    return results


def _comparative_overview(revision: Mapping[str, Any]) -> dict[str, Any]:
    frozen_ids = [int(value) for value in ((revision.get("frozen_field") or {}).get("supplier_ids") or [])]
    supplier_state = {
        int(item["supplier_id"]): item
        for item in ((revision.get("field_state") or {}).get("suppliers") or [])
        if item.get("supplier_id") is not None
    }
    if set(supplier_state) != set(frozen_ids):
        raise ValueError("Stage C comparative field does not exactly match frozen suppliers")
    understandings = _active_successor_records(
        _items(revision, "board_understandings"), identity_key="understanding_id",
        supersedes_key="supersedes_understanding_id",
    )
    identity_bindings = list((revision.get("investigation_state") or {}).get("identity_bindings") or [])
    identity_coverage = list((revision.get("investigation_state") or {}).get("identity_source_coverage") or [])
    award_profiles = {
        int(((item.get("subjects") or {}).get("supplier") or {}).get("supplier_id")): item
        for item in _items(revision, "evidence_structures")
        if item.get("structure_type") == "award_relationship_value_temporal_profile"
        and ((item.get("subjects") or {}).get("supplier") or {}).get("supplier_id") is not None
    }

    def current_identity_posture(supplier_id: int) -> dict[str, Any]:
        bindings = [item for item in identity_bindings if int(item.get("supplier_id") or -1) == supplier_id]
        coverage = [item for item in identity_coverage if int(item.get("supplier_id") or -1) == supplier_id]
        binding = bindings[-1] if bindings else None
        receipt = coverage[-1] if coverage else None
        if binding is None:
            # Preserve byte-for-byte replay of pre-identity-contract packets. The
            # compiler treats a missing investigation posture as not investigated.
            return {}
        safe = binding.get("attribution_safe_for_supplier_evidence") is True
        return {
            "identity_investigation_state": "bound" if safe else "source_boundary_recorded",
            "identity_binding_state": binding.get("state"),
            "identity_attribution_safe": safe,
            "identity_group_only": binding.get("group_only") is True,
            "identity_coverage_state": (receipt or {}).get("coverage_state"),
        }

    def current_award_profile(supplier_id: int) -> dict[str, Any]:
        profile = award_profiles.get(supplier_id)
        if profile is None:
            return {}
        computed = profile.get("computed_values") or {}
        families = computed.get("classification_and_appointments") or {}
        relationships = ((computed.get("relationship_chronology") or {}).get("relationships") or [])
        lifetime = ((computed.get("value_windows") or {}).get("lifetime") or {})
        return {"award_profile_summary": {
            "structure_id": profile.get("structure_id"),
            "as_of": computed.get("as_of"),
            "recorded_event_counts": {
                key: (families.get(key) or {}).get("recorded_event_count")
                for key in ("exact_primary", "exact_additional", "six_digit_broad_proxy", "overall")
            },
            "this_buyer_recorded_episode_count": sum(
                int(item.get("recorded_episode_count") or 0) for item in relationships
                if item.get("buyer_proximity") == "this"
            ),
            "recorded_buyer_relationship_count": len(relationships),
            "latest_recorded_award_date": (profile.get("temporal_bounds") or {}).get("latest_recorded_award_date"),
            "known_value_coverage": copy.deepcopy(lifetime.get("known_value_coverage") or {}),
            "value_groups": copy.deepcopy(lifetime.get("groups") or []),
            "comparable_buyer_policy_status": (computed.get("relationship_chronology") or {}).get("comparable_buyer_policy_status"),
        }}
    suppliers = []
    for supplier_id in frozen_ids:
        item = supplier_state[supplier_id]
        suppliers.append({
            "supplier_id": supplier_id,
            "name": item.get("name"),
            "identity_anchor_status": ((item.get("identity_readiness") or {}).get("supplier_anchor_status")),
            **current_identity_posture(supplier_id),
            **current_award_profile(supplier_id),
            "capability_state": item.get("capability_state"),
            "temporal_posture": item.get("temporal_posture"),
            "relationship_view_status": item.get("relationship_view_status"),
            "unknown_requirement_count": len(item.get("unknowns") or []),
            "active_understanding_ids": [
                value["understanding_id"] for value in understandings
                if (value.get("subjects") or {}).get("supplier_id") == supplier_id
                and value.get("epistemic_status") not in {"superseded", "retired_immaterial"}
            ],
        })
    return {
        "frozen_supplier_ids": frozen_ids,
        "supplier_count": len(suppliers),
        "suppliers": suppliers,
        "coverage": copy.deepcopy((revision.get("field_state") or {}).get("comparative_coverage") or {}),
    }


def _normalize_focused_id(focused: str | Mapping[str, Any]) -> str:
    if isinstance(focused, str) and focused:
        return focused
    if isinstance(focused, Mapping):
        task_id, question_id = focused.get("task_id"), focused.get("question_id")
        if bool(task_id) != bool(question_id):
            return str(task_id or question_id)
    raise ValueError("focus must name exactly one canonical question_id or task_id")


def _focused_context(current_revision: Mapping[str, Any], focused_id: str) -> dict[str, Any]:
    question, task = _focused_records(current_revision, focused_id)
    supplier_ids = {int(value) for value in question.get("supplier_ids") or []}
    # A field-initialization queue has field-wide provenance, but its next pass is
    # deliberately one supplier.  Project only that valid pass so a successor
    # context cannot drag stale initialized history into the next investigation.
    if task and task.get("task_kind") == "deterministic_shallow_field_initialization":
        queue = task.get("initialization_queue") or {}
        if queue.get("one_supplier_per_pass") is not True:
            raise ValueError("field initialization task is not one-supplier-per-pass")
        next_supplier_id = queue.get("next_supplier_id")
        if next_supplier_id is None:
            raise ValueError("field initialization queue has no remaining supplier")
        if int(next_supplier_id) not in supplier_ids:
            raise ValueError("field initialization next supplier leaves task scope")
        supplier_ids = {int(next_supplier_id)}
    row_ids = {str(value) for value in question.get("requirement_row_ids") or []}
    rows = {
        str(row.get("row_id")): row
        for row in ((current_revision.get("field_state") or {}).get("requirement_rows") or [])
    }
    if not row_ids <= set(rows):
        raise ValueError("focused uncertainty references a missing requirement row")
    cells = []
    for row_id in sorted(row_ids):
        row = rows[row_id]
        for supplier_id in sorted(supplier_ids):
            cell = (row.get("cells") or {}).get(str(supplier_id))
            if cell is None:
                raise ValueError("focused uncertainty references a missing requirement cell")
            cells.append({
                "row_id": row_id,
                "supplier_id": supplier_id,
                "requirement_text": row.get("text"),
                "mandatory": row.get("mandatory"),
                "evidence_bar": row.get("evidence_bar"),
                "recorded_cell": copy.deepcopy(cell),
            })
    frame_ids = {str(value) for value in question.get("buyer_frame_ids") or []}
    frame = [
        copy.deepcopy(item) for item in ((current_revision.get("buyer_frame") or {}).get("items") or [])
        if item.get("buyer_frame_id") in frame_ids
    ]
    if len(frame) != len(frame_ids):
        raise ValueError("focused uncertainty references a missing buyer-frame item")
    is_initialization_handoff = bool(
        question.get("scope") == "comparative_field"
        and (question.get("research_plan") or {}).get("status") == "unprioritized_after_initialization"
        and (question.get("coverage") or {}).get("comparison_performed") is False
    )
    if (
        question.get("scope") == "comparative_field"
        and not (task and task.get("task_kind") == "deterministic_shallow_field_initialization")
        and not is_initialization_handoff
    ):
        # The deterministic profile is the compact full-field comparison.  Do
        # not smuggle every per-supplier source structure into the packet just
        # because the canonical question names the frozen field.
        structures = [
            item for item in _items(current_revision, "evidence_structures")
            if item.get("structure_type") in {"comparative_coverage_profile", "opportunity_provenance"}
        ]
        if not any(item.get("structure_type") == "comparative_coverage_profile" for item in structures):
            raise ValueError("comparative focus requires a deterministic coverage profile")
    elif (task and task.get("task_kind") == "deterministic_shallow_field_initialization") or is_initialization_handoff:
        # The queue and its immediate completion handoff are administrative
        # field construction, not yet a comparative investigation. Requiring a
        # comparative profile here creates a cycle: the profile is constructed
        # by the later planner bootstrap after all suppliers are initialized.
        # Keep the packet bounded to opportunity provenance plus the exact next
        # supplier selected above.
        structures = [
            item for item in _items(current_revision, "evidence_structures")
            if item.get("structure_type") == "opportunity_provenance"
        ]
    else:
        structures = _relevant_structures(current_revision, supplier_ids, row_ids)
    understandings = _relevant_understandings(current_revision, supplier_ids, row_ids)
    evidence_ids = sorted({
        str(value)
        for structure in structures for value in structure.get("input_evidence_ids") or []
    } | {
        str(value)
        for understanding in understandings for value in understanding.get("supporting_evidence_ids") or []
    })
    linked_tasks = [
        item for item in _items(current_revision, "research_tasks")
        if item.get("uncertainty_id") == question["question_id"]
    ]
    return {
        "focus_id": focused_id,
        "focus_type": "research_task" if task else "uncertainty",
        "uncertainty": question,
        "research_task": task,
        "linked_research_tasks": linked_tasks if task is None else [],
        "supplier_ids": sorted(supplier_ids),
        "requirement_cells": cells,
        "buyer_frame": frame,
        "relevant_evidence_structures": structures,
        "active_understandings": understandings,
        # Candidate generation is intentionally outside this slice.  Existing
        # canonical inputs are exposed separately as evidence IDs, not invented
        # candidate selections.
        "candidate_evidence_ids": [],
        "relevant_evidence_ids": evidence_ids,
    }


def _assert_no_forbidden_fields(value: Any) -> None:
    if isinstance(value, Mapping):
        forbidden = FORBIDDEN_PACKET_FIELDS & {str(key) for key in value}
        if forbidden:
            raise ValueError(f"decision packet contains forbidden field(s): {', '.join(sorted(forbidden))}")
        for child in value.values():
            _assert_no_forbidden_fields(child)
    elif isinstance(value, list):
        for child in value:
            _assert_no_forbidden_fields(child)


def validate_decision_packet(packet: Mapping[str, Any]) -> None:
    """Validate the projection boundary without revalidating the source revisions."""
    if packet.get("contract_version") != PACKET_VERSION or packet.get("schema") != PACKET_VERSION:
        raise ValueError(f"expected {PACKET_VERSION}")
    payload = copy.deepcopy(dict(packet))
    supplied_hash = payload.pop("content_hash", None)
    if supplied_hash != _hash(payload, 64):
        raise ValueError("decision packet content hash is invalid")
    supplied_id = payload.pop("packet_id", None)
    if supplied_id != "DCP-" + _hash(payload, 16):
        raise ValueError("decision packet identity is invalid")
    _assert_no_forbidden_fields(packet)


def _compact_buyer_frame(revision: Mapping[str, Any]) -> list[dict[str, Any]]:
    result = []
    for item in (revision.get("buyer_frame") or {}).get("items") or []:
        refs = list(map(str, item.get("source_refs") or []))
        compact = {
            "buyer_frame_id": item.get("buyer_frame_id"), "item_type": item.get("item_type"),
            "proposition": item.get("proposition"), "materiality": item.get("materiality"),
            "requirement_row_ids": copy.deepcopy(item.get("requirement_row_ids") or []),
            "source_ref_count": len(refs), "source_ref_sample": refs[:5],
            "source_ref_set_hash": _hash(sorted(refs), 20),
        }
        # Preserve replay of packets created before buyer-question resolution
        # existed, while exposing a real terminal answer when one is present.
        resolution_status = (item.get("data") or {}).get("answer_status")
        if resolution_status not in (None, ""):
            compact["resolution_status"] = resolution_status
        result.append(compact)
    return result


def build_decision_packet(
    previous_revision: Mapping[str, Any], current_revision: Mapping[str, Any], focused_id: str | Mapping[str, Any],
) -> dict[str, Any]:
    """Build one deterministic, read-only packet for a canonical task or question."""
    validate_revision_pair(previous_revision, current_revision)
    focused_id = _normalize_focused_id(focused_id)
    delta = compute_revision_delta(previous_revision, current_revision)
    opportunity_structures = [
        item for item in _items(current_revision, "evidence_structures")
        if item.get("structure_type") == "opportunity_provenance"
    ]
    if not opportunity_structures:
        raise ValueError("current Stage C revision lacks authoritative opportunity provenance")
    focused_context = _focused_context(current_revision, focused_id)
    focus_tasks = (
        [focused_context["research_task"]]
        if focused_context["research_task"] is not None
        else focused_context["linked_research_tasks"]
    )
    comparative = _comparative_overview(current_revision)
    requirement_context = [
        {
            "row_id": item["row_id"], "supplier_id": item["supplier_id"],
            "requirement_text": item["requirement_text"], "mandatory": item["mandatory"],
            "evidence_bar": item["evidence_bar"], "cell": item["recorded_cell"],
        }
        for item in focused_context["requirement_cells"]
    ]
    packet = {
        "packet_id": None,
        "schema": PACKET_VERSION,
        "contract_version": PACKET_VERSION,
        "integrity": {
            "previous_revision": {
                "revision": previous_revision["revision"], "snapshot_id": previous_revision["snapshot_id"],
                "content_hash": previous_revision["content_hash"],
            },
            "current_revision": {
                "revision": current_revision["revision"], "snapshot_id": current_revision["snapshot_id"],
                "content_hash": current_revision["content_hash"],
            },
            "direct_parent_lineage_verified": True,
        },
        "opportunity_and_buyer_frame": {
            "opportunity": copy.deepcopy(current_revision.get("opportunity") or {}),
            "authoritative_opportunity_provenance": opportunity_structures,
            "buyer_frame": _compact_buyer_frame(current_revision),
        },
        "comparative_overview": comparative,
        "focused_context": focused_context,
        "revision_delta": delta,
        "trail_coverage_budget_stop_context": {
            "trail_since_previous": copy.deepcopy(delta["trail_entries"]),
            "coverage": copy.deepcopy((current_revision.get("field_state") or {}).get("comparative_coverage") or {}),
            "budget": copy.deepcopy((current_revision.get("investigation_state") or {}).get("budgets") or {}),
            "terminal_state": copy.deepcopy(current_revision.get("terminal_state") or {}),
            "current_receipts": _items(current_revision, "receipts")[-1:],
            "repeated_search_guard": {
                "uncertainty_id": focused_context["uncertainty"]["question_id"],
                "prior_attempt_ids": list(focused_context["uncertainty"].get("attempt_ids") or []),
                "task_ids": [item.get("task_id") for item in focus_tasks],
                "source_order": sorted({
                    str(source) for task in focus_tasks for source in task.get("source_order") or []
                }),
                "status": (
                    "no_prior_attempts_recorded"
                    if not focused_context["uncertainty"].get("attempt_ids")
                    else "prior_attempts_must_be_checked"
                ),
            },
        },
        "projection_guards": {"read_only": True, "model_calls": 0, "stage_d": "not_included"},
    }
    packet["packet_id"] = "DCP-" + _hash(
        {key: value for key, value in packet.items() if key != "packet_id"}, 16
    )
    packet["content_hash"] = _hash(packet, 64)
    validate_decision_packet(packet)
    return packet

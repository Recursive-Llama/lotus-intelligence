import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orgs/tender/scripts"))

from active_board_reasoning_runtime import (  # noqa: E402
    COMPARATIVE_DIMENSIONS,
    LOCAL_DIMENSIONS,
    _deterministic_safe_repairs,
    run_reasoning_worker,
    validate_or_targeted_repair,
    validate_comparative_synthesis,
    validate_local_synthesis,
)


def _view(operation="stage_c_local_synthesis"):
    items = [
        {
            "canonical_id": "supplier:1",
            "object_type": "supplier",
            "scope": {"scope_type": "supplier", "scope_id": "1"},
            "content": {"supplier_id": 1, "name": "One"},
        },
        {
            "canonical_id": "EFS-1",
            "object_type": "evidence_structure",
            "scope": {"scope_type": "supplier", "scope_id": "1"},
            "content": {
                "subjects": {"supplier": {"supplier_id": 1}},
                "structure_type": "award_relationship_value_temporal_profile",
            },
        },
    ]
    if operation == "stage_c_comparative_synthesis":
        items += [
            {
                "canonical_id": "supplier:2",
                "object_type": "supplier",
                "scope": {"scope_type": "supplier", "scope_id": "2"},
                "content": {"supplier_id": 2, "name": "Two"},
            },
            {
                "canonical_id": "UND-2",
                "object_type": "board_understanding",
                "scope": {"scope_type": "supplier", "scope_id": "2"},
                "content": {"subjects": {"supplier": {"supplier_id": 2}}},
            },
        ]
    return {
        "view_id": "CWV-1", "operation": operation, "stage": "stage_c",
        "operation_focus": {"supplier_ids": [1, 2] if operation == "stage_c_comparative_synthesis" else [1]},
        "authority_envelope_id": "SAE-1", "representation_plan": {"family": "conflict_first"},
        "working_memory": [{"section_id": "focus", "items": items}],
        "navigation": {"handles": []}, "inclusion_receipt": {"included": []},
        "operation_coordinates": {
            "coordinate_type": "local_evidence_availability",
            "suppliers": [{
                "supplier_id": 1,
                "posture_states": {
                    dimension: (
                        "held" if dimension in {"appointment", "buyer_relationship"}
                        else "not_present_in_view"
                    )
                    for dimension in LOCAL_DIMENSIONS
                },
            }] if operation == "stage_c_local_synthesis" else [],
        },
    }


def _local_raw():
    return {
        "supplier_accounts": [{
            "supplier_id": 1,
            "postures": [
                {
                    "dimension": dimension,
                    "meaning": "A recorded selection is held." if dimension in {"appointment", "buyer_relationship"} else "This evidence family is not present in the compiled view.",
                    "supporting_ids": ["EFS-1"] if dimension in {"appointment", "buyer_relationship"} else [],
                }
                for dimension in LOCAL_DIMENSIONS
            ],
            "integrated_understanding": "Historical category proximity is held while current scope remains unresolved.",
            "epistemic_status": "reasoned_hypothesis",
            "primary_uncertainty": "Current exact scope.",
            "reversal_condition": "Direct current evidence would change the account.",
        }],
        "boundary": {
            "requirement_satisfaction_proposed": False,
            "viability_transition_proposed": False,
            "ranking_proposed": False,
            "winner_proposed": False,
            "stage_d_transition_proposed": False,
        },
    }


def _comparative_raw():
    return {
        "supplier_ids": [1, 2],
        "field_account": "The held accounts differ, subject to coverage.",
        "epistemic_status": "reasoned_hypothesis",
        "propositions": [
            {
                "dimension": dimension,
                "supplier_ids": [1, 2],
                "statement": "The visible accounts differ on this dimension.",
                "supporting_ids": ["EFS-1", "UND-2"],
                "coverage_boundary": "Only visible held evidence is compared.",
            }
            for dimension in COMPARATIVE_DIMENSIONS
        ],
        "material_unknowns": ["Comparable exact scope."],
        "reversal_condition": "Symmetric direct evidence could alter the field account.",
        "boundary": copy.deepcopy(_local_raw()["boundary"]),
    }


def test_local_validator_requires_fixed_posture_map_and_visible_ids():
    proposal = validate_local_synthesis(_local_raw(), _view())
    assert proposal["status"] == "validated_proposal_not_committed"
    bad = _local_raw()
    bad["supplier_accounts"][0]["postures"][0]["supporting_ids"] = ["EFS-hidden"]
    try:
        validate_local_synthesis(bad, _view())
    except ValueError as exc:
        assert "outside the compiled view" in str(exc)
    else:
        raise AssertionError("hidden citation accepted")


def test_local_validator_rejects_compliance_judgement_language():
    bad = _local_raw()
    bad["supplier_accounts"][0]["reversal_condition"] = (
        "A new register profile could show compliance with the buyer requirements."
    )
    try:
        validate_local_synthesis(bad, _view())
    except ValueError as exc:
        assert "downstream judgement language" in str(exc)
        assert "supplier 1" in str(exc)
        assert "show compliance" in str(exc)
    else:
        raise AssertionError("Stage C compliance judgement accepted")


def test_local_validator_allows_missing_registration_evidence_but_not_supplier_absence():
    allowed = _local_raw()
    allowed["supplier_accounts"][0]["integrated_understanding"] = (
        "No official registration evidence is visible in the compiled view."
    )
    validate_local_synthesis(allowed, _view())
    bad = _local_raw()
    bad["supplier_accounts"][0]["integrated_understanding"] = (
        "The supplier has no official registration."
    )
    try:
        validate_local_synthesis(bad, _view())
    except ValueError as exc:
        assert "uninspected registration route" in str(exc)
    else:
        raise AssertionError("uninspected registration route became supplier absence")


def test_local_validator_requires_held_register_receipt_to_be_cited_and_interpreted():
    view = _view()
    view["working_memory"][0]["items"].append({
        "canonical_id": "ORB-1",
        "object_type": "evidence_structure",
        "scope": {"scope_type": "supplier", "scope_id": "1"},
        "content": {
            "structure_id": "ORB-1",
            "structure_type": "official_register_receipt_profile",
            "subjects": {"supplier": {"supplier_id": 1}},
            "computed_values": {
                "terminal_status": "register_recorded",
                "provider_number": "SP-1",
                "active_service_counts": {"active_care_at_home": 1},
            },
        },
    })
    view["operation_coordinates"]["suppliers"][0]["posture_states"]["official_registration"] = "held"
    raw = _local_raw()
    posture = next(
        item for item in raw["supplier_accounts"][0]["postures"]
        if item["dimension"] == "official_registration"
    )
    posture.update({
        "meaning": "Official-register provider SP-1 records one active Care at Home service.",
        "supporting_ids": ["ORB-1"],
    })
    validate_local_synthesis(raw, view)
    posture["supporting_ids"] = []
    try:
        validate_local_synthesis(raw, view)
    except ValueError as exc:
        assert "held official-register receipt" in str(exc) or "lacks visible support" in str(exc)
    else:
        raise AssertionError("held register receipt could be omitted")


def test_local_validator_preserves_held_dual_registered_service_types():
    view = _view()
    view["working_memory"][0]["items"].append({
        "canonical_id": "ORB-DUAL",
        "object_type": "evidence_structure",
        "scope": {"scope_type": "supplier", "scope_id": "1"},
        "content": {
            "structure_id": "ORB-DUAL",
            "structure_type": "official_register_receipt_profile",
            "subjects": {"supplier": {"supplier_id": 1}},
            "computed_values": {
                "terminal_status": "register_recorded",
                "provider_number": "SP-DUAL",
                "active_service_counts": {
                    "active_care_at_home": 1,
                    "active_housing_support": 4,
                },
            },
        },
    })
    view["operation_coordinates"]["suppliers"][0]["posture_states"]["official_registration"] = "held"
    bad = _local_raw()
    registration = next(
        item for item in bad["supplier_accounts"][0]["postures"]
        if item["dimension"] == "official_registration"
    )
    registration.update({
        "meaning": "Provider SP-DUAL has active Care at Home and Housing Support services.",
        "supporting_ids": ["ORB-DUAL"],
    })
    bad["supplier_accounts"][0]["primary_uncertainty"] = (
        "Whether the supplier has dual registration and adequate grades."
    )
    try:
        validate_local_synthesis(bad, view)
    except ValueError as exc:
        assert "dual registered service types" in str(exc)
    else:
        raise AssertionError("held service-type counts were turned back into uncertainty")


def test_runtime_repairs_interpreted_register_coverage_citation_deterministically():
    view = _view()
    view["working_memory"][0]["items"].append({
        "canonical_id": "ORB-COVERAGE-1",
        "object_type": "evidence_structure",
        "scope": {"scope_type": "supplier", "scope_id": "1"},
        "content": {
            "structure_id": "ORB-COVERAGE-1",
            "structure_type": "official_register_coverage_receipt_profile",
            "subjects": {"supplier": {"supplier_id": 1}},
            "computed_values": {"terminal_status": "register_ambiguous"},
        },
    })
    view["working_memory"][0]["items"].append({
        "canonical_id": "ORB-COVERAGE-2",
        "object_type": "evidence_structure",
        "scope": {"scope_type": "supplier", "scope_id": "2"},
        "content": {
            "structure_type": "official_register_coverage_receipt_profile",
            "subjects": {"supplier": {"supplier_id": 2}},
            "computed_values": {"terminal_status": "identity_ambiguous"},
        },
    })
    raw = _local_raw()
    source_coverage = next(
        item for item in raw["supplier_accounts"][0]["postures"]
        if item["dimension"] == "source_coverage"
    )
    source_coverage["meaning"] = "An ambiguous official-register search is held as source coverage."
    calls = []

    def should_not_call(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("mechanical citation omission should not use a model repair")

    result = validate_or_targeted_repair(view, raw, call=should_not_call)
    assert result["runtime_status"] == "completed"
    assert result["repair"]["contract_version"] == "deterministic_safe_repair.v1"
    repaired_source = next(
        item for item in result["supplier_accounts"][0]["postures"]
        if item["dimension"] == "source_coverage"
    )
    assert repaired_source["supporting_ids"] == ["ORB-COVERAGE-1"]
    assert calls == []


def test_local_validator_rejects_registration_absence_shorthand_for_uninspected_route():
    bad = _local_raw()
    bad["supplier_accounts"][0]["integrated_understanding"] = (
        "The primary gap is the absence of Care Inspectorate registration."
    )
    try:
        validate_local_synthesis(bad, _view())
    except ValueError as exc:
        assert "uninspected registration route" in str(exc)
    else:
        raise AssertionError("registration coverage gap became registration absence")


def test_local_validator_keeps_exact_primary_and_separate_buyer_episode_distinct():
    view = _view()
    evidence = next(
        item for item in view["working_memory"][0]["items"]
        if item["canonical_id"] == "EFS-1"
    )
    evidence["content"]["computed_values"] = {
        "classification_and_appointments": {
            "exact_primary": {"recorded_episode_ids": ["APE-EXACT"]},
        },
        "this_buyer_relationships": [{
            "buyer": "West Lothian Council", "episode_ids": ["APE-BUYER"],
        }],
    }
    bad = _local_raw()
    appointment = next(
        item for item in bad["supplier_accounts"][0]["postures"]
        if item["dimension"] == "appointment"
    )
    appointment["meaning"] = (
        "One exact-primary episode is recorded, including one with West Lothian Council."
    )
    try:
        validate_local_synthesis(bad, view)
    except ValueError as exc:
        assert "separate this-buyer episode" in str(exc)
    else:
        raise AssertionError("separate buyer episode was merged into exact-primary history")


def test_local_validator_does_not_rename_exact_primary_as_forensic_scope():
    bad = _local_raw()
    appointment = next(
        item for item in bad["supplier_accounts"][0]["postures"]
        if item["dimension"] == "appointment"
    )
    appointment["meaning"] = "Three exact-primary appointments for forensic care are recorded."
    try:
        validate_local_synthesis(bad, _view())
    except ValueError as exc:
        assert "forensic scope" in str(exc)
    else:
        raise AssertionError("CPV classification was renamed as forensic scope")


def test_local_validator_requires_canonical_exhaustion_for_source_blocked_status():
    bad = _local_raw()
    bad["supplier_accounts"][0]["epistemic_status"] = "source_blocked"
    try:
        validate_local_synthesis(bad, _view())
    except ValueError as exc:
        assert "canonical exhausted-route receipt" in str(exc)
    else:
        raise AssertionError("source_blocked was inferred from incomplete source coverage")


def test_comparative_validator_preserves_field_and_dimensions():
    proposal = validate_comparative_synthesis(_comparative_raw(), _view("stage_c_comparative_synthesis"))
    assert proposal["status"] == "validated_proposal_not_committed"
    bad = _comparative_raw()
    bad["supplier_ids"] = [2, 1]
    try:
        validate_comparative_synthesis(bad, _view("stage_c_comparative_synthesis"))
    except ValueError as exc:
        assert "frozen field" in str(exc)
    else:
        raise AssertionError("field reorder accepted")


def test_comparative_validator_preserves_recorded_register_supplier_set():
    view = _view("stage_c_comparative_synthesis")
    for supplier_id in (1, 2):
        view["working_memory"][0]["items"].append({
            "canonical_id": f"ORB-{supplier_id}",
            "object_type": "evidence_structure",
            "scope": {"scope_type": "supplier", "scope_id": str(supplier_id)},
            "content": {
                "structure_type": "official_register_receipt_profile",
                "subjects": {"supplier": {"supplier_id": supplier_id}},
                "computed_values": {
                    "terminal_status": "register_recorded",
                    "active_service_counts": {"active_care_at_home": 1},
                },
            },
        })
    bad = _comparative_raw()
    current = next(item for item in bad["propositions"] if item["dimension"] == "current_evidence")
    current["supporting_ids"] += ["ORB-1", "ORB-2"]
    current["statement"] = "Only supplier 1 has current official register receipts."
    try:
        validate_comparative_synthesis(bad, view)
    except ValueError as exc:
        assert "misstates recorded official-register suppliers" in str(exc)
    else:
        raise AssertionError("recorded register supplier was erased from the prose")


def test_comparative_validator_preserves_non_unit_buyer_relationship_count():
    view = _view("stage_c_comparative_synthesis")
    account = next(
        item for item in view["working_memory"][0]["items"]
        if item["canonical_id"] == "UND-2"
    )
    account["content"]["statement"] = (
        "The relationship chronology separately records 3 appointment episodes with this buyer."
    )
    bad = _comparative_raw()
    relationship = next(
        item for item in bad["propositions"] if item["dimension"] == "buyer_relationship"
    )
    relationship["statement"] = "Suppliers 1 and 2 each hold 1 appointment episode with this buyer."
    try:
        validate_comparative_synthesis(bad, view)
    except ValueError as exc:
        assert "flattens held buyer-relationship count for supplier 2" in str(exc)
    else:
        raise AssertionError("three buyer episodes were flattened to one")


def test_runtime_uses_one_narrow_same_flash_repair_and_no_pro():
    calls = []
    invalid = _local_raw()
    invalid["boundary"]["ranking_proposed"] = True
    valid = _local_raw()

    def fake(prompt, **kwargs):
        calls.append((prompt, kwargs))
        return invalid if len(calls) == 1 else valid

    result = run_reasoning_worker(_view(), call=fake)
    assert result["runtime_status"] == "completed"
    assert result["repair"]["contract_version"] == "targeted_same_model_repair.v1"
    assert len(calls) == 2
    assert calls[0][1]["model"] == calls[1][1]["model"]
    assert "pro" not in calls[1][1]["model"]


def test_existing_rejected_proposal_receives_exact_supplier_scoped_repair():
    calls = []
    invalid = _local_raw()
    invalid["supplier_accounts"][0]["reversal_condition"] = (
        "New evidence could show compliance with buyer requirements."
    )
    valid = _local_raw()

    def fake(prompt, **kwargs):
        calls.append(prompt)
        assert "supplier 1" in prompt
        assert "show compliance" in prompt
        return valid

    result = validate_or_targeted_repair(_view(), invalid, call=fake)
    assert result["runtime_status"] == "completed"
    assert result["repair"]["contract_version"] == "targeted_same_model_repair.v1"
    assert len(calls) == 1


def test_deterministic_repair_removes_invented_register_receipt_without_erasing_profile():
    view = _view("stage_c_comparative_synthesis")
    view["working_memory"][0]["items"].append({
        "canonical_id": "EFS-REG-2",
        "object_type": "evidence_structure",
        "scope": {"scope_type": "supplier", "scope_id": "2"},
        "content": {
            "structure_type": "registration_profile",
            "subjects": {"supplier": {"supplier_id": 2}},
            "computed_values": {"active_care_at_home": 1},
        },
    })
    view["working_memory"][0]["items"].append({
        "canonical_id": "ORB-COVERAGE-1",
        "object_type": "evidence_structure",
        "scope": {"scope_type": "supplier", "scope_id": "1"},
        "content": {
            "structure_type": "official_register_coverage_receipt_profile",
            "subjects": {"supplier": {"supplier_id": 1}},
            "computed_values": {"terminal_status": "identity_ambiguous"},
        },
    })
    raw = _comparative_raw()
    current = next(item for item in raw["propositions"] if item["dimension"] == "current_evidence")
    current["statement"] = (
        "Supplier 2 has an official register receipt CIR-invented and an official "
        "registration profile EFS-REG-2 recording active care services. For all other "
        "suppliers, no identity-confirmed current supplier source evidence or official "
        "register receipt is held; those routes are either not inspected or resulted in "
        "ambiguous/no-match receipts."
    )
    current["supporting_ids"] = ["UND-2", "CIR-invented", "EFS-REG-2"]
    repaired, actions = _deterministic_safe_repairs(view, raw)
    current = next(
        item for item in repaired["propositions"] if item["dimension"] == "current_evidence"
    )
    assert "CIR-invented" not in current["statement"]
    assert current["supporting_ids"] == ["UND-2", "EFS-REG-2"]
    assert "official registration profile EFS-REG-2" in current["statement"]
    assert "[1] have ambiguous or no-match official-register coverage receipts" in current["statement"]
    assert "[1, 2] have ambiguous or no-match official-register coverage receipts" not in current["statement"]
    assert "prune_unsupported_comparative_citations" in actions
    assert "preserve_official_register_coverage_states" in actions


def test_deterministic_repair_replaces_flattened_register_route_tail():
    view = _view("stage_c_comparative_synthesis")
    view["working_memory"][0]["items"].append({
        "canonical_id": "ORB-COVERAGE-1",
        "object_type": "evidence_structure",
        "scope": {"scope_type": "supplier", "scope_id": "1"},
        "content": {
            "structure_type": "official_register_coverage_receipt_profile",
            "subjects": {"supplier": {"supplier_id": 1}},
            "computed_values": {"terminal_status": "identity_ambiguous"},
        },
    })
    raw = _comparative_raw()
    current = next(item for item in raw["propositions"] if item["dimension"] == "current_evidence")
    current["statement"] = (
        "Supplier 2 has held current evidence. All other suppliers lack current "
        "identity-confirmed register or website service evidence."
    )
    repaired, actions = _deterministic_safe_repairs(view, raw)
    current = next(
        item for item in repaired["propositions"] if item["dimension"] == "current_evidence"
    )
    assert "[1] have ambiguous or no-match official-register coverage receipts" in current["statement"]
    assert "all other suppliers lack" not in current["statement"].casefold()
    assert "preserve_official_register_coverage_states" in actions

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orgs/tender/scripts"))

from active_board_operation_registry import (  # noqa: E402
    OPERATION_REGISTRY,
    admit_operation,
    build_authority_envelope,
    build_operation_request,
    validate_operation_request,
)


def _ref(artifact_type: str, number: int = 1) -> dict[str, str]:
    return {
        "artifact_type": artifact_type,
        "artifact_id": f"A-{number}-{artifact_type}",
        "content_hash": (str(number) * 64)[:64],
    }


def _refs(operation: str) -> list[dict[str, str]]:
    return [_ref(value, number) for number, value in enumerate(
        OPERATION_REGISTRY[operation]["required_artifact_types"], start=1
    )]


def test_stage_d_sufficiency_admission_and_envelope_are_deterministic():
    refs = _refs("stage_d_sufficiency")
    admission = admit_operation("stage_d_sufficiency", refs)
    assert admission["admitted"] is True
    assert admission == admit_operation("stage_d_sufficiency", list(reversed(refs)))
    envelope = build_authority_envelope("stage_d_sufficiency", admission)
    assert envelope["stage"] == "stage_d0"
    assert envelope["output_contract"] == "stage_d_sufficiency_assessment.v1"
    assert "buyer_preference" in envelope["forbidden_conclusions"]
    assert "material_contrary_evidence" in envelope["protected_context_kinds"]
    assert envelope["canonical_transition_permitted"] is False


def test_admission_rejects_missing_and_extra_artifact_types():
    refs = _refs("stage_d_sufficiency")
    missing = admit_operation("stage_d_sufficiency", refs[:-1])
    assert missing["admitted"] is False
    assert "missing required" in missing["reasons"][0]
    extra = admit_operation("stage_d_sufficiency", refs + [_ref("raw_supplier_dossier.v1", 9)])
    assert extra["admitted"] is False
    assert any("unauthorised" in reason for reason in extra["reasons"])


def test_parent_outcome_gates_winning_bar_pursuit_and_repair():
    winning_refs = _refs("buyer_winning_bar")
    refused = admit_operation(
        "buyer_winning_bar", winning_refs,
        parent_outcomes={"stage_d_sufficiency_assessment.v1": "cannot_judge"},
    )
    assert refused["admitted"] is False
    admitted = admit_operation(
        "buyer_winning_bar", winning_refs,
        parent_outcomes={"stage_d_sufficiency_assessment.v1": "proceed_to_buyer_judgement"},
    )
    assert admitted["admitted"] is True

    pursuit = admit_operation(
        "pursuit_planning", _refs("pursuit_planning"),
        parent_outcomes={"seat2_commercial_selection.v1": "no_suitable_supplier"},
    )
    assert pursuit["admitted"] is False
    repair = admit_operation(
        "targeted_repair", _refs("targeted_repair"),
        parent_outcomes={"card_critic_report.v1": "faithful"},
    )
    assert repair["admitted"] is False


def test_operation_request_is_hashed_and_binds_canonical_authority():
    request = build_operation_request(
        "stage_d_sufficiency",
        _refs("stage_d_sufficiency"),
        focus={"handoff_id": "SCD2-test", "question": "Is neutral judgement responsible?"},
        request_id="COR-1",
        created_at="2026-07-13T15:00:00Z",
    )
    assert validate_operation_request(request) == request
    forged = copy.deepcopy(request)
    forged["authority_envelope"]["forbidden_conclusions"].remove("buyer_preference")
    with pytest.raises(ValueError, match="content hash"):
        validate_operation_request(forged)


def test_request_cannot_cross_stage_or_smuggle_a_dossier():
    with pytest.raises(ValueError, match="not admitted"):
        build_operation_request(
            "stage_d_sufficiency",
            _refs("stage_d_sufficiency") + [_ref("raw_supplier_dossier.v1", 8)],
            focus={"handoff_id": "SCD2-test"},
            request_id="COR-2",
            created_at="2026-07-13T15:01:00Z",
        )
    request = build_operation_request(
        "stage_d_sufficiency", _refs("stage_d_sufficiency"),
        focus={"handoff_id": "SCD2-test"}, request_id="COR-3",
        created_at="2026-07-13T15:02:00Z",
    )
    forged = copy.deepcopy(request)
    forged["stage"] = "seat2"
    # Re-hashing a forged request is deliberately not enough: canonical registry
    # reconstruction still rejects the authority envelope/stage mismatch.
    from active_board_operation_registry import _hash  # noqa: E402
    forged["content_hash"] = _hash({key: value for key, value in forged.items() if key != "content_hash"}, 64)
    with pytest.raises(ValueError, match="stage"):
        validate_operation_request(forged)


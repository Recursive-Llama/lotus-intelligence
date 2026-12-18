from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "orgs" / "tender" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from active_board_entity_evidence import (
    adjudicate_standard_proposals,
    build_observation_proposals,
    project_supplier_observations,
    promote_observation_proposals,
    store_website_sources,
)
from source_store import SourceStore


def test_board_question_research_becomes_reusable_timed_graph_evidence(tmp_path: Path):
    store = SourceStore(tmp_path / "sources.db")
    documents = [{
        "url": "https://supplier.example/services/forensic",
        "final_url": "https://supplier.example/services/forensic",
        "status": 200,
        "text": "We provide forensic community support and work with criminal justice partners.",
        "html": "<p>We provide forensic community support and work with criminal justice partners.</p>",
        "page_type": "service",
    }]
    stored = store_website_sources(
        store, supplier_id=12, documents=documents, fetched_at="2026-07-11T14:00:00Z"
    )
    assert stored
    evidence = [{
        "kind": "service", "value": "forensic community support",
        "source_url": documents[0]["url"],
        "excerpt": "We provide forensic community support",
        "certainty": "explicit", "source_strength": "firm_primary",
    }]
    proposals = build_observation_proposals(
        supplier={"supplier_id": 12, "identity": {"crn": "00000012"}},
        extracted_evidence=evidence, store=store, origin_board_id="board-A",
        origin_task_ids=["task-buyer-question"], observed_at="2026-07-11T14:01:00Z",
    )
    assert len(proposals) == 1
    result = promote_observation_proposals(
        store, proposals, identity_confirmed_supplier_ids={"12"}
    )
    assert len(result["promoted"]) == 1

    # A later board sees the reusable fact and its original discovery context.
    projected = project_supplier_observations(store, 12)
    assert projected[0]["object_value"] == "forensic community support"
    assert projected[0]["observed_at"] == "2026-07-11T14:01:00Z"
    assert projected[0]["origin_board_id"] == "board-A"
    assert projected[0]["origin_task_ids"] == ["task-buyer-question"]
    assert projected[0]["source_ref"]["source_version"] == "1"
    store.close()
    read_only = SourceStore(tmp_path / "sources.db", read_only=True)
    assert project_supplier_observations(read_only, 12)[0]["observation_id"] == projected[0]["observation_id"]
    read_only.close()


def test_promotion_requires_confirmed_identity_literal_source_and_non_judgement(tmp_path: Path):
    store = SourceStore(tmp_path / "sources.db")
    documents = [{
        "url": "https://supplier.example/", "status": 200,
        "text": "Named service evidence.", "html": "Named service evidence.",
    }]
    store_website_sources(store, supplier_id=7, documents=documents)
    proposals = build_observation_proposals(
        supplier={"supplier_id": 7},
        extracted_evidence=[{
            "kind": "service", "value": "Named service",
            "source_url": "https://supplier.example/", "excerpt": "Named service evidence.",
        }], store=store,
    )
    rejected = promote_observation_proposals(
        store, proposals, identity_confirmed_supplier_ids=set()
    )
    assert rejected["rejected"][0]["reasons"] == ["supplier_identity_not_confirmed"]

    bad = dict(proposals[0], predicate="buyer_preference")
    rejected = promote_observation_proposals(
        store, [bad], identity_confirmed_supplier_ids={"7"}
    )
    assert "predicate_not_reusable" in rejected["rejected"][0]["reasons"]
    store.close()


def test_literal_source_check_normalizes_whitespace_on_both_sides(tmp_path: Path):
    store = SourceStore(tmp_path / "sources.db")
    documents = [{
        "url": "https://supplier.example/double-space", "status": 200,
        "text": "Action for Children:  Al-Rahman House",
        "html": "Action for Children:  Al-Rahman House",
    }]
    store_website_sources(store, supplier_id=1079, documents=documents)
    proposals = build_observation_proposals(
        supplier={"supplier_id": 1079},
        extracted_evidence=[{
            "kind": "service", "value": "Al-Rahman House",
            "source_url": documents[0]["url"],
            "excerpt": "Action for Children:  Al-Rahman House",
        }],
        store=store,
    )
    result = promote_observation_proposals(
        store, proposals, identity_confirmed_supplier_ids={"1079"},
    )
    assert result["rejected"] == []
    assert len(result["promoted"]) == 1
    store.close()


def test_reusable_observation_ledger_is_append_only_and_versioned(tmp_path: Path):
    store = SourceStore(tmp_path / "sources.db")
    first = [{"url": "https://supplier.example/", "status": 200, "text": "Service alpha."}]
    store_website_sources(store, supplier_id=3, documents=first, fetched_at="2026-01-01T00:00:00Z")
    proposal = build_observation_proposals(
        supplier={"supplier_id": 3},
        extracted_evidence=[{"kind": "service", "value": "alpha", "source_url": first[0]["url"], "excerpt": "Service alpha."}],
        store=store,
    )[0]
    promote_observation_proposals(store, [proposal], identity_confirmed_supplier_ids={"3"})
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        store.conn.execute("UPDATE reusable_entity_observation SET predicate='sector'")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        store.conn.execute("DELETE FROM reusable_entity_observation")
    store.close()


def test_standard_adjudication_keeps_buyer_fit_out_but_catches_graph_noise():
    base = {
        "observation_id": "REO-x", "predicate": "service", "object_value": "forensic support",
        "temporal_posture": "historical", "excerpt": "forensic support",
    }
    registration = dict(base, observation_id="REO-r1", predicate="registration", object_value={"identifier": "SC123", "name": "Firm"})
    duplicate_registration = dict(registration, observation_id="REO-r2")
    person = dict(base, observation_id="REO-p", predicate="named_person", object_value={"name": "Karen", "role": "manager"})
    case = dict(base, observation_id="REO-c", predicate="case_study", object_value={"client": "Henry", "service": "support"})
    result = adjudicate_standard_proposals([base, registration, duplicate_registration, person, case])
    assert base in [{k: v for k, v in item.items() if k != "promotion_status"} for item in result["approved"]]
    reasons = [reason for item in result["needs_review"] for reason in item["review_reasons"]]
    assert "duplicate_registration_identifier" in reasons
    assert "named_person_not_fully_identified" in reasons
    assert "individual_service_user_case_study_requires_privacy_review" in reasons


def test_promotion_refuses_a_named_person_whose_name_is_not_stated(tmp_path):
    """'not stated' is two tokens, so the old bare token-count guard let it
    through. It must never reach the graph as a fabricated named contact."""
    from active_board_entity_evidence import promote_observation_proposals
    from source_store import SourceStore

    base = {
        "observation_id": "REO-ns", "predicate": "named_person",
        "object_value": {"name": "not stated", "role": "CEO"},
        "temporal_posture": "current", "excerpt": "not stated",
    }
    result = adjudicate_standard_proposals([base])
    reasons = [reason for item in result["needs_review"] for reason in item["review_reasons"]]

    assert "named_person_not_fully_identified" in reasons
    assert result["approved"] == []

    with SourceStore(tmp_path / "sources.db") as store:
        promotion = promote_observation_proposals(
            store, result["approved"], identity_confirmed_supplier_ids={"1"},
        )
    assert promotion["promoted"] == []


@pytest.mark.parametrize("name", [
    "", "not stated", "Not Stated", "unknown", "n/a", "none", "tbc",
    "Chief Executive Officer", "12345",
    "A Very Long String That Is Nowhere Close To A Plausible Personal Name",
])
def test_implausible_person_names_are_rejected(name):
    from active_board_entity_evidence import _is_plausible_person_name

    assert _is_plausible_person_name(name) is False


def test_a_real_two_word_name_is_plausible():
    from active_board_entity_evidence import _is_plausible_person_name

    assert _is_plausible_person_name("Jane Smith") is True

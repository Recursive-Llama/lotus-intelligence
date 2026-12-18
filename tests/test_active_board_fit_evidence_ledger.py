from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "orgs" / "tender" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from active_board_fit_evidence_ledger import (  # noqa: E402
    build_award_receipt,
    build_buyer_relation_lookup,
    build_ledger,
    classify_requirement,
)


OPPORTUNITY = {
    "ocid": "ocds-example-opportunity",
    "buyer_id": 10,
    # The first CPV is deliberately unrelated: the exact receipt match must
    # come from the non-primary CPV below.
    "primary_cpv": "99990000",
    "additional_cpvs": ["85323000"],
    "as_of": "2026-07-23",
}


OCID_SUPPLIER_COUNTS = {
    "ocds-award-1": 3,
    "ocds-award-2": 1,
    "ocds-award-3": 1,
    "ocds-award-4": 1,
    "ocds-award-5": 1,
    "ocds-award-6": 1,
}


def _context(buyer_id, family, nation, *, resolution="local_authority_area", conflicts=None):
    return {
        "buyer_id": buyer_id,
        "family": {"family": family},
        "selected_geography": {"nation": nation, "region": "UKM00", "locality": "Buyer area"} if nation else None,
        "geography_conflicts": conflicts or {},
        "delivery_reach_resolution": resolution,
    }


def _lookup():
    return build_buyer_relation_lookup(OPPORTUNITY, [
        _context(10, "local_authority", "scotland"),
        _context(11, "local_authority", "scotland"),
        _context(12, "health_body", "england", resolution="health_catchment_region"),
        _context(13, "unknown", "scotland", resolution=None),
    ])


def _awards():
    awards = [
        {
            "award_id": 1, "event_id": "AWE-1", "ocid": "ocds-award-1", "buyer_id": 10, "cpvs": ["85323000"],
            # This is the old complement-logic counterexample: no record of
            # delivery, only a structured framework appointment/ceiling.
            "value_kind": "framework_ceiling", "framework_status": "framework_appointment",
            "award_date": "2025-01-10", "value": 900_000,
        },
        {
            "award_id": 2, "event_id": "AWE-2", "ocid": "ocds-award-2", "buyer_id": 10, "cpvs": ["85323000"],
            "value_kind": "contract", "framework_status": "unknown", "award_date": "2025-08-01",
            "value": 100_000, "registered_office": "London", "evidence_object_ids": ["OCID-2"],
        },
        {
            "award_id": 3, "event_id": "AWE-3", "ocid": "ocds-award-3", "buyer_id": 11, "cpvs": ["85312000"],
            "value_kind": "contract", "award_date": "2021-07-23", "value": 110_000,
        },
        {
            "award_id": 4, "event_id": "AWE-4", "ocid": "ocds-award-4", "buyer_id": 12, "cpvs": ["85100000"],
            "value_kind": "contract", "award_date": "2019-07-22", "value": 120_000,
        },
        {
            "award_id": 5, "event_id": "AWE-5", "ocid": "ocds-award-5", "buyer_id": 12, "cpvs": ["72000000"],
            "value_kind": "contract", "award_date": "2024-07-23", "value": 130_000,
        },
        {
            "award_id": 6, "event_id": "AWE-6", "ocid": "ocds-award-6", "buyer_id": 13, "cpvs": [],
            "award_date": None, "value": None,
        },
    ]
    for award in awards:
        award["ocid_supplier_count"] = OCID_SUPPLIER_COUNTS[award["ocid"]]
    return awards


def _receipt(ledger, award_id):
    return next(row for row in ledger["receipts"] if row["award_id"] == award_id)


def test_delivery_status_uses_real_ocid_supplier_count_and_fails_closed_when_unresolved():
    receipt = build_award_receipt(_awards()[0], opportunity_cpvs=["99990000", "85323000"], buyer_relation_lookup=_lookup())
    assert receipt["delivery_status"] == "framework_appointment"
    assert receipt["framework_supplier_count"] == 3
    assert receipt["delivery_status_basis"] == "ocid_supplier_count"
    assert "delivery_geography_not_evidenced_for_framework_appointment" in receipt["coverage_unknowns"]
    one_supplier = build_award_receipt(
        {"award_id": 99, "ocid": "ocds-sole", "ocid_supplier_count": 1, "buyer_id": 10, "cpvs": ["85323000"], "award_date": "2025-01-01"},
        opportunity_cpvs=["85323000"], buyer_relation_lookup=_lookup(),
    )
    value_kind_only = build_award_receipt(
        {"award_id": 100, "ocid": "ocds-sole-value", "ocid_supplier_count": 1, "buyer_id": 10, "cpvs": ["85323000"], "award_date": "2025-01-01", "value_kind": "framework_ceiling"},
        opportunity_cpvs=["85323000"], buyer_relation_lookup=_lookup(),
    )
    explicit_framework = build_award_receipt(
        {"award_id": 101, "ocid": "ocds-marker-only", "buyer_id": 10, "cpvs": ["85323000"], "award_date": "2025-01-01", "framework_status": "appointed"},
        opportunity_cpvs=["85323000"], buyer_relation_lookup=_lookup(),
    )
    unresolved = build_award_receipt(
        {"award_id": 102, "buyer_id": 10, "cpvs": ["85323000"], "award_date": "2025-01-01"},
        opportunity_cpvs=["85323000"], buyer_relation_lookup=_lookup(),
    )
    assert one_supplier["delivery_status"] == "delivered"
    assert one_supplier["delivery_status_basis"] == "ocid_supplier_count"
    assert value_kind_only["delivery_status"] == "delivered"
    assert explicit_framework["delivery_status"] == "framework_appointment"
    assert explicit_framework["delivery_status_basis"] == "explicit_framework_status"
    assert unresolved["delivery_status"] != "delivered"
    assert unresolved["delivery_status_basis"] == "unknown"
    assert "ocid_supplier_count_unknown" in unresolved["coverage_unknowns"]


def test_full_fixture_ledger_has_all_factual_buckets_and_is_deterministic():
    ledger = build_ledger({"supplier_id": 42}, _awards(), opportunity=OPPORTUNITY, buyer_relation_lookup=_lookup())
    reordered = build_ledger({"supplier_id": 42}, list(reversed(_awards())), opportunity=OPPORTUNITY, buyer_relation_lookup=_lookup())

    assert ledger == reordered
    assert ledger["content_hash"] == reordered["content_hash"]
    assert [row["award_id"] for row in ledger["receipts"]] == [1, 2, 3, 4, 5, 6]
    assert _receipt(ledger, 2)["work_similarity"] == "exact_cpv"
    assert _receipt(ledger, 2)["work_similarity_detail"]["per_opportunity_cpv"][1]["relation"] == "exact_cpv"
    assert _receipt(ledger, 3)["work_similarity"] == "same_family"
    assert _receipt(ledger, 4)["work_similarity"] == "same_division"
    assert _receipt(ledger, 5)["work_similarity"] == "other"
    assert _receipt(ledger, 6)["work_similarity"] == "uncoded"
    assert _receipt(ledger, 2)["buyer_relation"] == "same_buyer"
    assert _receipt(ledger, 3)["buyer_relation"] == "same_family_and_geography"
    assert _receipt(ledger, 5)["buyer_relation"] == "different"
    assert _receipt(ledger, 6)["buyer_relation"] == "unknown"
    assert _receipt(ledger, 2)["geography"]["jurisdiction"]["nation"] == "scotland"
    assert "London" not in json.dumps(_receipt(ledger, 2)["geography"])
    assert _receipt(ledger, 6)["award_date"] is None
    assert _receipt(ledger, 6)["delivery_status"] == "delivered"
    assert _receipt(ledger, 6)["delivery_status_basis"] == "ocid_supplier_count"
    assert _receipt(ledger, 6)["recency"] == "undated"
    assert "award_date_missing" in _receipt(ledger, 6)["coverage_unknowns"]
    assert "award_value_unknown" in _receipt(ledger, 6)["coverage_unknowns"]
    assert _receipt(ledger, 2)["evidence_object_ids"] == ("AWE-2", "OCID-2")
    with pytest.raises(TypeError, match="immutable"):
        _receipt(ledger, 2)["delivery_status"] = "delivered"  # type: ignore[index]


@pytest.mark.parametrize(("statement", "expected"), [
    ("Hold an ISO 9001 certificate.", "cert_shaped"),
    ("Annual turnover must be at least £1m.", "financial_threshold"),
    ("Deliver two comparable contracts during the term.", "delivery_obligation"),
    ("Submit the response through the portal before the deadline.", "submission"),
    ("Explain how the approach will support residents.", "narrative"),
])
def test_requirement_classification_is_routing_only(statement, expected):
    assert classify_requirement(statement) == expected

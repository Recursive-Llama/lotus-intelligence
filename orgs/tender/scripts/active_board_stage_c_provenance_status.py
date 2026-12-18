#!/usr/bin/env python3
"""Derive an explicit authoritative opportunity-provenance status receipt."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Mapping

from active_board_stage_c import _hash, _next_revision, _seal_revision


PROVENANCE_STATUS_VERSION = "stage_c_opportunity_provenance_status.v1"
VALID_STATUSES = {"complete", "partial", "blocked", "partial_blocked"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def build_opportunity_provenance_status_receipt(stage_c: Mapping[str, Any]) -> dict[str, Any]:
    state = stage_c.get("investigation_state") or {}
    structures = [
        item for item in state.get("evidence_structures") or []
        if item.get("structure_type") == "opportunity_provenance"
    ]
    if len(structures) != 1:
        raise ValueError("provenance status requires one canonical opportunity-provenance structure")
    structure = structures[0]
    core = structure.get("coverage") or {}
    if not core or not all(isinstance(value, Mapping) and value.get("known") is True for value in core.values()):
        raise ValueError("provenance status requires complete held core-field coverage")
    source_refs = list((structure.get("computed_values") or {}).get("official_release_source_refs") or [])
    if not source_refs:
        raise ValueError("provenance status requires an authoritative official release reference")
    route_receipts = [
        item for item in state.get("receipts") or []
        if item.get("contract_version") == "stage_c_authoritative_tender_document_route_receipt.v1"
    ]
    public = [item for item in route_receipts if item.get("route_status") == "public" and item.get("fetch_complete") is True]
    blocked = [item for item in route_receipts if item.get("route_status") in {"login_gated", "blocked"}]
    authorities = sorted({str(item.get("authority")) for item in public if item.get("authority")})
    if not public:
        status = "blocked" if blocked else "partial"
    elif blocked:
        status = "partial_blocked"
    else:
        status = "complete"
    receipt = {
        "receipt_id": "OPS-" + _hash([stage_c["snapshot_id"], structure["structure_id"], source_refs, [item.get("receipt_id") for item in route_receipts]], 16),
        "contract_version": PROVENANCE_STATUS_VERSION,
        "board_id": stage_c["board_id"], "snapshot_id": stage_c["snapshot_id"],
        "content_hash": stage_c["content_hash"], "revision": stage_c["revision"],
        "opportunity_provenance_structure_id": structure["structure_id"],
        "authoritative_enrichment_status": status,
        "originating_source": (structure.get("computed_values") or {}).get("source"),
        "official_release_source_refs": copy.deepcopy(source_refs),
        "public_authorities_inspected": authorities,
        "public_route_receipt_ids": sorted(str(item["receipt_id"]) for item in public),
        "blocked_route_receipt_ids": sorted(str(item["receipt_id"]) for item in blocked),
        "fields_by_source": {
            "held_opportunity_provenance": sorted(core),
            "official_tender_routes": sorted({str(item.get("document_role")) for item in public if item.get("document_role")}),
        },
        "attachments": {
            "available": [], "fetched": [],
            "missing": ["full specification", "actual evaluation weightings"],
            "blocked": ["PCS-Tender login-gated procurement documents"] if blocked else [],
        },
        "coverage_boundary": "Authoritative structured notice and public PCS/FTS routes were inspected; the complete tender pack and actual evaluation weightings remain unavailable or login-gated.",
    }
    return validate_opportunity_provenance_status_receipt(stage_c, receipt)


def validate_opportunity_provenance_status_receipt(stage_c: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(receipt, Mapping) or receipt.get("contract_version") != PROVENANCE_STATUS_VERSION:
        raise ValueError("invalid opportunity-provenance status receipt")
    for key in ("board_id", "snapshot_id", "content_hash", "revision"):
        if receipt.get(key) != stage_c.get(key):
            raise ValueError("opportunity-provenance status receipt is stale")
    if receipt.get("authoritative_enrichment_status") not in VALID_STATUSES:
        raise ValueError("opportunity-provenance status is invalid")
    structures = {
        str(item.get("structure_id")): item for item in (stage_c.get("investigation_state") or {}).get("evidence_structures") or []
        if item.get("structure_type") == "opportunity_provenance"
    }
    if str(receipt.get("opportunity_provenance_structure_id")) not in structures:
        raise ValueError("opportunity-provenance status structure does not resolve")
    known_receipts = {
        str(item.get("receipt_id")) for item in (stage_c.get("investigation_state") or {}).get("receipts") or []
        if item.get("receipt_id")
    }
    cited = set(map(str, receipt.get("public_route_receipt_ids") or [])) | set(map(str, receipt.get("blocked_route_receipt_ids") or []))
    if not cited or not cited <= known_receipts:
        raise ValueError("opportunity-provenance status routes do not resolve")
    expected = copy.deepcopy(dict(receipt))
    if expected != receipt:
        raise ValueError("opportunity-provenance status receipt is not canonical")
    return expected


def append_opportunity_provenance_status_transition(
    stage_c: Mapping[str, Any], *, created_at: str | None = None,
) -> dict[str, Any]:
    created_at = created_at or _now()
    state = stage_c.get("investigation_state") or {}
    if any(item.get("contract_version") == PROVENANCE_STATUS_VERSION for item in state.get("receipts") or []):
        raise ValueError("opportunity-provenance status is already recorded")
    receipt = build_opportunity_provenance_status_receipt(stage_c)
    revised = _next_revision(stage_c, created_at=created_at, stage="opportunity_provenance_status_recorded")
    revised_receipt = copy.deepcopy(receipt)
    revised_receipt.update({
        "evaluated_snapshot_id": receipt.pop("snapshot_id"),
        "evaluated_content_hash": receipt.pop("content_hash"),
        "evaluated_revision": receipt.pop("revision"),
        "snapshot_id": revised.get("snapshot_id"),
        "content_hash": revised.get("content_hash"),
        "revision": revised["revision"],
        "created_at": created_at,
    })
    # The receipt's provenance facts bind the evaluated parent.  The child identity is
    # supplied by the enclosing sealed revision rather than pre-seal placeholder fields.
    revised_receipt.pop("snapshot_id", None)
    revised_receipt.pop("content_hash", None)
    revised_receipt.pop("revision", None)
    revised["investigation_state"]["receipts"].append(revised_receipt)
    revised["investigation_state"]["trail"].append({
        "trail_id": "CTL-" + _hash([revised_receipt["receipt_id"], revised["revision"]], 16),
        "event": "opportunity_provenance_status_recorded",
        "finding": f"Recorded authoritative opportunity enrichment as {revised_receipt['authoritative_enrichment_status']} with explicit public and blocked route receipts.",
        "source_refs": [revised_receipt["receipt_id"], revised_receipt["opportunity_provenance_structure_id"],
                        *revised_receipt["public_route_receipt_ids"], *revised_receipt["blocked_route_receipt_ids"]],
        "created_at": created_at,
    })
    return _seal_revision(revised)

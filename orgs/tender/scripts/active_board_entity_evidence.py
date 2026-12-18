#!/usr/bin/env python3
"""Reusable website/source evidence ledger for active-board v2.

The source store owns immutable page versions and chunks.  This module owns atomic,
opportunity-independent entity observations promoted from those sources.  Buyer- or
opportunity-relative interpretations remain on boards and cannot enter this ledger.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from source_store import SourceStore


SCHEMA_VERSION = "reusable_entity_observation.v1"
REUSABLE_PREDICATES = {
    "self_description", "service", "sector", "accreditation", "framework",
    "case_study", "office", "coverage_claim", "named_person",
    "contact_recommendation", "delivery_model", "partnership", "group_relationship",
    "registration", "regulatory_claim", "financial_summary",
}
SOURCE_STRENGTHS = {
    "firm_primary", "authoritative_registry", "public_contract_record",
    "client_or_partner", "weak_third_party",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _hash(value: Any, length: int = 16) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()[:length]


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS reusable_entity_observation (
          observation_id TEXT PRIMARY KEY,
          schema_version TEXT NOT NULL,
          entity_type TEXT NOT NULL,
          entity_id TEXT NOT NULL,
          legal_entity_id TEXT,
          subject_relationship TEXT NOT NULL,
          predicate TEXT NOT NULL,
          object_json TEXT NOT NULL,
          source_id TEXT NOT NULL,
          source_version TEXT NOT NULL,
          chunk_id TEXT NOT NULL,
          excerpt TEXT NOT NULL,
          source_strength TEXT NOT NULL,
          certainty TEXT NOT NULL,
          source_claim_date TEXT,
          observed_at TEXT NOT NULL,
          valid_until TEXT,
          origin_board_id TEXT,
          origin_task_ids_json TEXT NOT NULL DEFAULT '[]',
          extractor_version TEXT NOT NULL,
          semantic_key TEXT NOT NULL,
          created_at TEXT NOT NULL,
          temporal_posture TEXT NOT NULL DEFAULT 'undated',
          UNIQUE(semantic_key, source_id, source_version)
        );
        CREATE INDEX IF NOT EXISTS idx_reusable_entity_observation_entity
          ON reusable_entity_observation(entity_type,entity_id,predicate,observed_at);
        CREATE TRIGGER IF NOT EXISTS reusable_entity_observation_no_update
        BEFORE UPDATE ON reusable_entity_observation
        BEGIN SELECT RAISE(ABORT, 'reusable entity observations are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS reusable_entity_observation_no_delete
        BEFORE DELETE ON reusable_entity_observation
        BEGIN SELECT RAISE(ABORT, 'reusable entity observations are immutable'); END;
        """
    )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(reusable_entity_observation)")}
    if "temporal_posture" not in columns:
        conn.execute(
            "ALTER TABLE reusable_entity_observation ADD COLUMN temporal_posture TEXT NOT NULL DEFAULT 'undated'"
        )
    conn.commit()


def store_website_sources(
    store: SourceStore, *, supplier_id: int | str, documents: Sequence[Mapping[str, Any]],
    fetched_at: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Version fetched pages before extracting or promoting claims."""
    fetched_at = fetched_at or _now()
    by_url = {}
    for document in documents:
        url = str(document.get("final_url") or document.get("url") or "").strip()
        if not url:
            continue
        text = str(document.get("text") or "")
        status = int(document.get("status") or 0)
        fetch_status = "ok" if status and status < 400 and text else "failed"
        doc = store.upsert_document(
            canonical_url=url, fetched_url=str(document.get("final_url") or url),
            clean_text=text, raw_bytes=document.get("html") or text,
            title=str(document.get("title") or ""), source_authority="supplier",
            page_type=str(document.get("page_type") or "generic")
            if str(document.get("page_type") or "generic") in {
                "contact", "service", "case_study", "policy", "award", "minutes", "financial", "generic"
            } else "generic",
            entity_links=[f"supplier:{supplier_id}"], discovered_by=["active_board_v2"],
            fetch_status=fetch_status, http_status=status or None,
            content_type=str(document.get("content_type") or "text/html"),
            fetched_at=fetched_at, fetch_tool_version="active_board_v2_website_v1",
        )
        by_url[url] = doc.to_dict()
    return by_url


def build_observation_proposals(
    *, supplier: Mapping[str, Any], extracted_evidence: Sequence[Mapping[str, Any]],
    store: SourceStore, origin_board_id: str | None = None,
    origin_task_ids: Sequence[str] = (), extractor_version: str = "firm_site_evidence_v1",
    observed_at: str | None = None,
) -> list[dict[str, Any]]:
    """Convert reusable extractor output into source-resolved promotion proposals."""
    observed_at = observed_at or _now()
    supplier_id = str(supplier.get("supplier_id") or supplier.get("id") or "")
    if not supplier_id:
        raise ValueError("supplier identity is required")
    chunks = store.all_chunks(entity_id=f"supplier:{supplier_id}")
    proposals = []
    for evidence in extracted_evidence:
        predicate = str(evidence.get("kind") or "")
        if predicate not in REUSABLE_PREDICATES:
            continue
        excerpt = re.sub(r"\s+", " ", str(evidence.get("excerpt") or "")).strip()
        source_url = str(evidence.get("source_url") or "")
        source_strength = str(evidence.get("source_strength") or "firm_primary")
        if source_strength not in SOURCE_STRENGTHS:
            source_strength = "weak_third_party"
        matches = []
        for chunk in chunks:
            document = store.get_document(chunk.source_id)
            if source_url and source_url not in {document.canonical_url, document.fetched_url}:
                continue
            if excerpt and excerpt in re.sub(r"\s+", " ", chunk.clean_text):
                matches.append((document, chunk))
        if not matches:
            continue
        # Ambiguity that matters is ambiguity about WHICH SOURCE said it. A phrase
        # repeated within one page is not that: a service named once per location
        # on a directory page still has exactly one provenance. Requiring a single
        # chunk match penalised precisely the most prominent facts -- the more a
        # site repeated a service, the more certain it was to be discarded -- so
        # collapse within a document to its first chunk and only refuse when two
        # different documents could be the source.
        source_ids = {document.source_id for document, _chunk in matches}
        if len(source_ids) != 1:
            continue
        document, chunk = min(matches, key=lambda pair: pair[1].chunk_id)
        value = evidence.get("value")
        semantic_key = _hash([supplier_id, predicate, value], 32)
        proposal = {
            "observation_id": "REO-" + _hash([semantic_key, document.source_id, document.source_version]),
            "schema_version": SCHEMA_VERSION,
            "entity_type": "supplier", "entity_id": supplier_id,
            "legal_entity_id": (supplier.get("identity") or {}).get("crn") or supplier.get("crn"),
            "subject_relationship": str(evidence.get("subject_relationship") or "legal_entity"),
            "predicate": predicate, "object_value": value,
            "source_ref": {
                "source_id": document.source_id, "source_version": document.source_version,
                "chunk_id": chunk.chunk_id,
            },
            "excerpt": excerpt, "source_strength": source_strength,
            "certainty": "explicit" if evidence.get("certainty") != "contextual" else "contextual",
            "source_claim_date": evidence.get("source_claim_date"),
            "temporal_posture": (
                evidence.get("temporal_posture")
                if evidence.get("temporal_posture") in {"current", "historical", "undated"}
                else "undated"
            ),
            "observed_at": observed_at, "valid_until": evidence.get("valid_until"),
            "origin_board_id": origin_board_id,
            "origin_task_ids": list(dict.fromkeys(str(value) for value in origin_task_ids)),
            "extractor_version": extractor_version, "semantic_key": semantic_key,
            "promotion_status": "proposed",
        }
        proposals.append(proposal)
    return proposals


def promote_observation_proposals(
    store: SourceStore, proposals: Sequence[Mapping[str, Any]], *,
    identity_confirmed_supplier_ids: set[str],
) -> dict[str, Any]:
    """Validate and append reusable observations; never write board judgements."""
    ensure_schema(store.conn)
    promoted, rejected, duplicates = [], [], []
    forbidden = {"edge", "fit", "viability", "buyer_preference", "ranking", "winner", "strength", "weakness"}
    for raw in proposals:
        item = dict(raw)
        reasons = []
        supplier_id = str(item.get("entity_id") or "")
        if supplier_id not in identity_confirmed_supplier_ids:
            reasons.append("supplier_identity_not_confirmed")
        if item.get("predicate") not in REUSABLE_PREDICATES:
            reasons.append("predicate_not_reusable")
        if item.get("source_strength") not in SOURCE_STRENGTHS:
            reasons.append("invalid_source_strength")
        if any(word in str(item.get("predicate") or "").casefold() for word in forbidden):
            reasons.append("board_judgement_cannot_enter_reusable_graph")
        ref = item.get("source_ref") or {}
        if not store.source_ref_exists(ref.get("source_id"), ref.get("chunk_id"), ref.get("source_version")):
            reasons.append("source_ref_does_not_resolve")
        else:
            chunk = store.get_chunk(ref["chunk_id"])
            normalized_excerpt = re.sub(r"\s+", " ", str(item.get("excerpt") or "")).strip()
            normalized_chunk = re.sub(r"\s+", " ", chunk.clean_text).strip()
            if not normalized_excerpt or normalized_excerpt not in normalized_chunk:
                reasons.append("excerpt_not_literal_in_source_chunk")
        if item.get("subject_relationship") not in {"legal_entity", "trading_name", "group", "subsidiary", "service_brand"}:
            reasons.append("invalid_subject_relationship")
        if item.get("temporal_posture") not in {"current", "historical", "undated"}:
            reasons.append("invalid_temporal_posture")
        if reasons:
            rejected.append({"observation_id": item.get("observation_id"), "reasons": reasons})
            continue
        values = (
            item["observation_id"], item["schema_version"], item["entity_type"], supplier_id,
            item.get("legal_entity_id"), item["subject_relationship"], item["predicate"],
            _json(item.get("object_value")), ref["source_id"], str(ref["source_version"]),
            ref["chunk_id"], item["excerpt"], item["source_strength"], item["certainty"],
            item.get("source_claim_date"), item["observed_at"], item.get("valid_until"),
            item.get("origin_board_id"), _json(item.get("origin_task_ids") or []),
            item["extractor_version"], item["semantic_key"], _now(),
        )
        before = store.conn.total_changes
        store.conn.execute(
            "INSERT OR IGNORE INTO reusable_entity_observation "
            "(observation_id,schema_version,entity_type,entity_id,legal_entity_id,subject_relationship,"
            "predicate,object_json,source_id,source_version,chunk_id,excerpt,source_strength,certainty,"
            "source_claim_date,observed_at,valid_until,origin_board_id,origin_task_ids_json,extractor_version,"
            "semantic_key,created_at,temporal_posture) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (*values, item["temporal_posture"]),
        )
        if store.conn.total_changes == before:
            duplicates.append(item["observation_id"])
        else:
            promoted.append(item["observation_id"])
    store.conn.commit()
    return {"promoted": promoted, "rejected": rejected, "duplicates": duplicates}


_IMPLAUSIBLE_PERSON_NAMES = {
    "not stated", "unstated", "unknown", "n/a", "na", "none", "tbc",
    "not available", "not provided", "not given", "not disclosed",
    "not specified", "unspecified", "no name", "unnamed", "anonymous",
}
# Job-title vocabulary. A named_person value made entirely of these words
# ("Chief Executive Officer") is a role, not a name -- it has no name to
# promote.
_ROLE_ONLY_WORDS = {
    "chief", "executive", "officer", "director", "managing", "manager",
    "head", "chair", "chairman", "chairwoman", "chairperson", "president",
    "founder", "co-founder", "owner", "partner", "trustee", "secretary",
    "treasurer", "coordinator", "lead", "of", "and", "the", "team",
    "board", "senior", "deputy", "assistant", "general", "operations",
    "commercial", "finance", "operating", "technology", "information",
}


def _is_plausible_person_name(name: str) -> bool:
    """A guard for `named_person.name`: absence must never be papered over.

    Rejects the empty string, common placeholder text for "we don't know",
    a bare role title with no actual name, a pure number, and anything far
    longer than a plausible personal name could be. A plausible name still
    needs at least a first and last token.
    """
    cleaned = re.sub(r"\s+", " ", (name or "")).strip()
    if not cleaned:
        return False
    if cleaned.casefold() in _IMPLAUSIBLE_PERSON_NAMES:
        return False
    if re.fullmatch(r"[\d\s.,-]+", cleaned):
        return False
    if len(cleaned) > 60:
        return False
    tokens = cleaned.split()
    if len(tokens) < 2:
        return False
    if len(tokens) > 6:
        return False
    if all(token.casefold().strip(".,") in _ROLE_ONLY_WORDS for token in tokens):
        return False
    return True


_PLACEHOLDER_VALUES = frozenset({
    "", "none", "null", "n/a", "na", "not stated", "unstated", "unknown",
    "not specified", "unspecified", "not provided", "not given", "tbc", "-",
})


def _is_placeholder(value: Any) -> bool:
    """Is this value a stand-in for "we could not tell" rather than a fact?

    A null office and `{"body": "not stated"}` both reached the store on the
    2026-07-25 run. Absence is a correct outcome and must be recorded as
    absence -- promoting a placeholder makes a gap look like a finding, which
    is worse than the gap.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in _PLACEHOLDER_VALUES
    if isinstance(value, Mapping):
        return not value or all(_is_placeholder(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return not value or all(_is_placeholder(item) for item in value)
    return False


def adjudicate_standard_proposals(
    proposals: Sequence[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Apply the reusable-ledger quality floor before graph promotion.

    This is deliberately not buyer-fit filtering. Historical and broadly useful facts
    may pass. Ambiguous typing, duplicate registrations, and personally identifying
    service-user case studies require review rather than becoming graph truth.
    """
    accepted, needs_review = [], []
    seen_registrations = set()
    seen_exact = set()
    for raw in proposals:
        item = dict(raw)
        reasons = []
        predicate = item.get("predicate")
        value = item.get("object_value")
        exact_key = (predicate, _json(value).casefold())
        if exact_key in seen_exact:
            reasons.append("duplicate_fact_in_extraction_run")
        seen_exact.add(exact_key)
        if predicate == "registration":
            identifier = str((value or {}).get("identifier") or "") if isinstance(value, Mapping) else ""
            if not identifier:
                reasons.append("registration_identifier_missing")
            elif identifier.casefold() in seen_registrations:
                reasons.append("duplicate_registration_identifier")
            seen_registrations.add(identifier.casefold())
        if _is_placeholder(value):
            reasons.append("placeholder_value_not_a_fact")
        if predicate == "accreditation" and isinstance(value, Mapping):
            # An accreditation with no awarding body is not checkable and is
            # usually a constitution fact wearing the wrong label -- the British
            # Red Cross returned "Royal Charter 1908" and four charity
            # registration numbers, each with body "not stated".
            if _is_placeholder(value.get("body")):
                reasons.append("accreditation_without_awarding_body")
        if predicate == "named_person":
            name = str((value or {}).get("name") or "") if isinstance(value, Mapping) else ""
            if not _is_plausible_person_name(name):
                reasons.append("named_person_not_fully_identified")
        if predicate == "case_study" and isinstance(value, Mapping):
            client = str(value.get("client") or "")
            if client and len(client.split()) <= 2 and not any(
                marker in client.casefold() for marker in {"council", "nhs", "trust", "university", "company", "service"}
            ):
                reasons.append("individual_service_user_case_study_requires_privacy_review")
        if predicate == "delivery_model":
            rendered = _json(value).casefold()
            if "largest" in rendered and not any(
                marker in rendered for marker in {"peer-led", "person-centred", "trauma-informed", "co-produced", "recovery"}
            ):
                reasons.append("comparative_scale_claim_is_not_a_delivery_model")
        if reasons:
            item["review_reasons"] = reasons
            item["promotion_status"] = "needs_review"
            needs_review.append(item)
        else:
            item["promotion_status"] = "approved"
            accepted.append(item)
    return {"approved": accepted, "needs_review": needs_review}


def project_supplier_observations(
    store: SourceStore, supplier_id: int | str, *, predicates: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Project reusable history for a board without turning it into a conclusion."""
    if not store.read_only:
        ensure_schema(store.conn)
    elif not store.conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reusable_entity_observation'"
    ).fetchone():
        raise ValueError("reusable entity observation schema is not present")
    params: list[Any] = [str(supplier_id)]
    where = "entity_type='supplier' AND entity_id=?"
    if predicates:
        where += " AND predicate IN (" + ",".join("?" for _ in predicates) + ")"
        params.extend(predicates)
    rows = store.conn.execute(
        f"SELECT * FROM reusable_entity_observation WHERE {where} ORDER BY observed_at,observation_id",
        params,
    ).fetchall()
    return [{
        "observation_id": row["observation_id"], "predicate": row["predicate"],
        "object_value": json.loads(row["object_json"]), "excerpt": row["excerpt"],
        "source_ref": {"source_id": row["source_id"], "source_version": row["source_version"], "chunk_id": row["chunk_id"]},
        "source_strength": row["source_strength"], "certainty": row["certainty"],
        "source_claim_date": row["source_claim_date"], "observed_at": row["observed_at"],
        "temporal_posture": row["temporal_posture"],
        "valid_until": row["valid_until"], "origin_board_id": row["origin_board_id"],
        "origin_task_ids": json.loads(row["origin_task_ids_json"]),
        "subject_relationship": row["subject_relationship"],
    } for row in rows]

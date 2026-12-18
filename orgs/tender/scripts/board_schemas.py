#!/usr/bin/env python3
"""Dataclasses, DDL and validators for M1 board-adjacent schemas."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


FETCH_STATUSES = ("ok", "blocked", "failed", "not_html", "unsupported")
SOURCE_AUTHORITIES = ("official", "buyer", "supplier", "government", "registry", "media", "unknown")
PAGE_TYPES = ("contact", "service", "case_study", "policy", "award", "minutes", "financial", "generic")
FACET_TYPES = (
    "service", "geography", "premises", "accreditation", "buyer", "outcome",
    "delivery_model", "case_study", "contact", "policy", "financial_pressure",
    "procurement", "relationship", "price_value", "staff", "partner",
)
OBSERVATION_CLAIM_TYPES = (
    "service", "geography", "award", "contact", "buyer_priority", "outcome",
    "relationship", "premises", "accreditation", "delivery_model", "financial",
)
CERTAINTIES = ("observed", "inferred", "weak", "conflicting")
REUSABLE_SCOPES = ("general", "category", "buyer", "opportunity", "not_reusable")
PROMOTION_STATUSES = ("candidate", "promoted", "rejected", "needs_review")
EVIDENCE_GRADES = ("current_verified", "historically_required", "recent_inferred", "weak_inferred")
TASK_TYPES = (
    "supplier_cell", "buyer_lens", "buyer_frame", "field_recall", "relationship_typing",
    "contact_resolution", "competitor_probe", "mitigation_probe",
)
HYPOTHESIS_STATUSES = ("proposed", "testing", "supported", "weakened", "retired")
HYPOTHESIS_SCOPES = ("supplier", "buyer", "field", "opportunity", "card")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _require(value: Any, name: str) -> None:
    if value in (None, "", [], {}):
        raise ValueError(f"{name} is required")


def _choice(value: str, allowed: tuple[str, ...], name: str) -> None:
    if value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}")


def _list(value: Any, name: str) -> None:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")


def valid_search_receipt(receipt: dict | None) -> bool:
    """Return true only for a bounded search receipt with class and query scope."""

    if not isinstance(receipt, dict):
        return False
    source_classes = receipt.get("source_classes") or receipt.get("sources") or []
    urls_or_queries = receipt.get("urls_or_queries") or receipt.get("urls") or receipt.get("queries") or []
    return bool(source_classes) and bool(urls_or_queries)


@dataclass
class SourceDocument:
    source_id: str
    canonical_url: str
    fetched_url: str
    url_hash: str
    source_version: int | str
    fetched_at: str
    fetch_status: str
    http_status: int | None
    content_type: str
    etag: str | None
    last_modified: str | None
    content_hash: str
    text_hash: str
    raw_storage_ref: str
    clean_text_ref: str
    title: str
    language: str
    source_authority: str
    page_type: str
    entity_links: list[str] = field(default_factory=list)
    opportunity_links: list[str] = field(default_factory=list)
    discovered_by: list[str] = field(default_factory=list)
    fetch_tool_version: str = ""
    supersedes_source_id: str | None = None

    def validate(self) -> None:
        for key in ("source_id", "canonical_url", "fetched_url", "url_hash", "fetched_at", "fetch_status", "content_hash", "text_hash"):
            _require(getattr(self, key), key)
        _choice(self.fetch_status, FETCH_STATUSES, "fetch_status")
        _choice(self.source_authority, SOURCE_AUTHORITIES, "source_authority")
        _choice(self.page_type, PAGE_TYPES, "page_type")
        _list(self.entity_links, "entity_links")
        _list(self.opportunity_links, "opportunity_links")
        _list(self.discovered_by, "discovered_by")

    def to_dict(self) -> dict:
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SourceDocument":
        item = cls(**data)
        item.validate()
        return item


@dataclass
class SourceChunk:
    chunk_id: str
    source_id: str
    source_version: int | str
    ordinal: int
    char_start: int
    char_end: int
    text_hash: str
    heading_path: list[str]
    clean_text: str
    token_count: int
    embedding_id: str | None = None
    facet_ids: list[str] = field(default_factory=list)

    def validate(self) -> None:
        for key in ("chunk_id", "source_id", "text_hash", "clean_text"):
            _require(getattr(self, key), key)
        if self.char_start < 0 or self.char_end < self.char_start:
            raise ValueError("chunk offsets are invalid")
        if self.token_count < 0:
            raise ValueError("token_count must be non-negative")
        _list(self.heading_path, "heading_path")
        _list(self.facet_ids, "facet_ids")

    def to_dict(self) -> dict:
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SourceChunk":
        item = cls(**data)
        item.validate()
        return item


@dataclass
class SourceFacet:
    facet_id: str
    source_id: str
    chunk_ids: list[str]
    facet_type: str
    value: str
    entity_scope: list[str]
    opportunity_scope: str | None
    confidence: str
    extract_method: str
    evidence_id: str | None = None

    def validate(self) -> None:
        _require(self.facet_id, "facet_id")
        _require(self.source_id, "source_id")
        _require(self.chunk_ids, "chunk_ids")
        _choice(self.facet_type, FACET_TYPES, "facet_type")
        _choice(self.confidence, ("low", "medium", "high"), "confidence")
        _choice(self.extract_method, ("deterministic", "llm", "hybrid"), "extract_method")
        _list(self.chunk_ids, "chunk_ids")
        _list(self.entity_scope, "entity_scope")

    def to_dict(self) -> dict:
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SourceFacet":
        item = cls(**data)
        item.validate()
        return item


@dataclass
class EvidenceObservation:
    observation_id: str
    claim_type: str
    subject: dict
    predicate: str
    object_value: str
    source_refs: list[dict]
    excerpt: str
    certainty: str
    reusable_scope: str
    promotion_status: str
    extractor_version: str
    evidence_grade: str | None = None
    grade_basis: str | None = None
    created_at: str = field(default_factory=_now)

    def validate(self, chunks: dict[str, SourceChunk] | None = None) -> None:
        _require(self.observation_id, "observation_id")
        _choice(self.claim_type, OBSERVATION_CLAIM_TYPES, "claim_type")
        _require(self.subject, "subject")
        _require(self.predicate, "predicate")
        _require(self.object_value, "object_value")
        _require(self.source_refs, "source_refs")
        _require(self.excerpt, "excerpt")
        _choice(self.certainty, CERTAINTIES, "certainty")
        _choice(self.reusable_scope, REUSABLE_SCOPES, "reusable_scope")
        _choice(self.promotion_status, PROMOTION_STATUSES, "promotion_status")
        if self.evidence_grade is not None:
            _choice(self.evidence_grade, EVIDENCE_GRADES, "evidence_grade")
        _list(self.source_refs, "source_refs")
        if chunks:
            validate_excerpt_refs(self, chunks)

    def to_dict(self) -> dict:
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "EvidenceObservation":
        item = cls(**data)
        item.validate()
        return item


@dataclass
class BoardResearchTask:
    task_id: str
    board_run_id: str
    task_type: str
    priority: float
    priority_reason: str
    row_ids: list[str]
    column_ids: list[str]
    question: str
    proof_test: str | None
    current_state: dict
    hypothesis_ids: list[str]
    retrieval_plan: dict
    budgets: dict
    write_targets: dict
    stop_conditions: list[str]
    idempotency_key: str
    expected_decision_effect: str | None = None
    scope: str | None = None
    search_query: str | None = None
    allowed_write_targets: dict | None = None

    def validate(self) -> None:
        _require(self.task_id, "task_id")
        _require(self.board_run_id, "board_run_id")
        _choice(self.task_type, TASK_TYPES, "task_type")
        _require(self.priority_reason, "priority_reason")
        _require(self.question, "question")
        _require(self.retrieval_plan, "retrieval_plan")
        _require(self.budgets, "budgets")
        _require(self.write_targets, "write_targets")
        _require(self.stop_conditions, "stop_conditions")
        _require(self.idempotency_key, "idempotency_key")
        if self.allowed_write_targets is not None and not isinstance(self.allowed_write_targets, dict):
            raise ValueError("allowed_write_targets must be an object")
        for key in ("graph_queries", "source_classes", "expected_page_types", "search_queries"):
            _list(self.retrieval_plan.get(key, []), f"retrieval_plan.{key}")
        for key in ("max_graph_results", "max_cached_sources", "max_new_fetches", "max_llm_calls"):
            if key not in self.budgets:
                raise ValueError(f"budgets.{key} is required")

    def to_dict(self) -> dict:
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "BoardResearchTask":
        item = cls(**data)
        item.validate()
        return item


@dataclass
class Hypothesis:
    hypothesis_id: str
    board_run_id: str
    title: str
    scope: str
    subjects: dict
    supporting_evidence_ids: list[str]
    conflicting_evidence_ids: list[str]
    unresolved_questions: list[str]
    decision_effect: str
    card_effect: str
    status: str
    next_probe: str | None
    created_from: dict
    last_tested_at: str | None = None

    def validate(self) -> None:
        for key in ("hypothesis_id", "board_run_id", "title", "scope", "subjects", "decision_effect", "card_effect", "status"):
            _require(getattr(self, key), key)
        _choice(self.scope, HYPOTHESIS_SCOPES, "scope")
        _choice(self.decision_effect, ("high", "medium", "low"), "decision_effect")
        _choice(self.card_effect, ("creates_angle", "strengthens_angle", "weakens_angle", "blocks_card", "none"), "card_effect")
        _choice(self.status, HYPOTHESIS_STATUSES, "status")
        _list(self.supporting_evidence_ids, "supporting_evidence_ids")
        _list(self.conflicting_evidence_ids, "conflicting_evidence_ids")
        _list(self.unresolved_questions, "unresolved_questions")

    def to_dict(self) -> dict:
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Hypothesis":
        item = cls(**data)
        item.validate()
        return item


def validate_excerpt_refs(observation: EvidenceObservation, chunks: dict[str, SourceChunk]) -> None:
    for ref in observation.source_refs:
        source_id = ref.get("source_id")
        source_version = ref.get("source_version")
        chunk_id = ref.get("chunk_id")
        if chunk_id not in chunks:
            raise ValueError(f"unknown chunk_id in source_refs: {chunk_id}")
        chunk = chunks[chunk_id]
        if not source_id or source_id != chunk.source_id:
            raise ValueError("source_ref chunk does not belong to source_id")
        if source_version in (None, "") or str(source_version) != str(chunk.source_version):
            raise ValueError("source_ref chunk does not belong to source_version")
        start = ref.get("excerpt_start")
        end = ref.get("excerpt_end")
        if isinstance(start, int) and isinstance(end, int):
            if chunk.clean_text[start:end] != observation.excerpt:
                raise ValueError("observation excerpt offsets do not match chunk text")
        elif observation.excerpt not in chunk.clean_text:
            raise ValueError("observation excerpt is not present in referenced chunk")


def round_trip(item: Any) -> Any:
    return item.__class__.from_dict(json.loads(json.dumps(item.to_dict(), ensure_ascii=False)))


def make_id(prefix: str, payload: Any) -> str:
    return f"{prefix}-{_hash(payload)[:16]}"


SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS source_document (
  source_id TEXT PRIMARY KEY,
  canonical_url TEXT NOT NULL,
  fetched_url TEXT NOT NULL,
  url_hash TEXT NOT NULL,
  source_version TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  fetch_status TEXT NOT NULL CHECK (fetch_status IN ('ok','blocked','failed','not_html','unsupported')),
  http_status INTEGER,
  content_type TEXT,
  etag TEXT,
  last_modified TEXT,
  content_hash TEXT NOT NULL,
  text_hash TEXT NOT NULL,
  raw_storage_ref TEXT,
  clean_text_ref TEXT,
  title TEXT,
  language TEXT,
  source_authority TEXT NOT NULL CHECK (source_authority IN ('official','buyer','supplier','government','registry','media','unknown')),
  page_type TEXT NOT NULL CHECK (page_type IN ('contact','service','case_study','policy','award','minutes','financial','generic')),
  entity_links_json TEXT NOT NULL DEFAULT '[]',
  opportunity_links_json TEXT NOT NULL DEFAULT '[]',
  discovered_by_json TEXT NOT NULL DEFAULT '[]',
  fetch_tool_version TEXT,
  supersedes_source_id TEXT
);

CREATE TABLE IF NOT EXISTS source_chunk (
  chunk_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  source_version TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  char_start INTEGER NOT NULL,
  char_end INTEGER NOT NULL,
  text_hash TEXT NOT NULL,
  heading_path_json TEXT NOT NULL DEFAULT '[]',
  clean_text TEXT NOT NULL,
  token_count INTEGER NOT NULL,
  embedding_id TEXT,
  facet_ids_json TEXT NOT NULL DEFAULT '[]',
  FOREIGN KEY (source_id) REFERENCES source_document(source_id)
);

CREATE TABLE IF NOT EXISTS source_facet (
  facet_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  chunk_ids_json TEXT NOT NULL DEFAULT '[]',
  facet_type TEXT NOT NULL,
  value TEXT NOT NULL,
  entity_scope_json TEXT NOT NULL DEFAULT '[]',
  opportunity_scope TEXT,
  confidence TEXT NOT NULL CHECK (confidence IN ('low','medium','high')),
  extract_method TEXT NOT NULL CHECK (extract_method IN ('deterministic','llm','hybrid')),
  evidence_id TEXT,
  FOREIGN KEY (source_id) REFERENCES source_document(source_id)
);

CREATE TABLE IF NOT EXISTS evidence_observation (
  observation_id TEXT PRIMARY KEY,
  claim_type TEXT NOT NULL,
  subject_json TEXT NOT NULL,
  predicate TEXT NOT NULL,
  object_value TEXT NOT NULL,
  source_refs_json TEXT NOT NULL,
  excerpt TEXT NOT NULL,
  certainty TEXT NOT NULL CHECK (certainty IN ('observed','inferred','weak','conflicting')),
  reusable_scope TEXT NOT NULL CHECK (reusable_scope IN ('general','category','buyer','opportunity','not_reusable')),
  promotion_status TEXT NOT NULL CHECK (promotion_status IN ('candidate','promoted','rejected','needs_review')),
  extractor_version TEXT NOT NULL,
  created_at TEXT NOT NULL,
  evidence_grade TEXT,
  grade_basis TEXT
);

CREATE TABLE IF NOT EXISTS board_research_task (
  task_id TEXT PRIMARY KEY,
  board_run_id TEXT NOT NULL,
  task_type TEXT NOT NULL,
  priority REAL NOT NULL,
  priority_reason TEXT NOT NULL,
  row_ids_json TEXT NOT NULL DEFAULT '[]',
  column_ids_json TEXT NOT NULL DEFAULT '[]',
  question TEXT NOT NULL,
  proof_test TEXT,
  current_state_json TEXT NOT NULL DEFAULT '{}',
  hypothesis_ids_json TEXT NOT NULL DEFAULT '[]',
  retrieval_plan_json TEXT NOT NULL,
  budgets_json TEXT NOT NULL,
  write_targets_json TEXT NOT NULL,
  stop_conditions_json TEXT NOT NULL DEFAULT '[]',
  idempotency_key TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS board_hypothesis (
  hypothesis_id TEXT PRIMARY KEY,
  board_run_id TEXT NOT NULL,
  title TEXT NOT NULL,
  scope TEXT NOT NULL CHECK (scope IN ('supplier','buyer','field','opportunity','card')),
  subjects_json TEXT NOT NULL,
  supporting_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
  conflicting_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
  unresolved_questions_json TEXT NOT NULL DEFAULT '[]',
  decision_effect TEXT NOT NULL CHECK (decision_effect IN ('high','medium','low')),
  card_effect TEXT NOT NULL CHECK (card_effect IN ('creates_angle','strengthens_angle','weakens_angle','blocks_card','none')),
  status TEXT NOT NULL CHECK (status IN ('proposed','testing','supported','weakened','retired')),
  next_probe TEXT,
  created_from_json TEXT NOT NULL DEFAULT '{}',
  last_tested_at TEXT
);
""".strip()

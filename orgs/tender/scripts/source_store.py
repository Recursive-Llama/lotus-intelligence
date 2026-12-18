#!/usr/bin/env python3
"""SQLite-backed source registry for board-directed research."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from board_schemas import (
    SQLITE_DDL,
    EvidenceObservation,
    SourceChunk,
    SourceDocument,
    make_id,
)


DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "sources.db"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _hash_text(value: str | bytes) -> str:
    raw = value if isinstance(value, bytes) else value.encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _canonical_url(value: str) -> str:
    return " ".join(str(value or "").strip().split())


def _chunks(text: str, *, max_chars: int = 1800) -> list[tuple[int, int, str]]:
    clean = text or ""
    if not clean:
        # A failed/blocked fetch is still a useful versioned source receipt, but an
        # empty string is not evidence and SourceChunk correctly forbids it.
        return []
    result = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + max_chars)
        if end < len(clean):
            split = clean.rfind("\n", start, end)
            if split > start + 300:
                end = split
        result.append((start, end, clean[start:end]))
        start = end
        while start < len(clean) and clean[start] == "\n":
            start += 1
    return result


class SourceStore:
    """Owns source documents, chunks, observations and commit rejection receipts."""

    def __init__(self, path: str | Path | None = None, *, read_only: bool = False):
        self.path = Path(path or DEFAULT_DB)
        self.read_only = read_only
        if read_only:
            uri = f"file:{self.path.resolve()}?mode=ro"
            self.conn = sqlite3.connect(uri, uri=True)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(self.path)
            self.conn.executescript(SQLITE_DDL)
            self._create_extra_tables()
            self._migrate_additive_columns()
            self.conn.commit()
        self.conn.row_factory = sqlite3.Row

    def _migrate_additive_columns(self) -> None:
        # Pre-S2 stores lack the evidence-grade columns; additive only.
        for column in ("evidence_grade", "grade_basis"):
            try:
                self.conn.execute(
                    f"ALTER TABLE evidence_observation ADD COLUMN {column} TEXT"
                )
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "SourceStore":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _create_extra_tables(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS commit_rejection (
              rejection_id TEXT PRIMARY KEY,
              created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              idempotency_key TEXT,
              target_type TEXT NOT NULL,
              target_json TEXT NOT NULL,
              reasons_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS board_cell_update_key (
              idempotency_key TEXT PRIMARY KEY,
              board_run_id TEXT NOT NULL,
              row_id TEXT NOT NULL,
              column_id TEXT NOT NULL,
              update_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS evidence_observation_key (
              idempotency_key TEXT PRIMARY KEY,
              observation_id TEXT NOT NULL,
              observation_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_source_document_url_content
              ON source_document(url_hash, content_hash);
            CREATE INDEX IF NOT EXISTS idx_source_chunk_source
              ON source_chunk(source_id, ordinal);
            """
        )

    def upsert_document(
        self,
        *,
        canonical_url: str,
        clean_text: str,
        fetched_url: str | None = None,
        raw_bytes: bytes | str | None = None,
        title: str = "",
        source_authority: str = "unknown",
        page_type: str = "generic",
        entity_links: list[str] | None = None,
        opportunity_links: list[str] | None = None,
        discovered_by: list[str] | None = None,
        fetch_status: str = "ok",
        http_status: int | None = None,
        content_type: str = "text/plain",
        fetched_at: str = "replay",
        raw_storage_ref: str = "",
        clean_text_ref: str = "",
        language: str = "en",
        fetch_tool_version: str = "replay-m4",
    ) -> SourceDocument:
        if self.read_only:
            raise PermissionError("source store is read-only")
        canonical = _canonical_url(canonical_url)
        fetched = fetched_url or canonical
        raw = raw_bytes if raw_bytes is not None else clean_text
        content_hash = _hash_text(raw)
        text_hash = _hash_text(clean_text)
        url_hash = _hash_text(canonical)
        existing = self.conn.execute(
            "SELECT * FROM source_document WHERE url_hash=? AND content_hash=? "
            "ORDER BY CAST(source_version AS INTEGER) LIMIT 1",
            (url_hash, content_hash),
        ).fetchone()
        if existing:
            return self.get_document(existing["source_id"])

        previous = self.conn.execute(
            "SELECT source_id, source_version FROM source_document WHERE url_hash=? "
            "ORDER BY CAST(source_version AS INTEGER) DESC LIMIT 1",
            (url_hash,),
        ).fetchone()
        version = int(previous["source_version"]) + 1 if previous else 1
        source_id = make_id("SRC", {"url": canonical, "version": version, "content": content_hash})
        doc = SourceDocument(
            source_id=source_id,
            canonical_url=canonical,
            fetched_url=fetched,
            url_hash=url_hash,
            source_version=version,
            fetched_at=fetched_at,
            fetch_status=fetch_status,
            http_status=http_status,
            content_type=content_type,
            etag=None,
            last_modified=None,
            content_hash=content_hash,
            text_hash=text_hash,
            raw_storage_ref=raw_storage_ref,
            clean_text_ref=clean_text_ref,
            title=title,
            language=language,
            source_authority=source_authority,
            page_type=page_type,
            entity_links=list(entity_links or []),
            opportunity_links=list(opportunity_links or []),
            discovered_by=list(discovered_by or []),
            fetch_tool_version=fetch_tool_version,
            supersedes_source_id=previous["source_id"] if previous else None,
        )
        doc.validate()
        self.conn.execute(
            "INSERT INTO source_document VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                doc.source_id,
                doc.canonical_url,
                doc.fetched_url,
                doc.url_hash,
                str(doc.source_version),
                doc.fetched_at,
                doc.fetch_status,
                doc.http_status,
                doc.content_type,
                doc.etag,
                doc.last_modified,
                doc.content_hash,
                doc.text_hash,
                doc.raw_storage_ref,
                doc.clean_text_ref,
                doc.title,
                doc.language,
                doc.source_authority,
                doc.page_type,
                _json(doc.entity_links),
                _json(doc.opportunity_links),
                _json(doc.discovered_by),
                doc.fetch_tool_version,
                doc.supersedes_source_id,
            ),
        )
        for ordinal, (start, end, chunk_text) in enumerate(_chunks(clean_text)):
            chunk = SourceChunk(
                chunk_id=make_id("CH", {"source_id": source_id, "version": version, "ordinal": ordinal}),
                source_id=source_id,
                source_version=version,
                ordinal=ordinal,
                char_start=start,
                char_end=end,
                text_hash=_hash_text(chunk_text),
                heading_path=[],
                clean_text=chunk_text,
                token_count=(len(chunk_text) + 3) // 4,
            )
            self.insert_chunk(chunk)
        self.conn.commit()
        return doc

    def insert_chunk(self, chunk: SourceChunk) -> None:
        self._ensure_writable()
        chunk.validate()
        self.conn.execute(
            "INSERT OR IGNORE INTO source_chunk VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                chunk.chunk_id,
                chunk.source_id,
                str(chunk.source_version),
                chunk.ordinal,
                chunk.char_start,
                chunk.char_end,
                chunk.text_hash,
                _json(chunk.heading_path),
                chunk.clean_text,
                chunk.token_count,
                chunk.embedding_id,
                _json(chunk.facet_ids),
            ),
        )

    def get_document(self, source_id: str) -> SourceDocument:
        row = self.conn.execute("SELECT * FROM source_document WHERE source_id=?", (source_id,)).fetchone()
        if not row:
            raise KeyError(f"unknown source_id: {source_id}")
        source_version: int | str = row["source_version"]
        if isinstance(source_version, str) and source_version.isdigit():
            source_version = int(source_version)
        return SourceDocument.from_dict(
            {
                "source_id": row["source_id"],
                "canonical_url": row["canonical_url"],
                "fetched_url": row["fetched_url"],
                "url_hash": row["url_hash"],
                "source_version": source_version,
                "fetched_at": row["fetched_at"],
                "fetch_status": row["fetch_status"],
                "http_status": row["http_status"],
                "content_type": row["content_type"] or "",
                "etag": row["etag"],
                "last_modified": row["last_modified"],
                "content_hash": row["content_hash"],
                "text_hash": row["text_hash"],
                "raw_storage_ref": row["raw_storage_ref"] or "",
                "clean_text_ref": row["clean_text_ref"] or "",
                "title": row["title"] or "",
                "language": row["language"] or "",
                "source_authority": row["source_authority"],
                "page_type": row["page_type"],
                "entity_links": _loads(row["entity_links_json"], []),
                "opportunity_links": _loads(row["opportunity_links_json"], []),
                "discovered_by": _loads(row["discovered_by_json"], []),
                "fetch_tool_version": row["fetch_tool_version"] or "",
                "supersedes_source_id": row["supersedes_source_id"],
            }
        )

    def chunk_exists(self, chunk_id: str) -> bool:
        return bool(self.conn.execute("SELECT 1 FROM source_chunk WHERE chunk_id=?", (chunk_id,)).fetchone())

    def source_exists(self, source_id: str) -> bool:
        return bool(self.conn.execute("SELECT 1 FROM source_document WHERE source_id=?", (source_id,)).fetchone())

    def get_chunk(self, chunk_id: str) -> SourceChunk:
        row = self.conn.execute("SELECT * FROM source_chunk WHERE chunk_id=?", (chunk_id,)).fetchone()
        if not row:
            raise KeyError(f"unknown chunk_id: {chunk_id}")
        return SourceChunk.from_dict(
            {
                "chunk_id": row["chunk_id"],
                "source_id": row["source_id"],
                "source_version": row["source_version"],
                "ordinal": row["ordinal"],
                "char_start": row["char_start"],
                "char_end": row["char_end"],
                "text_hash": row["text_hash"],
                "heading_path": _loads(row["heading_path_json"], []),
                "clean_text": row["clean_text"],
                "token_count": row["token_count"],
                "embedding_id": row["embedding_id"],
                "facet_ids": _loads(row["facet_ids_json"], []),
            }
        )

    def source_ref_exists(self, source_id: str | None, chunk_id: str | None, source_version: Any | None) -> bool:
        if not source_id or not chunk_id or source_version in (None, ""):
            return False
        row = self.conn.execute(
            "SELECT 1 FROM source_chunk WHERE source_id=? AND chunk_id=? AND source_version=?",
            (source_id, chunk_id, str(source_version)),
        ).fetchone()
        return bool(row)

    def observation_exists(self, observation_id: str | None) -> bool:
        if not observation_id:
            return False
        return bool(
            self.conn.execute(
                "SELECT 1 FROM evidence_observation WHERE observation_id=?",
                (observation_id,),
            ).fetchone()
        )

    def get_observation(self, observation_id: str) -> EvidenceObservation:
        row = self.conn.execute("SELECT * FROM evidence_observation WHERE observation_id=?", (observation_id,)).fetchone()
        if not row:
            raise KeyError(f"unknown observation_id: {observation_id}")
        return EvidenceObservation.from_dict(
            {
                "observation_id": row["observation_id"],
                "claim_type": row["claim_type"],
                "subject": _loads(row["subject_json"], {}),
                "predicate": row["predicate"],
                "object_value": row["object_value"],
                "source_refs": _loads(row["source_refs_json"], []),
                "excerpt": row["excerpt"],
                "certainty": row["certainty"],
                "reusable_scope": row["reusable_scope"],
                "promotion_status": row["promotion_status"],
                "extractor_version": row["extractor_version"],
                "created_at": row["created_at"],
                "evidence_grade": row["evidence_grade"],
                "grade_basis": row["grade_basis"],
            }
        )

    def all_observations(self) -> list[EvidenceObservation]:
        rows = self.conn.execute("SELECT observation_id FROM evidence_observation ORDER BY observation_id").fetchall()
        return [self.get_observation(row["observation_id"]) for row in rows]

    def all_chunks(self, *, entity_id: str | None = None, page_types: list[str] | None = None) -> list[SourceChunk]:
        params: list[Any] = []
        where = []
        if entity_id:
            where.append("d.entity_links_json LIKE ?")
            params.append(f"%{entity_id}%")
        if page_types:
            where.append("d.page_type IN (" + ",".join("?" for _ in page_types) + ")")
            params.extend(page_types)
        sql = (
            "SELECT c.* FROM source_chunk c JOIN source_document d ON d.source_id=c.source_id"
            + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY d.source_id,c.ordinal"
        )
        return [self.get_chunk(row["chunk_id"]) for row in self.conn.execute(sql, params).fetchall()]

    def insert_observation(self, observation: EvidenceObservation, *, idempotency_key: str | None = None) -> bool:
        self._ensure_writable()
        chunks = {ref.get("chunk_id"): self.get_chunk(ref.get("chunk_id")) for ref in observation.source_refs}
        observation.validate(chunks)
        if idempotency_key and self.observation_key_seen(idempotency_key):
            return False
        before = self.conn.total_changes
        self.conn.execute(
            "INSERT OR IGNORE INTO evidence_observation VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                observation.observation_id,
                observation.claim_type,
                _json(observation.subject),
                observation.predicate,
                observation.object_value,
                _json(observation.source_refs),
                observation.excerpt,
                observation.certainty,
                observation.reusable_scope,
                observation.promotion_status,
                observation.extractor_version,
                observation.created_at,
                observation.evidence_grade,
                observation.grade_basis,
            ),
        )
        inserted = self.conn.total_changes > before
        if inserted and idempotency_key:
            self.record_observation_key(idempotency_key, observation)
        self.conn.commit()
        return inserted

    def observation_key_seen(self, idempotency_key: str) -> bool:
        return bool(
            self.conn.execute(
                "SELECT 1 FROM evidence_observation_key WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
        )

    def record_observation_key(self, idempotency_key: str, observation: EvidenceObservation) -> None:
        self._ensure_writable()
        self.conn.execute(
            "INSERT OR IGNORE INTO evidence_observation_key VALUES (?,?,?)",
            (idempotency_key, observation.observation_id, _json(observation.to_dict())),
        )

    def cell_update_seen(self, idempotency_key: str) -> bool:
        return bool(
            self.conn.execute(
                "SELECT 1 FROM board_cell_update_key WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
        )

    def cell_update_record(self, idempotency_key: str) -> dict | None:
        row = self.conn.execute(
            "SELECT update_json FROM board_cell_update_key WHERE idempotency_key=?",
            (idempotency_key,),
        ).fetchone()
        if not row:
            return None
        return _loads(row["update_json"], {})

    def record_cell_update_key(self, update: dict) -> None:
        self._ensure_writable()
        self.conn.execute(
            "INSERT OR IGNORE INTO board_cell_update_key VALUES (?,?,?,?,?)",
            (
                update["idempotency_key"],
                update["board_run_id"],
                update["row_id"],
                update["column_id"],
                _json(update),
            ),
        )
        self.conn.commit()

    def record_rejection(self, *, idempotency_key: str | None, target_type: str, target: dict, reasons: list[str]) -> None:
        self._ensure_writable()
        rejection_id = make_id("REJ", {"idempotency_key": idempotency_key, "target": target, "reasons": reasons})
        self.conn.execute(
            "INSERT OR IGNORE INTO commit_rejection VALUES (?,CURRENT_TIMESTAMP,?,?,?,?)",
            (rejection_id, idempotency_key, target_type, _json(target), _json(reasons)),
        )
        self.conn.commit()

    def rejection_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM commit_rejection").fetchone()[0])

    def _ensure_writable(self) -> None:
        if self.read_only:
            raise PermissionError("source store is read-only")

#!/usr/bin/env python3
"""Supplier identity integrity primitives.

Company numbers are canonical only after Companies House verification. Source
identifiers are retained with their declared scheme so charity, OSCR, royal
charter and overseas identifiers are not silently treated as ordinary CRNs.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone

CRN_MAX_PLAIN = 20_000_000
COMPANY_NUMBER_RE = re.compile(r"(?:\d{8}|[A-Z]{2}\d{6})")
_LEGAL_WORD_RE = re.compile(
    r"\b(?:the|uk|limited|ltd|plc|llp|cic|company|co)\b", re.I
)
_POSTCODE_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.I)


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def norm_scheme(scheme: str | None) -> str | None:
    value = (scheme or "").strip().upper()
    return value or None


def norm_company_number(value: str | None) -> str | None:
    """Return a plausible Companies House number, never a placeholder.

    This is a cheap intake gate, not proof that the company exists or that the
    number belongs to the named supplier. Promotion still requires CH checks.
    """
    raw = re.sub(r"\s+", "", (value or "").strip().upper())
    if not raw:
        return None
    if raw.isdigit():
        number = int(raw)
        if number == 0 or number > CRN_MAX_PLAIN:
            return None
        raw = str(number).zfill(8)
    return raw if COMPANY_NUMBER_RE.fullmatch(raw) else None


def norm_identifier(scheme: str | None, value: str | None) -> str | None:
    scheme_norm = norm_scheme(scheme)
    raw = (value or "").strip()
    if not scheme_norm or not raw:
        return None
    if scheme_norm == "GB-COH":
        return norm_company_number(raw)
    return re.sub(r"\s+", "", raw).upper()


def norm_postcode(value: str | None) -> str | None:
    match = _POSTCODE_RE.search(value or "")
    return f"{match.group(1)}{match.group(2)}".upper() if match else None


def norm_legal_name(value: str | None) -> str:
    name = re.sub(r"[^a-z0-9]+", " ", (value or "").lower())
    name = _LEGAL_WORD_RE.sub(" ", name)
    return re.sub(r"\s+", " ", name).strip()


def names_compatible(left: str | None, right: str | None) -> bool:
    a, b = norm_legal_name(left), norm_legal_name(right)
    return bool(a and b and a == b)


def profile_matches_supplier(
    profile: dict,
    supplier_name: str,
    source_postcode: str | None = None,
) -> tuple[bool, str]:
    """Require existence plus legal-name agreement, with postcode as corroboration."""
    company_name = profile.get("company_name") or ""
    if not company_name:
        return False, "company_not_found"
    if not names_compatible(supplier_name, company_name):
        return False, "legal_name_mismatch"
    source_pc = norm_postcode(source_postcode)
    profile_pc = norm_postcode((profile.get("registered_office_address") or {}).get("postal_code"))
    if source_pc and profile_pc and source_pc != profile_pc:
        return False, "postcode_mismatch"
    return True, "name_and_postcode" if source_pc and profile_pc else "legal_name"


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Add identifier provenance, repair audit and self-maintaining award counts."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS supplier_identifiers (
          id INTEGER PRIMARY KEY,
          supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
          scheme TEXT NOT NULL,
          identifier TEXT NOT NULL,
          normalized_identifier TEXT,
          source TEXT,
          source_ocid TEXT,
          source_postcode TEXT,
          status TEXT NOT NULL DEFAULT 'observed',
          verification_method TEXT,
          verification_detail TEXT,
          observed_at TEXT NOT NULL,
          verified_at TEXT,
          UNIQUE(supplier_id, scheme, identifier, source, source_ocid)
        );
        CREATE INDEX IF NOT EXISTS idx_supplier_identifiers_status
          ON supplier_identifiers(status, scheme);
        CREATE INDEX IF NOT EXISTS idx_supplier_identifiers_normalized
          ON supplier_identifiers(scheme, normalized_identifier);

        CREATE TABLE IF NOT EXISTS supplier_identity_adjudications (
          id INTEGER PRIMARY KEY,
          supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
          source_ocid TEXT,
          candidate_json TEXT NOT NULL,
          receipt_json TEXT NOT NULL,
          evidence_hash TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','resolved','dismissed')),
          created_at TEXT NOT NULL,
          UNIQUE(supplier_id, evidence_hash)
        );
        CREATE INDEX IF NOT EXISTS idx_supplier_identity_adjudications_status
          ON supplier_identity_adjudications(status, created_at);

        -- Candidate evidence is an intake receipt.  Human adjudication may change
        -- its status, but must never rewrite the evidence that was presented.
        CREATE TRIGGER IF NOT EXISTS supplier_identity_adjudications_immutable
        BEFORE UPDATE OF candidate_json, receipt_json, evidence_hash
        ON supplier_identity_adjudications
        BEGIN
          SELECT RAISE(ABORT, 'identity adjudication evidence is immutable');
        END;

        CREATE TABLE IF NOT EXISTS supplier_identity_repairs (
          id INTEGER PRIMARY KEY,
          supplier_id INTEGER,
          legal_name TEXT NOT NULL,
          old_crn TEXT,
          new_crn TEXT,
          action TEXT NOT NULL,
          reason TEXT NOT NULL,
          evidence_json TEXT,
          applied_at TEXT NOT NULL
        );

        CREATE TRIGGER IF NOT EXISTS supplier_awards_count_insert
        AFTER INSERT ON supplier_awards
        BEGIN
          UPDATE suppliers
             SET awards_count = COALESCE(awards_count, 0) + 1
           WHERE id = NEW.supplier_id;
        END;

        CREATE TRIGGER IF NOT EXISTS supplier_awards_count_delete
        AFTER DELETE ON supplier_awards
        BEGIN
          UPDATE suppliers
             SET awards_count = MAX(COALESCE(awards_count, 0) - 1, 0)
           WHERE id = OLD.supplier_id;
        END;

        CREATE TRIGGER IF NOT EXISTS supplier_awards_count_move
        AFTER UPDATE OF supplier_id ON supplier_awards
        WHEN OLD.supplier_id != NEW.supplier_id
        BEGIN
          UPDATE suppliers
             SET awards_count = MAX(COALESCE(awards_count, 0) - 1, 0)
           WHERE id = OLD.supplier_id;
          UPDATE suppliers
             SET awards_count = COALESCE(awards_count, 0) + 1
           WHERE id = NEW.supplier_id;
        END;
        """
    )


def rebuild_awards_counts(conn: sqlite3.Connection) -> int:
    mismatches = conn.execute(
        """
        SELECT COUNT(*)
          FROM suppliers s
         WHERE COALESCE(s.awards_count, 0) !=
               (SELECT COUNT(*) FROM supplier_awards a WHERE a.supplier_id=s.id)
        """
    ).fetchone()[0]
    conn.execute(
        """
        UPDATE suppliers
           SET awards_count =
               (SELECT COUNT(*) FROM supplier_awards a WHERE a.supplier_id=suppliers.id)
        """
    )
    return int(mismatches)


def record_identifier(
    conn: sqlite3.Connection,
    *,
    supplier_id: int,
    scheme: str,
    identifier: str,
    source: str | None,
    source_ocid: str | None,
    source_postcode: str | None = None,
    status: str = "observed",
    verification_method: str | None = None,
    verification_detail: dict | str | None = None,
) -> int:
    scheme_norm = norm_scheme(scheme)
    if not scheme_norm or not (identifier or "").strip():
        raise ValueError("scheme and identifier are required")
    normalized = norm_identifier(scheme_norm, identifier)
    if scheme_norm == "GB-COH" and not normalized:
        status = "rejected_invalid"
    detail = (
        json.dumps(verification_detail, sort_keys=True)
        if isinstance(verification_detail, dict)
        else verification_detail
    )
    conn.execute(
        """
        INSERT INTO supplier_identifiers
          (supplier_id, scheme, identifier, normalized_identifier, source,
           source_ocid, source_postcode, status, verification_method,
           verification_detail, observed_at, verified_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(supplier_id, scheme, identifier, source, source_ocid) DO UPDATE SET
          source_postcode=COALESCE(excluded.source_postcode, source_postcode),
          status=CASE
            WHEN supplier_identifiers.status='verified' THEN 'verified'
            ELSE excluded.status
          END,
          verification_method=COALESCE(
            supplier_identifiers.verification_method, excluded.verification_method
          ),
          verification_detail=COALESCE(
            supplier_identifiers.verification_detail, excluded.verification_detail
          ),
          verified_at=COALESCE(supplier_identifiers.verified_at, excluded.verified_at)
        """,
        (
            supplier_id,
            scheme_norm,
            (identifier or "").strip(),
            normalized,
            source,
            source_ocid,
            norm_postcode(source_postcode),
            status,
            verification_method,
            detail,
            utcnow(),
            utcnow() if status == "verified" else None,
        ),
    )
    return conn.execute(
        """
        SELECT id FROM supplier_identifiers
         WHERE supplier_id=? AND scheme=? AND identifier=?
           AND source IS ? AND source_ocid IS ?
        """,
        (supplier_id, scheme_norm, (identifier or "").strip(), source, source_ocid),
    ).fetchone()[0]

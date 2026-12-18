#!/usr/bin/env python3
"""Canonical buyer identity, while preserving every source observation.

FTS and Contracts Finder both publish useful buyer-party data, but neither their
party IDs nor their formal identifiers are complete canonical keys.  This module
stores the source facts first, then makes only high-confidence deterministic
links.  Ambiguous observations remain unresolved for later review/LLM adjudication.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from urllib.parse import urlparse


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def normalize_name(value: str | None) -> str:
    value = (value or "").casefold().replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    value = re.sub(r"^the\s+", "", value)
    return re.sub(r"\s+", " ", value).strip()


def normalize_postcode(value: str | None) -> str | None:
    cleaned = re.sub(r"[^A-Z0-9]", "", (value or "").upper())
    return cleaned or None


def _domain(value: str | None) -> str | None:
    value = (value or "").strip().lower()
    if not value:
        return None
    if "@" in value and "://" not in value:
        host = value.rsplit("@", 1)[-1]
    else:
        parsed = urlparse(value if "://" in value else f"https://{value}")
        host = parsed.hostname or ""
    host = host.removeprefix("www.")
    return host or None


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Additive migration; safe against the original exact-name buyers table."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS buyers ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " name TEXT NOT NULL UNIQUE,"
        " name_norm TEXT,"
        " first_seen TEXT, last_seen TEXT,"
        " awards_count INTEGER DEFAULT 0)"
    )
    buyer_cols = {r[1] for r in conn.execute("PRAGMA table_info(buyers)")}
    for col, decl in (
        ("website_domain", "TEXT"),
        ("organisation_type", "TEXT"),
        ("canonical_buyer_id", "INTEGER REFERENCES buyers(id)"),
        ("resolution_status", "TEXT NOT NULL DEFAULT 'canonical'"),
        ("review_confidence", "REAL"),
    ):
        if col not in buyer_cols:
            conn.execute(f"ALTER TABLE buyers ADD COLUMN {col} {decl}")

    conn.execute(
        "CREATE TABLE IF NOT EXISTS buyer_observations ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " buyer_id INTEGER REFERENCES buyers(id),"
        " source TEXT NOT NULL,"
        " ocid TEXT NOT NULL,"
        " stage TEXT,"
        " source_party_id TEXT,"
        " observed_name TEXT,"
        " legal_name TEXT,"
        " name_norm TEXT,"
        " formal_scheme TEXT,"
        " formal_id TEXT,"
        " street_address TEXT,"
        " locality TEXT,"
        " region TEXT,"
        " postcode TEXT,"
        " country_name TEXT,"
        " contact_name TEXT,"
        " contact_email TEXT,"
        " contact_telephone TEXT,"
        " website_url TEXT,"
        " buyer_profile_url TEXT,"
        " domain TEXT,"
        " organisation_type TEXT,"
        " function_classification TEXT,"
        " raw_json TEXT,"
        " resolution_method TEXT,"
        " resolution_confidence REAL,"
        " first_seen TEXT NOT NULL,"
        " last_seen TEXT NOT NULL,"
        " UNIQUE(source, ocid, source_party_id))"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_buyer_obs_formal "
        "ON buyer_observations(formal_scheme, formal_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_buyer_obs_source_party "
        "ON buyer_observations(source, source_party_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_buyer_obs_name "
        "ON buyer_observations(name_norm)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_buyers_name_norm ON buyers(name_norm)"
    )

    for table in ("supplier_awards", "open_notices"):
        tables = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not tables:
            continue
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if "buyer_id" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN buyer_id INTEGER REFERENCES buyers(id)")
        if table == "open_notices" and "source" not in cols:
            conn.execute("ALTER TABLE open_notices ADD COLUMN source TEXT")
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='supplier_awards'"
    ).fetchone():
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_awards_buyer_source "
            "ON supplier_awards(buyer,source)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_awards_buyer_id ON supplier_awards(buyer_id)"
        )
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='open_notices'"
    ).fetchone():
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_open_buyer_id ON open_notices(buyer_id)"
        )
    conn.commit()


def extract_buyer(rel: dict, source: str, stage: str) -> dict | None:
    parties = rel.get("parties") or []
    buyer_ref = rel.get("buyer") or {}
    party = next(
        (p for p in parties if "buyer" in (p.get("roles") or [])), None
    )
    if party is None and buyer_ref.get("id"):
        party = next((p for p in parties if p.get("id") == buyer_ref["id"]), None)
    if party is None:
        name = buyer_ref.get("name")
        if not name:
            return None
        party = {"id": buyer_ref.get("id"), "name": name}

    identifier = party.get("identifier") or {}
    address = party.get("address") or {}
    contact = party.get("contactPoint") or {}
    details = party.get("details") or {}
    classifications = details.get("classifications") or []
    org_type = next(
        (
            c.get("id")
            for c in classifications
            if c.get("scheme") in ("TED_CA_TYPE", "TED_CE_ACTIVITY") and c.get("id")
        ),
        None,
    )
    function = next(
        (c.get("id") for c in classifications if c.get("scheme") == "COFOG"),
        None,
    )
    website = details.get("url")
    email = contact.get("email")
    return {
        "source": source,
        "ocid": rel.get("ocid") or "",
        "stage": stage,
        "source_party_id": party.get("id") or buyer_ref.get("id"),
        "observed_name": party.get("name") or identifier.get("legalName") or buyer_ref.get("name"),
        "legal_name": identifier.get("legalName"),
        "formal_scheme": identifier.get("scheme"),
        "formal_id": identifier.get("id"),
        "street_address": address.get("streetAddress"),
        "locality": address.get("locality"),
        "region": address.get("region"),
        "postcode": address.get("postalCode"),
        "country_name": address.get("countryName"),
        "contact_name": contact.get("name"),
        "contact_email": email,
        "contact_telephone": contact.get("telephone"),
        "website_url": website,
        "buyer_profile_url": details.get("buyerProfile"),
        "domain": _domain(website) or _domain(email),
        "organisation_type": org_type,
        "function_classification": function,
        "raw_json": party,
    }


def _candidate_buyer(
    conn: sqlite3.Connection, observation: dict
) -> tuple[int | None, str | None, float | None]:
    scheme = observation.get("formal_scheme")
    formal_id = observation.get("formal_id")
    if scheme and formal_id:
        rows = conn.execute(
            "SELECT DISTINCT buyer_id FROM buyer_observations "
            "WHERE formal_scheme=? AND formal_id=? AND buyer_id IS NOT NULL",
            (scheme, formal_id),
        ).fetchall()
        if len(rows) == 1:
            return rows[0][0], "formal_identifier", 1.0

    source_party_id = observation.get("source_party_id")
    if source_party_id:
        rows = conn.execute(
            "SELECT DISTINCT buyer_id FROM buyer_observations "
            "WHERE source=? AND source_party_id=? AND buyer_id IS NOT NULL",
            (observation["source"], source_party_id),
        ).fetchall()
        if len(rows) == 1:
            return rows[0][0], "source_party_id", 0.99

    norm = normalize_name(observation.get("legal_name") or observation.get("observed_name"))
    if not norm:
        return None, None, None
    rows = conn.execute(
        "SELECT DISTINCT COALESCE(canonical_buyer_id,id) FROM buyers WHERE name_norm=?",
        (norm,),
    ).fetchall()
    if len(rows) == 1:
        return rows[0][0], "exact_normalized_name", 0.94

    # Existing exact-name rows can be fragmented. Only choose among them when one
    # has corroborating domain or postcode evidence in its resolved observations.
    if len(rows) > 1:
        domain = observation.get("domain")
        postcode = normalize_postcode(observation.get("postcode"))
        corroborated = conn.execute(
            "SELECT DISTINCT buyer_id FROM buyer_observations "
            "WHERE buyer_id IN (%s) AND (domain=? OR REPLACE(UPPER(postcode),' ','')=?)"
            % ",".join("?" * len(rows)),
            tuple(r[0] for r in rows) + (domain, postcode),
        ).fetchall()
        if len(corroborated) == 1:
            return corroborated[0][0], "name_plus_domain_or_postcode", 0.97
        return None, None, None
    return None, None, None


def record_observation(conn: sqlite3.Connection, observation: dict) -> tuple[int | None, int]:
    """Store an observation and resolve it only when deterministic evidence is strong."""
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='buyer_observations'"
    ).fetchone():
        ensure_schema(conn)
    observation = dict(observation)
    # SQLite UNIQUE constraints treat NULLs as distinct. Empty is the deliberate
    # source-scoped sentinel so replaying a name-only legacy observation is idempotent.
    observation["source_party_id"] = observation.get("source_party_id") or ""
    observation["name_norm"] = normalize_name(
        observation.get("legal_name") or observation.get("observed_name")
    )
    observation["postcode"] = normalize_postcode(observation.get("postcode"))
    buyer_id, method, confidence = _candidate_buyer(conn, observation)
    if buyer_id is None and observation["name_norm"]:
        display = observation.get("legal_name") or observation.get("observed_name")
        try:
            buyer_id = conn.execute(
                "INSERT INTO buyers "
                "(name, name_norm, first_seen, last_seen, website_domain, organisation_type, "
                "resolution_status, review_confidence) VALUES (?,?,?,?,?,?,?,?)",
                (
                    display,
                    observation["name_norm"],
                    _now(),
                    _now(),
                    observation.get("domain"),
                    observation.get("organisation_type"),
                    "canonical",
                    0.94,
                ),
            ).lastrowid
            method, confidence = "new_exact_name", 0.94
        except sqlite3.IntegrityError:
            row = conn.execute("SELECT id FROM buyers WHERE name=?", (display,)).fetchone()
            buyer_id = row[0] if row else None
            method, confidence = ("existing_exact_name", 0.94) if row else (None, None)

    now = _now()
    raw = observation.get("raw_json")
    values = (
        buyer_id,
        observation["source"],
        observation["ocid"],
        observation.get("stage"),
        observation.get("source_party_id"),
        observation.get("observed_name"),
        observation.get("legal_name"),
        observation["name_norm"],
        observation.get("formal_scheme"),
        observation.get("formal_id"),
        observation.get("street_address"),
        observation.get("locality"),
        observation.get("region"),
        observation.get("postcode"),
        observation.get("country_name"),
        observation.get("contact_name"),
        observation.get("contact_email"),
        observation.get("contact_telephone"),
        observation.get("website_url"),
        observation.get("buyer_profile_url"),
        observation.get("domain"),
        observation.get("organisation_type"),
        observation.get("function_classification"),
        json.dumps(raw, ensure_ascii=False) if isinstance(raw, (dict, list)) else raw,
        method,
        confidence,
        now,
        now,
    )
    conn.execute(
        "INSERT INTO buyer_observations "
        "(buyer_id,source,ocid,stage,source_party_id,observed_name,legal_name,name_norm,"
        "formal_scheme,formal_id,street_address,locality,region,postcode,country_name,"
        "contact_name,contact_email,contact_telephone,website_url,buyer_profile_url,domain,"
        "organisation_type,function_classification,raw_json,resolution_method,"
        "resolution_confidence,first_seen,last_seen) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(source,ocid,source_party_id) DO UPDATE SET "
        "buyer_id=COALESCE(buyer_observations.buyer_id,excluded.buyer_id),"
        "stage=COALESCE(excluded.stage,buyer_observations.stage),"
        "observed_name=COALESCE(excluded.observed_name,buyer_observations.observed_name),"
        "legal_name=COALESCE(excluded.legal_name,buyer_observations.legal_name),"
        "formal_scheme=COALESCE(excluded.formal_scheme,buyer_observations.formal_scheme),"
        "formal_id=COALESCE(excluded.formal_id,buyer_observations.formal_id),"
        "street_address=COALESCE(excluded.street_address,buyer_observations.street_address),"
        "locality=COALESCE(excluded.locality,buyer_observations.locality),"
        "region=COALESCE(excluded.region,buyer_observations.region),"
        "postcode=COALESCE(excluded.postcode,buyer_observations.postcode),"
        "contact_email=COALESCE(excluded.contact_email,buyer_observations.contact_email),"
        "website_url=COALESCE(excluded.website_url,buyer_observations.website_url),"
        "domain=COALESCE(excluded.domain,buyer_observations.domain),"
        "raw_json=COALESCE(excluded.raw_json,buyer_observations.raw_json),"
        "resolution_method=COALESCE(buyer_observations.resolution_method,excluded.resolution_method),"
        "resolution_confidence=COALESCE(buyer_observations.resolution_confidence,excluded.resolution_confidence),"
        "last_seen=excluded.last_seen",
        values,
    )
    obs_id = conn.execute(
        "SELECT id FROM buyer_observations WHERE source=? AND ocid=? AND source_party_id IS ?",
        (observation["source"], observation["ocid"], observation.get("source_party_id")),
    ).fetchone()[0]
    return buyer_id, obs_id


def buyer_id_for_name(conn: sqlite3.Connection, name: str) -> int | None:
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='buyers'"
    ).fetchone():
        return None
    cols = {r[1] for r in conn.execute("PRAGMA table_info(buyers)")}
    if "canonical_buyer_id" not in cols:
        rows = conn.execute("SELECT id FROM buyers WHERE name_norm=?", (normalize_name(name),)).fetchall()
        return rows[0][0] if len(rows) == 1 else None
    norm = normalize_name(name)
    rows = conn.execute(
        "SELECT DISTINCT COALESCE(canonical_buyer_id,id) FROM buyers WHERE name_norm=?",
        (norm,),
    ).fetchall()
    return rows[0][0] if len(rows) == 1 else None


def buyer_condition(
    conn: sqlite3.Connection, table_alias: str, buyer_name: str
) -> tuple[str, list]:
    """Canonical-ID predicate with a name fallback for not-yet-migrated rows."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(supplier_awards)")}
    buyer_id = buyer_id_for_name(conn, buyer_name) if "buyer_id" in cols else None
    if buyer_id is None:
        return f"{table_alias}.buyer=?", [buyer_name]
    return (
        f"({table_alias}.buyer_id=? OR "
        f"({table_alias}.buyer_id IS NULL AND {table_alias}.buyer=?))",
        [buyer_id, buyer_name],
    )


def consolidate_exact_name_aliases(conn: sqlite3.Connection) -> dict:
    """Collapse only exact normalized-name duplicates, retaining alias rows.

    A group is not auto-merged when it contains conflicting formal identifiers
    from the same scheme.  This deliberately leaves harder aliases to review.
    """
    ensure_schema(conn)
    for buyer_id, name in conn.execute("SELECT id,name FROM buyers").fetchall():
        conn.execute(
            "UPDATE buyers SET name_norm=? WHERE id=?", (normalize_name(name), buyer_id)
        )
    groups = conn.execute(
        "SELECT name_norm FROM buyers WHERE name_norm!='' AND canonical_buyer_id IS NULL "
        "GROUP BY name_norm HAVING COUNT(*)>1"
    ).fetchall()
    merged = blocked = 0
    for (norm,) in groups:
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM buyers WHERE name_norm=? AND canonical_buyer_id IS NULL "
                "ORDER BY awards_count DESC,id",
                (norm,),
            )
        ]
        marks = ",".join("?" * len(ids))
        identifiers = conn.execute(
            f"SELECT buyer_id,formal_scheme,formal_id FROM buyer_observations "
            f"WHERE buyer_id IN ({marks}) AND formal_scheme IS NOT NULL AND formal_id IS NOT NULL",
            ids,
        ).fetchall()
        # Multiple IDs attached to ONE candidate are publisher noise within that
        # observation history, not evidence that the empty alias rows are different
        # organizations. Block only where conflicting IDs span candidate buyer rows.
        by_scheme: dict[str, dict[str, set[int]]] = {}
        for buyer_id, scheme, formal_id in identifiers:
            by_scheme.setdefault(scheme, {}).setdefault(formal_id.casefold(), set()).add(buyer_id)
        conflicting_candidates = any(
            len({buyer_id for holders in values.values() for buyer_id in holders}) > 1
            and len(values) > 1
            for values in by_scheme.values()
        )
        if conflicting_candidates:
            blocked += 1
            continue
        master, aliases = ids[0], ids[1:]
        if not aliases:
            continue
        alias_marks = ",".join("?" * len(aliases))
        conn.execute(
            f"UPDATE buyers SET canonical_buyer_id=?, resolution_status='alias' "
            f"WHERE id IN ({alias_marks})",
            (master, *aliases),
        )
        conn.execute(
            f"UPDATE buyer_observations SET buyer_id=?, resolution_method='exact_name_alias', "
            f"resolution_confidence=0.94 WHERE buyer_id IN ({alias_marks})",
            (master, *aliases),
        )
        for table in ("supplier_awards", "open_notices"):
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                conn.execute(
                    f"UPDATE {table} SET buyer_id=? WHERE buyer_id IN ({alias_marks})",
                    (master, *aliases),
                )
        merged += len(aliases)
    conn.commit()
    return {"alias_rows_linked": merged, "groups_blocked_by_identifier_conflict": blocked}


def merge_buyer_ids(
    conn: sqlite3.Connection,
    buyer_ids: list[int],
    *,
    method: str,
    confidence: float,
    preferred_id: int | None = None,
) -> int:
    """Reversibly alias buyer rows and repoint graph facts to one canonical ID."""
    ensure_schema(conn)
    ids = sorted(set(int(value) for value in buyer_ids))
    if len(ids) < 2:
        return ids[0]
    marks = ",".join("?" * len(ids))
    existing = conn.execute(
        f"SELECT id,awards_count FROM buyers WHERE id IN ({marks})", ids
    ).fetchall()
    if len(existing) != len(ids):
        raise ValueError("buyer merge contains an unknown buyer_id")
    if preferred_id in ids:
        master = preferred_id
    else:
        master = sorted(existing, key=lambda row: (-(row[1] or 0), row[0]))[0][0]
    aliases = [value for value in ids if value != master]
    alias_marks = ",".join("?" * len(aliases))
    conn.execute(
        f"UPDATE buyers SET canonical_buyer_id=?,resolution_status='alias',"
        f"review_confidence=? WHERE id IN ({alias_marks})",
        (master, confidence, *aliases),
    )
    conn.execute(
        f"UPDATE buyer_observations SET buyer_id=?,resolution_method=?,"
        f"resolution_confidence=? WHERE buyer_id IN ({alias_marks})",
        (master, method, confidence, *aliases),
    )
    for table in ("supplier_awards", "open_notices"):
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone():
            conn.execute(
                f"UPDATE {table} SET buyer_id=? WHERE buyer_id IN ({alias_marks})",
                (master, *aliases),
            )
    conn.commit()
    return master

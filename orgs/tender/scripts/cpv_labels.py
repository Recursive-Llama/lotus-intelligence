#!/usr/bin/env python3
"""CPV code -> English label, harvested from OCDS classification.description at ingest.

OCDS classification objects carry {"scheme":"CPV","id":"90910000","description":"Cleaning services"}.
We keep the codes' labels (first non-empty wins) in a small lookup that FILLS FORWARD from the live
feed — no external ~9k-row CPV table to source, no portal. Coverage grows as new notices/awards land.

Used by opportunity_scope (Phase 2): the label is the authoritative "what is it" anchor and gives the
JIT CPV<->title review real English to reason over instead of a bare numeric code.

Design: orgs/tender/ops/cpv-canon-requirements-redesign.md  (Phase 2, component A).
"""
from __future__ import annotations

from datetime import datetime, timezone


def ensure_schema(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cpv_labels ("
        " code TEXT PRIMARY KEY, label TEXT, first_seen TEXT)"
    )


def _classifications(tender: dict | None):
    """Every CPV classification object on an OCDS tender: main + item + additional."""
    t = tender or {}
    main = t.get("classification")
    if main:
        yield main
    for item in (t.get("items") or []):
        if item.get("classification"):
            yield item["classification"]
        for c in (item.get("additionalClassifications") or []):
            if c:
                yield c


def extract(tender: dict | None) -> dict[str, str]:
    """{cpv_code: label} for every classification on the tender object that carries a description."""
    out: dict[str, str] = {}
    for c in _classifications(tender):
        cid = (c or {}).get("id")
        label = (c or {}).get("description")
        if cid and label and str(cid) not in out:
            out[str(cid)] = str(label).strip()
    return out


def record(conn, labels: dict[str, str]) -> int:
    """Persist first-seen labels; backfill a previously-null label if we later see one. No-op on empty."""
    if not labels:
        return 0
    ensure_schema(conn)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    n = 0
    for code, label in labels.items():
        if not label:
            continue
        conn.execute(
            "INSERT INTO cpv_labels (code,label,first_seen) VALUES (?,?,?) "
            "ON CONFLICT(code) DO UPDATE SET "
            "label=COALESCE(NULLIF(cpv_labels.label,''),excluded.label)",
            (str(code), str(label), now),
        )
        n += 1
    return n


def labels_for(conn, codes) -> dict[str, str]:
    """Labels for a list of CPV codes (missing codes simply absent). Read-only, never raises."""
    codes = [str(c) for c in (codes or []) if c]
    if not codes:
        return {}
    try:
        ensure_schema(conn)
        placeholders = ",".join("?" * len(codes))
        rows = conn.execute(
            f"SELECT code,label FROM cpv_labels WHERE code IN ({placeholders})", codes
        ).fetchall()
        return {row[0]: row[1] for row in rows if row[1]}
    except Exception:
        return {}


def coverage(conn) -> dict:
    """Small stat surface for ops: how many codes we've harvested labels for."""
    try:
        ensure_schema(conn)
        n = conn.execute(
            "SELECT COUNT(*) FROM cpv_labels WHERE label IS NOT NULL AND label!=''"
        ).fetchone()[0]
        return {"labelled_codes": n}
    except Exception:
        return {"labelled_codes": 0}

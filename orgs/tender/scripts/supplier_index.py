#!/usr/bin/env python3
"""Supplier index builder — spec: orgs/tender/ops/supplier-index-spec.md.

Ingests award releases (JSONL) into tender.db. CRN is the spine. Resolution
ladder per spec: notice_id (free) > postcode_match > town_match > name_only
(pending) > unresolved. Every CH lookup is logged in resolution_log so strategy
ordering can be tuned from measured hit rates — search is the bottleneck.

Usage:
  supplier_index.py ingest --awards <awards.jsonl>          # parse + free anchors
  supplier_index.py resolve --limit 200                     # CH ladder on unresolved
  supplier_index.py stats                                   # index + hit-rate report
"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
KERNEL = _HERE.parents[3] / "kernel"
ORG_ROOT = _HERE.parents[1]
sys.path.insert(0, str(KERNEL))

import argparse
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

sys.path.insert(0, str(_HERE.parent))       # sibling scripts (ingest_ocds) importable either way
from ingest_ocds import norm_crn  # shared CRN guard (format + magnitude) — one gate, all paths
from supplier_integrity import (
    ensure_schema as ensure_supplier_integrity_schema,
    names_compatible,
    profile_matches_supplier,
    record_identifier,
)

DB_PATH = ORG_ROOT / "data" / "tender.db"

UK_POSTCODE_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.I)
LEGAL_SUFFIX_RE = re.compile(r"\b(ltd|limited|plc|llp|llc|cic|uk)\.?\b", re.I)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def norm_name(name: str) -> str:
    n = LEGAL_SUFFIX_RE.sub(" ", (name or "").lower())
    n = re.sub(r"[^a-z0-9]+", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def norm_postcode(s: str | None) -> str | None:
    m = UK_POSTCODE_RE.search(s or "")
    return f"{m.group(1)}{m.group(2)}".upper() if m else None


def conn_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS suppliers (
      id INTEGER PRIMARY KEY,
      crn TEXT,
      legal_name TEXT NOT NULL,
      name_norm TEXT NOT NULL,
      anchor_rung TEXT NOT NULL DEFAULT 'unresolved',
      postcode TEXT, town TEXT,
      scale TEXT, vcse INTEGER, scheme TEXT,
      contact_email TEXT, contact_phone TEXT, contact_provenance TEXT,
      first_seen TEXT, last_seen TEXT,
      awards_count INTEGER DEFAULT 0,
      UNIQUE(name_norm, postcode)
    );
    CREATE INDEX IF NOT EXISTS idx_suppliers_crn ON suppliers(crn);
    CREATE TABLE IF NOT EXISTS supplier_awards (
      id INTEGER PRIMARY KEY,
      supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
      ocid TEXT, source TEXT, buyer TEXT, title TEXT,
      value REAL, currency TEXT,
      award_date TEXT, contract_start TEXT, contract_end TEXT,
      cpvs_json TEXT,
      UNIQUE(supplier_id, ocid)
    );
    CREATE TABLE IF NOT EXISTS resolution_log (
      id INTEGER PRIMARY KEY,
      name TEXT, strategy TEXT, outcome TEXT,
      n_candidates INTEGER, detail TEXT, ts TEXT
    );
    """)
    ensure_supplier_integrity_schema(conn)
    conn.commit()
    return conn


def cpvs_of(rel: dict[str, Any]) -> list[str]:
    out: set[str] = set()
    t = rel.get("tender") or {}
    for c in [t.get("classification")] + \
             [i.get("classification") for i in t.get("items") or []] + \
             [l.get("classification") for l in t.get("lots") or []]:
        if c and c.get("id"):
            out.add(str(c["id"]))
    return sorted(out)


def ingest(awards_path: Path) -> None:
    conn = conn_db()
    seen_rows = 0
    skipped_nhs = 0
    with awards_path.open() as fh:
        for line in fh:
            rel = json.loads(line)
            parties = {p.get("id"): p for p in rel.get("parties") or []}
            cpvs = json.dumps(cpvs_of(rel))
            buyer = (rel.get("buyer") or {}).get("name")
            title = (rel.get("tender") or {}).get("title")
            for aw in rel.get("awards") or []:
                period = aw.get("contractPeriod") or {}
                for s in aw.get("suppliers") or []:
                    party = parties.get(s.get("id")) or {}
                    name = party.get("name") or s.get("name")
                    if not name:
                        continue
                    ident = party.get("identifier") or {}
                    scheme = ident.get("scheme")
                    if scheme == "GB-NHS":
                        skipped_nhs += 1
                        continue
                    addr = party.get("address") or {}
                    addr_blob = " ".join(str(addr.get(k) or "") for k in
                                         ("streetAddress", "locality", "postalCode", "region"))
                    postcode = norm_postcode(addr_blob)
                    town = (addr.get("locality") or "").strip().lower() or None
                    det = party.get("details") or {}
                    cp = party.get("contactPoint") or {}
                    # guard the GB-COH identifier: reject format-junk AND magnitude-impossible
                    # numbers (a mangled source value must never anchor a supplier) — same
                    # gate the ingest_ocds/ingest_cf paths use, so no path trusts it blindly.
                    candidate_crn = norm_crn(ident.get("id")) if scheme == "GB-COH" else None
                    crn = None  # a source claim is retained below, but not canonical until CH-verified
                    rung = "unresolved"
                    nn = norm_name(name)
                    cur = conn.execute(
                        "SELECT id, crn, anchor_rung FROM suppliers WHERE name_norm=? AND postcode IS ?",
                        (nn, postcode))
                    row = cur.fetchone()
                    if row:
                        sid = row[0]
                        conn.execute("UPDATE suppliers SET last_seen=? WHERE id=?", (now(), sid))
                    else:
                        cur = conn.execute(
                            "INSERT INTO suppliers (crn, legal_name, name_norm, anchor_rung, postcode, town,"
                            " scale, vcse, scheme, contact_email, contact_phone, contact_provenance,"
                            " first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (crn, name, nn, rung, postcode, town,
                             det.get("scale"), 1 if det.get("vcse") else 0, scheme,
                             cp.get("email"), cp.get("telephone"),
                             "award_notice" if cp.get("email") else None,
                             now(), now()))
                        sid = cur.lastrowid
                    if scheme and ident.get("id"):
                        record_identifier(
                            conn,
                            supplier_id=sid,
                            scheme=scheme,
                            identifier=str(ident["id"]),
                            source=rel.get("_source"),
                            source_ocid=rel.get("ocid"),
                            source_postcode=postcode,
                            status=("rejected_invalid"
                                    if scheme == "GB-COH" and not candidate_crn
                                    else "observed"),
                        )
                    conn.execute(
                        "INSERT OR IGNORE INTO supplier_awards (supplier_id, ocid, source, buyer, title,"
                        " value, currency, award_date, contract_start, contract_end, cpvs_json)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (sid, rel.get("ocid"), rel.get("_source"), buyer, title,
                         (aw.get("value") or {}).get("amount"), (aw.get("value") or {}).get("currency"),
                         aw.get("date"), period.get("startDate"), period.get("endDate"), cpvs))
                    seen_rows += 1
    conn.execute("UPDATE suppliers SET awards_count ="
                 " (SELECT COUNT(*) FROM supplier_awards WHERE supplier_id = suppliers.id)")
    conn.commit()
    print(json.dumps({"supplier_award_rows": seen_rows, "skipped_nhs": skipped_nhs,
                      **_counts(conn)}, indent=1))


def _counts(conn) -> dict[str, Any]:
    rungs = dict(conn.execute("SELECT anchor_rung, COUNT(*) FROM suppliers GROUP BY anchor_rung"))
    return {"suppliers": conn.execute("SELECT COUNT(*) FROM suppliers").fetchone()[0],
            "by_rung": rungs,
            "with_email": conn.execute(
                "SELECT COUNT(*) FROM suppliers WHERE contact_email IS NOT NULL").fetchone()[0]}


def resolve_one(ch, legal_name: str, nn: str, postcode: str | None,
                town: str | None) -> tuple[str | None, str | None, str, int, int]:
    """ONE CH name-resolution pass, the shared ladder: postcode_match > town_match >
    single-exact-name (name_only). Pure lookup, no DB writes — callers (resolve() here,
    repair_crn there) decide what to do with the verdict. Returns
    (company_number, rung, outcome, n_items, n_exact); crn is None on no_match."""
    items = ch.search_companies(legal_name, items_per_page=10)
    exact = [i for i in items if norm_name(i.get("title") or "") == nn
             and (i.get("company_status") in (None, "active"))]
    pool = exact or items
    crn = rung = None
    if postcode:
        for i in pool:
            cand_pc = norm_postcode(json.dumps(i.get("address") or {}) + " " + str(i.get("address_snippet") or ""))
            if cand_pc and cand_pc == postcode:
                crn, rung = i.get("company_number"), "postcode_match"
                break
    if not crn and town:
        for i in exact:
            snippet = (str(i.get("address_snippet") or "") + json.dumps(i.get("address") or {})).lower()
            if town in snippet:
                crn, rung = i.get("company_number"), "town_match"
                break
    if not crn and len(exact) == 1:
        crn, rung = exact[0].get("company_number"), "name_only"
    return crn, rung, (rung or "no_match"), len(items), len(exact)


def resolution_candidates(
    conn: sqlite3.Connection, limit: int, supplier_ids: list[int] | None = None,
) -> list[tuple]:
    """Unverified supplier rows eligible for CH resolution.

    `ingest_ocds` historically wrote `ocds_ingest` even when no identifier was
    present. Treat that as unresolved rather than allowing the routing label to
    suppress Companies House resolution permanently.
    """
    target_clause = ""
    params: list[Any] = []
    if supplier_ids:
        target_clause = f" AND id IN ({','.join('?' for _ in supplier_ids)})"
        params.extend(sorted(set(supplier_ids)))
    params.append(limit)
    return conn.execute(
        "SELECT id, legal_name, name_norm, postcode, town FROM suppliers "
        "WHERE crn IS NULL AND (anchor_rung IN ('unresolved','ocds_ingest','crn_nulled_unresolved') "
        "OR anchor_rung IS NULL)" + target_clause +
        " ORDER BY (postcode IS NULL), awards_count DESC, id LIMIT ?", params,
    ).fetchall()


def resolve(limit: int, supplier_ids: list[int] | None = None) -> None:
    """CH ladder on unresolved suppliers. Postcode-bearing names first — the
    measured-better strategy gets the quota (efficiency rule #2)."""
    from ch_client import CHClient
    ch = CHClient()
    conn = conn_db()
    rows = resolution_candidates(conn, limit, supplier_ids)
    outcomes: dict[str, int] = {}
    for sid, legal_name, nn, postcode, town in rows:
        try:
            crn, rung, outcome, n_items, n_exact = resolve_one(ch, legal_name, nn, postcode, town)
        except Exception as exc:
            _log(conn, legal_name, "ch_search", "error", 0, str(exc)[:120])
            continue
        if crn:
            crn = norm_crn(crn)
        if crn:
            profile = ch.company_profile(crn)
            verified, reason = profile_matches_supplier(profile, legal_name, postcode)
            conflicts = conn.execute(
                "SELECT id,legal_name FROM suppliers WHERE crn=? AND id!=?", (crn, sid)
            ).fetchall()
            incompatible = [(other_sid, other_name) for other_sid, other_name in conflicts
                            if not names_compatible(legal_name, other_name)]
            if verified and not incompatible:
                conn.execute(
                    "UPDATE suppliers SET crn=?, anchor_rung=? WHERE id=?",
                    (crn, f"ch_verified_{rung}", sid),
                )
                record_identifier(
                    conn,
                    supplier_id=sid,
                    scheme="GB-COH",
                    identifier=crn,
                    source="ch_search",
                    source_ocid=None,
                    source_postcode=postcode,
                    status="verified",
                    verification_method=reason,
                    verification_detail={"company_name": profile.get("company_name")},
                )
            else:
                outcome = "identity_conflict" if incompatible else reason
                crn = None
        _log(conn, legal_name, "ch_search", outcome, n_items, f"exact={n_exact} pc={postcode or '-'}")
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
        if sum(outcomes.values()) % 50 == 0:
            conn.commit()  # long runs must not lose an hour of throttled lookups to one crash
    conn.commit()
    print(json.dumps({"attempted": len(rows), "outcomes": outcomes, **_counts(conn)}, indent=1))


def _log(conn, name, strategy, outcome, n, detail) -> None:
    conn.execute("INSERT INTO resolution_log (name, strategy, outcome, n_candidates, detail, ts)"
                 " VALUES (?,?,?,?,?,?)", (name, strategy, outcome, n, detail, now()))


def stats() -> None:
    conn = conn_db()
    log = dict(conn.execute("SELECT outcome, COUNT(*) FROM resolution_log GROUP BY outcome"))
    scale = dict(conn.execute("SELECT scale, COUNT(*) FROM suppliers GROUP BY scale"))
    print(json.dumps({**_counts(conn), "resolution_log": log, "by_scale": scale}, indent=1))


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_ing = sub.add_parser("ingest")
    p_ing.add_argument("--awards", required=True)
    p_res = sub.add_parser("resolve")
    p_res.add_argument("--limit", type=int, default=200)
    p_res.add_argument(
        "--supplier-id", type=int, action="append", default=[],
        help="resolve only these supplier IDs (repeatable)",
    )
    sub.add_parser("stats")
    args = ap.parse_args()
    if args.cmd == "ingest":
        ingest(Path(args.awards))
    elif args.cmd == "resolve":
        resolve(args.limit, args.supplier_id or None)
    else:
        stats()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

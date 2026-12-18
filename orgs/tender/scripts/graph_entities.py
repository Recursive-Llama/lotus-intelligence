#!/usr/bin/env python3
"""Tender org — people as first-class graph entities (deterministic pipeline).

Closes the 'attach it to people' gap: we fetch Companies House directors during
enrichment but never persisted/connected them. Here people become entities with
director-of edges to firms, so a person who sits on two firms links them, and
decision-makers accrue over time. This is the connective tissue of the graph.

Deterministic: names from CH (authoritative). Dedup by normalised name + a light
firm-link so two 'John Smith's at different firms aren't merged blindly (we only
merge identical normalised names that share a firm or CRN context conservatively —
v1 keeps them separate per appearance and lets the LLM curator merge later).
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ORG_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ORG_ROOT / "data" / "tender.db"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z]", "", (s or "").lower())


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS people ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " full_name TEXT NOT NULL,"
        " name_norm TEXT NOT NULL,"
        " first_seen TEXT,"
        " UNIQUE(name_norm))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS person_firm ("
        " person_id INTEGER NOT NULL,"
        " supplier_id INTEGER NOT NULL,"
        " role TEXT,"
        " source TEXT,"
        " first_seen TEXT,"
        " UNIQUE(person_id, supplier_id))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pf_supplier ON person_firm(supplier_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pf_person ON person_firm(person_id)")
    # Brief E — additive companion to person_firm. person_firm stays a single
    # canonical edge (UNIQUE(person_id, supplier_id), first writer wins) so a
    # website sighting of a CH-known person is never lost to the CH-first
    # ON CONFLICT DO NOTHING below: it lands here instead, one row per source,
    # so the FAO picker (best_sighting_for_person) can still see it and prefer
    # a better role (e.g. a website "Bid Manager" over a CH "director").
    conn.execute(
        "CREATE TABLE IF NOT EXISTS person_sightings ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " person_id INTEGER NOT NULL,"
        " supplier_id INTEGER NOT NULL,"
        " source TEXT,"
        " role TEXT,"
        " observed_at TEXT,"
        " UNIQUE(person_id, supplier_id, source))"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sightings_person_supplier"
        " ON person_sightings(person_id, supplier_id)"
    )
    conn.commit()


def persist_people(conn: sqlite3.Connection, supplier_id: int,
                   officers: list[dict]) -> int:
    """officers: [{name, role, source}] from CH (or, as of Brief E, a website
    team page — the shape is the same). Upserts person + director-of edge,
    exactly as before: person_firm keeps ON CONFLICT(person_id, supplier_id)
    DO NOTHING, so whichever source calls this first still wins the single
    canonical edge (CH is called first in packs.py, unchanged). What is new
    and purely additive: every call also records a person_sightings row keyed
    by (person_id, supplier_id, source), so a later call from a DIFFERENT
    source is no longer a silent no-op — its role survives, retrievable via
    best_sighting_for_person, even when person_firm.role still shows the
    first source's role."""
    ensure(conn)
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    n = 0
    for o in officers or []:
        name = (o.get("name") or "").strip()
        nn = _norm(name)
        if not nn:
            continue
        role = o.get("role") or "director"
        source = o.get("source") or "companies_house"
        conn.execute(
            "INSERT INTO people (full_name, name_norm, first_seen) VALUES (?,?,?)"
            " ON CONFLICT(name_norm) DO NOTHING", (name, nn, ts))
        pid = conn.execute("SELECT id FROM people WHERE name_norm=?", (nn,)).fetchone()[0]
        conn.execute(
            "INSERT INTO person_firm (person_id, supplier_id, role, source, first_seen)"
            " VALUES (?,?,?,?,?) ON CONFLICT(person_id, supplier_id) DO NOTHING",
            (pid, supplier_id, role, source, ts))
        conn.execute(
            "INSERT INTO person_sightings (person_id, supplier_id, source, role, observed_at)"
            " VALUES (?,?,?,?,?)"
            " ON CONFLICT(person_id, supplier_id, source) DO UPDATE SET"
            "   role=excluded.role, observed_at=excluded.observed_at",
            (pid, supplier_id, source, role, ts))
        n += 1
    conn.commit()
    return n


def role_priority_rank(role: str | None) -> int | None:
    """Index of the first enrich_firm.ROLE_PRIORITY hint found in ``role``
    (substring match, same semantics as enrich_firm.pick_target_person — a
    lower index is a better FAO candidate). None means the role matches no
    priority hint at all, i.e. it is not a 'suitable role' for a send. Reuses
    enrich_firm's tuple rather than re-declaring the ranking (do not change
    the role ranking — Brief E scope)."""
    import enrich_firm  # lazy: same pattern as backfill_people() above
    text = str(role or "").lower()
    for i, hint in enumerate(enrich_firm.ROLE_PRIORITY):
        if hint in text:
            return i
    return None


def best_sighting_for_person(conn: sqlite3.Connection, person_id: int,
                              supplier_id: int) -> dict | None:
    """The FAO picker for one person at one firm: among every sighting
    (Companies House, website, ...), return the one whose role ranks highest
    in enrich_firm.ROLE_PRIORITY — e.g. a website 'Bid Manager' sighting
    outranks a Companies House 'director' sighting recorded for the same
    person. Falls back to person_firm's single edge for a person who predates
    person_sightings (e.g. rows written before this migration exists)."""
    ensure(conn)
    rows = conn.execute(
        "SELECT source, role, observed_at FROM person_sightings"
        " WHERE person_id=? AND supplier_id=?", (person_id, supplier_id)).fetchall()
    if not rows:
        row = conn.execute(
            "SELECT source, role, first_seen FROM person_firm"
            " WHERE person_id=? AND supplier_id=?", (person_id, supplier_id)).fetchone()
        rows = [row] if row else []
    if not rows:
        return None
    def _key(r):
        rank = role_priority_rank(r[1])
        return rank if rank is not None else 10 ** 6
    source, role, observed_at = min(rows, key=_key)
    return {"source": source, "role": role, "observed_at": observed_at}


def best_named_person_for_supplier(conn: sqlite3.Connection, supplier_id: int) -> dict | None:
    """Any known person at this firm (CH officer or website named person),
    ranked by their best sighting's ROLE_PRIORITY — the FAO candidate for a
    role-inbox send when no personal address exists at all. A person with no
    email anywhere is a fully valid, expected return here: storing a named
    person with no address is exactly what makes the FAO line possible."""
    ensure(conn)
    rows = conn.execute(
        "SELECT DISTINCT p.id, p.full_name FROM people p"
        " JOIN person_firm pf ON pf.person_id = p.id"
        " WHERE pf.supplier_id=?", (supplier_id,)).fetchall()
    best = None
    best_rank = None
    for pid, name in rows:
        sighting = best_sighting_for_person(conn, pid, supplier_id)
        role = (sighting or {}).get("role")
        rank = role_priority_rank(role)
        rank_key = rank if rank is not None else 10 ** 6
        if best is None or rank_key < best_rank:
            best = {"person_id": pid, "name": name, "role": role}
            best_rank = rank_key
    return best


def people_linking_firms(conn: sqlite3.Connection) -> list[dict]:
    """People who sit on >1 firm — the cross-firm connective edges (and a dedup/curator hint)."""
    rows = conn.execute(
        "SELECT p.full_name, COUNT(DISTINCT pf.supplier_id) firms FROM people p"
        " JOIN person_firm pf ON pf.person_id=p.id GROUP BY p.id HAVING firms>1"
        " ORDER BY firms DESC LIMIT 50").fetchall()
    return [{"person": r[0], "firms": r[1]} for r in rows]


_CRN_ELIGIBLE_SCHEME = "GB-COH"


def promote_registration(conn: sqlite3.Connection, supplier_id: int, *,
                         scheme: str, identifier: str,
                         source: str = "site_understanding") -> dict:
    """Brief F — the registration promotion `backfill_people` depends on.

    `backfill_people` reads `suppliers.crn` directly; a Companies House number
    that only ever reached `supplier_identifiers` (or an in-memory identity
    dict) never lets CH officer backfill run at all. This is scheme-aware, not
    shape-based: only a `GB-COH` identifier is eligible for the `crn` column.
    `SC\\d{6}` is overloaded — Companies House Scotland AND OSCR charity
    numbers share that shape (Penumbra's own CH number, SC091542, looks
    exactly like an OSCR number) — so classification reads the recorded
    SCHEME the caller asserts, never a regex on the value. A charity scheme
    (GB-CC/GB-OSCR/GB-CCNI/...) is recorded under its own scheme in
    `supplier_identifiers` and never touches `crn`.

    Additive only: an existing non-empty `crn` is never overwritten (this is
    a promotion of new evidence, not a correction — a conflicting CH number
    is a `supplier_identity_repairs` matter, out of this helper's scope).
    Reuses `supplier_integrity.record_identifier` for the identifier row
    rather than re-declaring the upsert logic here. Only the one table this
    helper needs is created here (not the module's full `ensure_schema`,
    whose other triggers reference `supplier_awards` — a table this graph
    entities module has no other reason to require).
    """
    import supplier_integrity as si  # lazy: same pattern as backfill_people() below
    conn.execute(
        "CREATE TABLE IF NOT EXISTS supplier_identifiers ("
        " id INTEGER PRIMARY KEY,"
        " supplier_id INTEGER NOT NULL REFERENCES suppliers(id),"
        " scheme TEXT NOT NULL,"
        " identifier TEXT NOT NULL,"
        " normalized_identifier TEXT,"
        " source TEXT,"
        " source_ocid TEXT,"
        " source_postcode TEXT,"
        " status TEXT NOT NULL DEFAULT 'observed',"
        " verification_method TEXT,"
        " verification_detail TEXT,"
        " observed_at TEXT NOT NULL,"
        " verified_at TEXT,"
        " UNIQUE(supplier_id, scheme, identifier, source, source_ocid))"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_supplier_identifiers_status"
        " ON supplier_identifiers(status, scheme)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_supplier_identifiers_normalized"
        " ON supplier_identifiers(scheme, normalized_identifier)"
    )
    scheme_norm = si.norm_scheme(scheme)
    if not scheme_norm or not (identifier or "").strip():
        raise ValueError("scheme and identifier are required")
    identifier_id = si.record_identifier(
        conn, supplier_id=supplier_id, scheme=scheme_norm, identifier=identifier,
        source=source, source_ocid=None, status="verified",
        verification_method="site_or_identity_discovery",
    )
    promoted_to_crn = False
    if scheme_norm == _CRN_ELIGIBLE_SCHEME:
        row = conn.execute("SELECT crn FROM suppliers WHERE id=?", (supplier_id,)).fetchone()
        if row is not None and not str(row[0] or "").strip():
            conn.execute("UPDATE suppliers SET crn=? WHERE id=?", (identifier, supplier_id))
            promoted_to_crn = True
    conn.commit()
    return {
        "identifier_id": identifier_id, "scheme": scheme_norm,
        "identifier": identifier, "promoted_to_crn": promoted_to_crn,
    }


def backfill_people(conn: sqlite3.Connection, supplier_ids: list[int]) -> dict:
    """Fetch CH officers for the given firms and persist (the as-needed enrichment
    side — run on the field/carded firms, not all 9k)."""
    import enrich_firm
    ensure(conn)
    done = persons = 0
    for sid in supplier_ids:
        row = conn.execute("SELECT crn FROM suppliers WHERE id=?", (sid,)).fetchone()
        if not row or not row[0]:
            continue
        facts = enrich_firm.ch_firm_facts(row[0])
        persons += persist_people(conn, sid, facts.get("officers") or [])
        done += 1
    return {"firms_processed": done, "edges_written": persons}


def main() -> int:
    import argparse, json
    ap = argparse.ArgumentParser()
    ap.add_argument("--linking", action="store_true", help="show people on >1 firm")
    args = ap.parse_args()
    conn = sqlite3.connect(DB_PATH)
    ensure(conn)
    if args.linking:
        print(json.dumps(people_linking_firms(conn), indent=1))
    else:
        np = conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
        ne = conn.execute("SELECT COUNT(*) FROM person_firm").fetchone()[0]
        print(json.dumps({"people": np, "person_firm_edges": ne}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

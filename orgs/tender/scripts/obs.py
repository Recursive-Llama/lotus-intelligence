#!/usr/bin/env python3
"""Tender org — the observations log (entity-graph Layer B).

Append-only, WE-timestamped record of everything we generate or witness: cards
issued, sends, replies/outcomes, committee sightings, contact verifications,
recompete observations. This is the moat — the public data is commoditised and
ingest-biased; this log is the history only we have, and it deepens from day one.

Design rule: NEVER mutate a row. Corrections are new observations. Derived
trajectory/learning reads this; it is never the source of truth's source of truth.

See whats_2_come/tender-entity-graph-design.md.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ORG_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ORG_ROOT / "data" / "tender.db"


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS observations ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " ts_observed TEXT NOT NULL,"      # OUR observation time (not ingest, not source)
        " kind TEXT NOT NULL,"             # card_issued | send | reply | outcome | committee_sighting | contact_verified | recompete_observed | ...
        " entity_refs_json TEXT,"          # {"buyer":..,"firm_crn":..,"opportunity":..}
        " payload_json TEXT,"              # kind-specific detail
        " source TEXT)"                    # what produced this row (script/agent)
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_obs_kind ON observations(kind)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_obs_ts ON observations(ts_observed)")
    conn.commit()


def record(kind: str, entity_refs: dict | None = None, payload: dict | None = None,
           source: str = "", conn: sqlite3.Connection | None = None) -> int:
    """Append one observation. Returns its id. Opens its own connection if none given."""
    own = conn is None
    if own:
        conn = sqlite3.connect(DB_PATH)
    ensure(conn)
    cur = conn.execute(
        "INSERT INTO observations (ts_observed, kind, entity_refs_json, payload_json, source)"
        " VALUES (?,?,?,?,?)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"), kind,
         json.dumps(entity_refs or {}, ensure_ascii=False),
         json.dumps(payload or {}, ensure_ascii=False), source),
    )
    conn.commit()
    rid = cur.lastrowid
    if own:
        conn.close()
    return rid


def record_recompete_outcome(conn, *, buyer: str, incumbent: str | None, incumbent_crn: str | None,
                             winner: str, winner_crn: str | None, cpv: str | None = None,
                             opportunity_key: str | None = None, source: str = "") -> int:
    """The forward DISPLACEMENT signal — the moat. UK OCDS carries no link from a contract to its
    recompete, so a historical 'this buyer churns X%' can't be computed honestly. Instead we OBSERVE
    each recompete as it resolves: a contract we tracked (held by `incumbent`) was re-let and won by
    `winner`. Recorded with OUR timestamp, this accrues into a real displacement dataset over time —
    the explicit version of 'incumbent -> who won'. retained=True iff the incumbent kept it.
    Call site (future): ingest_ocds, when a new award matches a tracked expiring contract."""
    retained = bool(incumbent_crn and winner_crn and incumbent_crn == winner_crn) or (
        bool(incumbent) and incumbent == winner)
    return record(
        "recompete_outcome",
        {"buyer": buyer, "incumbent_crn": incumbent_crn, "winner_crn": winner_crn,
         "opportunity": opportunity_key, "cpv": cpv},
        {"incumbent": incumbent, "winner": winner, "retained": retained},
        source=source or "obs.record_recompete_outcome", conn=conn)


if __name__ == "__main__":  # tiny self-test / inspector
    import sys
    conn = sqlite3.connect(DB_PATH)
    ensure(conn)
    if "--count" in sys.argv:
        for k, n in conn.execute("SELECT kind, COUNT(*) FROM observations GROUP BY kind"):
            print(f"{k}: {n}")
        total = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        print(f"total observations: {total}")
    else:
        rid = record("self_test", {"note": "obs.py smoke"}, {"ok": True}, source="obs.py", conn=conn)
        print(f"recorded observation id={rid}")

#!/usr/bin/env python3
"""Tender org — competitor-angle map: who else is likely bidding, what angle they'll
run (from their win-shape), and how OUR client counters. The 'war-game the bid' layer.

Strength is relative and derived from FACTS, never stored as a label. For each rival
we read their deterministic win-shape (graph_intel.firm_facts) — value band, category
depth, volume, breadth, accreditations-if-enriched — and a flash call turns that into
their LIKELY pitch + our client's edge/exposure vs them. Grounded: every claim ties to
a datum; no generic 'they want green/social/cheap'.

Pipeline part: the facts (free, deterministic, compounding). LLM part: turning the
comparison into the angle narrative. Web-enriching rivals (accreditations etc.) is the
as-needed investigation layer, done only on top rivals when it changes the picture.
"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parent))
sys.path.insert(0, str(_HERE.parents[3] / "kernel"))

import os
os.environ.setdefault("LOTUS_ROOT", str(_HERE.parents[1]))

import json
import sqlite3

import requests

import graph_intel as gi

DB_PATH = _HERE.parents[1] / "data" / "tender.db"
MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")


def _sid(conn, crn, name):
    r = None
    if crn:
        r = conn.execute("SELECT id FROM suppliers WHERE crn=?", (crn,)).fetchone()
    if not r and name:
        r = conn.execute("SELECT id FROM suppliers WHERE legal_name=?", (name,)).fetchone()
    return r[0] if r else None


def competitor_angle(conn, target_id: int, field: list[dict], buyer: str,
                     category: str) -> dict:
    """field: list of {firm, crn, ...} (likely bidders incl. incumbent). Returns the
    war-game: per rival likely-angle + client edge/exposure, grounded in win-shape."""
    target = gi.firm_facts(conn, target_id) if target_id else {}
    rivals = []
    for f in field:
        rid = _sid(conn, f.get("crn"), f.get("firm"))
        if not rid or rid == target_id:
            continue
        rivals.append(gi.firm_facts(conn, rid))
    if not target or not rivals:
        return {"available": False, "note": "need target + at least one rival in graph"}

    prompt = (
        "You are war-gaming a UK public tender for OUR client against the likely field. "
        "Use ONLY these facts (win-shape: value bands, categories, buyer breadth, "
        "volume, accreditations-if-present). Strength is RELATIVE — infer each rival's "
        "likely pitch from THEIR win-shape, and our client's edge/exposure vs THAT. "
        "Anchor every claim to a specific datum. GROUNDING: state each firm's "
        "accreditations exactly as listed in its facts. Where a firm's accreditation "
        "list is empty, treat it as UNKNOWN, not absent — write 'accreditations not yet "
        "verified' and infer that firm's angle from its win-shape (value band, volume, "
        "category). Unknown capability may hide a strength, so avoid assuming weakness "
        "from missing data. STRICT JSON:\n"
        "{\"rivals\": [{\"firm\": str, \"likely_angle\": str (the pitch their win-shape "
        "suggests, e.g. 'price player — wins high-volume low-value'), \"our_edge_vs_them\": "
        "str (grounded, or 'none clear'), \"counter\": str (what our client must do to "
        "beat this rival)}],\n"
        " \"our_client_lead\": str (the single strongest angle for our client given the "
        "whole field),\n"
        " \"exposures\": [str] (where our client is weaker than a rival, honest)}.\n"
        f"OUR CLIENT: {json.dumps(target, default=str)}\n"
        f"RIVALS: {json.dumps(rivals, default=str)}\n"
        f"Buyer: {buyer}  Category: {category}")
    from flash_json import flash_json
    out = flash_json(prompt)
    if out.get("error"):
        return {"available": True, "error": out["error"],
                "target_facts": target, "rival_facts": rivals}
    out["available"] = True
    return out


def render(a: dict) -> str:
    if not a.get("available"):
        return f"(competitor-angle: {a.get('note','n/a')})"
    L = ["─ COMPETITOR WAR-GAME ────────────────────────────────────"]
    if a.get("our_client_lead"):
        L.append(f" YOUR LEAD ANGLE: {a['our_client_lead']}")
    for r in (a.get("rivals") or [])[:5]:
        L.append(f" vs {r.get('firm','?')}: they likely pitch {r.get('likely_angle','?')}")
        L.append(f"      edge: {r.get('our_edge_vs_them','?')}  | counter: {r.get('counter','?')}")
    for e in (a.get("exposures") or [])[:3]:
        L.append(f" EXPOSURE: {e}")
    return "\n".join(L)


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    ap.add_argument("--buyer", default="")
    ap.add_argument("--category", default="")
    ap.add_argument("--rivals", nargs="*", default=[])
    args = ap.parse_args()
    conn = sqlite3.connect(DB_PATH)
    tid = _sid(conn, None, args.target)
    field = [{"firm": r} for r in args.rivals]
    a = competitor_angle(conn, tid, field, args.buyer, args.category)
    print(json.dumps(a, indent=1, ensure_ascii=False))
    print("\n" + render(a))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

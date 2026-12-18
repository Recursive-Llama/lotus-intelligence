#!/usr/bin/env python3
"""Tender org — the directed understanding loop (combine -> gap -> close -> re-combine).

This is the loop, with the rigour borrowed from the broker case-investigation:

  1. SYNTHESISE the assembled facts into judgements + confidence + a provisional
     decision + the single decision-relevant gap (synthesize.py).
  2. If that gap COULD CHANGE the decision and maps to a tool we have, run ONLY
     that tool (directed investigation — not a fixed sweep).
  3. RE-SYNTHESISE with the new finding (confidence updates).
  4. PERSIST, cited: the hypothesis (judgements+confidence), the findings, and the
     terminal decision — as observations (Layer B). If the decisive gap maps to NO
     tool, log a request_tool gap (the systematic 'what are we missing').

Borrowed and kept: decision-orientation, decision-relevant gap gating, evidence
persistence, tool-gap capture. Deliberately NOT borrowed yet: full Hermes multi-
round agent + two-stage terminal protocol (that's the unattended-scale form).
"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parent))
sys.path.insert(0, str(_HERE.parents[3] / "kernel"))

import os
os.environ.setdefault("LOTUS_ROOT", str(_HERE.parents[1]))
os.environ.setdefault("LOTUS_DATA_DIR", str(_HERE.parents[1] / "data"))

import argparse
import json
import sqlite3

import synthesize as syn
import investigate as inv
import obs

DB_PATH = _HERE.parents[1] / "data" / "tender.db"


_LEVEL = {"high": 3, "medium": 2, "med": 2, "low": 1}


def bid_triage(understanding: dict, value: float | None) -> dict:
    """Where to spend limited bid capacity (clients write ~3 bids/month, not 30).
    Combine winnability × fit × value-fit into a tier — helping a client choose what
    NOT to chase is as valuable as the chase."""
    j = understanding.get("judgements") or {}
    win = _LEVEL.get(str((j.get("winnability") or {}).get("level", "")).lower(), 0)
    fit = _LEVEL.get(str((j.get("fit") or {}).get("level", "")).lower(), 0)
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        v = 0.0
    value_fit = 1 if 50_000 <= v <= 5_000_000 else 0
    score = win * fit + value_fit  # 0..10
    decision = understanding.get("provisional_decision")
    if decision == "pass" or win <= 1 or fit <= 1:
        tier = "skip"
    elif win >= 3 and fit >= 3:
        tier = "priority"
    else:
        tier = "consider"
    return {"tier": tier, "score": score, "winnability": win, "fit": fit,
            "reason": f"winnability×fit={win}×{fit}, value_fit={value_fit}"}


def understand(facts: dict, *, max_digs: int = 1, conn=None) -> dict:
    """Run the directed loop on assembled card facts. Returns the final
    understanding + the trail of what it did."""
    own = conn is None
    if own:
        conn = sqlite3.connect(DB_PATH)
    buyer = facts.get("buyer", "")
    incumbent = (facts.get("incumbent") or {}).get("name", "")
    category = facts.get("category") or ""
    trail = []

    s = syn.synthesize(facts)
    trail.append({"step": "synthesize", "decision": s.get("provisional_decision")})

    digs = 0
    while digs < max_digs:
        nbe = s.get("next_best_evidence") or {}
        if not (isinstance(nbe, dict) and nbe.get("could_change_decision")):
            break  # no decision-changing gap worth chasing
        tool = nbe.get("maps_to_tool")
        if not tool or tool == "none" or tool not in inv.TOOLS:
            # decisive question we cannot answer with current tools -> capture the gap
            obs.record("request_tool",
                       entity_refs={"buyer": buyer, "category": category},
                       payload={"question": nbe.get("question"),
                                "why_blocked": "no tool maps to this decisive gap"},
                       source="understand.py", conn=conn)
            trail.append({"step": "tool_gap_logged", "question": nbe.get("question")})
            break
        # directed investigation: run ONLY the tool that closes the decisive gap
        finding = inv.run(buyer, incumbent, category, tools=[tool])
        facts.setdefault("investigation", {}).update(finding)
        trail.append({"step": "investigate", "tool": tool,
                      "gap": nbe.get("question")})
        # persist the finding (cited, supersedable Layer B record)
        obs.record("investigation_finding",
                   entity_refs={"buyer": buyer, "incumbent": incumbent, "category": category},
                   payload={tool: finding.get(tool)}, source="understand.py", conn=conn)
        s = syn.synthesize(facts)  # re-combine with new evidence
        trail.append({"step": "re_synthesize", "decision": s.get("provisional_decision")})
        digs += 1

    # persist the hypothesis (the evolving understanding) + the terminal decision
    obs.record("hypothesis",
               entity_refs={"buyer": buyer, "incumbent": incumbent,
                            "window_end": (facts.get("window") or {}).get("contract_end")},
               payload={"judgements": s.get("judgements"),
                        "overall_read": s.get("overall_read"),
                        "weakest_link": s.get("honest_weakest_link")},
               source="understand.py", conn=conn)
    triage = bid_triage(s, (facts.get("window") or {}).get("value"))
    obs.record("decision",
               entity_refs={"buyer": buyer,
                            "window_end": (facts.get("window") or {}).get("contract_end")},
               payload={"decision": s.get("provisional_decision"),
                        "triage": triage, "digs_run": digs}, source="understand.py", conn=conn)
    return {"understanding": s, "trail": trail, "triage": triage}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--facts", default=str(_HERE.parents[1] / "data" / "sample_card.json"))
    ap.add_argument("--max-digs", type=int, default=1)
    args = ap.parse_args()
    facts = json.loads(Path(args.facts).read_text())
    out = understand(facts, max_digs=args.max_digs)
    print(json.dumps(out["trail"], indent=1))
    print("\n" + syn.render(out["understanding"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

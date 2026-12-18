#!/usr/bin/env python3
"""Tender org — the investigation layer (the sparse deep-dig, not the pipeline).

Pipeline answers everything in structured data. Investigation answers the things
that aren't in any database but change a card's value, and ONLY on flagged strong
cards (cost + quality discipline):

  - WHY is the buyer really recompeting? (dissatisfaction / insourcing / budget)
  - Is the incumbent actually FAILING? (service failures, bad press, lost work)

Each tool does its own search + read + flash, and returns a STRUCTURED finding
(never a raw dump — the broker `case_tool_registry` discipline). The runner picks
tools, runs them, records an observation, and returns findings to fold into the
card. This is the layer that gets "stuff others can't".

v1 is a lean dispatcher (not the full Hermes hypothesis-state agent); it carries
the same shape so it can grow into one.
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

import requests

from tavily_search import search as web_search  # general search = Tavily (serper reserved for email lookups)
from fetch_page import fetch as pw_fetch
from pdf_read import is_pdf_url, read_pdf_url
import obs

DB_PATH = _HERE.parents[1] / "data" / "tender.db"
MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")


def _flash(prompt: str) -> dict:
    from flash_json import flash_json
    return flash_json(prompt)


def _read_top(query: str, n: int = 4) -> list[dict]:
    """Search + read the top results' text (the evidence the dig reasons over)."""
    docs = []
    for r in (web_search(query, max_results=n) or [])[:n]:
        u = str(r.get("url") or "")
        snippet = str(r.get("content") or r.get("snippet") or "")
        text = snippet
        try:
            if is_pdf_url(u):
                text = (read_pdf_url(u, max_chars=4000) or snippet)[:4000]
            else:
                page = pw_fetch(u, return_html=False, timeout_ms=18000, wait_for_networkidle=False)
                text = (page.get("text") or snippet)[:3500]
        except Exception:
            pass
        if u:
            docs.append({"url": u, "text": text})
    return docs


# ---- TOOLS (each returns a structured finding) -----------------------------

def dig_incumbent_weakness(incumbent: str, category: str) -> dict:
    """Search for evidence the incumbent is failing/vulnerable — the displacement
    angle pipeline can't see."""
    docs = _read_top(f'"{incumbent}" {category} complaints OR "service failure" OR '
                     f'terminated OR criticised OR review', n=4)
    if not docs:
        return {"tool": "incumbent_weakness", "found": False, "note": "no sources"}
    corpus = "\n\n".join(f"[{d['url']}]\n{d['text']}" for d in docs)[:9000]
    out = _flash(
        "Assess whether this UK supplier shows signs of weakness/vulnerability that "
        "a competitor could exploit in a tender (poor reviews, service failures, "
        "terminated/lost contracts, regulatory issues, negative press). STRICT JSON: "
        "{\"vulnerability_found\": bool, \"signals\": [str] (specific, evidence-tied, "
        "max 4), \"summary\": str (1-2 sentences), \"confidence\": str (low/med/high), "
        "\"caution\": str (note if signals are weak/ambiguous — do not overstate)}. "
        "Never invent; if nothing substantive, vulnerability_found=false.\n"
        f"Supplier: {incumbent}  Category: {category}\n\n{corpus}")
    out.update({"tool": "incumbent_weakness", "evidence_urls": [d["url"] for d in docs]})
    return out


def dig_buyer_dissatisfaction(buyer: str, category: str) -> dict:
    """Search for why the buyer might be recompeting — dissatisfaction with the
    current service, public pressure, policy change."""
    docs = _read_top(f'{buyer} {category} problems OR complaints OR "service" '
                     f'review OR scrutiny OR overspend', n=4)
    if not docs:
        return {"tool": "buyer_dissatisfaction", "found": False, "note": "no sources"}
    corpus = "\n\n".join(f"[{d['url']}]\n{d['text']}" for d in docs)[:9000]
    out = _flash(
        "Assess whether this UK public buyer shows signs of dissatisfaction with its "
        "current service in this category, or pressure that explains a recompete "
        "(complaints, scrutiny reports, overspend, policy shift, service problems). "
        "STRICT JSON: {\"dissatisfaction_found\": bool, \"signals\": [str] (specific, "
        "evidence-tied, max 4), \"why_recompeting\": str (1 sentence best inference), "
        "\"confidence\": str (low/med/high), \"caution\": str}. Never invent.\n"
        f"Buyer: {buyer}  Category: {category}\n\n{corpus}")
    out.update({"tool": "buyer_dissatisfaction", "evidence_urls": [d["url"] for d in docs]})
    return out


def dig_forward_plan(buyer: str, category: str) -> dict:
    """The see-it-early moat: committee forward plans / procurement pipelines list
    upcoming contracts (with dates) months before they're advertised. PDF-buried in
    democracy portals — hard to get, high value."""
    docs = _read_top(f'{buyer} procurement forward plan OR "contract pipeline" OR '
                     f'"commissioning intentions" OR "forward plan of decisions"', n=4)
    if not docs:
        return {"tool": "forward_plan", "found": False, "note": "no sources"}
    corpus = "\n\n".join(f"[{d['url']}]\n{d['text']}" for d in docs)[:10000]
    out = _flash(
        "From these UK public-buyer documents, extract any UPCOMING procurements / "
        "contracts the buyer plans (a forward plan / pipeline). STRICT JSON: "
        "{\"forward_plan_found\": bool, \"upcoming\": [{\"title\": str, "
        "\"expected_date\": str, \"value\": str, \"category\": str}] (real items only, "
        "max 8), \"summary\": str, \"caution\": str}. Never invent; empty if none.\n"
        f"Buyer: {buyer}  Category focus: {category}\n\n{corpus}")
    out.update({"tool": "forward_plan", "evidence_urls": [d["url"] for d in docs]})
    return out


def dig_buyer_pain(buyer: str, category: str) -> dict:
    """Local press / scrutiny / community pressure — the narrative a winning bid
    should speak to, and the displacement hook. Unstructured, hard to assemble."""
    docs = _read_top(f'{buyer} {category} residents OR council criticised OR '
                     f'"service" problems OR scrutiny OR petition OR local news', n=4)
    if not docs:
        return {"tool": "buyer_pain", "found": False, "note": "no sources"}
    corpus = "\n\n".join(f"[{d['url']}]\n{d['text']}" for d in docs)[:9000]
    out = _flash(
        "From this local press/community material about a UK public buyer, extract "
        "the PAIN or pressure points a bidder could speak to. STRICT JSON: "
        "{\"pain_found\": bool, \"pain_points\": [str] (specific, evidence-tied, max 4), "
        "\"narrative_hook\": str (1 sentence: the story a winning bid should tell to "
        "resonate here), \"confidence\": str (low/med/high), \"caution\": str}. "
        "Never invent.\n"
        f"Buyer: {buyer}  Category: {category}\n\n{corpus}")
    out.update({"tool": "buyer_pain", "evidence_urls": [d["url"] for d in docs]})
    return out


def dig_tender_pack(buyer: str, category: str) -> dict:
    """Find a live tender for this buyer+category and extract the requirements +
    SCORING WEIGHTS — the single biggest bid-building lever. (Portal docs are often
    login-gated; we read what's public on the notice.)"""
    docs = _read_top(f'{buyer} {category} tender OR "invitation to tender" OR ITT '
                     f'award criteria weighting', n=4)
    if not docs:
        return {"tool": "tender_pack", "found": False, "note": "no sources"}
    corpus = "\n\n".join(f"[{d['url']}]\n{d['text']}" for d in docs)[:10000]
    out = _flash(
        "From these tender/ITT materials, extract what a bidder must address. STRICT "
        "JSON: {\"live_tender_found\": bool, \"requirements\": [str] (max 6), "
        "\"scoring_weights\": str (e.g. 'quality 60% / social value 20% / price 20%' if "
        "stated, else 'not stated'), \"deadline\": str, \"how_to_score_well\": str "
        "(1 sentence), \"caution\": str}. Never invent weights; say 'not stated' if "
        "absent.\n"
        f"Buyer: {buyer}  Category: {category}\n\n{corpus}")
    out.update({"tool": "tender_pack", "evidence_urls": [d["url"] for d in docs]})
    return out


def check_live_notice(buyer: str, category: str) -> dict:
    """Cheapest, highest-confidence-gain check: is there a LIVE open notice for this
    buyer+category right now? Flips a recompete from prediction to fact."""
    docs = _read_top(f'{buyer} {category} tender site:find-tender.service.gov.uk OR '
                     f'site:contractsfinder.service.gov.uk', n=4)
    if not docs:
        return {"tool": "live_notice", "live_notice_found": False, "note": "no sources"}
    corpus = "\n\n".join(f"[{d['url']}]\n{d['text']}" for d in docs)[:7000]
    out = _flash(
        "Is there a CURRENTLY OPEN tender opportunity for this buyer in this category "
        "(not a past award)? STRICT JSON: {\"live_notice_found\": bool, \"notice_url\": "
        "str, \"title\": str, \"deadline\": str, \"caution\": str}. Only true if it "
        "reads as an open/forthcoming opportunity; past awards => false.\n"
        f"Buyer: {buyer}  Category: {category}\n\n{corpus}")
    out.update({"tool": "live_notice", "evidence_urls": [d["url"] for d in docs]})
    return out


TOOLS = {"incumbent_weakness": dig_incumbent_weakness,
         "buyer_dissatisfaction": dig_buyer_dissatisfaction,
         "forward_plan": dig_forward_plan,
         "buyer_pain": dig_buyer_pain,
         "tender_pack": dig_tender_pack,
         "live_notice": check_live_notice}


# Default per-card dig: the win-impact tools. forward_plan is a separate pipeline-
# discovery use (run standalone), not run on every card.
DEFAULT_CARD_TOOLS = ["incumbent_weakness", "buyer_pain", "tender_pack"]


def run(buyer: str, incumbent: str, category: str, tools: list[str] | None = None) -> dict:
    """Run the flagged deep-dig. Returns structured findings + records them.
    Each tool gets the args it needs (the lean dispatcher; Hermes will direct this)."""
    tools = tools or DEFAULT_CARD_TOOLS
    findings = {}
    for t in tools:
        if t == "incumbent_weakness":
            findings[t] = dig_incumbent_weakness(incumbent, category)
        elif t == "buyer_dissatisfaction":
            findings[t] = dig_buyer_dissatisfaction(buyer, category)
        elif t == "forward_plan":
            findings[t] = dig_forward_plan(buyer, category)
        elif t == "buyer_pain":
            findings[t] = dig_buyer_pain(buyer, category)
        elif t == "tender_pack":
            findings[t] = dig_tender_pack(buyer, category)
        elif t == "live_notice":
            findings[t] = check_live_notice(buyer, category)
    conn = sqlite3.connect(DB_PATH)
    obs.record("investigation_finding",
               entity_refs={"buyer": buyer, "incumbent": incumbent, "category": category},
               payload=findings, source="investigate.py", conn=conn)
    return findings


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--buyer", required=True)
    ap.add_argument("--incumbent", default="")
    ap.add_argument("--category", default="")
    ap.add_argument("--tools", nargs="*", help=f"subset of {list(TOOLS)}")
    args = ap.parse_args()
    print(json.dumps(run(args.buyer, args.incumbent, args.category, args.tools),
                     indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

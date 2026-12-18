#!/usr/bin/env python3
"""Reputation / adverse-event signal (C) — sector regulator + adverse news, JIT per card firm.

DISTINCT from financial_stress (CH solvency): this is external DELIVERY/quality risk. Sector-
routed: regulator ratings (CQC for care/health, Ofsted for education) + an adverse-news
classified search (contract terminations / service failures / regulatory action / insolvency).
Generic consumer reviews are deliberately EXCLUDED — they're retail noise, not B2G delivery
signal. The stored value is NEUTRAL: adverse news about an INCUMBENT is a displacement edge,
about a TARGET it's a caution — the activation layer decides, per role.

Regulator adapters need a registered API key (CQC Syndication / Ofsted) which isn't in env,
so they return an honest 'adapter_unavailable' scaffold until wired.
"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parent))
sys.path.insert(0, str(_HERE.parents[3] / "kernel"))

import json
import os

import requests

try:
    from serp_search import search as google_search
except Exception:  # pragma: no cover
    google_search = None
try:
    from tavily_search import search as tavily_search
except Exception:  # pragma: no cover
    tavily_search = None


def _regulator_for(sic_codes) -> str | None:
    """Best-effort sector routing from SIC: which regulator's rating would be relevant."""
    sics = [str(s) for s in (sic_codes or [])]
    if any(s.startswith(("86", "87", "88")) for s in sics):  # health / residential / social care
        return "cqc"
    if any(s.startswith("85") for s in sics):                # education
        return "ofsted"
    return None


def regulator_rating(firm: str, crn: str | None, sic_codes) -> dict:
    reg = _regulator_for(sic_codes)
    if not reg:
        return {"applicable": None}
    # CQC Syndication / Ofsted adapters need a registered key + name/location match — scaffolded.
    return {"applicable": reg, "status": "adapter_unavailable",
            "note": f"{reg.upper()} rating is relevant for this firm; adapter needs an API key + match"}


def adverse_news(firm: str, max_results: int = 6) -> dict:
    """One classified search for adverse public-contract / operational events. Strict: a
    signal counts ONLY if a result clearly states it about THIS firm (no inference)."""
    q = (f'"{firm}" (contract terminated OR "contract failure" OR investigation OR administration '
         f'OR "service failure" OR "pulls out" OR "stripped of")')
    # Tavily for general search (Bruce's policy); serper/Google reserved for email-domain lookups only.
    results = []
    try:
        results = (tavily_search(q, max_results=max_results) if tavily_search else []) or []
    except Exception:
        results = []
    if not results:
        return {"checked": True, "adverse": False, "note": "no search results"}
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        return {"checked": True, "adverse": None, "note": "no LLM key to classify"}
    docs = "\n".join(
        f"- {r.get('title', '')}: {str(r.get('snippet') or r.get('content') or '')[:300]}"
        for r in results[:max_results])
    prompt = (
        "Classify whether these search results show ADVERSE public-contract or operational "
        "events for the named UK company (contract termination, service failure, regulatory "
        "action, insolvency/administration, major public criticism). Include a signal ONLY if "
        "a result clearly states it about THIS company; do NOT infer from ambiguous matches or "
        "same-name firms. STRICT JSON {\"adverse\": bool, \"signals\": [str], \"summary\": str}.\n"
        f"COMPANY: {firm}\nRESULTS:\n{docs}")
    try:
        resp = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash"),
                  "messages": [{"role": "user", "content": prompt}],
                  "response_format": {"type": "json_object"}, "temperature": 0.0},
            timeout=60)
        resp.raise_for_status()
        out = json.loads(resp.json()["choices"][0]["message"]["content"])
        out["checked"] = True
        return out
    except Exception as exc:
        return {"checked": True, "adverse": None, "error": str(exc)[:150]}


def reputation_risk(firm: str, crn: str | None, sic_codes) -> dict:
    """The reputation facet: sector regulator (scaffold) + adverse news. Neutral — the
    activation layer reads it as an edge (adverse incumbent) or a caution (adverse target)."""
    news = adverse_news(firm)
    return {"regulator": regulator_rating(firm, crn, sic_codes),
            "adverse_news": news,
            "has_adverse": bool(news.get("adverse")),
            "signals": (news.get("signals") or [])[:3] if news.get("adverse") else []}

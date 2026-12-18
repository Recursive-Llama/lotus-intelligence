#!/usr/bin/env python3
"""Tender — read a firm's filed accounts (JIT, per card firm). Reuses the kernel
accounts_reader (CH document fetch + iXBRL/PDF/vision handling) and runs the LLM
extraction with tender's own pattern. Returns turnover/net-assets/cash/debt + the
prior-year comparatives, plus deterministic YoY trajectory signals.

JIT, like the website read: it's an LLM call, so only for the firms in an actual card
(target + incumbent + rivals), never a bulk backfill.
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
from flash_json import flash_json
import accounts_reader as ar

_KEYS = ("turnover", "net_assets", "cash", "total_debt", "debtors", "creditors", "period_end",
         "prior_turnover", "prior_net_assets", "prior_cash", "prior_debtors", "prior_creditors",
         "prior_period_end", "trading_status", "trajectory_note", "finance_need_note",
         "confidence", "limitations")

_SCHEMA_HINT = (
    "Return STRICT JSON with keys: turnover, net_assets, cash, total_debt, debtors, creditors, "
    "period_end, and the prior-year comparatives prior_turnover, prior_net_assets, prior_cash, "
    "prior_debtors, prior_creditors, prior_period_end; plus trading_status (str), trajectory_note "
    "(str|null), finance_need_note (str), confidence (0-1), limitations ([str]). Figures as plain "
    "numbers in GBP or null."
)


def _extract_text(doc_text: str, meta: dict) -> dict | None:
    out = flash_json(
        f"Extract financial facts from this UK company's annual accounts ({meta.get('description')}). "
        + ar.EXTRACT_INSTRUCTION + " " + _SCHEMA_HINT + "\n\nACCOUNTS_TEXT:\n" + doc_text,
        temperature=0.0)
    return out if isinstance(out, dict) and not out.get("error") else None


def _extract_vision(page_images: list, meta: dict) -> dict | None:
    """Best-effort vision read for scanned PDFs; needs TENDER_VISION_MODEL + OPENROUTER key."""
    model = os.environ.get("TENDER_VISION_MODEL", "")
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not model or not key or not page_images:
        return None
    content = [{"type": "text", "text": "Read the balance sheet and notes of this UK company's annual "
               "accounts and extract financial facts. " + ar.EXTRACT_INSTRUCTION + " " + _SCHEMA_HINT}]
    for im in page_images[:6]:
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:{im['mime']};base64,{im['b64']}"}})
    try:
        resp = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "messages": [{"role": "user", "content": content}],
                  "response_format": {"type": "json_object"}, "max_tokens": 1200, "temperature": 0.0},
            timeout=120)
        resp.raise_for_status()
        return json.loads(resp.json()["choices"][0]["message"]["content"])
    except Exception:
        return None


def read_accounts(crn: str) -> dict:
    """JIT: fetch + extract the firm's filed accounts. Returns {financials, meta, trajectory, error}."""
    if not crn or not os.environ.get("COMPANIES_HOUSE_API_KEY"):
        return {"financials": None, "error": "no crn or CH key"}
    doc_text, page_images, meta, error = ar.fetch_accounts_doc(crn)
    financials = None
    if len(doc_text) >= 400:
        financials = _extract_text(doc_text, meta)
    elif page_images:
        financials = _extract_vision(page_images, meta)
        if financials is None and not error:
            error = "scanned PDF; no vision model configured (set TENDER_VISION_MODEL)"
    elif not error:
        error = "no readable accounts document"
    if isinstance(financials, dict):
        financials = {k: financials.get(k) for k in _KEYS}
    return {"financials": financials, "meta": meta,
            "trajectory": ar.trajectory_signals(financials), "error": error}


if __name__ == "__main__":  # quick manual test: python financials.py <CRN>
    print(json.dumps(read_accounts(sys.argv[1] if len(sys.argv) > 1 else ""), indent=1, default=str))

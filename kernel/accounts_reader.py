"""Shared accounts FETCH + schema + YoY-trajectory derivation (kernel, 2026-06-15).

Ported from the broker pipeline's accounts_reader so both orgs read filed accounts the
same way without rebuilding the gnarly bits: CH filing-history -> document-metadata ->
the document API (which 302-redirects to a signed S3 URL whose Authorization header must
be STRIPPED or S3 400s), then iXBRL/XHTML text, or PDF text (pypdf), or page-images for a
vision model on scanned PDFs.

This module is LLM-AGNOSTIC: `fetch_accounts_doc` returns the document material; the caller
runs its own LLM extraction against ACCOUNTS_READER_SCHEMA + EXTRACT_INSTRUCTION (broker via
_llm, tender via flash_json). `trajectory_signals` turns the extracted financials into
deterministic YoY signal lines (the cheapest anticipatory/displacement signal we have).
"""

from __future__ import annotations

import base64
import io
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

ACCOUNTS_READER_SCHEMA = {
    "type": "object",
    "properties": {
        "period_end": {"type": ["string", "null"]},
        "trading_status": {"type": "string"},
        "cash": {"type": ["number", "null"]},
        "total_debt": {"type": ["number", "null"]},
        "debtors": {"type": ["number", "null"]},
        "creditors": {"type": ["number", "null"]},
        "net_assets": {"type": ["number", "null"]},
        "turnover": {"type": ["number", "null"]},
        "prior_period_end": {"type": ["string", "null"]},
        "prior_cash": {"type": ["number", "null"]},
        "prior_total_debt": {"type": ["number", "null"]},
        "prior_debtors": {"type": ["number", "null"]},
        "prior_creditors": {"type": ["number", "null"]},
        "prior_net_assets": {"type": ["number", "null"]},
        "prior_turnover": {"type": ["number", "null"]},
        "trajectory_note": {"type": ["string", "null"]},
        "finance_need_note": {"type": "string"},
        "confidence": {"type": "number"},
        "limitations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["trading_status", "finance_need_note", "confidence"],
}

EXTRACT_INSTRUCTION = (
    "Return only figures clearly present (use null otherwise); note the finance-need signal. "
    "IMPORTANT: the balance sheet almost always shows TWO columns — the current period and the "
    "prior-year comparative. Extract BOTH (prior_* fields), then write trajectory_note: one "
    "sentence on the year-on-year movement and what it implies (e.g. 'debtors up ~40% on flat "
    "cash — working-capital strain'; 'turnover down ~15% — shrinking'). If only one column is "
    "present, set prior_* to null and say so in limitations."
)


def _render_pdf_pages(pdf_bytes: bytes, *, max_pages: int = 8, dpi: int = 150) -> list[dict[str, str]]:
    """First pages of a PDF -> base64 PNGs for a vision model. [] if PyMuPDF unavailable."""
    try:
        import fitz  # PyMuPDF
    except Exception:
        return []
    out: list[dict[str, str]] = []
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            for page in doc[:max_pages]:
                pix = page.get_pixmap(dpi=dpi)
                out.append({"mime": "image/png", "b64": base64.b64encode(pix.tobytes("png")).decode()})
        finally:
            doc.close()
    except Exception:
        return []
    return out


def fetch_accounts_doc(crn: str, *, timeout_s: float = 60.0):
    """Fetch the latest AA filing's document. Returns (doc_text, page_images, meta, error):
    doc_text is extracted text (iXBRL/HTML/PDF) or ''; page_images is vision material for a
    scanned PDF (or []); meta carries filing type/date; error is a short string or None."""
    from ch_client import CHClient

    client = CHClient()
    meta: dict[str, Any] = {}
    doc_text = ""
    page_images: list[dict[str, str]] = []
    error: str | None = None
    try:
        hist = client.get(f"/company/{crn}/filing-history", {"category": "accounts", "items_per_page": 5})
        aa = next((it for it in (hist.get("items") or []) if (it.get("type") or "").upper() == "AA"), None)
        if not aa:
            return "", [], {}, "no AA filing found"
        meta = {"type": aa.get("type"), "date": aa.get("date"), "description": aa.get("description"),
                "made_up_date": (aa.get("description_values") or {}).get("made_up_date")}
        doc_meta_url = (aa.get("links") or {}).get("document_metadata")
        if not doc_meta_url:
            return "", [], meta, "no document_metadata link"
        dm = client.get(doc_meta_url)
        doc_url = (dm.get("links") or {}).get("document")
        resources = dm.get("resources") or {}
        auth = "Basic " + base64.b64encode(f"{os.environ['COMPANIES_HOUSE_API_KEY']}:".encode()).decode()
        text_ct = next((ct for ct in ("application/xhtml+xml", "application/xml", "text/html") if ct in resources), None)

        # the CH document-api 302-redirects to signed S3; the Authorization header must NOT be
        # re-sent to S3 (it 400s) — strip it on redirect.
        class _StripAuthRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
                newreq = super().redirect_request(req, fp, code, msg, headers, newurl)
                if newreq is not None:
                    newreq.headers.pop("Authorization", None)
                return newreq

        opener = urllib.request.build_opener(_StripAuthRedirect)

        def _fetch_doc(accept: str) -> bytes:
            last_exc: Exception | None = None
            for attempt in (1, 2):
                try:
                    req = urllib.request.Request(doc_url, headers={"Authorization": auth, "Accept": accept})
                    with opener.open(req, timeout=timeout_s) as resp:
                        return resp.read()
                except Exception as exc:
                    last_exc = exc
                    if attempt == 1:
                        time.sleep(2.0)
            raise last_exc  # type: ignore[misc]

        if doc_url and text_ct:
            raw = _fetch_doc(text_ct).decode("utf-8", errors="ignore")
            doc_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw)).strip()[:12000]
        elif doc_url and "application/pdf" in resources:
            pdf_bytes = _fetch_doc("application/pdf")
            try:
                import pypdf
                reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
                doc_text = re.sub(r"\s+", " ", " ".join((p.extract_text() or "") for p in reader.pages)).strip()[:12000]
            except Exception:
                doc_text = ""  # pypdf missing/failed -> fall through to vision
            if len(doc_text) < 400:
                page_images = _render_pdf_pages(pdf_bytes, max_pages=8)
                if not page_images:
                    error = "PDF unreadable (no pypdf text, no PyMuPDF render)"
        elif doc_url:
            error = f"no readable format (available: {','.join(resources.keys()) or 'none'})"
    except urllib.error.HTTPError as exc:
        error = f"document fetch {exc.code}"
    except Exception as exc:
        error = str(exc)[:120]
    return doc_text, page_images, meta, error


def _yoy_up(cur: Any, prior: Any, frac: float) -> bool:
    return isinstance(cur, (int, float)) and isinstance(prior, (int, float)) and prior > 0 and (cur - prior) / prior >= frac


def _yoy_down(cur: Any, prior: Any, frac: float) -> bool:
    return isinstance(cur, (int, float)) and isinstance(prior, (int, float)) and prior > 0 and (prior - cur) / prior >= frac


def trajectory_signals(f: dict | None) -> list[dict[str, str]]:
    """Deterministic YoY signal lines from the extracted financials (the anticipatory /
    displacement read). Each is {key, note}; empty when there's no prior-year column."""
    if not f:
        return []
    out: list[dict[str, str]] = []
    if _yoy_up(f.get("turnover"), f.get("prior_turnover"), 0.20):
        out.append({"key": "turnover_growth", "note": "turnover up >=20% YoY — scaling"})
    elif _yoy_down(f.get("turnover"), f.get("prior_turnover"), 0.15):
        out.append({"key": "turnover_decline", "note": "turnover down >=15% YoY — shrinking (delivery-risk signal)"})
    if _yoy_up(f.get("debtors"), f.get("prior_debtors"), 0.25) and not _yoy_up(f.get("cash"), f.get("prior_cash"), 0.10):
        out.append({"key": "working_capital_strain", "note": "debtors up >=25% on flat/falling cash — working-capital strain"})
    if _yoy_up(f.get("creditors"), f.get("prior_creditors"), 0.20) and _yoy_down(f.get("cash"), f.get("prior_cash"), 0.15):
        out.append({"key": "liquidity_strain", "note": "creditors up >=20% while cash fell >=15% — liquidity pressure"})
    if _yoy_down(f.get("net_assets"), f.get("prior_net_assets"), 0.20):
        out.append({"key": "net_assets_eroding", "note": "net assets down >=20% YoY — balance-sheet erosion"})
    return out

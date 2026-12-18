"""Shared accounts fetch + LLM extraction (accounts-trajectory build, 2026-06-10).

One implementation of "read the latest AA filing and extract financials (current + prior-year
comparatives)" used by BOTH:
  - the investigation tool (case_tool_registry.read_company_accounts), and
  - the activation gate's pre-gate trajectory enrichment (evaluate_crn_buckets), where the
    YoY movement becomes scored corroborating signals.

iXBRL/text documents go to the cheap text model; PDF text via pypdf; image-only (scanned) PDFs
are rendered to page images for the vision model. Returns (financials, meta, error):
financials is the ACCOUNTS_READER_SCHEMA dict or None; meta has filing type/date; error is a
short string when the document could not be read.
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

import _llm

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
        # Prior-year comparatives: even exemption balance sheets carry last year's column,
        # so one filing yields a YoY trajectory — the cheapest anticipatory signal we have.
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

_EXTRACT_INSTRUCTION = (
    "Return only figures clearly present (use null otherwise); note the finance-need signal. "
    "IMPORTANT: the balance sheet almost always shows TWO columns — the current period and the "
    "prior-year comparative. Extract BOTH (prior_* fields), then write trajectory_note: one "
    "sentence on the year-on-year movement and what finance need it leads to (e.g. 'debtors up "
    "~40% on flat cash — working-capital strain as the book grows'; 'creditors rising while cash "
    "falls — liquidity pressure'; 'net assets growing — asset-finance capacity'). If only one "
    "column is present, set prior_* to null and say so in limitations."
)


def _render_pdf_pages(pdf_bytes: bytes, *, max_pages: int = 8, dpi: int = 150) -> list[dict[str, str]]:
    """Render the first pages of a PDF to base64 PNGs for multimodal LLM reading.
    Returns [] if PyMuPDF is unavailable or rendering fails (caller degrades to metadata)."""
    try:
        import fitz  # PyMuPDF
    except Exception:  # noqa: BLE001 - optional dependency; absence degrades gracefully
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
    except Exception:  # noqa: BLE001 - rendering is best-effort
        return []
    return out


def fetch_accounts_financials(
    crn: str,
    *,
    case_id: str | None = None,
    timeout_s: float = 60.0,
) -> tuple[dict[str, Any] | None, dict[str, Any], str | None]:
    """Fetch the most recent AA filing for ``crn`` and LLM-extract structured financials."""
    from ch_client import CHClient

    client = CHClient()
    meta: dict[str, Any] = {}
    doc_text = ""
    pdf_bytes: bytes | None = None
    error: str | None = None
    try:
        hist = client.get(f"/company/{crn}/filing-history", {"category": "accounts", "items_per_page": 5})
        aa = next((it for it in (hist.get("items") or []) if (it.get("type") or "").upper() == "AA"), None)
        if aa:
            meta = {
                "type": aa.get("type"), "date": aa.get("date"), "description": aa.get("description"),
                "made_up_date": (aa.get("description_values") or {}).get("made_up_date"),
            }
            doc_meta_url = ((aa.get("links") or {}).get("document_metadata"))
            if doc_meta_url:
                dm = client.get(doc_meta_url)
                doc_url = ((dm.get("links") or {}).get("document"))
                resources = dm.get("resources") or {}
                auth = "Basic " + base64.b64encode(f"{os.environ['COMPANIES_HOUSE_API_KEY']}:".encode()).decode()
                text_ct = next((ct for ct in ("application/xhtml+xml", "application/xml", "text/html") if ct in resources), None)

                # The CH document-api 302-redirects to a signed S3 URL; the Authorization
                # header must NOT be re-sent to S3 (it returns 400). Strip it on redirect.
                class _StripAuthRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
                        newreq = super().redirect_request(req, fp, code, msg, headers, newurl)
                        if newreq is not None:
                            newreq.headers.pop("Authorization", None)
                        return newreq

                opener = urllib.request.build_opener(_StripAuthRedirect)

                def _fetch_doc(accept: str) -> bytes:
                    last_exc: Exception | None = None
                    for attempt in (1, 2):  # one retry — transient CH/S3 hiccups
                        try:
                            req = urllib.request.Request(doc_url, headers={"Authorization": auth, "Accept": accept})
                            with opener.open(req, timeout=60) as resp:
                                return resp.read()
                        except Exception as exc:  # noqa: BLE001
                            last_exc = exc
                            if attempt == 1:
                                time.sleep(2.0)
                    raise last_exc  # type: ignore[misc]

                try:
                    if doc_url and text_ct:
                        raw = _fetch_doc(text_ct).decode("utf-8", errors="ignore")
                        doc_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw)).strip()[:12000]
                    elif doc_url and "application/pdf" in resources:
                        import pypdf
                        pdf_bytes = _fetch_doc("application/pdf")
                        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
                        doc_text = re.sub(r"\s+", " ", " ".join((p.extract_text() or "") for p in reader.pages)).strip()[:12000]
                    elif doc_url:
                        error = f"no readable format (available: {','.join(resources.keys()) or 'none'})"
                except urllib.error.HTTPError as exc:
                    error = f"document fetch {exc.code}"
                except Exception as exc:  # noqa: BLE001 - pdf/text extraction is best-effort
                    error = f"extract failed: {exc}"
    except Exception as exc:  # noqa: BLE001
        error = str(exc)

    financials = None
    if len(doc_text) >= 400:
        try:
            financials = _llm.openrouter_call(
                job_id="accounts_reader",
                user_prompt=(
                    f"Extract financial facts from this UK company's annual accounts ({meta.get('description')}). "
                    + _EXTRACT_INSTRUCTION + f"\n\nACCOUNTS_TEXT:\n{doc_text}"
                ),
                schema=ACCOUNTS_READER_SCHEMA, model=_llm.DEFAULT_MODEL, max_tokens=900, timeout_s=timeout_s,
                case_id=case_id,
            )
        except Exception:  # noqa: BLE001
            financials = None
    elif pdf_bytes is not None:
        page_images = _render_pdf_pages(pdf_bytes, max_pages=8)
        if page_images:
            try:
                financials = _llm.openrouter_call(
                    job_id="accounts_reader",
                    user_prompt=(
                        f"These are page images of a UK company's annual accounts ({meta.get('description')}). "
                        "Read the balance sheet and notes and extract financial facts. " + _EXTRACT_INSTRUCTION
                    ),
                    schema=ACCOUNTS_READER_SCHEMA, model=_llm.VISION_MODEL, images=page_images,
                    max_tokens=1200, timeout_s=120.0, case_id=case_id,
                )
            except Exception:  # noqa: BLE001
                financials = None
        elif not error:
            error = "image-only PDF; PDF renderer unavailable"

    return financials, meta, error

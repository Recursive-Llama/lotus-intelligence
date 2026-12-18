#!/usr/bin/env python3
"""Shared PDF text reader (PyMuPDF/fitz). Council strategy/committee documents —
the richest 'why' sources for investigation and buyer priorities — are almost
always text PDFs; this pulls their text cheaply (no vision needed). Used by
buyer_priorities (S9) and the investigation layer.
"""

from __future__ import annotations

import urllib.request


def is_pdf_url(url: str) -> bool:
    return bool(url) and url.split("?")[0].lower().endswith(".pdf")


def read_pdf_url(url: str, *, max_pages: int = 25, max_chars: int = 20000,
                 timeout: int = 45) -> str:
    """Fetch a PDF and return its extracted text (empty string on failure)."""
    try:
        import fitz  # PyMuPDF
    except Exception:
        return ""
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (compatible; LotusIntelligence/1.0)",
                          "Accept": "application/pdf,*/*"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(8_000_000)  # cap 8MB
    except Exception:
        return ""
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception:
        return ""
    parts: list[str] = []
    for i, page in enumerate(doc):
        if i >= max_pages:
            break
        try:
            parts.append(page.get_text())
        except Exception:
            continue
    doc.close()
    text = "\n".join(parts)
    return text[:max_chars]

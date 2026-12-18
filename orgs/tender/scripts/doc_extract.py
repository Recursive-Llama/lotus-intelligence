#!/usr/bin/env python3
"""Stage 2 — download a tender-pack file and turn it into plain text, dependency-free.

CF publishes real pack files (PDF ~62%, Word 16, Excel pricing-schedules 10, zip, jpeg) as public
`/Notice/Attachment/<uuid>` downloads — no login, but a browser User-Agent is required (urllib default
UA -> 403). We already carry PyMuPDF (fitz); DOCX and XLSX are just zip+XML, so we read them with the
stdlib rather than adding python-docx/openpyxl to every venv (local + VPS). Scanned/image PDFs (low text,
many images) are flagged `needs_vision` for the qwen3-vl fallback the caller owns; we do NOT guess text.

The output is deliberately raw text — the DISTILLER (Stage 3, opportunity_spec) turns it into bounded
contract-side facts. This module only fetches + extracts.

CLI:  doc_extract.py <url|path>            # fetch/extract, print a summary + head
"""

from __future__ import annotations

import io
import re
import sys
import zipfile
from xml.etree import ElementTree as ET

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122 Safari/537.36")

_MAX_BYTES = 30 * 1024 * 1024        # skip absurdly large files (a spec pack is KBs-to-low-MBs)
_XML_T = re.compile(r"</w:p>|</a:p>|</text:p>", re.I)   # paragraph breaks before we strip tags


def fetch(url: str, timeout: int = 30) -> bytes | None:
    """GET a pack file through the reactive guard (browser UA + stall/block/hard-host handling). None on
    failure. The guard fails fast on a stalled/blocked host and never hangs; a progressing download runs
    to completion. (timeout kept for signature compatibility; the guard owns the real, progress-based one.)"""
    from fetch_guard import guarded_get
    data, _meta = guarded_get(url, max_bytes=_MAX_BYTES)
    return data


def _guess_kind(data: bytes, hint: str | None) -> str:
    h = (hint or "").lower()
    if data[:4] == b"%PDF":
        return "pdf"
    if data[:2] == b"PK":                       # zip container: docx/xlsx/pptx or a real zip.
        # The Attachment URL carries no extension, so decide from the zip's INTERNAL structure (robust).
        try:
            names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
        except zipfile.BadZipFile:
            names = set()
        if "word/document.xml" in names:
            return "docx"
        if "xl/workbook.xml" in names or any(n.startswith("xl/") for n in names):
            return "xlsx"
        if any(n.startswith("ppt/") for n in names):
            return "pptx"
        if any(h.endswith(x) for x in (".docx", ".xlsx", ".pptx")):
            return h.rsplit(".", 1)[-1]
        return "zipx"                           # a genuine archive: recurse into members
    if data[:5] == b"{\\rtf":
        return "rtf"
    if data[:3] == b"\xd0\xcf\x11" or h.endswith((".doc", ".xls")):
        return "ole"                            # legacy .doc/.xls — no clean stdlib text path
    if h.endswith((".htm", ".html")) or data[:15].lower().lstrip().startswith(b"<!doctype") or b"<html" in data[:200].lower():
        return "html"
    return "text"


def _pdf(data: bytes) -> dict:
    import fitz
    doc = fitz.open(stream=data, filetype="pdf")
    text = "".join(p.get_text() for p in doc)
    imgs = sum(len(p.get_images()) for p in doc)
    pages = doc.page_count or 1
    # scanned/image-only heuristic: little extractable text but images present -> needs vision/OCR
    needs_vision = bool(imgs) and len(text.strip()) < 60 * pages
    return {"text": text, "pages": pages, "method": "fitz", "needs_vision": needs_vision}


def _zip_xml_text(data: bytes, member_prefixes: tuple[str, ...]) -> str:
    """Text from the XML parts of an OOXML file (docx: word/document.xml; xlsx: xl/sharedStrings.xml).
    Insert paragraph breaks, then strip tags — good enough for the distiller (we want the words)."""
    out: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            if not name.startswith(member_prefixes) or not name.endswith(".xml"):
                continue
            raw = z.read(name).decode("utf-8", "ignore")
            raw = _XML_T.sub("\n", raw)
            try:
                text = "".join(ET.fromstring(re.sub(r"\sxmlns(:\w+)?=\"[^\"]*\"", "", raw)).itertext())
            except ET.ParseError:
                text = re.sub(r"<[^>]+>", "", raw)   # malformed: crude strip
            out.append(text)
    return "\n".join(out)


def _docx(data: bytes) -> dict:
    return {"text": _zip_xml_text(data, ("word/",)), "method": "docx-zip", "needs_vision": False}


def _xlsx(data: bytes) -> dict:
    # sharedStrings holds the TEXT cells (headers, requirement labels, what is being priced) — the signal.
    # Worksheet parts are mostly numbers/formulas (noise for the distiller), so we skip them.
    return {"text": _zip_xml_text(data, ("xl/sharedStrings",)), "method": "xlsx-zip", "needs_vision": False}


def _html(data: bytes) -> dict:
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", data.decode("utf-8", "ignore"))
    t = re.sub(r"<[^>]+>", " ", t)
    return {"text": re.sub(r"\s+\n", "\n", re.sub(r"[ \t]+", " ", t)), "method": "html-strip",
            "needs_vision": False}


def extract(data: bytes, hint: str | None = None) -> dict:
    """bytes -> {text, method, needs_vision, pages?, error?}. Never raises — an unsupported/broken file
    returns empty text with a reason, so a pack with one bad doc still yields the rest."""
    if not data:
        return {"text": "", "method": None, "needs_vision": False, "error": "empty"}
    kind = _guess_kind(data, hint)
    try:
        if kind == "pdf":
            return _pdf(data)
        if kind == "docx":
            return _docx(data)
        if kind == "xlsx":
            return _xlsx(data)
        if kind == "html":
            return _html(data)
        if kind == "zipx":
            parts, vision = [], False
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for name in z.namelist()[:40]:
                    if name.endswith("/"):
                        continue
                    sub = extract(z.read(name), name)
                    if sub.get("text"):
                        parts.append(f"--- {name} ---\n{sub['text']}")
                    vision = vision or sub.get("needs_vision", False)
            return {"text": "\n\n".join(parts), "method": "zip", "needs_vision": vision}
        if kind in ("ole", "rtf"):
            # no clean stdlib path; hand back a flag so the caller can route to vision/convert if it cares
            return {"text": "", "method": kind, "needs_vision": kind == "ole", "error": f"unsupported:{kind}"}
        return {"text": data.decode("utf-8", "ignore"), "method": "text", "needs_vision": False}
    except Exception as exc:
        return {"text": "", "method": kind, "needs_vision": False, "error": f"{type(exc).__name__}:{exc}"[:120]}


def fetch_and_extract(url: str) -> dict:
    data = fetch(url)
    if data is None:
        return {"text": "", "method": None, "needs_vision": False, "error": "download_failed", "url": url}
    out = extract(data, url)
    out["url"] = url
    out["bytes"] = len(data)
    return out


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: doc_extract.py <url|path>", file=sys.stderr)
        return 2
    src = sys.argv[1]
    data = fetch(src) if src.startswith("http") else open(src, "rb").read()
    out = extract(data or b"", src)
    text = out.get("text") or ""
    print({k: v for k, v in out.items() if k != "text"}, "bytes=", len(data or b""),
          "text_chars=", len(text))
    print("--- first 500 chars ---")
    print(text[:500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

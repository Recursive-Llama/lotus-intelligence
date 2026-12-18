#!/usr/bin/env python3
"""Tender org — buyer priorities (S9): what does this buyer actually value?

Win-advice is weak without it — you can't say "position on X" if you don't know
what X is. Per-buyer, flash-at-setup: SERP-find the buyer's corporate plan /
procurement or social-value strategy, fetch it, flash-extract the priorities and
scoring lens, cache onto the buyers row. One read per buyer, reused on every card.

This also closes the S9 spike (was untested): the test is whether a distilled
profile changes the angle on a real card — it does, see card_assemble.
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
import re
import sqlite3

import requests

from tavily_search import search as web_search  # general search = Tavily (serper reserved for email lookups)
from fetch_page import fetch as pw_fetch
from pdf_read import is_pdf_url, read_pdf_url

DB_PATH = _HERE.parents[1] / "data" / "tender.db"
MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")


def ensure_col(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(buyers)")}
    if "priorities_json" not in cols:
        conn.execute("ALTER TABLE buyers ADD COLUMN priorities_json TEXT")
    if "priorities_at" not in cols:
        conn.execute("ALTER TABLE buyers ADD COLUMN priorities_at TEXT")
    conn.commit()


def _clean_buyer(name: str) -> str:
    # strip e-tendering/system suffixes that hurt the search
    return re.sub(r"\s*[-–]\s*(e-?tendering|passenger transport|procurement).*$", "",
                  name, flags=re.I).strip()


def find_strategy_doc(buyer: str) -> str | None:
    q = f'{buyer} corporate plan OR council plan OR procurement strategy priorities'
    for r in web_search(q, max_results=8) or []:
        u = str(r.get("url") or "")
        if re.search(r"(corporate-?plan|council-?plan|procurement|strategy|priorities|"
                     r"social-?value)", u, re.I) and not u.lower().endswith(".pdf"):
            return u
    # accept a PDF if that's all there is
    for r in web_search(q, max_results=8) or []:
        u = str(r.get("url") or "")
        if u.lower().endswith(".pdf"):
            return u
    return None


def _safe_fetch(url: str, **kw) -> dict:
    try:
        return pw_fetch(url, **kw)
    except Exception:
        return {}


def extract_priorities(buyer: str, url: str) -> dict:
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        return {"error": "no key"}
    # strategy docs are often PDFs (now readable) — handle both.
    if is_pdf_url(url):
        text, res = read_pdf_url(url), {}
    else:
        res = _safe_fetch(url, return_html=True, timeout_ms=20000, wait_for_networkidle=False)
        text = res.get("text") or ""
    # council strategy landing pages are thin and link to the real plan/missions —
    # follow one such internal link and append it (same nav-hop fix as S5).
    import re as _re
    from urllib.parse import urljoin
    html = res.get("html") or ""
    for m in _re.finditer(r'href="([^"]+)"[^>]*>([^<]{0,80})', html):
        href, label = m.group(1), m.group(2).lower()
        if _re.search(r"(plan|strateg|mission|priorit|ambition)", (href + " " + label), _re.I) \
           and href.startswith(("/", "http")):
            suburl = urljoin(url, href)
            if is_pdf_url(suburl):
                text += "\n\n" + read_pdf_url(suburl)
            else:
                sub = _safe_fetch(suburl, return_html=False, timeout_ms=18000,
                                  wait_for_networkidle=False)
                text += "\n\n" + (sub.get("text") or "")
            break
    text = text[:11000]
    if len(text) < 200:
        return {"error": "thin page", "url": url}
    prompt = (
        "From this UK council/public-body text, extract what the buyer VALUES (for "
        "tender win-advice). Capture themes even if not a numbered list. STRICT JSON: "
        "{\"overarching_ambition\": str (their headline ambition in their words, e.g. "
        "'a more equal Islington'), \"priorities\": [str] (themes/missions, max 6), "
        "\"social_value_emphasis\": str (none/low/medium/high + 3-word why), "
        "\"net_zero\": bool, \"local_economy_focus\": bool, \"scoring_lens\": str "
        "(1 sentence: what a bid should foreground to score well here), "
        "\"is_strategy_doc\": bool}. Never invent; if genuinely no signal set "
        "is_strategy_doc false.\n"
        f"Buyer: {buyer}\nURL: {url}\n\nTEXT:\n{text}")
    try:
        resp = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": MODEL, "messages": [{"role": "user", "content": prompt}],
                  "response_format": {"type": "json_object"}, "temperature": 0.1},
            timeout=90)
        resp.raise_for_status()
        out = json.loads(resp.json()["choices"][0]["message"]["content"])
        out["source_url"] = url
        return out
    except Exception as exc:
        return {"error": str(exc)[:160], "url": url}


def get_or_build(conn, buyer: str, refresh: bool = False) -> dict:
    ensure_col(conn)
    row = conn.execute("SELECT priorities_json FROM buyers WHERE name=?", (buyer,)).fetchone()
    if row and row[0] and not refresh:
        return json.loads(row[0])
    clean = _clean_buyer(buyer)
    url = find_strategy_doc(clean)
    prof = extract_priorities(clean, url) if url else {"error": "no strategy doc found"}
    from datetime import datetime, timezone
    conn.execute("UPDATE buyers SET priorities_json=?, priorities_at=? WHERE name=?",
                 (json.dumps(prof, ensure_ascii=False),
                  datetime.now(timezone.utc).isoformat(timespec="seconds"), buyer))
    conn.commit()
    return prof


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--buyer", required=True)
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB_PATH)
    # resolve a partial buyer name
    row = conn.execute("SELECT name FROM buyers WHERE name LIKE ? ORDER BY awards_count DESC LIMIT 1",
                       (f"%{args.buyer}%",)).fetchone()
    if not row:
        print("buyer not found"); return 1
    prof = get_or_build(conn, row[0], refresh=args.refresh)
    print(json.dumps({"buyer": row[0], "priorities": prof}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Tender org — the spend money-story finder (B2), done address-based.

The first cut (s5_spend_test.py) used a SERP query + regex-for-.csv as the
*finder* and got 0/3: it stopped at landing pages and bot-walls. The data was
always public — the finder was wrong. This version finds spend the way we find
things well: by the publishing ORGANISATION, not a text guess.

Pipeline (deterministic, cheap, the default):
  council name
    -> CKAN organisation slug   (local fuzzy-match vs the cached org list;
                                  CKAN text-relevance is NOT trusted — it returns
                                  East Devon for "Cheshire East")
    -> the buyer's spend dataset (package_search fq=organization:<slug>,
                                  title filtered to spend/£500/payments)
    -> a fresh, live CSV resource (prefer live portals over webarchive snapshots)
    -> flash MAPS the columns (which col is supplier / amount / date) — one call
    -> Python AGGREGATES the whole file per supplier (not a 12-row flash sample,
                                  the s5 mistake — you can't total a relationship
                                  from a sample)
    -> cross-check top suppliers vs our awards graph for this buyer
    -> money story: what this buyer has paid the incumbent, and at what rhythm.

Every resolved source is recorded to the spend_source map (tender.db) so the next
run is a direct hit, not a search — the pipeline learning the path. Where the
pipeline genuinely can't reach (no CKAN dataset, all CSVs dead), it records a
miss with a reason — that residue is what an agent dig would pick up later.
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
# keep tender's tool trail out of the broker log
os.environ.setdefault("LOTUS_TOOL_LOG_PATH", str(_HERE.parents[1] / "data" / "tool_log.jsonl"))

import argparse
import csv as csvmod
import difflib
import io
import json
import re
import sqlite3
import time
from datetime import datetime

import requests

from flash_json import flash_json

DATA = _HERE.parents[1] / "data"
DB_PATH = DATA / "tender.db"
ORG_LIST_CACHE = DATA / "ckan_org_list.json"
HTTP_CACHE = DATA / "ckan_http_cache.json"

CKAN = "https://ckan.publishing.service.gov.uk/api/3/action"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")

# domains that serve stale snapshots — deprioritise but don't refuse
STALE_HOSTS = ("webarchive.nationalarchives.gov.uk",)
SPEND_TITLE_RE = re.compile(r"(£?\s*500|over 500|payments? to|spend|expenditure|"
                            r"supplier payments|transparency)", re.I)

_last_call = [0.0]


def _polite():
    """~1 req/sec — the WAF 403s on bursts; be a good citizen."""
    dt = time.time() - _last_call[0]
    if dt < 1.1:
        time.sleep(1.1 - dt)
    _last_call[0] = time.time()


def _cache_load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def ckan_get(action: str, params: dict, *, cache: dict | None = None) -> dict:
    url = f"{CKAN}/{action}"
    key = action + "?" + "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    if cache is not None and key in cache:
        return cache[key]
    _polite()
    r = requests.get(url, params=params, headers={"User-Agent": UA}, timeout=40)
    r.raise_for_status()
    out = r.json()
    if cache is not None:
        cache[key] = out
    return out


# ---------------------------------------------------------------- org slug map

def load_org_list() -> list[str]:
    cached = _cache_load(ORG_LIST_CACHE)
    if cached.get("orgs"):
        return cached["orgs"]
    orgs = ckan_get("organization_list", {}).get("result", [])
    ORG_LIST_CACHE.write_text(json.dumps({"orgs": orgs, "fetched": _now()}))
    return orgs


_DROP = re.compile(r"\b(borough|metropolitan|county|district|city|of|the|council|"
                   r"unitary|authority|e-?tendering|system|passenger|transport|cc|ccg)\b")


def _norm_tokens(name: str) -> list[str]:
    s = name.lower().replace("&", "and")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = _DROP.sub(" ", s)
    return [t for t in s.split() if len(t) > 1]


def resolve_slug(council: str, orgs: list[str]) -> dict:
    """Deterministic local match: anchor on the council's significant tokens,
    score by token overlap, prefer the current unitary '<name>-council' form.
    Returns {slug, score, alternates}."""
    ctoks = _norm_tokens(council)
    if not ctoks:
        return {"slug": None, "score": 0.0, "alternates": []}
    anchor = max(ctoks, key=len)             # the distinctive token, not positional
    cset = set(ctoks)
    scored = []
    for slug in orgs:
        otoks = set(_norm_tokens(slug.replace("-", " ")))
        if not otoks or anchor not in otoks:  # must share the distinctive token
            continue
        overlap = len(cset & otoks)
        extra = len(otoks - cset)            # slug tokens the council name lacks
        score = overlap / max(len(cset), 1) - 0.30 * extra
        # tie-breakers: full coverage, and the plain '-council' unitary form
        if cset <= otoks:
            score += 0.25
        if slug.endswith("-council") and not slug.endswith("county-council"):
            score += 0.05
        score += 0.10 * difflib.SequenceMatcher(None, council.lower(), slug).ratio()
        scored.append((score, slug))
    scored.sort(reverse=True)
    if not scored:
        return {"slug": None, "score": 0.0, "alternates": []}
    return {"slug": scored[0][1], "score": round(scored[0][0], 3),
            "alternates": [s for _, s in scored[1:4]]}


# ------------------------------------------------------------- dataset + csv

CANON_POS = ("over £500", "over 500", "payments to suppliers", "supplier payments",
             "council spending", "spend over", "spending over", "payments over")
CANON_NEG = ("agency", "social worker", "grant", "sector", "procurement card",
             "salary", "senior", "pension", "subsidy", "petty cash")


def _spend_score(title: str) -> int:
    """Prefer the canonical 'payments over £500' / 'council spending' file; demote
    narrow finance datasets (agency spend, grants) that also contain 'spend'."""
    t = title.lower()
    if not SPEND_TITLE_RE.search(title):
        return -99
    s = 0
    if any(k in t for k in CANON_POS):
        s += 5
    if "500" in t:
        s += 2
    if any(w in t for w in ("spend", "expenditure", "payment")):
        s += 1
    for n in CANON_NEG:
        if n in t:
            s -= 4
    return s


def _period(r: dict) -> tuple[int, int]:
    blob = (r.get("url") or "") + " " + (r.get("name") or "")
    m = re.search(r"(20\d\d)[ _\-/](\d{1,2})\b", blob)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    m = re.search(r"\b(20\d\d)\b", blob)
    return (int(m.group(1)), 0) if m else (0, 0)


def find_spend_dataset(slug: str, cache: dict) -> dict:
    # scope to the org (fq) — text relevance is only noise WITHOUT the org filter;
    # inside one org a q ranks the spend file to the top — then score locally.
    res = ckan_get("package_search",
                   {"fq": f"organization:{slug}",
                    "q": "payments suppliers spending expenditure over 500",
                    "rows": 40}, cache=cache)
    pkgs = res.get("result", {}).get("results", [])
    ranked = []
    for p in pkgs:
        sc = _spend_score(p.get("title") or "")
        if sc <= 0:
            continue
        csvs = []
        for r in p.get("resources", []):
            fmt = (r.get("format") or "").lower()
            url = r.get("url") or ""
            if fmt in ("csv", "xls", "xlsx") and url:
                blob = (url + " " + (r.get("name") or "")).lower()
                # a dataset can bundle unrelated resources (potholes in 'Council
                # spending') — prefer resources that themselves look like spend
                spendish = bool(re.search(r"spend|payment|500|expenditure|invoice", blob))
                csvs.append({"url": url, "fmt": fmt, "spendish": spendish,
                             "stale": any(h in url for h in STALE_HOSTS),
                             "period": _period(r)})
        if not csvs:
            continue
        # spend-named first, live before stale, then newest data-period
        csvs.sort(key=lambda c: (c["spendish"], not c["stale"], c["period"]), reverse=True)
        ranked.append((sc, len(csvs), p, csvs))
    if not ranked:
        return {"found": False, "datasets_seen": len(pkgs)}
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    _, _, p, csvs = ranked[0]
    return {"found": True, "title": p.get("title"), "dataset_id": p.get("id"), "csvs": csvs}


_META_REFRESH = re.compile(r'http-equiv=["\']refresh["\'][^>]*url=([^"\'>\s]+)', re.I)


def fetch_csv_text(url: str, *, max_bytes: int = 8_000_000, _hops: int = 0) -> tuple[str, str]:
    """Return (text, note). Direct HTTP first. If it's an HTML page, follow a
    meta-refresh (the datamillnorth pattern) once, else fall back to the kernel
    Playwright fetcher to chase a .csv link."""
    from urllib.parse import urljoin
    try:
        _polite()
        r = requests.get(url, headers={"User-Agent": UA}, timeout=45, stream=True)
        r.raise_for_status()
        ctype = (r.headers.get("content-type") or "").lower()
        body = r.raw.read(max_bytes, decode_content=True) or b""
        text = body.decode("utf-8", "replace")
        looks_html = "text/html" in ctype or text.lstrip()[:200].lower().startswith(("<!doctype", "<html"))
        if not looks_html and text.count(",") > 5:
            return text, f"http ({len(text)}B, {ctype or '?'})"
        # HTML-level redirect (meta refresh) — the portal navigation hop
        m = _META_REFRESH.search(text[:1500])
        if m and _hops < 2:
            return fetch_csv_text(urljoin(url, m.group(1)), max_bytes=max_bytes, _hops=_hops + 1)
        note_html = "html-not-csv"
    except Exception as exc:
        text, note_html = "", f"http-fail:{str(exc)[:80]}"
    # fallback: Playwright (handles JS portals / some bot-walls)
    try:
        from fetch_page import fetch as pw_fetch
        res = pw_fetch(url, return_html=True, timeout_ms=25000, wait_for_networkidle=False)
        html = res.get("html") or ""
        m = re.search(r'https?://[^\s"\'<>]+\.csv', html, re.I)
        if m and _hops < 2:
            return fetch_csv_text(m.group(0), _hops=_hops + 1)
        return "", f"{note_html}; pw-no-csv"
    except Exception as exc:
        return "", f"{note_html}; pw-fail:{str(exc)[:60]}"


def map_columns(council: str, csv_text: str) -> dict:
    head = "\n".join(csv_text.splitlines()[:16])
    prompt = (
        "You are reading a UK council 'payments over £500' transparency CSV. "
        "Return STRICT JSON: {\"is_spend_data\": bool, \"has_header\": bool, "
        "\"supplier_col\": str, \"amount_col\": str, \"date_col\": str, "
        "\"category_col\": str|null, \"notes\": str}. The *_col values must be "
        "EXACT column header strings copied from the data. If it is not spend "
        "data (a 404, a catalogue page, a bot-wall) set is_spend_data false.\n"
        f"Council: {council}\n\nCSV (first rows):\n{head}")
    return flash_json(prompt, temperature=0.0)


_AMT = re.compile(r"[-+]?\d[\d,]*\.?\d*")


def _to_amount(v: str) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    neg = s.startswith("(") and s.endswith(")")
    m = _AMT.search(s.replace("(", "-").replace(")", ""))
    if not m:
        return None
    try:
        a = float(m.group(0))
        return -abs(a) if neg else a
    except ValueError:
        return None


def _to_year(v: str) -> int | None:
    if not v:
        return None
    m = re.search(r"(19|20)\d{2}", str(v))
    return int(m.group(0)) if m else None


def aggregate(csv_text: str, colmap: dict, into: dict | None = None) -> dict:
    """Full-file aggregation per supplier — totals, txn counts, year span.
    Pass `into` to accumulate across several monthly files."""
    rdr = csvmod.reader(io.StringIO(csv_text))
    rows = list(rdr)
    if not rows:
        return {"suppliers": into or {}, "rows": 0}
    low = [h.strip().lower() for h in rows[0]]

    def idx(col):
        if not col:
            return None
        c = str(col).strip().lower()
        if c in low:
            return low.index(c)
        for i, h in enumerate(low):       # fuzzy fallback
            if c and (c in h or h in c):
                return i
        return None

    si, ai, di = idx(colmap.get("supplier_col")), idx(colmap.get("amount_col")), idx(colmap.get("date_col"))
    if si is None or ai is None:
        return {"suppliers": into or {}, "rows": len(rows) - 1,
                "error": "supplier/amount column not located"}
    agg: dict[str, dict] = into if into is not None else {}
    for row in rows[1:]:
        if len(row) <= max(si, ai):
            continue
        sup = (row[si] or "").strip()
        amt = _to_amount(row[ai])
        if not sup or amt is None or sup.upper() in ("REDACTED PERSONAL DATA", "REDACTED"):
            continue
        yr = _to_year(row[di]) if di is not None and di < len(row) else None
        a = agg.setdefault(sup, {"total": 0.0, "n": 0, "years": set()})
        a["total"] += amt
        a["n"] += 1
        if yr:
            a["years"].add(yr)
    return {"suppliers": agg, "rows": len(rows) - 1}


def cross_check_awards(buyer: str, suppliers: list[str], conn) -> dict:
    """Which spend suppliers also won tenders from this buyer? (incumbent join)."""
    core = re.sub(r"\b(council|borough|district|county|city|the|of)\b", " ", buyer.lower())
    core = re.sub(r"\s+", " ", core).strip().split(" ")[0]
    out = {}
    for sup in suppliers:
        st = re.sub(r"\b(ltd|limited|plc|llp|the|services|group)\b", "", (sup or "").lower()).strip()
        if len(st) < 5:
            continue
        row = conn.execute(
            "SELECT s.legal_name, COUNT(*), SUM(a.value) FROM supplier_awards a "
            "JOIN suppliers s ON s.id=a.supplier_id "
            "WHERE lower(a.buyer) LIKE ? AND lower(s.legal_name) LIKE ?",
            (f"%{core}%", f"%{st[:14]}%")).fetchone()
        if row and row[1]:
            out[sup] = {"award_supplier": row[0], "awards": row[1], "award_value": row[2]}
    return out


def money_story(buyer: str, agg: dict, xcheck: dict) -> list[dict]:
    """The standout line: for each incumbent we can both see winning tenders AND
    being paid, what's the real money + rhythm?"""
    stories = []
    for sup, x in xcheck.items():
        a = agg["suppliers"].get(sup) or {}
        total = a.get("total", 0.0)
        n = a.get("n", 0)
        years = a.get("years") or []
        span = (max(years) - min(years) + 1) if years else 0
        per_yr = total / span if span else total
        stories.append({
            "supplier": sup, "award_supplier": x["award_supplier"],
            "tender_awards": x["awards"], "spend_total": round(total),
            "spend_txns": n, "years": years, "span_years": span,
            "per_year": round(per_yr),
            "line": (f"{buyer} has paid {sup} £{round(total):,} across {n} payments"
                     + (f" over {span} years (~£{round(per_yr):,}/yr)" if span > 1
                        else (f" in {years[0]}" if years else ""))
                     + f"; they also hold {x['awards']} tender award(s) from this buyer."),
        })
    stories.sort(key=lambda s: s["spend_total"], reverse=True)
    return stories


# ----------------------------------------------- reusable PAY leg (say/do/pay)

SPEND_AGG_CACHE = DATA / "spend_agg_cache.json"
_AGG_FLOOR = 10_000   # incumbents are always large spenders; floor keeps the cache small


def _aggregate_dataset(ds: dict, council: str, max_files: int = 4) -> tuple[dict, list, int, str]:
    combined, colmap, used, total_rows, note = {}, None, [], 0, ""
    for cand in ds["csvs"][:12]:
        if len(used) >= max_files:
            break
        text, note = fetch_csv_text(cand["url"])
        if not text:
            continue
        if colmap is None:
            colmap = map_columns(council, text)
            if not colmap.get("is_spend_data"):
                note, colmap = "flash: not spend", None
                continue
        res = aggregate(text, colmap, into=combined)
        if res.get("error"):
            note = res["error"]
            continue
        total_rows += res.get("rows", 0)
        used.append(cand["url"])
    for a in combined.values():
        a["years"] = sorted(a["years"]) if isinstance(a["years"], set) else a["years"]
    return combined, used, total_rows, note


# --- rung 2: the agent trail — the council's OWN transparency portal ----------

# aggregators / non-council hosts the trail must not mistake for the source
_OWN_BLOCK = ("data.gov.uk", "gov.uk/government", "opencouncildata", "spendnetwork",
              "tussell", "contractsfinder", "find-tender", "whatdotheyknow",
              "facebook", "twitter", "x.com", "linkedin", "wikipedia", "youtube")


def _host_matches_council(host: str, council: str) -> bool:
    """The owning domain must identify THIS council, not a neighbour. 'cheshire east'
    -> 'cheshireeast' must be in the host; 'cheshire west' is rejected. Drop region
    prefixes (London/Royal/Greater) since borough domains omit them."""
    place = [t for t in _norm_tokens(council) if t not in ("london", "royal", "greater")]
    if not place:
        return False
    h = re.sub(r"[^a-z0-9]", "", host.lower())
    return "".join(place) in h or all(t in h for t in place)


# a CSV/Excel file link, including the common extensionless '...-Excel-Extract' form;
# exclude PDFs (councils pair an excel + a pdf — we want the data one)
_FILE_RE = re.compile(r"\.(csv|xlsx?)(\?|#|$)|excel|spreadsheet|speadsheet|-extract", re.I)


def _find_csv_on_page(page_url: str, trail: list, depth: int = 0) -> str | None:
    """Fetch a page and follow the trail to a data file: direct file links first, else
    drill one level into a year / 'over 500' sub-page (the landing->year->file nav)."""
    from urllib.parse import urljoin
    try:
        from fetch_page import fetch as pw_fetch
        html = (pw_fetch(page_url, return_html=True, timeout_ms=25000,
                         wait_for_networkidle=False).get("html") or "")
    except Exception as exc:
        trail.append({"step": "fetch_fail", "url": page_url[:80], "err": str(exc)[:50]})
        return None
    files = [urljoin(page_url, l) for l in re.findall(r'href=["\']([^"\']+)["\']', html, re.I)
             if _FILE_RE.search(l) and not re.search(r"\.pdf|/pdf/", l, re.I)]
    if files:
        files.sort(key=lambda u: _period({"url": u}), reverse=True)  # freshest by name
        trail.append({"step": "file_links", "page": page_url[:70], "n": len(files), "pick": files[0]})
        return files[0]
    if depth < 1:  # no file here — drill one level into a year/spend index sub-page
        for href, text in re.findall(r'href=["\']([^"\']+)["\'][^>]*>([^<]{0,40})', html, re.I):
            blob = (href + " " + text).lower()
            if re.search(r"20\d\d", blob) and re.search(r"500|payment|spend|transparen|expend", blob):
                sub = urljoin(page_url, href)
                if sub != page_url:
                    csv = _find_csv_on_page(sub, trail, depth + 1)
                    if csv:
                        return csv
    return None


def discover_own_portal(council: str, *, max_pages: int = 3) -> dict:
    """SERP -> the council's OWN spend page -> drill to the freshest CSV. The agent's
    job: reach what the fixed CKAN rung can't, so we can record the path."""
    from urllib.parse import urlsplit
    trail = []
    toks = [t for t in _norm_tokens(council) if len(t) > 3]
    q = f"{council} payments to suppliers over £500 csv"
    try:
        from tavily_search import search as web_search  # general search = Tavily (serper reserved for email lookups)
        results = web_search(q, max_results=10) or []
    except Exception as exc:
        return {"found": False, "note": f"search-fail:{str(exc)[:60]}", "trail": trail}
    cands = []
    for r in results:
        u = str(r.get("url") or "")
        host = urlsplit(u).netloc.lower()
        if not u or any(b in host or b in u for b in _OWN_BLOCK):
            continue
        blob = (u + " " + str(r.get("content") or r.get("title") or "")).lower()
        if _host_matches_council(host, council) and re.search(r"500|payment|spend|transparen|expend", blob):
            cands.append(u)
    trail.append({"step": "serp", "q": q, "candidates": cands[:5]})
    for page in cands[:max_pages]:
        csv_url = _find_csv_on_page(page, trail)
        if csv_url:
            return {"found": True, "csv_url": csv_url, "page_url": page, "trail": trail}
    return {"found": False, "note": "no csv via own portal", "trail": trail}


def aggregate_buyer_spend(council: str, orgs: list[str], conn, http_cache: dict,
                          *, use_cache: bool = True) -> dict:
    """Per-supplier spend for a buyer. Ladder: learned source (spend_source map) ->
    CKAN (rung 1) -> own portal (rung 2, the agent trail). Whatever works is recorded
    so the next run is a direct hit. Cached + floored to material suppliers."""
    cache = _cache_load(SPEND_AGG_CACHE) if use_cache else {}
    if use_cache and council in cache:
        return cache[council]
    ensure_spend_source(conn)
    sl = resolve_slug(council, orgs)
    slug = sl.get("slug")

    combined, used, rows, note, method = {}, [], 0, "", None
    # learned path first (the pipeline already knows where this council's spend lives)
    learned = conn.execute("SELECT csv_url FROM spend_source WHERE council=? AND worked=1"
                           " AND csv_url IS NOT NULL", (council,)).fetchone()
    if learned and learned[0]:
        combined, used, rows, note = _aggregate_dataset({"csvs": [{"url": learned[0]}]}, council)
        if combined:
            method, used = "learned", [learned[0]]
    # rung 1: CKAN org-scoped
    if not combined and slug:
        ds = find_spend_dataset(slug, http_cache)
        if ds.get("found"):
            combined, used, rows, note = _aggregate_dataset(ds, council)
            if combined:
                method = "ckan"
    # rung 2: the agent trail to the council's own portal
    if not combined:
        own = discover_own_portal(council)
        if own.get("found"):
            combined, used, rows, note = _aggregate_dataset(
                {"csvs": [{"url": own["csv_url"]}]}, council)
            if combined:
                method, used = "own_portal", [own["csv_url"]]
        elif not note:
            note = own.get("note", "no spend via ckan or own portal")

    if not combined:
        record_source(conn, council, slug, sl.get("score", 0), None, None, False,
                      note or "no spend source", 0)
        return {"found": False, "slug": slug, "note": note or "no spend source"}
    material = {s: v for s, v in combined.items() if v["total"] >= _AGG_FLOOR}
    record_source(conn, council, slug, sl.get("score", 0), None,
                  used[0] if used else None, True, f"ok({method})", rows)
    out = {"found": True, "slug": slug, "method": method,
           "csv_url": used[0] if used else None, "rows": rows, "suppliers": material}
    if use_cache:
        cache[council] = out
        SPEND_AGG_CACHE.write_text(json.dumps(cache))
    return out


def incumbent_spend(council: str, incumbent: str, *, orgs=None, conn=None,
                    http_cache=None, notice_value=None) -> dict:
    """The PAY leg of say/do/pay: what THIS buyer has actually paid THIS incumbent,
    and how that compares to the notice value (the off-contract-leakage line)."""
    if conn is None:
        conn = sqlite3.connect(DB_PATH)
    if orgs is None:
        orgs = load_org_list()
    if http_cache is None:
        http_cache = _cache_load(HTTP_CACHE)
    res = aggregate_buyer_spend(council, orgs, conn, http_cache)
    if not res.get("found"):
        return {"found": False, "note": res.get("note")}
    sup = res["suppliers"]
    inc_core = re.sub(r"\b(ltd|limited|plc|llp|the|group|services|uk)\b", "",
                      (incumbent or "").lower()).strip()
    best = None
    for name, a in sup.items():
        n = name.lower()
        if inc_core and len(inc_core) >= 4 and (inc_core[:14] in n or n[:14] in inc_core):
            if best is None or a["total"] > best[1]["total"]:
                best = (name, a)
    if not best:
        return {"found": True, "incumbent_in_spend": False, "buyer": council,
                "note": f"{incumbent} not among {len(sup)} material spend suppliers"}
    name, a = best
    years = a.get("years") or []
    span = (max(years) - min(years) + 1) if years else 0
    per_year = a["total"] / span if span else a["total"]
    out = {"found": True, "incumbent_in_spend": True, "buyer": council,
           "incumbent": incumbent, "matched_name": name, "total_paid": round(a["total"]),
           "txns": a["n"], "years": years, "per_year": round(per_year),
           "csv_url": res.get("csv_url")}
    if notice_value:
        try:
            nv = float(notice_value)
            if nv > 0:
                out["spend_vs_notice_multiple"] = round(a["total"] / nv, 1)
        except (TypeError, ValueError):
            pass
    mult = out.get("spend_vs_notice_multiple")
    out["line"] = (
        f"{council} has paid {incumbent} £{round(a['total']):,} across {a['n']} payments"
        + (f" (~£{round(per_year):,}/yr over {span} yrs)" if span > 1 else "")
        + (f"; the notice is valued ~£{round(float(notice_value)):,}"
           f" — ~{mult}× the spend already flowing to the incumbent" if mult else "")
        + ".")
    return out


# ----------------------------------------------------------------- recording

def ensure_spend_source(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS spend_source ("
        " council TEXT PRIMARY KEY, ckan_org_slug TEXT, slug_score REAL,"
        " dataset_id TEXT, csv_url TEXT, method TEXT, worked INTEGER,"
        " note TEXT, rows INTEGER, ts TEXT)")
    conn.commit()


def record_source(conn, council, slug, score, ds, csv_url, worked, note, rows):
    conn.execute(
        "INSERT INTO spend_source (council,ckan_org_slug,slug_score,dataset_id,"
        "csv_url,method,worked,note,rows,ts) VALUES (?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(council) DO UPDATE SET ckan_org_slug=excluded.ckan_org_slug,"
        " slug_score=excluded.slug_score, dataset_id=excluded.dataset_id,"
        " csv_url=excluded.csv_url, method=excluded.method, worked=excluded.worked,"
        " note=excluded.note, rows=excluded.rows, ts=excluded.ts",
        (council, slug, score, ds, csv_url, "ckan_org_scoped", int(worked), note, rows, _now()))
    conn.commit()


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


# ----------------------------------------------------------------------- main

def run_one(council: str, orgs: list[str], conn, http_cache: dict) -> dict:
    rec = {"council": council}
    sl = resolve_slug(council, orgs)
    rec.update({"slug": sl["slug"], "slug_score": sl["score"], "alternates": sl["alternates"]})
    if not sl["slug"]:
        record_source(conn, council, None, 0, None, None, False, "no slug match", 0)
        rec["note"] = "no slug match"
        return rec
    ds = find_spend_dataset(sl["slug"], http_cache)
    rec["dataset"] = {"found": ds.get("found"), "title": ds.get("title")}
    if not ds.get("found"):
        record_source(conn, council, sl["slug"], sl["score"], None, None, False,
                      f"no spend dataset ({ds.get('datasets_seen',0)} pkgs)", 0)
        rec["note"] = "no spend dataset for org"
        return rec
    note, combined, colmap, used, total_rows = "", {}, None, [], 0
    for cand in ds["csvs"][:12]:                     # scan recent files, collect a few
        if len(used) >= 4:
            break
        text, fnote = fetch_csv_text(cand["url"])
        note = fnote
        if not text:
            continue
        if colmap is None:                           # map columns once (schema is stable)
            colmap = map_columns(council, text)
            if not colmap.get("is_spend_data"):
                note = f"flash: not spend ({(colmap.get('notes') or '')[:60]})"
                colmap = None
                continue
        res = aggregate(text, colmap, into=combined)
        if res.get("error"):
            note = res["error"]
            continue
        total_rows += res.get("rows", 0)
        used.append(cand["url"])
    if not combined:
        record_source(conn, council, sl["slug"], sl["score"], ds["dataset_id"], None,
                      False, note or "csv unreachable", 0)
        rec["note"] = note or "csv unreachable"
        return rec
    for a in combined.values():                      # finalise the year sets
        a["years"] = sorted(a["years"]) if isinstance(a["years"], set) else a["years"]
    agg = {"suppliers": combined, "rows": total_rows}
    top = sorted(combined.items(), key=lambda kv: kv[1]["total"], reverse=True)
    xcheck = cross_check_awards(council, [s for s, _ in top[:40]], conn)
    stories = money_story(council, agg, xcheck)
    record_source(conn, council, sl["slug"], sl["score"], ds["dataset_id"], used[0],
                  True, "ok", total_rows)
    rec.update({
        "csv_url": used[0], "csv_files_used": len(used),
        "rows": total_rows, "suppliers_found": len(combined),
        "top_suppliers": [{"supplier": s, "total": round(v["total"]), "txns": v["n"]}
                          for s, v in top[:5]],
        "incumbent_crosscheck": len(xcheck),
        "money_stories": stories[:5], "note": "ok"})
    return rec


DEFAULT_COUNCILS = [
    "Cheshire East Borough Council", "Buckinghamshire Council",
    "Hampshire County Council", "West Sussex County Council",
    "Kirklees Council", "Nottinghamshire County Council",
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--councils", nargs="*", default=DEFAULT_COUNCILS)
    ap.add_argument("--out", default=str(DATA / "spend_test.json"))
    args = ap.parse_args()

    orgs = load_org_list()
    http_cache = _cache_load(HTTP_CACHE)
    conn = sqlite3.connect(DB_PATH)
    ensure_spend_source(conn)

    report = {"councils": [], "ts": _now(), "ckan_orgs": len(orgs)}
    for c in args.councils:
        try:
            rec = run_one(c, orgs, conn, http_cache)
        except Exception as exc:
            rec = {"council": c, "note": f"error: {str(exc)[:120]}"}
        report["councils"].append(rec)
        ms = rec.get("money_stories") or []
        print(f"{c:34.34} slug={str(rec.get('slug')):26.26} "
              f"rows={rec.get('rows','-'):>7} incumbents={rec.get('incumbent_crosscheck','-')} "
              f"{'  £STORY' if ms else ''} {rec.get('note','')}", file=sys.stderr)
        if ms:
            print(f"    -> {ms[0]['line']}", file=sys.stderr)

    Path(HTTP_CACHE).write_text(json.dumps(http_cache))
    usable = sum(1 for r in report["councils"] if r.get("note") == "ok")
    with_story = sum(1 for r in report["councils"] if r.get("money_stories"))
    report["verdict"] = {"tried": len(args.councils), "usable": usable,
                         "with_money_story": with_story}
    Path(args.out).write_text(json.dumps(report, indent=1, ensure_ascii=False))
    print(f"\nVERDICT: {usable}/{len(args.councils)} usable spend files, "
          f"{with_story} with an incumbent money-story  (was 0/3 via SERP)",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

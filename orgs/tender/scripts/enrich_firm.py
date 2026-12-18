#!/usr/bin/env python3
"""Tender org — matched-firm enrichment (contacts + understanding).

For each firm matched to a live notice: resolve the real website, fetch the
pages that show who they are (about/team/case studies/services), extract
contact evidence (kernel contact_enrichment — same floor as broker: anchored
pattern evidence only), discover the email convention via the SERP channel,
and produce a capability read (slim openrouter call) that feeds the card's
why-you and compliance pointers. Consultant input, not an alert: the output
is "can we show we understand them", not just "can we reach them".

Calibration batch first (the 5 T5 card firms). Writes one JSON per firm to
orgs/tender/data/firm_enrichment/<slug>.json. Dry, idempotent, re-run safe.
"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
KERNEL = _HERE.parents[3] / "kernel"
ORG_ROOT = _HERE.parents[1]
sys.path.insert(0, str(KERNEL))

import os
os.environ.setdefault("LOTUS_ROOT", str(ORG_ROOT))
os.environ.setdefault("LOTUS_DATA_DIR", str(ORG_ROOT / "data"))

import argparse
import hashlib
import json
import re
import time
import unicodedata
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.request import Request, urlopen
from xml.etree import ElementTree

import requests

from contact_enrichment import (
    extract_contact_details,
    find_domain_email_pattern,
    generate_candidate_email,
    infer_domain_email_pattern,
    link_emails_to_people,
    normalise_domain,
    plausible_contact_email,
    registrable_domain,
    same_registrable_domain,
)
from serp_search import SerpSearchError, email_pattern_search, search as google_search
from tavily_search import search as tavily_search
from fetch_page import fetch as _pw_fetch
from flash_json import flash_json

try:
    from ch_client import CHClient
except Exception:  # pragma: no cover
    CHClient = None  # type: ignore

OUT_DIR = ORG_ROOT / "data" / "firm_enrichment"
DB_PATH = ORG_ROOT / "data" / "tender.db"

# Companies House gives us authoritative directors + registered office for any CRN
# we resolved off the awards feed — a far stronger contact floor than scraping a
# (often team-page-less) website, and the registered postcode confirms we matched
# the right company. This is the "use what we have" fix: 82% of firms carry a CRN.
_CH_CLIENT = None
_DIRECTOR_ROLES = ("director", "member", "designated-member", "partner", "secretary")


def _ch() -> "CHClient | None":
    global _CH_CLIENT
    if _CH_CLIENT is None and CHClient and os.environ.get("COMPANIES_HOUSE_API_KEY"):
        try:
            _CH_CLIENT = CHClient(min_interval=0.4)
        except Exception:
            _CH_CLIENT = None
    return _CH_CLIENT


_HONORIFICS = {"dr", "mr", "mrs", "ms", "miss", "prof", "sir", "dame", "rev",
               "lord", "lady", "hon", "the"}

# CH accounts filing regime -> size band. micro/small/medium are STATUTORY size-based
# regimes (micro <£632k turnover/<10 staff; small <£10.2m/<50; medium <£36m/<250) and
# map cleanly. 'full'/'group' mean full statutory accounts — required for large, but a
# small firm CAN file full voluntarily, so 'full' is large-LEANING at lower confidence
# (pair with award value_band to firm up); 'group' is a consolidated group = large.
# This is the authoritative size signal that replaces the OCDS self-declared `scale`
# flag (sparse, per-notice inconsistent) for ICP + buyer scale_mix.
_SIZE_BAND: dict[str, tuple[str, str]] = {
    "micro-entity": ("micro", "high"),
    "small": ("small", "high"),
    "total-exemption-small": ("small", "high"),
    "total-exemption-full": ("small", "medium"),
    "unaudited-abridged": ("small", "medium"),
    "audited-abridged": ("small", "medium"),
    "audit-exemption-subsidiary": ("small", "low"),
    "partial-exemption": ("small", "low"),
    "medium": ("medium", "high"),
    "full": ("large", "low"),
    "group": ("large", "high"),
    "dormant": ("dormant", "high"),
}


def size_from_profile(prof: dict[str, Any]) -> dict[str, Any]:
    """Derive the size band from a CH company profile. One source of truth, reused by
    ch_firm_facts (which already holds the profile) and the size backfill."""
    acc = prof.get("accounts") or {}
    cat = acc.get("accounting_category") or (acc.get("last_accounts") or {}).get("type")
    cat = (str(cat).strip().lower() if cat else None)
    band, conf = _SIZE_BAND.get(cat or "", (None, None))
    return {"accounts_type": cat, "size_band": band, "size_confidence": conf}


def _format_officer_name(raw: str) -> str:
    """CH returns 'SMITH, John David, Dr' — flip to 'John David Smith', drop the
    honorific/title segments (they corrupt email-pattern generation)."""
    parts = [p.strip() for p in (raw or "").split(",")]
    if len(parts) >= 2:
        raw = f"{parts[1]} {parts[0]}"  # forenames + surname; ignore title segments
    words = [w for w in re.split(r"[^A-Za-z'-]+", raw) if w and w.lower() not in _HONORIFICS]
    return " ".join(w.capitalize() for w in words)


def ch_firm_facts(crn: str) -> dict[str, Any]:
    """Registered office (postcode confirm), SIC (capability), active directors."""
    client = _ch()
    if not client or not crn:
        return {}
    facts: dict[str, Any] = {"crn": crn}
    try:
        prof = client.company_profile(crn) or {}
        ro = prof.get("registered_office_address") or {}
        facts["registered_postcode"] = re.sub(r"\s+", "", (ro.get("postal_code") or "")).upper()
        facts["registered_town"] = ro.get("locality") or ""
        facts["sic"] = prof.get("sic_codes") or []
        facts["company_status"] = prof.get("company_status")
        facts["ch_name"] = prof.get("company_name")
        facts.update(size_from_profile(prof))  # authoritative size band (no extra call)
    except Exception as exc:
        facts["profile_error"] = str(exc)[:120]
    try:
        data = client.get(f"/company/{crn}/officers", {"items_per_page": 35})
        officers = []
        for i in data.get("items") or []:
            if i.get("resigned_on"):
                continue
            role = (i.get("officer_role") or "").lower()
            if not any(r in role for r in _DIRECTOR_ROLES):
                continue
            nm = _format_officer_name(i.get("name") or "")
            if nm:
                officers.append({"name": nm, "role": i.get("officer_role") or "director",
                                 "source": "companies_house"})
        facts["officers"] = officers[:8]
    except Exception as exc:
        facts["officers_error"] = str(exc)[:120]
    return facts


def ch_financial_stress(crn: str) -> dict:
    """Incumbent financial-vulnerability read for the displacement thesis (B3) —
    reuses the same CH machinery the broker org uses: company status, overdue
    accounts, and the charges register (outstanding secured debt + NEW borrowing).
    'Filed late and took fresh secured borrowing while holding contracts in this
    category' is a real risk-reduction angle for a challenger."""
    client = _ch()
    if not client or not crn:
        return {}
    from datetime import date
    out: dict[str, Any] = {"crn": crn}
    signals: list[str] = []
    try:
        prof = client.company_profile(crn) or {}
        out["company_status"] = prof.get("company_status")
        if prof.get("company_status") and prof["company_status"] != "active":
            signals.append(f"company status: {prof['company_status']}")
        acc = prof.get("accounts") or {}
        overdue = bool(acc.get("overdue") or (acc.get("next_accounts") or {}).get("overdue"))
        out["accounts_overdue"] = overdue
        out["last_accounts_to"] = (acc.get("last_accounts") or {}).get("made_up_to")
        if overdue:
            signals.append("accounts overdue at Companies House")
    except Exception as exc:
        out["profile_error"] = str(exc)[:100]
    try:
        items, total = client.company_charges_all(crn)
        outstanding = [c for c in items if c.get("status") == "outstanding"]
        out["charges_outstanding"] = len(outstanding)
        cutoff = date(date.today().year - 1, date.today().month, 1).isoformat()
        recent = [c for c in outstanding if (c.get("created_on") or "") >= cutoff]
        out["recent_secured_borrowing"] = len(recent)
        if recent:
            signals.append(f"{len(recent)} new secured charge(s) in the last year")
        if len(outstanding) >= 3:
            signals.append(f"{len(outstanding)} outstanding charges (high secured-debt load)")
    except Exception as exc:
        out["charges_error"] = str(exc)[:100]
    out["stress_signals"] = signals
    out["has_stress"] = bool(signals)
    return out

# Domains that are never the firm's own site (mirrors broker resolver intent).
DIRECTORY_DOMAINS = {
    "linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com",
    "find-and-update.company-information.service.gov.uk", "endole.co.uk",
    "companycheck.co.uk", "checkcompany.co.uk", "globaldatabase.com",
    "wheree.com", "yell.com", "bark.com", "trustpilot.com", "glassdoor.co.uk",
    "find-tender.service.gov.uk", "contractsfinder.service.gov.uk",
    "gov.uk", "wikipedia.org", "dnb.com", "zoominfo.com", "rocketreach.co",
    "cqc.org.uk", "tracxn.com", "craft.co", "datanyze.com", "opencorporates.com",
    "kompass.com", "dsptoolkit.nhs.uk", "192.com", "cylex-uk.co.uk",
    "bloomberg.com", "crunchbase.com", "checkatrade.com", "indeed.com",
    "ico.org.uk", "neverbounce.com", "yelp.com", "mybuilder.com",
    "approvedbusiness.co.uk", "property-care.org",
    # Content platforms and market-data sites. A page ON these can carry the
    # target's name in its title -- a YouTube video titled "Penumbra ..." is
    # what confirmed youtube.com as a Scottish charity's website on 2026-07-25.
    "youtube.com", "youtu.be", "vimeo.com", "reddit.com", "medium.com",
    "investing.com", "fintel.io", "marketscreener.com", "stocktwits.com",
    "tiktok.com", "pinterest.com", "slideshare.net", "scribd.com",
    "companiesintheuk.co.uk", "bizdb.co.uk", "solocheck.ie",
}

# AUTO-LEARNING directory blocklist (Bruce): a candidate domain that appears for >=_LEARN_THRESHOLD DIFFERENT
# firms is almost certainly a directory (a real firm's site is unique to it). Frequency is persisted so the
# blocklist builds itself over time. When a domain NEWLY crosses the threshold, _record returns it so a
# maintenance pass can re-resolve firms that previously picked it (re-look: maybe the real site surfaces now).
_LEARNED_DIR_PATH = _HERE.parent.parent / "data" / "learned_directories.json"
_LEARNED_IDENTITY_PATH = _HERE.parent.parent / "data" / "learned_identity_outcomes.json"
_LEARN_THRESHOLD = 3
_OWN_SITE_GENERIC_TOKENS = {
    "ltd", "limited", "plc", "llp", "the", "and", "of", "for", "uk",
    "care", "health", "group", "services", "service", "solutions",
    "support", "community", "centre",
}


def _load_learned() -> dict:
    try:
        return json.loads(_LEARNED_DIR_PATH.read_text())
    except Exception:
        return {}


def _learned_directories() -> set:
    """Domains seen as a candidate for >= _LEARN_THRESHOLD different firms — auto-blocklisted directories."""
    return {d for d, firms in _load_learned().items() if len(set(firms)) >= _LEARN_THRESHOLD}


def _record_candidate_domains(firm_key, results) -> list:
    """Track which candidate domains appear for which firms; return any that NEWLY hit the threshold."""
    if not firm_key:
        return []
    data = _load_learned()
    newly = []
    for r in (results or []):
        dom = normalise_domain(str(r.get("url") or ""))
        if not dom or any(dom == d or dom.endswith("." + d) for d in DIRECTORY_DOMAINS):
            continue
        firms = data.setdefault(dom, [])
        before = len(set(firms))
        if str(firm_key) not in firms:
            firms.append(str(firm_key))
        if before < _LEARN_THRESHOLD <= len(set(firms)):
            newly.append(dom)
    try:
        _LEARNED_DIR_PATH.parent.mkdir(parents=True, exist_ok=True)
        _LEARNED_DIR_PATH.write_text(json.dumps(data, indent=1, sort_keys=True))   # human-readable, easy to eyeball
    except Exception:
        pass
    if newly:                                  # VISIBLE: log every auto-block so a bad one is easy to spot/undo
        try:
            import time
            with (_LEARNED_DIR_PATH.parent / "blocklist_events.log").open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M')}  auto-blocklisted (>= {_LEARN_THRESHOLD} firms): "
                         + ", ".join(newly) + "\n")
        except Exception:
            pass
    return newly


def _identity_firm_key(firm_key: Any) -> str:
    return re.sub(r"\s+", " ", str(firm_key or "").strip()).casefold()


def _load_learned_identity() -> dict[str, Any]:
    """Read the small, reviewable per-firm companion to the directory store."""
    try:
        data = json.loads(_LEARNED_IDENTITY_PATH.read_text())
        return data if isinstance(data, dict) and isinstance(data.get("firms"), dict) else {"firms": {}}
    except Exception:
        return {"firms": {}}


def _learned_identity(firm_key: Any) -> dict[str, Any]:
    return _load_learned_identity()["firms"].get(_identity_firm_key(firm_key), {})


def _record_identity_outcome(
    firm_key: Any, *, confirmed: Mapping[str, Any] | None = None,
    postcode: str | None = None, rejected: Mapping[str, str] | None = None,
) -> None:
    """Persist deterministic resolution memory; it is a review log, not a model."""
    key = _identity_firm_key(firm_key)
    if not key:
        return
    data = _load_learned_identity()
    entry = data["firms"].setdefault(key, {})
    if confirmed:
        domain = normalise_domain(str(confirmed.get("url") or ""))
        if domain:
            entry["confirmed"] = {
                "domain": domain,
                "basis": str(confirmed.get("confirmation_basis") or "owner_identity"),
                "anchor": str(confirmed.get("identity_anchor") or "owner_identity"),
                "postcode": re.sub(r"\s+", "", str(postcode or "")).upper() or None,
            }
    if rejected:
        entries = entry.setdefault("rejected", {})
        for domain, reason in sorted(rejected.items()):
            if domain and reason:
                entries[domain] = reason
    try:
        _LEARNED_IDENTITY_PATH.parent.mkdir(parents=True, exist_ok=True)
        _LEARNED_IDENTITY_PATH.write_text(json.dumps(data, indent=1, sort_keys=True))
    except Exception:
        pass


# These scores choose where to LOOK first. They never decide whether a capability
# exists: only page evidence interpreted below can do that. Capability/work pages
# deliberately outrank contact/corporate pages so the latter cannot crowd the
# former out again.
PAGE_ROLE_HINTS: tuple[tuple[str, int, str], ...] = (
    ("case-stud", 120, "case_studies"),
    ("our-work", 115, "case_studies"),
    ("portfolio", 110, "case_studies"),
    ("project", 105, "case_studies"),
    ("services", 100, "services"),
    ("what-we-do", 95, "services"),
    ("solutions", 90, "services"),
    ("capabilities", 90, "services"),
    ("accredit", 88, "credentials"),
    ("certif", 88, "credentials"),
    ("framework", 86, "credentials"),
    ("sector", 80, "sectors"),
    ("industr", 78, "sectors"),
    ("markets", 75, "sectors"),
    ("clients", 72, "case_studies"),
    # Who runs the organisation is a first-class answer, not a leftover. These
    # deliberately outrank contact/about: a contact page gives a switchboard,
    # while a leadership page gives a named person with a job title, which is
    # what a route into the organisation actually needs.
    ("leadership", 70, "people"),
    ("our-people", 70, "people"),
    ("management", 68, "people"),
    ("board", 68, "people"),
    ("trustee", 66, "people"),
    ("directors", 66, "people"),
    ("meet-the", 66, "people"),
    ("team", 66, "people"),
    ("people", 66, "people"),
    ("locations", 62, "locations"),
    ("offices", 62, "locations"),
    ("about", 55, "about"),
    ("who-we-are", 55, "about"),
    ("contact", 45, "contact"),
    ("news", 20, "news"),
    ("insights", 18, "news"),
)

# Backward-compatible name for callers/tests that imported the old constant.
ROLE_LINK_HINTS = tuple(hint for hint, _score, _role in PAGE_ROLE_HINTS)

_SKIP_PAGE_SUFFIXES = {
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico", ".zip",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".mp4", ".mp3",
}
_DEFAULT_FETCH_SAFETY_MAX = 24
_MIN_RELEVANT_PAGE_SCORE = 38

UA = {"User-Agent": "Mozilla/5.0 (compatible; LotusIntelligence/1.0; +https://lotusintelligence.co.uk)"}


def _slug(name: str) -> str:
    n = unicodedata.normalize("NFKD", name.lower())
    return re.sub(r"[^a-z0-9]+", "-", n).strip("-")[:60]


def _name_tokens(name: str) -> set[str]:
    stop = {"ltd", "limited", "plc", "llp", "uk", "group", "the", "and", "of", "services", "service"}
    return {t for t in re.split(r"[^a-z0-9]+", name.lower()) if len(t) > 2 and t not in stop}


def fetch(url: str, timeout_s: int = 15) -> dict[str, Any]:
    """Fetch a firm page via the shared Playwright fetcher (stealth + JS render +
    WAF bypass) — the same web pass the broker pipeline uses. Plain requests gets
    Cloudflare-blocked on a large share of UK SME sites and silently returns
    nothing, which looks like 'no website' when the site is fine."""
    try:
        r = _pw_fetch(url, return_html=True, timeout_ms=timeout_s * 1000,
                      wait_for_networkidle=False)
        return {"url": url, "final_url": r.get("final_url") or url,
                "status": r.get("status") or 0, "html": r.get("html") or "",
                "text": r.get("text") or ""}
    except Exception as exc:
        return {"url": url, "final_url": url, "status": 0, "html": "", "error": str(exc)[:120]}


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[dict[str, str]] = []
        self._current: dict[str, Any] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self._current = {"href": href, "parts": []}

    def handle_data(self, data):
        if self._current is not None and data.strip():
            self._current["parts"].append(data.strip())

    def handle_endtag(self, tag):
        if tag == "a" and self._current is not None:
            self.links.append({
                "href": str(self._current["href"]),
                "anchor": re.sub(r"\s+", " ", " ".join(self._current["parts"])).strip(),
            })
            self._current = None


def _text_of(html: str, cap: int | None = None) -> str:
    text = re.sub(r"<(script|style|noscript)[\s\S]*?</\1>", " ", html, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:cap] if cap is not None else text


def _document_text(document: dict[str, Any]) -> str:
    """Prefer Playwright's rendered body text; fall back to complete cleaned HTML.

    There is intentionally no character cap here. Prompt-sized chunks are created
    later, and every chunk is processed.
    """
    text = str(document.get("text") or "").strip()
    return re.sub(r"\s+", " ", text) if text else _text_of(str(document.get("html") or ""))


def _canonical_page_url(url: str) -> str:
    parsed = urlparse(url)
    path = re.sub(r"/+", "/", parsed.path or "/")
    if path != "/":
        path = path.rstrip("/")
    return urlunparse((
        (parsed.scheme or "https").lower(),
        parsed.netloc.lower(),
        path,
        "",
        "",  # tracking/query variants are not separate evidence pages
        "",
    ))


def _page_role_score(url: str, anchor: str = "", opportunity_terms: list[str] | None = None) -> tuple[int, list[str]]:
    path = urlparse(url).path.lower()
    haystack = f"{path} {anchor}".lower()
    concept_haystack = re.sub(r"[^a-z0-9+]+", " ", haystack).strip()
    path_segments = {segment for segment in path.strip("/").split("/") if segment}
    score = 0
    reasons: list[str] = []
    if "service" in path_segments:
        score = 95
        reasons.append("services")
    for hint, weight, role in PAGE_ROLE_HINTS:
        if hint in haystack:
            if weight > score:
                score = weight
            if role not in reasons:
                reasons.append(role)
    hub_slug = path.strip("/").split("/")[-1]
    if hub_slug in {
        "services", "solutions", "capabilities", "sectors", "industries",
        "markets", "projects", "our-work", "case-studies", "portfolio",
        "accreditations", "certifications", "frameworks", "locations",
        "about", "about-us", "contact", "contact-us", "team", "people",
    }:
        score += 45
        reasons.append("hub_page")
    for term in opportunity_terms or []:
        term = term.strip().lower()
        if len(term) >= 4 and term in concept_haystack:
            score += 50
            reasons.append(f"opportunity:{term}")
    return score, reasons


def _opportunity_terms(requirements: list[str] | None) -> list[str]:
    stop = {
        "with", "from", "that", "this", "must", "will", "have", "provide",
        "services", "service", "contract", "supplier", "evidence", "experience",
        "support", "care", "work", "case", "study", "studies", "example",
        "examples", "report", "annual", "programme", "program", "action",
        "children", "adult", "direct", "delivery", "client", "company",
        "mental", "health", "unit", "community", "through", "gate",
        "release", "planning", "public", "system",
    }
    terms: list[str] = []
    for requirement in requirements or []:
        phrase = re.sub(r"\s+", " ", str(requirement).strip().lower())
        # Preserve compact concepts such as "forensic care" and "criminal
        # justice" before filtering their generic component words. Page routing
        # should match the concept, not let "care" make every care page relevant.
        if 1 < len(phrase.split()) <= 5 and phrase not in terms:
            terms.append(phrase)
        # The normalized phrase is the strongest retrieval unit. Retain only
        # non-generic component tokens as a fallback for short URL slugs.
        tokens = re.findall(r"[a-z0-9][a-z0-9+-]{3,}", str(requirement).lower())
        for term in tokens:
            if term not in stop and term not in terms:
                terms.append(term)
    return terms


def _llm_route_links(
    candidates: list[dict[str, str]],
    requirements: list[str] | None = None,
) -> list[dict[str, str]]:
    """Semantically route ambiguous navigation links; never extract facts here."""
    routed: list[dict[str, str]] = []
    allowed_roles = {
        "services", "case_studies", "credentials", "sectors", "locations",
        "about", "contact", "people",
    }
    # Navigation lists are small in normal sites. Batch long menus so no tail is
    # silently omitted and every direct/hub link can be considered.
    for offset in range(0, len(candidates), 80):
        batch = candidates[offset:offset + 80]
        labelled = [
            {
                "id": f"L{offset + index}",
                "url": item["url"],
                "anchor": item.get("anchor") or "",
            }
            for index, item in enumerate(batch)
        ]
        prompt = (
            "Route website navigation links for company research. This is only a page "
            "selection task, not fact extraction. Return STRICT JSON "
            "{\"decisions\":[{\"id\":\"L0\",\"relevant\":true,\"role\":\"services\","
            "\"reason\":\"short reason\"}]}. Relevant roles are services, case_studies, "
            "credentials, sectors, locations, about, contact, people. Mark privacy, terms, "
            "cookies, login, careers, generic news and shopping/admin links irrelevant. "
            "The reader is a public-sector buyer judging what this organisation DELIVERS "
            "and to whom. Supporter-facing pages are therefore irrelevant however "
            "prominent they are: donating, fundraising, legacy giving, volunteering and "
            "volunteer vacancies, membership, events, campaigns and appeals. A volunteer "
            "role is not a service. "
            "A link can be relevant even when its wording is not in a fixed keyword list. "
            f"Opportunity requirements, if any: {requirements or []}\n\n"
            f"LINKS:\n{json.dumps(labelled, ensure_ascii=False)}"
        )
        result = flash_json(
            prompt,
            model=os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash"),
            temperature=0.0,
            attempts=2,
            timeout=60,
            stage="firm_site_router",
        )
        by_id = {item["id"]: item for item in labelled}
        for decision in result.get("decisions") or []:
            if not isinstance(decision, dict) or not decision.get("relevant"):
                continue
            labelled_item = by_id.get(str(decision.get("id") or ""))
            role = str(decision.get("role") or "")
            if not labelled_item or role not in allowed_roles:
                continue
            original = batch[int(labelled_item["id"][1:]) - offset]
            routed.append({
                **original,
                "role": role,
                "routing_reason": str(decision.get("reason") or "")[:160],
            })
    return routed


def _parse_links(document: dict[str, Any], base: str) -> list[dict[str, str]]:
    parser = _LinkParser()
    try:
        parser.feed(str(document.get("html") or ""))
    except Exception:
        return []
    out: list[dict[str, str]] = []
    base_domain = normalise_domain(base)
    for link in parser.links:
        absolute = _canonical_page_url(urljoin(base, link["href"]))
        parsed = urlparse(absolute)
        if (
            parsed.scheme not in ("http", "https")
            or not same_registrable_domain(normalise_domain(absolute), base_domain)
            or Path(parsed.path.lower()).suffix in _SKIP_PAGE_SUFFIXES
        ):
            continue
        out.append({"url": absolute, "anchor": link["anchor"], "source": "page_link"})
    return out


def _sitemap_locations(website: str) -> list[str]:
    locations = [_canonical_page_url(urljoin(website, "/sitemap.xml"))]
    try:
        robots_url = _canonical_page_url(urljoin(website, "/robots.txt"))
        response = requests.get(robots_url, headers=UA, timeout=10)
        if response.ok:
            for location in re.findall(r"(?im)^\s*Sitemap:\s*(\S+)", response.text):
                location = _canonical_page_url(location)
                if location not in locations:
                    locations.append(location)
    except Exception:
        pass
    return locations


def _sitemap_page_urls(website: str) -> list[str]:
    """Read sitemap indexes to build a cheap site index before using Playwright.

    Safety bounds protect against malformed/infinite sitemap graphs, not ordinary
    website depth. Candidate URLs remain cheap; only relevant pages are rendered.
    """
    queue = _sitemap_locations(website)
    seen_maps: set[str] = set()
    page_urls: list[str] = []
    page_seen: set[str] = set()
    base_domain = normalise_domain(website)
    max_maps = int(os.environ.get("TENDER_SITE_MAX_SITEMAPS", "20"))
    max_urls = int(os.environ.get("TENDER_SITE_MAX_INDEX_URLS", "50000"))
    while queue and len(seen_maps) < max_maps and len(page_urls) < max_urls:
        sitemap_url = queue.pop(0)
        if sitemap_url in seen_maps:
            continue
        seen_maps.add(sitemap_url)
        try:
            response = requests.get(sitemap_url, headers=UA, timeout=12)
            if not response.ok or not response.content:
                continue
            root = ElementTree.fromstring(response.content)
        except Exception:
            continue
        locations = [
            (element.text or "").strip()
            for element in root.iter()
            if element.tag.rsplit("}", 1)[-1].lower() == "loc" and (element.text or "").strip()
        ]
        is_index = root.tag.rsplit("}", 1)[-1].lower() == "sitemapindex"
        for location in locations:
            canonical = _canonical_page_url(location)
            if not same_registrable_domain(normalise_domain(canonical), base_domain):
                continue
            if is_index or canonical.lower().endswith((".xml", ".xml.gz")):
                if canonical not in seen_maps and canonical not in queue:
                    queue.append(canonical)
            elif canonical not in page_seen:
                page_seen.add(canonical)
                page_urls.append(canonical)
    return page_urls


def valid_crn(crn: str) -> bool:
    """A well-formed UK company number: 8 digits, or 2 letters + 6 digits (SC/NI/OC/...). A
    malformed number (e.g. the 9-digit '017148525') is NOT a verified Companies House anchor."""
    c = (crn or "").strip().upper()
    return bool(re.fullmatch(r"\d{8}", c) or re.fullmatch(r"[A-Z]{2}\d{6}", c))


def resolve_website(firm_name: str, locality: str = "", crn: str | None = None,
                    postcode: str | None = None, *, charity_number: str | None = None,
                    record_candidate_domains: bool = True) -> dict[str, Any]:
    """Resolve a firm's website without trusting a name-only match.

    For an identity-anchored firm, try Tavily name+town, then Tavily
    name+postcode, then Oxylabs name+town. A result is accepted only when its
    page/homepage self-identifies as the target organisation and is not a
    multi-organisation listing. A CRN, registered postcode, or scheme-qualified
    charity number corroborates that owner identity; it never establishes it alone.
    """
    tokens = _name_tokens(firm_name)
    # Query without the legal suffix — "Ltd/Limited" drags registry/directory pages
    # up the ranking and the firm's own site rarely carries it (SeeAbility lesson).
    short_name = re.sub(r"\b(ltd|limited|plc|llp)\.?\b", "", firm_name, flags=re.I).strip(" ,")
    brand = next((t for t in re.split(r"[^a-z0-9]+", short_name.lower()) if len(t) > 2 and t != "the"), None)
    results: list[dict[str, Any]] = []
    pc_display = re.sub(
        r"^(.+?)([0-9][A-Z]{2})$",
        r"\1 \2",
        re.sub(r"\s+", "", (postcode or "")).upper(),
    ).strip()
    loc = (locality or "").strip()
    town_query = (
        f'"{short_name}" {loc} company website'
        if loc else f'"{short_name}" UK company website'
    )
    postcode_query = (
        f'"{firm_name.strip()}" "{pc_display}"'
        if pc_display else None
    )

    if crn or postcode or charity_number:
        confirmed = None
        # Ordered fallbacks: do not combine fields or result sets. Each stage gets
        # a chance to produce a fully validated company-owned site.
        tavily_queries = [town_query]
        if postcode_query and postcode_query != town_query:
            tavily_queries.append(postcode_query)
        for query in tavily_queries:
            try:
                stage_results = tavily_search(query, max_results=8) or []
            except Exception:  # Tavily exhaustion/network failure => next stage
                stage_results = []
            results.extend(stage_results)
            if record_candidate_domains:
                _record_candidate_domains(crn or firm_name, stage_results)
            blocked = DIRECTORY_DOMAINS | _learned_directories()
            stage_confirmed = _confirm_by_identity(
                stage_results, tokens, crn, postcode, charity_number, locality=loc, blocked=blocked,
                firm_key=(crn or firm_name) if record_candidate_domains else None,
            )
            if _identity_candidate_preferred(stage_confirmed, confirmed):
                confirmed = stage_confirmed
            # A name-only or locality confirmation is useful, but it must not
            # suppress the postcode query where an explicit anchor may surface.
            if _identity_confirmation_rank(confirmed) >= 3:
                break
        if _identity_confirmation_rank(confirmed) < 3:
            try:
                oxy_results = google_search(
                    town_query,
                    max_results=8,
                    providers=("oxylabs",),
                ) or []
            except Exception:  # provider/quota/network failure => honest no-site
                oxy_results = []
            results.extend(oxy_results)
            if record_candidate_domains:
                _record_candidate_domains(crn or firm_name, oxy_results)
            blocked = DIRECTORY_DOMAINS | _learned_directories()
            oxy_confirmed = _confirm_by_identity(
                oxy_results, tokens, crn, postcode, charity_number, locality=loc, blocked=blocked,
                firm_key=(crn or firm_name) if record_candidate_domains else None,
            )
            if _identity_candidate_preferred(oxy_confirmed, confirmed):
                confirmed = oxy_confirmed
        if _identity_confirmation_rank(confirmed) < 3:
            # LAST RESORT: name the obvious domains and check them. Search recall
            # is outside our control -- a firm whose name collides with a bigger
            # namesake can be absent from every query while its site sits at the
            # obvious address -- but verification is not, so a wrong guess costs
            # one fetch and is refused by the same two doors.
            guessed = _confirm_by_identity(
                _candidate_domain_guesses(short_name), tokens, crn, postcode, charity_number,
                locality=loc, blocked=DIRECTORY_DOMAINS | _learned_directories(),
                firm_key=(crn or firm_name) if record_candidate_domains else None,
            )
            if _identity_candidate_preferred(guessed, confirmed):
                confirmed = guessed
        if confirmed:
            if record_candidate_domains:
                _record_identity_outcome(crn or firm_name, confirmed=confirmed, postcode=postcode)
            cons = [{"url": confirmed["url"], "domain": normalise_domain(confirmed["url"]),
                     "score": 5.0, "basis": "identity-confirmed (site owner identity)"}]
            return _site_result(
                confirmed,
                5.0,
                cons,
                basis="identity_confirmed",
                identity_confirmed=True,
            )
        # A search result that merely resembles an anchored company name is not
        # evidence of identity. Keep the best candidate for later research, but
        # never fetch it for capability/contact facts.
        best, best_score, considered = _score_results(
            results, tokens, brand, None, 0.0, []
        )
        result = _site_result(
            None,
            best_score,
            considered,
            basis="identity_not_confirmed",
            identity_confirmed=False,
        )
        if best:
            parsed = urlparse(str(best.get("url") or ""))
            result["candidate_website"] = (
                f"{parsed.scheme}://{parsed.netloc}/" if parsed.netloc else None
            )
        return result
    try:
        results = tavily_search(town_query, max_results=8) or []
    except Exception:
        results = []
    if record_candidate_domains:
        _record_candidate_domains(crn or firm_name, results)
    # FALLBACK: brand/name-token scoring (firms with no CRN/postcode visible on the homepage)
    best, best_score, considered = _score_results(results, tokens, brand, None, 0.0, [])
    if best_score < 3.0:
        best = None  # honest no_website_resolved beats a confident wrong domain
    result = _site_result(
        None,
        best_score,
        considered,
        basis="unanchored_name_match" if best else "unresolved",
        identity_confirmed=False,
    )
    if best:
        parsed = urlparse(str(best.get("url") or ""))
        result["candidate_website"] = (
            f"{parsed.scheme}://{parsed.netloc}/" if parsed.netloc else None
        )
    return result


def _is_shop_or_marketplace_domain(domain: str) -> bool:
    clean = str(domain or "").lower().strip(".")
    return (
        clean.endswith(".myshopify.com")
        or clean.startswith("shop.")
        or any(part in clean for part in ("amazon.", "etsy.", "ebay.", "notonthehighstreet."))
    )


def _identity_confirmation_rank(candidate: Mapping[str, Any] | None) -> int:
    """Confirmation strength, used only to choose between two confirmed candidates.

    Both doors (see `_identity_is_confirmed`) are genuine confirmations, so both
    rank as confirmed; a declared owner edges out name-in-title-plus-anchor when
    two sites both pass. There is no weaker-than-confirmed tier any more -- the
    old "locality" / "name_only" bases were removed when confirmation stopped
    accepting a bare name match, and leaving them here silently ranked every
    real confirmation as weakest.
    """
    if not candidate:
        return 0
    basis = candidate.get("confirmation_basis")
    # Private callers/tests that construct a confirmed candidate without a basis
    # predate layered confirmation; preserve that API as fully confirmed.
    # BOTH doors are full confirmations, so both rank 3. Ranking
    # `name_in_title_plus_anchor` below `declared_owner` was backwards -- an
    # anchor is HARDER evidence than a name match -- and it stopped the search
    # loop from breaking on a correct, anchor-confirmed answer, sending it on to
    # another query that surfaced a sibling site.
    return 3


def _identity_candidate_preferred(
    candidate: Mapping[str, Any] | None, current: Mapping[str, Any] | None,
) -> bool:
    if not candidate:
        return False
    if not current:
        return True
    # NO url in the tie-break. An equally-confirmed later candidate must not
    # displace the first: British Red Cross resolved correctly to redcross.org.uk
    # on the first query and was then replaced by redcrossfirstaidtraining.co.uk
    # purely because "redcrossf" sorts above "redcross." Both are genuinely the
    # same charity; the first one found is the one search ranked highest.
    candidate_key = (
        _identity_confirmation_rank(candidate),
        not _is_shop_or_marketplace_domain(normalise_domain(str(candidate.get("url") or ""))),
    )
    current_key = (
        _identity_confirmation_rank(current),
        not _is_shop_or_marketplace_domain(normalise_domain(str(current.get("url") or ""))),
    )
    return candidate_key > current_key


# Only a STRUCTURAL verdict is worth remembering across runs. "We could not
# confirm this today" is the recoverable case -- the site may not have shown its
# number on the two pages we fetched, may since have changed, or a better result
# may surface next time -- and persisting it permanently excluded correct domains
# for ever, with no TTL and no re-check. A declared different owner or a
# multi-organisation directory, by contrast, will still be true tomorrow.
_PERSISTABLE_REJECTIONS = frozenset({"owner_mismatch", "multi_organisation", "ambiguous_name_only"})


def _candidate_domain_guesses(firm_name: str) -> list[dict[str, str]]:
    """Obvious domains for a firm name, offered as extra candidates to VERIFY.

    Guessing is safe here precisely because confirmation is strict: a wrong
    guess is rejected by the same two doors as a search result, so the cost of
    a bad guess is one fetch. Search recall, by contrast, is not something we
    control -- Penumbra (a Scottish mental health charity) is buried under a
    larger US medical-device company of the same name, so neither the locality
    nor the postcode query surfaced `penumbra.org.uk` at all, while Companies
    House correctly returned its company number. We could name the domain and
    check it; we simply never tried.
    """
    short = re.sub(r"\b(ltd|limited|plc|llp|cic|scio|the)\b", " ", str(firm_name or "").lower())
    slug = re.sub(r"[^a-z0-9]+", "", short)
    if not slug or len(slug) < 4:
        return []
    hyphen = re.sub(r"[^a-z0-9]+", "-", short.strip()).strip("-")
    names = [slug] if slug == hyphen else [slug, hyphen]
    return [
        {"url": f"https://{name}{suffix}/", "title": firm_name}
        for name in names
        for suffix in (".org.uk", ".co.uk", ".scot", ".org", ".com")
    ]


def _confirm_by_identity(results, tokens, crn, postcode, charity_number=None, *, locality="", blocked=None, firm_key=None):
    """Confirm a non-directory result only when it self-identifies as the firm.

    Check the surfaced result page first because search commonly returns a contact
    or legal page carrying the registered identity when the homepage does not.
    Store the canonical site root once either page confirms.
    """
    blocked = blocked or DIRECTORY_DOMAINS
    pc = re.sub(r"\s+", "", (postcode or "")).upper()
    cr = (crn or "").strip().upper()
    distinctive_tokens = _distinctive_company_tokens(tokens)
    seen, cands = set(), []
    for idx, r in enumerate(results or []):
        result_url = str(r.get("url") or "")
        dom = normalise_domain(result_url)
        if not dom or dom in seen or any(dom == d or dom.endswith("." + d) for d in blocked):
            continue
        # Search-result titles and domain resemblance are discovery/sort signals
        # only. The fetched page's declared owner is the confirmation gate.
        seen.add(dom)
        parsed = urlparse(result_url)
        root = f"{parsed.scheme or 'https'}://{parsed.netloc}/"
        domain_flat = re.sub(r"[^a-z0-9]", "", dom.lower())
        name_related = bool(
            distinctive_tokens and any(t in domain_flat for t in distinctive_tokens)
        )
        cands.append(
            {
                "idx": idx,
                "result_url": result_url,
                "root": root,
                "domain": dom,
                "name_related": name_related,
            }
        )
    learned = _learned_identity(firm_key) if firm_key else {}
    learned_confirmed = ((learned.get("confirmed") or {}).get("domain"))
    learned_rejected = learned.get("rejected") or {}
    if any(c["name_related"] for c in cands):
        cands.sort(key=lambda c: (
            c["domain"] != learned_confirmed,
            not c["name_related"],
            _is_shop_or_marketplace_domain(c["domain"]),
            c["idx"],
        ))
    best = None
    rejected: dict[str, str] = {}
    confirmed_candidates: list[dict[str, Any]] = []
    for cand in cands[:6]:
        if cand["domain"] in learned_rejected:
            rejected[cand["domain"]] = str(learned_rejected[cand["domain"]])
            continue
        diagnostics: dict[str, str] = {}
        result = _confirm_identity_candidate(
            cand["result_url"], cand["root"], tokens, cr, pc, charity_number,
            locality=locality, diagnostics=diagnostics,
        )
        if not result:
            if diagnostics.get("reason"):
                rejected[cand["domain"]] = diagnostics["reason"]
            continue
        confirmed_candidates.append(result)
        if _identity_candidate_preferred(result, best):
            best = result
    durable = {domain: reason for domain, reason in rejected.items() if reason in _PERSISTABLE_REJECTIONS}
    if firm_key and durable:
        _record_identity_outcome(firm_key, rejected=durable)
    # A lone owner-name confirmation remains a pragmatic fallback for sites
    # that expose no registration detail.  Two unrelated primary domains with
    # the same name are precisely the ambiguity this guard is meant to avoid.
    primary_name_only_domains = {
        normalise_domain(str(item.get("url") or ""))
        for item in confirmed_candidates
        if _identity_confirmation_rank(item) == 1
        and not _is_shop_or_marketplace_domain(normalise_domain(str(item.get("url") or "")))
    }
    if best and _identity_confirmation_rank(best) == 1 and len(primary_name_only_domains) > 1:
        if firm_key:
            _record_identity_outcome(
                firm_key,
                rejected={domain: "ambiguous_name_only" for domain in primary_name_only_domains},
            )
        return None
    if best:
        # A shop can still be a genuine site, but it cannot outrank an equally
        # confirmed primary domain.  Retain the loser for stable later runs.
        for cand in cands[:6]:
            domain = cand["domain"]
            if domain == normalise_domain(str(best.get("url") or "")):
                continue
            if _is_shop_or_marketplace_domain(domain):
                rejected.setdefault(domain, "shop_subdomain")
        durable = {domain: reason for domain, reason in rejected.items() if reason in _PERSISTABLE_REJECTIONS}
        if firm_key and durable:
            _record_identity_outcome(firm_key, rejected=durable)
        cand = next((item for item in cands if item["domain"] == normalise_domain(str(best.get("url") or ""))), None)
        if cand and cand["name_related"]:
            passed_over = []
            for other in cands[:6]:
                if other is cand or other["name_related"] or other["idx"] > cand["idx"]:
                    continue
                # Keep the learned-directory net independent of confirmation:
                # an earlier, non-name-related result that we passed over remains
                # useful directory evidence even when its identifier mention no
                # longer (correctly) confirms ownership.
                passed_over.append({"url": other["root"]})
            if passed_over and firm_key:
                _record_candidate_domains(firm_key or cr or pc, passed_over)
        return best
    return None


def _distinctive_company_tokens(tokens) -> set[str]:
    return {
        str(t).lower()
        for t in (tokens or [])
        if len(str(t)) > 2 and str(t).lower() not in _OWN_SITE_GENERIC_TOKENS
    }


def _locality_or_uk_signal(page: Mapping[str, Any], locality: str) -> bool:
    text = _document_text(dict(page))
    clean_locality = str(locality or "").strip()
    if clean_locality and re.search(rf"(?<![A-Z0-9]){re.escape(clean_locality)}(?![A-Z0-9])", text, flags=re.I):
        return True
    return bool(re.search(r"\b(?:UK|United Kingdom|Scotland|England|Wales|Northern Ireland)\b", text, flags=re.I))


def _uk_signal(page: Mapping[str, Any], *, url: str = "", postcode: str = "", locality: str = "") -> bool:
    """Does this page look like a UK organisation's own site?

    Rewritten 2026-07-25 (Bruce). The previous version enumerated every foreign
    country to REJECT, which is the wrong way round and was badly broken: the US
    state-code regex ran case-insensitively over whole pages, so "we work in
    10000 homes" matched `IN 10000` and a UK charity was judged a foreign
    namesake -- then permanently blocklisted. Enumerating the world to exclude it
    can only ever be incomplete; asking "is this UK?" is one cheap question with
    a definite answer.

    Accept on any positive UK signal: a UK postcode on the page, a .uk domain, or
    the country named. No signal is not proof of foreignness -- it just is not
    confirmation, and the caller treats absence as unresolved.
    """
    if re.search(r"\.uk(?:/|$|:)", str(url or ""), flags=re.I):
        return True
    text = _document_text(dict(page))
    identity_text = " ".join([
        _text_of(" ".join(re.findall(r"<footer\b[^>]*>(.*?)</footer>", str(page.get("html") or ""), flags=re.I | re.S))),
        _legal_identity_text(page),
        text[:4000],
    ])
    if re.search(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", identity_text.upper()):
        return True
    if re.search(r"\b(?:United Kingdom|Great Britain|England|Scotland|Wales|Northern Ireland|UK)\b", identity_text):
        return True
    clean_locality = str(locality or "").strip()
    if clean_locality and re.search(rf"(?<![A-Za-z]){re.escape(clean_locality)}(?![A-Za-z])", identity_text, flags=re.I):
        return True
    clean_postcode = re.sub(r"\s+", "", str(postcode or "")).upper()
    return bool(clean_postcode and clean_postcode in re.sub(r"\s+", "", identity_text.upper()))


# Hosting platforms whose apex is never a tenant's own website.
_PLATFORM_APEXES = frozenset({
    "myshopify.com", "squarespace.com", "wixsite.com", "wix.com", "wordpress.com",
    "weebly.com", "godaddysites.com", "webflow.io", "github.io", "netlify.app",
    "shopify.com", "bigcartel.com", "sharepoint.com", "google.com", "blogspot.com",
})


def _apex_root(root: str) -> str | None:
    """Return the registrable-domain homepage when ``root`` sits on a subdomain.

    Search frequently surfaces a satellite host (``events.``, ``news.``,
    ``jobs.``) as the top hit; that host is the same organisation but a poor
    source for what the organisation does. ``www`` is not a subdomain for this
    purpose. Returns None when the host already is the registrable domain.
    """
    parsed = urlparse(str(root or ""))
    host = normalise_domain(root)
    apex = registrable_domain(root)
    if not host or not apex or host == apex:
        return None
    return f"{parsed.scheme or 'https'}://{apex}/"


def _promote_to_apex(
    root: str, tokens, cr: str, pc: str, charity_number: str | None, *, locality: str = "",
) -> str:
    """Prefer the registrable-domain homepage when it is demonstrably the same owner.

    The promotion is never taken on faith: the apex page must self-declare the
    same owner (or carry the same registration anchor) and must not look like a
    foreign namesake or a multi-organisation listing. Anything else keeps the
    already-confirmed subdomain — a confirmed narrow site beats an unconfirmed
    wide one.
    """
    apex = _apex_root(root)
    if not apex:
        return root
    # Never promote a tenant subdomain to its HOSTING PLATFORM's root.
    # `alzheimer-scotland.myshopify.com` is a charity's shop; `myshopify.com` is
    # Shopify. Same failure family as a YouTube video declaring youtube.com to be
    # the target's website -- the apex belongs to the platform, not the tenant.
    apex_domain = normalise_domain(apex)
    if _is_shop_or_marketplace_domain(root) or apex_domain in _PLATFORM_APEXES:
        return root
    if any(apex_domain == blocked or apex_domain.endswith("." + blocked) for blocked in DIRECTORY_DOMAINS):
        return root
    try:
        page = fetch(apex)
    except Exception:  # an unreachable apex is not evidence against the subdomain
        return root
    page.setdefault("url", apex)
    if not str(page.get("html") or page.get("text") or "").strip():
        return root
    if not _uk_signal(page, url=apex, postcode=pc, locality=locality):
        return root
    if len(_external_organisation_identifiers(page, tokens, cr, charity_number)) >= 4:
        return root
    if _declared_owner_status(page, tokens) == "match":
        return apex
    anchor, _ = _identity_anchor_match(_legal_identity_text(page), cr, pc, charity_number)
    return apex if anchor else root


def _identity_is_confirmed(
    owner_matched: bool, name_in_title: bool, anchor: str | None, uk_signal: bool = True,
) -> bool:
    """Two doors, either of which confirms a site belongs to the target firm.

    DOOR 1 -- the site's DECLARED OWNER matches the target (title / og:site_name /
    footer copyright, by human-readable name tokens). This is the rule locked
    2026-07-23 (DECISIONS.md): a registration number appearing on a page is
    corroboration, never ownership. A membership body listing a member's charity
    number is not that member's website -- the Cyrenians -> vhscotland false-bind.

    DOOR 2 (Bruce, 2026-07-25) -- the firm's NAME appears in the page title AND a
    hard identifier (company number, charity number, or the registered postcode)
    is present on the page. This catches sites whose declared owner string is
    abbreviated or formatted differently from the legal name, without reopening
    the catalogue hole: a directory's own title carries the DIRECTORY's name, not
    the target's, so it cannot pass this door either.

Both doors additionally need the site to look UK. A UK registration
    identifier IS that proof -- a Companies House number, a charity number or a
    UK postcode on the page could not belong to a foreign namesake -- so door 2
    satisfies it inherently. Door 1 (owner name, no number) needs a separate
    positive UK signal: a .uk domain, a UK postcode, or the country named.
    That is what rejects the US Penumbra Inc declaring itself the owner of
    penumbra.com, and it replaces the old enumerate-every-foreign-country
    blocklist, which was both incomplete and badly broken ("we work in 10000
    homes" matched the US state pattern `IN 10000`).

    Anything else is honestly unresolved. No bind beats a wrong bind.
    """
    looks_uk = uk_signal or bool(anchor)
    return bool(looks_uk and (owner_matched or (name_in_title and anchor)))


def _name_in_page_title(page: Mapping[str, Any], tokens) -> bool:
    """Is the target firm named in the page's own title / og:site_name?

    Deliberately narrower than `_declared_owner_status`: that asks "who does this
    site say it belongs to" and mismatches hard. This only asks "is our name
    here", and is only ever used WITH a hard identifier (door 2 above).
    """
    html = str(page.get("html") or "")
    candidates = [str(page.get("title") or "")]
    candidates.extend(re.findall(r"<title[^>]*>\s*(.*?)\s*</title>", html, flags=re.I | re.S))
    for attrs in re.findall(r"<meta\b[^>]*>", html, flags=re.I):
        name = re.search(r"\b(?:property|name)\s*=\s*[\'\"]?([^\'\"\s>]+)", attrs, flags=re.I)
        content = re.search(r"\bcontent\s*=\s*[\'\"]([^\'\"]*)", attrs, flags=re.I)
        if name and content and name.group(1).lower() in {"og:site_name", "og:title", "application-name"}:
            candidates.append(content.group(1))
    distinctive = _distinctive_company_tokens(tokens)
    if not distinctive:
        return False
    for candidate in candidates:
        title_tokens = _name_tokens(_text_of(candidate))
        if distinctive & title_tokens:
            return True
    return False


def _confirm_identity_candidate(
    result_url: str, root: str, tokens, cr: str, pc: str,
    charity_number: str | None = None, *, locality: str = "", diagnostics: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    urls = [result_url]
    if result_url.rstrip("/") != root.rstrip("/"):
        urls.append(root)
    fetched_pages = []
    checked_urls = set()
    owner_matched = False
    name_in_title = False
    uk_signal_seen = False
    anchor: str | None = None
    verification: str | None = None
    verification_page: str | None = None
    contact_email: str | None = None
    external_identifiers: set[str] = set()
    locality_or_uk_seen = False

    def reject(reason: str) -> None:
        if diagnostics is not None:
            diagnostics["reason"] = reason

    def confirmed_result() -> dict[str, Any]:
        confirmation_basis = "declared_owner" if owner_matched else "name_in_title_plus_anchor"
        site_root = _promote_to_apex(root, tokens, cr, pc, charity_number, locality=locality)
        result = {
            "url": site_root,
            "title": "identity-confirmed",
            "identity_anchor": anchor or "owner_identity",
            "verification": verification or "high",
            "confirmation_basis": confirmation_basis,
        }
        if verification_page and verification_page.rstrip("/") != site_root.rstrip("/"):
            result["verification_page"] = verification_page
        if contact_email:
            result["contact_email"] = contact_email
        return result

    def inspect_page(page: dict[str, Any], url: str) -> bool:
        """Return False when this page rules the candidate out."""
        nonlocal owner_matched, name_in_title, anchor, verification, verification_page, contact_email, locality_or_uk_seen, uk_signal_seen
        # A page with no UK signal at all is not confirmation; it is simply not
        # yet resolved. Only a DECLARED different owner is a hard stop.
        uk_signal_seen = uk_signal_seen or _uk_signal(page, url=url, postcode=pc, locality=locality)
        external_identifiers.update(_external_organisation_identifiers(page, tokens, cr, charity_number))
        if len(external_identifiers) >= 4:
            reject("multi_organisation")
            return False
        owner_status = _declared_owner_status(page, tokens)
        # A clearly different owner is a hard stop. In particular, do not let a
        # member-list entry for the target overrule the site's own title/footer.
        if owner_status == "mismatch":
            reject("owner_mismatch")
            return False
        # DOOR 1 reads the SITE's declared owner, which lives on its own root
        # page (title / og:site_name / footer copyright). A deep page's title is
        # the CONTENT's name, not the owner's: "Penumbra (medical company)" on
        # wikipedia, or a YouTube video titled "Penumbra", would otherwise
        # declare that whole platform to be the target's website. Verified
        # 2026-07-25 -- this bound youtube.com to a Scottish mental health
        # charity. A mismatch on ANY page is still a hard stop (above); only a
        # positive owner match is restricted to the root.
        is_root = _canonical_page_url(url).rstrip("/") == _canonical_page_url(root).rstrip("/")
        if is_root:
            owner_matched = owner_matched or owner_status == "match"
        # DOOR 2 (name in title + a hard identifier) stays available on ANY page:
        # the identifier is what protects it. A contact page legitimately carries
        # both the firm's name and its registered postcode, while a video titled
        # "Penumbra" carries no company number, charity number or postcode.
        name_in_title = name_in_title or _name_in_page_title(page, tokens)
        locality_or_uk_seen = locality_or_uk_seen or _locality_or_uk_signal(page, locality)
        page_anchor, page_verification = _identity_anchor_match(
            _legal_identity_text(page), cr, pc, charity_number,
        )
        if page_anchor and not anchor:
            anchor, verification = page_anchor, page_verification
            verification_page = url
            if _is_contact_about_url(url):
                contact_email = _contact_email_from_page(page, root)
        return True

    # Confirmation REQUIRES a hard identifier anchor found ON the site — a company
    # number, charity number, or registered postcode. UK companies and charities are
    # legally required to display their registration number on their website, so a
    # genuine site carries it while a same-name namesake (wrong locality / foreign)
    # does not — that is precisely what rejects Coventry Cyrenians / US Penumbra Inc /
    # US alz.org. Name-token similarity is a DISCOVERY signal only; it never confirms
    # on its own. A page declaring a different owner is still a hard stop, and the
    # single-subject/aggregator gate keeps directory pages out. No anchor found =>
    # honestly unresolved (a wrong bind is worse than no bind).
    for url in urls:
        checked_urls.add(_canonical_page_url(url))
        page = fetch(url)
        page.setdefault("url", url)
        fetched_pages.append(page)
        if not inspect_page(page, url):
            return None
        if _identity_is_confirmed(owner_matched, name_in_title, anchor, uk_signal_seen):
            return confirmed_result()
    contact_url = _find_contact_about_page(root, fetched_pages, checked_urls)
    if contact_url:
        page = fetch(contact_url)
        page.setdefault("url", contact_url)
        if not inspect_page(page, contact_url):
            return None
        if _identity_is_confirmed(owner_matched, name_in_title, anchor, uk_signal_seen):
            return confirmed_result()
    reject("owner_not_confirmed")
    return None


_OWNER_NOISE_TOKENS = {
    "about", "contact", "home", "our", "page", "services", "service",
    "welcome", "website", "official", "privacy", "terms", "cookie", "cookies",
}


def _owner_name_matches_target(owner: str, target_tokens) -> bool:
    """Match human-readable organisation names, never a candidate's domain."""
    target = {str(token).lower() for token in target_tokens or []}
    owner_tokens = _name_tokens(owner)
    if not target or not owner_tokens:
        return False
    overlap = target & owner_tokens
    # A distinctive brand token is sufficient (e.g. Cygnet Group / Cygnet Health
    # Care). Otherwise require two tokens so generic words do not bind a site.
    distinctive = target - _OWN_SITE_GENERIC_TOKENS
    if overlap & distinctive:
        return True
    return len(overlap) >= min(2, len(target))


def _owner_name_is_meaningful(owner: str) -> bool:
    return bool(_name_tokens(owner) - _OWNER_NOISE_TOKENS)


def _declared_owner_status(page: dict[str, Any], target_tokens) -> str:
    """Return match/mismatch/unknown from the site's own title, meta, then footer."""
    html = str(page.get("html") or "")
    title_meta = [str(page.get("title") or "")]
    title_meta.extend(re.findall(r"<title[^>]*>\s*(.*?)\s*</title>", html, flags=re.I | re.S))
    for attrs in re.findall(r"<meta\b[^>]*>", html, flags=re.I):
        property_name = re.search(r"\b(?:property|name)\s*=\s*['\"]?([^'\"\s>]+)", attrs, flags=re.I)
        content = re.search(r"\bcontent\s*=\s*['\"]([^'\"]*)", attrs, flags=re.I)
        if property_name and content and property_name.group(1).lower() in {
            "og:site_name", "application-name",
        }:
            title_meta.append(content.group(1))
    for owner in title_meta:
        owner = _text_of(owner)
        if not _owner_name_is_meaningful(owner):
            continue
        if _owner_name_matches_target(owner, target_tokens):
            return "match"
        return "mismatch"

    footers = re.findall(r"<footer\b[^>]*>(.*?)</footer>", html, flags=re.I | re.S)
    legal_text = " ".join(_text_of(footer) for footer in footers) or _legal_identity_text(page)
    owners = []
    owners.extend(re.findall(
        r"(?:©|copyright)\s*(?:\d{4}(?:\s*[-–]\s*\d{4})?\s*)?"
        r"([A-Z][A-Za-z0-9&'’.,()\- ]{2,100})",
        legal_text,
        flags=re.I,
    ))
    owners.extend(re.findall(
        r"([A-Z][A-Za-z0-9&'’.,()\- ]{2,100}?)\s+is\s+(?:a\s+)?"
        r"(?:registered\s+)?(?:charity|company)\b",
        legal_text,
        flags=re.I,
    ))
    owners.extend(re.findall(
        r"\b([A-Z][A-Za-z0-9&'’.,()\- ]{2,100}?\s+(?:Ltd|Limited|PLC|LLP|CIC|SCIO))\b",
        legal_text,
        flags=re.I,
    ))
    for owner in owners:
        owner = re.sub(r"\s+", " ", owner).strip(" -,:;|")
        if not _owner_name_is_meaningful(owner):
            continue
        if _owner_name_matches_target(owner, target_tokens):
            return "match"
        return "mismatch"
    return "unknown"


def _legal_identity_text(page: dict[str, Any]) -> str:
    """Return footer/legal snippets where a registration identifier is self-declared."""
    html = str(page.get("html") or "")
    footers = re.findall(r"<footer\b[^>]*>(.*?)</footer>", html, flags=re.I | re.S)
    snippets = [_text_of(footer) for footer in footers]
    text = _document_text(page)
    legal_pattern = (
        r"[^.\n]{0,120}(?:company\s*(?:registration\s*)?number|registered\s+office|"
        r"registered\s+charity|charity\s+(?:registration\s*)?number)[^.\n]{0,120}"
    )
    snippets.extend(match.group(0) for match in re.finditer(legal_pattern, text, flags=re.I))
    return " ".join(snippet for snippet in snippets if snippet)


def _external_organisation_identifiers(
    page: dict[str, Any], target_tokens, crn: str, charity_number: str | None,
) -> set[str]:
    """Distinct non-target organisation identifiers; four means a listing page."""
    text = _document_text(page)
    target_crn = (crn or "").upper()
    identifiers = {
        f"crn:{value.upper()}"
        for value in re.findall(r"(?<![A-Z0-9])(?:[A-Z]{2}\d{6}|\d{8})(?![A-Z0-9])", text.upper())
        if valid_crn(value) and value.upper() != target_crn
    }
    target_charity = _normalised_charity_number(charity_number)
    target_charity_id = target_charity[1] if target_charity else ""
    charity_values = set(re.findall(r"(?<![A-Z0-9])SC\d{6}(?![A-Z0-9])", text.upper()))
    charity_values.update(re.findall(
        r"(?:registered\s+)?charity(?:\s+(?:registration\s*)?number)?\s*(?:no\.?\s*)?(\d{6,7})\b",
        text,
        flags=re.I,
    ))
    identifiers.update(
        f"charity:{value.upper()}" for value in charity_values if value.upper() != target_charity_id
    )
    org_names = re.findall(
        r"\b([A-Z][A-Za-z&'’.,()\-]*(?:\s+[A-Z][A-Za-z&'’.,()\-]*){0,6}\s+"
        r"(?:Ltd|Limited|PLC|LLP|CIC|SCIO))\b",
        text,
    )
    for name in org_names:
        if not _owner_name_matches_target(name, target_tokens):
            identifiers.add(f"org:{re.sub(r'[^a-z0-9]+', ' ', name.lower()).strip()}")
    return identifiers


def _normalised_charity_number(value: str | None) -> tuple[str, str] | None:
    """Return a recognised charity-register scheme and its page identifier."""
    raw = re.sub(r"\s+", "", str(value or "")).upper()
    if raw.startswith("GB-CC"):
        identifier = re.sub(r"\D", "", raw.removeprefix("GB-CC"))
        return ("charity_commission", identifier) if re.fullmatch(r"\d{6,7}", identifier) else None
    if raw.startswith("GB-OSCR"):
        identifier = re.sub(r"[^A-Z0-9]", "", raw.removeprefix("GB-OSCR"))
        return ("oscr", identifier) if re.fullmatch(r"SC\d{6}", identifier) else None
    return None


def _identity_anchor_match(
    textu: str, crn: str, postcode: str, charity_number: str | None = None,
) -> tuple[str | None, str | None]:
    page_compact = re.sub(r"[^A-Z0-9]", "", str(textu or "").upper())
    crn_compact = re.sub(r"[^A-Z0-9]", "", str(crn or "").upper())
    postcode_compact = re.sub(r"[^A-Z0-9]", "", str(postcode or "").upper())
    if crn_compact and crn_compact in page_compact:
        return "crn", "certain"
    if postcode_compact and postcode_compact in page_compact:
        return "postcode", "high"
    charity = _normalised_charity_number(charity_number)
    if charity:
        # Keep the label and the scheme-validated identifier close together:
        # a bare six/seven-digit string elsewhere on a page is not a safe anchor.
        if re.search(rf"CHARITY[A-Z]{{0,32}}{re.escape(charity[1])}", page_compact):
            return "charity_number", "high"
    return None, None


def _is_contact_about_url(url: str) -> bool:
    _score, reasons = _page_role_score(url)
    return "contact" in reasons or "about" in reasons


def _find_contact_about_page(
    root: str,
    fetched_pages: list[dict[str, Any]],
    checked_urls: set[str],
) -> str | None:
    candidates: dict[str, tuple[int, str]] = {}
    for page in fetched_pages:
        base = str(page.get("final_url") or page.get("url") or root)
        for link in _parse_links(page, base):
            url = _canonical_page_url(link["url"])
            if url in checked_urls:
                continue
            score, reasons = _page_role_score(url, link.get("anchor") or "")
            if "contact" not in reasons and "about" not in reasons:
                continue
            role_rank = 2 if "contact" in reasons else 1
            current = candidates.get(url)
            ranked = (role_rank * 1000 + score, url)
            if current is None or ranked > current:
                candidates[url] = ranked
    if not candidates:
        return None
    return max(candidates.values())[1]


def _contact_email_from_page(page: dict[str, Any], website: str) -> str | None:
    contact = extract_contact_details([page], website=website)
    email = str(contact.get("contact_email") or "").strip().lower()
    if email and plausible_contact_email(email):
        return email
    for record in contact.get("emails") or []:
        email = str(record.get("email") or "").strip().lower()
        if email and plausible_contact_email(email):
            return email
    return None


def _score_results(results, tokens, brand, best, best_score, considered):
    for r in results or []:
        url = str(r.get("url") or "")
        dom = normalise_domain(url)
        if not dom or any(dom == d or dom.endswith("." + d) for d in DIRECTORY_DOMAINS):
            continue
        dom_flat = dom.split(".")[0].replace("-", "") if dom else ""
        # HARD GATE: an SME's own domain virtually always carries its BRAND token —
        # the first word of the trading name ("Cambrian", "DCK", "Fusion"). Generic
        # trade tokens ("supported", "heating") alone drag in lookalike providers
        # (Cambrian→sanctuary-supported-living lesson).
        if brand and brand not in dom_flat:
            continue
        in_domain = [t for t in tokens if t in dom_flat]
        if not in_domain:
            continue
        title = str(r.get("title") or "").lower()
        score = 2.0 * len(in_domain) + sum(1.0 for t in tokens if t in title)
        if all(t in dom_flat for t in tokens):
            score += 2.0
        considered.append({"url": url, "domain": dom, "score": round(score, 1)})
        if score > best_score:
            best, best_score = r, score
    return best, best_score, considered


def _site_result(
    best,
    best_score,
    considered,
    *,
    basis: str = "unresolved",
    identity_confirmed: bool = False,
):
    website = None
    if best:
        # Canonicalise to the site root — Tavily often surfaces a deep page
        # (privacy policy, news item) as its top hit for the domain.
        parsed = urlparse(str(best.get("url")))
        website = f"{parsed.scheme}://{parsed.netloc}/"
    return {
        "website": website,
        "domain": normalise_domain(website) if website else None,
        "score": best_score,
        "resolution_basis": basis,
        "identity_confirmed": identity_confirmed,
        "verification": (best or {}).get("verification"),
        "identity_anchor": (best or {}).get("identity_anchor"),
        "verification_page": (best or {}).get("verification_page"),
        "contact_email": (best or {}).get("contact_email"),
        "considered": considered[:6],
    }


def gather_pages(
    website: str,
    cap: int | None = None,
    *,
    requirements: list[str] | None = None,
    profile_only: bool = False,
    preferred_country: str | None = None,
) -> list[dict[str, Any]]:
    """Adaptively gather material pages from a firm website.

    Discovery combines the homepage/navigation, sitemap(s), and links found on
    fetched hub pages. Pages are fetched while they have a capability, work,
    credential, location/contact, or opportunity-specific reason to be useful.
    `cap` remains as an explicit caller override; the normal path uses a generous
    environment-configurable safety maximum instead of the old seven-page product
    limit.
    """
    safety_max = cap or int(os.environ.get(
        "TENDER_SITE_FETCH_SAFETY_MAX", str(_DEFAULT_FETCH_SAFETY_MAX)
    ))
    terms = _opportunity_terms(requirements)

    def locale_prefix(url: str) -> str | None:
        parts = [part for part in urlparse(url).path.split("/") if part]
        if (
            len(parts) >= 2
            and re.fullmatch(r"[a-z]{2}", parts[0], re.I)
            and re.fullmatch(r"[a-z]{2,3}", parts[1], re.I)
        ):
            return f"/{parts[0].lower()}/{parts[1].lower()}"
        return None

    home = fetch(website)
    home_url = _canonical_page_url(home.get("final_url") or website)
    home_locale = locale_prefix(home_url)
    preferred_country = str(preferred_country or "").strip().lower()
    # A global site's root commonly geo-routes the crawler to /en/int or the
    # crawler's physical country. For a UK Companies House entity, prefer the
    # same verified domain's UK branch when it exists. This is a deterministic
    # page fetch, not a capability inference or an LLM decision.
    if preferred_country and home_locale:
        language, current_country = home_locale.strip("/").split("/", 1)
        if current_country != preferred_country:
            parsed_home = urlparse(home_url)
            preferred_url = parsed_home._replace(
                path=f"/{language}/{preferred_country}",
                query="",
                fragment="",
            ).geturl()
            preferred_home = fetch(preferred_url)
            preferred_final = _canonical_page_url(
                preferred_home.get("final_url") or preferred_url
            )
            preferred_locale = locale_prefix(preferred_final)
            if (
                int(preferred_home.get("status") or 0) < 400
                and (preferred_home.get("html") or preferred_home.get("text"))
                and preferred_locale
                and preferred_locale.rsplit("/", 1)[-1] == preferred_country
            ):
                home = preferred_home
                home_url = preferred_final

    home.update({
        "discovery_source": "homepage",
        "selection_score": 1000,
        "selection_reasons": ["homepage"],
    })
    documents = [home]
    if not home.get("html") and not home.get("text"):
        return documents

    fetched: set[str] = {home_url}
    queued: dict[str, dict[str, Any]] = {}
    catalog: dict[str, dict[str, Any]] = {
        home_url: {
            "url": home_url,
            "anchor": "",
            "discovery_source": "homepage",
            "selection_score": 1000,
            "roles": ["homepage"],
            "detail_state": "inspected",
        }
    }
    route_pending: dict[str, dict[str, str]] = {}
    route_considered: set[str] = set()
    role_fetch_counts: dict[str, int] = {}
    semantic_route_stats = {"considered": 0, "accepted": 0}
    base = home.get("final_url") or website

    base_locale = locale_prefix(base)

    def queue_candidate(
        canonical: str,
        anchor: str,
        source: str,
        score: int,
        reasons: list[str],
        routing_reason: str | None = None,
    ) -> None:
        previous = queued.get(canonical)
        candidate = {
            "url": canonical,
            "anchor": anchor,
            "discovery_source": source,
            "selection_score": score,
            "selection_reasons": reasons,
            "primary_role": next(
                (
                    reason for reason in reasons
                    if reason != "hub_page" and not reason.startswith("opportunity:")
                ),
                "opportunity",
            ),
        }
        if routing_reason:
            candidate["routing_reason"] = routing_reason
        if not previous or score > previous["selection_score"]:
            queued[canonical] = candidate
        catalog[canonical] = {
            "url": canonical,
            "anchor": anchor,
            "discovery_source": source,
            "selection_score": score,
            "roles": reasons,
            "detail_state": (
                (catalog.get(canonical) or {}).get("detail_state")
                or "catalogued"
            ),
            **({"routing_reason": routing_reason} if routing_reason else {}),
        }

    def offer(url: str, anchor: str, source: str) -> None:
        canonical = _canonical_page_url(url)
        if canonical in fetched or canonical in queued or canonical in route_considered:
            return
        parsed = urlparse(canonical)
        if (
            parsed.scheme not in ("http", "https")
            or not same_registrable_domain(normalise_domain(canonical), normalise_domain(base))
            or Path(parsed.path.lower()).suffix in _SKIP_PAGE_SUFFIXES
        ):
            return
        if (
            profile_only
            and base_locale
            and locale_prefix(canonical)
            and locale_prefix(canonical) != base_locale
        ):
            return
        score, reasons = _page_role_score(canonical, anchor, terms)
        if score < _MIN_RELEVANT_PAGE_SCORE:
            # Sitemaps can contain tens of thousands of URLs and usually have no
            # anchor context; deterministic scoring cheaply narrows those. Direct
            # navigation/hub links are small and semantically routed by flash so
            # unusual labels are not lost to the lexicon.
            if profile_only:
                catalog.setdefault(canonical, {
                    "url": canonical,
                    "anchor": anchor,
                    "discovery_source": source,
                    "selection_score": score,
                    "roles": ["unclassified"],
                    "detail_state": "catalogued",
                })
            elif source != "sitemap" and anchor.strip():
                route_considered.add(canonical)
                route_pending[canonical] = {
                    "url": canonical,
                    "anchor": anchor,
                    "source": source,
                }
            return
        queue_candidate(canonical, anchor, source, score, reasons)

    def flush_semantic_routes() -> None:
        pending = list(route_pending.values())
        route_pending.clear()
        if not pending:
            return
        if profile_only:
            for item in pending:
                catalog.setdefault(item["url"], {
                    "url": item["url"],
                    "anchor": item.get("anchor") or "",
                    "discovery_source": item.get("source") or "page_link",
                    "selection_score": 0,
                    "roles": ["unclassified"],
                    "detail_state": "catalogued",
                })
            return
        semantic_route_stats["considered"] += len(pending)
        routed_links = _llm_route_links(pending, requirements)
        semantic_route_stats["accepted"] += len(routed_links)
        for routed in routed_links:
            canonical = routed["url"]
            if canonical in fetched or canonical in queued:
                continue
            role = routed["role"]
            queue_candidate(
                canonical,
                routed.get("anchor") or "",
                "llm_route:" + routed.get("source", "page_link"),
                68,
                [role, "semantic_route"],
                routed.get("routing_reason"),
            )

    for link in _parse_links(home, base):
        offer(link["url"], link["anchor"], "homepage_link")
    for sitemap_url in _sitemap_page_urls(base):
        offer(sitemap_url, "", "sitemap")
    flush_semantic_routes()

    # Fetch highest-value pages first. Each fetched hub can expose nested service
    # and case-study URLs absent from the homepage and sitemap.
    adaptive_stop_reason = "candidate_queue_exhausted"
    while queued and len(documents) < safety_max:
        def effective_score(item: dict[str, Any]) -> int:
            saturation = role_fetch_counts.get(item["primary_role"], 0)
            opportunity_bonus = (
                20 if any(r.startswith("opportunity:") for r in item["selection_reasons"]) else 0
            )
            source_bonus = 12 if item["discovery_source"] == "homepage_link" else 0
            saturation_penalty = 55 if profile_only else 30
            return (
                item["selection_score"]
                + opportunity_bonus
                + source_bonus
                - (saturation_penalty * saturation)
            )

        candidate = max(
            queued.values(),
            key=lambda item: (
                effective_score(item),
                -len(urlparse(item["url"]).path),
                item["url"],
            ),
        )
        if effective_score(candidate) < _MIN_RELEVANT_PAGE_SCORE:
            adaptive_stop_reason = "remaining_roles_saturated"
            break
        queued.pop(candidate["url"], None)
        if candidate["url"] in fetched:
            continue
        page = fetch(candidate["url"])
        canonical_final = _canonical_page_url(page.get("final_url") or candidate["url"])
        fetched.add(candidate["url"])
        if canonical_final in fetched and canonical_final != candidate["url"]:
            continue
        fetched.add(canonical_final)
        page.update({
            "discovery_source": candidate["discovery_source"],
            "selection_score": candidate["selection_score"],
            "selection_reasons": candidate["selection_reasons"],
        })
        documents.append(page)
        if canonical_final in catalog:
            catalog[canonical_final]["detail_state"] = "inspected"
        elif candidate["url"] in catalog:
            catalog[candidate["url"]]["detail_state"] = "inspected"
        primary_role = candidate["primary_role"]
        role_fetch_counts[primary_role] = role_fetch_counts.get(primary_role, 0) + 1
        page_base = page.get("final_url") or candidate["url"]
        for link in _parse_links(page, page_base):
            offer(link["url"], link["anchor"], f"link_from:{canonical_final}")
        flush_semantic_routes()

    # This is visible telemetry, not a silent cutoff. Downstream can distinguish
    # "searched all relevant candidates" from "safety maximum reached".
    if queued and len(documents) >= safety_max:
        adaptive_stop_reason = "safety_max_reached"
    if documents:
        documents[0]["discovery_summary"] = {
            "requirements_used": requirements or [],
            "pages_fetched": len(documents),
            "relevant_candidates_remaining": len(queued),
            "safety_max": safety_max,
            "safety_max_reached": bool(queued and len(documents) >= safety_max),
            "adaptive_stop_reason": adaptive_stop_reason,
            "role_fetch_counts": role_fetch_counts,
            "semantic_route": semantic_route_stats,
        }
        documents[0]["site_catalog"] = sorted(
            catalog.values(),
            key=lambda item: (
                0 if item["detail_state"] == "inspected" else 1,
                -int(item.get("selection_score") or 0),
                item["url"],
            ),
        )
    return documents


def capability_read(firm_name: str, documents: list[dict[str, Any]], award_context: list[str]) -> dict[str, Any]:
    """Backward-compatible capability surface backed by complete site extraction."""
    attributes = extract_site_attributes(firm_name, documents, award_context)
    size_parts = []
    if attributes.get("coverage_claim"):
        size_parts.append(str(attributes["coverage_claim"]))
    if attributes.get("offices"):
        size_parts.append(f"{len(attributes['offices'])} website office(s)")
    return {
        **attributes,
        "size_signals": "; ".join(size_parts) or None,
        "fit_notes": attributes.get("self_description"),
    }


# controlled accreditation signal categories — keeps accreditations comparable across firms.
_ACCRED_SIGNALS = ("quality", "environmental", "health-safety", "technical-sector",
                   "cyber", "framework", "financial", "other")

REUSABLE_EVIDENCE_LEDGER_INSTRUCTIONS = (
    "OBJECTIVE: Build a REUSABLE, opportunity-independent evidence ledger for the "
    "named supplier. Record only what a literal excerpt from a supplied source "
    "supports, and state each fact at the same strength as that excerpt. The fact "
    "should remain valid when the source is reused for another contract.\n\n"
    "On the supplier's own domain, the page's brand context identifies the supplier. "
    "On another domain, the excerpt must itself identify the supplier. Use the exact "
    "SOURCE id and copy a short LITERAL excerpt that directly supports the fact. Never "
    "guess or strengthen a claim beyond its excerpt. When source_strength is requested, "
    "use only firm_primary, authoritative_registry, public_contract_record, "
    "client_or_partner, or weak_third_party."
)


_SITE_EVIDENCE_KINDS = {
    "self_description", "service", "sector", "accreditation", "framework",
    "case_study", "office", "coverage_claim", "named_person",
    "contact_recommendation", "registration", "regulatory_claim",
    "delivery_model", "partnership", "group_relationship",
}


def _text_chunks(text: str, max_chars: int = 8000) -> list[str]:
    """Split complete page text into prompt-sized pieces without discarding a tail."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= max_chars:
            chunks.append(remaining)
            break
        split_at = max(
            remaining.rfind(". ", 0, max_chars),
            remaining.rfind("; ", 0, max_chars),
            remaining.rfind(" ", 0, max_chars),
        )
        if split_at < max_chars // 2:
            split_at = max_chars
        else:
            split_at += 1
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    return chunks


def _evidence_batches(
    documents: list[dict[str, Any]],
    max_batch_chars: int = 22000,
) -> tuple[list[list[dict[str, str]]], dict[str, dict[str, str]], int]:
    pieces: list[dict[str, str]] = []
    source_map: dict[str, dict[str, str]] = {}
    total_chars = 0
    for page_index, document in enumerate(documents, 1):
        url = str(document.get("final_url") or document.get("url") or "")
        text = _document_text(document)
        total_chars += len(text)
        for chunk_index, chunk in enumerate(_text_chunks(text), 1):
            source_id = f"P{page_index}C{chunk_index}"
            piece = {"source_id": source_id, "url": url, "text": chunk}
            pieces.append(piece)
            source_map[source_id] = piece

    batches: list[list[dict[str, str]]] = []
    current: list[dict[str, str]] = []
    current_chars = 0
    for piece in pieces:
        if current and current_chars + len(piece["text"]) > max_batch_chars:
            batches.append(current)
            current, current_chars = [], 0
        current.append(piece)
        current_chars += len(piece["text"])
    if current:
        batches.append(current)
    return batches, source_map, total_chars


def _normalised_evidence_key(value: Any) -> str:
    return re.sub(
        r"\s+",
        " ",
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).lower(),
    ).strip()


def _aggregate_site_evidence(evidence: list[dict[str, Any]]) -> dict[str, Any]:
    by_kind: dict[str, list[Any]] = {kind: [] for kind in _SITE_EVIDENCE_KINDS}
    seen: dict[str, set[str]] = {kind: set() for kind in _SITE_EVIDENCE_KINDS}
    for item in evidence:
        kind = item["kind"]
        key = _normalised_evidence_key(item["value"])
        if key and key not in seen[kind]:
            seen[kind].add(key)
            by_kind[kind].append(item["value"])

    accreditations = []
    for accreditation in by_kind["accreditation"]:
        if isinstance(accreditation, str):
            accreditation = {"name": accreditation, "body": None, "signal": "other"}
        if isinstance(accreditation, dict):
            accreditation = dict(accreditation)
            if accreditation.get("signal") not in _ACCRED_SIGNALS:
                accreditation["signal"] = "other"
            accreditations.append(accreditation)

    self_descriptions = [v for v in by_kind["self_description"] if isinstance(v, str)]
    contact_recommendations = [
        v for v in by_kind["contact_recommendation"] if isinstance(v, str)
    ]
    return {
        "self_description": self_descriptions[0] if self_descriptions else None,
        "services": by_kind["service"],
        "sectors": by_kind["sector"],
        "accreditations": accreditations,
        "frameworks": by_kind["framework"],
        "case_studies": [v for v in by_kind["case_study"] if isinstance(v, dict)],
        "offices": [v for v in by_kind["office"] if isinstance(v, dict)],
        "coverage_claim": (
            by_kind["coverage_claim"][0] if by_kind["coverage_claim"] else None
        ),
        "named_people": [v for v in by_kind["named_person"] if isinstance(v, dict)],
        "who_to_contact": (
            contact_recommendations[0] if contact_recommendations else ""
        ),
    }


def extract_site_attributes(firm_name: str, documents: list[dict[str, Any]],
                            award_context: list) -> dict[str, Any]:
    """Interpret every fetched page in bounded batches and retain provenance.

    Unlike the old implementation, no page is truncated to 6k and no combined
    corpus is cut at 24k. Additional v4-flash calls are made as needed. Lexical
    logic does not determine facts; the model extracts them and each accepted
    item must point to a supplied source chunk with a literal supporting excerpt.
    """
    batches, source_map, total_chars = _evidence_batches(documents)
    accepted: list[dict[str, Any]] = []
    errors: list[str] = []
    rejected_unquoted = 0

    for batch_number, batch in enumerate(batches, 1):
        corpus = "\n\n".join(
            f"[SOURCE {piece['source_id']} | {piece['url']}]\n{piece['text']}"
            for piece in batch
        )
        prompt = (
            REUSABLE_EVIDENCE_LEDGER_INSTRUCTIONS
            + "\n\nExtract procurement-relevant supplier facts from these website chunks. "
            "Return STRICT JSON: {\"evidence\": [...]}. Each evidence item "
            "must contain kind, value, source_id, excerpt, certainty.\n\n"
            "Allowed kinds and value shapes:\n"
            "- self_description: string (the firm's own positioning)\n"
            "- service: string (a concrete service explicitly offered)\n"
            "- sector: string (a sector/client type explicitly served)\n"
            "- accreditation: {name, body, signal}; signal must be one of "
            f"{list(_ACCRED_SIGNALS)}\n"
            "- framework: string (a named procurement framework membership)\n"
            "- case_study: {title, client, client_type, service, value_stated, "
            "outcome_stated}; a specific piece of work this organisation describes "
            "having delivered — a named project, a service in a named place, a "
            "beneficiary or partner story. Most providers, especially charities, "
            "never name a paying client or a contract value: set any field the page "
            "does not state to null rather than dropping the case study. Do not "
            "invent the missing fields; a titled delivery story with everything else "
            "null is still valid evidence. A generic service description is not a "
            "case study, and neither is a volunteer role or job vacancy however it "
            "is titled.\n"
            "- office: {town, address}\n"
            "- coverage_claim: string (explicit geographic reach)\n"
            "- named_person: {name, role}; someone who leads, owns, or speaks for the "
            "organisation. A directory of local-office or per-area service contacts is "
            "not this: skip those people entirely and instead emit each DISTINCT service "
            "name the directory repeats across locations once as a service, plus the "
            "areas as coverage_claim.\n"
            "- contact_recommendation: string (only when the page gives enough role context)\n\n"
            "- registration: {name, identifier, body} for an explicit legal, charity, or sector registration\n"
            "- regulatory_claim: {body, service, grade_or_result, date_stated} for a literal inspection/regulatory claim\n"
            "- delivery_model: string for an explicitly described way the firm delivers support\n"
            "- partnership: {partner, activity} for an explicitly named working relationship\n"
            "- group_relationship: {entity, relationship} for an explicit parent, subsidiary, group, or trading-name relationship\n\n"
            "For every item also return source_strength, subject_relationship, temporal_posture, "
            "and source_claim_date. source_strength is firm_primary for this confirmed official site. "
            "subject_relationship is legal_entity, trading_name, group, subsidiary, or service_brand. "
            "temporal_posture is current, historical, or undated. Use historical when the wording "
            "describes a past launch, closed service, anniversary history, or dated former activity; "
            "do not rewrite it as a current service. source_claim_date is the explicit publication or "
            "event date when supplied, otherwise null.\n\n"
            "Do not infer an "
            "accreditation, client, contract value, outcome, office, framework, or service. "
            "certainty is explicit or contextual. Capture all distinct useful evidence in "
            "these chunks, not "
            "an arbitrary top-N list. Navigation repetition is not separate evidence. Awards "
            "listed as context are not website case studies and must not be echoed.\n\n"
            f"Company: {firm_name}\n"
            f"Known award context (exclusion/context only): {award_context[:3]}\n"
            f"Batch: {batch_number}/{len(batches)}\n\n"
            f"WEBSITE CHUNKS:\n{corpus}"
        )
        result = flash_json(
            prompt,
            model=os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash"),
            temperature=0.0,
            attempts=3,
            timeout=90,
            stage="firm_site_evidence",
        )
        if result.get("error"):
            errors.append(f"batch {batch_number}: {str(result['error'])[:160]}")
            continue
        for raw in result.get("evidence") or []:
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get("kind") or "").strip()
            source_id = str(raw.get("source_id") or "").strip()
            excerpt = re.sub(r"\s+", " ", str(raw.get("excerpt") or "")).strip()
            value = raw.get("value")
            source = source_map.get(source_id)
            if kind not in _SITE_EVIDENCE_KINDS or source is None or value in (None, "", [], {}):
                continue
            source_text = re.sub(r"\s+", " ", source["text"]).lower()
            if not excerpt or excerpt.lower() not in source_text:
                rejected_unquoted += 1
                continue
            accepted.append({
                "kind": kind,
                "value": value,
                "source_url": source["url"],
                "source_id": source_id,
                "excerpt": excerpt,
                "certainty": (
                    "contextual" if raw.get("certainty") == "contextual" else "explicit"
                ),
                "source_strength": (
                    raw.get("source_strength")
                    if raw.get("source_strength") in {
                        "firm_primary", "authoritative_registry", "public_contract_record",
                        "client_or_partner", "weak_third_party",
                    } else "firm_primary"
                ),
                "subject_relationship": (
                    raw.get("subject_relationship")
                    if raw.get("subject_relationship") in {
                        "legal_entity", "trading_name", "group", "subsidiary", "service_brand",
                    } else "legal_entity"
                ),
                "temporal_posture": (
                    raw.get("temporal_posture")
                    if raw.get("temporal_posture") in {"current", "historical", "undated"}
                    else "undated"
                ),
                "source_claim_date": raw.get("source_claim_date"),
            })

    # De-duplicate repeated navigation/footer claims while retaining the first
    # exact page citation.
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in accepted:
        key = (item["kind"], _normalised_evidence_key(item["value"]))
        if key not in seen:
            seen.add(key)
            identity = json.dumps({
                "kind": item["kind"],
                "value": item["value"],
                "source_url": item["source_url"],
                "excerpt": item["excerpt"],
            }, ensure_ascii=False, sort_keys=True, default=str)
            item["evidence_id"] = (
                "E-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
            )
            deduped.append(item)

    out = _aggregate_site_evidence(deduped)
    out["evidence_items"] = deduped
    out["extraction"] = {
        "pages_seen": len(documents),
        "source_chunks": len(source_map),
        "source_characters": total_chars,
        "llm_calls": len(batches),
        "failed_batches": len(errors),
        "errors": errors,
        "rejected_without_literal_support": rejected_unquoted,
        "complete_corpus_processed": not errors,
    }
    return out


def crosscheck_case_studies(conn, supplier_id: int, case_studies: list) -> list:
    """Bridge the soft web claim to the hard graph: if a case study's named client matches
    a buyer this firm actually won from in our awards graph, mark it verified and backfill
    the value/date the website usually omits. The 30%->70% bridge."""
    if not supplier_id or not case_studies:
        return case_studies or []
    awards = conn.execute(
        "SELECT buyer, value, award_date FROM supplier_awards WHERE supplier_id=? AND buyer!=''",
        (supplier_id,)).fetchall()

    # generic procurement words can't carry a match (else 'X Trust' matches any NHS trust)
    generic = {"trust", "council", "services", "service", "foundation", "nhs", "borough",
               "county", "district", "city", "university", "hospitals", "hospital", "limited",
               "group", "authority", "combined", "care", "community", "partnership", "board",
               "integrated", "government", "department", "agency", "office", "centre", "center",
               "national", "royal", "metropolitan", "unitary", "health", "police", "fire",
               "rescue", "college", "school", "academy"}

    def toks(s):
        return {t for t in re.split(r"[^a-z0-9]+", (s or "").lower()) if len(t) > 3 and t not in generic}

    for cs in case_studies:
        if not isinstance(cs, dict) or not cs.get("client"):
            continue
        ct = toks(cs.get("client"))
        if not ct:  # nothing substantive to match on (all-generic name) -> can't verify
            continue
        for buyer, val, dt in awards:
            overlap = ct & toks(buyer)
            if overlap and len(overlap) / len(ct) >= 0.5:  # SUBSTANTIVE name match to a real buyer
                cs["graph_verified"] = True
                cs["graph_client"] = buyer
                if val and not cs.get("value_stated"):
                    cs["value_stated"] = val
                    cs["value_source"] = "awards_graph"
                if dt:
                    cs["graph_date"] = dt[:10]
                break
    return case_studies


_ROLE_MAILBOXES = {
    "info", "enquiries", "enquiry", "contact", "hello", "admin", "office",
    "sales", "marketing", "investors", "ir", "press", "media", "support",
    "help", "general", "mail", "reception", "accounts", "hr", "careers",
    "recruitment", "tenders", "bids", "procurement", "team",
}

# Role/relevant inboxes that are GOOD recipients for a TENDER card (a bid-function inbox is first-class
# for us, not a degraded fallback). RANK = relevance order; REJECT = never use. Anything else deliverable
# (a location@ head office, or a bare owner first-name) is accepted last as a real address.
_ROLE_INBOX_RANK = ("tenders", "tender", "bids", "bid", "procurement", "enquiries", "enquiry",
                    "info", "hello", "contact", "office", "general", "reception", "mail", "admin", "sales")
_ROLE_INBOX_REJECT = {"careers", "jobs", "recruitment", "hr", "marketing", "press", "media", "investors",
                      "investor", "investorrelations", "investor-relations", "shareholders", "shareholder",
                      "ir", "noreply", "no-reply", "donotreply", "do-not-reply", "webmaster", "postmaster",
                      "privacy", "gdpr", "dpo", "unsubscribe", "legal", "newsletter", "billing",
                      "support", "help", "helpdesk", "abuse", "spam"}
_PREFIX_LOG = _HERE.parent.parent / "data" / "inbox_prefixes.jsonl"


def _log_prefix(domain: str, prefix: str, decision: str) -> None:
    """Append every mailbox prefix we classify so the accept/reject policy can be reviewed daily."""
    try:
        with open(_PREFIX_LOG, "a") as fh:
            fh.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "domain": domain, "prefix": prefix, "decision": decision}) + "\n")
    except OSError:
        pass


def _best_role_inbox(email_records: list, domain: str) -> dict | None:
    """Best deliverable role/location inbox on the firm's domain for a tender card; logs every prefix seen.
    A location inbox is accepted as a head-office contact (matching the opportunity's location is a later
    refinement). Returns {'email','role'} or None."""
    best = None
    for r in email_records or []:
        em = str((r or {}).get("email") or "").lower()
        if "@" not in em or normalise_domain(em.split("@")[-1]) != domain or not plausible_contact_email(em):
            continue
        prefix = em.split("@", 1)[0]
        if prefix in _ROLE_INBOX_REJECT:
            _log_prefix(domain, prefix, "reject"); continue
        _log_prefix(domain, prefix, "accept")
        rank = _ROLE_INBOX_RANK.index(prefix) if prefix in _ROLE_INBOX_RANK else len(_ROLE_INBOX_RANK) + 1
        if best is None or rank < best[0]:
            best = (rank, em, prefix)
    return {"email": best[1], "role": best[2]} if best else None


def _email_matches_name(email: str, name: str) -> bool:
    """A visible email counts as a PERSON's only if its local-part shares a name token with them
    (jane.smith@ / j.smith@ -> 'Jane Smith'). Guards the trap where a stranger's address gets
    stapled to a CH director (VW: 'Ulrich Feuereis' + mike.orford@). A non-match isn't wasted —
    it's pattern evidence, and we derive the chosen person's address from the pattern instead."""
    local = (email or "").split("@", 1)[0].lower()
    toks = [t for t in re.split(r"[^a-z]+", (name or "").lower()) if len(t) >= 3]
    return bool(local and toks and any(t in local for t in toks))


def resolve_contact_route(
    name: str,
    website: str,
    *,
    site_catalog: list[dict[str, Any]] | None = None,
    site_documents: list[dict[str, Any]] | None = None,
    ch_people: list[dict[str, Any]] | None = None,
    site_people: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Make one bounded direct-site attempt to find an anchored email route.

    ``site_documents`` lets a caller that already fetched pages for this same
    domain (e.g. the Layer C website cohort's ``gather_pages`` call) hand the
    bodies over so they are reused instead of re-fetched. Candidate selection
    (catalogued URLs first, then the ``/contact``, ``/contact-us``, homepage
    guesses, capped at 4) is unchanged by this — a supplied catalogue does not
    suppress the guesses, because the catalogue is not proof the guessed URL
    was ever fetched (`detail_state` can be `"catalogued"`, meaning offered but
    never inspected). What changes is purely whether a candidate is fetched
    over the network: any candidate whose canonical URL matches a page already
    present in ``site_documents`` reuses that body. This is the actual fetch
    reduction — the common case is the homepage, which Layer C's own fetch
    already retrieved.

    ``site_people`` (Brief F) carries whoever the site read's own single model
    pass over these same pages (`site_understanding.extract_site_understanding`)
    already found in a leading/owning/speaking role — the LEGAL_ENTITY-only
    `named_person` evidence. This function makes no model call of its own to
    obtain them; it only receives what another stage already extracted. They
    are merged CH-first (``ch_people`` passed first to ``_merge_people``) so a
    Companies House officer for the same normalised name always wins the
    canonical entry; the website sighting still survives separately wherever
    the caller persists sightings (``graph_entities.persist_people``).
    """
    base = str(website or "").strip()
    domain = normalise_domain(base)
    if not domain:
        raise ValueError("contact-route resolution requires a confirmed website")
    if "://" not in base:
        base = f"https://{base}"
    base = base.rstrip("/")
    route_re = re.compile(r"\b(contact|about|team|people)\b", re.I)
    candidates: list[str] = []

    def offer(raw_url: str) -> None:
        canonical = _canonical_page_url(urljoin(base + "/", raw_url))
        parsed = urlparse(canonical)
        if (
            len(candidates) >= 4
            or canonical in candidates
            or parsed.scheme not in ("http", "https")
            or not same_registrable_domain(canonical, base)
            or Path(parsed.path.lower()).suffix in _SKIP_PAGE_SUFFIXES
        ):
            return
        candidates.append(canonical)

    catalogued = []
    for item in site_catalog or []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        roles = " ".join(str(role) for role in (item.get("roles") or []))
        match_text = " ".join(
            (str(item.get("url") or ""), str(item.get("anchor") or ""), roles)
        )
        if route_re.search(match_text):
            catalogued.append(item)
    catalogued.sort(
        key=lambda item: (
            0 if re.search(r"\bcontact\b", " ".join((
                str(item.get("url") or ""),
                str(item.get("anchor") or ""),
                " ".join(str(role) for role in (item.get("roles") or [])),
            )), re.I) else 1,
            -int(item.get("selection_score") or 0),
            str(item.get("url") or ""),
        )
    )
    for item in catalogued:
        offer(str(item["url"]))
    for guessed in ("/contact", "/contact-us", base):
        offer(guessed)

    body_cache: dict[str, dict[str, Any]] = {}
    for document in site_documents or []:
        if not isinstance(document, dict):
            continue
        raw_url = document.get("final_url") or document.get("url")
        if not raw_url:
            continue
        body_cache[_canonical_page_url(str(raw_url))] = document

    fetched = [body_cache[url] if url in body_cache else fetch(url) for url in candidates]
    pages_fetched = [
        {
            "url": doc.get("final_url") or doc.get("url"),
            "status": doc.get("status"),
            **({"error": doc.get("error")} if doc.get("error") else {}),
        }
        for doc in fetched
    ]
    documents = [
        doc for doc in fetched
        if not doc.get("error")
        and same_registrable_domain(doc.get("final_url") or doc.get("url"), base)
    ]
    contact = extract_contact_details(documents, website=base)
    same_domain = [
        record for record in contact.get("emails") or []
        if normalise_domain(record.get("domain")) == domain
    ]
    people = _merge_people(ch_people or [], site_people or [])
    linked = link_emails_to_people(same_domain, people)
    pattern = infer_domain_email_pattern(
        domain,
        [str(record.get("email") or "") for record in same_domain],
        [str(person.get("name") or "") for person in people],
    )
    anchored = bool(pattern.get("pattern") and pattern.get("evidence_emails"))
    pattern_conf = pattern.get("confidence")
    # The pages fetched above only see what THIS domain's own site publishes. A
    # firm whose site carries no address at all (no team page, no footer mailto)
    # is not thereby unreachable -- a bid-function inbox or a personal address is
    # commonly published elsewhere (award notices, directories, press releases).
    # `find_domain_email_pattern` already does exactly this ungated "@domain"
    # search and already supports `known_people=[]` (no name required). Reused
    # here, not reinvented. Bounded to the SAME single Oxylabs query (<=8
    # results) `enrich_firm()` already spends on this helper -- and skipped
    # entirely once the site itself already anchors a pattern, so a firm with a
    # working site contact never pays this cost.
    search_email_records: list[dict[str, Any]] = []
    # ALWAYS search, even when the site already yielded a role inbox (Bruce,
    # 2026-07-26). The site's `info@` is a floor, not a ceiling: one published
    # personal address of the form `j.jonson@` gives us the domain's naming
    # convention with no name attached (verified: -> `f.lastname`), and combined
    # with a named executive that constructs the exact address for the right
    # person -- rung 1-2 of the send ladder instead of an unaddressed role inbox.
    # One bounded query per firm is cheap against that.
    if True:
        try:
            searched = find_domain_email_pattern(
                domain,
                known_people=[str(p.get("name") or "") for p in people if p.get("name")],
                seed_emails=[str(record.get("email") or "") for record in same_domain],
                search_fn=email_pattern_search,
            )
        except Exception:
            searched = None
        if searched:
            search_email_records = searched.get("search_email_records") or []
            if searched.get("pattern"):
                pattern = searched
                anchored = bool(pattern.get("pattern") and pattern.get("evidence_emails"))
                pattern_conf = pattern.get("confidence")
    # GENERIC_MAILBOXES (role inboxes like tenders@/bids@) are deliberately excluded
    # from pattern EVIDENCE by infer_domain_email_pattern -- a role inbox says nothing
    # about a firstname.lastname convention. But it is exactly the address we want to
    # SEND to, so a publicly discovered role inbox must still reach the picker even
    # though it never anchors the naming pattern.
    role_inbox = _best_role_inbox(same_domain + search_email_records, domain)
    direct = [
        record for record in linked
        if record.get("person_name")
        and str(record.get("email") or "").split("@", 1)[0].lower()
        not in _ROLE_MAILBOXES
        and _email_matches_name(
            str(record.get("email") or ""),
            str(record.get("person_name") or ""),
        )
    ]
    person = pick_target_person(people)
    target: dict[str, Any] | None
    if direct:
        best = direct[0]
        target = {
            "name": best.get("person_name"),
            "email": best.get("email"),
            "send_eligible_basis": "observed_personal_email",
        }
    elif person and anchored and pattern_conf in ("high", "medium"):
        target = {
            **person,
            "candidate_email": generate_candidate_email(
                str(person.get("name") or ""), domain, str(pattern["pattern"])
            ),
            "send_eligible_basis": "anchored_pattern",
        }
    elif role_inbox:
        target = {
            "name": (person or {}).get("name") or f"{role_inbox['role']} inbox",
            "email": role_inbox["email"],
            "send_eligible_basis": "role_inbox",
        }
    elif person and anchored:
        target = {
            **person,
            "candidate_email": generate_candidate_email(
                str(person.get("name") or ""), domain, str(pattern["pattern"])
            ),
            "send_eligible_basis": "anchored_pattern_low",
        }
    else:
        target = None

    email = (
        (target or {}).get("email")
        or (target or {}).get("candidate_email")
    )
    basis = (target or {}).get("send_eligible_basis")
    send_ready = bool(
        email
        and basis in (
            "observed_personal_email",
            "anchored_pattern",
            "anchored_pattern_low",
            "role_inbox",
        )
    )
    evidence_pool = same_domain + search_email_records
    evidence_refs = []
    if email:
        evidence_refs.extend(
            record.get("source_url")
            for record in evidence_pool
            if record.get("email") == email
        )
    if basis in ("anchored_pattern", "anchored_pattern_low"):
        pattern_emails = set(pattern.get("evidence_emails") or [])
        evidence_refs.extend(
            record.get("source_url")
            for record in evidence_pool
            if record.get("email") in pattern_emails
        )
    evidence_refs = list(dict.fromkeys(ref for ref in evidence_refs if ref))
    if not send_ready and any(doc.get("error") for doc in fetched):
        errors = "; ".join(
            str(doc.get("error")) for doc in fetched if doc.get("error")
        )
        raise RuntimeError(f"contact page fetch failed: {errors}")
    if email and send_ready and basis == "role_inbox":
        reachability_status = "reachable_role_inbox"
    elif email and send_ready and (target or {}).get("name"):
        reachability_status = "reachable_named_person"
    elif email and send_ready:
        reachability_status = "reachable_generic_contact"
    else:
        reachability_status = "manual_research_required"
    return {
        "contact_name": (target or {}).get("name"),
        "email": email,
        "contact_basis": basis,
        "send_eligible_basis": basis,
        "status": reachability_status,
        "reachability_status": reachability_status,
        "send_ready": send_ready,
        "pages_fetched": pages_fetched,
        "evidence_refs": evidence_refs,
        "pattern": {
            "pattern": pattern.get("pattern"),
            "confidence": pattern.get("confidence"),
            "evidence_emails": pattern.get("evidence_emails"),
        },
    }

# Who should receive a tender card, in priority order (matched against role text).
ROLE_PRIORITY = (
    "bid", "tender", "business development", "commercial director", "head of public",
    "managing director", "md", "founder", "ceo", "chief executive", "director",
    "operations manager", "partner",
)


def pick_target_person(people: list[dict[str, Any]]) -> dict[str, Any] | None:
    for hint in ROLE_PRIORITY:
        for p in people:
            if hint in str(p.get("role") or "").lower():
                return dict(p)
    return dict(people[0]) if people else None


def hunt_person_emails(domain: str, people: list[dict[str, Any]], cap: int = 1) -> list[dict[str, Any]]:
    """The leak hunt: people publish their work email somewhere eventually — bid
    portals, council award PDFs, press releases, event programmes. One pattern-channel
    query per priority person (cached permanently, so re-runs are free)."""
    found: list[dict[str, Any]] = []
    ordered = []
    for hint in ROLE_PRIORITY:
        for p in people:
            if hint in str(p.get("role") or "").lower() and p not in ordered:
                ordered.append(p)
    for p in people:
        if p not in ordered:
            ordered.append(p)
    for person in ordered[:cap]:
        name = str(person.get("name") or "").strip()
        if not name:
            continue
        try:
            results = email_pattern_search(f'"{name}" "@{domain}"', max_results=6)
        except Exception:
            continue
        documents = [
            {"url": r.get("url"),
             "text": " ".join(str(r.get(k) or "") for k in ("title", "content", "snippet", "raw_content"))}
            for r in results or []
        ]
        discovered = extract_contact_details(documents, website=f"https://{domain}")
        for rec in discovered.get("emails") or []:
            if rec.get("domain") == domain:
                found.append({**rec, "person_name": name, "person_role": person.get("role"),
                              "extraction_method": "person_leak_search"})
    return found


def _merge_people(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Union by normalised name; first occurrence wins (CH passed first = trusted)."""
    seen: dict[str, dict[str, Any]] = {}
    for group in groups:
        for p in group or []:
            if not isinstance(p, dict) or not p.get("name"):
                continue
            key = re.sub(r"[^a-z]", "", str(p["name"]).lower())
            if key and key not in seen:
                seen[key] = p
    return list(seen.values())


def enrich_firm(firm: dict[str, Any]) -> dict[str, Any]:
    name = firm["name"]
    crn = (firm.get("crn") or "").strip()
    locality = firm.get("town") or firm.get("locality") or ""
    print(f"\n=== {name}{f' [{crn}]' if crn else ''}", flush=True)
    # Companies House first — authoritative directors + registered office, independent
    # of whether the website has a team page.
    ch = ch_firm_facts(crn) if crn else {}
    ch_people = ch.get("officers") or []
    # postcode cross-check: did we resolve the right company?
    feed_pc = re.sub(r"\s+", "", (firm.get("postcode") or "")).upper()
    if feed_pc and ch.get("registered_postcode"):
        ch["postcode_confirms_firm"] = (feed_pc == ch["registered_postcode"])
    site = resolve_website(name, locality=locality or ch.get("registered_town", ""),
                           crn=crn, postcode=ch.get("registered_postcode") or feed_pc)
    out: dict[str, Any] = {
        "firm": name,
        "crn": crn or None,
        "ch_facts": ch or None,
        "award_context": firm.get("award_context") or [],
        "matched_notice": firm.get("notice"),
        "resolved": site,
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if not site.get("website") or not site.get("identity_confirmed"):
        # No website resolved — but CH directors still give a named-contact floor.
        out["status"] = "ch_directors_no_website" if ch_people else "no_website_resolved"
        out["who_to_contact"] = pick_target_person(ch_people) or {"note": "none identified"}
        out["contacts"] = {"ch_directors": ch_people}
        return out
    print(f"  site: {site['website']} (score {site['score']})"
          f"{' +CH dirs:' + str(len(ch_people)) if ch_people else ''}", flush=True)
    documents = gather_pages(
        site["website"],
        requirements=firm.get("requirements") or None,
        profile_only=bool(firm.get("profile_only")),
        preferred_country="gb" if valid_crn(crn) else None,
    )
    out["pages_fetched"] = [
        {
            "url": d.get("final_url") or d.get("url"),
            "status": d.get("status"),
            "discovery_source": d.get("discovery_source"),
            "selection_score": d.get("selection_score"),
            "selection_reasons": d.get("selection_reasons") or [],
        }
        for d in documents
    ]
    out["site_discovery"] = documents[0].get("discovery_summary") if documents else {}
    out["site_catalog"] = documents[0].get("site_catalog") if documents else []
    contact = extract_contact_details(documents, website=site["website"])
    domain = site["domain"]
    sa = extract_site_attributes(name, documents, firm.get("award_context") or [])
    # IDENTITY GATE (the 'Kevin Spencer = magician' fix): a name-searched website is only trustworthy
    # as a source of the firm's SELF-DESCRIPTION / accreditations when we have a real CH anchor (a
    # valid CRN) that the postcode doesn't contradict. No valid anchor -> we matched a name, not a
    # company -> don't quote what the site says about itself.
    crn_ok = valid_crn(crn)
    site_verified = bool(site.get("identity_confirmed"))
    out["crn_valid"], out["site_verified"] = crn_ok, site_verified
    if not site_verified:
        sa["self_description"] = None
        sa["services"] = []
        sa["sectors"] = []
        sa["accreditations"] = []
        sa["frameworks"] = []
        sa["case_studies"] = []
        sa["offices"] = []
        sa["coverage_claim"] = None
        sa["named_people"] = []
        sa["evidence_items"] = []
        sa["verification"] = "unverified_identity"
    out["site_attributes"] = {k: sa.get(k) for k in
                              ("self_description", "services", "sectors", "accreditations",
                               "frameworks", "case_studies", "offices", "coverage_claim",
                               "named_people", "verification", "evidence_items",
                               "extraction")}
    site_people = [p for p in (sa.get("named_people") or []) if isinstance(p, dict) and p.get("name")]
    # CH directors first (authoritative), then website-scraped names.
    people = _merge_people(ch_people, site_people)
    if firm.get("profile_only"):
        same_domain = [
            record for record in contact.get("emails", [])
            if record.get("domain") == domain
        ]
        out["contacts"] = {
            "observed_emails": same_domain,
            "phones": (contact.get("phones") or [])[:3],
        }
        out["who_to_contact"] = pick_target_person(people) or {
            "note": "profile-only pass; contact route not investigated"
        }
        out["status"] = "profile_only"
        return out
    pattern = find_domain_email_pattern(
        domain,
        known_people=[str(p["name"]) for p in people],
        seed_emails=[r["email"] for r in contact.get("emails") or []],
        search_fn=email_pattern_search,
    )
    same_domain = [r for r in contact.get("emails", []) if r.get("domain") == domain]
    # The broad "@domain" search normally gives enough evidence to infer the convention.
    # Only spend one additional Oxylabs query on the highest-priority named person when
    # that broad search found no usable personal-email pattern.
    leak_hits = (
        hunt_person_emails(domain, people, cap=1)
        if people and not pattern.get("pattern")
        else []
    )
    linked = link_emails_to_people(same_domain + leak_hits, people)
    # leak hits arrive pre-linked; merge any the linker missed
    linked_emails = {r.get("email") for r in linked}
    linked += [h for h in leak_hits if h["email"] not in linked_emails]
    out["contacts"] = {
        "observed_emails": same_domain,
        "leak_hits": leak_hits,
        "linked": linked,
        "pattern": {k: pattern.get(k) for k in ("pattern", "confidence", "evidence_emails")},
        "phones": (contact.get("phones") or [])[:3],
    }
    anchored = bool(pattern.get("pattern")) and bool(
        [e for e in (list(pattern.get("evidence_emails") or []) + [h["email"] for h in leak_hits])
         if normalise_domain(e.split("@")[-1]) == domain]
    )
    pattern_conf = (pattern or {}).get("confidence")
    # the best DELIVERABLE mailbox actually found on the domain (bids@/tenders@/info@/location@). For a
    # "win this tender" card a bid-function inbox is a first-class recipient, not a degraded fallback.
    role_inbox = _best_role_inbox(same_domain + leak_hits, domain)
    # Direct observed personal email beats everything; else role-priority person.
    # Guard the generic-mailbox trap: a role inbox (investors@/info@/sales@) that
    # got linked to a director name is NOT that person's personal email and must
    # not count as an observed_personal_email send-floor (Softcat→investors@ lesson).
    direct = [r for r in linked if r.get("person_name")
              and r.get("email", "").split("@", 1)[0].lower() not in _ROLE_MAILBOXES
              and _email_matches_name(r.get("email", ""), r.get("person_name", ""))]
    person = pick_target_person(people)
    # Priority: observed personal > confident derived (pattern x director) > real role inbox > low-conf
    # derived (bare-firstname guess) > named-only. NOTE generate_candidate_email is (name, domain, pattern)
    # — the old call passed (pattern, name, domain), so the derive step silently returned None and
    # anchored_pattern never actually carried an email. Fixed here.
    if direct:
        best = direct[0]
        target = {"name": best.get("person_name"), "role": best.get("person_role"),
                  "email": best["email"], "send_eligible_basis": "observed_personal_email"}
        status = "named_contact_observed"
    elif person and anchored and pattern_conf in ("high", "medium"):
        target = dict(person)
        target["candidate_email"] = generate_candidate_email(str(person.get("name")), domain, str(pattern["pattern"]))
        target["send_eligible_basis"] = "anchored_pattern"
        status = "named_contact_pattern"
    elif role_inbox:
        target = {"name": (person or {}).get("name") or (role_inbox["role"] + " inbox"),
                  "role": (person or {}).get("role"), "email": role_inbox["email"],
                  "mailbox_role": role_inbox["role"], "send_eligible_basis": "role_inbox"}
        status = "role_inbox"
    elif person and anchored:
        target = dict(person)
        target["candidate_email"] = generate_candidate_email(str(person.get("name")), domain, str(pattern["pattern"]))
        target["send_eligible_basis"] = "anchored_pattern_low"
        status = "named_contact_pattern_low"
    elif person:
        target = dict(person)
        target["send_eligible_basis"] = "named_person_no_anchored_pattern"
        status = "person_known_email_unanchored"
    else:
        target = None
        status = "needs_research"
    out["llm_contact_reasoning"] = sa.get("who_to_contact")
    out["who_to_contact"] = target or {"note": "none identified"}
    out["status"] = status
    return out


def firms_from_db(limit: int, min_awards: int = 3) -> list[dict[str, Any]]:
    """Real firms from the awards graph, carrying the assets we already hold:
    CRN, postcode, town, plus their recent award titles as context."""
    import sqlite3
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT id, legal_name, crn, postcode, town, awards_count FROM suppliers"
        " WHERE crn IS NOT NULL AND crn!='' AND awards_count>=?"
        " ORDER BY awards_count DESC LIMIT ?",
        (min_awards, limit),
    ).fetchall()
    firms = []
    for sid, nm, crn, pc, town, _ac in rows:
        ctx = [r[0] for r in conn.execute(
            "SELECT title FROM supplier_awards WHERE supplier_id=? AND title!=''"
            " ORDER BY award_date DESC LIMIT 3", (sid,)).fetchall()]
        firms.append({"name": nm, "crn": crn, "postcode": pc, "town": town,
                      "award_context": ctx})
    return firms


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--firms-json", default=str(ORG_ROOT / "data" / "calibration_firms.json"))
    ap.add_argument("--from-db", type=int, default=0,
                    help="enrich top-N firms from the awards graph (with CRN/postcode)")
    ap.add_argument("--limit", type=int, default=10)
    args = ap.parse_args()
    if args.from_db:
        firms = firms_from_db(args.from_db)
    else:
        firms = json.loads(Path(args.firms_json).read_text())[: args.limit]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = []
    for firm in firms:
        result = enrich_firm(firm)
        path = OUT_DIR / f"{_slug(firm['name'])}.json"
        path.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n")
        summary.append({"firm": firm["name"], "status": result.get("status"),
                        "domain": (result.get("resolved") or {}).get("domain")})
        print(f"  -> {result.get('status')} ({path.name})", flush=True)
    print("\n" + json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

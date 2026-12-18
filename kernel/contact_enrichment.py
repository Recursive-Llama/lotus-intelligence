"""Deterministic public contact extraction and email-pattern inference."""

from __future__ import annotations

import html
import json
import re
import unicodedata
from collections import Counter
from typing import Any, Callable
from urllib.parse import unquote, urlparse

try:
    from first_names import is_first_name
except ImportError:  # gazetteer unavailable -> never read a bare token as a firstname (safe/conservative)
    def is_first_name(token: str | None) -> bool:
        return False


EMAIL_RE = re.compile(r"\b[A-Z0-9._%+'-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
MAILTO_RE = re.compile(r"""href\s*=\s*["']?\s*mailto:([^"'?>\s]+)""", re.IGNORECASE)
PHONE_RE = re.compile(
    r"(?<!\d)(?:(?:\+44\s?(?:\(0\)\s?)?)|(?:0))"
    r"(?:\d[\s().-]?){8,11}\d(?!\d)"
)
GENERIC_MAILBOXES = {
    # Template placeholders scraped from email-format sites ("first_initial '.' last@…",
    # RocketReach et al.) — never real mailboxes, must not count as pattern evidence.
    "first", "last", "firstname", "lastname", "first_initial", "firstinitial", "f", "fl",
    "name", "surname",
    "accounts",
    "admin",
    "commercial",
    "communications",
    "contact",
    "contactus",
    "careers",
    "enquiries",
    "enquiry",
    "hello",
    "help",
    "helpdesk",
    "info",
    "jobs",
    "london",  # location inboxes (london@, manchester@) read as personal to the classifier
    "mail",
    "marketing",
    "office",
    "press",
    "reception",
    "recruitment",
    "sales",
    "support",
    "team",
    # role mailboxes that don't reveal a name pattern (also keeps them from being read as a firstname)
    "bids", "bid", "tenders", "tender", "procurement", "control", "general", "operations", "ops",
    "noreply", "no-reply", "donotreply", "do-not-reply", "webmaster", "postmaster", "privacy",
    "gdpr", "dpo", "unsubscribe", "newsletter", "billing", "invoices", "finance", "hr", "legal",
    # common location inboxes (birmingham@, manchester@) otherwise read as a personal first name
    "birmingham", "manchester", "leeds", "glasgow", "edinburgh", "bristol", "cardiff", "liverpool",
    "sheffield", "nottingham", "newcastle", "leicester", "southampton", "portsmouth", "brighton",
    "plymouth", "exeter", "aberdeen", "dundee", "belfast", "swansea", "norwich", "york", "oxford",
    "cambridge", "reading", "coventry", "hull", "preston", "luton", "north", "south", "east", "west",
    "midlands", "scotland", "wales", "uk", "head", "headoffice",
}

# A promotable email must be a plausible deliverable address: obfuscated aggregator teasers
# ("s******@firm.com") and digit-prefixed scrape artefacts ("087info@") are not.
_VALID_EMAIL_LOCAL_RE = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")


def plausible_contact_email(email: str) -> bool:
    local = str(email or "").lower().split("@", 1)[0].strip()
    return bool(_VALID_EMAIL_LOCAL_RE.match(local)) and "*" not in email
PATTERNS = (
    "firstname.lastname",
    "firstname_lastname",
    "firstname-lastname",
    "firstnamelastname",
    "f.lastname",
    "flastname",
    "firstname",
    "firstname.l",
)

# Responsive web design names retina assets `example@example.invalid`, `example@example.invalid` — strings that
# are structurally identical to an email (example@example.invalid). The email regex happily matches
# them because `webp`/`png`/etc. satisfy the TLD class. Reject any "email" whose TLD is a file
# extension, or whose domain is a retina suffix (@2x / @3x-2). See ops/llm-model-routing.md
# sibling note in the contact pipeline; this guards BOTH broker and target enrichment.
NON_EMAIL_TLDS = {
    "webp", "png", "jpg", "jpeg", "gif", "svg", "avif", "ico", "bmp", "tif", "tiff",
    "css", "js", "mjs", "json", "woff", "woff2", "ttf", "eot", "otf",
    "mp4", "webm", "mov", "mp3", "wav", "ogg", "pdf", "zip", "map", "xml",
}
_RETINA_DOMAIN_RE = re.compile(r"^\d+x(?:[-_.]|$)")


def _looks_like_asset_email(email: str) -> bool:
    """True when an EMAIL_RE match is really an image/asset filename, not an address."""
    domain = email.rsplit("@", 1)[-1]
    tld = domain.rsplit(".", 1)[-1].lower()
    if tld in NON_EMAIL_TLDS:
        return True
    return bool(_RETINA_DOMAIN_RE.match(domain))


def normalise_domain(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    host = urlparse(raw if "://" in raw else f"https://{raw}").netloc
    return host.removeprefix("www.").split(":", 1)[0]


# Public suffixes where the registrable domain is the last THREE labels (foo.co.uk -> foo.co.uk,
# NOT co.uk). Without this, a naive "last two labels" comparison treats every .co.uk address as
# the same domain — defeating the contact domain-match gate for the common UK case.
_MULTI_LABEL_SUFFIXES = {
    "co.uk", "org.uk", "me.uk", "ltd.uk", "plc.uk", "net.uk", "sch.uk", "ac.uk", "gov.uk",
    "com.au", "net.au", "org.au", "co.nz", "co.za", "com.sg", "co.in", "com.br",
}


def registrable_domain(value: str | None) -> str:
    """eTLD+1, suffix-aware: acme.co.uk -> acme.co.uk, mail.acme.com -> acme.com."""
    d = normalise_domain(value)
    parts = d.split(".")
    if len(parts) <= 2:
        return d
    if ".".join(parts[-2:]) in _MULTI_LABEL_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def same_registrable_domain(a: str | None, b: str | None) -> bool:
    """True if two domains share the same registrable root (handles subdomains + multi-label TLDs)."""
    ra, rb = registrable_domain(a), registrable_domain(b)
    return bool(ra and rb and ra == rb)


def _decoded(value: str) -> str:
    return html.unescape(unquote(str(value or "")))


def _normalise_obfuscation(text: str) -> str:
    at_marker = r"(?:\s*(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\})\s*|\s+at\s+)"
    dot_marker = r"(?:\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\})\s*|\s+dot\s+)"
    return re.sub(dot_marker, ".", re.sub(at_marker, "@", text, flags=re.IGNORECASE), flags=re.IGNORECASE)


def _phone_display(value: str) -> str:
    display = re.sub(r"\s+", " ", value.strip(" \t\r\n,.;:"))
    digits_needed = 12 if display.startswith("+44") else 11
    digits_seen = 0
    end = 0
    for index, char in enumerate(display):
        if char.isdigit():
            digits_seen += 1
        end = index + 1
        if digits_seen == digits_needed:
            break
    return display[:end].strip()


def _add_email(
    found: dict[str, dict[str, Any]],
    email: str,
    *,
    method: str,
    source_url: str,
    expected_domain: str,
) -> None:
    clean = email.strip(" \t\r\n,.;:<>").lower()
    if not EMAIL_RE.fullmatch(clean):
        return
    if _looks_like_asset_email(clean):
        return
    domain = clean.rsplit("@", 1)[1]
    record = {
        "email": clean,
        "domain": domain,
        "source_url": source_url,
        "extraction_method": method,
        "matches_site_domain": bool(expected_domain and domain == expected_domain),
        "is_generic": clean.split("@", 1)[0] in GENERIC_MAILBOXES,
    }
    prior = found.get(clean)
    if prior is None or (prior["extraction_method"] != "mailto" and method == "mailto"):
        found[clean] = record


def extract_contact_details(
    documents: list[dict[str, Any]],
    *,
    website: str | None = None,
) -> dict[str, Any]:
    """Extract public emails/phones from fetched text and raw HTML."""
    expected_domain = normalise_domain(website)
    emails: dict[str, dict[str, Any]] = {}
    phones: dict[str, dict[str, Any]] = {}
    for document in documents:
        source_url = str(document.get("url") or document.get("final_url") or website or "")
        raw_html = _decoded(str(document.get("html") or ""))
        raw_text = _decoded(str(document.get("text") or ""))
        for match in MAILTO_RE.findall(raw_html):
            _add_email(
                emails,
                match.split("?", 1)[0],
                method="mailto",
                source_url=source_url,
                expected_domain=expected_domain,
            )
        for match in EMAIL_RE.findall(raw_text):
            _add_email(
                emails,
                match,
                method="visible",
                source_url=source_url,
                expected_domain=expected_domain,
            )
        normalised = _normalise_obfuscation(raw_text)
        if normalised != raw_text:
            for match in EMAIL_RE.findall(normalised):
                _add_email(
                    emails,
                    match,
                    method="obfuscated",
                    source_url=source_url,
                    expected_domain=expected_domain,
                )
        for match in PHONE_RE.findall(raw_text):
            display = _phone_display(match)
            digits = re.sub(r"\D", "", display)
            if 10 <= len(digits) <= 13:
                phones.setdefault(
                    digits,
                    {
                        "phone": display,
                        "source_url": source_url,
                        "extraction_method": "visible",
                    },
                )

    ranked_emails = sorted(
        emails.values(),
        key=lambda item: (
            not item["matches_site_domain"],
            item["is_generic"],
            item["extraction_method"] != "mailto",
            item["email"],
        ),
    )
    ranked_phones = list(phones.values())
    chosen_email = ranked_emails[0] if ranked_emails else None
    chosen_phone = ranked_phones[0] if ranked_phones else None
    return {
        "website_domain": expected_domain or None,
        "contact_email": chosen_email["email"] if chosen_email else None,
        "contact_email_confidence": "visible" if chosen_email else None,
        "contact_phone": chosen_phone["phone"] if chosen_phone else None,
        "emails": ranked_emails,
        "phones": ranked_phones,
    }


def _ascii_name_tokens(name: str) -> list[str]:
    ascii_name = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    words = re.findall(r"[a-z]+(?:['-][a-z]+)*", ascii_name.lower())
    return [re.sub(r"[^a-z]", "", word) for word in words]


def _name_parts(name: str) -> tuple[str, str] | None:
    tokens = _ascii_name_tokens(name)
    if len(tokens) < 2:
        return None
    return tokens[0], tokens[-1]


def generate_candidate_email_variants(person_name: str, domain: str, pattern: str) -> list[str]:
    parts = _name_parts(person_name)
    domain = normalise_domain(domain)
    if not parts or not domain or pattern not in PATTERNS:
        return []
    firstname, lastname = parts
    ascii_name = unicodedata.normalize("NFKD", str(person_name or "")).encode("ascii", "ignore").decode().lower()
    original_words = re.findall(r"[a-z]+(?:['-][a-z]+)*", ascii_name)
    surname_forms = [lastname]
    if original_words:
        punctuated = original_words[-1].replace("'", "")
        if punctuated not in surname_forms:
            surname_forms.append(punctuated)
    variants: list[str] = []
    for surname in surname_forms:
        values = {
            "firstname.lastname": f"{firstname}.{surname}",
            "firstname_lastname": f"{firstname}_{surname}",
            "firstname-lastname": f"{firstname}-{surname}",
            "firstnamelastname": f"{firstname}{surname}",
            "f.lastname": f"{firstname[0]}.{surname}",
            "flastname": f"{firstname[0]}{surname}",
            "firstname": firstname,
            "firstname.l": f"{firstname}.{surname[0]}",
        }
        candidate = f"{values[pattern]}@{domain}"
        if candidate not in variants:
            variants.append(candidate)
    return variants


def generate_candidate_email(person_name: str, domain: str, pattern: str) -> str | None:
    variants = generate_candidate_email_variants(person_name, domain, pattern)
    return variants[0] if variants else None


def link_emails_to_people(
    emails: list[dict[str, Any]],
    people: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Link observed personal addresses to already evidenced named people."""
    linked: list[dict[str, Any]] = []
    for record in emails:
        enriched = dict(record)
        if not record.get("is_generic"):
            for person in people:
                name = str(person.get("name") or "")
                for pattern in PATTERNS:
                    if record.get("email") in generate_candidate_email_variants(name, str(record.get("domain") or ""), pattern):
                        enriched["person_name"] = name
                        enriched["position"] = person.get("role") or person.get("position") or person.get("title")
                        enriched["matched_pattern"] = pattern
                        break
                if enriched.get("person_name"):
                    break
        linked.append(enriched)
    return linked


def _structural_pattern(local: str) -> str | None:
    """Infer the naming convention from an email local-part's STRUCTURE alone — no name needed.
    's.martin' -> f.lastname; 'sam.martin' -> firstname.lastname; 'sam.m' -> firstname.l.
    Plain 'smartin' returns None (can't tell flastname from firstnamelastname without a name)."""
    local = (local or "").lower().strip()
    if not local or local in GENERIC_MAILBOXES:
        return None
    if "." in local:
        left, right = local.split(".", 1)
        if "." in right:  # first.middle.last etc. — too ambiguous
            return None
        if len(left) == 1 and len(right) >= 2:
            return "f.lastname"
        if len(right) == 1 and len(left) >= 2:
            return "firstname.l"
        if len(left) >= 2 and len(right) >= 2:
            return "firstname.lastname"
        return None
    if local.count("_") == 1:
        return "firstname_lastname"
    if local.count("-") == 1:
        return "firstname-lastname"
    # no separator: a bare token is a firstname@ convention ONLY if it is a plausible FIRST NAME (Bruce).
    # 'john' -> firstname@ (so we can derive paul@ for our target without having seen John here); but a
    # brand ('pentreath'), role ('sales') or function ('complaints') is NOT a name and must not become a
    # firstname pattern (that fabricated example@example.invalid from pentreath@/complaints@/feedback@).
    # A name we don't recognise but have OBSERVED as a person at the firm is still caught upstream by
    # infer_domain_email_pattern's known-people pass; the gazetteer covers the unknown-but-common case.
    if local.isalpha() and 2 <= len(local) <= 14 and is_first_name(local):
        return "firstname"
    return None


def infer_domain_email_pattern(
    domain: str,
    evidence_emails: list[str],
    known_people: list[str],
) -> dict[str, Any]:
    """Infer a firm's naming convention from observed emails.

    Evidence per distinct email: a known-person match is authoritative (it pins which token is
    first vs last); otherwise the convention is read from the email's STRUCTURE alone, so an
    address like 's.martin@firm' counts as f.lastname evidence without our knowing whose it is.
    """
    domain = normalise_domain(domain)
    emails = sorted(
        {
            str(email).lower()
            for email in evidence_emails
            if str(email).lower().endswith(f"@{domain}")
            and str(email).split("@", 1)[0].lower() not in GENERIC_MAILBOXES
        }
    )
    email_meta: dict[str, dict[str, Any]] = {}
    for person in known_people:
        for pattern in PATTERNS:
            for candidate in generate_candidate_email_variants(person, domain, pattern):
                if candidate in emails and candidate not in email_meta:
                    email_meta[candidate] = {"person_name": person, "email": candidate, "pattern": pattern}
    for email in emails:
        if email not in email_meta:
            structural = _structural_pattern(email.split("@", 1)[0])
            if structural:
                email_meta[email] = {"person_name": None, "email": email, "pattern": structural}
    matches = list(email_meta.values())
    # Weighted scoring (2026-06-10): a known-person match pins which token is first vs last,
    # so it counts DOUBLE; structural-only evidence counts once. More distinct examples =
    # stronger conviction; any conflicting convention caps confidence at medium.
    scores: Counter = Counter()
    for match in matches:
        scores[match["pattern"]] += 2 if match.get("person_name") else 1
    if not scores:
        return {
            "domain": domain,
            "pattern": None,
            "confidence": "unknown",
            "evidence_emails": emails,
            "matched_evidence": [],
        }
    pattern, score = scores.most_common(1)[0]
    conflict = len(scores) > 1
    if score >= 3 and not conflict:
        confidence = "high"
    elif score >= 2:
        confidence = "medium"
    else:
        confidence = "low"
    return {
        "domain": domain,
        "pattern": pattern,
        "confidence": confidence,
        "pattern_score": score,
        "evidence_emails": emails,
        "matched_evidence": matches,
        "conflicting_patterns": sorted(scores) if conflict else [],
    }


def find_domain_email_pattern(
    domain: str,
    *,
    known_people: list[str],
    seed_emails: list[str] | None = None,
    search_fn: Callable[..., list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Search public snippets for known-person emails and infer the domain convention."""
    domain = normalise_domain(domain)
    evidence = list(seed_emails or [])
    search_results: list[dict[str, Any]] = []
    search_email_records: list[dict[str, Any]] = []
    if domain and search_fn is not None:
        search_results = search_fn(f'"@{domain}"', max_results=8, include_raw_content=True) or []
        documents = [
            {
                "url": row.get("url"),
                "text": " ".join(str(row.get(key) or "") for key in ("title", "content", "snippet", "raw_content")),
            }
            for row in search_results
        ]
        discovered = extract_contact_details(documents, website=f"https://{domain}")
        search_email_records = discovered["emails"]
        evidence.extend(record["email"] for record in discovered["emails"])
    pattern = infer_domain_email_pattern(domain, evidence, known_people)
    pattern["searched_public_web"] = bool(search_fn is not None)
    pattern["search_result_count"] = len(search_results)
    pattern["search_email_records"] = search_email_records
    return pattern


def pattern_contact_confidence(pattern_confidence: str) -> str:
    return {
        "high": "pattern_high",
        "medium": "pattern_medium",
        "low": "pattern_low",
    }.get(pattern_confidence, "unverified")


def pattern_evidence_json(pattern: dict[str, Any]) -> str:
    return json.dumps(pattern, ensure_ascii=False, sort_keys=True)

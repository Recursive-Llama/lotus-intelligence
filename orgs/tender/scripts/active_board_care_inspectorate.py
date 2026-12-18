#!/usr/bin/env python3
"""Bounded authoritative Care Inspectorate service-register retrieval.

This adapter records regulator facts.  It deliberately does not decide whether
a tender requirement is satisfied: registration and grades remain service-level
records for the guarded Stage C interpretation path.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable, Mapping, Sequence, TypedDict
from urllib.parse import urlencode
from urllib.request import Request, urlopen


API_URL = "https://www.careinspectorate.scot/api/search/care-services"
ADAPTER_VERSION = "care_inspectorate_register.v1"
DISCOVERY_VERSION = "care_inspectorate_provider_discovery.v3"
REGULATOR_EVIDENCE_VERSION = "care_inspectorate_reusable_evidence.v1"
CORROBORATION_VERSION = "care_inspectorate_provider_identity_corroboration.v1"
OSCR_CHARITY_DETAILS_URL = (
    "https://www.oscr.org.uk/about-charities/search-the-register/charity-details?number="
)

# These rules are deliberately not part of the default identity route. A caller
# must name one explicitly and provide a second-register corroborator; the
# unqualified route remains unique normalized exact provider name only.
REGISTER_COMPOSITE_KNOWN_AS = "register_composite_known_as"
REGISTER_EXTENDED_DASH_SUFFIX = "register_extended_dash_suffix"
OPT_IN_IDENTITY_RULES = frozenset({
    REGISTER_COMPOSITE_KNOWN_AS,
    REGISTER_EXTENDED_DASH_SUFFIX,
})


class OSCRCorroboratorRecord(TypedDict):
    """The required, capture-backed fields from an OSCR charity-details page."""
    charity_number: str
    legal_name: str
    known_as: str
    regulatory_type: str
    status: str
    source_content_address: str


class _OSCRCharityDetailsParser(HTMLParser):
    """Extract the narrow, labelled OSCR charity-details record without a DOM dependency."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._tags: list[tuple[str, set[str]]] = []
        self._rdfa: dict[str, list[str]] = {}
        self._charity_numbers: list[str] = []
        self._row_depth: int | None = None
        self._row_title: list[str] = []
        self._row_text: list[str] = []
        self.rows: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value for key, value in attrs}
        classes = set((values.get("class") or "").split())
        self._tags.append((tag, classes))
        charity_number = values.get("data-charity-number")
        if charity_number:
            self._charity_numbers.append(charity_number)
        property_name = values.get("property")
        content = values.get("content")
        if property_name and content:
            self._rdfa.setdefault(property_name, []).append(content)
        if tag == "div" and self._row_depth is None and "charitydetailrow" in classes:
            self._row_depth = len(self._tags)
            self._row_title = []
            self._row_text = []

    def handle_endtag(self, tag: str) -> None:
        if self._row_depth == len(self._tags) and tag == "div":
            title = _oscr_text(" ".join(self._row_title)).casefold().rstrip(":")
            value = _oscr_text(" ".join(self._row_text))
            if title and value:
                self.rows[title] = value
            self._row_depth = None
        if self._tags:
            self._tags.pop()

    def handle_data(self, data: str) -> None:
        if self._row_depth is None:
            return
        classes = {value for _, classes in self._tags for value in classes}
        if "title" in classes:
            self._row_title.append(data)
        if "text" in classes:
            self._row_text.append(data)

    def rdfa(self, property_name: str) -> str | None:
        values = self._rdfa.get(property_name) or []
        return next((_oscr_text(value) for value in values if _oscr_text(value)), None)

    def charity_number(self) -> str | None:
        return next((_oscr_text(value) for value in self._charity_numbers if _oscr_text(value)), None)


def _oscr_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _oscr_page_bytes(value: str | bytes) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode("utf-8")
    raise TypeError("OSCR charity-details fetch must return str or bytes")


def _oscr_content_address(page: str | bytes) -> str:
    return "OSCR-" + hashlib.sha256(_oscr_page_bytes(page)).hexdigest()


def parse_oscr_charity_details(
    page: str | bytes, *, expected_charity_number: str | None = None,
) -> OSCRCorroboratorRecord:
    """Parse one server-rendered OSCR charity-details capture exactly.

    The RDFa legal name and label are authoritative when present. The visible
    labelled field is retained as a fallback for ``known_as`` because OSCR also
    publishes it as a formal register assertion. All fields are required: a
    caller must turn a ``ValueError`` into a source-boundary receipt, not infer
    a missing value.
    """
    raw = _oscr_page_bytes(page)
    parser = _OSCRCharityDetailsParser()
    parser.feed(raw.decode("utf-8"))
    parser.close()
    charity_number = parser.charity_number()
    expected = _oscr_text(expected_charity_number).upper() if expected_charity_number else None
    if expected and charity_number != expected:
        raise ValueError("charity_number_mismatch")
    fields = {
        "charity_number": charity_number,
        "legal_name": parser.rdfa("rov:legalName"),
        "known_as": parser.rdfa("rdfs:label") or parser.rows.get("the name the charity is known by"),
        "regulatory_type": parser.rows.get("regulatory type"),
        "status": parser.rows.get("charity status"),
    }
    missing = sorted(name for name, value in fields.items() if not _oscr_text(value))
    if missing:
        raise ValueError("missing_required_field:" + ",".join(missing))
    return {
        **{name: _oscr_text(value) for name, value in fields.items()},
        "source_content_address": _oscr_content_address(raw),
    }


def _hash(value: Any, length: int = 20) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _date_from_epoch(value: Any) -> str | None:
    if value in (None, "", 0):
        return None
    return datetime.fromtimestamp(int(value), tz=timezone.utc).date().isoformat()


def _default_fetch(url: str) -> Mapping[str, Any]:
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "Lotus/3.0"})
    with urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def _service_class(record: Mapping[str, Any]) -> str:
    service_type = " ".join(str(record.get("service_type") or "").casefold().split())
    sector_type = " ".join(str(record.get("sector_type") or "").casefold().split())
    if service_type in {"housing support service", "housing support"}:
        return "housing_support"
    # These are controlled register labels.  In particular, "Without Care at
    # Home" is a different sector label, not a Care at Home service.
    if service_type in {"care at home service", "care at home"} or sector_type == "care at home":
        return "care_at_home"
    return "other"


def _normalize_service(record: Mapping[str, Any], provider_number: str) -> dict[str, Any]:
    if str(record.get("provider_number") or "") != provider_number:
        raise ValueError("Care Inspectorate result escaped the requested provider")
    grades = []
    for grade in record.get("current_grades") or []:
        value = int(grade.get("grade_value") or 0)
        grades.append({
            "indicator_code": grade.get("indicator_code"),
            "indicator_label": grade.get("indicator_label"),
            "grade_value": value,
            "grade_label": grade.get("grade_label"),
            "assessed": value > 0,
        })
    return {
        "care_service_number": record.get("care_service_number"),
        "name": record.get("name"),
        "provider_name": record.get("provider_name"),
        "provider_number": provider_number,
        "current_status": record.get("current_status"),
        "service_type": record.get("service_type"),
        "sector_type": record.get("sector_type"),
        "service_class": _service_class(record),
        "locality": record.get("locality"),
        "registration_date": _date_from_epoch(record.get("registration_date")),
        "latest_report_date": _date_from_epoch(record.get("latest_report_date")),
        "latest_report_url": record.get("latest_report_url"),
        "register_url": record.get("url"),
        "current_grades": grades,
        "assessed_grade_values": [item["grade_value"] for item in grades if item["assessed"]],
    }


def fetch_provider_register(
    provider_number: str, *, fetch_page: Callable[[str], Mapping[str, Any]] = _default_fetch,
    observed_at: str | None = None,
) -> dict[str, Any]:
    """Fetch and normalize every exact provider result with pagination receipts."""
    provider_number = str(provider_number or "").strip()
    if not provider_number:
        raise ValueError("Care Inspectorate provider number is required")
    pages, records, expected_total = [], [], None
    page = 1
    while True:
        query = urlencode({
            "provider_number": provider_number, "page": page, "mode": "cards",
            "ignore_location": 1,
        })
        url = f"{API_URL}?{query}"
        payload = fetch_page(url)
        pagination = payload.get("pagination") or {}
        meta = payload.get("meta") or {}
        if meta.get("exact_match") is not True or meta.get("lookup_type") != "provider":
            raise ValueError("Care Inspectorate response is not an exact provider lookup")
        if int(pagination.get("current_page") or 0) != page:
            raise ValueError("Care Inspectorate pagination is inconsistent")
        total = int(pagination.get("total") or 0)
        if expected_total is None:
            expected_total = total
        elif total != expected_total:
            raise ValueError("Care Inspectorate result total changed during pagination")
        batch = list(payload.get("results") or [])
        records.extend(_normalize_service(item, provider_number) for item in batch)
        pages.append({
            "page": page, "url": url, "result_count": len(batch),
            "payload_hash": _hash(payload, 64),
        })
        if not pagination.get("has_more"):
            break
        page += 1
        if page > int(pagination.get("total_pages") or 0):
            raise ValueError("Care Inspectorate has_more exceeds declared pages")
    if len(records) != expected_total:
        raise ValueError("Care Inspectorate pagination did not retrieve the declared total")
    service_numbers = [str(item.get("care_service_number") or "") for item in records]
    if not all(service_numbers) or len(set(service_numbers)) != len(service_numbers):
        raise ValueError("Care Inspectorate response contains missing or duplicate service numbers")
    active = [item for item in records if str(item.get("current_status")).casefold() == "active"]
    by_class = {
        key: [item for item in active if item["service_class"] == key]
        for key in ("care_at_home", "housing_support", "other")
    }
    provider_names = sorted({str(item.get("provider_name")) for item in records if item.get("provider_name")})
    result = {
        "contract_version": ADAPTER_VERSION,
        "provider_number": provider_number,
        "provider_names": provider_names,
        "observed_at": observed_at or datetime.now(timezone.utc).isoformat(),
        "source": {"authority": "Care Inspectorate", "api": API_URL, "pages": pages},
        "coverage": {
            "exact_provider_lookup": True, "declared_total": expected_total,
            "retrieved_total": len(records), "all_pages_retrieved": True,
        },
        "counts": {
            "all_services": len(records), "active_services": len(active),
            "active_care_at_home": len(by_class["care_at_home"]),
            "active_housing_support": len(by_class["housing_support"]),
        },
        "registration_posture": {
            "active_care_at_home_recorded": bool(by_class["care_at_home"]),
            "active_housing_support_recorded": bool(by_class["housing_support"]),
            "dual_service_classes_recorded": bool(by_class["care_at_home"] and by_class["housing_support"]),
            "requirement_satisfaction": "not_assessed",
        },
        "services": sorted(records, key=lambda item: str(item["care_service_number"])),
        "interpretation_guard": (
            "Grades are service-level current register values; zero means not assessed. "
            "Do not infer provider-wide grade compliance or tender satisfaction."
        ),
    }
    result["receipt_id"] = "CIR-" + _hash(result)
    return result


def _exact_name(value: Any) -> str:
    """The sole permitted provider-name normalization for regulator identity."""
    return " ".join(str(value or "").replace("\u2019", "'").replace("\u2018", "'").casefold().split())


_LEGAL_FORM_SUFFIXES = (
    " a scottish charitable incorporated organisation",
    " scottish charitable incorporated organisation",
    " a company limited by guarantee",
    " company limited by guarantee",
    " limited",
    " ltd.",
    " ltd",
    " plc",
)


def _legal_form_name(value: Any) -> tuple[str, str | None]:
    """Return an exact core plus the literal recognized trailing legal form."""
    normalized = _exact_name(value).strip(" ,.;:")
    for suffix in _LEGAL_FORM_SUFFIXES:
        if normalized.endswith(suffix):
            return normalized[:-len(suffix)].strip(" ,.;:"), suffix.strip()
    return normalized, None


def resolve_provider_legal_form_alias(discovery: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve only a unique legal-form suffix variant from a complete search.

    This is not fuzzy matching.  The query core must be literally identical after
    removing punctuation, and the provider candidate must differ only by one named
    legal-form suffix.  Trading-name, parent/group and lexical similarity remain out.
    """
    if discovery.get("contract_version") != DISCOVERY_VERSION:
        raise ValueError("legal-form alias resolution requires a provider discovery receipt")
    coverage = discovery.get("coverage") or {}
    if coverage.get("all_pages_retrieved") is not True:
        raise ValueError("legal-form alias resolution requires complete discovery coverage")
    query = str(discovery.get("query_original") or "")
    query_core, query_suffix = _legal_form_name(query)
    candidates = []
    for item in discovery.get("returned_candidates") or discovery.get("non_exact_candidates") or []:
        name = str(item.get("provider_name_original") or "")
        core, suffix = _legal_form_name(name)
        if core == query_core and suffix is not None and _exact_name(name) != _exact_name(query):
            candidates.append({
                "provider_name_original": name, "provider_number": str(item.get("provider_number") or ""),
                "query_core": query_core, "recognized_provider_legal_form": suffix,
                "query_legal_form": query_suffix,
            })
    unique = {(item["provider_name_original"], item["provider_number"]): item for item in candidates}
    values = sorted(unique.values(), key=lambda item: (item["provider_name_original"], item["provider_number"]))
    status = "unique_legal_form_alias" if len(values) == 1 else "ambiguous_legal_form_alias" if len(values) > 1 else "no_legal_form_alias"
    result = {
        "contract_version": "care_inspectorate_legal_form_alias.v1",
        "discovery_receipt_id": discovery.get("receipt_id"), "query_original": query,
        "query_core": query_core, "status": status, "candidates": values,
        "identity_rule": "unique_exact_core_after_named_trailing_legal_form_only",
        "trading_name_or_group_inference_performed": False,
    }
    result["receipt_id"] = "CIA-" + _hash(result)
    return result


def _complete_discovery_for_identity_rule(discovery: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Return a current complete discovery's query and regulator candidates.

    Rules may only relax the identity comparison over a content-addressed current
    discovery. In particular, an older receipt is not the current receipt merely because
    its fields happen to look compatible.
    """
    if discovery.get("contract_version") != DISCOVERY_VERSION:
        raise ValueError("identity rule requires the current provider discovery receipt")
    if (discovery.get("coverage") or {}).get("all_pages_retrieved") is not True:
        raise ValueError("identity rule requires complete discovery coverage")
    query = str(discovery.get("query_original") or "").strip()
    if not query:
        raise ValueError("identity rule requires the original supplier query")
    candidates = [dict(item) for item in discovery.get("returned_candidates") or []]
    if any(not str(item.get("provider_name_original") or "").strip() or
           not str(item.get("provider_number") or "").strip() for item in candidates):
        raise ValueError("identity rule requires direct provider identity candidates")
    return query, candidates


def _identity_rule_receipt(
    discovery: Mapping[str, Any], *, rule: str, candidates: Sequence[Mapping[str, Any]],
    rule_description: str,
) -> dict[str, Any]:
    unique = {
        (str(item.get("provider_name_original") or ""), str(item.get("provider_number") or "")): dict(item)
        for item in candidates
    }
    values = sorted(unique.values(), key=lambda item: (item["provider_name_original"], item["provider_number"]))
    status = ("unique_rule_candidate" if len(values) == 1 else
              "ambiguous_rule_candidate" if len(values) > 1 else "no_rule_candidate")
    result = {
        "contract_version": "care_inspectorate_provider_identity_rule.v1",
        "discovery_contract_version": DISCOVERY_VERSION,
        # This is the content address of the complete search before any
        # opt-in rule receipt is appended; using the final discovery receipt
        # here would create a circular hash chain.
        "discovery_search_receipt_id": discovery.get("search_receipt_id"),
        "query_original": discovery.get("query_original"),
        "identity_rule": rule,
        "identity_rule_description": rule_description,
        "status": status,
        "candidates": values,
        "trading_name_or_group_inference_performed": False,
    }
    result["receipt_id"] = "CIRL-" + _hash(result)
    return result


def resolve_provider_register_composite_known_as(discovery: Mapping[str, Any]) -> dict[str, Any]:
    """Match an exact side of the regulator's own ``X known as Y`` assertion.

    The entire published composite, both literal sides, and the matched side are
    retained.  This is not a generic alias, trading-name, or token similarity
    rule.
    """
    query, candidates = _complete_discovery_for_identity_rule(discovery)
    matches = []
    for item in candidates:
        name = str(item["provider_name_original"])
        parts = re.split(r"\s+known\s+as\s+", name, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) != 2 or not all(part.strip() for part in parts):
            continue
        matched_side = next((part.strip() for part in parts if _exact_name(part) == _exact_name(query)), None)
        if matched_side is not None:
            matches.append({
                **item,
                "register_composite_original": name,
                "register_composite_sides_original": [part.strip() for part in parts],
                "matched_register_side_original": matched_side,
            })
    return _identity_rule_receipt(
        discovery, rule=REGISTER_COMPOSITE_KNOWN_AS, candidates=matches,
        rule_description="exact supplier-name match to one literal side of the regulator-published 'X known as Y' composite",
    )


def resolve_provider_register_extended_dash_suffix(discovery: Mapping[str, Any]) -> dict[str, Any]:
    """Match only ``supplier exact name + ' - ' + register-published suffix``.

    This names a syntactic regulator assertion, rather than assuming that an
    arbitrary prefix or a lexical near-match is the supplier.  It remains opt-in
    because the descriptive suffix can still have legal-identity implications.
    """
    query, candidates = _complete_discovery_for_identity_rule(discovery)
    matches = []
    for item in candidates:
        name = str(item["provider_name_original"])
        prefix, separator, suffix = name.partition(" - ")
        if separator and suffix.strip() and _exact_name(prefix) == _exact_name(query):
            matches.append({
                **item,
                "register_extended_name_original": name,
                "register_exact_prefix_original": prefix,
                "register_descriptive_suffix_original": suffix,
            })
    return _identity_rule_receipt(
        discovery, rule=REGISTER_EXTENDED_DASH_SUFFIX, candidates=matches,
        rule_description="exact supplier-name prefix followed by the literal ' - ' delimiter and nonempty regulator-published suffix",
    )


def _enabled_identity_rules(value: Sequence[str] | None) -> tuple[str, ...]:
    rules = tuple(value or ())
    unknown = set(rules) - OPT_IN_IDENTITY_RULES
    if unknown:
        raise ValueError(f"unsupported Care Inspectorate opt-in identity rule(s): {', '.join(sorted(unknown))}")
    if len(set(rules)) != len(rules):
        raise ValueError("Care Inspectorate opt-in identity rules must be unique")
    return rules


def _corroboration_receipt(
    candidate: Mapping[str, Any], discovery: Mapping[str, Any], *, authority: str,
    status: str, match_basis: str | None, evidence: Mapping[str, Any],
    content_addresses: Mapping[str, str], observed_at: str | None,
) -> dict[str, Any]:
    """Receipt for one second-register identity attempt, successful or not."""
    result = {
        "contract_version": CORROBORATION_VERSION,
        "authority": authority,
        "status": status,
        "match_basis": match_basis,
        "supplier_id": discovery.get("supplier_id"),
        "care_inspectorate_candidate": {
            "provider_name_original": candidate.get("provider_name_original"),
            "provider_number": candidate.get("provider_number"),
            "identity_rule": candidate.get("identity_match_rule"),
            "discovery_search_receipt_id": discovery.get("search_receipt_id"),
        },
        "evidence": dict(evidence),
        "content_addresses": dict(content_addresses),
        "observed_at": observed_at or discovery.get("observed_at"),
    }
    result["receipt_id"] = "CIC-" + _hash(result)
    return result


def make_companies_house_corroborator(
    *, fetch_search: Callable[[str], Any], fetch_profile: Callable[[str], Mapping[str, Any]],
    observed_at: str | None = None,
) -> Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]:
    """Create an injectable Companies House corroborator.

    A bind requires exact normalized equality of the Care Inspectorate's full
    published provider name with both the selected CH search title and the CH
    profile's legal company name. Search only locates the profile; the profile
    is the legal-name confirmation.
    """
    def corroborate(candidate: Mapping[str, Any], discovery: Mapping[str, Any]) -> dict[str, Any]:
        provider_name = str(candidate.get("provider_name_original") or "")
        try:
            raw_search = fetch_search(str(discovery.get("query_original") or ""))
        except Exception as exc:
            return _corroboration_receipt(
                candidate, discovery, authority="Companies House", status="source_boundary",
                match_basis=None, evidence={"failure": f"search_failed:{type(exc).__name__}"},
                content_addresses={}, observed_at=observed_at,
            )
        records = raw_search.get("items") if isinstance(raw_search, Mapping) else raw_search
        if not isinstance(records, list):
            return _corroboration_receipt(
                candidate, discovery, authority="Companies House", status="source_boundary",
                match_basis=None, evidence={"failure": "invalid_search_shape"},
                content_addresses={"search": "CHS-" + _hash(raw_search, 64)}, observed_at=observed_at,
            )
        exact = [dict(item) for item in records if isinstance(item, Mapping)
                 and _exact_name(item.get("title")) == _exact_name(provider_name)
                 and str(item.get("company_number") or "").strip()]
        unique = {str(item["company_number"]): item for item in exact}
        search_address = "CHS-" + _hash(raw_search, 64)
        if len(unique) != 1:
            return _corroboration_receipt(
                candidate, discovery, authority="Companies House",
                status="no_unique_exact_legal_name_search_record", match_basis=None,
                evidence={"search_exact_candidates": [
                    {"company_number": item.get("company_number"), "title": item.get("title"),
                     "company_status": item.get("company_status")}
                    for item in sorted(unique.values(), key=lambda item: str(item["company_number"]))
                ]}, content_addresses={"search": search_address}, observed_at=observed_at,
            )
        search_record = next(iter(unique.values()))
        company_number = str(search_record["company_number"])
        try:
            profile = fetch_profile(company_number)
        except Exception as exc:
            return _corroboration_receipt(
                candidate, discovery, authority="Companies House", status="source_boundary",
                match_basis=None, evidence={"failure": f"profile_failed:{type(exc).__name__}",
                                             "company_number": company_number},
                content_addresses={"search": search_address}, observed_at=observed_at,
            )
        if not isinstance(profile, Mapping):
            return _corroboration_receipt(
                candidate, discovery, authority="Companies House", status="source_boundary",
                match_basis=None, evidence={"failure": "invalid_profile_shape", "company_number": company_number},
                content_addresses={"search": search_address}, observed_at=observed_at,
            )
        profile_address = "CHP-" + _hash(profile, 64)
        profile_name = str(profile.get("company_name") or "")
        same_number = str(profile.get("company_number") or "") == company_number
        exact_profile_name = _exact_name(profile_name) == _exact_name(provider_name)
        return _corroboration_receipt(
            candidate, discovery, authority="Companies House",
            status="confirmed" if same_number and exact_profile_name else "profile_identity_mismatch",
            match_basis="exact_legal_name_equality" if same_number and exact_profile_name else None,
            evidence={
                "search_record": {"company_number": company_number, "title": search_record.get("title"),
                                  "company_status": search_record.get("company_status")},
                "profile_record": {"company_number": profile.get("company_number"), "company_name": profile_name,
                                   "company_status": profile.get("company_status"), "etag": profile.get("etag")},
            }, content_addresses={"search": search_address, "profile": profile_address}, observed_at=observed_at,
        )
    return corroborate


def _oscr_known_as_matches_composite_other_name(
    candidate: Mapping[str, Any], supplier_legal_name: str, known_as: str,
) -> bool:
    """Allow only the other literal side of the CI-published known-as composite."""
    if candidate.get("identity_match_rule") != REGISTER_COMPOSITE_KNOWN_AS:
        return False
    sides = candidate.get("register_composite_sides_original") or []
    if not isinstance(sides, list):
        return False
    return any(
        _exact_name(side) != _exact_name(supplier_legal_name)
        and _exact_name(side) == _exact_name(known_as)
        for side in sides
    )


def make_oscr_corroborator(
    *,
    charity_number_for: Callable[[Mapping[str, Any], Mapping[str, Any]], str | None],
    fetch_page: Callable[[str], str | bytes],
    observed_at: str | None = None,
) -> Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]:
    """Create an injectable corroborator for one explicitly bound OSCR record.

    ``charity_number_for`` is deliberately a caller-supplied binding. The Care
    Inspectorate does not publish an OSCR number, so selecting one by name here
    would turn a register check into the very identity inference it must audit.
    """
    def corroborate(candidate: Mapping[str, Any], discovery: Mapping[str, Any]) -> dict[str, Any]:
        try:
            charity_number = _oscr_text(charity_number_for(candidate, discovery)).upper()
        except Exception as exc:
            return _corroboration_receipt(
                candidate, discovery, authority="OSCR", status="source_boundary", match_basis=None,
                evidence={"failure": f"charity_number_binding_failed:{type(exc).__name__}"},
                content_addresses={}, observed_at=observed_at,
            )
        if not re.fullmatch(r"SC\d{6}", charity_number):
            return _corroboration_receipt(
                candidate, discovery, authority="OSCR", status="source_boundary", match_basis=None,
                evidence={"failure": "invalid_charity_number_binding", "charity_number": charity_number},
                content_addresses={}, observed_at=observed_at,
            )
        url = OSCR_CHARITY_DETAILS_URL + charity_number
        try:
            page = fetch_page(url)
            page_address = _oscr_content_address(page)
        except Exception as exc:
            return _corroboration_receipt(
                candidate, discovery, authority="OSCR", status="source_boundary", match_basis=None,
                evidence={"failure": f"charity_details_fetch_failed:{type(exc).__name__}",
                          "charity_number": charity_number, "source_url": url},
                content_addresses={}, observed_at=observed_at,
            )
        try:
            record = parse_oscr_charity_details(page, expected_charity_number=charity_number)
        except Exception as exc:
            return _corroboration_receipt(
                candidate, discovery, authority="OSCR", status="source_boundary", match_basis=None,
                evidence={"failure": f"charity_details_parse_failed:{exc}",
                          "charity_number": charity_number, "source_url": url},
                content_addresses={"charity_details": page_address}, observed_at=observed_at,
            )
        provider_name = str(candidate.get("provider_name_original") or "")
        supplier_legal_name = str(discovery.get("query_original") or "")
        legal_matches_extended_name = _exact_name(record["legal_name"]) == _exact_name(provider_name)
        known_as_matches_other_name = (
            _exact_name(record["legal_name"]) == _exact_name(supplier_legal_name)
            and _oscr_known_as_matches_composite_other_name(candidate, supplier_legal_name, record["known_as"])
        )
        if legal_matches_extended_name:
            status, match_basis = "confirmed", "exact_legal_name_equality"
        elif known_as_matches_other_name:
            status, match_basis = "confirmed", "registered_known_as_with_exact_supplier_legal_name"
        else:
            status, match_basis = "record_identity_mismatch", None
        return _corroboration_receipt(
            candidate, discovery, authority="OSCR", status=status, match_basis=match_basis,
            evidence={"oscr_record": {**record, "source_url": url}},
            content_addresses={"charity_details": record["source_content_address"]}, observed_at=observed_at,
        )
    return corroborate


def corroborate_oscr_stub(
    candidate: Mapping[str, Any], discovery: Mapping[str, Any], *, record: OSCRCorroboratorRecord | None = None,
) -> dict[str, Any]:
    """Compatibility seam for callers that have not supplied an OSCR page binding.

    It remains deliberately non-confirming: production callers must use
    :func:`make_oscr_corroborator` with a capture-backed page fetcher.
    """
    return _corroboration_receipt(
        candidate, discovery, authority="OSCR", status="source_boundary", match_basis=None,
        evidence={"failure": "charity_number_binding_required", "record_supplied": record is not None},
        content_addresses={}, observed_at=None,
    )


def _confirmed_corroboration(receipt: Mapping[str, Any], candidate: Mapping[str, Any]) -> bool:
    target = receipt.get("care_inspectorate_candidate") or {}
    addresses = receipt.get("content_addresses") or {}
    return (
        receipt.get("contract_version") == CORROBORATION_VERSION
        and receipt.get("status") == "confirmed"
        and bool(receipt.get("authority"))
        and bool(receipt.get("match_basis"))
        and bool(addresses)
        and target.get("provider_name_original") == candidate.get("provider_name_original")
        and target.get("provider_number") == candidate.get("provider_number")
    )


def resolve_bound_provider_candidate(discovery: Mapping[str, Any]) -> dict[str, Any]:
    """Return the only candidate an executor may consume as an identity bind."""
    if discovery.get("contract_version") != DISCOVERY_VERSION:
        raise ValueError("provider bind requires the current discovery contract")
    if discovery.get("status") == "unique_exact_provider":
        candidates = list(discovery.get("exact_candidates") or [])
        if len(candidates) == 1:
            return dict(candidates[0])
    if discovery.get("status") == "unique_corroborated_identity_provider":
        candidates = list(discovery.get("selected_candidates") or [])
        if len(candidates) == 1:
            candidate = candidates[0]
            receipts = [item for rule in discovery.get("identity_rule_receipts") or []
                        for item in rule.get("corroboration_evidence") or []]
            if any(_confirmed_corroboration(item, candidate) for item in receipts):
                return dict(candidate)
    raise ValueError("Care Inspectorate discovery does not contain a consumable identity bind")


def _source_boundary(query: str, *, pages: Sequence[Mapping[str, Any]], reason: str,
                     observed_at: str | None) -> dict[str, Any]:
    result = {
        "contract_version": DISCOVERY_VERSION,
        "query_original": query,
        "query_normalized": _exact_name(query),
        "status": "source_boundary",
        "source": {"authority": "Care Inspectorate", "api": API_URL, "pages": list(pages)},
        "returned_candidates": [], "exact_candidates": [], "non_exact_candidates": [],
        "boundary_reason": reason,
        "observed_at": observed_at or datetime.now(timezone.utc).isoformat(),
    }
    result["receipt_id"] = "CID-" + _hash(result)
    return result


def discover_provider_by_name(
    supplier_name: str, *, fetch_page: Callable[[str], Mapping[str, Any]] = _default_fetch,
    observed_at: str | None = None, enabled_identity_rules: Sequence[str] | None = None,
    corroborators: Sequence[Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]]] | None = None,
    supplier_id: int | None = None,
) -> dict[str, Any]:
    """Retrieve every declared name-search page without treating API routing as ID.

    A malformed, changing, or inaccessible response is a source boundary.  It is
    deliberately distinct from a complete search with no exact provider name.
    """
    query = str(supplier_name or "").strip()
    if not query:
        raise ValueError("Care Inspectorate provider discovery requires a supplier name")
    identity_rules = _enabled_identity_rules(enabled_identity_rules)
    corroborator_list = tuple(corroborators or ())
    pages: list[dict[str, Any]] = []
    candidates: dict[tuple[str, str], dict[str, Any]] = {}
    unresolved_result_count = 0
    expected_total: int | None = None
    page = 1
    while True:
        url = f"{API_URL}?{urlencode({'q': query, 'page': page, 'mode': 'cards', 'ignore_location': 1})}"
        try:
            payload = fetch_page(url)
        except Exception as exc:  # transport is a coverage boundary, never a supplier result
            return _source_boundary(query, pages=pages, reason=f"fetch_failed:{type(exc).__name__}", observed_at=observed_at)
        if not isinstance(payload, Mapping):
            return _source_boundary(query, pages=pages, reason="invalid_non_object_payload", observed_at=observed_at)
        pagination, meta = payload.get("pagination") or {}, payload.get("meta") or {}
        echo = meta.get("query", payload.get("query"))
        if echo != query:
            return _source_boundary(query, pages=pages, reason="query_echo_mismatch", observed_at=observed_at)
        try:
            current_page, total, total_pages = int(pagination.get("current_page") or 0), int(pagination.get("total") or 0), int(pagination.get("total_pages") or 0)
        except (TypeError, ValueError):
            return _source_boundary(query, pages=pages, reason="invalid_pagination", observed_at=observed_at)
        if current_page != page or total_pages < page or total < 0:
            return _source_boundary(query, pages=pages, reason="inconsistent_pagination", observed_at=observed_at)
        if expected_total is None:
            expected_total = total
        elif total != expected_total:
            return _source_boundary(query, pages=pages, reason="unstable_pagination_total", observed_at=observed_at)
        batch = payload.get("results") or []
        if not isinstance(batch, list):
            return _source_boundary(query, pages=pages, reason="invalid_results", observed_at=observed_at)
        page_receipt = {"page": page, "url": url, "result_count": len(batch), "payload_hash": _hash(payload, 64),
                        "provider_identity_result_count": 0, "identityless_result_count": 0}
        pages.append(page_receipt)
        for item in batch:
            if not isinstance(item, Mapping):
                return _source_boundary(query, pages=pages, reason="invalid_result_record", observed_at=observed_at)
            name, number = str(item.get("provider_name") or "").strip(), str(item.get("provider_number") or "").strip()
            if not name or not number:
                # Search results include childminders/small settings with no provider
                # identity.  They remain part of search coverage, but are neither
                # provider candidates nor an ambiguity about this supplier.
                unresolved_result_count += 1
                page_receipt["identityless_result_count"] += 1
                continue
            page_receipt["provider_identity_result_count"] += 1
            candidates.setdefault((name, number), {"provider_name_original": name, "provider_number": number})
        has_more = pagination.get("has_more") is True
        if not has_more:
            if page != total_pages or sum(item["result_count"] for item in pages) != expected_total:
                return _source_boundary(query, pages=pages, reason="incomplete_pagination", observed_at=observed_at)
            break
        if page >= total_pages:
            return _source_boundary(query, pages=pages, reason="has_more_exceeds_declared_pages", observed_at=observed_at)
        page += 1
    returned = sorted(candidates.values(), key=lambda item: (item["provider_name_original"], item["provider_number"]))
    exact = [item for item in returned if _exact_name(item["provider_name_original"]) == _exact_name(query)]
    non_exact = [item for item in returned if item not in exact]
    result = {
        "contract_version": DISCOVERY_VERSION, "supplier_id": supplier_id,
        "query_original": query, "query_normalized": _exact_name(query),
        "source": {"authority": "Care Inspectorate", "api": API_URL, "pages": pages},
        "coverage": {"declared_total": expected_total, "retrieved_total": sum(item["result_count"] for item in pages),
                     "provider_identity_result_count": sum(item["provider_identity_result_count"] for item in pages),
                     "identityless_result_count": unresolved_result_count, "all_pages_retrieved": True},
        "returned_candidates": returned, "exact_candidates": exact, "non_exact_candidates": non_exact,
        "unresolved_result_count": unresolved_result_count,  # compatibility name; see coverage above
        "api_exact_match_hint": (payload.get("meta") or {}).get("exact_match"),
        "observed_at": observed_at or datetime.now(timezone.utc).isoformat(),
    }
    result["search_receipt_id"] = "CIS-" + _hash(result)
    rule_receipts = []
    opted_candidates: list[dict[str, Any]] = []
    if not exact:
        for rule in identity_rules:
            receipt = (resolve_provider_register_composite_known_as(result)
                       if rule == REGISTER_COMPOSITE_KNOWN_AS
                       else resolve_provider_register_extended_dash_suffix(result))
            corroboration_evidence = []
            for candidate in receipt["candidates"]:
                candidate["identity_match_rule"] = rule
                candidate_evidence = []
                for corroborator in corroborator_list:
                    try:
                        evidence = corroborator(candidate, result)
                    except Exception as exc:
                        evidence = _corroboration_receipt(
                            candidate, result, authority="unknown", status="source_boundary", match_basis=None,
                            evidence={"failure": f"corroborator_failed:{type(exc).__name__}"},
                            content_addresses={}, observed_at=observed_at,
                        )
                    if not isinstance(evidence, Mapping):
                        evidence = _corroboration_receipt(
                            candidate, result, authority="unknown", status="source_boundary", match_basis=None,
                            evidence={"failure": "invalid_corroborator_result"}, content_addresses={}, observed_at=observed_at,
                        )
                    candidate_evidence.append(dict(evidence))
                candidate["corroboration_evidence"] = candidate_evidence
                candidate["corroboration_receipt_ids"] = [
                    item.get("receipt_id") for item in candidate_evidence if _confirmed_corroboration(item, candidate)
                ]
                corroboration_evidence.extend(candidate_evidence)
                opted_candidates.append(dict(candidate))
            receipt["corroboration_evidence"] = corroboration_evidence
            receipt["binding_candidate_count"] = sum(
                any(_confirmed_corroboration(item, candidate) for item in candidate.get("corroboration_evidence") or [])
                for candidate in receipt["candidates"]
            )
            receipt.pop("receipt_id", None)
            receipt["receipt_id"] = "CIRL-" + _hash(receipt)
            rule_receipts.append(receipt)
    selected = exact
    if len(exact) == 1:
        status = "unique_exact_provider"
        selected = [{**exact[0], "identity_match_rule": "exact_name"}]
    elif len(exact) > 1:
        status = "identity_ambiguous"
    else:
        unique_corroborated = {
            (item["provider_name_original"], item["provider_number"]): item
            for item in opted_candidates
            if any(_confirmed_corroboration(evidence, item) for evidence in item.get("corroboration_evidence") or [])
        }
        unique_opted = {
            (item["provider_name_original"], item["provider_number"]): item
            for item in opted_candidates
        }
        if len(unique_corroborated) == 1:
            status = "unique_corroborated_identity_provider"
            selected = list(unique_corroborated.values())
        elif len(unique_corroborated) > 1:
            status = "identity_ambiguous"
            selected = sorted(unique_corroborated.values(), key=lambda item: (item["provider_name_original"], item["provider_number"]))
        elif len(unique_opted) == 1:
            status = "unique_uncorroborated_identity_candidate"
            selected = list(unique_opted.values())
        elif len(unique_opted) > 1:
            status = "identity_ambiguous"
            selected = sorted(unique_opted.values(), key=lambda item: (item["provider_name_original"], item["provider_number"]))
        else:
            status = "complete_no_exact_candidate"
    result.update({"status": status, "enabled_identity_rules": list(identity_rules),
                   "identity_rule_receipts": rule_receipts, "selected_candidates": selected})
    result["receipt_id"] = "CID-" + _hash(result)
    return result


def validate_provider_register(register: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a complete normalized exact-provider response before it is reused.

    This is intentionally factual only.  In particular, the presence of a weak
    grade in one service is retained in that service record rather than promoted
    to any provider-level conclusion.
    """
    normalized = json.loads(json.dumps(register, sort_keys=True, default=str))
    if normalized.get("contract_version") != ADAPTER_VERSION:
        raise ValueError("unsupported Care Inspectorate register contract")
    provider_number = str(normalized.get("provider_number") or "").strip()
    if not provider_number:
        raise ValueError("Care Inspectorate register lacks provider number")
    coverage = normalized.get("coverage") or {}
    if coverage.get("exact_provider_lookup") is not True or coverage.get("all_pages_retrieved") is not True:
        raise ValueError("Care Inspectorate register is not a complete exact provider lookup")
    if int(coverage.get("declared_total") or -1) != int(coverage.get("retrieved_total") or -2):
        raise ValueError("Care Inspectorate register pagination totals do not reconcile")
    services = normalized.get("services") or []
    if len(services) != int(coverage.get("retrieved_total") or -1):
        raise ValueError("Care Inspectorate register service count does not reconcile")
    numbers = [str(item.get("care_service_number") or "") for item in services]
    if not all(numbers) or len(numbers) != len(set(numbers)):
        raise ValueError("Care Inspectorate register has missing or duplicate service numbers")
    if any(str(item.get("provider_number") or "") != provider_number for item in services):
        raise ValueError("Care Inspectorate register contains another provider")
    counts = normalized.get("counts") or {}
    active = [item for item in services if str(item.get("current_status") or "").casefold() == "active"]
    if int(counts.get("all_services", -1)) != len(services) or int(counts.get("active_services", -1)) != len(active):
        raise ValueError("Care Inspectorate register counts do not reconcile")
    for key, service_class in (("active_care_at_home", "care_at_home"), ("active_housing_support", "housing_support")):
        if int(counts.get(key, -1)) != sum(item.get("service_class") == service_class for item in active):
            raise ValueError("Care Inspectorate service-class counts do not reconcile")
    if not str(normalized.get("observed_at") or "").strip() or not str(normalized.get("receipt_id") or "").strip():
        raise ValueError("Care Inspectorate register lacks observation receipt")
    supplied_receipt = normalized.pop("receipt_id")
    if supplied_receipt != "CIR-" + _hash(normalized):
        raise ValueError("Care Inspectorate register receipt does not match normalized result")
    normalized["receipt_id"] = supplied_receipt
    return normalized


def persist_provider_register(
    store: Any, register: Mapping[str, Any], *, supplier_id: int,
    supplier_name: str, supplier_crn: str | None,
    identity_route: str = "exact_name",
    corroboration_evidence: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Append source-backed regulator facts to the reusable evidence ledger.

    The board transition consumes the returned receipts read-only.  The regulator
    does not expose a Companies House number here, so the evidence deliberately
    records an exact-name/provider-number identity posture rather than inventing
    a CRN-backed join.
    """
    if getattr(store, "read_only", False):
        raise ValueError("Care Inspectorate evidence persistence requires a writable graph")
    from active_board_entity_evidence import promote_observation_proposals

    register = validate_provider_register(register)
    provider_names = [str(value) for value in register.get("provider_names") or [] if str(value).strip()]
    provider_number = register["provider_number"]
    if identity_route == "exact_name":
        identity_match_posture = "exact_name_and_provider_number_no_crn_backed_regulator_join"
        if _exact_name(supplier_name) not in {_exact_name(value) for value in provider_names}:
            raise ValueError("Care Inspectorate provider name does not exactly match the frozen supplier")
    elif identity_route == "legal_form_alias":
        # Re-run the same narrow identity rule at the persistence boundary.  A
        # caller cannot turn a fuzzy, trading-name or group candidate into graph
        # truth merely by selecting the alias route.
        alias = resolve_provider_legal_form_alias({
            "contract_version": DISCOVERY_VERSION,
            "receipt_id": "persistence-boundary",
            "query_original": supplier_name,
            "coverage": {"all_pages_retrieved": True},
            "returned_candidates": [
                {"provider_name_original": value, "provider_number": provider_number}
                for value in provider_names
            ],
        })
        if (
            alias.get("status") != "unique_legal_form_alias"
            or len(alias.get("candidates") or []) != 1
            or alias["candidates"][0].get("provider_number") != provider_number
        ):
            raise ValueError("Care Inspectorate provider name is not a unique validated legal-form alias")
        identity_match_posture = "unique_legal_form_alias_and_provider_number_no_crn_backed_regulator_join"
    elif identity_route == "corroborated":
        # Re-run the corroboration CHECK at the persistence boundary -- reusing the
        # exact same _confirmed_corroboration predicate discover_provider_by_name
        # applies before it ever selects a candidate. A caller cannot turn a fuzzy
        # candidate into graph truth merely by naming this route: it must supply
        # the actual confirmed, content-addressed corroboration receipt(s) that
        # discovery already obtained, and the check is re-derived from them here
        # against THIS register's own self-reported provider names/number -- never
        # trusted from the caller's route label alone, and no second network call
        # is made (the receipts are already content-addressed evidence).
        candidates = [
            {"provider_name_original": value, "provider_number": provider_number}
            for value in provider_names
        ]
        confirmed = any(
            _confirmed_corroboration(receipt, candidate)
            for receipt in (corroboration_evidence or ())
            for candidate in candidates
        )
        if not confirmed:
            raise ValueError(
                "Care Inspectorate corroborated route requires a confirmed corroboration "
                "receipt naming this exact provider name and number"
            )
        identity_match_posture = "corroborated_identity_and_provider_number_no_crn_backed_regulator_join"
    else:
        raise ValueError("unsupported Care Inspectorate identity route")
    manifest_url = f"{API_URL}?{urlencode({'provider_number': provider_number, 'mode': 'cards', 'ignore_location': 1})}"
    manifest = store.upsert_document(
        canonical_url=manifest_url, fetched_url=manifest_url,
        clean_text=json.dumps(register, sort_keys=True, separators=(",", ":")),
        raw_bytes=json.dumps(register, sort_keys=True, separators=(",", ":")),
        title=f"Care Inspectorate exact provider register: {provider_number}",
        source_authority="registry", page_type="generic",
        entity_links=[f"supplier:{supplier_id}"], discovered_by=["active_board_stage_c_official_register"],
        fetch_status="ok", content_type="application/json", fetched_at=register["observed_at"],
        fetch_tool_version=ADAPTER_VERSION,
    )
    manifest_chunk = next(chunk for chunk in store.all_chunks() if chunk.source_id == manifest.source_id)
    proposals: list[dict[str, Any]] = []
    service_receipts: dict[str, dict[str, Any]] = {}
    for service in register["services"]:
        service_number = str(service["care_service_number"])
        service_url = str(service.get("register_url") or service.get("latest_report_url") or
                          f"{manifest_url}&care_service_number={service_number}")
        serialized = json.dumps(service, sort_keys=True, separators=(",", ":"))
        document = store.upsert_document(
            canonical_url=service_url, fetched_url=service_url, clean_text=serialized,
            raw_bytes=serialized, title=f"Care Inspectorate service {service_number}",
            source_authority="registry", page_type="generic",
            entity_links=[f"supplier:{supplier_id}"], discovered_by=["active_board_stage_c_official_register"],
            fetch_status="ok", content_type="application/json", fetched_at=register["observed_at"],
            fetch_tool_version=ADAPTER_VERSION,
        )
        chunk = next(item for item in store.all_chunks() if item.source_id == document.source_id)
        source_ref = {"source_id": document.source_id, "source_version": document.source_version, "chunk_id": chunk.chunk_id}
        service_receipts[service_number] = source_ref
        semantic_key = _hash([supplier_id, provider_number, service_number], 32)
        proposals.append({
            "observation_id": "REO-" + _hash([semantic_key, document.source_id, document.source_version]),
            "schema_version": "reusable_entity_observation.v1", "entity_type": "supplier",
            "entity_id": str(supplier_id), "legal_entity_id": None,
            # The reusable schema has no regulator-provider relationship enum.
            # ``trading_name`` is the narrow admissible relationship; the object
            # retains the exact-name/no-CRN join posture explicitly.
            "subject_relationship": "trading_name", "predicate": "registration",
            "object_value": {
                "authority": "Care Inspectorate", "provider_number": provider_number,
                "provider_name": service.get("provider_name"), "identity_join_posture": identity_match_posture,
                "service": service,
            },
            "source_ref": source_ref, "excerpt": serialized,
            "source_strength": "authoritative_registry", "certainty": "explicit",
            "source_claim_date": service.get("latest_report_date"), "temporal_posture": "current",
            "observed_at": register["observed_at"], "valid_until": None,
            "origin_board_id": None, "origin_task_ids": [],
            "extractor_version": REGULATOR_EVIDENCE_VERSION, "semantic_key": semantic_key,
        })
    promotion = promote_observation_proposals(
        store, proposals, identity_confirmed_supplier_ids={str(supplier_id)},
    )
    if promotion["rejected"]:
        raise ValueError("Care Inspectorate reusable observations were rejected")
    observation_ids = [item["observation_id"] for item in proposals]
    return {
        "contract_version": REGULATOR_EVIDENCE_VERSION,
        "register_receipt_id": register["receipt_id"],
        "register_source_ref": {
            "source_id": manifest.source_id, "source_version": manifest.source_version,
            "chunk_id": manifest_chunk.chunk_id,
        },
        "supplier_provider_identity": {
            "supplier_id": int(supplier_id), "supplier_name": supplier_name, "supplier_crn": supplier_crn,
            "provider_name": provider_names, "provider_number": provider_number,
            "match_posture": identity_match_posture,
            "crn_backed_regulator_join": False,
            "supplier_crn_role": "local_frozen_supplier_anchor_only_not_present_in_regulator_record",
        },
        "service_observation_ids": observation_ids,
        "service_receipts": service_receipts,
        "register": register,
    }

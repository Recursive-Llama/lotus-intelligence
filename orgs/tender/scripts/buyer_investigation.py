#!/usr/bin/env python3
"""Grounded public-document research for one public-sector buyer.

Buyer research is document-led rather than page-led. Useful evidence is commonly
spread across corporate plans, procurement policies, commissioning strategies,
committee papers, contract registers and tender portals. Deterministic code owns
identity, catalogues, fetching, literal excerpts and evidence IDs; LLMs route and
interpret supplied documents.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import buyer_identity as bi
import doc_extract
import enrich_firm as ef
from contact_enrichment import normalise_domain, same_registrable_domain
from fetch_page import fetch as page_fetch
from flash_json import flash_json
from pdf_read import is_pdf_url, read_pdf_url
from tavily_search import search as tavily_search


MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")
PROFILE_DIMENSIONS = [
    {"dimension_id": "buyer_strategy", "label": "corporate priorities and outcomes"},
    {"dimension_id": "procurement_policy", "label": "procurement rules and sourcing policy"},
    {"dimension_id": "social_value", "label": "social value policy and priorities"},
    {"dimension_id": "environment", "label": "net zero and environmental commitments"},
    {"dimension_id": "local_sme", "label": "local economy, SME and voluntary-sector policy"},
    {"dimension_id": "pipeline_register", "label": "procurement pipeline and contract register"},
]
AUTHORITIES = {
    "current_tender_binding",
    "procurement_policy",
    "category_strategy",
    "corporate_strategy",
    "committee_record",
    "public_contract_record",
    "buyer_primary",
    "weak_third_party",
}
DOCUMENT_TYPES = {
    "current_tender",
    "corporate_plan",
    "procurement_strategy",
    "social_value_policy",
    "climate_policy",
    "local_economy_policy",
    "category_strategy",
    "market_position_statement",
    "contract_register",
    "procurement_pipeline",
    "committee_report",
    "prior_contract",
    "other",
}


def _hash(value, length: int = 16) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _canonical_url(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    query = urlencode([
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_")
        and key.lower() not in {"gclid", "fbclid"}
    ])
    path = re.sub(r"/+", "/", parsed.path or "/")
    return urlunparse((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        path,
        "",
        query,
        "",
    ))


def _name_tokens(name: str) -> list[str]:
    generic = {
        "council", "borough", "county", "district", "city", "authority",
        "metropolitan", "royal", "nhs", "trust", "foundation", "university",
        "college", "department", "ministry", "agency", "police", "fire",
        "housing", "association", "limited", "services", "service", "the",
    }
    return [
        token
        for token in re.findall(r"[a-z0-9]+", bi.normalize_name(name))
        if len(token) >= 4 and token not in generic
    ]


def identity_context(conn, buyer: str, buyer_id: int | None = None) -> dict:
    """Canonical buyer identity plus every known first-party domain/URL."""
    bi.ensure_schema(conn)
    buyer_id = buyer_id or bi.buyer_id_for_name(conn, buyer)
    canonical_name = buyer
    domains: list[str] = []
    urls: list[str] = []
    if buyer_id is not None:
        row = conn.execute(
            "SELECT name,website_domain,organisation_type FROM buyers WHERE id=?",
            (buyer_id,),
        ).fetchone()
        if row:
            canonical_name = row[0] or buyer
            if row[1]:
                domains.append(normalise_domain(row[1]))
            organisation_type = row[2]
        else:
            organisation_type = None
        observations = conn.execute(
            "SELECT website_url,buyer_profile_url,domain FROM buyer_observations "
            "WHERE buyer_id=? ORDER BY last_seen DESC",
            (buyer_id,),
        ).fetchall()
        for website_url, profile_url, domain in observations:
            for url in (website_url, profile_url):
                if url and str(url).startswith(("http://", "https://")):
                    urls.append(_canonical_url(url))
            if domain:
                domains.append(normalise_domain(domain))
    else:
        organisation_type = None
    domains = list(dict.fromkeys(domain for domain in domains if domain))
    urls = list(dict.fromkeys(urls))
    website = urls[0] if urls else (f"https://{domains[0]}/" if domains else None)
    return {
        "buyer_id": buyer_id,
        "buyer": canonical_name,
        "requested_name": buyer,
        "organisation_type": organisation_type,
        "website": website,
        "domains": domains,
        "known_urls": urls,
    }


def _profile_queries(buyer: str) -> list[dict]:
    return [
        {
            "query": f'"{buyer}" corporate plan priorities strategy',
            "purpose": "buyer_strategy",
        },
        {
            "query": f'"{buyer}" procurement strategy policy standing orders',
            "purpose": "procurement_policy",
        },
        {
            "query": f'"{buyer}" social value policy',
            "purpose": "social_value",
        },
        {
            "query": f'"{buyer}" net zero climate strategy',
            "purpose": "environment",
        },
        {
            "query": f'"{buyer}" local economy SME procurement policy',
            "purpose": "local_sme",
        },
        {
            "query": f'"{buyer}" procurement pipeline contract register',
            "purpose": "pipeline_register",
        },
    ]


def _category_queries(buyer: str, category: str, requirements: dict) -> list[dict]:
    scope = str(requirements.get("scope_summary") or "").strip()
    service = " ".join(
        str(item) for item in (requirements.get("required_services") or [])[:3]
    )
    subject = scope or service or category.replace("-", " ")
    return [
        {
            "query": f'"{buyer}" "{subject}" commissioning strategy',
            "purpose": "category_strategy",
        },
        {
            "query": f'"{buyer}" "{subject}" contract award procurement',
            "purpose": "category_history",
        },
        {
            "query": f'"{buyer}" "{subject}" committee report',
            "purpose": "category_decision_context",
        },
        {
            "query": f'"{buyer}" "{category.replace("-", " ")}" market position statement',
            "purpose": "category_strategy",
        },
    ]


def board_lens_recipe(
    *,
    buyer: str,
    category: str | None = None,
    requirements: dict | None = None,
    question: str | None = None,
    previous_queries: set[str] | None = None,
) -> dict:
    """Port buyer-investigation planning into a board buyer_lens task recipe.

    Active mode must spend only through board research, so this returns the
    official-document retrieval shape without calling the legacy query planner.
    """

    previous_queries = previous_queries or set()
    requirements = requirements or {}
    if category:
        planned = _category_queries(buyer, category, requirements)
    else:
        planned = _profile_queries(buyer)
    if question:
        planned.append({
            "query": f'"{buyer}" "{question}" committee procurement strategy',
            "purpose": "buyer_lens_question",
        })
    queries = [
        item for item in planned
        if item.get("query") and item.get("query") not in previous_queries
    ]
    return {
        "recipe_type": "buyer_lens_graph_enrichment",
        "source": "buyer_investigation",
        "legacy_planner": "buyer_investigation.plan_queries",
        "execution": "board_research_live_ladder",
        "source_classes": [
            "buyer_primary",
            "committee_record",
            "procurement_portal",
            "public_contract_record",
        ],
        "search_queries": queries,
        "material_prompt_changed": False,
    }


def search_catalog(
    queries: list[dict],
    *,
    previous_queries: set[str] | None = None,
    search: Callable[..., list] = tavily_search,
) -> tuple[list[dict], list[str]]:
    previous_queries = previous_queries or set()
    catalog: dict[str, dict] = {}
    tried: list[str] = []
    for planned in queries:
        query = re.sub(r"\s+", " ", str(planned.get("query") or "")).strip()
        if not query or query in previous_queries:
            continue
        tried.append(query)
        try:
            results = search(query, max_results=8) or []
        except Exception:
            results = []
        for result in results:
            url = str(result.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            canonical = _canonical_url(url)
            item = catalog.setdefault(canonical, {
                "url": canonical,
                "title": str(result.get("title") or ""),
                "snippet": " ".join(
                    str(result.get(key) or "")
                    for key in ("content", "snippet", "raw_content")
                )[:4000],
                "roles": [],
                "queries": [],
                "detail_state": "catalogued",
            })
            purpose = str(planned.get("purpose") or "")
            if purpose and purpose not in item["roles"]:
                item["roles"].append(purpose)
            if query not in item["queries"]:
                item["queries"].append(query)
    return list(catalog.values()), tried


def merge_catalog(*catalogs: list[dict]) -> list[dict]:
    merged: dict[str, dict] = {}
    for catalog in catalogs:
        for raw in catalog or []:
            url = _canonical_url(raw.get("url") or "")
            if not url.startswith(("http://", "https://")):
                continue
            item = merged.setdefault(url, {
                "url": url,
                "title": raw.get("title") or raw.get("anchor") or "",
                "snippet": raw.get("snippet") or "",
                "roles": [],
                "queries": [],
                "detail_state": raw.get("detail_state") or "catalogued",
            })
            for key in ("roles", "queries"):
                for value in raw.get(key) or []:
                    if value not in item[key]:
                        item[key].append(value)
            if raw.get("detail_state") == "inspected":
                item["detail_state"] = "inspected"
    return list(merged.values())


def route_catalog(
    *,
    buyer: str,
    identity: dict,
    catalog: list[dict],
    dimensions: list[dict],
    call: Callable[..., dict] = flash_json,
) -> tuple[list[dict], int]:
    available = [
        item for item in catalog or []
        if item.get("url") and item.get("detail_state") != "inspected"
    ]
    selected: list[dict] = []
    calls = 0
    valid_dimensions = {item["dimension_id"] for item in dimensions}
    for offset in range(0, len(available), 70):
        batch = available[offset:offset + 70]
        labelled = [{
            "id": f"B{offset + index}",
            "url": item.get("url"),
            "title": item.get("title"),
            "snippet": item.get("snippet"),
            "roles": item.get("roles") or [],
        } for index, item in enumerate(batch)]
        prompt = (
            "Route public documents for grounded research about one UK public-sector "
            "buyer. Select documents likely to contain direct evidence for the supplied "
            "dimensions. Prefer the buyer's own documents, official procurement portals, "
            "government records and committee systems. Reject generic directories, news "
            "commentary and namesakes. This is routing only, not interpretation. Select "
            "every materially useful document; do not impose an arbitrary top-N.\n\n"
            'STRICT JSON: {"selected":[{"id":str,"dimension_ids":[str],"reason":str}]}.\n\n'
            f"BUYER: {buyer}\nKNOWN DOMAINS: "
            f"{json.dumps(identity.get('domains') or [], ensure_ascii=False)}\n"
            f"DIMENSIONS: {json.dumps(dimensions, ensure_ascii=False)}\n"
            f"CATALOGUE: {json.dumps(labelled, ensure_ascii=False)}"
        )
        raw = call(
            prompt,
            model=MODEL,
            temperature=0.0,
            attempts=2,
            timeout=90,
            stage="buyer_catalog_route",
        )
        calls += 1
        by_id = {item["id"]: index for index, item in enumerate(labelled)}
        for choice in (raw or {}).get("selected") or []:
            choice_id = str((choice or {}).get("id") or "")
            if choice_id not in by_id:
                continue
            dimension_ids = [
                str(value)
                for value in (choice.get("dimension_ids") or [])
                if str(value) in valid_dimensions
            ]
            if not dimension_ids:
                continue
            original = dict(batch[by_id[choice_id]])
            original["dimension_ids"] = dimension_ids
            selected.append(original)
    return list({item["url"]: item for item in selected}.values()), calls


def _document_fetch(url: str) -> dict:
    if is_pdf_url(url):
        try:
            text = read_pdf_url(url)
        except Exception:
            text = ""
        return {
            "url": url,
            "final_url": url,
            "status": 200 if text else 0,
            "html": "",
            "text": text,
        }
    if re.search(r"\.(docx?|xlsx?|pptx?|zip)(?:$|[?#])", url, re.I) or "/Attachment/" in url:
        result = doc_extract.fetch_and_extract(url)
        return {
            "url": url,
            "final_url": url,
            "status": 200 if result.get("text") else 0,
            "html": "",
            "text": result.get("text") or "",
            "document_extract": {
                key: result.get(key)
                for key in ("method", "needs_vision", "error", "bytes")
            },
        }
    try:
        result = page_fetch(
            url,
            return_html=True,
            timeout_ms=25000,
            wait_for_networkidle=False,
        ) or {}
    except Exception:
        result = {}
    return {
        "url": url,
        "final_url": result.get("final_url") or url,
        "status": result.get("status") or 0,
        "html": result.get("html") or "",
        "text": result.get("text") or "",
    }


def fetch_selected(
    selected: list[dict],
    *,
    seen_urls: set[str] | None = None,
    fetch: Callable[[str], dict] = _document_fetch,
) -> tuple[list[dict], dict]:
    seen_urls = seen_urls if seen_urls is not None else set()
    safety_max = int(os.environ.get("TENDER_BUYER_FETCH_SAFETY_MAX", "24"))
    documents = []
    deferred = 0
    for candidate in selected:
        url = candidate["url"]
        if url in seen_urls:
            continue
        if len(documents) >= safety_max:
            deferred += 1
            continue
        seen_urls.add(url)
        page = fetch(url)
        page["buyer_dimension_ids"] = candidate.get("dimension_ids") or []
        page["buyer_queries"] = candidate.get("queries") or []
        documents.append(page)
    return documents, {
        "fetch_safety_max": safety_max,
        "safety_max_reached": deferred > 0,
        "candidates_deferred": deferred,
    }


def _own_source(url: str, identity: dict) -> bool:
    domain = normalise_domain(url)
    return any(
        same_registrable_domain(domain, known)
        for known in identity.get("domains") or []
    )


def extract_evidence(
    *,
    buyer: str,
    identity: dict,
    dimensions: list[dict],
    documents: list[dict],
    call: Callable[..., dict] = flash_json,
) -> tuple[list[dict], dict]:
    """Extract literal, buyer-specific policy/decision evidence from full documents."""
    batches, source_map, total_chars = ef._evidence_batches(documents)
    valid_dimensions = {item["dimension_id"] for item in dimensions}
    evidence: list[dict] = []
    rejected = 0
    errors = []
    name_tokens = _name_tokens(buyer)
    for batch_number, batch in enumerate(batches, 1):
        corpus = "\n\n".join(
            f"[SOURCE {piece['source_id']} | {piece['url']}]\n{piece['text']}"
            for piece in batch
        )
        prompt = (
            "Extract grounded evidence about one named UK public-sector buyer. Every "
            "item must cite a supplied source_id and include a short literal excerpt. "
            "Separate authority carefully: a current tender requirement can be binding; "
            "a procurement policy, category strategy or corporate plan is context; award "
            "and spend behaviour is observed elsewhere and is not in these documents. "
            "Never turn a general corporate ambition into a tender evaluation criterion. "
            "Reject generic public-sector statements and namesakes.\n\n"
            'STRICT JSON: {"evidence":[{"claim":str,"dimension_ids":[str],'
            '"source_id":str,"excerpt":str,'
            '"document_type":"current_tender|corporate_plan|procurement_strategy|'
            'social_value_policy|climate_policy|local_economy_policy|category_strategy|'
            'market_position_statement|contract_register|procurement_pipeline|committee_report|'
            'prior_contract|other",'
            '"authority":"current_tender_binding|procurement_policy|category_strategy|'
            'corporate_strategy|committee_record|public_contract_record|buyer_primary|'
            'weak_third_party",'
            '"relevance_scope":"general|category|opportunity",'
            '"published_date":str|null,"effective_until":str|null}]}.\n\n'
            f"BUYER: {buyer}\n"
            f"DIMENSIONS: {json.dumps(dimensions, ensure_ascii=False)}\n"
            f"BATCH: {batch_number}/{len(batches)}\n\nDOCUMENTS:\n{corpus}"
        )
        raw = call(
            prompt,
            model=MODEL,
            temperature=0.0,
            attempts=3,
            timeout=120,
            stage="buyer_evidence_extract",
        )
        if not isinstance(raw, dict) or raw.get("error"):
            errors.append(str((raw or {}).get("error") or "invalid response")[:180])
            continue
        for item in raw.get("evidence") or []:
            if not isinstance(item, dict):
                continue
            source = source_map.get(str(item.get("source_id") or ""))
            claim = re.sub(r"\s+", " ", str(item.get("claim") or "")).strip()
            excerpt = re.sub(r"\s+", " ", str(item.get("excerpt") or "")).strip()
            dimension_ids = [
                str(value)
                for value in item.get("dimension_ids") or []
                if str(value) in valid_dimensions
            ]
            if not source or not claim or not excerpt or not dimension_ids:
                rejected += 1
                continue
            source_text = re.sub(r"\s+", " ", source["text"]).casefold()
            if excerpt.casefold() not in source_text:
                rejected += 1
                continue
            own = _own_source(source["url"], identity)
            if not own and name_tokens and not any(
                token in source_text for token in name_tokens
            ):
                rejected += 1
                continue
            authority = str(item.get("authority") or "")
            if authority not in AUTHORITIES:
                authority = "buyer_primary" if own else "weak_third_party"
            if authority == "buyer_primary" and not own:
                authority = "weak_third_party"
            document_type = str(item.get("document_type") or "other")
            if document_type not in DOCUMENT_TYPES:
                document_type = "other"
            relevance_scope = str(item.get("relevance_scope") or "general")
            if relevance_scope not in ("general", "category", "opportunity"):
                relevance_scope = "general"
            value = {
                "claim": claim,
                "dimension_ids": dimension_ids,
                "document_type": document_type,
                "authority": authority,
                "relevance_scope": relevance_scope,
                "published_date": item.get("published_date"),
                "effective_until": item.get("effective_until"),
            }
            evidence_id = "B-" + _hash({
                "buyer_id": identity.get("buyer_id"),
                "buyer": buyer,
                "value": value,
                "url": source["url"],
                "excerpt": excerpt,
            })
            evidence.append({
                "evidence_id": evidence_id,
                "kind": "buyer_document_finding",
                "value": value,
                "source": authority,
                "source_url": source["url"],
                "excerpt": excerpt,
                "certainty": "explicit",
            })
    return list({item["evidence_id"]: item for item in evidence}.values()), {
        "pages_seen": len(documents),
        "source_chunks": len(source_map),
        "source_characters": total_chars,
        "llm_calls": len(batches),
        "errors": errors,
        "rejected_without_grounding": rejected,
    }


def _mark_inspected(catalog: list[dict], documents: list[dict]) -> list[dict]:
    inspected = {
        _canonical_url(document.get("url") or document.get("final_url") or "")
        for document in documents
    }
    out = []
    for raw in catalog or []:
        item = dict(raw)
        if _canonical_url(item.get("url") or "") in inspected:
            item["detail_state"] = "inspected"
        out.append(item)
    return out


def build_profile(
    conn,
    buyer: str,
    buyer_id: int | None = None,
    *,
    call: Callable[..., dict] = flash_json,
    search: Callable[..., list] = tavily_search,
    fetch: Callable[[str], dict] = _document_fetch,
) -> dict:
    identity = identity_context(conn, buyer, buyer_id)
    catalog, queries = search_catalog(_profile_queries(identity["buyer"]), search=search)
    # Known first-party URLs are useful catalogue seeds even when search misses them.
    seeds = [{
        "url": url,
        "title": "Known buyer website/profile",
        "snippet": "",
        "roles": ["buyer_strategy", "procurement_policy"],
        "queries": ["buyer_identity"],
        "detail_state": "catalogued",
    } for url in identity.get("known_urls") or []]
    catalog = merge_catalog(seeds, catalog)
    selected, route_calls = route_catalog(
        buyer=identity["buyer"],
        identity=identity,
        catalog=catalog,
        dimensions=PROFILE_DIMENSIONS,
        call=call,
    )
    documents, fetch_meta = fetch_selected(selected, fetch=fetch)
    evidence, extraction = extract_evidence(
        buyer=identity["buyer"],
        identity=identity,
        dimensions=PROFILE_DIMENSIONS,
        documents=documents,
        call=call,
    )
    return {
        "identity": identity,
        "website": identity.get("website"),
        "site_catalog": _mark_inspected(catalog, documents),
        "web_evidence": evidence,
        "research": {
            "queries_tried": queries,
            "catalog_entries": len(catalog),
            "selected_documents": len(selected),
            "documents_fetched": len(documents),
            "fetch": fetch_meta,
            "extraction": extraction,
            "llm_calls": route_calls + int(extraction.get("llm_calls") or 0),
        },
    }


def build_category_research(
    *,
    buyer: str,
    identity: dict,
    category: str,
    requirements: dict,
    existing_catalog: list[dict],
    call: Callable[..., dict] = flash_json,
    search: Callable[..., list] = tavily_search,
    fetch: Callable[[str], dict] = _document_fetch,
) -> dict:
    dimensions = [
        {"dimension_id": "category_strategy", "label": f"{category} strategy and outcomes"},
        {"dimension_id": "category_buying_pattern", "label": f"how the buyer procures {category}"},
        {"dimension_id": "incumbent_prior_contract", "label": "prior contract, incumbent and change context"},
        {"dimension_id": "delivery_mobilisation", "label": "category delivery and mobilisation expectations"},
    ]
    discovered, queries = search_catalog(
        _category_queries(buyer, category, requirements),
        search=search,
    )
    catalog = merge_catalog(existing_catalog, discovered)
    selected, route_calls = route_catalog(
        buyer=buyer,
        identity=identity,
        catalog=catalog,
        dimensions=dimensions,
        call=call,
    )
    documents, fetch_meta = fetch_selected(selected, fetch=fetch)
    evidence, extraction = extract_evidence(
        buyer=buyer,
        identity=identity,
        dimensions=dimensions,
        documents=documents,
        call=call,
    )
    return {
        "dimensions": dimensions,
        "site_catalog": _mark_inspected(catalog, documents),
        "web_evidence": evidence,
        "research": {
            "queries_tried": queries,
            "catalog_entries": len(catalog),
            "selected_documents": len(selected),
            "documents_fetched": len(documents),
            "fetch": fetch_meta,
            "extraction": extraction,
            "llm_calls": route_calls + int(extraction.get("llm_calls") or 0),
        },
    }


def plan_queries(
    *,
    buyer: str,
    dimensions: list[dict],
    unresolved: list[dict],
    requirements: dict,
    previous_queries: set[str],
    prior_questions: list[str],
    call: Callable[..., dict] = flash_json,
) -> list[dict]:
    if not unresolved:
        return []
    prompt = (
        "OBJECTIVE: Continue the investigation into how THIS buyer evaluates suppliers "
        "and what it actually rewards on THIS contract. We already hold the prior "
        "evidence-backed assessment and its unanswered questions below. For each still-open "
        "dimension, plan the narrowest official-document search that would resolve it.\n\n"
        "The answer usually lives in official buyer documents, procurement portals, "
        "committee records, contract registers, category strategies, or the current or prior "
        "tender. Return only searches materially different from those already tried, not "
        "answers.\n\n"
        'STRICT JSON: {"queries":[{"dimension_id":str,"query":str,"purpose":str}]}.\n\n'
        f"BUYER: {buyer}\n"
        f"REQUIREMENTS: {json.dumps(requirements, ensure_ascii=False)}\n"
        f"DIMENSIONS: {json.dumps(dimensions, ensure_ascii=False)}\n"
        f"UNRESOLVED: {json.dumps(unresolved, ensure_ascii=False)}\n"
        f"PRIOR QUESTIONS: {json.dumps(prior_questions, ensure_ascii=False)}\n"
        f"ALREADY TRIED: {json.dumps(sorted(previous_queries), ensure_ascii=False)}"
    )
    raw = call(
        prompt,
        model=MODEL,
        temperature=0.0,
        attempts=2,
        timeout=90,
        stage="buyer_investigation_query_plan",
    )
    valid = {item["dimension_id"] for item in unresolved}
    planned = []
    for item in (raw or {}).get("queries") or []:
        dimension_id = str((item or {}).get("dimension_id") or "")
        query = re.sub(r"\s+", " ", str((item or {}).get("query") or "")).strip()
        if dimension_id in valid and query and query not in previous_queries:
            planned.append({
                "dimension_id": dimension_id,
                "query": query,
                "purpose": str((item or {}).get("purpose") or "")[:200],
            })
    return list({item["query"]: item for item in planned}.values())


def investigate_catalog(
    *,
    buyer: str,
    identity: dict,
    dimensions: list[dict],
    initial_assessment: dict,
    catalog: list[dict],
    reassess: Callable[[list[dict]], dict],
    existing_evidence: list[dict] | None = None,
    seen_urls: set[str] | None = None,
    call: Callable[..., dict] = flash_json,
    fetch: Callable[[str], dict] = _document_fetch,
) -> dict:
    unresolved = [
        item for item in initial_assessment.get("items") or []
        if item.get("status") == "unknown"
    ]
    if not unresolved:
        return initial_assessment
    unresolved_ids = {item["dimension_id"] for item in unresolved}
    relevant_dimensions = [
        item for item in dimensions if item["dimension_id"] in unresolved_ids
    ]
    selected, route_calls = route_catalog(
        buyer=buyer,
        identity=identity,
        catalog=catalog,
        dimensions=relevant_dimensions,
        call=call,
    )
    documents, fetch_meta = fetch_selected(
        selected,
        seen_urls=seen_urls,
        fetch=fetch,
    )
    new_evidence, extraction = extract_evidence(
        buyer=buyer,
        identity=identity,
        dimensions=dimensions,
        documents=documents,
        call=call,
    )
    existing = {
        item.get("evidence_id"): item
        for item in existing_evidence or []
        if item.get("evidence_id")
    }
    added = [item for item in new_evidence if item["evidence_id"] not in existing]
    gathered = list(existing.values()) + added
    assessment = reassess(gathered) if added else initial_assessment
    llm_calls = (
        int(initial_assessment.get("llm_calls") or 0)
        + route_calls
        + int(extraction.get("llm_calls") or 0)
        + (int(assessment.get("assessment_llm_calls") or 0) if added else 0)
    )
    assessment["investigation_evidence"] = gathered
    assessment["catalog_research"] = {
        "catalog_entries": len(catalog or []),
        "selected_documents": len(selected),
        "documents_fetched": len(documents),
        "urls_fetched": [
            str(document.get("final_url") or document.get("url") or "")
            for document in documents
            if document.get("final_url") or document.get("url")
        ],
        "new_evidence": len(added),
        "fetch": fetch_meta,
        "extraction": extraction,
        "llm_calls": llm_calls,
    }
    assessment["research_stage"] = "catalog"
    assessment["llm_calls"] = llm_calls
    return assessment


def investigate(
    *,
    buyer: str,
    identity: dict,
    dimensions: list[dict],
    requirements: dict,
    initial_assessment: dict,
    reassess: Callable[[list[dict]], dict],
    existing_evidence: list[dict] | None = None,
    prior_memory: dict | None = None,
    call: Callable[..., dict] = flash_json,
    search: Callable[..., list] = tavily_search,
    fetch: Callable[[str], dict] = _document_fetch,
) -> dict:
    """Adaptive external research, continuing from previous questions/searches."""
    max_rounds = int(os.environ.get("TENDER_BUYER_INVESTIGATION_MAX_ROUNDS", "3"))
    prior_memory = prior_memory or {}
    prior_queries = {
        str(value).strip()
        for value in prior_memory.get("queries_tried") or []
        if str(value).strip()
    }
    prior_urls = {
        str(value).strip()
        for value in prior_memory.get("urls_fetched") or []
        if str(value).strip()
    }
    seen_queries = set(prior_queries)
    seen_urls = set(prior_urls)
    gathered = {
        item.get("evidence_id"): item
        for item in existing_evidence or []
        if item.get("evidence_id")
    }
    assessment = initial_assessment
    rounds = []
    total_calls = int(initial_assessment.get("llm_calls") or 0)
    stop_reason = "max_rounds_reached"
    for round_number in range(1, max_rounds + 1):
        unresolved = [
            item for item in assessment.get("items") or []
            if item.get("status") == "unknown"
        ]
        if not unresolved:
            stop_reason = "all_material_dimensions_resolved"
            break
        queries = plan_queries(
            buyer=buyer,
            dimensions=dimensions,
            unresolved=unresolved,
            requirements=requirements,
            previous_queries=seen_queries,
            prior_questions=prior_memory.get("unanswered_questions") or [],
            call=call,
        )
        total_calls += 1
        if not queries:
            stop_reason = "no_new_queries"
            break
        seen_queries.update(item["query"] for item in queries)
        discovered, _ = search_catalog(
            [
                {"query": item["query"], "purpose": item["dimension_id"]}
                for item in queries
            ],
            search=search,
        )
        for item in discovered:
            item["dimension_ids"] = [
                query["dimension_id"]
                for query in queries
                if query["query"] in (item.get("queries") or [])
            ]
        # Search results have already been semantically planned, but routing remains
        # necessary to reject namesakes and generic commentary.
        selected, route_calls = route_catalog(
            buyer=buyer,
            identity=identity,
            catalog=discovered,
            dimensions=dimensions,
            call=call,
        )
        total_calls += route_calls
        documents, fetch_meta = fetch_selected(
            selected, seen_urls=seen_urls, fetch=fetch
        )
        new_evidence, extraction = extract_evidence(
            buyer=buyer,
            identity=identity,
            dimensions=dimensions,
            documents=documents,
            call=call,
        )
        total_calls += int(extraction.get("llm_calls") or 0)
        added = [
            item for item in new_evidence
            if item["evidence_id"] not in gathered
        ]
        for item in added:
            gathered[item["evidence_id"]] = item
        record = {
            "round": round_number,
            "unresolved_before": len(unresolved),
            "queries": queries,
            "search_results": len(discovered),
            "selected_documents": len(selected),
            "documents_fetched": len(documents),
            "new_evidence": len(added),
            "fetch": fetch_meta,
            "extraction": extraction,
        }
        if not added:
            rounds.append(record)
            stop_reason = "no_new_grounded_evidence"
            break
        assessment = reassess(list(gathered.values()))
        total_calls += int(assessment.get("assessment_llm_calls") or 0)
        record["unresolved_after"] = sum(
            item.get("status") == "unknown"
            for item in assessment.get("items") or []
        )
        rounds.append(record)
    assessment["investigation_evidence"] = list(gathered.values())
    assessment["investigation"] = {
        "rounds": rounds,
        "queries_tried": sorted(seen_queries),
        "urls_fetched": sorted(seen_urls),
        "prior_queries_reused": len(prior_queries),
        "prior_urls_reused": len(prior_urls),
        "stop_reason": stop_reason,
        "complete": stop_reason == "all_material_dimensions_resolved",
        "max_rounds": max_rounds,
        "llm_calls": total_calls,
    }
    assessment["research_stage"] = "full"
    assessment["llm_calls"] = total_calls
    return assessment

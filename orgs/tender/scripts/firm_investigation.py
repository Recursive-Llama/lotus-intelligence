#!/usr/bin/env python3
"""Targeted evidence investigation for unresolved supplier requirements."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import enrich_firm as ef
import requirement_evidence as revidence
from contact_enrichment import normalise_domain, same_registrable_domain
from flash_json import flash_json
from pdf_read import is_pdf_url, read_pdf_url
from tavily_search import search as tavily_search


MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")
SOURCE_STRENGTHS = {
    "firm_primary",
    "authoritative_registry",
    "public_contract_record",
    "client_or_partner",
    "weak_third_party",
}


def _hash(value, length=16) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _canonical_search_url(url: str) -> str:
    parsed = urlparse(url)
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


def _unresolved(assessment: dict) -> list[dict]:
    return [
        item for item in assessment.get("items") or []
        if item.get("status") in ("unknown", "partial")
        and item.get("visibility") != "routine_declaration"
    ]


def _page_kind(candidate: dict) -> str:
    roles = set(candidate.get("roles") or [])
    if roles & {"credentials", "accreditations"}:
        return "accreditations"
    if "case_studies" in roles:
        return "case_studies"
    if "services" in roles:
        return "services"
    haystack = " ".join(
        str(candidate.get(key) or "") for key in ("url", "title", "anchor")
    ).casefold()
    if any(token in haystack for token in ("accredit", "certif", "membership")):
        return "accreditations"
    if any(token in haystack for token in ("case-stud", "project", "our-work")):
        return "case_studies"
    if "service" in haystack:
        return "services"
    return "other"


def _searched_entries(documents: list[dict]) -> list[dict]:
    entries = []
    seen = set()
    for document in documents:
        if not str(ef._document_text(document) or "").strip():
            continue
        for requirement_id in document.get("investigation_requirement_ids") or []:
            entry = {
                "url": document.get("final_url") or document.get("url"),
                "page_kind": document.get("investigation_page_kind") or "other",
                "requirement_id": requirement_id,
            }
            key = (entry["url"], entry["page_kind"], entry["requirement_id"])
            if entry["url"] and key not in seen:
                seen.add(key)
                entries.append(entry)
    return entries


def _reassess(
    reassess: Callable,
    evidence: list[dict],
    searched: list[dict],
) -> dict:
    parameters = inspect.signature(reassess).parameters.values()
    accepts_searched = any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        or parameter.name == "searched"
        for parameter in parameters
    )
    result = (
        reassess(evidence, searched=searched)
        if accepts_searched else reassess(evidence)
    )
    result["searched"] = searched
    return result


def _fallback_queries(
    firm: str,
    website: str | None,
    unresolved: list[dict],
) -> list[dict]:
    domain = normalise_domain(website or "")
    queries: list[dict] = []
    for item in unresolved:
        requirement = item["text"]
        requirement_id = item["requirement_id"]
        if domain:
            queries.append({
                "requirement_id": requirement_id,
                "query": f'site:{domain} "{requirement}"',
                "purpose": "supplier-site proof",
            })
        queries.append({
            "requirement_id": requirement_id,
            "query": f'"{firm}" "{requirement}"',
            "purpose": "external corroboration",
        })
    return queries


def board_task_recipe(
    *,
    firm: str,
    website: str | None,
    row: dict,
    previous_queries: set[str] | None = None,
) -> dict:
    """Port the legacy supplier-investigation query shape into a board task.

    This is deliberately deterministic: active-mode board research owns the live
    ladder and shared budget, so legacy planner LLM calls must not fire here.
    """

    previous_queries = previous_queries or set()
    requirement_id = str(
        row.get("obligation_id") or row.get("row_id") or row.get("requirement_id") or ""
    )
    text = str(row.get("proposition") or row.get("text") or row.get("proof_test") or "")
    unresolved = [{
        "requirement_id": requirement_id,
        "text": text,
        "status": "unknown",
        "visibility": row.get("visibility"),
    }]
    queries = [
        item for item in _fallback_queries(firm, website, unresolved)
        if item.get("query") not in previous_queries
    ]
    source_classes = ["supplier_site", "award_notice", "case_study"]
    family = str(row.get("family") or "")
    if row.get("kind") == "gate" or family == "contract_gate":
        source_classes = ["award_notice", "registry", "supplier_site"]
    elif family == "delivery_condition":
        source_classes = ["supplier_site", "contact_page", "case_study"]
    return {
        "recipe_type": "supplier_requirement_investigation",
        "source": "firm_investigation",
        "legacy_planner": "firm_investigation.plan_queries",
        "execution": "board_research_live_ladder",
        "source_classes": source_classes,
        "search_queries": queries,
        "material_prompt_changed": False,
    }


def plan_queries(
    *,
    firm: str,
    website: str | None,
    assessment: dict,
    requirements: dict,
    previous_queries: set[str],
    prior_questions: list[str] | None = None,
    call: Callable[..., dict] = flash_json,
) -> list[dict]:
    unresolved = _unresolved(assessment)
    if not unresolved:
        return []
    prompt = (
        "OBJECTIVE: Continue the investigation into whether THIS supplier can deliver "
        "THIS contract's unresolved requirements. We already hold the prior evidence-backed "
        "assessment and its unanswered questions below. For each unresolved requirement, "
        "identify the single most likely place the answer lives and write the narrowest "
        "query that would confirm or refute it.\n\n"
        "Service and case-study answers usually live on the supplier's own site; "
        "certifications in authoritative registers; delivered work in public award or "
        "contract records; and corroboration on named client or partner pages. Generic "
        "directories and broad news searches are unlikely to resolve the open question. "
        "Return only materially different queries, not answers.\n\n"
        'STRICT JSON: {"queries":[{"requirement_id":str,"query":str,"purpose":str}]}.\n\n'
        f"SUPPLIER: {firm}\nWEBSITE: {website or ''}\n"
        f"SCOPE: {requirements.get('scope_summary') or ''}\n"
        f"UNRESOLVED: {json.dumps(unresolved, ensure_ascii=False)}\n"
        f"PRIOR UNANSWERED QUESTIONS: "
        f"{json.dumps(prior_questions or [], ensure_ascii=False)}\n"
        f"ALREADY TRIED: {json.dumps(sorted(previous_queries), ensure_ascii=False)}"
    )
    raw = call(
        prompt,
        model=MODEL,
        temperature=0.0,
        attempts=2,
        timeout=60,
        stage="firm_investigation_query_plan",
    )
    valid_ids = {item["requirement_id"] for item in unresolved}
    planned = []
    for item in raw.get("queries") or []:
        if not isinstance(item, dict):
            continue
        query = re.sub(r"\s+", " ", str(item.get("query") or "")).strip()
        requirement_id = str(item.get("requirement_id") or "")
        if (
            query
            and query not in previous_queries
            and requirement_id in valid_ids
        ):
            planned.append({
                "requirement_id": requirement_id,
                "query": query,
                "purpose": str(item.get("purpose") or "")[:200],
            })
    if not planned:
        planned = [
            item for item in _fallback_queries(firm, website, unresolved)
            if item["query"] not in previous_queries
        ]
    # Stable de-duplication; this is not a relevance cutoff.
    return list({item["query"]: item for item in planned}.values())


def search_queries(
    queries: list[dict],
    *,
    search: Callable[..., list] = tavily_search,
) -> list[dict]:
    candidates: dict[str, dict] = {}
    for planned in queries:
        try:
            results = search(planned["query"], max_results=8) or []
        except Exception:
            results = []
        for result in results:
            url = str(result.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            canonical = _canonical_search_url(url)
            candidate = candidates.setdefault(canonical, {
                "url": canonical,
                "title": str(result.get("title") or ""),
                "snippet": " ".join(
                    str(result.get(key) or "")
                    for key in ("content", "snippet", "raw_content")
                )[:4000],
                "requirement_ids": [],
                "queries": [],
            })
            if planned["requirement_id"] not in candidate["requirement_ids"]:
                candidate["requirement_ids"].append(planned["requirement_id"])
            candidate["queries"].append(planned["query"])
    return list(candidates.values())


def route_results(
    *,
    firm: str,
    website: str | None,
    candidates: list[dict],
    call: Callable[..., dict] = flash_json,
) -> list[dict]:
    if not candidates:
        return []
    selected: list[dict] = []
    for offset in range(0, len(candidates), 60):
        batch = candidates[offset:offset + 60]
        labelled = [{
            "id": f"S{offset + index}",
            "url": item["url"],
            "title": item["title"],
            "snippet": item["snippet"],
            "requirement_ids": item["requirement_ids"],
        } for index, item in enumerate(batch)]
        prompt = (
            "Select search results worth fetching to verify a named supplier's unresolved "
            "contract requirements. Select supplier-owned pages, authoritative registers, "
            "public procurement records and credible named client/partner pages. Reject "
            "generic directories, unrelated namesakes and pages whose snippet cannot plausibly "
            "identify the supplier. This is routing only, not evidence extraction.\n\n"
            'STRICT JSON: {"selected":[{"id":str,"reason":str}]}.\n\n'
            f"SUPPLIER: {firm}\nKNOWN WEBSITE: {website or ''}\n"
            f"RESULTS: {json.dumps(labelled, ensure_ascii=False)}"
        )
        raw = call(
            prompt,
            model=MODEL,
            temperature=0.0,
            attempts=2,
            timeout=60,
            stage="firm_investigation_result_route",
        )
        by_id = {item["id"]: index for index, item in enumerate(labelled)}
        chosen = set()
        for item in raw.get("selected") or []:
            result_id = str((item or {}).get("id") or "")
            if result_id in by_id:
                chosen.add(by_id[result_id])
        if not chosen:
            # A router failure should not erase search results. The extraction
            # stage still has strict subject-identity and literal-quote gates.
            chosen = set(range(len(batch)))
        selected.extend(batch[index] for index in sorted(chosen))
    return selected


def fetch_candidates(
    candidates: list[dict],
    *,
    seen_urls: set[str],
    fetch: Callable[..., dict] = ef.fetch,
) -> tuple[list[dict], dict]:
    safety_max = int(os.environ.get(
        "TENDER_INVESTIGATION_FETCH_SAFETY_MAX", "18"
    ))
    documents = []
    remaining = 0
    for candidate in candidates:
        url = candidate["url"]
        if url in seen_urls:
            continue
        if len(documents) >= safety_max:
            remaining += 1
            continue
        seen_urls.add(url)
        if is_pdf_url(url):
            try:
                text = read_pdf_url(url)
            except Exception:
                text = ""
            page = {
                "url": url,
                "final_url": url,
                "status": 200 if text else 0,
                "html": "",
                "text": text,
            }
        else:
            page = fetch(url)
        page["investigation_requirement_ids"] = candidate["requirement_ids"]
        page["investigation_queries"] = candidate["queries"]
        page["investigation_page_kind"] = (
            candidate.get("page_kind") or _page_kind(candidate)
        )
        documents.append(page)
    return documents, {
        "fetch_safety_max": safety_max,
        "safety_max_reached": remaining > 0,
        "candidates_deferred": remaining,
    }


def _default_source_strength(url: str, website: str | None) -> str:
    domain = normalise_domain(url)
    if website and same_registrable_domain(domain, normalise_domain(website)):
        return "firm_primary"
    if domain.endswith(".gov.uk"):
        return "public_contract_record"
    if any(token in domain for token in ("register", "accredit", "certif", "cqc.org")):
        return "authoritative_registry"
    return "client_or_partner"


def extract_evidence(
    *,
    firm: str,
    website: str | None,
    requirements: dict,
    documents: list[dict],
    call: Callable[..., dict] = flash_json,
) -> tuple[list[dict], dict]:
    batches, source_map, total_chars = ef._evidence_batches(documents)
    research_focus = [
        {
            "obligation_id": obligation["obligation_id"],
            "proposition": obligation["proposition"],
        }
        for requirement in revidence.requirement_items(requirements)
        for obligation in requirement.get("obligations") or []
    ]
    evidence: list[dict] = []
    rejected = 0
    errors = []
    for batch_number, batch in enumerate(batches, 1):
        corpus = "\n\n".join(
            f"[SOURCE {piece['source_id']} | {piece['url']}]\n{piece['text']}"
            for piece in batch
        )
        prompt = (
            ef.REUSABLE_EVIDENCE_LEDGER_INSTRUCTIONS
            + "\n\nRead the selected source pages and record the useful supplier facts they "
            "explicitly establish. "
            "A good observation is one grounded proposition about the supplier's service, "
            "delivered work, standard, credential, delivery footprint, scale or outcome. State "
            "the proposition at the same strength as the literal excerpt. The research focus "
            "explains which facts are useful to notice; a later evidence-counsel stage decides which "
            "obligations each observation supports.\n\n"
            'STRICT JSON: {"observations":[{"observation":str,'
            '"source_id":str,"excerpt":str,'
            '"source_strength":"firm_primary|authoritative_registry|public_contract_record|'
            'client_or_partner|weak_third_party"}]}.\n\n'
            f"SUPPLIER: {firm}\nKNOWN WEBSITE: {website or ''}\n"
            f"RESEARCH FOCUS: {json.dumps(research_focus, ensure_ascii=False)}\n"
            f"BATCH: {batch_number}/{len(batches)}\n\nPAGES:\n{corpus}"
        )
        raw = call(
            prompt,
            model=MODEL,
            temperature=0.0,
            attempts=3,
            timeout=90,
            stage="firm_investigation_extract",
        )
        if raw.get("error"):
            errors.append(str(raw["error"])[:160])
            continue
        for item in (raw.get("observations") or raw.get("evidence") or []):
            if not isinstance(item, dict):
                continue
            source_id = str(item.get("source_id") or "")
            source = source_map.get(source_id)
            excerpt = re.sub(r"\s+", " ", str(item.get("excerpt") or "")).strip()
            observation = re.sub(
                r"\s+",
                " ",
                str(item.get("observation") or item.get("claim") or ""),
            ).strip()
            if not source or not excerpt or not observation:
                rejected += 1
                continue
            source_text = re.sub(r"\s+", " ", source["text"]).casefold()
            if excerpt.casefold() not in source_text:
                rejected += 1
                continue
            own_source = bool(
                website
                and same_registrable_domain(
                    normalise_domain(source["url"]), normalise_domain(website)
                )
            )
            if not own_source and not any(
                token in source_text for token in ef._name_tokens(firm)
            ):
                rejected += 1
                continue
            strength = str(item.get("source_strength") or "")
            if strength not in SOURCE_STRENGTHS:
                strength = _default_source_strength(source["url"], website)
            if strength == "firm_primary" and not own_source:
                strength = _default_source_strength(source["url"], website)
            evidence_id = "I-" + _hash({
                "observation": observation,
                "url": source["url"],
                "excerpt": excerpt,
            })
            evidence.append({
                "evidence_id": evidence_id,
                "kind": "supplier_observation",
                "value": observation,
                "source": strength,
                "source_url": source["url"],
                "excerpt": excerpt,
                "certainty": "explicit",
            })
    deduped = list({item["evidence_id"]: item for item in evidence}.values())
    return deduped, {
        "pages_seen": len(documents),
        "source_chunks": len(source_map),
        "source_characters": total_chars,
        "llm_calls": len(batches),
        "errors": errors,
        "rejected_without_grounding": rejected,
    }


def select_catalog_pages(
    *,
    firm: str,
    requirements: dict,
    assessment: dict,
    catalog: list[dict],
    call: Callable[..., dict] = flash_json,
) -> tuple[list[dict], int, dict]:
    unresolved = _unresolved(assessment)
    unresolved_ids = {item["requirement_id"] for item in unresolved}
    available_all = [
        item for item in catalog or []
        if item.get("url")
        and item.get("detail_state") != "inspected"
    ]
    stop = {
        "must", "with", "from", "that", "this", "provide", "contract",
        "requirement", "service", "services", "works", "including",
    }

    def tokens(value: str) -> set[str]:
        return {
            token for token in re.findall(r"[a-z0-9][a-z0-9+-]{3,}", value.casefold())
            if token not in stop
        }

    # Retrieval happens before semantic judgment. Build a small, auditable
    # candidate slice per unresolved Job-1 condition from URL/title/role metadata;
    # the LLM never has to route the whole site map.
    candidate_by_url: dict[str, dict] = {}
    per_requirement_candidates = int(os.environ.get(
        "TENDER_FIRM_SCREEN_CANDIDATES_PER_REQUIREMENT", "12"
    ))
    for requirement in unresolved:
        requirement_tokens = tokens(
            f"{requirement.get('text') or ''} {requirement.get('type') or ''}"
        )
        ranked = []
        for item in available_all:
            searchable = " ".join([
                str(item.get("url") or ""),
                str(item.get("anchor") or item.get("title") or ""),
                " ".join(str(role) for role in item.get("roles") or []),
            ])
            overlap = len(requirement_tokens & tokens(searchable))
            roles = set(item.get("roles") or [])
            role_bonus = (
                3
                if requirement.get("type") == "must_prove"
                and roles & {"credentials", "accreditations"}
                else 2
                if roles & {"services", "case_studies", "credentials"}
                else 0
            )
            score = (overlap * 5) + role_bonus
            if score:
                ranked.append((score, item))
        ranked.sort(
            key=lambda value: (
                value[0],
                int(value[1].get("selection_score") or 0),
            ),
            reverse=True,
        )
        for score, item in ranked[:per_requirement_candidates]:
            candidate = candidate_by_url.setdefault(item["url"], dict(item))
            candidate.setdefault("_candidate_requirement_ids", []).append(
                requirement["requirement_id"]
            )
            candidate["_retrieval_score"] = max(
                score, int(candidate.get("_retrieval_score") or 0)
            )
    available = sorted(
        candidate_by_url.values(),
        key=lambda item: (
            int(item.get("_retrieval_score") or 0),
            int(item.get("selection_score") or 0),
        ),
        reverse=True,
    )
    selected: list[dict] = []
    calls = 0
    for offset in range(0, len(available), 80):
        batch = available[offset:offset + 80]
        labelled = [{
            "id": f"C{offset + index}",
            "url": item.get("url"),
            "anchor": item.get("anchor"),
            "roles": item.get("roles") or [],
            "candidate_requirement_ids": item.get(
                "_candidate_requirement_ids"
            ) or [],
        } for index, item in enumerate(batch)]
        prompt = (
            "Select already-discovered supplier pages that are materially worth reading "
            "for unresolved contract requirements. This is semantic routing, not evidence "
            "extraction. Prefer specific service, accreditation and case-study pages. Do "
            "not select generic pages merely because they share broad words. Return every "
            "page likely to resolve a material requirement; do not impose an arbitrary top-N.\n\n"
            'STRICT JSON: {"selected":[{"id":str,"requirement_ids":[str],"reason":str}]}.\n\n'
            f"SUPPLIER: {firm}\n"
            f"UNRESOLVED: {json.dumps(unresolved, ensure_ascii=False)}\n"
            f"CATALOGUE: {json.dumps(labelled, ensure_ascii=False)}"
        )
        raw = call(
            prompt,
            model=MODEL,
            temperature=0.0,
            attempts=2,
            timeout=60,
            stage="firm_catalog_route",
        )
        calls += 1
        by_id = {item["id"]: index for index, item in enumerate(labelled)}
        for choice in raw.get("selected") or []:
            choice_id = str((choice or {}).get("id") or "")
            if choice_id not in by_id:
                continue
            requirement_ids = [
                str(requirement_id)
                for requirement_id in (choice.get("requirement_ids") or [])
                if str(requirement_id) in unresolved_ids
            ]
            if not requirement_ids:
                continue
            original = batch[by_id[choice_id]]
            selected.append({
                "url": original["url"],
                "title": original.get("anchor") or "",
                "snippet": "",
                "roles": original.get("roles") or [],
                "page_kind": _page_kind(original),
                "requirement_ids": requirement_ids,
                "queries": ["site_catalog"],
            })
    return list({item["url"]: item for item in selected}.values()), calls, {
        "catalog_entries": len(catalog or []),
        "uninspected_entries": len(available_all),
        "retrieval_candidates": len(available),
        "candidate_limit_per_requirement": per_requirement_candidates,
        "unresolved_requirements": len(unresolved),
    }


def investigate_catalog(
    *,
    firm: str,
    website: str | None,
    requirements: dict,
    initial_assessment: dict,
    catalog: list[dict],
    reassess: Callable[[list[dict]], dict],
    existing_evidence: list[dict] | None = None,
    call: Callable[..., dict] = flash_json,
    fetch: Callable[..., dict] = ef.fetch,
    search: Callable[..., list] = tavily_search,
) -> dict:
    assessment = initial_assessment
    gathered = list(existing_evidence or [])
    gathered_ids = {
        item["evidence_id"] for item in gathered if item.get("evidence_id")
    }
    selected, route_calls, candidate_generation = select_catalog_pages(
        firm=firm,
        requirements=requirements,
        assessment=assessment,
        catalog=catalog,
        call=call,
    )
    covered_ids = {
        requirement_id
        for item in selected
        for requirement_id in item.get("requirement_ids") or []
    }
    missing = [
        item for item in _unresolved(assessment)
        if item.get("requirement_id") not in covered_ids
    ]
    site_queries = [
        item
        for item in _fallback_queries(firm, website, missing)
        if item.get("purpose") == "supplier-site proof"
    ]
    searched = search_queries(site_queries, search=search) if site_queries else []
    selected_by_url = {
        item["url"]: item for item in selected if item.get("url")
    }
    for item in searched:
        if not item.get("url"):
            continue
        existing = selected_by_url.get(item["url"])
        if existing:
            existing["requirement_ids"] = list(dict.fromkeys(
                (existing.get("requirement_ids") or [])
                + (item.get("requirement_ids") or [])
            ))
            existing["queries"] = list(dict.fromkeys(
                (existing.get("queries") or []) + (item.get("queries") or [])
            ))
        else:
            selected_by_url[item["url"]] = item
    selected = list(selected_by_url.values())
    documents, fetch_meta = fetch_candidates(
        selected, seen_urls=set(), fetch=fetch
    )
    searched_context = _searched_entries(documents)
    new_evidence, extraction = extract_evidence(
        firm=firm,
        website=website,
        requirements=requirements,
        documents=documents,
        call=call,
    )
    new_evidence = [
        item for item in new_evidence
        if item["evidence_id"] not in gathered_ids
    ]
    gathered.extend(new_evidence)
    if new_evidence:
        assessment = _reassess(reassess, gathered, searched_context)
    else:
        assessment["searched"] = searched_context
    llm_calls = (
        int(initial_assessment.get("assessment_llm_calls") or 0)
        + route_calls
        + int(extraction.get("llm_calls") or 0)
        + (
            int(assessment.get("assessment_llm_calls") or 0)
            if new_evidence else 0
        )
    )
    assessment["investigation_evidence"] = gathered
    assessment["catalog_research"] = {
        "catalog_entries": len(catalog or []),
        "candidate_generation": candidate_generation,
        "targeted_site_queries": site_queries,
        "targeted_site_results": len(searched),
        "selected_pages": len(selected),
        "pages_fetched": len(documents),
        "new_evidence": len(new_evidence),
        "fetch": fetch_meta,
        "extraction": extraction,
        "llm_calls": llm_calls,
    }
    assessment["research_stage"] = "catalog"
    assessment["llm_calls"] = llm_calls
    return assessment


def investigate(
    *,
    firm: str,
    website: str | None,
    requirements: dict,
    initial_assessment: dict,
    reassess: Callable[[list[dict]], dict],
    existing_evidence: list[dict] | None = None,
    prior_memory: dict | None = None,
    call: Callable[..., dict] = flash_json,
    search: Callable[..., list] = tavily_search,
    fetch: Callable[..., dict] = ef.fetch,
) -> dict:
    max_rounds = int(os.environ.get("TENDER_INVESTIGATION_MAX_ROUNDS", "3"))
    assessment = initial_assessment
    gathered: list[dict] = list(existing_evidence or [])
    gathered_ids: set[str] = {
        item["evidence_id"] for item in gathered if item.get("evidence_id")
    }
    prior_memory = prior_memory or {}
    prior_queries = {
        str(query).strip()
        for query in prior_memory.get("queries_tried") or []
        if str(query).strip()
    }
    prior_urls = {
        str(url).strip()
        for url in prior_memory.get("urls_fetched") or []
        if str(url).strip()
    }
    seen_queries: set[str] = set(prior_queries)
    seen_urls: set[str] = set(prior_urls)
    rounds = []
    searched_context = list(initial_assessment.get("searched") or [])
    stop_reason = "max_rounds_reached"
    total_llm_calls = int(
        initial_assessment.get("llm_calls")
        or initial_assessment.get("assessment_llm_calls")
        or 0
    )

    for round_number in range(1, max_rounds + 1):
        before = _unresolved(assessment)
        if not before:
            stop_reason = "all_requirements_resolved"
            break
        queries = plan_queries(
            firm=firm,
            website=website,
            assessment=assessment,
            requirements=requirements,
            previous_queries=seen_queries,
            prior_questions=prior_memory.get("unanswered_questions") or [],
            call=call,
        )
        query_plan_calls = 1
        total_llm_calls += query_plan_calls
        if not queries:
            stop_reason = "no_new_queries"
            break
        seen_queries.update(item["query"] for item in queries)
        search_results = search_queries(queries, search=search)
        routed = route_results(
            firm=firm,
            website=website,
            candidates=search_results,
            call=call,
        )
        route_calls = (len(search_results) + 59) // 60 if search_results else 0
        total_llm_calls += route_calls
        documents, fetch_meta = fetch_candidates(
            routed, seen_urls=seen_urls, fetch=fetch
        )
        new_searched = _searched_entries(documents)
        searched_context = list({
            (
                item.get("url"),
                item.get("page_kind"),
                item.get("requirement_id"),
            ): item
            for item in searched_context + new_searched
        }.values())
        new_evidence, extraction = extract_evidence(
            firm=firm,
            website=website,
            requirements=requirements,
            documents=documents,
            call=call,
        )
        total_llm_calls += int(extraction.get("llm_calls") or 0)
        new_evidence = [
            item for item in new_evidence
            if item["evidence_id"] not in gathered_ids
        ]
        for item in new_evidence:
            gathered_ids.add(item["evidence_id"])
            gathered.append(item)
        round_record = {
            "round": round_number,
            "unresolved_before": len(before),
            "queries": queries,
            "search_results": len(search_results),
            "routed_results": len(routed),
            "pages_fetched": len(documents),
            "new_evidence": len(new_evidence),
            "fetch": fetch_meta,
            "extraction": extraction,
            "llm_calls": {
                "query_plan": query_plan_calls,
                "result_route": route_calls,
                "evidence_extraction": int(extraction.get("llm_calls") or 0),
                "reassessment": 0,
            },
        }
        if not new_evidence:
            rounds.append(round_record)
            stop_reason = "no_new_grounded_evidence"
            break
        assessment = _reassess(reassess, gathered, searched_context)
        reassessment_calls = int(assessment.get("assessment_llm_calls") or 0)
        total_llm_calls += reassessment_calls
        round_record["llm_calls"]["reassessment"] = reassessment_calls
        round_record["unresolved_after"] = len(_unresolved(assessment))
        rounds.append(round_record)
        if not _unresolved(assessment):
            stop_reason = "all_requirements_resolved"
            break

    assessment["investigation_evidence"] = gathered
    assessment["searched"] = searched_context
    assessment["investigation"] = {
        "rounds": rounds,
        "queries_tried": sorted(seen_queries),
        "urls_fetched": sorted(seen_urls),
        "prior_queries_reused": len(prior_queries),
        "prior_urls_reused": len(prior_urls),
        "stop_reason": stop_reason,
        "max_rounds": max_rounds,
        "complete": not _unresolved(assessment),
        "llm_calls": total_llm_calls,
    }
    assessment["research_stage"] = "full"
    assessment["llm_calls"] = total_llm_calls
    return assessment

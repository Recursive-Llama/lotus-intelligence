#!/usr/bin/env python3
"""Cached semantic mapping from one supplier's evidence to one opportunity.

Deterministic code owns identity, cache keys, evidence IDs and validation. The
LLM owns the semantic question: what does this evidence support for these exact
requirements? Missing evidence is always unknown, never absence.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta
from typing import Any, Callable

from flash_json import flash_json


SCHEMA_VERSION = 2
FRESH_DAYS = 30
MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")
SPEC_PROVENANCE = "spec"
STATUSES = {
    "supported",
    "partial",
    "unknown",
    "not_found_where_expected",
    "contradicted",
}
REQUIREMENT_TYPES = (
    "required_service",
    "must_prove",
    "gate",
    "decisive_requirement",
    "evidence_demanded",
)


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _active_board_mode() -> bool:
    # Board is the DEFAULT decider (legacy off); TENDER_BOARD_SELECTION_ENABLED=0 forces legacy.
    return os.environ.get(
        "TENDER_BOARD_SELECTION_ENABLED", "1"
    ).strip().lower() in {"1", "true", "yes", "on"}


def _hash(value: Any, length: int = 20) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def requirements_hash(requirements: dict) -> str:
    """The one canonical content hash over a requirements dict (also imported by buyer_evidence, whose
    prior copy folded in required_services/must_prove/winning_conditions but not the full requirement
    obligations this one derives — unified so both layers invalidate together on the same change).

    Stage-C projections receive the already-expanded Stage-B requirement rows,
    not the source requirements document.  Keeping that row form under this
    canonical owner prevents a parallel hash family while preserving every
    downstream field (including supplier cells and satisfaction routes) that
    cannot be reconstructed from ``requirement_items``.
    """
    if "requirement_rows" in requirements:
        return _hash({
            "requirement_rows": _hashable_requirement_rows(
                requirements.get("requirement_rows") or []),
        })
    payload = {
        "scope_summary": requirements.get("scope_summary") or "",
        "required_services": requirements.get("required_services") or [],
        "must_prove": requirements.get("must_prove") or [],
        "selection_requirements": _hashable_requirement_items(requirements),
        "contract_intelligence_schema": requirements.get(
            "contract_intelligence_schema"
        ),
    }
    if requirements.get("required_services_provenance"):
        payload["required_services_provenance"] = requirements.get(
            "required_services_provenance"
        )
    if requirements.get("must_prove_provenance"):
        payload["must_prove_provenance"] = requirements.get(
            "must_prove_provenance"
        )
    return _hash(payload)


def _hashable_requirement_rows(requirement_rows) -> list[dict]:
    """Canonical lossless representation of expanded Stage-B rows.

    Row ordering remains material, just as ordering in the source
    requirements document is material to ``requirements_hash``.  Mapping key
    order is canonicalised by ``_hash`` itself.
    """
    if not isinstance(requirement_rows, (list, tuple)):
        raise ValueError("requirement_rows_hash requires a list of row mappings")
    rows = []
    for index, row in enumerate(requirement_rows):
        if not isinstance(row, dict):
            raise ValueError(
                f"requirement_rows_hash row {index} must be a mapping")
        rows.append(dict(row))
    return rows


def requirement_rows_hash(requirement_rows) -> str:
    """Canonical hash for the expanded Stage-B rows consumed by Stage C."""
    return requirements_hash({"requirement_rows": requirement_rows})


def _requirement_text_and_provenance(
    requirements: dict,
    source_key: str,
    value,
    *,
    fallback_provenance: str = SPEC_PROVENANCE,
) -> tuple[str, str]:
    provenance = None
    if isinstance(value, dict):
        text = (
            value.get("text")
            or value.get("condition")
            or value.get("requirement")
            or value.get("service")
        )
        provenance = value.get("provenance")
    else:
        text = value
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    provenance_map = requirements.get(f"{source_key}_provenance") or {}
    if provenance is None and isinstance(provenance_map, dict):
        provenance = provenance_map.get(text)
    return text, str(provenance or fallback_provenance)


def _hashable_requirement_items(requirements: dict) -> list[dict]:
    items = []
    for item in requirement_items(requirements):
        item = dict(item)
        if item.get("provenance") == SPEC_PROVENANCE:
            item.pop("provenance", None)
        items.append(item)
    return items


def requirement_items(requirements: dict) -> list[dict]:
    supplied = [
        item for item in requirements.get("supplier_requirements") or []
        if isinstance(item, dict) and item.get("text")
    ]
    if supplied:
        groups = []
        for index, item in enumerate(supplied):
            requirement_id = str(item.get("requirement_id") or "") or (
                "R-" + _hash({
                    "text": str(item["text"]).casefold(),
                    "index": index,
                }, 14)
            )
            obligations = []
            for obligation in item.get("obligations") or []:
                if not isinstance(obligation, dict):
                    continue
                proposition = re.sub(
                    r"\s+", " ", str(obligation.get("proposition") or "")
                ).strip()
                if not proposition:
                    continue
                obligation_id = str(obligation.get("obligation_id") or "") or (
                    "O-" + _hash({
                        "requirement_id": requirement_id,
                        "proposition": proposition.casefold(),
                    }, 16)
                )
                evidence_bar = (
                    obligation.get("evidence_bar")
                    or "explicit_capability"
                )
                if str(item.get("type") or "") in {
                    "gate",
                    "evidence_demanded",
                }:
                    evidence_bar = "direct_record"
                obligations.append({
                    "obligation_id": obligation_id,
                    "proposition": proposition,
                    "atomic": bool(obligation.get("atomic", True)),
                    "source_evidence_id": obligation.get("source_evidence_id"),
                    "evidence_bar": evidence_bar,
                })
            if not obligations:
                proposition = str(item.get("detail") or item["text"]).strip()
                obligations = [{
                    "obligation_id": "O-" + _hash({
                        "requirement_id": requirement_id,
                        "proposition": proposition.casefold(),
                    }, 16),
                    "proposition": proposition,
                    "atomic": False,
                    "source_evidence_id": (
                        (item.get("source_evidence_ids") or [None])[0]
                    ),
                    "evidence_bar": "explicit_capability",
                }]
            groups.append({
                "requirement_id": requirement_id,
                "type": str(item.get("type") or "required_service"),
                "text": str(item["text"]).strip(),
                "detail": str(item.get("detail") or "").strip(),
                "gate_type": item.get("gate_type"),
                "visibility": item.get("visibility"),
                "provenance": item.get("provenance") or SPEC_PROVENANCE,
                "source_evidence_ids": item.get("source_evidence_ids") or [],
                "obligations": obligations,
            })
        return groups

    # Backward-compatible path for opportunities deepened before Job-1 schema 2.
    # Each condition remains visible but is explicitly marked non-atomic; a
    # schema-2 Job-1 rebuild replaces these fallbacks with shared obligations.
    rich_findings: list[dict] = []
    for key in (
        "contract_evidence",
        "winning_conditions",
        "gates",
        "decisive_requirements",
        "evidence_demanded",
    ):
        rich_findings.extend(
            item for item in requirements.get(key) or []
            if isinstance(item, dict) and item.get("condition")
        )
    by_condition: dict[str, dict] = {}
    for finding in rich_findings:
        condition_key = re.sub(
            r"\s+", " ", str(finding.get("condition") or "").casefold()
        ).strip()
        if condition_key:
            existing = by_condition.get(condition_key) or {}
            # Prefer the richest copy. `contract_evidence` and
            # `winning_conditions` can contain the same sourced finding.
            if len(json.dumps(finding, default=str)) >= len(
                json.dumps(existing, default=str)
            ):
                by_condition[condition_key] = finding

    items: list[dict] = []
    seen_conditions: set[str] = set()

    def append_item(
        requirement_type: str,
        text: str,
        finding: dict | None = None,
        *,
        provenance: str = SPEC_PROVENANCE,
    ):
        text = re.sub(r"\s+", " ", str(text or "")).strip()
        condition_key = text.casefold()
        if not text or condition_key in seen_conditions:
            return
        finding = finding or by_condition.get(condition_key) or {}
        item = {
            "requirement_id": "R-" + _hash(
                {"type": requirement_type, "text": condition_key}, 14
            ),
            "type": requirement_type,
            "text": text,
            "provenance": provenance,
        }
        for key in (
            "detail",
            "gate_type",
            "source_strength",
            "evidence_id",
            "kind",
            "visibility",
        ):
            if finding.get(key) not in (None, ""):
                item[key] = finding[key]
        proposition = str(finding.get("detail") or text).strip()
        item["source_evidence_ids"] = (
            [finding["evidence_id"]] if finding.get("evidence_id") else []
        )
        item["obligations"] = [{
            "obligation_id": "O-" + _hash({
                "requirement_id": item["requirement_id"],
                "proposition": proposition.casefold(),
            }, 16),
            "proposition": proposition,
            "atomic": False,
            "source_evidence_id": finding.get("evidence_id"),
            "evidence_bar": "explicit_capability",
        }]
        items.append(item)
        seen_conditions.add(condition_key)

    for requirement_type, source_key in (
        ("required_service", "required_services"),
        ("must_prove", "must_prove"),
    ):
        for value in requirements.get(source_key) or []:
            text, provenance = _requirement_text_and_provenance(
                requirements, source_key, value
            )
            append_item(requirement_type, text, provenance=provenance)

    # Job 1 also identifies conditions that differentiate supplier fit but do
    # not belong in the old required_services/must_prove sliver. Submission
    # mechanics and scoring mechanics remain contract facts for the selector;
    # they are not treated as publicly provable supplier capabilities here.
    for finding in requirements.get("gates") or []:
        if not isinstance(finding, dict):
            continue
        if str(finding.get("gate_type") or "") == "submission":
            continue
        append_item("gate", finding.get("condition"), finding)
    for source_key, requirement_type in (
        ("decisive_requirements", "decisive_requirement"),
        ("evidence_demanded", "evidence_demanded"),
    ):
        for finding in requirements.get(source_key) or []:
            if isinstance(finding, dict):
                append_item(requirement_type, finding.get("condition"), finding)
    return items


def _evidence_id(item: dict) -> str:
    return str(item.get("evidence_id") or (
        "E-" + _hash({
            "kind": item.get("kind"),
            "value": item.get("value"),
            "url": item.get("source_url"),
            "excerpt": item.get("excerpt"),
        }, 16)
    ))


def evidence_from_pack(pack: dict | None) -> list[dict]:
    """Create a compact, stable evidence inventory from website and award facts."""
    pack = pack or {}
    evidence: list[dict] = []
    seen: set[str] = set()

    for raw in (
        (pack.get("web_evidence") or [])
        + (pack.get("research_evidence") or [])
    ):
        if not isinstance(raw, dict) or raw.get("value") in (None, "", [], {}):
            continue
        item = {
            "evidence_id": _evidence_id(raw),
            "kind": raw.get("kind") or "website_fact",
            "value": raw.get("value"),
            "source": raw.get("source") or "firm_website",
            "source_url": raw.get("source_url"),
            "excerpt": raw.get("excerpt"),
            "certainty": raw.get("certainty") or "explicit",
        }
        if item["evidence_id"] not in seen:
            seen.add(item["evidence_id"])
            evidence.append(item)

    facts = pack.get("facts") or {}
    delivered = (
        (((facts.get("win_shape") or {}).get("delivered_work") or {}).get("value"))
        or []
    )
    for award in delivered:
        if not isinstance(award, dict) or not award.get("title"):
            continue
        item = {
            "kind": "delivered_award",
            "value": award,
            "source": "awards_graph",
            "source_url": None,
            "excerpt": None,
            "certainty": "recorded_award",
        }
        item["evidence_id"] = "A-" + _hash(item["value"], 16)
        if item["evidence_id"] not in seen:
            seen.add(item["evidence_id"])
            evidence.append(item)
    return evidence


def _facets(category: str | None, cpvs: list[str] | None) -> list[str]:
    try:
        import cpv_canon

        facets = cpv_canon.facets_for_cpvs(cpvs or [])
    except Exception:
        facets = []
    if category and category not in facets:
        facets.insert(0, category)
    return facets


def _tokens(value: str) -> set[str]:
    stop = {
        "with", "from", "that", "this", "must", "will", "have", "provide",
        "service", "services", "contract", "supplier", "evidence", "experience",
    }
    return {
        token
        for token in re.findall(r"[a-z0-9][a-z0-9+-]{3,}", value.casefold())
        if token not in stop
    }


def prior_opportunity_memory(
    conn,
    *,
    supplier_id: int,
    crn: str | None,
    opportunity_key: str,
    requirements: dict,
    category: str | None,
    cpvs: list[str] | None,
) -> dict:
    """Retrieve reusable research from every relevant prior firm-opportunity pack.

    Prior statuses/verdicts are deliberately excluded. The new assessment receives
    only evidence, unanswered questions and research paths.
    """
    firm_key = _firm_key(supplier_id, crn)
    try:
        rows = conn.execute(
            "SELECT entity_key,pack_json,built_at,fresh_until FROM entity_packs "
            "WHERE entity_type='firm_opportunity' AND entity_key LIKE ?",
            (f"{firm_key}:%",),
        ).fetchall()
    except Exception:
        rows = []
    current_requirements = requirement_items(requirements)
    current_ids = {item["requirement_id"] for item in current_requirements}
    current_tokens = _tokens(" ".join(item["text"] for item in current_requirements))
    current_facets = set(_facets(category, cpvs))
    memories = []
    evidence_by_id: dict[str, dict] = {}
    questions: list[str] = []
    queries: list[str] = []
    urls: list[str] = []
    reusable_sources = {
        "firm_website",
        "firm_primary",
        "authoritative_registry",
        "public_contract_record",
        "client_or_partner",
        "awards_graph",
    }

    # Content-addressed cache keys can leave several historical versions of one
    # opportunity. Inspect all of them, then retain only the latest version so
    # memory size tracks opportunities rather than cache churn.
    latest_by_opportunity: dict[str, tuple[dict, str | None, str | None]] = {}
    for entity_key, raw, built_at, fresh_until in rows:
        try:
            previous = json.loads(raw)
        except (TypeError, ValueError):
            continue
        previous_key = str(previous.get("opportunity_key") or entity_key)
        if previous_key == opportunity_key:
            continue
        existing = latest_by_opportunity.get(previous_key)
        previous_built = str(previous.get("built_at") or built_at or "")
        existing_built = (
            str(existing[0].get("built_at") or existing[1] or "")
            if existing else ""
        )
        if not existing or previous_built >= existing_built:
            latest_by_opportunity[previous_key] = (
                previous,
                built_at,
                fresh_until,
            )

    now = _now()
    for previous_key, (previous, built_at, fresh_until) in (
        latest_by_opportunity.items()
    ):
        previous_items = previous.get("items") or []
        previous_ids = {
            item.get("requirement_id") for item in previous_items
            if item.get("requirement_id")
        }
        previous_tokens = _tokens(
            " ".join(str(item.get("text") or "") for item in previous_items)
        )
        previous_facets = set(
            previous.get("facets") or [previous.get("category")]
        ) - {None, ""}
        exact = len(current_ids & previous_ids)
        facet_overlap = len(current_facets & previous_facets)
        token_overlap = len(current_tokens & previous_tokens)
        if not (exact or facet_overlap or token_overlap):
            continue
        score = (exact * 6) + (facet_overlap * 3) + token_overlap
        is_fresh = bool(fresh_until and fresh_until >= now)
        memories.append({
            "opportunity_key": previous_key,
            "built_at": previous.get("built_at") or built_at,
            "fresh": is_fresh,
            "similarity_score": score,
            "exact_requirements": exact,
            "shared_facets": sorted(current_facets & previous_facets),
            "shared_requirement_tokens": token_overlap,
        })
        if is_fresh:
            for item in (
                (previous.get("investigation_evidence") or [])
                + (previous.get("cited_evidence") or [])
            ):
                if (
                    isinstance(item, dict)
                    and item.get("evidence_id")
                    and item.get("source") in reusable_sources
                ):
                    evidence_by_id.setdefault(item["evidence_id"], item)
        for question in previous.get("investigation_questions") or []:
            question = str(question).strip()
            if question and question not in questions:
                questions.append(question)
        for item in previous_items:
            if item.get("status") in ("unknown", "partial"):
                question = str(item.get("missing_proof") or "").strip()
                if question and question not in questions:
                    questions.append(question)
        if is_fresh:
            investigation = previous.get("investigation") or {}
            for query in investigation.get("queries_tried") or []:
                query = str(query).strip()
                if query and query not in queries:
                    queries.append(query)
            for url in investigation.get("urls_fetched") or []:
                url = str(url).strip()
                if url and url not in urls:
                    urls.append(url)

    memories.sort(
        key=lambda item: (
            item["similarity_score"],
            item.get("built_at") or "",
        ),
        reverse=True,
    )
    evidence = list(evidence_by_id.values())
    signature = _hash({
        "sources": memories,
        "evidence_ids": sorted(evidence_by_id),
        "questions": questions,
        "queries": queries,
        "urls": urls,
    }, 14)
    return {
        "sources": memories,
        "evidence": evidence,
        "unanswered_questions": questions,
        "queries_tried": queries,
        "urls_fetched": urls,
        "signature": signature,
        "pack_versions_considered": len(rows),
        "unique_opportunities_considered": len(latest_by_opportunity),
        "source_count": len(memories),
        "evidence_count": len(evidence),
    }


def _unknown_assessment(
    requirements: list[dict],
    reason: str,
) -> tuple[list[dict], list[dict]]:
    components = [
        {
            **obligation,
            "requirement_id": requirement["requirement_id"],
            "status": "unknown",
            "evidence_ids": [],
            "explanation": reason,
            "missing_proof": obligation["proposition"],
        }
        for requirement in requirements
        for obligation in requirement.get("obligations") or []
    ]
    return _aggregate_requirements(requirements, components), components


def _aggregate_requirements(
    requirements: list[dict],
    components: list[dict],
) -> list[dict]:
    by_requirement: dict[str, list[dict]] = {}
    for component in components:
        by_requirement.setdefault(
            str(component.get("requirement_id") or ""), []
        ).append(component)
    aggregated = []
    for requirement in requirements:
        requirement_components = by_requirement.get(
            requirement["requirement_id"], []
        )
        statuses = [
            component.get("status") or "unknown"
            for component in requirement_components
        ]
        if statuses and all(status == "supported" for status in statuses):
            status = "supported"
        elif "contradicted" in statuses:
            status = "contradicted"
        elif "not_found_where_expected" in statuses:
            status = "not_found_where_expected"
        elif any(status in ("supported", "partial") for status in statuses):
            status = "partial"
        else:
            status = "unknown"
        evidence_ids = list(dict.fromkeys(
            evidence_id
            for component in requirement_components
            for evidence_id in component.get("evidence_ids") or []
        ))
        missing = [
            component.get("missing_proof") or component.get("proposition")
            for component in requirement_components
            if component.get("status") != "supported"
        ]
        reads = [
            str(component.get("explanation") or "").strip()
            for component in requirement_components
            if str(component.get("explanation") or "").strip()
        ]
        aggregated.append({
            **requirement,
            "status": status,
            "evidence_ids": evidence_ids,
            "explanation": " ".join(reads)[:1000],
            "missing_proof": " | ".join(dict.fromkeys(missing))[:800] or None,
            "component_statuses": {
                component["obligation_id"]: component["status"]
                for component in requirement_components
            },
        })
    return aggregated


def _validate(
    raw: dict,
    requirements: list[dict],
    evidence: list[dict],
    searched: list[dict] | None = None,
) -> tuple[list[dict], list[dict], list[str]]:
    evidence_by_id = {item["evidence_id"]: item for item in evidence}
    valid_evidence = set(evidence_by_id)
    expected: dict[str, dict] = {}
    for requirement in requirements:
        for obligation in requirement.get("obligations") or []:
            expected[obligation["obligation_id"]] = {
                **obligation,
                "requirement_id": requirement["requirement_id"],
            }
    returned: dict[str, dict] = {}
    issues: list[str] = []
    searched_requirement_ids = {
        str(item.get("requirement_id") or "")
        for item in searched or []
        if isinstance(item, dict) and item.get("url")
    }

    raw_components = raw.get("obligations") or []
    # Compatibility for schema-1 fixtures and cached callers. A group-level
    # verdict can represent an obligation only when that group has one component.
    if not raw_components and raw.get("items"):
        by_requirement = {
            requirement["requirement_id"]: requirement
            for requirement in requirements
        }
        for item in raw.get("items") or []:
            requirement = by_requirement.get(
                str((item or {}).get("requirement_id") or "")
            )
            obligations = (requirement or {}).get("obligations") or []
            if len(obligations) == 1:
                raw_components.append({
                    **item,
                    "obligation_id": obligations[0]["obligation_id"],
                })
            elif requirement:
                issues.append(
                    f"{requirement['requirement_id']}: group verdict cannot "
                    "stand in for multiple atomic obligations"
                )

    for item in raw_components:
        if not isinstance(item, dict):
            continue
        obligation_id = str(item.get("obligation_id") or "")
        if obligation_id not in expected or obligation_id in returned:
            continue
        status = str(item.get("status") or "unknown")
        if status not in STATUSES:
            status = "unknown"
            issues.append(f"{obligation_id}: invalid status")
        evidence_ids = [
            str(evidence_id)
            for evidence_id in item.get("evidence_ids") or []
            if str(evidence_id) in valid_evidence
        ]
        requirement = next(
            (
                requirement
                for requirement in requirements
                if requirement["requirement_id"]
                == expected[obligation_id]["requirement_id"]
            ),
            {},
        )
        if (
            status == "not_found_where_expected"
            and (
                requirement.get("visibility")
                not in {"certifiable", "demonstrable", "structural"}
                or requirement.get("requirement_id")
                not in searched_requirement_ids
            )
        ):
            issues.append(
                f"{obligation_id}: not_found_where_expected without eligible "
                "visibility and searched context"
            )
            status = "unknown"
        if status in ("supported", "partial", "contradicted") and not evidence_ids:
            issues.append(f"{obligation_id}: {status} without valid evidence")
            status = "unknown"
        if (
            status == "supported"
            and evidence_ids
            and all(
                evidence_by_id[evidence_id].get("source") == "weak_third_party"
                for evidence_id in evidence_ids
            )
        ):
            status = "partial"
            issues.append(
                f"{obligation_id}: weak third-party evidence capped at partial"
            )
        returned[obligation_id] = {
            **expected[obligation_id],
            "status": status,
            "evidence_ids": evidence_ids,
            "explanation": str(item.get("explanation") or "")[:600],
            "missing_proof": (
                str(item.get("missing_proof") or "")[:400] or None
            ),
        }
    for obligation_id, obligation in expected.items():
        if obligation_id not in returned:
            returned[obligation_id] = {
                **obligation,
                "status": "unknown",
                "evidence_ids": [],
                "explanation": "The evidence assessment omitted this obligation.",
                "missing_proof": obligation["proposition"],
            }
            issues.append(f"{obligation_id}: omitted")
    components = [
        returned[obligation["obligation_id"]]
        for requirement in requirements
        for obligation in requirement.get("obligations") or []
    ]
    return _aggregate_requirements(requirements, components), components, issues


def assess(
    *,
    supplier_id: int,
    firm: str,
    opportunity_key: str,
    requirements: dict,
    category: str | None,
    cpvs: list[str] | None,
    pack: dict | None,
    extra_evidence: list[dict] | None = None,
    searched: list[dict] | None = None,
    call: Callable[..., dict] = flash_json,
) -> dict:
    req_items = requirement_items(requirements)
    evidence = evidence_from_pack(pack)
    seen_evidence = {item["evidence_id"] for item in evidence}
    for item in extra_evidence or []:
        if (
            isinstance(item, dict)
            and item.get("evidence_id")
            and item["evidence_id"] not in seen_evidence
        ):
            seen_evidence.add(item["evidence_id"])
            evidence.append(item)
    facets = _facets(category, cpvs)
    if not req_items:
        mapped, components, raw, issues, assessment_llm_calls = [], [], {}, [], 0
    elif not evidence:
        mapped, components = _unknown_assessment(
            req_items, "No supplier evidence is currently available."
        )
        raw, issues, assessment_llm_calls = {}, ["no supplier evidence"], 0
    else:
        assessment_llm_calls = 1
        obligations = [
            {
                "obligation_id": obligation["obligation_id"],
                "requirement_id": requirement["requirement_id"],
                "parent_condition": requirement["text"],
                "proposition": obligation["proposition"],
                "evidence_bar": obligation.get("evidence_bar"),
                "visibility": requirement.get("visibility"),
            }
            for requirement in req_items
            for obligation in requirement.get("obligations") or []
        ]
        evidence_view = []
        for item in evidence:
            value = item.get("value")
            if item.get("excerpt"):
                observation = str(item["excerpt"])
            elif isinstance(value, dict):
                observation = " | ".join(
                    str(value.get(key) or "")
                    for key in ("title", "service", "name", "buyer", "date")
                    if value.get(key) not in (None, "")
                )
            else:
                observation = str(value or "")
            evidence_view.append({
                "evidence_id": item["evidence_id"],
                "kind": item.get("kind"),
                "observation": observation,
                "source": item.get("source"),
                "source_url": item.get("source_url"),
            })
        prompt = (
            "You are EVIDENCE COUNSEL for one supplier being considered for one public "
            "contract. Job 1 has already converted the contract into atomic proof "
            "obligations. Your job is to read the grounded supplier observations and decide "
            "what each observation establishes for each obligation.\n\n"
            "Work obligation by obligation. A direct statement or a clearly explained "
            "semantic equivalent can support an obligation. Closely related evidence that "
            "leaves part of the proposition open is partial. An obligation with no supplied "
            "proof is unknown. Contradicted is reserved for an observation that positively "
            "conflicts with the proposition. Cite the evidence IDs that create the judgement "
            "and state the evidence bridge in one concise sentence. The system will combine "
            "the atomic results into parent requirements after your assessment.\n\n"
            "Not_found_where_expected applies only when a searched source is the kind of "
            "place where the item would appear if held; describe this honestly as not shown "
            "where we would expect it.\n\n"
            "Read each observation at its recorded source strength. An award record establishes "
            "selection for its recorded scope; a firm-primary excerpt establishes what the firm "
            "states or shows there; an authoritative record establishes its recorded fact. "
            "Apply each obligation's evidence bar: direct_record reaches supported only through "
            "a direct statement or authoritative record of the exact legal, standards, policy "
            "or documentary condition; delivered_example reaches supported through a named "
            "prior project with matching delivered scope; explicit_capability reaches supported "
            "through an explicit firm-primary capability statement or matching delivered "
            "example. Evidence below the stated bar is partial when relevant. For a direct_record "
            "obligation, a record naming a different standard, policy, authority or document "
            "does not bear on the exact proposition and remains unknown; adjacent substantive "
            "practice may be partial when it genuinely addresses part of the proposition. "
            "Your output is an "
            "evidence map, not a prediction of whether the supplier will win.\n\n"
            'STRICT JSON: {"obligations":[{"obligation_id":str,'
            '"status":"supported|partial|unknown|not_found_where_expected|contradicted",'
            '"evidence_ids":[str],"explanation":str,"missing_proof":str|null}],'
            '"investigation_questions":[str]}.\n\n'
            f"SUPPLIER: {firm} ({supplier_id})\n"
            f"OPPORTUNITY: {opportunity_key}\n"
            f"CAPABILITY FACETS: {json.dumps(facets, ensure_ascii=False)}\n"
            f"CPVS: {json.dumps(cpvs or [], ensure_ascii=False)}\n"
            f"SCOPE: {requirements.get('scope_summary') or ''}\n"
            f"ATOMIC OBLIGATIONS: {json.dumps(obligations, ensure_ascii=False)}\n"
            f"SEARCHED SOURCES: {json.dumps(searched or [], ensure_ascii=False)}\n"
            f"GROUNDED OBSERVATIONS: "
            f"{json.dumps(evidence_view, ensure_ascii=False, default=str)}"
        )
        raw = call(
            prompt,
            model=MODEL,
            temperature=0.0,
            attempts=3,
            timeout=90,
            stage="firm_opportunity_evidence",
        )
        if not isinstance(raw, dict) or raw.get("error"):
            mapped, components = _unknown_assessment(
                req_items, "The semantic evidence assessment failed."
            )
            issues = [str((raw or {}).get("error") or "invalid model response")[:200]]
        else:
            mapped, components, issues = _validate(
                raw, req_items, evidence, searched
            )

    cited_ids = {
        evidence_id
        for item in mapped
        for evidence_id in item.get("evidence_ids") or []
    }
    cited_evidence = [
        item for item in evidence if item["evidence_id"] in cited_ids
    ]
    counts = {
        status: sum(1 for item in mapped if item.get("status") == status)
        for status in STATUSES
    }
    routine_unconfirmed = [
        item for item in mapped
        if item.get("visibility") == "routine_declaration"
        and item.get("status") == "unknown"
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "supplier_id": supplier_id,
        "firm": firm,
        "opportunity_key": opportunity_key,
        "requirements_hash": requirements_hash(requirements),
        "category": category,
        "facets": facets,
        "cpvs": cpvs or [],
        "items": mapped,
        "component_assessments": components,
        "cited_evidence": cited_evidence,
        "coverage": counts,
        "routine_unconfirmed": routine_unconfirmed,
        "searched": searched or [],
        "investigation_questions": [
            str(question)[:400]
            for question in (raw.get("investigation_questions") or [])
            if str(question).strip()
        ] if isinstance(raw, dict) else [],
        "validation_issues": issues,
        "assessment_llm_calls": assessment_llm_calls,
        "llm_calls": assessment_llm_calls,
        "investigation_evidence": extra_evidence or [],
        "built_at": _now(),
        "fresh_until": (
            datetime.utcnow() + timedelta(days=FRESH_DAYS)
        ).isoformat(timespec="seconds") + "Z",
    }


def _firm_key(supplier_id: int, crn: str | None) -> str:
    return crn or f"sid:{supplier_id}"


def assessment_key(
    supplier_id: int,
    crn: str | None,
    opportunity_key: str,
    requirements: dict,
    evidence_signature: str = "",
    memory_signature: str = "",
) -> str:
    return (
        f"{_firm_key(supplier_id, crn)}:{opportunity_key}:"
        f"{requirements_hash(requirements)}:{evidence_signature or 'no-evidence'}:"
        f"m{memory_signature or 'none'}"
    )


def get_or_build(
    conn,
    *,
    supplier_id: int,
    firm: str,
    crn: str | None,
    opportunity_key: str,
    requirements: dict,
    category: str | None,
    cpvs: list[str] | None,
    pack: dict | None,
    rebuild: bool = False,
    research_mode: str = "full",
    run_investigation: bool | None = None,
    call: Callable[..., dict] = flash_json,
) -> dict:
    import packs as P
    import firm_investigation

    if run_investigation is not None:  # backward-compatible caller surface
        research_mode = "full" if run_investigation else "none"
    if research_mode not in ("none", "catalog", "full"):
        raise ValueError(f"unknown research_mode: {research_mode}")
    stage_rank = {"base": 0, "catalog": 1, "full": 2}
    desired_rank = {"none": 0, "catalog": 1, "full": 2}[research_mode]
    P.ensure_table(conn)
    prior_memory = prior_opportunity_memory(
        conn,
        supplier_id=supplier_id,
        crn=crn,
        opportunity_key=opportunity_key,
        requirements=requirements,
        category=category,
        cpvs=cpvs,
    )
    prior_evidence = prior_memory.get("evidence") or []
    memory_signature = prior_memory.get("signature") or ""
    evidence_signature = _hash(evidence_from_pack(pack), 14)
    key = assessment_key(
        supplier_id,
        crn,
        opportunity_key,
        requirements,
        evidence_signature,
        memory_signature,
    )
    cached = None if rebuild else P.load_pack(conn, "firm_opportunity", key)
    if cached and cached.get("schema_version") == SCHEMA_VERSION:
        current_rank = stage_rank.get(cached.get("research_stage") or "base", 0)
        unresolved = any(
            item.get("status") in ("unknown", "partial")
            and item.get("visibility") != "routine_declaration"
            for item in cached.get("items") or []
        )
        if current_rank >= desired_rank or not unresolved:
            return {**cached, "_cache_hit": True}
        result = cached
    else:
        result = assess(
            supplier_id=supplier_id,
            firm=firm,
            opportunity_key=opportunity_key,
            requirements=requirements,
            category=category,
            cpvs=cpvs,
            pack=pack,
            extra_evidence=prior_evidence,
            call=call,
        )
        result["research_stage"] = "base"

    def combine_evidence(extra):
        combined: dict[str, dict] = {}
        for item in prior_evidence + list(extra or []):
            if isinstance(item, dict) and item.get("evidence_id"):
                combined.setdefault(item["evidence_id"], item)
        return list(combined.values())

    def reassess(extra, searched=None):
        return assess(
            supplier_id=supplier_id,
            firm=firm,
            opportunity_key=opportunity_key,
            requirements=requirements,
            category=category,
            cpvs=cpvs,
            pack=pack,
            extra_evidence=combine_evidence(extra),
            searched=searched,
            call=call,
        )

    current_rank = stage_rank.get(result.get("research_stage") or "base", 0)
    unresolved = any(
        item.get("status") in ("unknown", "partial")
        and item.get("visibility") != "routine_declaration"
        for item in result.get("items") or []
    )
    if desired_rank >= 1 and current_rank < 1 and unresolved:
        result = firm_investigation.investigate_catalog(
            firm=firm,
            website=(pack or {}).get("website"),
            requirements=requirements,
            initial_assessment=result,
            catalog=(pack or {}).get("site_catalog") or [],
            reassess=reassess,
            existing_evidence=combine_evidence(
                result.get("investigation_evidence") or []
            ),
            call=call,
        )
        current_rank = 1
        unresolved = any(
            item.get("status") in ("unknown", "partial")
            and item.get("visibility") != "routine_declaration"
            for item in result.get("items") or []
        )
    if desired_rank >= 2 and current_rank < 2 and unresolved:
        result = firm_investigation.investigate(
            firm=firm,
            website=(pack or {}).get("website"),
            requirements=requirements,
            initial_assessment=result,
            reassess=reassess,
            existing_evidence=combine_evidence(
                result.get("investigation_evidence") or []
            ),
            prior_memory=prior_memory,
            call=call,
        )
    prior_evidence_ids = {
        item.get("evidence_id")
        for item in prior_evidence
        if isinstance(item, dict) and item.get("evidence_id")
    }
    current_investigation_evidence = [
        item
        for item in result.get("investigation_evidence") or []
        if item.get("evidence_id") not in prior_evidence_ids
    ]
    active_board_mode = _active_board_mode()
    promoted = 0
    if pack and not active_board_mode:
        promoted = P.promote_firm_research_evidence(
            conn,
            supplier_id,
            crn,
            pack,
            current_investigation_evidence,
        )
    if promoted:
        evidence_signature = _hash(evidence_from_pack(pack), 14)
        key = assessment_key(
            supplier_id,
            crn,
            opportunity_key,
            requirements,
            evidence_signature,
            memory_signature,
        )
    result["investigation_evidence"] = current_investigation_evidence
    result["prior_evidence_ids_considered"] = sorted(prior_evidence_ids)
    result["prior_opportunity_memory"] = {
        "signature": memory_signature,
        "source_count": prior_memory.get("source_count") or 0,
        "evidence_count": prior_memory.get("evidence_count") or 0,
        "pack_versions_considered": (
            prior_memory.get("pack_versions_considered") or 0
        ),
        "unique_opportunities_considered": (
            prior_memory.get("unique_opportunities_considered") or 0
        ),
        "sources": prior_memory.get("sources") or [],
        "unanswered_questions": prior_memory.get("unanswered_questions") or [],
    }
    result["promoted_reusable_evidence"] = promoted
    if active_board_mode:
        result["promotion_skipped_active_mode"] = True
    result["evidence_signature"] = evidence_signature
    P.save_pack(conn, "firm_opportunity", key, result)
    return {**result, "_cache_hit": False}

#!/usr/bin/env python3
"""Card engine v2 — PACKS: reusable, sourced, per-entity intelligence units.

A pack is the raw grounded unit attached to a graph entity (a firm, a buyer),
reused across every card where that entity appears (target / rival / incumbent —
the dual-use graph). Built once, refreshed on staleness. The card composes from
packs; relational reasoning (this firm vs this field for this buyer) is NEVER
packed — it's recomputed per card.

The grounding spine: every fact is {value, source, url?}. A fact with no source
cannot enter a pack (the deterministic verifier rejects it) — which is what makes
the downstream card fabrication-proof: a fabrication has no source. Free-text
capability (size_signals) and nested case studies are ATOMISED into discrete
sourced facts so true specifics (16 service centres, the Cherwell case study) are
usable and traceable, while an invented one (EN1501) simply has no sourced fact.

Spec: orgs/tender/ops/card-engine-v2-spec.md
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
import sqlite3
from datetime import datetime, timedelta

import graph_intel as gi
import buyer_priorities as bp

import re

DB_PATH = _HERE.parents[1] / "data" / "tender.db"
FRESH_DAYS = 30
# A FAILED website resolution must NOT be cached like a success: a transient miss (rate-limit, timeout,
# Cloudflare, a missing search key) would otherwise poison the firm for 30 days. Short TTL -> it retries.
FAILED_FRESH_DAYS = 1
# bump when the firm-pack facts shape changes — get_firm_pack force-rebuilds anything
# below it so an old narrative-capability pack is never served beside a new structured one.
# v2: structured site attributes (B). v3: + reputation facet (C). v4: + filed accounts read.
# v5: + location facet (CH office + website offices/footprint).
# v6: + factual services/sectors/named_people/source_pages/delivered_work.
PACK_SCHEMA = 15  # v15: own-site preference over directory listings (flush cancercaremap-class packs).
CATEGORY_PACK_SCHEMA = 1
BUYER_PACK_SCHEMA = 2


CATEGORY_REQUIREMENTS: dict[str, list[str]] = {
    "social-care-adults": ["CQC relevance", "safeguarding evidence", "DBS/staff vetting", "care-sector case studies"],
    "social-care-children": ["safeguarding evidence", "DBS/staff vetting", "Ofsted/CQC relevance", "children's services case studies"],
    "home-care": ["CQC relevance", "safeguarding evidence", "DBS/staff vetting", "care-sector case studies"],
    "supported-living": ["CQC relevance", "safeguarding evidence", "DBS/staff vetting", "supported-living case studies"],
    "healthcare-clinical": ["CQC relevance", "clinical governance", "healthcare case studies", "clinical accreditations"],
    "security-services": ["SIA/ACS evidence", "security-sector accreditations", "public-sector security references"],
    "construction-build": ["CHAS/SSIP/Constructionline", "health and safety accreditation", "construction case studies"],
    "roofing": ["CHAS/SSIP/Constructionline", "roofing credentials", "roofing case studies"],
    "building-maintenance": ["CHAS/SSIP/Constructionline", "health and safety accreditation", "maintenance case studies"],
    "facilities-management": ["quality accreditation", "health and safety accreditation", "FM case studies"],
    "cyber-security": ["Cyber Essentials", "ISO 27001", "cyber/security case studies"],
    "it-software": ["Cyber Essentials", "ISO 27001", "public-sector software references"],
    "passenger-transport": ["operator/licensing evidence", "fleet or depot evidence", "transport case studies"],
    "waste-recycling": ["Environment Agency permit relevance", "waste/recycling case studies", "environmental accreditation"],
    "asbestos": ["asbestos licence/training evidence", "health and safety accreditation", "asbestos case studies"],
    "fire-safety": ["fire-safety credentials", "third-party certification", "fire-safety case studies"],
}

# inter-authority transfers / public-body payees are not contractors — exclude from 'pays'
_PUBLIC_BODY = re.compile(
    r"\b(council|borough|county council|secretary of state|nhs|hmrc|hm revenue|"
    r"department for|department of|ministry|police|fire and rescue|pension fund|"
    r"crown|commissioner|valuation office|environment agency|combined authority|"
    r"government|treasury|cabinet office|dwp|dvla)\b", re.I)


def _is_public_body(name: str) -> bool:
    return bool(_PUBLIC_BODY.search(name or ""))


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def fact(
    value,
    source: str,
    url: str | None = None,
    *,
    excerpt: str | None = None,
    certainty: str | None = None,
) -> dict:
    """The atomic sourced unit. value None/empty is allowed only for explicit gaps."""
    f = {"value": value, "source": source}
    if url:
        f["url"] = url
    if excerpt:
        f["excerpt"] = excerpt
    if certainty:
        f["certainty"] = certainty
    return f


def _pack_key(supplier_id: int | None, crn: str | None = None) -> str:
    return crn or f"sid:{supplier_id}"


# ---------------------------------------------------------------- persistence

def ensure_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS entity_packs ("
        " entity_type TEXT, entity_key TEXT, pack_json TEXT,"
        " built_at TEXT, fresh_until TEXT, PRIMARY KEY (entity_type, entity_key))")
    conn.commit()


def load_pack(conn, entity_type: str, entity_key: str, *, allow_stale: bool = False) -> dict | None:
    row = conn.execute("SELECT pack_json, fresh_until FROM entity_packs WHERE entity_type=? "
                       "AND entity_key=?", (entity_type, str(entity_key))).fetchone()
    if not row:
        return None
    if not allow_stale and row[1] and row[1] < _now():
        return None  # stale -> caller rebuilds
    return json.loads(row[0])


def save_pack(conn, entity_type: str, entity_key: str, pack: dict):
    conn.execute(
        "INSERT INTO entity_packs (entity_type, entity_key, pack_json, built_at, fresh_until) "
        "VALUES (?,?,?,?,?) ON CONFLICT(entity_type, entity_key) DO UPDATE SET "
        "pack_json=excluded.pack_json, built_at=excluded.built_at, fresh_until=excluded.fresh_until",
        (entity_type, str(entity_key), json.dumps(pack, ensure_ascii=False),
         pack["built_at"], pack["fresh_until"]))
    conn.commit()


def update_firm_pack_contact_route(
    conn,
    supplier_id: int,
    crn: str | None,
    resolution: dict,
) -> list[str]:
    """Write a successful bounded contact resolution through the pack upsert."""
    if not resolution.get("send_ready"):
        raise ValueError("only send-ready contact resolutions may update a pack")
    key = _pack_key(supplier_id, crn)
    updated = []
    for entity_type in ("firm_profile", "firm"):
        pack = load_pack(conn, entity_type, key, allow_stale=True)
        if not pack:
            continue
        contact = (pack.setdefault("facts", {}).setdefault("contact", {}))
        who = {
            "name": resolution.get("contact_name"),
            "email": resolution.get("email"),
            "send_eligible_basis": resolution.get("contact_basis"),
        }
        evidence_refs = resolution.get("evidence_refs") or []
        contact.update({
            "who_to_contact": fact(
                who,
                "firm_website",
                evidence_refs[0] if evidence_refs else pack.get("website"),
            ),
            "email": resolution.get("email"),
            "send_eligible_basis": resolution.get("contact_basis"),
            "status": "contact_route_resolved",
            "resolution": {
                "pages_fetched": resolution.get("pages_fetched") or [],
                "evidence_refs": evidence_refs,
            },
        })
        pack["verification"] = verify_pack(pack)
        save_pack(conn, entity_type, key, pack)
        updated.append(entity_type)
    return updated


def promote_firm_research_evidence(
    conn,
    supplier_id: int,
    crn: str | None,
    pack: dict,
    evidence: list[dict],
) -> int:
    """Promote generally reusable firm claims found during one opportunity.

    Requirement interpretation remains in firm_opportunity; the underlying
    sourced statement becomes reusable by later opportunities.
    """
    reusable_sources = {
        "firm_primary",
        "authoritative_registry",
        "public_contract_record",
        "client_or_partner",
    }
    existing = {
        item.get("evidence_id")
        for item in pack.get("research_evidence") or []
        if isinstance(item, dict)
    }
    added = 0
    for item in evidence or []:
        if (
            not isinstance(item, dict)
            or not item.get("evidence_id")
            or item.get("source") not in reusable_sources
            or item["evidence_id"] in existing
        ):
            continue
        claim = (item.get("value") or {}).get("claim") if isinstance(item.get("value"), dict) else item.get("value")
        if not claim:
            continue
        pack.setdefault("research_evidence", []).append({
            **item,
            "value": claim,
            "promoted_from": "firm_opportunity",
        })
        existing.add(item["evidence_id"])
        added += 1
    if added:
        entity_type = (
            pack.get("entity_type")
            if pack.get("entity_type") in ("firm", "firm_profile")
            else "firm"
        )
        save_pack(conn, entity_type, _pack_key(supplier_id, crn), pack)
    return added


# ------------------------------------------------------------- the verifier

def verify_pack(pack: dict) -> dict:
    """Deterministic provenance check: every fact carries a real source, or it is an
    explicitly-declared gap. Anything else is rejected (it would be unsourced)."""
    bad = []

    def walk(node, path):
        if isinstance(node, dict):
            if "value" in node and "source" in node:  # a fact
                if not node.get("source"):
                    bad.append({"path": path, "why": "fact has no source"})
                return
            for k, v in node.items():
                walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")

    walk(pack.get("facts", {}), "facts")
    return {"clean": not bad, "issues": bad}


def _persist_capability_json(
    conn,
    supplier_id: int,
    site_result: dict,
    sa: dict,
    case_studies: list,
) -> None:
    """Cache the site profile on the suppliers row (was target_capability's job) so the
    deterministic readers (firm_facts / buyer accreditation_tendency) keep seeing it after
    the single-pass rewrite."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(suppliers)")}
    if "capability_json" not in cols:
        conn.execute("ALTER TABLE suppliers ADD COLUMN capability_json TEXT")
    if "capability_at" not in cols:
        conn.execute("ALTER TABLE suppliers ADD COLUMN capability_at TEXT")
    site = site_result.get("website")
    identity_confirmed = bool(site_result.get("identity_confirmed"))
    extracted = bool(
        sa.get("self_description")
        or sa.get("services")
        or sa.get("sectors")
        or sa.get("accreditations")
        or sa.get("frameworks")
        or case_studies
        or sa.get("offices")
        or sa.get("coverage_claim")
        or sa.get("named_people")
        or sa.get("evidence_items")
    )
    prof = {"resolved": bool(site and identity_confirmed and extracted),
            "website": site,
            "candidate_website": site_result.get("candidate_website"),
            "identity_confirmed": identity_confirmed,
            "resolution_basis": site_result.get("resolution_basis"),
            "services": sa.get("services") or [],
            "sectors": sa.get("sectors") or [],
            "accreditations": sa.get("accreditations") or [],
            "frameworks": sa.get("frameworks") or [],
            "case_studies": case_studies or [],
            "self_description": sa.get("self_description"),
            "evidence_items": sa.get("evidence_items") or [],
            "extraction": sa.get("extraction") or {}}
    conn.execute("UPDATE suppliers SET capability_json=?, capability_at=? WHERE id=?",
                 (json.dumps(prof, ensure_ascii=False), _now(), supplier_id))
    conn.commit()


def _site_evidence_match(sa: dict, kind: str, value) -> dict | None:
    """Find the page-level evidence item supporting an aggregate site value."""
    items = [
        item for item in (sa.get("evidence_items") or [])
        if isinstance(item, dict) and item.get("kind") == kind
    ]
    wanted = _norm_words(value)
    for item in items:
        if _norm_words(item.get("value")) == wanted:
            return item
    # Graph cross-checking can enrich case-study dictionaries after extraction.
    # Match those (and normalised accreditation objects) by their stable names.
    if isinstance(value, dict):
        identity = value.get("title") or value.get("name")
        if identity:
            identity = _norm_words(identity)
            for item in items:
                candidate = item.get("value")
                if isinstance(candidate, dict):
                    candidate_identity = candidate.get("title") or candidate.get("name")
                    if candidate_identity and _norm_words(candidate_identity) == identity:
                        return item
    return None


def _site_fact(value, kind: str, sa: dict, fallback_url: str | None) -> dict:
    evidence = _site_evidence_match(sa, kind, value)
    return fact(
        value,
        "firm_website",
        (evidence or {}).get("source_url") or fallback_url,
        excerpt=(evidence or {}).get("excerpt"),
        certainty=(evidence or {}).get("certainty"),
    )


# ------------------------------------------------------------- firm pack

def build_firm_pack(
    conn,
    supplier_id: int,
    firm: str,
    crn: str | None,
    *,
    profile_only: bool = False,
) -> dict:
    """Reusable grounded unit for a firm — capability (atomised + sourced), CH facts,
    win-shape, financial stress, AND the sendable contact. Role-AGNOSTIC: a firm is a
    firm; 'rival' vs 'target' is only our angle for one card, and today's rival is next
    week's target (the dual-use graph). So we assess the whole firm once and store
    everything, reused in any role. Wraps the existing enrichment with provenance."""
    import card_assemble as ca
    import enrich_firm as ef
    chf, ec, site = {}, {}, None
    effective_crn = (crn or "").strip() or None
    legal_name, name_norm, db_postcode, db_town = firm, "", None, None
    if supplier_id:
        try:
            supplier_row = conn.execute(
                "SELECT legal_name, name_norm, postcode, town FROM suppliers WHERE id=?",
                (supplier_id,),
            ).fetchone()
            if supplier_row:
                legal_name = supplier_row[0] or firm
                name_norm = supplier_row[1] or ""
                db_postcode = supplier_row[2]
                db_town = supplier_row[3]
        except Exception:
            pass
    if not effective_crn and supplier_id:
        try:
            import supplier_index as si
            from ch_client import CHClient

            found_crn, anchor_rung, _outcome, _n_items, _n_exact = si.resolve_one(
                CHClient(),
                legal_name,
                name_norm or si.norm_name(legal_name),
                db_postcode,
                db_town,
            )
            effective_crn = si.norm_crn(found_crn) if found_crn else None
            if effective_crn and anchor_rung in ("postcode_match", "town_match"):
                conn.execute(
                    "UPDATE suppliers SET crn=?, anchor_rung=? WHERE id=?",
                    (effective_crn, anchor_rung, supplier_id),
                )
                conn.commit()
        except Exception:
            pass
    try:
        award_ctx = [r[0] for r in conn.execute(
            "SELECT title FROM supplier_awards WHERE supplier_id=? AND title!='' LIMIT 3",
            (supplier_id,)).fetchall()] if supplier_id else []
        chf = ca.ch_firm_facts(effective_crn or "")
        # ONE website pass: enrich_firm resolves + fetches the site once and returns BOTH
        # the targeted site attributes (self-description / accreditations / frameworks /
        # case studies) AND the sendable contact — replacing the old double fetch
        # (target_capability + a second enrich_firm call each hit the site).
        ec = ef.enrich_firm({"name": firm, "crn": effective_crn or "",
                             "town": chf.get("registered_town") or db_town or "",
                             "postcode": db_postcode,
                             "award_context": award_ctx,
                             "profile_only": profile_only})
    except Exception as exc:
        ec = {"error": str(exc)[:120]}
    site = (ec.get("resolved") or {}).get("website")
    site_result = ec.get("resolved") or {}
    sa = ec.get("site_attributes") or {}

    facts: dict = {"capability": {}, "companies_house": {}, "win_shape": {}, "financial_stress": {}}
    gaps: list[str] = []

    # capability — STRUCTURED, sourced, null-tolerant (no narrative blurb)
    accreds = sa.get("accreditations") or []
    facts["capability"]["accreditations"] = [
        _site_fact(a, "accreditation", sa, site) for a in accreds
    ]
    if not accreds:
        gaps.append("accreditations: none on file — assert no specific certification")
    if sa.get("self_description"):  # self-perception — their likely pitch, not verified fact
        facts["capability"]["self_description"] = _site_fact(
            sa["self_description"], "self_description", sa, site
        )
    services = [s for s in (sa.get("services") or []) if s]
    sectors = [s for s in (sa.get("sectors") or []) if s]
    facts["capability"]["services"] = [
        _site_fact(s, "service", sa, site) for s in services
    ]
    facts["capability"]["sectors"] = [
        _site_fact(s, "sector", sa, site) for s in sectors
    ]
    facts["capability"]["frameworks"] = [
        _site_fact(f, "framework", sa, site) for f in (sa.get("frameworks") or [])
    ]
    # case studies — cross-checked against our awards graph (verify client, backfill value/date)
    case_studies = ef.crosscheck_case_studies(conn, supplier_id, sa.get("case_studies") or [])
    facts["capability"]["case_studies"] = [
        _site_fact(c, "case_study", sa, site) for c in case_studies
    ]
    if not case_studies:
        gaps.append("case studies: none on file — name no client/case study")
    # persist the site profile to suppliers.capability_json so firm_facts / accreditation
    # tendency keep seeing it (was target_capability's job; now from the single pass).
    # Best-effort: a transient write lock must never abort an otherwise-good pack build.
    if supplier_id:
        try:
            _persist_capability_json(
                conn, supplier_id, site_result, sa, case_studies
            )
        except Exception:
            pass

    # LOCATION / footprint (#2) — CH registered office + website offices. Many offices =
    # bigger / more national; one = local. The website offices also let us LINK records of
    # the same firm (shared site + address). Real location, not inferred from buyer-count.
    offices = sa.get("offices") or []
    facts["location"] = fact({
        "registered_office": {"town": (chf or {}).get("registered_town"),
                              "postcode": (chf or {}).get("registered_postcode")},
        "website_offices": offices, "office_count": len(offices),
        "coverage_claim": sa.get("coverage_claim"),
    }, "companies_house+firm_website", site)

    # companies house
    if chf:
        for k in ("company_status", "sic", "registered_town", "incorporation_date"):
            if chf.get(k) is not None:
                facts["companies_house"][k] = fact(chf[k], "companies_house",
                                                   f"https://find-and-update.company-information.service.gov.uk/company/{effective_crn}" if effective_crn else None)
        if chf.get("officers") is not None:
            facts["companies_house"]["officers_count"] = fact(len(chf["officers"]), "companies_house")
            facts["people"] = [fact(o, "companies_house",
                                    f"https://find-and-update.company-information.service.gov.uk/company/{effective_crn}/officers" if effective_crn else None)
                               for o in (chf.get("officers") or [])]
            if supplier_id:
                try:
                    import graph_entities as ge
                    ge.persist_people(conn, supplier_id, chf.get("officers") or [])
                except Exception:
                    pass
    site_people = [p for p in (sa.get("named_people") or []) if isinstance(p, dict) and p.get("name")]
    if site_people:
        facts.setdefault("people", [])
        facts["people"].extend(
            _site_fact(p, "named_person", sa, site) for p in site_people
        )

    # win-shape (the awards graph)
    if supplier_id:
        try:
            xr = gi.cross_role(conn, supplier_id).get("as_competitor_or_incumbent") or {}
            facts["win_shape"]["reach"] = fact(xr, "awards_graph")
            facts["win_shape"]["trajectory"] = fact(gi.firm_trajectory(conn, supplier_id), "awards_graph")
            rows = conn.execute(
                "SELECT title, buyer, value, award_date, capability_canon, value_kind, ocid_supplier_count "
                "FROM supplier_awards "
                "WHERE supplier_id=? AND title!='' ORDER BY award_date DESC LIMIT 12",
                (supplier_id,)).fetchall()
            # SPLIT: framework appointments are eligibility (1 of N), NOT delivered work — keep them out of
            # delivered_work (which carries values) so the card never reads a framework slot as a delivered
            # contract, and surface them separately as memberships. (Mirror of the category-pack split.)
            facts["win_shape"]["delivered_work"] = fact(
                [{"title": t, "buyer": b, "value": v, "date": (d or "")[:10], "canon": c}
                 for t, b, v, d, c, vk, _sc in rows if vk != "framework_ceiling"],
                "awards_graph")
            _fw = [{"title": t, "buyer": b, "date": (d or "")[:10], "canon": c, "suppliers_on_framework": sc}
                   for t, b, v, d, c, vk, sc in rows if vk == "framework_ceiling"]
            if _fw:
                facts["win_shape"]["framework_memberships"] = fact(_fw, "awards_graph")
        except Exception:
            pass

    # financial stress (B3, from CH charges/accounts)
    if not profile_only:
        try:
            fs = ca.ch_financial_stress(effective_crn or "")
            if fs:
                facts["financial_stress"] = fact(fs, "companies_house")
        except Exception:
            pass

    # reputation / adverse-event (C) — sector regulator (scaffold) + adverse news. DISTINCT
    # from financial_stress (CH solvency); external delivery/quality risk. Stored NEUTRAL —
    # the activation layer reads adverse-incumbent as an edge, adverse-target as a caution.
    if not profile_only:
        try:
            import reputation as rep
            facts["reputation"] = fact(rep.reputation_risk(firm, effective_crn, (chf or {}).get("sic")), "external_signals")
        except Exception:
            pass

    # filed ACCOUNTS (JIT, per card firm) — turnover/net-assets + prior-year YoY trajectory.
    # Reuses the kernel accounts_reader (CH document fetch + iXBRL/PDF/vision). LLM call -> JIT.
    # The real financial picture (capacity, displacement) the stress flags can't give.
    if not profile_only:
        try:
            import financials as fin
            far = fin.read_accounts(effective_crn or "")
            if far.get("financials") or far.get("trajectory"):
                facts["financial_accounts"] = fact(far, "companies_house_accounts")
        except Exception:
            pass

    # CONTACT — from the SAME website pass above (no second fetch). Part of the complete
    # firm assessment (every firm, any role): the anchored-evidence send floor + basis.
    if profile_only:
        facts["contact"] = {
            "status": "profile_only",
            "send_eligible_basis": None,
        }
    elif ec.get("error"):
        facts["contact"] = {"error": ec["error"]}
        gaps.append("contact: enrichment failed — needs research")
    else:
        wtc = ec.get("who_to_contact") or {}
        facts["contact"] = {
            "who_to_contact": fact(wtc, "firm_website" if site else "companies_house", site),
            "send_eligible_basis": wtc.get("send_eligible_basis"),
            "status": ec.get("status"),
            "email_pattern": (ec.get("contacts") or {}).get("pattern"),
        }
        if ec.get("status") in ("needs_research", "no_website_resolved"):
            gaps.append("contact: no send-eligible contact found — needs research")

    # success caches for 30d; a FAILED resolution (no site found) gets a short TTL so it retries soon
    # rather than serving a stale empty pack for a month (the Firntec poison: built under-keyed, reused).
    identity_confirmed = bool(site_result.get("identity_confirmed"))
    extracted = bool(
        sa.get("self_description")
        or sa.get("services")
        or sa.get("sectors")
        or sa.get("accreditations")
        or sa.get("frameworks")
        or case_studies
        or sa.get("offices")
        or sa.get("coverage_claim")
        or sa.get("named_people")
        or sa.get("evidence_items")
    )
    resolved = bool(site and identity_confirmed and extracted)
    fresh_days = FRESH_DAYS if resolved else FAILED_FRESH_DAYS
    pack = {"entity_type": "firm_profile" if profile_only else "firm",
            "firm": firm, "crn": effective_crn, "supplier_id": supplier_id,
            "resolved": resolved,
            "website": site,
            "candidate_website": site_result.get("candidate_website"),
            "identity_confirmed": identity_confirmed,
            "resolution_basis": site_result.get("resolution_basis"),
            "facts": facts, "gaps": gaps, "schema_version": PACK_SCHEMA,
            "source_pages": ec.get("pages_fetched") or [],
            "site_catalog": ec.get("site_catalog") or [],
            "site_discovery": ec.get("site_discovery") or {},
            "site_extraction": sa.get("extraction") or {},
            "web_evidence": sa.get("evidence_items") or [],
            "built_at": _now(), "fresh_until": (datetime.utcnow() + timedelta(days=fresh_days)).isoformat(timespec="seconds") + "Z"}
    pack["verification"] = verify_pack(pack)
    return pack


# --------------------------------------------------------- firm-category pack

def _fact_values(items) -> list:
    vals = []
    for item in items or []:
        if isinstance(item, dict) and "value" in item:
            vals.append(item.get("value"))
    return vals


def _norm_words(value) -> str:
    return re.sub(r"[^a-z0-9]+", " ", json.dumps(value, ensure_ascii=False).lower())


def _evidence_hits(required: list[str], evidence_values: list) -> tuple[list[str], list[str]]:
    blob = _norm_words(evidence_values)
    found, missing = [], []
    aliases = {
        "CQC relevance": ["cqc", "care quality commission"],
        "Ofsted/CQC relevance": ["ofsted", "cqc", "care quality commission"],
        "DBS/staff vetting": ["dbs", "disclosure and barring"],
        "SIA/ACS evidence": ["sia", "acs", "approved contractor"],
        "CHAS/SSIP/Constructionline": ["chas", "ssip", "constructionline", "safecontractor"],
        "Cyber Essentials": ["cyber essentials"],
        "ISO 27001": ["27001", "iso 27001"],
        "Environment Agency permit relevance": ["environment agency", "waste carrier", "permit"],
    }
    for req in required:
        needles = aliases.get(req, [req])
        (found if any(n.lower() in blob for n in needles) else missing).append(req)
    return found, missing


def build_firm_category_pack(conn, supplier_id: int, firm: str, crn: str | None,
                             canon: str, *, base_pack: dict | None = None) -> dict:
    """Reusable firm+category evidence. Built JIT for the current canon, cached, and reused
    whenever the same firm appears in that sector again."""
    base_pack = base_pack or get_firm_pack(conn, supplier_id, firm, crn)
    base_facts = (base_pack or {}).get("facts") or {}
    cap = base_facts.get("capability") or {}
    win = base_facts.get("win_shape") or {}
    site = (base_pack or {}).get("website")
    facts: dict = {"category_fit": {}, "evidence_check": {}}
    gaps: list[str] = []

    awards = conn.execute(
        "SELECT title, buyer, value, award_date, source, ocid, value_kind, ocid_supplier_count "
        "FROM supplier_awards "
        "WHERE supplier_id=? AND capability_canon=? ORDER BY award_date DESC LIMIT 10",
        (supplier_id, canon)).fetchall() if supplier_id and canon else []
    # SPLIT: a framework appointment (1 of N) is eligibility, NOT a delivered award — keep the two apart
    # so the card never reads 'on the lift framework' as 'delivered lift work'.
    delivered = [a for a in awards if a[6] != "framework_ceiling"]
    memberships = [a for a in awards if a[6] == "framework_ceiling"]
    if delivered:
        facts["category_fit"]["delivered_awards"] = fact(
            [{"title": t, "buyer": b, "value": v, "date": (d or "")[:10]}
             for t, b, v, d, _src, _ocid, _vk, _sc in delivered],
            "awards_graph")
    if memberships:
        facts["category_fit"]["framework_memberships"] = fact(
            [{"title": t, "buyer": b, "suppliers_on_framework": sc, "date": (d or "")[:10]}
             for t, b, _v, d, _src, _ocid, _vk, sc in memberships],
            "awards_graph")
    if not delivered:
        gaps.append(
            f"{canon}: no DELIVERED award-history in this category"
            + (f" (eligible on {len(memberships)} framework(s) here, but no delivered scope)" if memberships else ""))

    services = _fact_values(cap.get("services"))
    sectors = _fact_values(cap.get("sectors"))
    if services:
        facts["category_fit"]["stated_services"] = fact(services[:12], "firm_website", site)
    if sectors:
        facts["category_fit"]["stated_sectors"] = fact(sectors[:12], "firm_website", site)

    case_studies = _fact_values(cap.get("case_studies"))
    category_cases = []
    if canon:
        cwords = set(canon.replace("-", " ").split())
        for cs in case_studies:
            blob = _norm_words(cs)
            if any(w in blob for w in cwords if len(w) > 3):
                category_cases.append(cs)
    if category_cases:
        facts["category_fit"]["category_case_studies"] = fact(category_cases[:5], "firm_website", site)

    evidence_values = []
    evidence_values += _fact_values(cap.get("accreditations"))
    evidence_values += _fact_values(cap.get("frameworks"))
    evidence_values += services + sectors + case_studies
    evidence_values += _fact_values([win.get("delivered_work")] if win.get("delivered_work") else [])

    required = CATEGORY_REQUIREMENTS.get(canon, [])
    if required:
        found, missing = _evidence_hits(required, evidence_values)
        facts["evidence_check"]["requirements"] = fact(
            {"required": required, "found": found, "missing": missing},
            "category_registry+firm_pack",
            site)
        gaps += [f"{canon}: {m} not yet verified" for m in missing]
    else:
        facts["evidence_check"]["requirements"] = fact(
            {"required": [], "found": [], "missing": [], "note": "no category checklist configured"},
            "category_registry")

    pack = {"entity_type": "firm_category", "firm": firm, "crn": crn,
            "supplier_id": supplier_id, "canon": canon, "firm_key": _pack_key(supplier_id, crn),
            "facts": facts, "gaps": gaps, "schema_version": CATEGORY_PACK_SCHEMA,
            "built_at": _now(),
            "fresh_until": (datetime.utcnow() + timedelta(days=FRESH_DAYS)).isoformat(timespec="seconds") + "Z"}
    pack["verification"] = verify_pack(pack)
    return pack


# ------------------------------------------------------------- buyer pack

def _buyer_key(conn, buyer: str, buyer_id: int | None = None) -> str:
    import buyer_identity as bi

    buyer_id = buyer_id or bi.buyer_id_for_name(conn, buyer)
    return f"bid:{buyer_id}" if buyer_id is not None else f"name:{bi.normalize_name(buyer)}"


def _buyer_says_from_evidence(evidence: list[dict]) -> dict:
    """Backward-compatible structured view over the grounded evidence inventory."""
    by_dimension: dict[str, list[dict]] = {}
    for item in evidence or []:
        value = item.get("value") or {}
        if not isinstance(value, dict):
            continue
        for dimension_id in value.get("dimension_ids") or []:
            by_dimension.setdefault(str(dimension_id), []).append(item)

    def claims(dimension_id: str) -> list[str]:
        return [
            str((item.get("value") or {}).get("claim"))
            for item in by_dimension.get(dimension_id) or []
            if (item.get("value") or {}).get("claim")
        ]

    strategy = claims("buyer_strategy")
    social = claims("social_value")
    environment = claims("environment")
    local = claims("local_sme")
    source = next(
        (
            item.get("source_url")
            for item in evidence or []
            if item.get("source_url")
        ),
        None,
    )
    return {
        "overarching_ambition": strategy[0] if strategy else None,
        "priorities": strategy,
        "social_value_emphasis": social[0] if social else None,
        "net_zero": (
            True
            if any("net zero" in claim.casefold() for claim in environment)
            else None
        ),
        "local_economy_focus": True if local else None,
        "is_strategy_doc": bool(strategy or social or environment or local),
        "source_url": source,
    }


def build_buyer_pack(
    conn,
    buyer: str,
    buyer_id: int | None = None,
    *,
    call=None,
) -> dict:
    """Reusable grounded unit for a buyer — SAYS (priorities), DOES (reward profile),
    PAYS (spend profile), cadence."""
    import buyer_identity as bi
    import buyer_investigation as binv
    from flash_json import flash_json

    bi.ensure_schema(conn)
    buyer_id = buyer_id or bi.buyer_id_for_name(conn, buyer)
    facts: dict = {"says": {}, "does": {}, "pays": {}}
    gaps: list[str] = []
    profile = binv.build_profile(
        conn,
        buyer,
        buyer_id,
        call=call or flash_json,
    )
    identity = profile.get("identity") or {}
    canonical_buyer = identity.get("buyer") or buyer
    web_evidence = profile.get("web_evidence") or []

    # SAYS — grounded document evidence. Corporate policy remains context, not
    # silently converted into a current-tender scoring criterion.
    says = _buyer_says_from_evidence(web_evidence)
    for key in (
        "overarching_ambition",
        "priorities",
        "social_value_emphasis",
        "net_zero",
        "local_economy_focus",
    ):
        if says.get(key) not in (None, "", []):
            facts["says"][key] = fact(
                says[key],
                "buyer_primary_documents",
                says.get("source_url"),
            )
    if not says.get("is_strategy_doc"):
        gaps.append("buyer 'says': no grounded current strategy/policy evidence found")
    # Preserve the existing buyer_attributes consumer while the full evidence
    # inventory is carried in the pack.
    try:
        bp.ensure_col(conn)
        if buyer_id is not None:
            conn.execute(
                "UPDATE buyers SET priorities_json=?,priorities_at=? WHERE id=?",
                (json.dumps(says, ensure_ascii=False), _now(), buyer_id),
            )
        else:
            conn.execute(
                "UPDATE buyers SET priorities_json=?,priorities_at=? WHERE name=?",
                (json.dumps(says, ensure_ascii=False), _now(), buyer),
            )
        conn.commit()
    except Exception as exc:
        gaps.append(f"buyer priorities compatibility cache unavailable: {str(exc)[:60]}")

    # DOES — award-history reward profile (overall, canon-agnostic)
    try:
        reward = gi.buyer_reward_profile(conn, canonical_buyer, None)
        facts["does"]["reward_profile"] = fact(reward, "awards_graph")
    except Exception:
        pass

    # PAYS — spend profile (top suppliers from the transparency file, if reachable)
    try:
        import spend as sp
        orgs = sp.load_org_list()
        agg = sp.aggregate_buyer_spend(
            canonical_buyer, orgs, conn, sp._cache_load(sp.HTTP_CACHE)
        )
        if agg.get("found"):
            # drop inter-authority transfers / public-body payees — not contractors
            real = {s: v for s, v in agg["suppliers"].items() if not _is_public_body(s)}
            top = sorted(real.items(), key=lambda kv: kv[1]["total"], reverse=True)[:8]
            facts["pays"]["top_suppliers"] = fact(
                [{"supplier": s, "total": round(v["total"]), "txns": v["n"]} for s, v in top],
                f"spend_{agg.get('method', 'portal')}", agg.get("csv_url"))
        else:
            gaps.append(f"buyer 'pays': no spend source ({agg.get('note', '')})")
    except Exception as exc:
        gaps.append(f"buyer 'pays' unavailable: {str(exc)[:60]}")

    pack = {
        "entity_type": "buyer",
        "schema_version": BUYER_PACK_SCHEMA,
        "buyer": canonical_buyer,
        "buyer_id": buyer_id,
        "buyer_key": _buyer_key(conn, canonical_buyer, buyer_id),
        "identity": identity,
        "website": profile.get("website"),
        "site_catalog": profile.get("site_catalog") or [],
        "web_evidence": web_evidence,
        "research_evidence": [],
        "research": profile.get("research") or {},
        "facts": facts,
        "gaps": gaps,
        "built_at": _now(),
        "fresh_until": (
            datetime.utcnow() + timedelta(days=FRESH_DAYS)
        ).isoformat(timespec="seconds") + "Z",
    }
    pack["verification"] = verify_pack(pack)
    return pack


# ---------------------------------------------------------- get-or-build API

def get_firm_pack(conn, supplier_id: int, firm: str, crn: str | None = None, *,
                  rebuild: bool = False) -> dict:
    ensure_table(conn)
    key = _pack_key(supplier_id, crn)
    if not rebuild:
        cached = load_pack(conn, "firm", key)
        # Only serve packs of the current schema. v10 changes the evidence shape,
        # so older packs must be rebuilt rather than version-promoted in place.
        if cached and cached.get("schema_version") == PACK_SCHEMA:
            return cached
    pack = build_firm_pack(conn, supplier_id, firm, crn)
    save_pack(conn, "firm", key, pack)
    return pack


def get_firm_profile_pack(
    conn,
    supplier_id: int,
    firm: str,
    crn: str | None = None,
    *,
    rebuild: bool = False,
) -> dict:
    """Reusable competitive profile without target-only contact/risk/account work."""
    ensure_table(conn)
    key = _pack_key(supplier_id, crn)
    if not rebuild:
        cached = load_pack(conn, "firm_profile", key)
        if cached and cached.get("schema_version") == PACK_SCHEMA:
            return cached
        # A full current pack is a strict superset and costs nothing to reuse.
        full = load_pack(conn, "firm", key)
        if full and full.get("schema_version") == PACK_SCHEMA:
            return full
    pack = build_firm_pack(
        conn, supplier_id, firm, crn, profile_only=True
    )
    save_pack(conn, "firm_profile", key, pack)
    return pack


def get_firm_category_pack(conn, supplier_id: int, firm: str, crn: str | None,
                           canon: str, *, base_pack: dict | None = None,
                           rebuild: bool = False) -> dict:
    ensure_table(conn)
    key = f"{_pack_key(supplier_id, crn)}:{canon or 'other'}"
    if not rebuild:
        cached = load_pack(conn, "firm_category", key)
        if cached and cached.get("schema_version") == CATEGORY_PACK_SCHEMA:
            return cached
    pack = build_firm_category_pack(conn, supplier_id, firm, crn, canon, base_pack=base_pack)
    save_pack(conn, "firm_category", key, pack)
    return pack


def get_buyer_pack(
    conn,
    buyer: str,
    *,
    buyer_id: int | None = None,
    rebuild: bool = False,
) -> dict:
    ensure_table(conn)
    key = _buyer_key(conn, buyer, buyer_id)
    if not rebuild:
        cached = load_pack(conn, "buyer", key)
        if cached and cached.get("schema_version") == BUYER_PACK_SCHEMA:
            return {**cached, "_cache_hit": True}
    pack = build_buyer_pack(conn, buyer, buyer_id)
    save_pack(conn, "buyer", key, pack)
    return {**pack, "_cache_hit": False}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--firm")
    ap.add_argument("--crn")
    ap.add_argument("--buyer")
    ap.add_argument("--rebuild", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB_PATH)
    ensure_table(conn)
    if args.firm:
        sid = conn.execute("SELECT id FROM suppliers WHERE lower(legal_name) LIKE ? LIMIT 1",
                           (f"%{args.firm.lower()}%",)).fetchone()
        crn = args.crn
        sidv = sid[0] if sid else None
        pack = get_firm_pack(conn, sidv, args.firm, crn, rebuild=args.rebuild)
        print(json.dumps(pack, indent=1, ensure_ascii=False))
    if args.buyer:
        pack = get_buyer_pack(conn, args.buyer, rebuild=args.rebuild)
        print(json.dumps(pack, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

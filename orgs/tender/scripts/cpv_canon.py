#!/usr/bin/env python3
"""Deterministic CPV -> capability_canon map (no LLM, 100% coverage).

The matching spine used to lead on `capability_canon`, an LLM-tagged column present on only ~9% of the
awards graph, with CPV (100% coverage) silently carrying field/rarity. This flips it: CPV is the base,
and canon is a deterministic ROLLUP of the CPV code via a longest-prefix map onto the 70-category
controlled vocabulary (consolidate_tags.CANON). Coarse-but-correct for the 91% we never tagged; the
JIT CPV<->title review in the deep-map call refines the precise canon on the one picked opportunity,
and the title is the cross-check when a buyer files a CPV wrongly.

Design: orgs/tender/ops/cpv-canon-requirements-redesign.md  (Phase 1).

The map is ORDERED longest-prefix-wins: a leaf CPV inherits the canon of the deepest matching prefix.
Division (2-digit) entries are the base; finer group/class entries are overrides where a division spans
several canons (45 construction = build/roof/M&E/demolition; 79 business = legal/marketing/HR; etc.).
Validated against the tagged 9% by cpv_canon.py --validate (agreement report, surfaces disagreements).
"""
from __future__ import annotations

import json

# The controlled vocabulary (kept in sync with consolidate_tags.CANON). Facets/canons are these strings.
# NOTE: any canon emitted below MUST be in this set (validated at import).
CANON_VOCAB = {
    "construction-build", "civil-engineering", "roofing", "scaffolding", "mechanical-electrical",
    "building-maintenance", "highways-maintenance", "grounds-maintenance", "tree-arboriculture",
    "cleaning", "waste-recycling", "pest-control", "security-services", "facilities-management",
    "catering", "passenger-transport", "fleet-vehicles", "logistics-distribution", "social-care-adults",
    "social-care-children", "home-care", "supported-living", "healthcare-clinical", "medical-equipment",
    "pharmacy", "mental-health", "education-schools", "training-skills", "apprenticeships", "childcare",
    "it-software", "it-hardware", "it-services", "telecoms", "cyber-security", "data-analytics",
    "consultancy-management", "legal-services", "financial-audit", "insurance", "hr-recruitment",
    "marketing-comms", "print-design", "research-evaluation", "architecture-design", "surveying-property",
    "property-estates", "housing-management", "energy-utilities", "renewables-retrofit", "water-environment",
    "engineering-technical", "laboratory-testing", "equipment-supply", "furniture-supply", "ppe-uniforms",
    "food-supply", "agriculture", "leisure-culture", "events", "translation-interpreting", "postal",
    "highways-construction", "street-lighting", "flood-drainage", "demolition", "asbestos", "fire-safety",
    "lift-services", "other",
}

# prefix -> canon. Order does NOT matter (lookup does longest-prefix); grouped by division for review.
_MAP: dict[str, str] = {
    # -- primary produce / food / materials --
    "03": "agriculture",
    "09": "energy-utilities",
    "0933": "renewables-retrofit",       # solar energy
    "14": "equipment-supply",            # mining, basic metals, minerals
    "15": "food-supply",
    "16": "grounds-maintenance",         # agricultural machinery (mowers, tractors)
    "18": "ppe-uniforms", "19": "ppe-uniforms",   # clothing/footwear; leather/textile
    "22": "print-design",                # printed matter, books, forms
    "24": "equipment-supply",            # chemical products
    "2415": "agriculture",               # fertilisers
    # -- equipment / machinery --
    "30": "it-hardware",                 # office & computing machinery
    "3019": "equipment-supply", "3014": "equipment-supply", "3012": "equipment-supply",  # office supplies/paper
    "31": "equipment-supply",            # electrical machinery/apparatus/cable
    "3152": "street-lighting", "31527": "street-lighting",   # lamps/luminaires for streets
    "32": "telecoms",                    # radio/tv/communication equipment
    "33": "medical-equipment",
    "3360": "pharmacy", "33600": "pharmacy", "33661": "pharmacy",   # pharmaceutical products
    "34": "fleet-vehicles",              # transport equipment (vehicles)
    "35": "security-services",           # security/fire/police/defence equipment
    "3511": "fire-safety", "35111": "fire-safety",  # firefighting equipment
    "37": "leisure-culture",             # instruments, sport goods, games
    "38": "laboratory-testing",          # lab/optical/precision instruments
    "39": "furniture-supply",
    "42": "equipment-supply",            # industrial machinery
    "43": "equipment-supply",            # mining/construction machinery
    "44": "construction-build",          # construction materials & structures
    "48": "it-software",                 # software packages & information systems
    # -- construction work (45) --
    "45": "construction-build",
    "4511": "demolition", "45111": "demolition",
    "4522": "civil-engineering", "4523": "civil-engineering", "4524": "civil-engineering", "4525": "civil-engineering",
    "45233": "highways-construction",
    "45246": "flood-drainage", "45247": "flood-drainage",
    "45259": "building-maintenance",
    "4526": "roofing",
    "45262100": "scaffolding", "45262110": "scaffolding",
    "4531": "mechanical-electrical", "4533": "mechanical-electrical", "4535": "mechanical-electrical",
    "4532": "building-maintenance",      # insulation
    # -- maintenance / repair (50) --
    "50": "building-maintenance",
    "5011": "fleet-vehicles", "5012": "fleet-vehicles", "5013": "fleet-vehicles", "5014": "fleet-vehicles", "5018": "fleet-vehicles",
    "5021": "engineering-technical", "5022": "engineering-technical", "5024": "engineering-technical",  # aircraft/rail/ship
    "5042": "medical-equipment", "50421": "medical-equipment",
    "5053": "mechanical-electrical",
    "5072": "mechanical-electrical", "50721": "mechanical-electrical",   # heating operation
    "5075": "lift-services", "50750": "lift-services",
    "50232": "street-lighting",
    "51": "engineering-technical",       # installation services
    # -- catering / transport --
    "55": "catering",
    "60": "passenger-transport",
    "6020": "logistics-distribution", "6021": "logistics-distribution", "6024": "logistics-distribution", "60161": "logistics-distribution",
    "63": "logistics-distribution",
    "64": "postal",
    "6421": "telecoms", "6422": "telecoms",
    "65": "energy-utilities",
    "6511": "water-environment", "6512": "water-environment",
    "66": "financial-audit",
    "6651": "insurance", "66510": "insurance", "66512": "insurance", "66513": "insurance", "66516": "insurance",
    "70": "property-estates",
    # -- professional / architectural / engineering (71) --
    "71": "engineering-technical",
    "712": "architecture-design", "7121": "architecture-design", "7122": "architecture-design", "7124": "architecture-design",
    "71313": "water-environment",
    "71351": "surveying-property", "71354": "surveying-property",
    # -- IT (72) --
    "72": "it-services",
    "72212": "it-software", "7226": "it-software", "72261": "it-services",
    "7231": "data-analytics", "7232": "data-analytics",
    # -- R&D --
    "73": "research-evaluation",
    # -- public admin --
    "75": "consultancy-management",
    "7525": "fire-safety",               # firefighting/rescue services
    # -- horticulture / forestry (77) --
    "77": "grounds-maintenance",
    "7727": "tree-arboriculture", "7734": "tree-arboriculture", "77341": "tree-arboriculture",
    # -- business services (79) --
    "79": "consultancy-management",
    "7910": "legal-services", "7911": "legal-services", "7912": "legal-services", "7913": "legal-services",
    "7921": "financial-audit", "79210": "financial-audit", "79211": "financial-audit", "79212": "financial-audit",
    "7932": "research-evaluation", "79320": "research-evaluation",   # market research
    "7934": "marketing-comms", "79341": "marketing-comms", "79416": "marketing-comms",   # advertising / PR
    "7940": "consultancy-management", "7941": "consultancy-management", "7942": "consultancy-management",
    "7960": "hr-recruitment", "7961": "hr-recruitment", "7962": "hr-recruitment",
    "7971": "security-services", "7972": "security-services",
    "798": "print-design",               # printing & related services (7980-7982)
    "7953": "translation-interpreting", "79530": "translation-interpreting", "79540": "translation-interpreting",
    "7995": "events", "79952": "events", "79951": "events",
    # -- education (80) --
    "80": "education-schools",
    "8040": "training-skills", "8050": "training-skills", "8053": "training-skills",
    "8055": "training-skills", "8057": "training-skills",
    # -- health & social work (85) --
    "85": "healthcare-clinical",
    "853": "social-care-adults",         # social work & related (default; finer codes below)
    "85312": "home-care", "85311": "social-care-adults", "8531": "social-care-adults",
    "8532": "childcare", "85320": "childcare",
    "85121270": "mental-health", "85147": "healthcare-clinical",
    # -- environmental / cleaning / waste (90) --
    "90": "waste-recycling",
    "9091": "cleaning", "90910": "cleaning", "90911": "cleaning", "90919": "cleaning",
    "90923": "pest-control",
    "9065": "asbestos", "90650": "asbestos",
    "9070": "water-environment", "9071": "water-environment", "9072": "water-environment", "9073": "water-environment", "9074": "water-environment",
    # -- culture / other --
    "92": "leisure-culture",
    "9221": "marketing-comms", "9222": "marketing-comms",   # media/TV production
    "98": "other",
    "9851": "hr-recruitment",            # industrial/commercial labour services
}

# validate the vocabulary at import (fail fast on a typo)
_bad = {v for v in _MAP.values() if v not in CANON_VOCAB}
assert not _bad, f"cpv_canon: unknown canon(s) in _MAP: {_bad}"


def canon_for_code(code: str) -> str:
    """Longest-prefix match of a single CPV code -> canon. '' if no prefix matches (unknown division)."""
    c = str(code or "").strip()
    if not (c and c[:2].isdigit()):
        return ""
    for n in range(len(c), 1, -1):          # longest prefix first
        hit = _MAP.get(c[:n])
        if hit:
            return hit
    return ""


def facets_for_cpvs(cpvs) -> list[str]:
    """All CPVs -> the DISTINCT set of canons = the opportunity's facets (collapses same-canon variants,
    keeps genuinely-different services). Order-preserving, most-specific first (input order is the feed's
    primary-first order). Empty string canons dropped."""
    if isinstance(cpvs, str):
        try:
            cpvs = json.loads(cpvs or "[]")
        except (ValueError, TypeError):
            cpvs = []
    out: list[str] = []
    for c in (cpvs or []):
        canon = canon_for_code(c)
        if canon and canon not in out:
            out.append(canon)
    return out


def primary_canon(cpvs) -> str:
    """The single best canon for an opportunity: the facet of the most-specific CPV (deepest code),
    falling back to the first facet. Used where one canon is needed (matching key, band lookups)."""
    if isinstance(cpvs, str):
        try:
            cpvs = json.loads(cpvs or "[]")
        except (ValueError, TypeError):
            cpvs = []
    coded = [(str(c), canon_for_code(c)) for c in (cpvs or [])]
    coded = [(c, k) for c, k in coded if k]
    if not coded:
        return ""
    # most-specific = longest meaningful code (strip trailing zeros), tiebreak input order
    coded.sort(key=lambda ck: len(ck[0].rstrip("0")), reverse=True)
    return coded[0][1]


def _validate(db: str) -> int:
    """Agreement of the deterministic map vs the tagged 9% (the training data). Surfaces the
    highest-volume disagreements so the map can be tuned. Old tags are noisy, so <100% is expected;
    we watch the big systematic gaps."""
    import sqlite3
    from collections import Counter, defaultdict
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT cpvs_json, capability_canon FROM supplier_awards "
                        "WHERE capability_canon IS NOT NULL AND capability_canon!='' "
                        "AND cpvs_json IS NOT NULL").fetchall()
    agree = miss = 0
    by_div = defaultdict(lambda: [0, 0])          # div -> [agree, total]
    disagree = Counter()                          # (div, mapped, tagged) -> n
    for cj, tagged in rows:
        try:
            arr = json.loads(cj or "[]")
        except (ValueError, TypeError):
            arr = []
        if not arr:
            continue
        mapped = primary_canon(arr)
        div = str(arr[0])[:2]
        by_div[div][1] += 1
        if mapped == tagged:
            agree += 1
            by_div[div][0] += 1
        else:
            miss += 1
            disagree[(div, mapped or "(none)", tagged)] += 1
    tot = agree + miss
    print(f"raw agreement vs tagged 9% (noisy): {agree}/{tot} = {agree/tot:.0%}")
    # HONEST metric: agreement on CONFIDENT prefixes only — 4-digit classes where the tagged data
    # itself concentrates on one canon (purity>=70%, support>=20). This measures whether the map got
    # the LEARNABLE mapping right, without penalising noisy tags or within-division fineness CPV can't
    # reach (that is the JIT title review's job, by design).
    prefix_canon = defaultdict(Counter)
    for cj, tagged in rows:
        try:
            arr = json.loads(cj or "[]")
        except (ValueError, TypeError):
            arr = []
        if arr:
            prefix_canon[str(arr[0])[:4]][tagged] += 1
    conf_agree = conf_tot = 0
    conf_miss = []
    for pref, cnt in prefix_canon.items():
        sup = sum(cnt.values())
        top, n = cnt.most_common(1)[0]
        if sup >= 20 and n / sup >= 0.70:
            conf_tot += 1
            if canon_for_code(pref + "0000"[:8 - len(pref)]) == top or canon_for_code(pref) == top:
                conf_agree += 1
            else:
                conf_miss.append((sup, pref, canon_for_code(pref), top))
    print(f"CONFIDENT-prefix agreement: {conf_agree}/{conf_tot} = {conf_agree/max(conf_tot,1):.0%}")
    if conf_miss:
        print("  confident prefixes the map still gets wrong (fixable overrides):")
        for sup, pref, m, tg in sorted(conf_miss, reverse=True)[:15]:
            print(f"    {sup:5d}  {pref}: {m or '(none)':22s} should be  {tg}")
    print("\nworst divisions (>=40 tagged):")
    for div in sorted(by_div, key=lambda d: by_div[d][0] / max(by_div[d][1], 1)):
        a, t = by_div[div]
        if t >= 40:
            print(f"  {div}  {a/t:.0%}  ({a}/{t})")
    print("\ntop 25 disagreements  (div: MAPPED  vs  tagged  xN):")
    for (div, m, tg), n in disagree.most_common(25):
        print(f"  {n:5d}  {div}: {m:22s} vs  {tg}")
    return 0


if __name__ == "__main__":
    import sys
    from pathlib import Path
    if "--validate" in sys.argv:
        db = sys.argv[-1] if sys.argv[-1].endswith(".db") else str(
            Path(__file__).resolve().parents[1] / "data" / "tender.db")
        raise SystemExit(_validate(db))
    # smoke
    for t in ["90919300", "45261000", "45262100", "79110000", "72212000", "85312000", "90923000", "50750000"]:
        print(t, "->", canon_for_code(t))
    print("facets(['90711100','71631420','63724000']) =", facets_for_cpvs(["90711100", "71631420", "63724000"]))

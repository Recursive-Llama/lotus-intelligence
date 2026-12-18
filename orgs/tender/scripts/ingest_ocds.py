#!/usr/bin/env python3
"""FTS OCDS ingest — additive, ocid-deduped (foundation for bid×date theses).

The thin t5 snapshot left FTS records with bids but NO date, and CF records with
dates but no bids — disjoint, so combination theses (e.g. "drew 1 bid AND was
awarded ~2y ago -> recompete due") couldn't fire. Find a Tender's live OCDS award
releases carry rich bids.statistics (~95%) and a populated release.date (the
award-notice publication date — award.date/value/contractPeriod are null in FTS),
so this co-locates date+bids+value on the SAME records going forward.

Safe by construction: default --dry-run reports coverage without writing; --commit
upserts additively, keyed on the existing UNIQUE(supplier_id, ocid) — it only fills
nulls on existing rows and inserts genuinely new ones. Never clobbers a value.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests
import buyer_identity as bi
import cpv_labels
from supplier_integrity import (
    CRN_MAX_PLAIN,
    ensure_schema as ensure_supplier_integrity_schema,
    norm_company_number,
    norm_postcode as norm_supplier_postcode,
    record_identifier,
)

DB = Path(__file__).resolve().parents[1] / "data" / "tender.db"
API = "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


# FRAMEWORK-CEILING vs DELIVERED-AWARD. The distinction (Bruce):
#  - A FRAMEWORK / DPS appointment puts the firm on a MULTI-supplier panel; the published £value is a
#    CEILING for ALL call-offs across ALL appointed suppliers — NOT money this firm won. Tag it
#    value_kind='framework_ceiling' so it stays OUT of the value band (else NEUPC's £2m framework reads
#    as MAND PLS's 'typical win' — MAND is a LOLER-inspection firm, not a £2m lift contractor).
#  - A CALL-OFF / DIRECT award is real delivered value, to ONE firm — keep it (value_kind='contract').
# PRIMARY signal = STRUCTURE: a framework names MANY suppliers on ONE procurement (NEUPC = 16 firms on
# its ocid; YPO apprenticeships = 255). A real contract (and a real call-off) has ONE winner -> count=1,
# so structure cleanly separates them with no keyword fragility. BACKSTOPS for frameworks whose multi-
# supplier shape we didn't fully ingest: a known purchasing-consortium BUYER, or a framework/DPS keyword.
_FRAMEWORK_MIN_SUPPLIERS = 3
# A 'win' above this isn't a single delivered contract for the SMEs we target — it's a framework CEILING
# (the £40-50m+ 'Framework'/'DPS' awards, £650m Translink, £10bn CCS all sit far above; a real single
# delivered job for our firms does not). Magnitude is the clean discriminator at low supplier count:
# Hurst Brook (£148k) stays delivered, a £42m DPS does not. The value-band's 50x-median guard backstops.
_FW_PLAUSIBLE_SINGLE_MAX = 10_000_000
_FRAMEWORK_RE = re.compile(r"\bframework\b|dynamic purchasing|\bdps\b", re.I)
# Purchasing CONSORTIA / central framework operators — they award frameworks, not single contracts.
_CONSORTIA_RE = re.compile(
    r"\b(neupc|fusion\s?21|en\s*procure|crown\s*commercial|\bccs\b|espo|ypo|nepo|\blhc\b|pagabo|scape|"
    r"procurement\s*hub|nhs\s*shared\s*business|government\s*commercial|cabinet\s*office|"
    r"purchasing\s*consort\w*)\b", re.I)


def is_framework_ceiling(title: str | None, desc: str | None = None, buyer: str | None = None,
                         ocid_supplier_count: int | None = None, value=None) -> bool:
    """True when a value is a framework/DPS CEILING (a place on a multi-supplier panel), not a delivered
    contract size. Signals, in order:
      - >=3 distinct suppliers on the procurement -> framework (structural, reliable).
      - a purchasing-consortium / framework-operator BUYER -> framework (they award frameworks).
      - an implausibly large value (> _FW_PLAUSIBLE_SINGLE_MAX) -> a ceiling, not one delivered job.
      - else a 1-2 supplier award WITH a plausible value is a DELIVERED contract / call-off (its money is
        real, to this firm) even if its description name-drops a parent framework — do NOT tag it (this is
        the Hurst Brook fix: a 1-of-1 £148k delivered play area must not read as 'not delivered').
      - count null/0 (ingest, before the cross-release count is known) or a £0 appointment -> fall back to
        the framework/DPS keyword on title+desc, the only signal available then."""
    n = ocid_supplier_count or 0
    if n >= _FRAMEWORK_MIN_SUPPLIERS:
        return True
    if _CONSORTIA_RE.search(buyer or ""):
        return True
    if value and value > _FW_PLAUSIBLE_SINGLE_MAX:
        return True
    if 1 <= n <= 2 and value and value > 0:
        return False
    return bool(_FRAMEWORK_RE.search(f"{title or ''} {desc or ''}"))


def name_norm(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\b(ltd|limited|plc|llp|the|uk|group|services|holdings)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _ensure_cols(conn) -> None:
    """Additive migration — add columns this ingest now fills if an older DB lacks them."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(supplier_awards)")}
    if "description" not in cols:
        conn.execute("ALTER TABLE supplier_awards ADD COLUMN description TEXT")
    if "value_kind" not in cols:   # 'contract' = a delivered size; 'framework_ceiling' = a ceiling, NOT a delivered size
        conn.execute("ALTER TABLE supplier_awards ADD COLUMN value_kind TEXT")
    if "requirements_json" not in cols:
        conn.execute("ALTER TABLE supplier_awards ADD COLUMN requirements_json TEXT")
    if "ocid_supplier_count" not in cols:   # distinct suppliers on this procurement: >=3 ⇒ FRAMEWORK (many winners)
        conn.execute("ALTER TABLE supplier_awards ADD COLUMN ocid_supplier_count INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sa_ocid ON supplier_awards(ocid)")
    bi.ensure_schema(conn)
    ensure_supplier_integrity_schema(conn)
    conn.commit()


def refresh_ocid_supplier_counts(conn) -> int:
    """Denormalise distinct-suppliers-per-ocid onto every award. A FRAMEWORK names MANY suppliers on
    one procurement (ocid); a real contract names ONE. This structural count is the primary, robust
    framework signal (a real call-off stays count=1, so it is never mistaken for a framework). O(n) via
    one GROUP BY + batched updates (indexed on ocid) — cheap enough for the daily cron + the backfill."""
    counts = conn.execute(
        "SELECT ocid, COUNT(DISTINCT supplier_id) FROM supplier_awards WHERE ocid IS NOT NULL GROUP BY ocid"
    ).fetchall()
    conn.executemany("UPDATE supplier_awards SET ocid_supplier_count=? WHERE ocid=?",
                     [(c, ocid) for ocid, c in counts])
    conn.commit()
    return len(counts)


def norm_crn(crn: str | None) -> str | None:
    """Compatibility wrapper around the shared company-number intake gate."""
    return norm_company_number(crn)


def _get(url: str, tries: int = 6) -> dict:
    """GET with 429 backoff — FTS rate-limits aggressive paging."""
    delay = 3.0
    for _ in range(tries):
        r = requests.get(url, headers={"User-Agent": UA}, timeout=45)
        if r.status_code == 429:
            time.sleep(delay)
            delay = min(delay * 2, 60)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("429 after retries (FTS rate limit)")


def extract_cpvs(tender: dict | None) -> list[str]:
    """CPV codes from an OCDS tender object: the main classification first (the primary CPV), then item +
    additional classifications, deduped, order preserved. AWARD releases carry the CPV on
    tender.classification; items[].classification is empty on ~all of them, so the old items-only read
    dropped it on ~97% of FTS awards (CF already read tender.classification — the diverged-paths bug).
    Shared by parse_release (ingest) and backfill_award_cpv (history re-fetch)."""
    t = tender or {}
    out: list[str] = []
    main = (t.get("classification") or {}).get("id")
    if main:
        out.append(str(main))
    for item in (t.get("items") or []):
        for c in ([item.get("classification")] if item.get("classification") else []) + \
                 (item.get("additionalClassifications") or []):
            cid = (c or {}).get("id")
            if cid:
                out.append(str(cid))
    return list(dict.fromkeys(out))


def parse_release(rel: dict) -> list[dict]:
    awards = rel.get("awards") or []
    if not awards:
        return []
    parties = rel.get("parties") or []
    buyer_observation = bi.extract_buyer(rel, "fts", "award")
    buyer = next((p.get("name") for p in parties if "buyer" in (p.get("roles") or [])),
                 (rel.get("buyer") or {}).get("name"))
    stats = (rel.get("bids") or {}).get("statistics") or []
    bidvals = [s.get("value") for s in stats
               if s.get("measure") == "bids" and isinstance(s.get("value"), (int, float))]
    bmin, bmax = (int(min(bidvals)), int(max(bidvals))) if bidvals else (None, None)
    cpvs = extract_cpvs(rel.get("tender"))
    cpv_label_map = cpv_labels.extract(rel.get("tender"))
    title = (rel.get("tender") or {}).get("title") or ""
    # the requirements text — what the contract actually asks for. For a recompete this
    # is "what was required last time" (the card's spec-drift + can-incumbent-still-deliver
    # reasoning anchors on it). Present on ~50% of award releases.
    desc = ((rel.get("tender") or {}).get("description") or "").strip() or None
    rel_date = rel.get("date")
    pmap = {p.get("id"): p for p in parties}
    # VALUE RECOVERY: FTS leaves award.value null but carries the figure in contracts[].value (89% of
    # award releases) or tender.value. Read those as fallbacks. Frameworks/DPS publish a CEILING here,
    # not a delivered size — flag it (value_kind) so value-posture treats it as 'unknown delivered size',
    # never 'beneath them' (a £50m framework must not make a £300k call-off look too small).
    contracts = rel.get("contracts") or []
    tender_val = ((rel.get("tender") or {}).get("value") or {}).get("amount")
    is_ceiling = is_framework_ceiling(title, desc, buyer)

    def _award_value(aw):
        v = (aw.get("value") or {}).get("amount")
        if v:
            return v, "contract"                                    # award states a real delivered figure
        awid = aw.get("id")
        for c in contracts:                                         # matching contract first, then any
            if c.get("awardID") == awid and (c.get("value") or {}).get("amount"):
                return c["value"]["amount"], ("framework_ceiling" if is_ceiling else "contract")
        for c in contracts:
            if (c.get("value") or {}).get("amount"):
                return c["value"]["amount"], ("framework_ceiling" if is_ceiling else "contract")
        if tender_val:
            return tender_val, ("framework_ceiling" if is_ceiling else "contract")
        return None, None

    rows = []
    for aw in awards:
        val, vkind = _award_value(aw)
        adate = aw.get("date") or rel_date
        for sup in (aw.get("suppliers") or []):
            nm = sup.get("name")
            if not nm:
                continue
            # OCDS hands us the company number for free in parties[].identifier
            # (scheme GB-COH) on ~17% of supplier slots — keep it (a 100%-correct
            # entity match) instead of re-deriving it later by a lossy name search.
            party = pmap.get(sup.get("id")) or {}
            ident = party.get("identifier") or {}
            ident_scheme = ident.get("scheme")
            ident_value = ident.get("id")
            crn = norm_crn(ident_value) if ident_scheme == "GB-COH" else None
            det = party.get("details") or {}
            cp = party.get("contactPoint") or {}
            addr = party.get("address") or {}
            rows.append({"ocid": rel.get("ocid"), "buyer": buyer, "supplier": nm,
                         "title": title, "value": val, "value_kind": vkind, "award_date": adate,
                         "bid_min": bmin, "bid_max": bmax, "cpvs": cpvs, "cpv_labels": cpv_label_map,
                         "description": desc,
                         "crn": crn, "scale": det.get("scale"),
                         "vcse": 1 if det.get("vcse") else 0, "email": cp.get("email"),
                         "buyer_observation": buyer_observation,
                         "identifier_scheme": ident_scheme,
                         "identifier_value": ident_value,
                         "identifier_postcode": addr.get("postalCode"),
                         "supplier_postcode": norm_supplier_postcode(addr.get("postalCode")),
                         "supplier_town": (addr.get("locality") or "").strip().lower() or None,
                         "crn_verified": False})
    return rows


def upsert(conn, rows: list[dict]) -> dict:
    bi.ensure_schema(conn)
    ensure_supplier_integrity_schema(conn)
    ins_sup = ins_aw = upd_aw = crn_set = identifiers_observed = 0
    buyer_ids: dict[tuple[str, str], int | None] = {}
    for r in rows:
        obs = r.get("buyer_observation")
        obs_key = ((obs or {}).get("source", r.get("source", "fts")), r["ocid"])
        if obs_key not in buyer_ids:
            if obs:
                buyer_ids[obs_key] = bi.record_observation(conn, obs)[0]
            else:
                buyer_ids[obs_key] = bi.buyer_id_for_name(conn, r.get("buyer") or "")
        buyer_id = buyer_ids[obs_key]
        nn = name_norm(r["supplier"])
        if not nn:
            continue
        row = conn.execute("SELECT id, crn FROM suppliers WHERE name_norm=? LIMIT 1", (nn,)).fetchone()
        verified_crn = r.get("crn") if r.get("crn_verified") else None
        if row:
            sid = row[0]
            if verified_crn and not row[1]:  # only a CH-verified candidate can become canonical
                conn.execute("UPDATE suppliers SET crn=?, anchor_rung='ocds_identifier' WHERE id=?",
                             (verified_crn, sid))
                crn_set += 1
            conn.execute(
                "UPDATE suppliers SET scale=COALESCE(scale,?), contact_email=COALESCE(contact_email,?), "
                "contact_provenance=COALESCE(contact_provenance,?), "
                "postcode=COALESCE(postcode,?), town=COALESCE(town,?), last_seen=? WHERE id=?",
                (r.get("scale"), r.get("email"),
                 "award_notice" if r.get("email") else None,
                 r.get("supplier_postcode") or norm_supplier_postcode(r.get("identifier_postcode")),
                 r.get("supplier_town"), _now(), sid))
        else:
            sid = conn.execute(
                "INSERT INTO suppliers (crn, legal_name, name_norm, anchor_rung, postcode, town, scale, vcse, scheme, "
                "contact_email, contact_provenance, first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (verified_crn, r["supplier"], nn,
                  "ocds_identifier" if verified_crn else "unresolved",
                 r.get("supplier_postcode") or norm_supplier_postcode(r.get("identifier_postcode")),
                 r.get("supplier_town"),
                 r.get("scale"), r.get("vcse"), r.get("identifier_scheme"),
                 r.get("email"),
                 "award_notice" if r.get("email") else None, _now(), _now())).lastrowid
            ins_sup += 1
            if verified_crn:
                crn_set += 1
        if r.get("identifier_scheme") and r.get("identifier_value"):
            record_identifier(
                conn,
                supplier_id=sid,
                scheme=r["identifier_scheme"],
                identifier=str(r["identifier_value"]),
                source=r.get("source", "fts"),
                source_ocid=r.get("ocid"),
                source_postcode=r.get("identifier_postcode"),
                status="verified" if verified_crn else "observed",
                verification_method="upstream_verified" if verified_crn else None,
            )
            identifiers_observed += 1
        cpv_labels.record(conn, r.get("cpv_labels"))
        ex = conn.execute("SELECT id FROM supplier_awards WHERE supplier_id=? AND ocid=?",
                          (sid, r["ocid"])).fetchone()
        if ex:
            conn.execute(
                "UPDATE supplier_awards SET award_date=COALESCE(award_date,?), "
                "value=COALESCE(value,?), value_kind=COALESCE(value_kind,?), "
                "bid_min=COALESCE(bid_min,?), bid_max=COALESCE(bid_max,?), "
                "contract_start=COALESCE(contract_start,?), contract_end=COALESCE(contract_end,?), "
                "description=COALESCE(description,?), buyer_id=COALESCE(buyer_id,?) "
                "WHERE id=?", (r.get("award_date"), r.get("value"), r.get("value_kind"),
                               r.get("bid_min"), r.get("bid_max"),
                               r.get("contract_start"), r.get("contract_end"),
                               r.get("description"), buyer_id, ex[0]))
            upd_aw += 1
        else:
            conn.execute(
                "INSERT INTO supplier_awards (supplier_id, ocid, source, buyer, title, value, value_kind, "
                "award_date, contract_start, contract_end, cpvs_json, bid_min, bid_max, description, buyer_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, r["ocid"], r.get("source", "fts"), r["buyer"], r["title"], r.get("value"), r.get("value_kind"),
                 r.get("award_date"), r.get("contract_start"), r.get("contract_end"),
                 json.dumps(r["cpvs"]), r.get("bid_min"), r.get("bid_max"), r.get("description"),
                 buyer_id))
            ins_aw += 1
    conn.commit()
    return {"suppliers_inserted": ins_sup, "awards_inserted": ins_aw,
            "awards_updated": upd_aw, "crn_set": crn_set,
            "identifiers_observed": identifiers_observed}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="dfrom", default=None, help="YYYY-MM-DD (default: 2 days ago)")
    ap.add_argument("--to", dest="dto", default=None, help="YYYY-MM-DD (default: today)")
    ap.add_argument("--max-pages", type=int, default=3)
    ap.add_argument("--commit", action="store_true", help="actually write (default: dry-run)")
    args = ap.parse_args()
    today = datetime.utcnow().date()
    dfrom = args.dfrom or str(today - timedelta(days=2))
    dto = args.dto or str(today)

    conn = sqlite3.connect(DB)
    _ensure_cols(conn)
    before = conn.execute(
        "SELECT COUNT(*), SUM(award_date IS NOT NULL AND award_date!=''), "
        "SUM(source='fts' AND award_date IS NOT NULL AND award_date!='' AND bid_min IS NOT NULL) "
        "FROM supplier_awards").fetchone()

    # stream page-by-page: parse + upsert per page so a mid-run rate-limit keeps
    # everything ingested so far (the earlier pull-all-then-write lost the whole run).
    url = (f"{API}?stages=award&updatedFrom={dfrom}T00:00:00"
           f"&updatedTo={dto}T00:00:00&limit=100")
    tot = {"suppliers_inserted": 0, "awards_inserted": 0, "awards_updated": 0,
           "crn_set": 0, "identifiers_observed": 0}
    pages = ocids = wbids = wdate = 0
    try:
        while url and pages < args.max_pages:
            d = _get(url)
            rows = [r for rel in (d.get("releases") or []) for r in parse_release(rel)]
            ids = {r["ocid"] for r in rows}
            ocids += len(ids)
            wbids += len({r["ocid"] for r in rows if r["bid_min"] is not None})
            wdate += len({r["ocid"] for r in rows if r["award_date"]})
            if args.commit and rows:
                res = upsert(conn, rows)            # commits inside (per page)
                for k in tot:
                    tot[k] += res[k]
            pages += 1
            url = (d.get("links") or {}).get("next")
            if pages % 10 == 0:
                print(f"  …{pages} pages, {ocids} ocids, awards+{tot['awards_inserted']} "
                      f"updated {tot['awards_updated']}", file=sys.stderr)
            time.sleep(1.5)
    except (RuntimeError, requests.RequestException) as exc:
        print(f"stopped early after {pages} pages: {str(exc)[:80]}", file=sys.stderr)

    after = conn.execute(
        "SELECT COUNT(*), SUM(award_date IS NOT NULL AND award_date!=''), "
        "SUM(source='fts' AND award_date IS NOT NULL AND award_date!='' AND bid_min IS NOT NULL) "
        "FROM supplier_awards").fetchone()
    print(json.dumps({
        "window": f"{dfrom}..{dto}", "pages": pages, "ocids_seen": ocids,
        "ocids_with_bids": wbids, "ocids_with_date": wdate,
        "committed": tot if args.commit else "(dry-run)",
        "with_date": f"{before[1]} -> {after[1]}",
        "fts_date_AND_bids": f"{before[2]} -> {after[2]}"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

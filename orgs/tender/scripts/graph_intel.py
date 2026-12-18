#!/usr/bin/env python3
"""Tender org — competitor / incumbent / trajectory intelligence from the awards
graph. No new data source: everything here is derived from `supplier_awards`
(buyer ↔ supplier edges with dates + contract_end) that we already hold.

This is the free differentiator substrate for the card's "who you're up against /
who holds it now / why this window exists" — and the read side of the entity
graph the learning layer will write back into (see
whats_2_come/tender-entity-graph-design.md).

Honesty note: our award history is shallow and ingest-biased (most rows dated in
the last ~year), so absolute year-on-year momentum is unreliable TODAY. The
trustworthy trajectory signal is the one we accrue from our own timestamped
observations going forward. Functions here surface what is sound now and flag
what isn't.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
import buyer_identity as bi
import cpv_canon as cpc

ORG_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ORG_ROOT / "data" / "tender.db"

LANE_EXACT_CURRENT_PROVIDER = "exact_current_provider"
LANE_EXACT_PRIOR_AWARD = "exact_prior_award"
LANE_SCOPE_SIMILAR_SAME_BUYER = "scope_similar_same_buyer"
LANE_SCOPE_SIMILAR_OTHER_BUYER = "scope_similar_other_buyer"
LANE_BROAD_SAME_BUYER = "broad_lane_same_buyer"
LANE_BROAD_OTHER_BUYER = "broad_lane_other_buyer"
LANE_GENERIC_CATEGORY = "generic_category"
LANE_RELATIONSHIP_BENCHMARK = "relationship_benchmark_same_buyer_cpv_family"
PROTECTED_RECALL_LANES = {
    LANE_EXACT_CURRENT_PROVIDER,
    LANE_EXACT_PRIOR_AWARD,
    LANE_SCOPE_SIMILAR_SAME_BUYER,
    LANE_SCOPE_SIMILAR_OTHER_BUYER,
}
SCOPE_SIMILARITY_THRESHOLD = 0.72
OTHER_BUYER_SCOPE_SIMILARITY_THRESHOLD = 0.86
PROTECTED_RECALL_LIMIT = 16

_SCOPE_STOP = set(
    """the of and for to a an in on at with from by or as is be this that these those
    service services provision provide supply supplies contract contracts award awards tender
    tenders notice lot lots framework call off panel agreement scheme programme works work
    project projects council borough county city district unitary nhs trust ltd limited plc
    llp uk gb new phase stage part annual quarter q1 q2 q3 q4 wc wb category cat ref id
    system dynamic purchasing dps procurement provider providers requirement requirements
    north south east west integrated care board support supports supporting cic community
    interest company has have had not no yes under over future value compliance selection
    criterion criteria route process current prior previous""".split()
)
_DISTINCTIVE_STOP = _SCOPE_STOP | {
    "cumbria",
    "london",
    "yorkshire",
    "midlands",
    "england",
    "scotland",
    "wales",
    "barnsley",
}

_log = logging.getLogger(__name__)


def _conn() -> sqlite3.Connection:
    return sqlite3.connect(DB_PATH)


def _today() -> date:
    return datetime.utcnow().date()


def buyer_competitor_field(conn, buyer: str, limit: int = 10) -> list[dict]:
    """Firms that win this buyer's work, by frequency — the competition a new
    bidder actually faces with this buyer."""
    condition, buyer_params = bi.buyer_condition(conn, "a", buyer)
    rows = conn.execute(
        "SELECT s.legal_name, s.crn, s.scale, COUNT(*) wins,"
        " MIN(a.award_date) first_win, MAX(a.award_date) last_win"
        " FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id"
        f" WHERE {condition} GROUP BY a.supplier_id ORDER BY wins DESC LIMIT ?",
        (*buyer_params, limit),
    ).fetchall()
    return [{"firm": r[0], "crn": r[1], "scale": r[2], "wins": r[3],
             "first_win": (r[4] or "")[:10], "last_win": (r[5] or "")[:10]} for r in rows]


def contracts_expiring(conn, buyer: str | None, within_months: int = 12,
                       lead_days: int = 60, limit: int = 2000) -> list[dict]:
    """Forced-window radar: contracts ending within the window + who holds them.
    A final/near end date is a recompete event — the strongest timing signal we
    have that does NOT depend on a notice existing yet. lead_days is the FRESHNESS
    floor: a contract ending in a few days is already re-procured/closed (the
    recompete runs months ahead of the end date), so it is not actionable — only
    surface windows with enough lead time to position before/around the notice."""
    horizon = (_today() + timedelta(days=within_months * 30)).isoformat()
    floor = (_today() + timedelta(days=lead_days)).isoformat()
    q = ("SELECT a.buyer, s.legal_name, s.crn, a.title, a.contract_end, a.value, a.cpvs_json, "
         "a.description, a.requirements_json"
         " FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id"
         " WHERE a.contract_end!='' AND a.contract_end>=? AND a.contract_end<=?")
    params: list = [floor, horizon]
    if buyer:
        condition, buyer_params = bi.buyer_condition(conn, "a", buyer)
        q += f" AND {condition}"
        params.extend(buyer_params)
    q += " ORDER BY a.contract_end LIMIT ?"
    params.append(limit)
    rows = conn.execute(q, params).fetchall()
    return [{"buyer": r[0], "incumbent": r[1], "incumbent_crn": r[2],
             "title": r[3], "contract_end": (r[4] or "")[:10], "value": r[5],
             "cpv": primary_cpv(r[6]),
             # Prior-contract evidence is a proxy, not proof that the new specification is unchanged.
             "description": r[7], "requirements_json": r[8],
             "requirements_source": "prior_award_proxy"} for r in rows]


def canon_for_cpv(conn, cpv: str) -> str:
    """CPV -> capability_canon via the deterministic cpv_canon map. Was a DB vote over the tagged 9%;
    now CPV is the base (100% coverage) and the static map is the single source, so an open tender
    resolves for free AND consistently with how the awards graph is canon'd. `conn` kept for
    call-site compatibility (no longer used)."""
    return cpc.canon_for_code(cpv or "")


OPEN_MIN_LEAD_DAYS = 10


def open_has_runway(win: dict, today: "date | None" = None) -> bool:
    """Whether an open tender still has enough time for outreach and bid preparation."""
    if not (win.get("is_open_tender") or win.get("ocid")):
        return True
    today = today or _today()
    try:
        deadline = date.fromisoformat(str(win.get("contract_end") or "")[:10])
    except ValueError:
        return False
    return (deadline - today).days >= OPEN_MIN_LEAD_DAYS


def open_opportunities(conn, limit: int = 50,
                       min_lead_days: int = OPEN_MIN_LEAD_DAYS) -> list[dict]:
    """NEW-contract radar: live open tenders seeking bids (no incumbent — an open competition).
    Notices remain stored after this point, but the actionable view requires bid runway."""
    floor = (_today() + timedelta(days=min_lead_days)).isoformat()
    # No value-band filter here: ~30% of notices publish NO value, and dropping them loses real opens.
    # Keep them; estimate value from the most-similar prior contract where we can (band downstream).
    has_links = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='open_prior_links'"
    ).fetchone()
    link_select = (
        ",l.status,l.prior_award_id,l.similarity,l.confidence,l.incumbent,"
        "l.incumbent_crn,l.prior_title,l.prior_description,l.prior_value,"
        "l.prior_award_date,l.prior_contract_end"
        if has_links
        else ",NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL"
    )
    link_join = " LEFT JOIN open_prior_links l ON l.open_ocid=o.ocid" if has_links else ""
    rows = conn.execute(
        "SELECT o.ocid, o.buyer, o.title, o.value, o.deadline, o.cpvs_json, o.description, "
        "o.selection_criteria_json, o.has_recurrence, o.notice_url, o.requirements_json,o.first_seen,"
        "o.notice_published_at "
        f"{link_select} FROM open_notices o{link_join} "
        "WHERE o.deadline>=? AND o.buyer IS NOT NULL ORDER BY o.deadline LIMIT ?",
        (floor, limit),
    ).fetchall()
    out = []
    for row in rows:
        (ocid, buyer, title, value, deadline, cpvs, desc, sel, recurs, nurl, reqj, first_seen,
         notice_published_at,
         link_status, prior_award_id, link_similarity, link_confidence, incumbent,
         incumbent_crn, prior_title, prior_desc, prior_value, prior_award_date,
         prior_contract_end) = row
        # No value estimate HERE — link_open per open is too costly for the selection hot path. The
        # value is borrowed from the similar prior at CARD-BUILD time (curate), where link_open already
        # runs. Here we just keep no-value opens (value=None, flagged) instead of dropping them.
        out.append({"buyer": buyer, "title": title, "value": value,
                    "value_known": value is not None, "value_estimated": False,
                    "contract_end": deadline, "cpv": primary_cpv(cpvs),
                    "cpvs_json": cpvs,   # the FULL CPV set (main + additionalClassifications), not just
                    #                      the primary — so multi-CPV coverage/matching can use all areas
                    "incumbent": incumbent, "incumbent_crn": incumbent_crn,
                    "incumbent_is_inferred": bool(incumbent),
                    "is_open_tender": True, "ocid": ocid,
                    "first_seen": first_seen, "notice_published_at": notice_published_at,
                    # the live requirements + the pass/fail bar + recurrence signal + apply link
                    "description": desc, "selection_criteria_json": sel,
                    "has_recurrence": recurs, "notice_url": nurl, "requirements_json": reqj,
                    "linked_prior": ({
                        "status": link_status,
                        "prior_award_id": prior_award_id,
                        "similarity": link_similarity,
                        "confidence": link_confidence,
                        "incumbent": incumbent,
                        "incumbent_crn": incumbent_crn,
                        "prior_title": prior_title,
                        "prior_description": prior_desc,
                        "prior_value": prior_value,
                        "prior_award_date": prior_award_date,
                        "prior_contract_end": prior_contract_end,
                    } if link_status == "linked" else None)})
    return out


# GOLDILOCKS timing — a window scores highest when it's neither too soon nor too far. Source-aware,
# date-anchored, TUNABLE. Recompete anchor = contract_end (the procurement runs months ahead, so we
# want runway to reach the firm before/around the notice); open anchor = the bid deadline (enough
# time to bid, not a panic). Days-until-anchor: 1.0 inside [ideal_lo,ideal_hi], linear to 0 at the
# usable bounds, 0 outside (too late = already procured; too far = speculative + wastes a cap=1 slot).
TIMING = {
    "recompete": {"usable_lo": 30, "ideal_lo": 60, "ideal_hi": 210, "usable_hi": 450},
    "open":      {"usable_lo": 10, "ideal_lo": 21, "ideal_hi": 75,  "usable_hi": 150},
}


def timing_factor(win: dict, today: "date | None" = None) -> dict:
    """Goldilocks timing score (0..1) + a date to put on the card. Deterministic, tunable (TIMING)."""
    today = today or _today()
    end = (win.get("contract_end") or "")
    src = "open" if (win.get("is_open_tender") or win.get("ocid")) else "recompete"
    # PUBLICATION recency (#10): honest "posted ~N days ago" from the buyer's notice date, not our
    # first_seen ingest stamp. Only opens carry it; absent → fall back to plain days-to-deadline.
    posted_days = None
    try:
        _pd = (today - date.fromisoformat(str(win.get("notice_published_at") or "")[:10])).days
        posted_days = _pd if _pd >= 0 else None
    except ValueError:
        pass
    try:
        days = (date.fromisoformat(str(end)[:10]) - today).days
    except ValueError:
        return {"score": 0.5, "label": "unknown", "days": None, "date": None, "source": src,
                "posted_days": posted_days, "card_text": None, "reason": "no usable date"}
    b = TIMING[src]
    if days < b["usable_lo"] or days > b["usable_hi"]:
        score = 0.0
    elif b["ideal_lo"] <= days <= b["ideal_hi"]:
        score = 1.0
    elif days < b["ideal_lo"]:
        score = (days - b["usable_lo"]) / (b["ideal_lo"] - b["usable_lo"])
    else:
        score = (b["usable_hi"] - days) / (b["usable_hi"] - b["ideal_hi"])
    label = ("ideal" if score >= 0.9 else "workable" if score >= 0.4
             else "tight" if days < b["ideal_lo"] else "far")
    anchor = "bid deadline" if src == "open" else "contract ends"
    deadline_s = str(end)[:10]
    if src == "open":
        card_text = (f"timing: posted ~{posted_days} days ago; ~{days} days to the {deadline_s} deadline"
                     if posted_days is not None
                     else f"timing: ~{days} days to the {deadline_s} deadline")
    else:
        card_text = f"timing: contract ends {deadline_s} (~{days}d out)"
    return {"score": round(max(0.0, min(1.0, score)), 2), "label": label, "days": days,
            "date": deadline_s, "source": src, "posted_days": posted_days, "card_text": card_text,
            "reason": f"{anchor} {deadline_s} (~{days}d out)"}


def firm_trajectory(conn, supplier_id: int) -> dict:
    """Per-firm award counts by year + recurrence with each buyer. Momentum is
    reported WITH the shallow-history caveat — treat as 'recent activity', not a
    validated growth rate, until our own observation history deepens."""
    by_year: dict[str, int] = {}
    for yr, n in conn.execute(
        "SELECT substr(award_date,1,4), COUNT(*) FROM supplier_awards"
        " WHERE supplier_id=? AND award_date!='' GROUP BY 1 ORDER BY 1", (supplier_id,)):
        by_year[yr] = n
    buyers = conn.execute(
        "SELECT buyer, COUNT(*) c, MIN(award_date), MAX(award_date) FROM supplier_awards"
        " WHERE supplier_id=? GROUP BY buyer ORDER BY c DESC LIMIT 8", (supplier_id,)).fetchall()
    years = sorted(by_year)
    direction = "flat"
    if len(years) >= 2:
        direction = "rising" if by_year[years[-1]] > by_year[years[0]] else (
            "falling" if by_year[years[-1]] < by_year[years[0]] else "flat")
    return {
        "awards_by_year": by_year,
        "direction_recent": direction,
        "caveat": "history shallow/ingest-biased; interpret as recent activity not growth rate",
        "top_buyer_relationships": [
            {"buyer": b, "wins": c, "since": (mn or "")[:10], "latest": (mx or "")[:10]}
            for b, c, mn, mx in buyers],
    }


def firm_buyer_relationship(conn, supplier_id: int, buyer: str) -> dict:
    """Depth of one firm↔buyer relationship — the 'incumbent has held this for N
    years across M awards' signal."""
    condition, buyer_params = bi.buyer_condition(conn, "supplier_awards", buyer)
    row = conn.execute(
        "SELECT COUNT(*), MIN(award_date), MAX(award_date), SUM(value) FROM supplier_awards"
        f" WHERE supplier_id=? AND {condition}", (supplier_id, *buyer_params)).fetchone()
    return {"wins": row[0], "since": (row[1] or "")[:10], "latest": (row[2] or "")[:10],
            "total_value": row[3]}


def primary_cpv(cpvs_json: str) -> str:
    try:
        arr = json.loads(cpvs_json or "[]")
        return str(arr[0]) if arr else ""
    except Exception:
        return ""


def all_cpvs(cpvs_json: str) -> list[str]:
    """Every CPV code on a record (not just the primary). Used for field/rarity so a firm counts as
    capable of a facet it delivered as a SECONDARY cpv, not only its primary one."""
    try:
        return [str(x) for x in (json.loads(cpvs_json or "[]") or [])]
    except (ValueError, TypeError):
        return []


def cpv_class(cpv: str) -> str:
    """The CPV class used for matching. Four digits is deliberately finer than canon."""
    cls = (cpv or "").strip()[:4]
    return cls if len(cls) == 4 and cls.isdigit() else ""


# ============================================================ CPV HIERARCHY
# A CPV code is a TREE read at every depth at once (79997000 = 79 ⊃ 799 ⊃ 7999 ⊃ ...): the deeper,
# the more specific, but coarser levels are real aggregations, not noise. We use the WHOLE range,
# DYNAMICALLY — pick the deepest level that still has a real field — as the shared spine for
# matching, capability rarity, category concentration and the buyer metrics (consistent CPV usage).
CPV_DEPTHS = (8, 6, 5, 4, 3, 2)   # deepest -> coarsest
CPV_MIN_FIELD = 1                  # adaptive depth = the DEEPEST level that has ANY capable firm.
# A sparse deep field IS the specialists (e.g. allograft 85146200 has 2 firms) — the earlier floor of
# 6 forced a roll-up into coarse levels (8514 "all medical" = 2186 firms), pulling in unrelated firms
# (an ambulance service matched a tissue-supply tender). Widen via the CANON lane, never coarse CPV.


def cpv_field_index(conn) -> dict:
    """One pass over the awards graph -> {cpv_prefix: set(supplier_ids)} at EVERY depth. The spine
    for adaptive-depth matching, rarity and concentration — build once, look up many. Uses ALL of an
    award's CPVs so a firm counts on a facet it delivered as a secondary cpv, not only its primary."""
    idx: dict[str, set] = {}
    for cpvs, sid in conn.execute(
            "SELECT cpvs_json, supplier_id FROM supplier_awards WHERE supplier_id IS NOT NULL"):
        for c in all_cpvs(cpvs):
            if not (c and c.isdigit()):
                continue
            for d in CPV_DEPTHS:
                if len(c) >= d:
                    idx.setdefault(c[:d], set()).add(sid)
    return idx


def cpv_adaptive_depth(cpv: str, index: dict, min_field: int = CPV_MIN_FIELD) -> dict:
    """Pick the DEEPEST CPV level that still has >= min_field capable firms (precise where the data
    allows, rolls up where sparse). Returns {chosen:{prefix,depth,firms}, curve:{depth:{prefix,firms}}}
    — the firm-count curve across depths IS the rarity signal."""
    curve = {}
    for d in CPV_DEPTHS:
        p = cpv[:d] if (cpv and len(cpv) >= d and cpv[:d].isdigit()) else ""
        if p:
            curve[d] = {"prefix": p, "firms": len(index.get(p, ()))}
    chosen = None
    for d in CPV_DEPTHS:                          # deepest first
        c = curve.get(d)
        if c and c["firms"] >= min_field:
            chosen = {**c, "depth": d}
            break
    if not chosen and curve:                      # nothing meets the floor -> coarsest available
        d = min(curve)
        chosen = {**curve[d], "depth": d}
    return {"chosen": chosen, "curve": curve}


_CAPACITY_CALIB = None


def capacity_calibration(conn, min_firms: int = 5) -> dict:
    """PEER-DELIVERY ceilings — the thin-award fallback. For firms we know well (CH size band on file),
    what contract size does each (band x CPV-prefix at every depth) actually deliver UP TO? Per cell we
    take the 75th-pct of the member firms' BIGGEST single award (their delivered ceiling — a high-end
    measure, since the question is 'can they deliver up to', not 'what's typical'). Looked up at the
    deepest prefix with >= min_firms peers, rolling up to band-only (the adaptive-depth idea, reusing
    CPV_DEPTHS). A rough prior off the firms we have — used ONLY to lift a degenerate one-award band."""
    import statistics as _st
    firm_overall: dict[str, dict] = {}     # band -> {sid: overall biggest award}
    cell: dict[tuple, dict] = {}           # (band, cpv-prefix) -> {sid: biggest award in that prefix}
    for cpvs, sid, val, band in conn.execute(
            "SELECT a.cpvs_json, a.supplier_id, a.value, s.ch_size_band FROM supplier_awards a "
            "JOIN suppliers s ON s.id=a.supplier_id WHERE a.value>0 AND a.supplier_id IS NOT NULL "
            "AND s.ch_size_band IS NOT NULL AND s.ch_size_band != 'dormant'"):
        firm_overall.setdefault(band, {})
        firm_overall[band][sid] = max(firm_overall[band].get(sid, 0), val)
        c = primary_cpv(cpvs)
        if c and c.isdigit():
            for d in CPV_DEPTHS:
                if len(c) >= d:
                    k = (band, c[:d])
                    cell.setdefault(k, {})
                    cell[k][sid] = max(cell[k].get(sid, 0), val)

    def _p75(vals: list) -> int:
        vals = sorted(vals)
        return round(_st.quantiles(vals, n=4)[2]) if len(vals) >= 2 else round(vals[0])

    return {
        "band": {b: _p75(list(d.values())) for b, d in firm_overall.items() if d},
        "cell": {k: _p75(list(d.values())) for k, d in cell.items() if len(d) >= min_firms},
        "firms": {k: len(d) for k, d in cell.items()},
        "min_firms": min_firms,
    }


def get_capacity_calibration(conn) -> dict:
    """Build the calibration once per process (it's a full graph scan), then reuse."""
    global _CAPACITY_CALIB
    if _CAPACITY_CALIB is None:
        _CAPACITY_CALIB = capacity_calibration(conn)
    return _CAPACITY_CALIB


def peer_ceiling(band: str, cpv: str, calib: dict | None) -> dict | None:
    """Thin-award fallback: what same-band peers deliver up to for THIS work. Deepest (band, cpv-prefix)
    cell with enough peers, rolling up to band-only. {ceiling, basis} or None when we can't say."""
    if not band or not calib:
        return None
    c = (cpv or "").strip()
    if c.isdigit():
        for d in CPV_DEPTHS:                       # deepest -> coarsest
            if len(c) >= d:
                v = calib.get("cell", {}).get((band, c[:d]))
                if v:
                    return {"ceiling": v, "basis": f"{band} firms in cpv{d} ({calib['firms'].get((band, c[:d]))} peers)"}
    v = calib.get("band", {}).get(band)
    return {"ceiling": v, "basis": f"{band} firms (all sectors)"} if v else None


def capability_rarity(conn, cpv: str, supplier_id: int | None = None, index: dict | None = None,
                      min_field: int = CPV_MIN_FIELD, with_dates: bool = True) -> dict:
    """How RARE is the capability to deliver THIS work, from the awards graph? At the adaptive depth
    (deepest with a real field): how many distinct firms have won it, is the target one of them, and
    over what dates. Feeds winnability AND the card's 'few firms have delivered this' line — the exact
    count + dates go in the FACTS appendix (the prose says 'few'; honesty: 'few in OUR graph').
    Enrichment on an already-found (opportunity x firm) pair — NOT a search axis."""
    idx = index if index is not None else cpv_field_index(conn)
    chosen = (cpv_adaptive_depth(cpv, idx, min_field).get("chosen")) or {}
    prefix, firms, depth = chosen.get("prefix"), chosen.get("firms") or 0, chosen.get("depth")
    target_qualifies = bool(supplier_id and prefix and supplier_id in idx.get(prefix, set()))
    label = ("rare" if 0 < firms <= 6 else "uncommon" if firms <= 20 else "common") if firms else "unknown"
    out = {"cpv": cpv, "depth": depth, "prefix": prefix, "distinct_firms_in_graph": firms,
           "rarity": label, "target_among_them": target_qualifies}
    if with_dates and 0 < firms <= 20 and prefix:   # only worth the dates query when it's actually scarce
        row = conn.execute(
            "SELECT MIN(award_date), MAX(award_date) FROM supplier_awards "
            "WHERE cpvs_json LIKE ? AND award_date!=''", (f'["{prefix}%',)).fetchone()
        out["seen_between"] = [(row[0] or "")[:10], (row[1] or "")[:10]] if row and row[0] else None
    return out


def notice_url(source: str | None, ocid: str | None) -> str | None:
    """Best-effort public notice click-through from the normalized award row.

    FTS exposes searchable public result pages by OCID. Contracts Finder stores direct
    /Notice/<guid> URLs in raw releases, but this DB only keeps OCID, so use a search
    page rather than inventing a false notice URL.
    """
    if not ocid:
        return None
    src = (source or "").lower()
    if src == "fts" or str(ocid).startswith("ocds-h6vhtk-"):
        return f"https://www.find-tender.service.gov.uk/Search/Results?ocid={ocid}"
    if src == "cf" or str(ocid).startswith("ocds-b5fd17-"):
        return f"https://www.contractsfinder.service.gov.uk/Search/Results?searchTerm={ocid}"
    return None


def buyer_category_cadence(conn, buyer: str, cpv: str) -> dict:
    """How often this buyer awards in this category → predict the next window.
    Returns interval stats + a hedged next-window estimate from the last award."""
    condition, buyer_params = bi.buyer_condition(conn, "supplier_awards", buyer)
    dates = [d[0][:10] for d in conn.execute(
        f"SELECT award_date FROM supplier_awards WHERE {condition} AND award_date!=''"
        " AND cpvs_json LIKE ? ORDER BY award_date", (*buyer_params, f'%"{cpv}"%')).fetchall()]
    if len(dates) < 2:
        return {"awards_seen": len(dates), "cadence_known": False}
    from datetime import date
    ds = [date.fromisoformat(d) for d in dates]
    gaps = [(ds[i] - ds[i - 1]).days for i in range(1, len(ds)) if (ds[i] - ds[i - 1]).days > 30]
    if not gaps:
        return {"awards_seen": len(dates), "cadence_known": False,
                "note": "awards clustered (call-offs/lots), no recompete rhythm"}
    avg = sum(gaps) // len(gaps)
    from datetime import timedelta
    nxt = ds[-1] + timedelta(days=avg)
    return {"awards_seen": len(dates), "cadence_known": True,
            "avg_interval_days": avg, "last_award": dates[-1],
            "predicted_next_window": nxt.isoformat(),
            "hedge": "interval from shallow history; estimate not a guarantee"}


def capable_firms_for(conn, cpv: str, buyer: str | None = None, limit: int = 12) -> list[dict]:
    """The matching / likely-field engine: firms that have WON this CPV anywhere
    are demonstrably capable of it. Ranked by wins; flags whether they already
    work with this buyer (warm) vs would be expanding in (cross-sell)."""
    condition, buyer_params = bi.buyer_condition(conn, "a", buyer or "")
    rows = conn.execute(
        "SELECT s.id, s.legal_name, s.crn, s.town, s.scale, COUNT(*) wins,"
        f" SUM(CASE WHEN {condition} THEN 1 ELSE 0 END) wins_here"
        " FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id"
        " WHERE a.cpvs_json LIKE ? GROUP BY a.supplier_id ORDER BY wins DESC LIMIT ?",
        (*buyer_params, f'%"{cpv}"%', limit)).fetchall()
    return [{"firm": r[1], "crn": r[2], "town": r[3], "scale": r[4],
             "cpv_wins_total": r[5], "wins_with_this_buyer": r[6],
             "relationship": "incumbent/warm" if r[6] else "expansion_target"}
            for r in rows]


def award_canon(conn, buyer: str, title: str) -> str:
    """Canonical capability category of a specific award (clean, from the
    consolidated tag map — replaces coarse CPV for matching)."""
    condition, buyer_params = bi.buyer_condition(conn, "supplier_awards", buyer)
    row = conn.execute(
        f"SELECT capability_canon FROM supplier_awards WHERE {condition} AND title=?"
        " AND capability_canon IS NOT NULL LIMIT 1", (*buyer_params, title)).fetchone()
    return row[0] if row else ""


def firm_canon_capabilities(conn, supplier_id: int) -> list[str]:
    """Clean capability categories a firm has actually won in."""
    return [r[0] for r in conn.execute(
        "SELECT capability_canon, COUNT(*) c FROM supplier_awards"
        " WHERE supplier_id=? AND capability_canon IS NOT NULL"
        " GROUP BY 1 ORDER BY c DESC", (supplier_id,))]


def _singular(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 4 and token.endswith("s"):
        return token[:-1]
    return token


def recall_tokens(*values: object) -> frozenset[str]:
    text = " ".join(str(value or "") for value in values)
    text = re.sub(r"[^a-z0-9 ]", " ", text.casefold())
    return frozenset(
        _singular(token)
        for token in text.split()
        if len(token) > 2 and not token.isdigit() and token not in _SCOPE_STOP
    )


def _json_text(raw: object) -> str:
    if not raw:
        return ""
    if isinstance(raw, (dict, list)):
        value = raw
    else:
        try:
            value = json.loads(str(raw))
        except (TypeError, ValueError):
            return str(raw)

    out: list[str] = []

    def walk(item):
        if isinstance(item, dict):
            for child in item.values():
                walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)
        elif isinstance(item, str):
            out.append(item)

    walk(value)
    return " ".join(out)


def _target_text(win: dict) -> str:
    req = _json_text(win.get("requirements_json"))
    return " ".join(
        str(value or "")
        for value in (
            win.get("title"),
            win.get("description"),
            req,
        )
    )


def _distinctive_target_tokens(win: dict) -> frozenset[str]:
    title_tokens = recall_tokens(win.get("title"))
    body_tokens = recall_tokens(_target_text(win))
    distinctive = {
        token
        for token in (title_tokens or body_tokens)
        if token not in _DISTINCTIVE_STOP and len(token) > 3
    }
    return frozenset(distinctive)


def recall_similarity(win: dict, award: dict) -> dict:
    target_title_tokens = recall_tokens(win.get("title"))
    target_tokens = recall_tokens(_target_text(win))
    award_title_tokens = recall_tokens(award.get("title"))
    award_tokens = recall_tokens(
        award.get("title"),
        award.get("description"),
        _json_text(award.get("requirements_json")),
    )
    matched = target_tokens & award_tokens
    title_matched = target_title_tokens & award_title_tokens
    distinctive = _distinctive_target_tokens(win)
    distinctive_matched = matched & distinctive
    award_containment = len(matched) / max(1, len(award_tokens))
    title_containment = len(title_matched) / max(1, len(target_title_tokens))
    score = round(max(award_containment, title_containment), 3)
    exact_title = False
    if target_title_tokens and award_title_tokens:
        small_delta = abs(len(target_title_tokens) - len(award_title_tokens)) <= 2
        exact_title = (
            target_title_tokens == award_title_tokens
            or (
                small_delta
                and title_containment >= 0.92
                and len(title_matched) / max(1, len(award_title_tokens)) >= 0.92
            )
        )
    return {
        "score": score,
        "threshold": SCOPE_SIMILARITY_THRESHOLD,
        "matched_tokens": sorted(matched),
        "matched_title_tokens": sorted(title_matched),
        "matched_distinctive_tokens": sorted(distinctive_matched),
        "target_title_tokens": sorted(target_title_tokens),
        "award_title_tokens": sorted(award_title_tokens),
        "exact_title": exact_title,
        "method": "token_containment_v1",
    }


def classify_award_recall_lane(win: dict, award: dict, *, same_buyer: bool) -> tuple[str, dict]:
    evidence = recall_similarity(win, award)
    if same_buyer and evidence["exact_title"]:
        return LANE_EXACT_PRIOR_AWARD, evidence
    threshold = (
        SCOPE_SIMILARITY_THRESHOLD
        if same_buyer
        else OTHER_BUYER_SCOPE_SIMILARITY_THRESHOLD
    )
    if (
        evidence["score"] >= threshold
        and evidence["matched_distinctive_tokens"]
    ):
        evidence["threshold"] = threshold
        return (
            LANE_SCOPE_SIMILAR_SAME_BUYER
            if same_buyer
            else LANE_SCOPE_SIMILAR_OTHER_BUYER
        ), evidence
    evidence["threshold"] = threshold
    return (
        LANE_BROAD_SAME_BUYER if same_buyer else LANE_BROAD_OTHER_BUYER
    ), evidence


def _candidate_from_award_row(row, lane: str, evidence: dict) -> dict:
    (
        award_id,
        supplier_id,
        firm,
        crn,
        town,
        scale,
        buyer,
        title,
        value,
        award_date,
        contract_end,
        cpvs_json,
        canon,
        description,
        requirements_json,
    ) = row
    return {
        "id": supplier_id,
        "firm": firm,
        "crn": crn,
        "town": town,
        "scale": scale,
        "lane": lane,
        "match_basis": lane,
        "wins_with_this_buyer": 1 if lane in (
            LANE_EXACT_CURRENT_PROVIDER,
            LANE_EXACT_PRIOR_AWARD,
            LANE_SCOPE_SIMILAR_SAME_BUYER,
            LANE_BROAD_SAME_BUYER,
        ) else 0,
        "canon_wins_total": 1,
        "cpv_wins_total": 1 if primary_cpv(cpvs_json) else 0,
        "relationship": "incumbent/warm" if lane in (
            LANE_EXACT_CURRENT_PROVIDER,
            LANE_EXACT_PRIOR_AWARD,
            LANE_SCOPE_SIMILAR_SAME_BUYER,
            LANE_BROAD_SAME_BUYER,
        ) else "expansion_target",
        "lane_evidence": {
            **evidence,
            "source": "supplier_awards",
            "award_id": award_id,
            "award_buyer": buyer,
            "award_title": title,
            "award_value": value,
            "award_date": (award_date or "")[:10],
            "contract_end": (contract_end or "")[:10],
            "award_cpv": primary_cpv(cpvs_json),
            "award_canon": canon,
            "award_description_excerpt": (description or "")[:240],
            "has_award_requirements": bool(requirements_json),
        },
    }


def _merge_candidate_by_lane(existing: dict | None, candidate: dict) -> dict:
    if existing is None:
        return candidate
    priority = {
        LANE_EXACT_CURRENT_PROVIDER: 6,
        LANE_EXACT_PRIOR_AWARD: 5,
        LANE_SCOPE_SIMILAR_SAME_BUYER: 4,
        LANE_SCOPE_SIMILAR_OTHER_BUYER: 3,
        LANE_BROAD_SAME_BUYER: 2,
        LANE_BROAD_OTHER_BUYER: 1,
        LANE_GENERIC_CATEGORY: 0,
    }
    current = priority.get(existing.get("lane"), 0)
    incoming = priority.get(candidate.get("lane"), 0)
    if incoming > current:
        candidate["alternate_lanes"] = list(dict.fromkeys(
            [candidate.get("lane"), existing.get("lane")]
            + (existing.get("alternate_lanes") or [])
        ))
        return candidate
    existing["alternate_lanes"] = list(dict.fromkeys(
        [existing.get("lane"), candidate.get("lane")]
        + (existing.get("alternate_lanes") or [])
    ))
    return existing


def protected_recall_candidates(
    conn,
    win: dict,
    *,
    canon: str | None = None,
    limit: int = PROTECTED_RECALL_LIMIT,
) -> list[dict]:
    """Exact/scope-similar recall lanes that must be admitted before volume caps."""
    buyer = win.get("buyer") or ""
    merged: dict[int, dict] = {}

    def add(candidate: dict) -> None:
        sid = candidate.get("id")
        if not sid:
            return
        merged[sid] = _merge_candidate_by_lane(merged.get(sid), candidate)

    linked = win.get("linked_prior") or {}
    if linked.get("prior_award_id"):
        row = conn.execute(
            "SELECT a.id,a.supplier_id,s.legal_name,s.crn,s.town,s.scale,a.buyer,"
            "a.title,a.value,a.award_date,a.contract_end,a.cpvs_json,"
            "a.capability_canon,a.description,a.requirements_json "
            "FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id "
            "WHERE a.id=?",
            (linked.get("prior_award_id"),),
        ).fetchone()
        if row:
            evidence = recall_similarity(
                win,
                {
                    "title": row[7],
                    "description": row[13],
                    "requirements_json": row[14],
                },
            )
            evidence.update({
                "source": "open_prior_links",
                "link_similarity": linked.get("similarity"),
                "link_confidence": linked.get("confidence"),
            })
            add(_candidate_from_award_row(row, LANE_EXACT_CURRENT_PROVIDER, evidence))

    condition, buyer_params = bi.buyer_condition(conn, "a", buyer)
    rows = conn.execute(
        "SELECT a.id,a.supplier_id,s.legal_name,s.crn,s.town,s.scale,a.buyer,"
        "a.title,a.value,a.award_date,a.contract_end,a.cpvs_json,"
        "a.capability_canon,a.description,a.requirements_json "
        "FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id "
        f"WHERE {condition} AND a.title!='' "
        "ORDER BY a.award_date DESC LIMIT 400",
        (*buyer_params,),
    ).fetchall()
    for row in rows:
        lane, evidence = classify_award_recall_lane(
            win,
            {
                "title": row[7],
                "description": row[13],
                "requirements_json": row[14],
            },
            same_buyer=True,
        )
        if lane in PROTECTED_RECALL_LANES:
            add(_candidate_from_award_row(row, lane, evidence))

    distinctive = list(_distinctive_target_tokens(win))[:4]
    if distinctive:
        where = " OR ".join(
            "(a.title LIKE ? OR a.description LIKE ? OR a.requirements_json LIKE ?)"
            for _ in distinctive
        )
        params: list[object] = []
        for token in distinctive:
            like = f"%{token}%"
            params.extend([like, like, like])
        other_rows = conn.execute(
            "SELECT a.id,a.supplier_id,s.legal_name,s.crn,s.town,s.scale,a.buyer,"
            "a.title,a.value,a.award_date,a.contract_end,a.cpvs_json,"
            "a.capability_canon,a.description,a.requirements_json "
            "FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id "
            f"WHERE ({where}) AND a.title!='' "
            "ORDER BY a.award_date DESC LIMIT 500",
            tuple(params),
        ).fetchall()
        for row in other_rows:
            same = (row[6] or "").casefold() == buyer.casefold()
            lane, evidence = classify_award_recall_lane(
                win,
                {
                    "title": row[7],
                    "description": row[13],
                    "requirements_json": row[14],
                },
                same_buyer=same,
            )
            if lane in PROTECTED_RECALL_LANES:
                add(_candidate_from_award_row(row, lane, evidence))

    protected = list(merged.values())
    protected.sort(
        key=lambda item: (
            {
                LANE_EXACT_CURRENT_PROVIDER: 0,
                LANE_EXACT_PRIOR_AWARD: 1,
                LANE_SCOPE_SIMILAR_SAME_BUYER: 2,
                LANE_SCOPE_SIMILAR_OTHER_BUYER: 3,
            }.get(item.get("lane"), 9),
            -((item.get("lane_evidence") or {}).get("score") or 0),
            (item.get("firm") or "").casefold(),
        )
    )
    if len(protected) > limit:
        _log.warning(
            "protected recall lane ceiling hit for %s: %s candidates, returning %s",
            win.get("ocid") or win.get("title"),
            len(protected),
            limit,
        )
    return protected[:limit]


def capable_firms_by_canon(conn, canon: str, buyer: str | None = None,
                           limit: int = 12) -> list[dict]:
    """Firms demonstrably capable of THIS category (won it somewhere) — the clean
    matching/likely-field engine. Flags warm (already wins with this buyer) vs
    expansion-target (capable elsewhere, would be expanding in)."""
    if not canon:
        return []
    condition, buyer_params = bi.buyer_condition(conn, "a", buyer or "")
    rows = conn.execute(
        "SELECT s.id, s.legal_name, s.crn, s.town, s.scale, COUNT(*) wins,"
        f" SUM(CASE WHEN {condition} THEN 1 ELSE 0 END) wins_here"
        " FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id"
        " WHERE a.capability_canon=? GROUP BY a.supplier_id ORDER BY wins DESC LIMIT ?",
        (*buyer_params, canon, limit)).fetchall()
    return [{"id": r[0], "firm": r[1], "crn": r[2], "town": r[3], "scale": r[4],
             "canon_wins_total": r[5], "wins_with_this_buyer": r[6],
             "lane": LANE_BROAD_SAME_BUYER if r[6] else LANE_GENERIC_CATEGORY,
             "lane_evidence": {"source": "canon_volume", "canon": canon, "wins": r[5],
                               "wins_with_this_buyer": r[6]},
             "relationship": "incumbent/warm" if r[6] else "expansion_target"}
            for r in rows]


def capable_firms_by_cpv(conn, cpv: str, buyer: str | None = None, limit: int = 12,
                         index: dict | None = None) -> list[dict]:
    """Firms capable of THIS contract, matched on the CPV. With the field `index`, match at the DEEPEST
    CPV level that still has a real field (ADAPTIVE depth — precise where the data allows, rolls up where
    sparse, never empties the group); without it, the fixed 4-digit class. 'Capable' = has won work whose
    CPV shares that prefix. The matching keystone; the coarse-canon version mislabels services."""
    prefix = ((cpv_adaptive_depth(cpv, index).get("chosen") or {}).get("prefix") if index is not None
              else None) or cpv_class(cpv)
    if not prefix:
        return []
    condition, buyer_params = bi.buyer_condition(conn, "a", buyer or "")
    rows = conn.execute(
        "SELECT s.id, s.legal_name, s.crn, s.town, s.scale, COUNT(DISTINCT a.id) wins,"
        f" SUM(CASE WHEN {condition} THEN 1 ELSE 0 END) wins_here"
        " FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id"
        " WHERE a.cpvs_json LIKE ? GROUP BY a.supplier_id ORDER BY wins DESC LIMIT ?",
        (*buyer_params, f'%"{prefix}%', limit)).fetchall()
    return [{"id": r[0], "firm": r[1], "crn": r[2], "town": r[3], "scale": r[4],
             "cpv_wins_total": r[5], "canon_wins_total": r[5], "wins_with_this_buyer": r[6],
             "match_basis": f"cpv_d{len(prefix)}",
             "lane": LANE_BROAD_SAME_BUYER if r[6] else LANE_BROAD_OTHER_BUYER,
             "lane_evidence": {"source": "cpv_volume", "cpv_prefix": prefix, "wins": r[5],
                               "wins_with_this_buyer": r[6]},
             "relationship": "incumbent/warm" if r[6] else "expansion_target"}
            for r in rows]


def relationship_lane_firms(
    conn,
    cpv: str,
    buyer: str | None = None,
    *,
    value: float | int | None = None,
    limit: int = 4,
    index: dict | None = None,
    exclude_exact_cpv: bool = True,
) -> list[dict]:
    """Same-buyer benchmark firms in the CPV family, additive to capable firms.

    SQL shape: buyer-normalised supplier_awards joined to suppliers, filtered by
    adaptive CPV-family prefix and excluding exact CPV matches when the notice CPV
    is known. Ranking is CPV-depth x relationship recency x value similarity.
    """

    if not buyer or not cpv:
        return []
    chosen = (cpv_adaptive_depth(cpv, index).get("chosen") or {}) if index is not None else {}
    prefix = chosen.get("prefix") or cpv_class(cpv)
    depth = int(chosen.get("depth") or len(prefix or ""))
    if not prefix:
        return []
    condition, buyer_params = bi.buyer_condition(conn, "a", buyer)
    exact_like = (
        f'%"{str(cpv).strip()}%"'
        if exclude_exact_cpv and str(cpv or "").strip()
        else ""
    )
    try:
        rows = conn.execute(
            "SELECT s.id,s.legal_name,s.crn,s.town,s.scale,"
            "a.id,a.title,a.value,a.award_date,a.cpvs_json,a.capability_canon "
            "FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id "
            f"WHERE {condition} AND a.supplier_id IS NOT NULL "
            "AND a.cpvs_json LIKE ? "
            "AND (?='' OR a.cpvs_json NOT LIKE ?) "
            "ORDER BY a.award_date DESC LIMIT 300",
            (*buyer_params, f'%"{prefix}%', exact_like, exact_like),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    best_by_sid: dict[int, dict] = {}
    exact_cpv = str(cpv or "").strip()
    for row in rows:
        if exclude_exact_cpv and exact_cpv and exact_cpv in set(all_cpvs(row[9])):
            continue
        score, components = _relationship_lane_weight(
            prefix,
            depth,
            row[7],
            row[8],
            value,
        )
        current = best_by_sid.get(row[0])
        if current and current["relationship_benchmark_score"] >= score:
            continue
        best_by_sid[row[0]] = {
            "id": row[0],
            "firm": row[1],
            "crn": row[2],
            "town": row[3],
            "scale": row[4],
            "canon_wins_total": 0,
            "cpv_wins_total": 0,
            "wins_with_this_buyer": 1,
            "match_basis": f"relationship_cpv_family_d{len(prefix)}",
            "lane": LANE_RELATIONSHIP_BENCHMARK,
            "relationship": "warm_adjacent",
            "relationship_benchmark": True,
            "relationship_benchmark_score": score,
            "lane_evidence": {
                "source": "relationship_lane",
                "award_id": row[5],
                "award_title": row[6],
                "award_value": row[7],
                "award_date": (row[8] or "")[:10],
                "cpv_prefix": prefix,
                "cpv_depth": depth,
                "weighting": components,
                "standing_hint": "contender",
                "rule": "same buyer + CPV-family prior winner; similar benchmark, not exact capability proof",
            },
        }
    return sorted(
        best_by_sid.values(),
        key=lambda item: (
            item.get("relationship_benchmark_score") or 0,
            str(item.get("firm") or ""),
        ),
        reverse=True,
    )[: max(0, limit)]


def relationship_lane_firms_for_cpvs(
    conn,
    cpvs: list[str],
    buyer: str | None = None,
    *,
    value: float | int | None = None,
    limit: int = 4,
    index: dict | None = None,
) -> list[dict]:
    """Same-buyer benchmark candidates across every opportunity CPV.

    This is Stage-A recall context, not direct capability proof. The primary CPV
    direct field is handled elsewhere; this helper preserves the best
    same-buyer CPV-family signal across primary and additional CPVs.
    """

    merged: dict[int, dict] = {}
    clean_cpvs = [str(item).strip() for item in cpvs or [] if str(item or "").strip()]
    for role_index, cpv in enumerate(dict.fromkeys(clean_cpvs)):
        role = "primary" if role_index == 0 else "additional"
        for candidate in relationship_lane_firms(
            conn,
            cpv,
            buyer,
            value=value,
            limit=limit,
            index=index,
            exclude_exact_cpv=False,
        ):
            sid = candidate.get("id")
            if sid is None:
                continue
            candidate = dict(candidate)
            lane_evidence = dict(candidate.get("lane_evidence") or {})
            lane_evidence.update({
                "opportunity_cpv": cpv,
                "opportunity_cpv_role": role,
            })
            if lane_evidence.get("cpv_depth") and lane_evidence["cpv_depth"] <= 4:
                lane_evidence["proof_boundary"] = (
                    "buyer benchmark context only until supplier evidence proves the current requirement"
                )
            candidate["lane_evidence"] = lane_evidence
            current = merged.get(sid)
            if current and (
                current.get("relationship_benchmark_score") or 0
            ) >= (candidate.get("relationship_benchmark_score") or 0):
                continue
            merged[sid] = candidate
    return sorted(
        merged.values(),
        key=lambda item: (
            item.get("relationship_benchmark_score") or 0,
            str(item.get("firm") or ""),
        ),
        reverse=True,
    )[: max(0, limit)]


def _relationship_lane_weight(
    prefix: str,
    depth: int,
    award_value: float | int | None,
    award_date: str | None,
    target_value: float | int | None,
) -> tuple[float, dict]:
    cpv_depth = round(max(0.25, min(1.0, (depth or len(prefix or "")) / 8)), 3)
    recency = _recency_weight(award_date)
    value_similarity = _value_similarity_weight(award_value, target_value)
    score = round(cpv_depth * recency * value_similarity, 3)
    return score, {
        "cpv_depth": cpv_depth,
        "recency": recency,
        "value_similarity": value_similarity,
        "formula": "cpv_depth * recency * value_similarity",
    }


def _recency_weight(value: str | None) -> float:
    try:
        age_days = (_today() - date.fromisoformat(str(value or "")[:10])).days
    except ValueError:
        return 0.45
    if age_days <= 730:
        return 1.0
    if age_days <= 1825:
        return 0.7
    return 0.45


def _value_similarity_weight(award_value: float | int | None, target_value: float | int | None) -> float:
    try:
        award = float(award_value or 0)
        target = float(target_value or 0)
    except (TypeError, ValueError):
        return 0.7
    if award <= 0 or target <= 0:
        return 0.7
    ratio = min(award, target) / max(award, target)
    return round(max(0.25, min(1.0, ratio)), 3)


def capable_firms(conn, cpv: str, canon: str, buyer: str | None = None, limit: int = 12,
                  index: dict | None = None, opportunity_value: float | int | None = None) -> list[dict]:
    """The one matching entry point: CPV-class ∪ canon. Pass the field `index` for ADAPTIVE-depth CPV
    matching (precise where data allows); without it, the fixed 4-digit class.

    CPV-class gives precision. Canon keeps the net wide enough to catch miscoded
    opportunities whose official CPV would not have hit the firm's normal alerts. The
    downstream firm-capability gate is the semantic prune. `limit` is per side of the
    union, so hidden canon-only candidates cannot be truncated by a full CPV bucket.
    """
    merged: dict[int, dict] = {}
    for f in capable_firms_by_cpv(conn, cpv, buyer, limit, index=index) if cpv else []:
        f["hidden_by_cpv"] = False
        merged[f.get("id") or hash((f.get("firm"), f.get("crn")))] = f
    if canon and canon != "other":
        for f in capable_firms_by_canon(conn, canon, buyer, limit):
            key = f.get("id") or hash((f.get("firm"), f.get("crn")))
            if key in merged:
                merged[key]["match_basis"] = "cpv_class+canon"
                continue
            f["match_basis"] = "canon_only"
            f["hidden_by_cpv"] = bool(cpv_class(cpv))
            merged[key] = f
    for f in relationship_lane_firms(
        conn,
        cpv,
        buyer,
        value=opportunity_value,
        limit=max(1, min(4, limit // 3 or 1)),
        index=index,
    ):
        key = f.get("id") or hash((f.get("firm"), f.get("crn")))
        if key in merged:
            merged[key]["relationship_benchmark"] = True
            merged[key]["relationship_benchmark_score"] = f.get("relationship_benchmark_score")
            merged[key].setdefault("benchmark_lane_evidence", f.get("lane_evidence") or {})
            continue
        f["hidden_by_cpv"] = True
        merged[key] = f
    return sorted(merged.values(), key=lambda f: (
        f.get("wins_with_this_buyer") or 0,
        f.get("relationship_benchmark_score") or 0,
        f.get("canon_wins_total") or f.get("cpv_wins_total") or 0,
        0 if f.get("hidden_by_cpv") else 1,
    ), reverse=True)


def bid_history(conn, buyer: str, cpv: str) -> dict:
    """Winnability signal: typical bid count for this buyer+category."""
    condition, buyer_params = bi.buyer_condition(conn, "supplier_awards", buyer)
    rows = [r[0] for r in conn.execute(
        f"SELECT bid_min FROM supplier_awards WHERE {condition} AND cpvs_json LIKE ?"
        " AND bid_min IS NOT NULL", (*buyer_params, f'%"{cpv}"%')).fetchall()]
    if not rows:
        return {"bid_data": False}
    return {"bid_data": True, "samples": len(rows), "typical_min_bids": min(rows),
            "avg_min_bids": round(sum(rows) / len(rows), 1),
            "single_bid_seen": any(b <= 1 for b in rows)}


def firm_facts(conn, supplier_id: int) -> dict:
    """Deterministic strength-bearing FACTS for a firm, from its win-shape — the
    substrate for RELATIVE strength (we store facts, not 'strong'). Free, compounds."""
    import statistics as _st
    row = conn.execute(
        "SELECT legal_name, crn, town, scale, awards_count, capability_json"
        " FROM suppliers WHERE id=?", (supplier_id,)).fetchone()
    if not row:
        return {}
    name, crn, town, scale, ac, capjson = row
    aw = conn.execute(
        "SELECT capability_canon, value, award_date, buyer, bid_min, title, value_kind, ocid_supplier_count"
        " FROM supplier_awards WHERE supplier_id=?", (supplier_id,)).fetchall()
    cats: dict[str, int] = {}
    vals, dates, buyers, bidmins = [], [], set(), []
    framework_memberships: list[dict] = []   # APPOINTED/eligible (1 of N), NOT delivered — kept separate
    for canon, val, d, buyer, bmin, title, vkind, scount in aw:
        is_fw = vkind == "framework_ceiling"
        if is_fw:
            # being ON a framework is eligibility (1 of N appointed), NOT proof of delivered scope or a
            # delivered value. Record it separately so the card says 'eligible, 1 of N' not 'delivered £X'.
            framework_memberships.append({"canon": canon, "buyer": buyer, "title": title,
                                          "suppliers_on_framework": scount})
            continue                          # excluded from BOTH the value band and the delivered tally
        if canon:
            cats[canon] = cats.get(canon, 0) + 1
        if val and val > 0:
            vals.append(val)
        # collect PER DELIVERED AWARD (was after the loop -> only ever captured the last award, so
        # distinct_buyers/last_win/bid-stats were computed from one row). Framework appointments are
        # already skipped above (continue), so these reflect delivered work only.
        if d:
            dates.append(d[:10])
        if buyer:
            buyers.add(buyer)
        if bmin is not None:
            bidmins.append(bmin)
    # OUTLIER backstop: drop a delivered value >50x the firm's median (an extreme framework ceiling the
    # structural/keyword detection missed) so it can't distort the band; it still counts as a win.
    if vals:
        _med = _st.median(vals)
        vals = [v for v in vals if v <= _med * 50] or vals
    accreditations = []
    if capjson:
        try:
            accreditations = (json.loads(capjson) or {}).get("accreditations") or []
        except Exception:
            pass
    return {
        "firm": name, "crn": crn, "town": town, "scale": scale,
        "total_wins": ac or len(aw), "distinct_buyers": len(buyers),
        "categories": dict(sorted(cats.items(), key=lambda x: -x[1])),
        "value_band": ({"low": round(min(vals)), "median": round(_st.median(vals)),
                        "high": round(max(vals))} if vals else None),
        "last_win": (max(dates) if dates else None),
        "wins_in_low_contest": sum(1 for b in bidmins if b <= 2),  # how often they win uncontested
        "wins_with_bid_data": len(bidmins),
        "accreditations": accreditations,  # from cached profile if enriched
        "framework_memberships": framework_memberships,  # eligible/appointed (1 of N), separate from delivered
    }


def relative_strength(conn, supplier_id: int, field_ids: list[int]) -> dict:
    """Compare a firm to the SPECIFIC field on each dimension. Strength is always
    relative: 'broader than the field', 'wins bigger than these rivals'. Never an
    absolute label."""
    me = firm_facts(conn, supplier_id)
    peers = [firm_facts(conn, fid) for fid in field_ids if fid and fid != supplier_id]
    if not me:
        return {}

    def _peer_med(key, sub=None):
        xs = []
        for p in peers:
            v = p.get(key)
            if sub and isinstance(v, dict):
                v = v.get(sub)
            if isinstance(v, (int, float)):
                xs.append(v)
        import statistics as _st
        return _st.median(xs) if xs else None

    edges = []
    # breadth
    pm = _peer_med("distinct_buyers")
    if pm is not None and me.get("distinct_buyers", 0) > pm:
        edges.append(f"broader reach ({me['distinct_buyers']} buyers vs field median {pm:g})")
    # value reach
    mh = (me.get("value_band") or {}).get("high")
    ph = _peer_med("value_band", "high")
    if mh and ph and mh > ph:
        edges.append(f"wins larger contracts (up to £{mh:,} vs field ~£{ph:,.0f})")
    # accreditation breadth — now grounded: the field is enriched before this runs,
    # so peers carry their real accreditations (B1).
    import statistics as _st
    ma = len(me.get("accreditations") or [])
    peer_acc = [len(p.get("accreditations") or []) for p in peers]
    enriched_peers = [c for c in peer_acc if c >= 0]  # all peers have a (possibly 0) count
    if ma and enriched_peers:
        fewer = sum(1 for c in peer_acc if c < ma)
        med = _st.median(peer_acc)
        if ma > med:
            edges.append(f"more accredited than the field ({ma} vs field median "
                         f"{med:g}; {fewer} of {len(peers)} rivals list fewer)")
        else:
            edges.append(f"{ma} accreditations on record (field median {med:g})")
    elif ma:
        edges.append(f"{ma} accreditations on record")
    return {"firm_facts": me, "edges_vs_field": edges,
            "field_size": len(peers),
            "note": "relative to THIS field only; deterministic from win-shape (+ accreditations where enriched)"}


def buyer_reward_profile(conn, buyer: str, canon: str = "") -> dict:
    """What this buyer actually REWARDS (from its award history) — so an advantage is
    only counted if the buyer tends to pick for it. 'You have ISO they don't' is
    hollow unless this buyer picks accredited firms. Deterministic from the graph;
    accreditation-tendency needs winners enriched (compounds over time). Pair with
    S9 priorities (what they SAY) and tender weights (the truth-vs-talk read)."""
    import statistics as _st
    condition, params = bi.buyer_condition(conn, "a", buyer)
    q = ("SELECT a.value, a.bid_min, s.scale, s.town, s.capability_json, s.ch_size_band, a.value_kind"
         f" FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id WHERE {condition}")
    if canon:
        q += " AND a.capability_canon=?"
        params.append(canon)
    rows = conn.execute(q, params).fetchall()
    if not rows:
        return {"winners_seen": 0}
    # value_level = the buyer's typical DELIVERED contract size, so exclude framework CEILINGS (a £48m
    # framework spans many suppliers/years and must not read as 'this buyer's typical award is £48m').
    # Unlike the supplier side this isn't 'someone else's money' — the buyer IS funding the whole
    # framework — but it's still not a single-contract size, so keep it OUT of the band and surface it
    # SEPARATELY as runs_frameworks (don't lose that the buyer procures via frameworks).
    vals = [r[0] for r in rows if r[0] and r[0] > 0 and r[6] != "framework_ceiling"]
    frameworks_run = sum(1 for r in rows if r[6] == "framework_ceiling")
    bids = [r[1] for r in rows if r[1] is not None]
    enriched = [json.loads(r[4]) for r in rows if r[4]]
    acc_counts = [len((e or {}).get("accreditations") or []) for e in enriched]
    # size per winner: CH band authoritative (sme = micro/small), OCDS flag fallback.
    sized = []  # (is_sme, basis)
    for r in rows:
        if r[5]:
            sized.append((r[5] in ("micro", "small"), "ch_band"))
        elif r[2]:
            sized.append((r[2] == "sme", "ocds_flag"))
    n_sme = sum(1 for s, _ in sized if s)
    n_ch = sum(1 for _, b in sized if b == "ch_band")
    profile = {
        "winners_seen": len(rows),
        "runs_frameworks": frameworks_run,   # how often this buyer procures via frameworks (kept as signal)
        "value_level": ({"median": round(_st.median(vals)), "low": round(min(vals)),
                         "high": round(max(vals))} if vals else None),
        "tends_uncontested": (sum(1 for b in bids if b <= 2) / len(bids)) if bids else None,
        "scale_mix": {"sme": n_sme, "other": len(sized) - n_sme} if sized else None,
        "scale_basis": {"ch_banded": n_ch, "total": len(sized)} if sized else None,
        "winners_enriched": len(enriched),
        "accreditation_tendency": (
            "rewards_accredited" if acc_counts and _st.median(acc_counts) >= 3
            else "low_accreditation" if acc_counts and _st.median(acc_counts) <= 1
            else "unknown"),
        "caveat": "thin until buyer history + winner enrichment deepen; what they "
                  "REWARD (history) may differ from what they SAY (priorities)",
    }
    return profile


def matches_reward_profile(client_facts: dict, reward: dict) -> list[str]:
    """Does the client look like what this buyer tends to pick? Turns the reward
    profile into concrete, grounded advantage/exposure lines (not surface 'has ISO')."""
    out = []
    if not reward or not reward.get("winners_seen"):
        return out
    vb = client_facts.get("value_band") or {}
    rv = reward.get("value_level") or {}
    if vb.get("high") and rv.get("median"):
        if vb["high"] >= rv["median"]:
            out.append(f"client wins up to £{vb['high']:,}, in line with this buyer's "
                       f"~£{rv['median']:,} median award")
        else:
            out.append(f"client's top win £{vb['high']:,} is below this buyer's "
                       f"~£{rv['median']:,} median — capacity question")
    at = reward.get("accreditation_tendency")
    nacc = len(client_facts.get("accreditations") or [])
    if at == "rewards_accredited" and nacc >= 3:
        out.append(f"this buyer tends to pick well-accredited firms and client has {nacc} — aligned")
    elif at == "low_accreditation" and nacc >= 3:
        out.append("client is highly accredited but this buyer's winners tend NOT to be "
                   "— accreditation may not be the lever here; check price")
    return out


# ===================================================================== A2-A5
# Attribute layer: neutral, comparable, provenance-tagged facts about firms and
# buyers (the substrate the combination/activation stage reasons over). Deterministic
# from the graph + the persisted CH size band; "unknown" is first-class. Website,
# CH-financial and reputation attributes are merged in at PACK build (where the network
# calls live) — this module is the pure-graph slice.

_CONF_ORDER = {"none": 0, "low": 1, "medium": 2, "high": 3}


def _attr(value, source: str, confidence: str = "high") -> dict:
    """One attribute: the fact, where it came from, how much to trust it. value None +
    confidence 'none' is a first-class UNKNOWN, not an error."""
    if value in (None, {}, [], ""):
        return {"value": None, "source": source, "confidence": "none"}
    return {"value": value, "source": source, "confidence": confidence}


def _min_conf(*attrs) -> str:
    levels = [_CONF_ORDER.get((a or {}).get("confidence", "none"), 0) for a in attrs]
    lo = min(levels) if levels else 0
    return next(k for k, v in _CONF_ORDER.items() if v == lo)


# councils encode their area in their name; nothing else has coordinates (no buyer
# geography exists), so region is BEST-EFFORT and partial by design.
_COUNCIL_HINT = re.compile(r"\b(council|combined authority)\b", re.I)
_COUNCIL_SUFFIX = re.compile(
    r"\b(county|borough|district|city|metropolitan|royal|combined|authority|"
    r"council|unitary|of|the|and)\b", re.I)


def buyer_region(name: str) -> str | None:
    """Best-effort area from a buyer name (councils/CAs only); None when not encoded."""
    if not name or not _COUNCIL_HINT.search(name):
        return None
    cleaned = _COUNCIL_SUFFIX.sub(" ", name)
    cleaned = re.sub(r"[^A-Za-z\s]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned.title() or None


def buyer_type(name: str) -> str:
    """Coarse buyer category from the name — for buyer-TYPE relevance ('they've done council
    work before') which is softer than exact-buyer history but still a real signal."""
    n = (name or "").lower()
    if any(t in n for t in ("council", "borough", "county", "combined authority", "unitary")):
        return "council"
    if any(t in n for t in ("nhs", "health board", "integrated care", "foundation trust", "ccg")):
        return "nhs"
    if any(t in n for t in ("housing", "homes england", "housing association")):
        return "housing"
    if any(t in n for t in ("university", "college", "school", "academy", "education")):
        return "education"
    if any(t in n for t in ("police", "fire", "constabulary", "rescue")):
        return "police-fire"
    if any(t in n for t in ("ministry", "department", "agency", "hmrc", "dwp", "cabinet office",
                            "secretary of state", "crown")):
        return "central-gov"
    return "other"


def firm_has_buyer_type(conn, supplier_id: int, btype: str) -> bool:
    """Has this firm ever won from a buyer of this TYPE? (relevant-sector experience)"""
    if not supplier_id or not btype:
        return False
    for (b,) in conn.execute("SELECT DISTINCT buyer FROM supplier_awards WHERE supplier_id=?", (supplier_id,)):
        if buyer_type(b) == btype:
            return True
    return False


def firm_geographic_reach(conn, supplier_id: int) -> dict:
    """Firm footprint from its buyer set. n_distinct_buyers is the hard fact; region
    spread is partial (only parseable buyers). reach_label is interpretation at low
    confidence when regions are sparse."""
    buyers = [r[0] for r in conn.execute(
        "SELECT DISTINCT buyer FROM supplier_awards WHERE supplier_id=? AND buyer!=''",
        (supplier_id,)).fetchall()]
    regions = sorted({r for r in (buyer_region(b) for b in buyers) if r})
    town = (conn.execute("SELECT town FROM suppliers WHERE id=?", (supplier_id,)).fetchone() or [None])[0]
    n, nr = len(buyers), len(regions)
    if n <= 1:
        label = "single_buyer"
    elif nr >= 3 or n >= 8:
        label = "wide"
    else:
        label = "regional"
    return {"home_town": town, "n_distinct_buyers": n, "known_regions": regions,
            "reach_label": label, "confidence": "medium" if nr else "low"}


def buyer_concentration(conn, buyer: str, cpv: str = "", index: dict | None = None,
                        min_awards: int = 3) -> dict:
    """Supplier concentration for a buyer, on TWO reads (Bruce) — both deterministic from counts:
      - OVERALL: how many distinct suppliers it uses + how BROAD it is (distinct CPV classes). A
        buyer spread across many categories is broad; a few = focused. (Raw supplier count isn't
        winnability — big buyers use many — it's context.)
      - THIS CATEGORY (at the adaptive CPV depth): how few suppliers it funnels THIS kind of work
        through, read RELATIVE to the field. Few = hard to break in (the winnability signal); many
        = open. The powerful card contrast: 'broad buyer, but narrow in exactly your category'.
    Replaces the (impossible) historical churn rate with what counts can honestly say."""
    idx = index if index is not None else cpv_field_index(conn)
    # OVERALL + BREADTH (buyer-wide, one pass)
    rows = conn.execute("SELECT supplier_id, cpvs_json FROM supplier_awards WHERE buyer=?", (buyer,)).fetchall()
    o_sup = len({r[0] for r in rows if r[0] is not None})
    cats = {cpv_class(primary_cpv(r[1])) for r in rows}
    cats.discard("")
    n_cats = len(cats)
    breadth = "broad" if n_cats >= 15 else "focused" if n_cats <= 4 else "moderate"
    out = {"overall_suppliers": o_sup, "overall_awards": len(rows),
           "n_categories": n_cats, "breadth": breadth}
    # THIS CATEGORY (adaptive depth)
    chosen = (cpv_adaptive_depth(cpv, idx).get("chosen")) or {}
    prefix, field_firms = chosen.get("prefix"), (chosen.get("firms") or 0)
    cat_sids = [r[0] for r in conn.execute(
        "SELECT supplier_id FROM supplier_awards WHERE buyer=? AND cpvs_json LIKE ? "
        "AND supplier_id IS NOT NULL", (buyer, f'["{prefix}%')).fetchall()] if prefix else []
    n_awards, n_sup = len(cat_sids), len(set(cat_sids))
    broad_clause = f"works with {o_sup} suppliers across {n_cats} categories ({breadth})"
    if not prefix or n_awards < min_awards:
        out.update({"concentration": "unknown", "n_suppliers": n_sup, "n_awards": n_awards,
                    "field_firms": field_firms, "depth": chosen.get("depth"),
                    "plain": f"this buyer {broad_clause}"})
        return out
    share = (n_sup / field_firms) if field_firms else None
    if n_sup == 1:
        label = "single_supplier"                       # everything from one firm = hardest to enter
    elif n_sup <= 3 and field_firms >= 8:
        label = "concentrated"                           # selective among a real field
    elif n_sup >= 6 or (share is not None and share >= 0.5):
        label = "open"
    else:
        label = "moderate"
    cat_clause = (f"for THIS kind of work it uses {n_sup} supplier(s) across {n_awards} awards"
                  + (f" of ~{field_firms} active in the category" if field_firms else "")
                  + (" — a tight, hard-to-enter set" if label in ("single_supplier", "concentrated")
                     else " — an open field it spreads widely" if label == "open" else ""))
    out.update({"concentration": label, "n_suppliers": n_sup, "n_awards": n_awards,
                "field_firms": field_firms, "share_of_field": round(share, 2) if share is not None else None,
                "depth": chosen.get("depth"), "prefix": prefix,
                "plain": f"this buyer {broad_clause}; {cat_clause}"})
    return out


def buyer_selection_pattern(conn, buyer: str) -> dict:
    """How this buyer SELECTS, from its award history (not what it says): does it pick
    locally-embedded few-buyer firms or national players, specialists or generalists.
    Deterministic; reused across every card for this buyer. (Supplier turnover is handled
    separately by incumbent-share + buyer_concentration — no fuzzy churn rate.)"""
    import statistics as _st
    from collections import defaultdict
    wids = [r[0] for r in conn.execute(
        "SELECT DISTINCT supplier_id FROM supplier_awards WHERE buyer=?", (buyer,)).fetchall()]
    if not wids:
        return {"winners_seen": 0}
    breadth, canon_spread = [], []
    for sid in wids:
        breadth.append(conn.execute(
            "SELECT COUNT(DISTINCT buyer) FROM supplier_awards WHERE supplier_id=?", (sid,)).fetchone()[0])
        canon_spread.append(conn.execute(
            "SELECT COUNT(DISTINCT capability_canon) FROM supplier_awards WHERE supplier_id=?"
            " AND capability_canon IS NOT NULL", (sid,)).fetchone()[0])
    mb, mc = _st.median(breadth), _st.median(canon_spread)
    # NOTE: historical supplier-CHURN is deliberately NOT computed here. UK OCDS carries no link from
    # a contract to its recompete (verified: 0 relatedProcesses, no stable contract id), so any churn
    # RATE would require fuzzy inference. The honest 'hard-to-displace' signal lives elsewhere, from
    # explicit counts: incumbent SHARE (predict_winner) + supplier CONCENTRATION (buyer_concentration).
    return {
        "winners_seen": len(wids), "own_region": buyer_region(buyer),
        "winner_breadth_median": mb,
        "embeddedness_pref": "local_embedded" if mb <= 2 else "national_players" if mb >= 8 else "mixed",
        "winner_canon_breadth_median": mc,
        "specialist_pref": "specialists" if mc <= 2 else "generalists" if mc >= 5 else "mixed",
    }


def firm_client_base(conn, supplier_id: int) -> dict:
    """CLIENT concentration (distinct from LOCATION) — the single-buyer signal, done right.
    'concentrated' is only meaningful with ENOUGH data: below ~3 wins it's data-sparse /
    entity-fragmentation noise (a thin record of a big firm), not a real narrow client base.
    The buyer-RELATIVE read (is the contract's buyer in this set?) is computed at card time."""
    rows = conn.execute(
        "SELECT buyer, COUNT(*) FROM supplier_awards WHERE supplier_id=? AND buyer!='' "
        "GROUP BY buyer ORDER BY 2 DESC", (supplier_id,)).fetchall()
    n, total = len(rows), sum(r[1] for r in rows)
    sufficient = total >= 3
    if not sufficient:
        concentration = "insufficient_data"   # don't trust thin records (fragmentation guard)
    elif n <= 2:
        concentration = "concentrated"          # genuinely narrow client base
    elif n >= 5:
        concentration = "diversified"
    else:
        concentration = "moderate"
    return {"distinct_buyers": n, "total_wins": total, "data_sufficient": sufficient,
            "concentration": concentration, "top_buyer": rows[0][0] if rows else None,
            "buyers": [r[0] for r in rows][:6]}


def firm_win_trajectory(conn, supplier_id: int) -> dict:
    """TIME, deterministically (#3): are their wins getting bigger / more frequent? Turns a
    one-off big win into a 'recent step-up' story. Honest about our shallow, ingest-biased
    history — flags low confidence when the wins are clustered in a short span. No invention."""
    import statistics as _st
    from datetime import date as _date
    rows = conn.execute(
        "SELECT award_date, value FROM supplier_awards WHERE supplier_id=? AND award_date!='' "
        "AND value IS NOT NULL AND value>0 ORDER BY award_date", (supplier_id,)).fetchall()
    dated = [((d or "")[:10], v) for d, v in rows]
    if len(dated) < 3:
        return {"trend_known": False, "reason": "too few dated wins"}
    try:
        span_days = (_date.fromisoformat(dated[-1][0]) - _date.fromisoformat(dated[0][0])).days
    except Exception:
        span_days = 0
    mid = len(dated) // 2
    e_med, l_med = _st.median([v for _, v in dated[:mid]]), _st.median([v for _, v in dated[mid:]])
    size_trend = ("growing" if l_med >= e_med * 1.5 else "shrinking" if l_med <= e_med * 0.67 else "stable")
    biggest = max(dated, key=lambda x: x[1])
    recent_step_up = bool(dated.index(biggest) >= len(dated) * 0.6 and biggest[1] >= e_med * 2)
    return {"trend_known": True, "size_trend": size_trend, "recent_step_up": recent_step_up,
            "biggest_win": {"value": round(biggest[1]), "date": biggest[0]},
            "earlier_median": round(e_med), "recent_median": round(l_med),
            "n_wins": len(dated), "span_days": span_days,
            # our award history is shallow/ingest-biased — only trust a trend over a real span
            "confidence": "medium" if span_days >= 180 else "low"}


def firm_attributes(conn, supplier_id: int) -> dict:
    """The firm's neutral attribute profile, provenance-tagged. Pure graph + persisted
    CH band; role-agnostic (target or competitor is perspective)."""
    ff = firm_facts(conn, supplier_id)
    if not ff:
        return {}
    geo = firm_geographic_reach(conn, supplier_id)
    ocds_scale, band, band_conf = (conn.execute(
        "SELECT scale, ch_size_band, ch_size_confidence FROM suppliers WHERE id=?",
        (supplier_id,)).fetchone() or (None, None, None))
    if band:
        scale = _attr({"band": band}, "companies_house", band_conf or "medium")
    elif ocds_scale:
        scale = _attr({"band": ocds_scale}, "ocds_flag", "low")  # fallback until CH-banded
    else:
        scale = _attr(None, "unknown")
    cb = firm_client_base(conn, supplier_id)
    traj = firm_win_trajectory(conn, supplier_id)
    attrs = {
        "scale": scale,
        "category_proof": _attr(ff.get("categories"), "awards_graph"),
        "public_sector_activity": _attr(
            {"total_wins": ff.get("total_wins"), "distinct_buyers": ff.get("distinct_buyers"),
             "last_win": ff.get("last_win")}, "awards_graph"),
        "value_posture": _attr(ff.get("value_band"), "awards_graph"),
        # CLIENT base (concentration / sole buyer) — distinct from LOCATION below
        "client_base": _attr(cb, "awards_graph", "medium" if cb.get("data_sufficient") else "low"),
        # TIME — win-size/frequency trend (recent step-up vs one-off outlier)
        "trajectory": _attr(traj if traj.get("trend_known") else None, "awards_graph",
                            traj.get("confidence", "low")),
        # LOCATION only — no longer infers 'local' from buyer count (that was the misread)
        "geographic_reach": _attr(
            {k: geo[k] for k in ("home_town", "known_regions", "reach_label")},
            "awards_graph", geo.get("confidence", "low")),
        "uncontested_wins": _attr(
            {"low_contest_wins": ff.get("wins_in_low_contest"), "with_bid_data": ff.get("wins_with_bid_data")},
            "awards_graph", "medium" if ff.get("wins_with_bid_data") else "none"),
    }
    return {"firm": ff.get("firm"), "crn": ff.get("crn"), "supplier_id": supplier_id, "attributes": attrs}


def buyer_attributes(conn, buyer: str, canon: str = "") -> dict:
    """The buyer's revealed-preference profile, provenance-tagged. The keystone — almost
    entirely deterministic from its own award history."""
    rp = buyer_reward_profile(conn, buyer, canon)
    if not rp.get("winners_seen"):
        return {"buyer": buyer, "attributes": {}}
    sp = buyer_selection_pattern(conn, buyer)
    sm = rp.get("scale_mix") or {}
    basis = rp.get("scale_basis") or {}
    cov = (basis.get("ch_banded", 0) / basis["total"]) if basis.get("total") else 0
    sconf = "high" if cov >= 0.6 else "medium" if cov >= 0.3 else "low"  # rises as CH banding deepens
    scale_pref = (_attr({"prefers": "sme" if sm.get("sme", 0) > sm.get("other", 0) else "non_sme",
                         "mix": sm}, "awards_graph", sconf) if sm else _attr(None, "unknown"))
    attrs = {
        "scale_preference": scale_pref,
        "value_level": _attr(rp.get("value_level"), "awards_graph"),
        "contestation": _attr({"tends_uncontested": rp.get("tends_uncontested")}, "awards_graph",
                              "medium" if rp.get("tends_uncontested") is not None else "none"),
        "accreditation_tendency": _attr(
            rp.get("accreditation_tendency") if rp.get("accreditation_tendency") != "unknown" else None,
            "awards_graph", "low"),
        "embeddedness_preference": _attr(
            {"pref": sp.get("embeddedness_pref"), "winner_breadth_median": sp.get("winner_breadth_median")},
            "awards_graph", "medium"),
        "specialist_preference": _attr(
            {"pref": sp.get("specialist_pref"), "canon_breadth_median": sp.get("winner_canon_breadth_median")},
            "awards_graph", "medium"),
        "own_region": _attr(sp.get("own_region"), "buyer_name", "medium"),
        "says": _attr(_buyer_says(conn, buyer), "buyer_strategy_doc", "medium"),
    }
    return {"buyer": buyer, "winners_seen": rp.get("winners_seen"), "attributes": attrs}


def _buyer_says(conn, buyer: str) -> dict | None:
    """The buyer's STATED priorities (corporate plan / social-value strategy), if collected
    (JIT, via buyer_priorities). Distinct from 'does' (award history) — the truth-vs-talk read."""
    row = conn.execute("SELECT priorities_json FROM buyers WHERE name=?", (buyer,)).fetchone()
    if not row or not row[0]:
        return None
    try:
        pj = json.loads(row[0])
    except Exception:
        return None
    if not pj.get("is_strategy_doc"):
        return None
    return {k: pj.get(k) for k in ("overarching_ambition", "priorities", "social_value_emphasis",
                                   "net_zero", "local_economy_focus", "scoring_lens") if pj.get(k) is not None}


def activated_edges(firm_attrs: dict, buyer_attrs: dict) -> list[dict]:
    """The ACTIVATION: a firm attribute becomes an edge/risk only against THIS buyer's
    preferences. Deterministic join — the LLM later narrates these, it does not decide
    them. Each line carries the lowest confidence of the inputs it rests on."""
    fa = (firm_attrs or {}).get("attributes") or {}
    ba = (buyer_attrs or {}).get("attributes") or {}
    out: list[dict] = []

    def add(dim, kind, line, *src):
        out.append({"dimension": dim, "kind": kind, "line": line, "confidence": _min_conf(*src)})

    band = ((fa.get("scale") or {}).get("value") or {}).get("band")
    pref = ((ba.get("scale_preference") or {}).get("value") or {}).get("prefers")
    sme_like = band in ("micro", "small")
    if band and pref:
        if pref == "sme" and sme_like:
            add("scale", "edge", f"buyer's winners skew SME and this firm is {band} — scale-aligned",
                fa.get("scale"), ba.get("scale_preference"))
        elif pref == "non_sme" and sme_like:
            add("scale", "risk", f"buyer's winners skew larger; this firm is {band} — must neutralise the capacity objection",
                fa.get("scale"), ba.get("scale_preference"))
        elif pref == "non_sme" and band in ("medium", "large"):
            add("scale", "neutral", f"firm is {band}, in line with this buyer's larger-supplier pattern",
                fa.get("scale"), ba.get("scale_preference"))

    # CLIENT-base fit (not locality): does the buyer pick narrow/dedicated suppliers or broad
    # national players, and does this firm match — guarded by data-sufficiency so a thin
    # fragment doesn't read as 'concentrated'. (True location is a separate signal.)
    emb = ((ba.get("embeddedness_preference") or {}).get("value") or {}).get("pref")
    conc = ((fa.get("client_base") or {}).get("value") or {}).get("concentration")
    if emb == "local_embedded" and conc == "concentrated":
        add("client_fit", "edge", "buyer tends to pick firms with a tight, dedicated client base; this firm has one",
            fa.get("client_base"), ba.get("embeddedness_preference"))
    elif emb == "national_players" and conc == "concentrated":
        add("client_fit", "risk", "buyer tends to pick broad national players; this firm's client base is narrow — scale-of-operation question",
            fa.get("client_base"), ba.get("embeddedness_preference"))

    spref = ((ba.get("specialist_preference") or {}).get("value") or {}).get("pref")
    ncats = len((fa.get("category_proof") or {}).get("value") or {})
    if spref == "specialists" and 0 < ncats <= 3:
        add("specialism", "edge", "buyer favours specialists and this firm's wins are concentrated — aligned",
            fa.get("category_proof"), ba.get("specialist_preference"))
    elif spref == "generalists" and 0 < ncats <= 2:
        add("specialism", "risk", "buyer tends to pick broad generalists; this firm looks narrow — may need partnering",
            fa.get("category_proof"), ba.get("specialist_preference"))

    vp = (fa.get("value_posture") or {}).get("value") or {}
    vh, vmed = vp.get("high"), vp.get("median")
    bm = ((ba.get("value_level") or {}).get("value") or {}).get("median")
    if vh and bm:
        if vmed and vmed >= bm * 0.3:  # typical win is in the buyer's band -> regularly at this scale
            add("capacity", "edge", f"firm regularly wins at this scale (typically ~{vmed:,}, up to {vh:,}) vs the buyer's ~{bm:,} median",
                fa.get("value_posture"), ba.get("value_level"))
        elif vh >= bm:  # ceiling covers it but typical is much smaller -> not a real edge
            add("capacity", "neutral", f"firm has won up to {vh:,} but typically much smaller (~{vmed:,}) — capacity for a ~{bm:,} contract rests on one larger win",
                fa.get("value_posture"), ba.get("value_level"))
        else:
            add("capacity", "risk", f"firm's top win {vh:,} is below the buyer's ~{bm:,} median — capacity question",
                fa.get("value_posture"), ba.get("value_level"))

    # NOTE: the old continuity-based incumbency edge/risk is gone — it rested on an unprovable churn
    # rate. 'How hard to displace' now comes from explicit counts: incumbent SHARE (predict_winner)
    # and supplier CONCENTRATION, both consumed by the winnability score, not faked as an edge here.

    # TIME — a recent step-up in contract size reframes a 'one-off' as momentum
    tr = (fa.get("trajectory") or {}).get("value") or {}
    if tr.get("recent_step_up"):
        bw = tr.get("biggest_win") or {}
        add("trajectory", "edge", f"the firm has recently stepped up in contract size (up to {bw.get('value', 0):,} in {bw.get('date')}) — momentum, not a one-off",
            fa.get("trajectory"))
    elif tr.get("size_trend") == "growing":
        add("trajectory", "edge", "the firm's recent wins are bigger than its earlier ones — an upward trajectory",
            fa.get("trajectory"))
    return out


def firm_expansion_windows(conn, supplier_id: int, months: int = 12, limit: int = 8) -> list[dict]:
    """B6 cross-sell: forced windows in categories THIS firm wins, with buyers it does
    NOT already serve — natural expansion targets ('you win tree work for Enfield; this
    neighbouring borough's tree contract ends in 4 months and you don't bid there yet')."""
    cats = [c for c in firm_canon_capabilities(conn, supplier_id)]
    if not cats:
        return []
    served = {r[0] for r in conn.execute(
        "SELECT DISTINCT buyer FROM supplier_awards WHERE supplier_id=?", (supplier_id,))}
    from datetime import date, timedelta
    horizon = (date.today() + timedelta(days=months * 30)).isoformat()
    today = date.today().isoformat()
    qmarks = ",".join("?" * len(cats))
    rows = conn.execute(
        f"SELECT DISTINCT a.buyer, a.capability_canon, a.title, a.contract_end"
        f" FROM supplier_awards a WHERE a.capability_canon IN ({qmarks})"
        f" AND a.contract_end>=? AND a.contract_end<=? ORDER BY a.contract_end",
        (*cats, today, horizon)).fetchall()
    out = []
    for buyer, canon, title, end in rows:
        if buyer in served:
            continue
        out.append({"buyer": buyer, "category": canon, "title": title,
                    "contract_end": (end or "")[:10]})
        if len(out) >= limit:
            break
    return out


def say_vs_do(priorities: dict, reward: dict) -> dict:
    """The contrarian signal: what the buyer SAYS (priorities/strategy) vs what its
    award history shows it DOES. Divergence ('trumpets social value, but picks the
    lightly-accredited / cheapest') is the don't-believe-the-brochure insight."""
    if not reward or not reward.get("winners_seen"):
        return {}
    says_sv = "high" in str((priorities or {}).get("social_value_emphasis", "")).lower()
    acc = reward.get("accreditation_tendency")
    notes, divergence = [], False
    if says_sv and acc == "low_accreditation":
        divergence = True
        notes.append("buyer talks social value/quality but its winners tend to be "
                     "lightly accredited — bid to what they pick, not the brochure")
    if says_sv and acc == "rewards_accredited":
        notes.append("buyer talks social value AND picks well-accredited firms — "
                     "say and do align; lead on credentials")
    return {"says_social_value": (priorities or {}).get("social_value_emphasis"),
            "does_accreditation_tendency": acc,
            "rewards_value_median": (reward.get("value_level") or {}).get("median"),
            "divergence": divergence, "notes": notes}


def price_guidance(conn, buyer: str, canon: str, incumbent_crn: str = "") -> dict:
    """Budget/price intelligence from the awards graph (deterministic): the
    incumbent's contract value + comparable award values in this category, so a
    bidder can pitch at the right level instead of guessing. Hard to assemble by
    hand (scattered across awards); cheap for us."""
    import statistics as _st
    inc_value = None
    if incumbent_crn:
        row = conn.execute(
            "SELECT a.value FROM supplier_awards a JOIN suppliers s ON s.id=a.supplier_id"
            " WHERE s.crn=? AND a.buyer=? AND a.value>0 ORDER BY a.award_date DESC LIMIT 1",
            (incumbent_crn, buyer)).fetchone()
        inc_value = row[0] if row else None
    # comparable values: same category, any buyer (broad) and same buyer (narrow)
    cat_vals = [r[0] for r in conn.execute(
        "SELECT value FROM supplier_awards WHERE capability_canon=? AND value>0", (canon,))]
    buyer_vals = [r[0] for r in conn.execute(
        "SELECT value FROM supplier_awards WHERE buyer=? AND value>0", (buyer,))]
    def _band(vals):
        if not vals:
            return None
        vals = sorted(vals)
        return {"n": len(vals), "low": round(vals[0]), "median": round(_st.median(vals)),
                "high": round(vals[-1])}
    return {"incumbent_last_value": inc_value,
            "category_comparables": _band(cat_vals),
            "this_buyer_comparables": _band(buyer_vals),
            "note": "values from award records; hedge — scope/duration vary"}


def cross_role(conn, supplier_id: int) -> dict:
    """The compounding hook: a firm is a competitor in one row and a prospect we
    sell to in another. Surface both faces so the entity is modelled once."""
    name = conn.execute("SELECT legal_name FROM suppliers WHERE id=?", (supplier_id,)).fetchone()
    wins = conn.execute("SELECT COUNT(*), COUNT(DISTINCT buyer) FROM supplier_awards"
                        " WHERE supplier_id=?", (supplier_id,)).fetchone()
    return {"firm": name[0] if name else None,
            "as_competitor_or_incumbent": {"total_wins": wins[0], "distinct_buyers": wins[1]},
            "as_prospect": "same entity — sellable to when a window opens in a category it bids"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--buyer", help="buyer name for competitor field / expiries")
    ap.add_argument("--expiring-months", type=int, default=12)
    ap.add_argument("--firm-id", type=int, help="supplier id for trajectory")
    args = ap.parse_args()
    conn = _conn()
    out: dict = {}
    if args.buyer:
        out["competitor_field"] = buyer_competitor_field(conn, args.buyer)
        out["expiring"] = contracts_expiring(conn, args.buyer, args.expiring_months)
    else:
        out["expiring_any_buyer"] = contracts_expiring(conn, None, args.expiring_months)[:15]
    if args.firm_id:
        out["trajectory"] = firm_trajectory(conn, args.firm_id)
        out["cross_role"] = cross_role(conn, args.firm_id)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

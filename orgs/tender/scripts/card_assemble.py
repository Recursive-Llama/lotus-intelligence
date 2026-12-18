#!/usr/bin/env python3
"""Tender org — assemble ONE real end-to-end card from pipeline data.

The point of this script is the proof Bruce asked for: do the layers we built
actually compose into win-advice, from real records, end to end? It takes a
forced-window recompete (a contract ending soon, with a known incumbent) and
builds a card from:

  - the window         : contract_end → forced recompete (graph, S4)
  - the incumbent      : who holds it + relationship depth (awards graph)
  - the field          : who else wins this buyer's work (awards graph, competitor)
  - the target + contact: a capable rival firm we'd sell to, CRN→CH director
  - the win-advice      : flash composes the angle from the assembled FACTS only

Spend (S5) and buyer-priorities (S9) are left as explicit enrichment slots — the
adapters/docs for those are the next build, and the card shows where they plug in.
This is a demo composer, not the production card writer (that's v4-pro).
"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
ORG_ROOT = _HERE.parents[1]
KERNEL = _HERE.parents[3] / "kernel"
sys.path.insert(0, str(KERNEL))
sys.path.insert(0, str(_HERE.parent))

import os
os.environ.setdefault("LOTUS_ROOT", str(ORG_ROOT))
os.environ.setdefault("LOTUS_DATA_DIR", str(ORG_ROOT / "data"))

import argparse
import json
import re
import sqlite3

import requests

import graph_intel as gi
from enrich_firm import (ch_firm_facts, ch_financial_stress, pick_target_person,
                         resolve_website, gather_pages, capability_read)
import buyer_priorities as bp
import graph_entities as ge


def _ensure_firm_cap_cols(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(suppliers)")}
    if "capability_json" not in cols:
        conn.execute("ALTER TABLE suppliers ADD COLUMN capability_json TEXT")
    if "capability_at" not in cols:
        conn.execute("ALTER TABLE suppliers ADD COLUMN capability_at TEXT")
    conn.commit()


def target_capability(conn, supplier_id, firm_name: str, locality: str,
                      award_context: list, refresh: bool = False) -> dict:
    """Real capability/capacity from the firm's own site (services, accreditations,
    case studies, size) — so the 'edge' rests on what the firm actually does, not a
    director-count proxy. CACHED on the suppliers row: build the profile once,
    update it on a slow clock. Both sides (buyer + firm) now persist and compound."""
    _ensure_firm_cap_cols(conn)
    if supplier_id and not refresh:
        row = conn.execute("SELECT capability_json FROM suppliers WHERE id=?",
                           (supplier_id,)).fetchone()
        if row and row[0]:
            return json.loads(row[0])
    site = resolve_website(firm_name, locality=locality or "")
    if not site.get("website"):
        prof = {"resolved": False}
    else:
        docs = gather_pages(site["website"])
        cap = capability_read(firm_name, docs, award_context or [])
        prof = {"resolved": True, "website": site["website"],
                "services": cap.get("services"), "sectors": cap.get("sectors"),
                "accreditations": cap.get("accreditations"),
                "size_signals": cap.get("size_signals"),
                "case_studies": cap.get("case_studies"),
                "fit_notes": cap.get("fit_notes")}
    if supplier_id:
        from datetime import datetime, timezone
        conn.execute("UPDATE suppliers SET capability_json=?, capability_at=? WHERE id=?",
                     (json.dumps(prof, ensure_ascii=False),
                      datetime.now(timezone.utc).isoformat(timespec="seconds"), supplier_id))
        conn.commit()
    return prof

DB_PATH = ORG_ROOT / "data" / "tender.db"


def pick_window(conn, buyer_like: str | None, months: int):
    rows = gi.contracts_expiring(conn, None, months)
    if buyer_like:
        rows = [r for r in rows if buyer_like.lower() in r["buyer"].lower()]
    return rows[0] if rows else None


def supplier_id_for(conn, crn: str, name: str) -> int | None:
    row = None
    if crn:
        row = conn.execute("SELECT id FROM suppliers WHERE crn=?", (crn,)).fetchone()
    if not row and name:
        row = conn.execute("SELECT id FROM suppliers WHERE legal_name=?", (name,)).fetchone()
    return row[0] if row else None


def card_brief(facts: dict) -> dict:
    """The clean QUOTABLE surface — the seam between everything-we-know (facts) and
    what-the-card-may-say. Distilled, trimmed, same key names the writer/lint expect,
    so only vetted facts reach the prompt (sharper writing, easier lint, cheaper).
    Bruce: write from a brief, not the raw graph dump."""
    tgt = facts.get("target_firm") or {}
    cap = tgt.get("real_capability") or {}
    inc = facts.get("incumbent") or {}
    inc_cap = inc.get("real_capability") or {}
    u = facts.get("understanding") or {}
    return {
        "buyer": facts.get("buyer"),
        "window": facts.get("window"),
        "decision": facts.get("decision"),
        "understanding": {"theses": u.get("theses"), "judgements": u.get("judgements"),
                          "overall_read": u.get("overall_read"),
                          "weakest_link": u.get("honest_weakest_link")},
        "buyer_values": facts.get("buyer_values"),       # what they SAY
        "buyer_rewards": facts.get("buyer_rewards"),     # what they DO
        "say_vs_do": facts.get("say_vs_do"),
        "reward_match": facts.get("reward_match"),
        "spend": facts.get("spend"),                     # what they PAY (incumbent £ + leakage)
        "relative_strength": {"edges_vs_field": (facts.get("relative_strength") or {}).get("edges_vs_field")},
        "competitor_angle": facts.get("competitor_angle"),
        "price_guidance": facts.get("price_guidance"),
        "target_firm": {"firm": tgt.get("firm"),
                        "town": (tgt.get("scale_signals") or {}).get("town"),
                        "wins_with_this_buyer": tgt.get("wins_with_this_buyer"),
                        "named_contact": tgt.get("named_contact"),
                        "real_capability": {"accreditations": cap.get("accreditations"),
                                            "services": cap.get("services"),
                                            "size_signals": cap.get("size_signals"),
                                            "case_studies": cap.get("case_studies")}},
        "incumbent": {"name": inc.get("name"), "reach": inc.get("reach"),
                      "relationship": inc.get("relationship"),
                      "real_capability": {"accreditations": inc_cap.get("accreditations")},
                      "financial_stress": inc.get("financial_stress")},  # B3
        "investigation": facts.get("investigation"),
        "bid_resources": facts.get("bid_resources"),
    }


def compose_advice(card_facts: dict, prior: dict | None = None,
                   issues: list | None = None) -> dict:
    coach = ""
    if prior and issues:
        # coaching revision: keep what worked, fix only what the lint caught — don't
        # re-derive from scratch (Bruce: "this is what you did, here's what I caught").
        coach = (
            "\n\nThis is a REVISION. Here is your PREVIOUS draft and the specific issues "
            "a fact-check caught. Keep everything that was good; change ONLY what's needed "
            "to fix each issue (remove/correct the unsupported claim, ground it in a real "
            "datum, or hedge it honestly). Do not rewrite wholesale.\n"
            f"PREVIOUS:\n{json.dumps(prior, default=str)[:5000]}\n"
            f"ISSUES TO FIX:\n{json.dumps(issues, default=str)[:2000]}\n")
    prompt = (
        "You write win-advice for a UK tender intelligence service. The frame is "
        "WINNABILITY ('can this client win this, and how'), NOT a single unique edge — "
        "advantages are a bonus, not required. There can be SEVERAL ways to win: "
        "present them. Build on the pre-computed 'understanding' (judgements, theses, "
        "decision) and 'competitor_angle' (the war-game) in the facts. Use ONLY the "
        "facts. GROUNDING: attribute to each firm exactly the accreditations listed in "
        "its facts. Where a firm's accreditations are empty, write 'accreditations not "
        "yet verified' and reason from its win-shape instead — treat missing data as "
        "UNKNOWN (which may hide a strength), not as absence. Our client's "
        "accreditations come only from target_firm.real_capability. "
        "DEPTH (important): an advantage only counts if this buyer REWARDS it. Use "
        "buyer_rewards (what their award history shows they pick for) and reward_match "
        "(does the client fit that). Frame edges as 'this buyer tends to pick X "
        "[evidence], and the client is/ isn't X' — never bare possession like 'has ISO'. "
        "If buyer_rewards shows they pick on price not accreditation, say the "
        "accreditation edge is weak here and lead on what they actually reward. "
        "If say_vs_do.divergence is true, make the don't-believe-the-brochure point a "
        "headline: 'they talk X but their awards go to Y — bid to what they pick.' "
        "If facts.spend is present it is what the buyer ACTUALLY PAYS the incumbent "
        "(real transparency data) — the strongest money-story. Cite the total paid, and "
        "if spend_vs_notice_multiple is set, the gap between the visible notice value and "
        "real spend ('the notice is ~£X but they pay the incumbent ~£Y'): this is the "
        "say/do/pay triangulation and a displacement lever. Use only figures in "
        "facts.spend; never invent. "
        "SPECIFICITY: make every claim cite a concrete datum or example; prefer a "
        "specific fact over a general statement. Return STRICT JSON:\n"
        "{\"headline\": str,\n"
        " \"winnability\": str (1-2 sentences: can this client realistically win this, "
        "and why — grounded in real opportunity + fit + contestability),\n"
        " \"theses\": [{\"angle\": str, \"why_it_works\": str (cite the datum), "
        "\"how_to_pursue\": str}] (the ranked ways to win, max 3, from understanding.theses. "
        "If incumbent.financial_stress has signals (overdue accounts, new secured "
        "borrowing, non-active status), you MAY add a grounded risk-reduction/"
        "displacement thesis — 'incumbent shows [signal]; a stable challenger offers "
        "continuity' — hedged, only from the stated signals, never invented),\n"
        " \"competitor_counters\": [{\"rival\": str, \"their_likely_angle\": str, "
        "\"your_counter\": str}] (from competitor_angle, max 4 — who else bids, their "
        "pitch, how to beat them; honest 'none clear' where so),\n"
        " \"how_to_position\": str (if investigation.tender_pack gives scoring_weights, "
        "USE them; else the buyer's scoring lens — but only if specific),\n"
        " \"price_note\": str (from price_guidance: hedged level to bid at; "
        "'insufficient price data' if thin),\n"
        " \"bid_resources_note\": str (1 sentence pointing to the linked docs they can "
        "build the bid from),\n"
        " \"confidence_note\": str (state the hedges + weakest link honestly)}.\n"
        "Concrete, evidence-tied, no filler, no em dashes. CRITICAL: never write the £ "
        "symbol (it corrupts to '3' in output). Write money as digits + k/m ONLY, e.g. "
        "'785k', '2.08m', '173k each', '55,913' — no currency symbol at all.\n\nFACTS:\n"
        + json.dumps(card_facts, indent=1, default=str)[:16000]
        + coach
    )
    from flash_json import flash_json
    # the card is the product — write it with the smart model (v4-pro).
    return flash_json(prompt, model=os.environ.get("TENDER_CARD_MODEL", "deepseek/deepseek-v4-pro"),
                      temperature=0.2)


def verify_card(card_facts: dict, advice: dict) -> dict:
    """Lint/catch model: a second pass that checks the written card against the
    facts and flags claims the facts don't support (esp. accreditations attributed
    to a firm not in its data). Cheap model, careful job — we'd rather catch an
    ungrounded claim than ship it."""
    from flash_json import flash_json
    # Check against the SAME surface the writer composed from (the full brief), not a
    # 6-key subset — the subset falsely flagged claims grounded in understanding/
    # buyer_rewards/investigation. The brief is already the trimmed, vetted fact surface.
    checkable = {k: v for k, v in card_facts.items() if v is not None}
    prompt = (
        "You are fact-checking a UK tender card before it is sent. List ONLY claims the "
        "FACTS do NOT support. A claim grounded ANYWHERE in the FACTS (including "
        "understanding.theses, buyer_rewards, reward_match, say_vs_do, investigation, "
        "spend, price_guidance) is SUPPORTED — do not list it, and do not list "
        "confirmations or 'this is correct' notes. Flag only real violations: "
        "accreditations/qualifications/capabilities attributed to a firm that do not "
        "appear in its data (a firm with none listed is UNKNOWN, so specific certs for "
        "it are unsupported); wrong counts; invented figures or dates. If every claim is "
        "supported, return clean=true with issues=[]. Return STRICT JSON: "
        "{\"clean\": bool, \"issues\": [{\"claim\": str, \"why_unsupported\": str}]}.\n\n"
        f"FACTS:\n{json.dumps(checkable, default=str)[:20000]}\n\n"
        f"CARD:\n{json.dumps(advice, default=str)[:6000]}")
    return flash_json(prompt, temperature=0.0)


def build_card(buyer_like: str | None, months: int, deep: bool = False) -> dict:
    conn = sqlite3.connect(DB_PATH)
    win = pick_window(conn, buyer_like, months)
    if not win:
        return {"error": "no forced window found"}
    buyer = win["buyer"]
    cpv = win.get("cpv") or ""

    # incumbent depth + profile (for the vulnerability/positioning read)
    inc_id = supplier_id_for(conn, win.get("incumbent_crn"), win["incumbent"])
    incumbent = {"name": win["incumbent"], "crn": win.get("incumbent_crn")}
    if inc_id:
        incumbent["relationship"] = gi.firm_buyer_relationship(conn, inc_id, buyer)
        xr = gi.cross_role(conn, inc_id)["as_competitor_or_incumbent"]
        incumbent["reach"] = xr  # total wins, distinct buyers (small reach = micro/local)
    inc_ch = ch_firm_facts(win.get("incumbent_crn") or "")
    incumbent["financial_stress"] = ch_financial_stress(win.get("incumbent_crn") or "")  # B3
    if inc_id and inc_ch.get("officers"):
        ge.persist_people(conn, inc_id, inc_ch["officers"])  # connect people to the graph
    if inc_ch:
        incumbent["scale_signals"] = {"directors": len(inc_ch.get("officers") or []),
                                      "town": inc_ch.get("registered_town"),
                                      "sic": inc_ch.get("sic"),
                                      "status": inc_ch.get("company_status")}
    # symmetric: read the incumbent's real capability too (cached), so the edge is
    # a capability-vs-capability comparison, not capability-vs-director-count.
    if inc_id:
        inc_ctx = [r[0] for r in conn.execute(
            "SELECT title FROM supplier_awards WHERE supplier_id=? AND title!='' LIMIT 3",
            (inc_id,)).fetchall()]
        incumbent["real_capability"] = target_capability(
            conn, inc_id, win["incumbent"], inc_ch.get("registered_town", ""), inc_ctx)

    # what the buyer values (S9, cached per buyer)
    buyer_values = bp.get_or_build(conn, buyer)

    # combined signals for the thesis
    cadence = gi.buyer_category_cadence(conn, buyer, cpv) if cpv else {}
    bids = gi.bid_history(conn, buyer, cpv) if cpv else {}
    price = gi.price_guidance(conn, buyer, gi.award_canon(conn, buyer, win["title"]),
                              win.get("incumbent_crn") or "")
    # FIELD + TARGET, canon-first. The window's clean capability category drives who
    # is genuinely "in this race": firms that actually win THIS category. Buyer-scoped
    # competitor set is only the fallback when we have no canon — it lumps a
    # multi-category buyer's IT and design winners together (the Phoenix-for-design
    # bug). Prefer canon-capable firms; among them prefer warm (already win here).
    canon = gi.award_canon(conn, buyer, win["title"])
    canon_field = gi.capable_firms_by_canon(conn, canon, buyer, limit=10) if canon else []
    if canon_field:
        field = canon_field
        broader_capable = canon_field
        rivals = [f for f in canon_field if f["firm"] != win["incumbent"] and f.get("crn")]
        rivals.sort(key=lambda f: (-(f.get("wins_with_this_buyer") or 0),
                                   -(f.get("canon_wins_total") or 0)))
        target = rivals[0] if rivals else None
    else:
        field = gi.buyer_competitor_field(conn, buyer, limit=8)
        broader_capable = []
        target = next((f for f in field if f["firm"] != win["incumbent"]), None)
    target_contact = None
    if target:
        tid = supplier_id_for(conn, target.get("crn"), target["firm"])
        ch = ch_firm_facts(target.get("crn") or "")
        if tid and ch.get("officers"):
            ge.persist_people(conn, tid, ch["officers"])  # connect people to the graph
        person = pick_target_person(ch.get("officers") or [])
        txr = gi.cross_role(conn, tid)["as_competitor_or_incumbent"] if tid else {}
        award_ctx = [r[0] for r in conn.execute(
            "SELECT title FROM supplier_awards WHERE supplier_id=? AND title!='' LIMIT 3",
            (tid,)).fetchall()] if tid else []
        capability = target_capability(conn, tid, target["firm"],
                                       ch.get("registered_town", ""), award_ctx)
        target_contact = {
            "firm": target["firm"], "crn": target.get("crn"),
            "wins_with_this_buyer": target.get("wins_with_this_buyer", target.get("wins")),
            "reach": txr,  # total wins / distinct buyers — breadth vs the incumbent
            "trajectory": gi.firm_trajectory(conn, tid) if tid else None,
            "named_contact": person, "sic": ch.get("sic"),
            "scale_signals": {"directors": len(ch.get("officers") or []),
                              "town": ch.get("registered_town")},
            "real_capability": capability,  # services/accreditations/size from their site
        }

    # Enrich the FIELD too, not just our target — one enrichment per firm, reused
    # across roles (today's competitor is tomorrow's pitch target; it all feeds one
    # graph). This grounds the war-game in rivals' REAL capability instead of guesses,
    # and cached firms are skipped so cost amortises. (As-needed investigation, bounded.)
    for f in field[:4]:
        rid = supplier_id_for(conn, f.get("crn"), f.get("firm"))
        if rid and rid != tid and f.get("crn"):
            try:
                target_capability(conn, rid, f["firm"], f.get("town", ""), [])
            except Exception:
                pass

    # graph-relational advantage: relative strength + the competitor war-game (who
    # else bids, their likely angle, our edge + counter). Facts are deterministic;
    # the war-game narrative is one flash call. This is the moat.
    field_ids = [i for i in (supplier_id_for(conn, f.get("crn"), f.get("firm")) for f in field) if i]
    relstr = gi.relative_strength(conn, tid, field_ids) if tid else {}
    # what this buyer actually REWARDS (history) vs what they SAY (priorities) — an
    # advantage only counts if the buyer tends to pick for it.
    reward = gi.buyer_reward_profile(conn, buyer, canon)
    reward_match = gi.matches_reward_profile(relstr.get("firm_facts") or {}, reward) if relstr else []
    say_do = gi.say_vs_do(buyer_values, reward)  # what they SAY vs what they DO
    # PAY: what the buyer has ACTUALLY paid the incumbent (the third leg of
    # say/do/pay). Address-based + cached; None where no spend source exists yet.
    spend_pay = None
    try:
        import spend as _spend
        sp = _spend.incumbent_spend(buyer, win["incumbent"], conn=conn,
                                    notice_value=win.get("value"))
        spend_pay = sp if sp.get("found") and sp.get("incumbent_in_spend") else None
    except Exception as exc:
        spend_pay = {"error": str(exc)[:160]}
    wargame = {}
    if tid and field:
        try:
            import competitor_angle as cangle
            wargame = cangle.competitor_angle(conn, tid, field, buyer, canon)
        except Exception as exc:
            wargame = {"error": str(exc)[:160]}

    facts = {
        "buyer": buyer,
        "window": {"title": win["title"], "contract_end": win["contract_end"],
                   "value": win.get("value"), "cpv": cpv,
                   "signal": "contract end date -> likely recompete"},
        "bid_history": bids,
        "price_guidance": price,
        "buyer_cadence": cadence,
        "buyer_values": buyer_values,
        "incumbent": incumbent,
        "likely_field": field,
        "category": canon,
        "broader_capable_field": broader_capable,
        "target_firm": target_contact,
        "relative_strength": relstr,        # our edge vs THIS field, from win-shape
        "buyer_rewards": reward,            # what this buyer's history shows it picks for
        "reward_match": reward_match,       # does the client match what wins here (grounded)
        "say_vs_do": say_do,               # brochure vs behaviour (the contrarian signal)
        "competitor_angle": wargame,        # the war-game: rival angles + counters
        "spend": spend_pay,                 # PAY: real incumbent spend + leakage (say/do/pay)
    }

    # UNDERSTAND: combine -> (if a decision-changing gap) directed dig -> decide.
    # Replaces the old fixed deep-investigation: investigation is now directed by the
    # synthesis gap (deep=run digs; else combine only). Folds findings into facts.
    import understand as _understand
    if deep:
        u = _understand.understand(facts, max_digs=1, conn=conn)
        understanding = u["understanding"]
        facts["triage"] = u.get("triage")  # where to spend bid capacity
    else:
        import synthesize as _syn
        understanding = _syn.synthesize(facts)
        facts["triage"] = _understand.bid_triage(understanding, (facts.get("window") or {}).get("value"))
    facts["understanding"] = understanding
    facts["decision"] = understanding.get("provisional_decision")
    # B6 cross-sell: other open windows this firm could expand into
    if tid:
        facts["expansion_windows"] = gi.firm_expansion_windows(conn, tid, months)

    # bid resources — source docs the bidder can build their tender against.
    resources = []
    bv_url = (buyer_values or {}).get("source_url")
    if bv_url:
        resources.append({"what": "buyer strategy / priorities", "url": bv_url})
    for f in (facts.get("investigation") or {}).values():
        if isinstance(f, dict):
            for url in (f.get("evidence_urls") or []):
                resources.append({"what": f.get("tool"), "url": url})
    seen, uniq = set(), []
    for r in resources:
        if r.get("url") and r["url"] not in seen:
            seen.add(r["url"]); uniq.append(r)
    facts["bid_resources"] = uniq

    # write + lint from the clean BRIEF (the quotable surface), not the raw facts dump
    brief = card_brief(facts)
    facts["brief"] = brief
    advice = compose_advice(brief)
    ver = verify_card(brief, advice)  # lint/catch pass
    # coaching loop: if the lint caught ungrounded claims, revise targeting ONLY those
    # (one pass — give the writer its draft + the issues, not a blank re-write).
    if ver and not ver.get("clean", True) and ver.get("issues"):
        revised = compose_advice(brief, prior=advice, issues=ver["issues"])
        if not revised.get("error"):
            rever = verify_card(brief, revised)
            advice, ver = revised, rever
    facts["win_advice"] = advice
    facts["verification"] = ver
    return facts


def render(card: dict) -> str:
    if card.get("error"):
        return f"(no card: {card['error']})"
    w, adv = card["window"], card.get("win_advice") or {}
    inc = card["incumbent"]
    rel = inc.get("relationship") or {}
    tgt = card.get("target_firm") or {}
    bids = card.get("bid_history") or {}
    cad = card.get("buyer_cadence") or {}
    field = card.get("likely_field") or card.get("competitor_field") or []
    def _w(f):
        return f.get("canon_wins_total", f.get("cpv_wins_total", f.get("wins", "?")))
    L = []
    L.append(f"╔═ TENDER CARD ═══════════════════════════════════════════")
    L.append(f" BUYER:      {card['buyer']}")
    L.append(f" WINDOW:     {w['title'][:60]}")
    L.append(f"             contract ends {w['contract_end']}  ({w['signal']})")
    if bids.get("bid_data"):
        L.append(f" BID HISTORY:typical {bids.get('typical_min_bids')} bids"
                 f"{' (single-bid seen!)' if bids.get('single_bid_seen') else ''}"
                 f"  [{bids.get('samples')} samples]")
    if cad.get("cadence_known"):
        L.append(f" CADENCE:    ~every {cad.get('avg_interval_days')}d → next window est {cad.get('predicted_next_window')}")
    bv = card.get("buyer_values") or {}
    if bv.get("overarching_ambition") or bv.get("scoring_lens"):
        L.append(f" BUYER SAYS: {bv.get('overarching_ambition') or ''} "
                 f"(social value: {bv.get('social_value_emphasis','?')})")
    rw = card.get("buyer_rewards") or {}
    if rw.get("winners_seen"):
        vl = rw.get("value_level") or {}
        L.append(f" BUYER REWARDS (history): {rw.get('winners_seen')} winners, "
                 f"median £{(vl.get('median') or 0):,}, accreditation: {rw.get('accreditation_tendency')}")
    for m in (card.get("reward_match") or [])[:3]:
        L.append(f"     ↳ {m}")
    svd = card.get("say_vs_do") or {}
    if svd.get("divergence"):
        L.append(f" ⚡ SAY≠DO: {(svd.get('notes') or [''])[0]}")
    reach = inc.get("reach") or {}
    L.append(f" INCUMBENT:  {inc['name']}  ({rel.get('wins','?')} wins w/ this buyer"
             f", since {rel.get('since','?')}; reach {reach.get('total_wins','?')} wins/"
             f"{reach.get('distinct_buyers','?')} buyers)")
    fs = inc.get("financial_stress") or {}
    if fs.get("stress_signals"):
        L.append(f"     ⚑ financial stress: {'; '.join(fs['stress_signals'][:3])}")
    L.append(f" LIKELY FIELD:" + ", ".join(f"{f['firm']}({_w(f)})" for f in field[:5]))
    if tgt:
        nc = tgt.get("named_contact") or {}
        cap = tgt.get("real_capability") or {}
        L.append(f" SELL TO:    {tgt['firm']}  ({(tgt.get('scale_signals') or {}).get('town','')})")
        L.append(f"             contact: {nc.get('name','(resolve)')} ({nc.get('role','')})")
        if cap.get("resolved"):
            accs = ", ".join((cap.get("accreditations") or [])[:4]) or "none found"
            L.append(f"             capability: {', '.join((cap.get('services') or [])[:4])}")
            L.append(f"             accreditations: {accs} | size: {(cap.get('size_signals') or '')[:60]}")
    dec = card.get("decision")
    tri = card.get("triage") or {}
    triline = f"  | bid-priority: {tri.get('tier','?').upper()}" if tri else ""
    L.append(f"─ WIN ADVICE  (decision: {str(dec).upper()}{triline}) ─────────────────────")
    if adv.get("headline"):
        L.append(f" {adv['headline']}")
    if adv.get("winnability"):
        L.append(f" WINNABILITY: {adv['winnability']}")
    for i, t in enumerate(adv.get("theses") or [], 1):
        L.append(f" THESIS {i}: {t.get('angle','')}")
        if t.get("why_it_works"):
            L.append(f"     why: {t['why_it_works']}")
        if t.get("how_to_pursue"):
            L.append(f"     how: {t['how_to_pursue']}")
    for c in (adv.get("competitor_counters") or [])[:4]:
        L.append(f" vs {c.get('rival','?')}: likely {c.get('their_likely_angle','?')}"
                 f"  → counter: {c.get('your_counter','?')}")
    for k in ("how_to_position", "price_note", "bid_resources_note", "confidence_note"):
        if adv.get(k):
            L.append(f" {k.replace('_',' ').upper()}: {adv[k]}")
    res = card.get("bid_resources") or []
    if res:
        L.append("─ RESOURCES TO BUILD YOUR BID ────────────────────────────")
        for r in res[:6]:
            L.append(f" • [{r.get('what','source')}] {r['url']}")
    exp = card.get("expansion_windows") or []
    if exp:
        L.append("─ ALSO WORTH A LOOK (expansion) ──────────────────────────")
        for e in exp[:4]:
            L.append(f" • {e['buyer'][:38]} — {e['title'][:36]} (ends {e['contract_end']})")
    ver = card.get("verification") or {}
    if ver and not ver.get("clean", True) and ver.get("issues"):
        L.append("─ LINT (caught, pre-send) ────────────────────────────────")
        for iss in ver["issues"][:5]:
            L.append(f" ⚠ {iss.get('claim','')[:80]} — {iss.get('why_unsupported','')[:80]}")
    L.append("╚══════════════════════════════════════════════════════════")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--buyer", help="substring filter to pick a specific window")
    ap.add_argument("--months", type=int, default=12)
    ap.add_argument("--out", default=str(ORG_ROOT / "data" / "sample_card.json"))
    ap.add_argument("--deep", action="store_true", help="run the investigation layer")
    args = ap.parse_args()
    card = build_card(args.buyer, args.months, deep=args.deep)
    Path(args.out).write_text(json.dumps(card, indent=1, ensure_ascii=False))
    print(render(card))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

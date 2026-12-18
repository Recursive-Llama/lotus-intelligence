#!/usr/bin/env python3
"""Tender org — SYNTHESIS: combine signals into understanding (the real value).

Bringing information in is table stakes. The value is combining it into a
judgement WITH confidence, and knowing what one cheap fact would raise that
confidence. This layer takes the assembled card facts and produces, per card, a
small set of structured judgements:

  - recompete_likelihood  (is this really happening, and when?)
  - winnability           (can a challenger realistically take it?)
  - fit                   (is the target firm genuinely right for it?)
  - displacement_potential(is the incumbent vulnerable?)

Each judgement carries: level (low/medium/high), the SIGNALS it combined, and the
GAP — the single cheapest fact that would most raise confidence. The biggest gap
across judgements becomes the next investigation target. That closes the loop:
combine -> see the gap -> investigate the gap -> re-combine. (This is the logic a
Hermes director will eventually run; here it is one grounded flash call.)
"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parent))
sys.path.insert(0, str(_HERE.parents[3] / "kernel"))

import os
os.environ.setdefault("LOTUS_ROOT", str(_HERE.parents[1]))

import argparse
import json

import requests

MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")


def synthesize(facts: dict) -> dict:
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        return {"error": "no key"}
    # feed only the signal facts, not any prior narrative
    signal = {k: facts.get(k) for k in (
        "buyer", "window", "bid_history", "price_guidance", "buyer_cadence",
        "buyer_values", "incumbent", "likely_field", "category", "target_firm",
        "competitor_angle", "relative_strength", "buyer_rewards", "reward_match",
        "say_vs_do", "spend", "investigation") if facts.get(k) is not None}
    prompt = (
        "You are the SYNTHESIS step of a tender-intelligence service. Do NOT restate "
        "the facts. COMBINE them into judgements, where each signal raises or lowers "
        "confidence in a conclusion (weak signals can combine into a strong one). "
        "Weigh SAY vs DO vs PAY: buyer_values is what they SAY, buyer_rewards is what "
        "they DO (award history), spend is what they PAY the incumbent (real money). "
        "Where they agree, confidence is high; where they DIVERGE (spend far exceeds the "
        "notice value, or awards contradict stated priorities) that divergence is itself "
        "a key finding for displacement_potential and winnability. "
        "Using ONLY the facts, return STRICT JSON:\n"
        "{\"judgements\": {\n"
        "  \"recompete_likelihood\": {\"level\": \"low|medium|high\", \"signals\": "
        "[str] (the facts you combined, each a real datum), \"gap\": str (the single "
        "cheapest fact that would most raise confidence, e.g. 'confirm a live notice "
        "exists')},\n"
        "  \"winnability\": {\"level\":..., \"signals\":[...], \"gap\":...},\n"
        "  \"fit\": {\"level\":..., \"signals\":[...], \"gap\":...},\n"
        "  \"displacement_potential\": {\"level\":..., \"signals\":[...], \"gap\":...}\n"
        "},\n"
        " \"theses\": [{\"angle\": str (a coherent way to win — e.g. 'win on accredited "
        "quality', 'win on local social value'), \"evidence\": [str] (facts that "
        "support it), \"confidence\": \"low|medium|high\", \"approach\": str (how the "
        "bidder pursues it)}] (RANKED, 1-4 — there can be several ways in; do not force "
        "one. Use the competitor war-game + buyer values + capability),\n"
        " \"overall_read\": str (2 sentences: the combined situation — what is likely "
        "happening and how sure we are),\n"
        " \"provisional_decision\": \"send|pass|need_more\" (send = a strong, winnable, "
        "well-fitted card worth putting to a client; pass = not winnable/not a fit; "
        "need_more = promising but a decisive gap is open),\n"
        " \"next_best_evidence\": {\"question\": str (the ONE cheapest fact that would "
        "most sharpen the decision), \"maps_to_tool\": \"live_notice|tender_pack|"
        "buyer_pain|incumbent_weakness|forward_plan|none\" (which investigation tool "
        "could answer it; none if no tool can), \"could_change_decision\": bool (would "
        "the answer actually change send/pass/need_more? be honest — if it wouldn't, "
        "false)},\n"
        " \"honest_weakest_link\": str (what most undermines this read right now)}.\n"
        "Be calibrated, not optimistic. Never invent facts. A gap is only worth "
        "chasing if could_change_decision is true.\n\nFACTS:\n"
        + json.dumps(signal, indent=1, default=str)[:14000])
    # DeepSeek v4 (reasoning model) intermittently returns ONLY reasoning tokens with
    # empty content — retry a couple of times before giving up (mirrors kernel _llm).
    for attempt in range(3):
        try:
            resp = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": MODEL, "messages": [{"role": "user", "content": prompt}],
                      # temp 0 — the send/pass/need_more decision must be deterministic
                      "response_format": {"type": "json_object"}, "temperature": 0.0},
                timeout=90)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"].get("content")
            if content:
                return json.loads(content)
        except Exception as exc:
            if attempt == 2:
                return {"error": str(exc)[:200]}
    return {"error": "empty content after retries"}


def render(s: dict) -> str:
    if s.get("error"):
        return f"(synthesis error: {s['error']})"
    L = ["─ UNDERSTANDING (combined) ───────────────────────────────"]
    for name, j in (s.get("judgements") or {}).items():
        L.append(f" {name.replace('_',' ').upper()}: {j.get('level','?').upper()}")
        for sig in (j.get("signals") or [])[:3]:
            L.append(f"     + {sig}")
        if j.get("gap"):
            L.append(f"     ? gap: {j['gap']}")
    for i, t in enumerate(s.get("theses") or [], 1):
        L.append(f" THESIS {i} [{t.get('confidence','?')}]: {t.get('angle','?')}")
        if t.get("approach"):
            L.append(f"     → {t['approach']}")
    if s.get("overall_read"):
        L.append(f" OVERALL: {s['overall_read']}")
    if s.get("provisional_decision"):
        L.append(f" DECISION: {s['provisional_decision'].upper()}")
    nbe = s.get("next_best_evidence") or {}
    if isinstance(nbe, dict) and nbe.get("question"):
        L.append(f" NEXT EVIDENCE: {nbe['question']}  [tool={nbe.get('maps_to_tool')}, "
                 f"would change decision={nbe.get('could_change_decision')}]")
    if s.get("honest_weakest_link"):
        L.append(f" WEAKEST LINK: {s['honest_weakest_link']}")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--facts", default=str(_HERE.parents[1] / "data" / "sample_card.json"))
    args = ap.parse_args()
    facts = json.loads(Path(args.facts).read_text())
    s = synthesize(facts)
    print(json.dumps(s, indent=1, ensure_ascii=False))
    print("\n" + render(s))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Stage C thesis-formation compiler — the three additive operation profiles.

Design: ops/active_board_stage_c_thesis_compiler_design.md. A finite mapping
(operation × question type × evidence shape) → view recipe. Deterministic
execution of versioned recipes; runtime intelligence is not used here (the
optional scout is a later, separately admitted addition). Frozen Stage D
registry entries are untouched — these profiles live beside them.

Rendering rules from the worker model card (design §3):
never make the worker count · atomized facts, never raw prose · related items
adjacent · views sized to the strong zone · honest slots in every schema ·
no output caps, telemetry at the call layer.

Every compile returns (prompt, receipt): the receipt names the recipe version,
membership basis, included and withheld items, and the invariant core — a
deterministic compile is a replayable compile.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping

from active_board_stage_c_meu import atomize_description, atomize_event_facts
from active_board_stage_c_thesis_admission import _find_forbidden

RECIPE_VERSION = "thesis_formation_recipes.v1"
VIEW_KINDS = {"buyer_relationship", "service_line", "trajectory",
              "housing_support_population", "requirement_gates"}

# deterministic guard for composed-layer row adjudication (same mechanism as
# the interpretive-language term set): Stage C may call evidence a CANDIDATE
# for a row; it may never decide the row.
ROW_ADJUDICATION_TERMS = (
    "meets the mandatory requirement", "meet the mandatory requirement",
    "insufficient to meet", "satisfies the requirement", "satisfy the requirement",
    "fails the requirement", "fail the requirement", "passes the gate",
    "pass the gate", "does not qualify", "qualifies for the requirement",
)
_RANGE_CITE = re.compile(r"\bthrough\b|\bto\b\s+view-|T\d+\s*[-–]\s*T\d+")


def _hash(value: Any, length: int = 12) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


EPISTEMIC_RULES = """Rules (violations make the output unusable):
- Cite only real event_ids/fact_ids given to you; never invent a fact.
- An award proves an appointment at its recorded date — never delivery, current
  capability, renewal, incumbency, buyer preference or requirement satisfaction.
- Where a held fact names a cohort, say what it establishes and for which event
  ONLY. A record with no held facts has UNKNOWN scope — never inferred from a
  similar-titled record.
- A thesis does NOT need full alignment: state supporting evidence AND contrary
  or neutral evidence AND what is missing. Partial, tensioned support still
  yields a valid thesis.
- Unknowns are open questions, never negatives.
- Absence is a finding, not an empty answer: when this view's records contain
  NO relevant evidence, that is itself a thesis — state explicitly what the
  absence establishes (and its limits) as a view thesis with empty
  supporting_event_ids. view_theses must never be an empty list.
- Time matters: award date alone never makes work "current".
- Requirement rows are decided by their own evidence bars: evidence may be a
  CANDIDATE for a row, qualification unresolved — never satisfaction."""

VIEW_OUTPUT_SCHEMA = """Return STRICT JSON:
{"view_theses": [{"thesis_id": "<view>-T<n>", "statement": "...",
  "supporting_event_ids": [...], "contrary_or_neutral_event_ids": [...],
  "missing_evidence": ["..."],
  "competing_interpretations": [{"statement": "...", "status": "live"}],
  "uniquely_explained_basis": null,
  "temporal_note": "..."}],
 "unknowns": ["..."],
 "single_most_material_question": {"question": "...",
  "event_ids_it_concerns": [...], "why_material": "..."}}

Every thesis MUST carry EITHER at least one competing_interpretation with
"status": "live" (a genuinely open alternative the held evidence does not yet
settle) OR a non-empty "uniquely_explained_basis" stating why the held evidence
uniquely settles it — never neither. When you raise an alternative and the held
evidence itself resolves it (e.g. a title ambiguity closed by the record's own
description), put that resolution in "uniquely_explained_basis"; do NOT invent a
status such as "resolved" — "status" is only ever "live". An absence finding
(the records hold nothing bearing on this) is held to the SAME rule: either a
live alternative for the absence (genuine gap vs not-yet-required vs ingest
artefact) or an explicit uniquely_explained_basis when the absence is
unambiguous."""


def invariant_core(opportunity: Mapping[str, Any], question: str,
                   identity_readiness: Mapping[str, Any] | None = None) -> str:
    """The protected, non-contractible core every compiled view carries."""
    parts = [
        "You are a senior procurement investigator building the neutral "
        "intelligence board for one public tender. You interpret evidence; you "
        "never rank suppliers, pick winners, assert buyer preference or decide "
        "requirement rows.",
        f'Tender: "{opportunity["title"]}" for {opportunity["buyer"]}, '
        f'£{opportunity["value"]:,.0f}, primary CPV {opportunity["primary_cpv"]}, '
        f'deadline {opportunity["deadline"]}. Buyer held history: 0 awards in '
        f'this exact CPV family, 294 recorded awards overall.',
        EPISTEMIC_RULES,
        f"THE QUESTION THIS VIEW SERVES: {question}",
    ]
    if identity_readiness is not None:
        site = identity_readiness.get("cached_website") or {}
        name = identity_readiness.get("subject_name")
        parts.insert(2, (
            (f"Supplier under examination: {name}. " if name else "")
            + f"Supplier identity state: anchors "
            f"{'+'.join(identity_readiness.get('anchor_basis') or [])} "
            f"({identity_readiness.get('supplier_anchor_status')}); cached "
            f"website status '{site.get('status')}' — a cache state, never a "
            f"conclusion about the supplier."))
    return "\n\n".join(parts)


def _render_event(event: Mapping[str, Any]) -> str:
    """One event as compact fields + its ATOMIZED facts (never raw prose)."""
    lines = [f'{event["event_id"]} | {event.get("award_date") or "UNDATED"} | '
             f'buyer: {event.get("buyer")} | value: {event.get("value")} '
             f'({event.get("value_kind")}) | cpvs: {",".join(event.get("cpvs") or [])} '
             f'| framework: {event.get("framework_status")}']
    facts = atomize_event_facts(event)
    lines.append("  held facts (verbatim, atomized — each is one accountable item; "
                 "the title IS a held fact of what was commissioned):")
    lines += [f'   [{f["fact_id"]}] ({f["source_field"]}) "{f["verbatim_text"]}"'
              for f in facts]
    if not atomize_description(event):
        lines.append("  no held DESCRIPTION facts — service detail beyond the "
                     "title is unknown from this record")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# view membership recipes (deterministic, versioned)
# ---------------------------------------------------------------------------

def _title_tokens(event: Mapping[str, Any]) -> set[str]:
    stop = {"the", "and", "of", "for", "in", "to", "a", "services", "service",
            "support", "framework", "provision"}
    return {t for t in re.findall(r"[a-z]+", (event.get("title") or "").lower())
            if t not in stop and len(t) > 3}


_CONTENT_STOP = {
    "the", "and", "of", "for", "in", "to", "a", "is", "at", "with", "or",
    "as", "by", "on", "this", "that", "are", "has", "have", "least", "any",
    "each", "which", "where", "date", "than", "from", "its", "who", "was",
    "were", "will", "shall", "must", "should", "does", "not",
    # scaffolding words that appear in almost every row and almost every
    # thesis statement in this domain — they carry no discriminating power
    # for a relevance check (every row starts "Supplier ...")
    "supplier", "buyer", "holds", "held", "provide", "provides", "provided",
    "under", "into", "both",
}


def _content_tokens(text: str) -> set[str]:
    """Content-word overlap proxy for relevance (same shape as _title_tokens,
    generalised beyond event titles): stopwords and short tokens stripped."""
    return {t for t in re.findall(r"[a-z]+", (text or "").lower())
            if t not in _CONTENT_STOP and len(t) > 3}


def view_membership(kind: str, events: list[Mapping[str, Any]],
                    params: Mapping[str, Any] | None = None) -> tuple[list[str], dict]:
    """Deterministic membership for one view kind. Returns (event_ids, basis).
    Views deliberately OVERLAP (chainmail): membership rules are independent."""
    params = params or {}
    if kind == "buyer_relationship":
        buyer_id = params.get("buyer_id")
        members = [e for e in events if e.get("buyer_id") == buyer_id]
        basis = {"rule": "all events of one buyer", "buyer_id": buyer_id}
    elif kind == "service_line":
        text_bearing = [e for e in events if e.get("description")]
        similar: set[str] = set()
        for i, a in enumerate(events):
            for b in events[i + 1:]:
                if len(_title_tokens(a) & _title_tokens(b)) >= 2:
                    similar |= {a["event_id"], b["event_id"]}
        members = [e for e in events
                   if e.get("description") or e["event_id"] in similar]
        basis = {"rule": "text-bearing events + similar-title clusters (>=2 shared tokens)",
                 "similar_title_event_ids": sorted(similar)}
    elif kind == "trajectory":
        members = list(events)
        basis = {"rule": "all held events, compact timeline"}
    elif kind == "housing_support_population":
        kw = re.compile(r"hous|accommodat|homeless|residential|supported", re.I)
        members = [e for e in events if kw.search(e.get("title") or "")]
        basis = {"rule": "title keyword: housing/accommodation/homeless/residential/supported"}
    elif kind == "requirement_gates":
        members = [e for e in events if e.get("description")]
        basis = {"rule": "requirement rows vs held evidence classes; text-bearing events only"}
    else:
        raise ValueError(f"unknown view kind: {kind}")
    ordered = sorted({e["event_id"] for e in members})
    return ordered, basis


_VIEW_FRAMINGS = {
    "buyer_relationship": ("You are examining ONE VIEW: this supplier's relationship "
                           "with {label}. What does the relationship establish, what "
                           "is its shape over time, and what do the appointments tell "
                           "you TOGETHER that none tells you alone?"),
    "service_line": ("You are examining ONE VIEW: records with held facts plus records "
                     "whose titles suggest the same service line. What service lines "
                     "exist? Is any repeated over time? What does each held fact "
                     "establish — including any qualifier about delivery model, "
                     "cohort, or who actually delivers?"),
    "trajectory": ("You are examining ONE VIEW: the full timeline of recorded "
                   "appointments. What is the temporal shape — activity, gaps, "
                   "direction of travel across service types and buyers? What is "
                   "recent vs historical?"),
    "housing_support_population": ("You are examining ONE VIEW: records suggesting "
                                   "housing/accommodation/support work. What capability "
                                   "do they evidence, for which populations, and what "
                                   "remains unknown about scope and delivery model?"),
    "requirement_gates": ("You are examining ONE VIEW: the tender's requirement rows "
                          "versus what evidence classes are held. For each row: what "
                          "evidence class would decide it, does anything held bear on "
                          "it, and what is the cheapest authoritative route? Unknown "
                          "is never negative.\n\nREQUIREMENT ROWS:\n{rows}"),
}


def compile_view(kind: str, *, question: str, events: list[Mapping[str, Any]],
                 opportunity: Mapping[str, Any],
                 identity_readiness: Mapping[str, Any] | None = None,
                 requirement_rows: list[Mapping[str, Any]] | None = None,
                 params: Mapping[str, Any] | None = None,
                 variant: str = "base",
                 active_promoted_understandings: list[Mapping[str, Any]] | None = None,
                 subject_id: int | str | None = None) -> dict[str, Any]:
    """Profile 1: view_formation. Deterministic recipe → (prompt, receipt)."""
    if kind not in VIEW_KINDS:
        raise ValueError(f"unknown view kind: {kind}")
    member_ids, basis = view_membership(kind, events, params)
    by_id = {e["event_id"]: e for e in events}
    members = [by_id[i] for i in member_ids]
    label = (params or {}).get("label", "")
    framing = _VIEW_FRAMINGS[kind].format(
        label=label,
        rows="\n".join(f'- {r["row_id"]} {"MANDATORY" if r.get("mandatory") else "scored"} '
                       f'[{r.get("classification")}]: {r["text"][:200]}'
                       for r in (requirement_rows or [])))
    dates = sorted(d for d in (e.get("award_date") for e in members) if d)
    # the worker never counts: the header carries computed facts
    header = (f"== VIEW: {kind} — {len(members)} event(s)"
              + (f", {dates[0]} .. {dates[-1]}" if dates else "") + " ==")
    prompt = "\n\n".join([
        invariant_core(opportunity, question, identity_readiness),
        framing, header,
        "\n\n".join(_render_event(e) for e in members) if members
        else "(no held events match this view)",
        VIEW_OUTPUT_SCHEMA,
    ])
    withheld_ids = sorted(set(by_id) - set(member_ids))
    # A membership recipe may correctly withhold an event (for example, an
    # Edinburgh event from a West-Lothian buyer relationship view).  If that
    # event is material to an active promoted thesis in this view's subject
    # scope, receipt it individually so the controller can repair/reassess
    # rather than silently flatten the dependency.
    active = [item for item in (active_promoted_understandings or [])
              if item.get("contract_version") == "stage_c_board_understanding.v2"
              and item.get("epistemic_status") != "superseded"]
    scope_subject = str(subject_id) if subject_id is not None else None
    if scope_subject is None:
        supplier_ids = {str(event.get("supplier_id")) for event in events
                        if event.get("supplier_id") is not None}
        scope_subject = next(iter(supplier_ids)) if len(supplier_ids) == 1 else None
    cited_by_event: dict[str, list[str]] = {}
    for understanding in active:
        subjects = understanding.get("subjects") or {}
        if scope_subject is not None and str(subjects.get("supplier_id")) != scope_subject:
            continue
        cited = set(map(str, understanding.get("supporting_evidence_ids") or []))
        cited.update(map(str, understanding.get("contrary_evidence_ids") or []))
        cited.update(map(str, (understanding.get("thesis") or {}).get(
            "disconfirming_evidence_ids") or []))
        for event_id in cited & set(withheld_ids):
            cited_by_event.setdefault(event_id, []).append(str(understanding["understanding_id"]))
    decision_specific_omissions = [{
        "event_id": event_id,
        "withheld_by_rule": basis["rule"],
        "cited_by_understanding_ids": sorted(set(understanding_ids)),
        "reachable_handle": "supplier:" + str(scope_subject) + ":understanding:"
                            + sorted(set(understanding_ids))[0],
    } for event_id, understanding_ids in sorted(cited_by_event.items())]
    receipt = {
        "profile": "view_formation", "recipe_version": RECIPE_VERSION,
        "variant": variant,
        "view_kind": kind, "question": question,
        "membership_basis": basis,
        "included_event_ids": member_ids,
        "withheld_event_ids": withheld_ids,
        "decision_specific_omissions": decision_specific_omissions,
        "atomized_fact_count": sum(len(atomize_description(e)) for e in members),
        "prompt_sha256_12": _hash(prompt),
        "compile_id": "CVF-" + _hash([kind, question, member_ids]),
    }
    return {"prompt": prompt, "receipt": receipt}


def _adjacency_order(view_outputs: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """Conflict-adjacent ordering: theses sharing supporting events sit next to
    each other so tension is local, not distant. Deterministic."""
    items = []
    for view_tag in sorted(view_outputs):
        for t in view_outputs[view_tag].get("view_theses", []):
            items.append((view_tag, t))
    def keyfn(item):
        _, t = item
        ids = sorted(t.get("supporting_event_ids") or ["~"])
        return (ids[0], str(t.get("thesis_id")))
    return sorted(items, key=keyfn)


def compile_composition(view_outputs: Mapping[str, Any], *,
                        opportunity: Mapping[str, Any],
                        event_handles: Mapping[str, str]) -> dict[str, Any]:
    """Profile 2: thesis_composition. Consumes view THESES, never raw records."""
    ordered = _adjacency_order(view_outputs)
    theses_block = "\n\n".join(
        f"[{tag} :: {t.get('thesis_id')}]\n" + json.dumps(t, indent=1, sort_keys=True)
        for tag, t in ordered)
    handles = "\n".join(f"{eid}: {h}" for eid, h in sorted(event_handles.items()))
    question = ("Compose the overall supplier account from these view theses: "
                "what combines, what conflicts, what is the apex account, what "
                "must be investigated next?")
    prompt = "\n\n".join([
        invariant_core(opportunity, question),
        "Below are VIEW THESES from overlapping views of the same held evidence "
        "(the same event may appear in several — that is deliberate). You do NOT "
        "have the raw records, only these theses and one-line event handles.\n"
        "1. COMPOSED THESES: where view theses combine into a stronger claim, "
        "state it, citing the EXACT view thesis ids it builds on (list every id "
        "individually — ranges like 'T-2 through T-6' are invalid).\n"
        "2. CONFLICTS: where view theses disagree or sit in tension, do NOT "
        "resolve or discard either — state the conflict as its own object: what "
        "would decide it, and the question it creates. Conflicts are valuable. "
        "What-would-decide-it must name authoritative evidence classes "
        "(official award/notice scope, registers, held facts) — a supplier's own "
        "assertion is never sufficient to decide anything.\n"
        "3. APEX: one bounded ORIENTING account — established / tensioned / unknown. "
        "The apex is never a verdict or a single winning thesis: every view and "
        "composed thesis remains a live board object underneath it.\n"
        "4. QUESTIONS: prioritised, each linked to the theses it would test, with "
        "event_ids where a question concerns specific records.",
        "VIEW THESES (theses sharing evidence are adjacent):\n" + theses_block,
        "EVENT HANDLES:\n" + handles,
        'Return STRICT JSON: {"composed_theses": [{"thesis_id": "C-T<n>", '
        '"statement": "...", "built_on": ["<exact view thesis ids>"], '
        '"missing_evidence": [...]}], '
        '"conflicts": [{"between": [...], "nature": "...", '
        '"what_would_decide_it": "...", "question": "..."}], '
        '"apex_account": "...", '
        '"prioritised_questions": [{"rank": 1, "question": "...", "tests": [...], '
        '"event_ids": [...], "route_suggestion": '
        '"held_substrate|official_source|other"}]}',
    ])
    receipt = {
        "profile": "thesis_composition", "recipe_version": RECIPE_VERSION,
        "view_thesis_count": len(ordered),
        "views_consumed": sorted(view_outputs),
        "ordering": "conflict-adjacent (shared-evidence locality)",
        "raw_records_included": False,
        "prompt_sha256_12": _hash(prompt),
        "compile_id": "CTC-" + _hash([sorted(view_outputs), len(ordered)]),
    }
    return {"prompt": prompt, "receipt": receipt}


def validate_composed_output(comp: Mapping[str, Any],
                             known_view_thesis_ids: set[str]) -> list[str]:
    """Composed output passes the same discipline as base output. Returns
    violations (empty = valid)."""
    errs: list[str] = []
    for t in comp.get("composed_theses", []):
        tid = t.get("thesis_id")
        for ref in t.get("built_on", []):
            if _RANGE_CITE.search(str(ref)):
                errs.append(f"{tid}: range-shorthand lineage cite {ref!r} — "
                            "exact ids required")
            elif str(ref) not in known_view_thesis_ids:
                # fresh-eyes finding #3 (2026-07-15): this was substring
                # containment (`k in str(ref)`), so "...-T1" false-matched
                # "...-T10" — exact-id resolution only, no shorthand.
                errs.append(f"{tid}: built_on id does not resolve: {ref!r}")
        statement = (t.get("statement") or "").lower()
        for term in ROW_ADJUDICATION_TERMS:
            if term in statement:
                errs.append(f"{tid}: requirement-row adjudication language "
                            f"({term!r}) — evidence may be a candidate, never "
                            "a satisfaction/failure decision")
        errs += [f"{tid}: forbidden conclusion field: {p}"
                 for p in _find_forbidden(t)]
    for c in comp.get("conflicts", []):
        if not c.get("what_would_decide_it") or not c.get("question"):
            errs.append("conflict object missing what_would_decide_it/question "
                        "— conflicts must create investigable pressure")
    return errs


# mechanical repair rung (repair-ladder decision, DECISIONS.md 2026-07-13:
# "deterministic/mechanical then Flash-first targeted repair precedes any
# receipted Pro escalation"). Only the "tag-Tlo through tag-Thi" shape (both
# endpoints on the SAME view tag) is mechanically expandable; anything else
# stays ambiguous and falls through to validate_composed_output's REJECT.
_RANGE_ENDPOINTS = re.compile(
    r"^(?P<tag1>[\w:.]+)-T(?P<lo>\d+)\s*(?:through|to)\s*"
    r"(?:(?P<tag2>[\w:.]+)-)?T(?P<hi>\d+)$", re.IGNORECASE)


def expand_range_citations(output: Mapping[str, Any],
                           known_view_thesis_ids: set[str]
                           ) -> tuple[dict, list[dict]]:
    """Deep-copy `output`, mechanically expanding each `built_on` entry that
    matches the unambiguous range shape into its exact id list. Expansion
    fires ONLY when both endpoints parse to the SAME view tag and every
    intermediate id exists in `known_view_thesis_ids`; anything ambiguous
    (different tags, missing intermediates, unparseable) is left untouched —
    the validator still rejects it. Returns (repaired_output, repair_records)."""
    out = json.loads(json.dumps(dict(output)))
    repairs: list[dict] = []
    for t in out.get("composed_theses", []):
        built_on = list(t.get("built_on") or [])
        new_built_on: list[str] = []
        for ref in built_on:
            m = _RANGE_ENDPOINTS.match(str(ref).strip())
            expanded = None
            if m:
                tag1, tag2 = m.group("tag1"), m.group("tag2")
                lo, hi = int(m.group("lo")), int(m.group("hi"))
                if (tag2 is None or tag2 == tag1) and lo <= hi:
                    candidate = [f"{tag1}-T{i}" for i in range(lo, hi + 1)]
                    if all(cid in known_view_thesis_ids for cid in candidate):
                        expanded = candidate
            if expanded is not None:
                repairs.append({"thesis_id": t.get("thesis_id"),
                                "original": ref, "expanded_ids": expanded})
                for cid in expanded:
                    if cid not in new_built_on:
                        new_built_on.append(cid)
            elif ref not in new_built_on:
                new_built_on.append(ref)
        t["built_on"] = new_built_on
    return out, repairs


def build_citation_repair_prompt(errs: list[str],
                                 known_view_thesis_ids: set[str]) -> str:
    """Short targeted re-ask for citation errors the mechanical rung could
    not resolve: quotes the exact validator errors, lists every citable id,
    and asks for the SAME composed output with only `built_on` corrected."""
    return "\n\n".join([
        "Your composed output was rejected for lineage citation errors:",
        "\n".join(f"- {e}" for e in errs),
        "Valid citable view thesis ids (cite ONLY these, one exact id per "
        "reference — no ranges, no shorthand):",
        "\n".join(sorted(known_view_thesis_ids)),
        "Return the SAME composed output again, with only the `built_on` "
        "field on each composed thesis corrected to exact ids from the list "
        "above. Do not change statements, conflicts, apex_account, or "
        "prioritised_questions.",
    ])


def compile_zoom(question: Mapping[str, Any], *,
                 events: list[Mapping[str, Any]],
                 opportunity: Mapping[str, Any]) -> dict[str, Any]:
    """Profile 3: zoom_in. One question + only the records it cites;
    enumeration-mode ask (the reading-mode finding)."""
    cited = [e for e in events
             if e["event_id"] in set(question.get("event_ids") or [])]
    if not cited:
        raise ValueError("zoom_in requires at least one cited held record")
    prompt = "\n\n".join([
        invariant_core(opportunity, question["question"]),
        "Answer this ONE question from the held records below and nothing else. "
        "First enumerate what each record ESTABLISHES (every discrete fact, "
        "including trailing qualifiers), then answer.",
        "\n\n".join(_render_event(e) for e in cited),
        'Return STRICT JSON: {"facts_established_per_record": '
        '{"<event_id>": ["..."]}, "answer_from_held_record": "...", '
        '"what_it_cannot_establish": [...], '
        '"result": "answered|unchanged|needs_external_route"}',
    ])
    receipt = {
        "profile": "zoom_in", "recipe_version": RECIPE_VERSION,
        "question": question["question"],
        "included_event_ids": sorted(e["event_id"] for e in cited),
        "prompt_sha256_12": _hash(prompt),
        "compile_id": "CZI-" + _hash([question["question"],
                                      sorted(e["event_id"] for e in cited)]),
    }
    return {"prompt": prompt, "receipt": receipt}


def formation_plan(events: list[Mapping[str, Any]],
                   opportunity_buyer_id: Any = None) -> list[dict[str, Any]]:
    """The deterministic view-question plan for one supplier's formation pass:
    one buyer_relationship view per repeat buyer, plus the standard views.
    The controller admits each as a view-question; sequencing of composition
    and zoom-in follows from what the steps produce."""
    plan = []
    buyers: dict[Any, list] = {}
    for e in events:
        buyers.setdefault((e.get("buyer_id"), e.get("buyer")), []).append(e)
    # the tender's own buyer ALWAYS gets a view, even with a single held event
    # (live-verification finding: West Lothian's one PEF award went unexamined)
    for (bid, bname), evs in buyers.items():
        if opportunity_buyer_id is not None and bid == opportunity_buyer_id:
            plan.append({"kind": "buyer_relationship",
                         "params": {"buyer_id": bid, "label": str(bname)},
                         "question": (f"What does the relationship with {bname} — "
                                      "the buyer of THIS tender — establish?")})
    for (bid, bname), evs in sorted(buyers.items(), key=lambda kv: (-len(kv[1]), str(kv[0][1]))):
        if bid is not None and bid != opportunity_buyer_id and len(evs) >= 2:
            plan.append({"kind": "buyer_relationship",
                         "params": {"buyer_id": bid, "label": str(bname)},
                         "question": f"What does the relationship with {bname} establish?"})
    plan += [
        {"kind": "service_line", "params": {},
         "question": "What service lines do the held facts and similar titles establish?"},
        {"kind": "trajectory", "params": {},
         "question": "What is the temporal shape of the recorded appointments?"},
        {"kind": "housing_support_population", "params": {},
         "question": "What housing/accommodation-support capability is evidenced?"},
        {"kind": "requirement_gates", "params": {},
         "question": "For each requirement row, what held evidence bears on it and what route would decide it?"},
    ]
    return plan


# ---------------------------------------------------------------------------
# Formation sequencer (the controller half of Phase 3): consequence-driven,
# not a fixed script — each step's action is derived from what earlier steps
# produced. State is a plain dict the caller persists like any other
# investigation state; every decision is replayable.
# ---------------------------------------------------------------------------

def next_formation_action(fstate: Mapping[str, Any], *,
                          held_fact_event_ids: set | None = None) -> dict[str, Any]:
    """Decide the next formation step from produced state.

    fstate: {plan: [...view-questions...], completed_view_kinds_params: [...],
             view_outputs: {tag: output}, composition_output: {...}|None,
             zoom_results: [...]}.
    Returns {action, ...args} where action ∈ compile_view | compile_composition
    | compile_zoom | formation_complete.
    """
    plan = list(fstate.get("plan") or [])
    done = {json.dumps({"kind": p["kind"], "params": p.get("params") or {}},
                       sort_keys=True)
            for p in fstate.get("completed_plan_items") or []}
    for item in plan:
        key = json.dumps({"kind": item["kind"], "params": item.get("params") or {}},
                         sort_keys=True)
        if key not in done:
            return {"action": "compile_view", "view": item}
    if not fstate.get("composition_output"):
        if not fstate.get("view_outputs"):
            return {"action": "formation_complete",
                    "reason": "no views produced output"}
        return {"action": "compile_composition"}
    comp = fstate["composition_output"]
    answered = {json.dumps(q, sort_keys=True)
                for q in fstate.get("zoom_answered_questions") or []}
    for q in comp.get("prioritised_questions", []):
        ids = q.get("event_ids") or []
        held_route = q.get("route_suggestion") == "held_substrate" or (
            ids and len(ids) <= 3)
        if held_route and ids and held_fact_event_ids is not None and \
                not set(ids) & held_fact_event_ids:
            continue  # deterministically answerable: no held facts exist for
            # the cited events, so a zoom would confirm a tautology — external
        if held_route and ids and json.dumps(q, sort_keys=True) not in answered:
            return {"action": "compile_zoom", "question": q}
    return {"action": "formation_complete",
            "reason": ("all view-questions compiled, composition produced, and "
                       "no unanswered held-substrate question remains; remaining "
                       "questions need external routes (controller admits them "
                       "as thesis tests)")}


# ---------------------------------------------------------------------------
# Formation state (phase 3 pt 2): formation steps recorded as immutable
# appends on investigation_state["thesis_formation"], receipted like every
# other board write. Worker outputs are PROPOSALS: they enter state only
# through validation; a rejected output returns its defects for repair and
# writes nothing semantic.
# ---------------------------------------------------------------------------

def validate_view_output(output: Mapping[str, Any],
                         known_event_ids: set[str]) -> list[str]:
    """Bounded validation of one view call's proposal."""
    errs: list[str] = []
    theses = output.get("view_theses")
    if not isinstance(theses, list) or not theses:
        return ["view output has no view_theses — absence is a finding: if this "
                "view holds no relevant evidence, state what that absence "
                "establishes as a view thesis with empty supporting_event_ids"]
    for t in theses:
        tid = t.get("thesis_id") or "<missing id>"
        if not t.get("statement"):
            errs.append(f"{tid}: empty statement")
        for field in ("supporting_event_ids", "contrary_or_neutral_event_ids"):
            bad = set(t.get(field) or []) - known_event_ids
            if bad:
                errs.append(f"{tid}: {field} do not resolve: {sorted(bad)}")
        if "missing_evidence" not in t or "competing_interpretations" not in t:
            errs.append(f"{tid}: honest slots missing "
                        "(missing_evidence / competing_interpretations required)")
        # formation rule (contract §4.3, fresh-eyes finding #2): a live
        # alternative "where plausible", or an explicit stated reason there
        # isn't one — enforced at the worker's own output, not patched over
        # downstream at promotion.
        alts = t.get("competing_interpretations") or []
        live_alts = any(a.get("status") == "live" for a in alts)
        if not live_alts and not t.get("uniquely_explained_basis"):
            errs.append(f"{tid}: needs a live competing_interpretation or an "
                        "explicit uniquely_explained_basis (contract §4.3)")
        errs += [f"{tid}: forbidden conclusion field: {p}" for p in _find_forbidden(t)]
        statement = (t.get("statement") or "").lower()
        for term in ROW_ADJUDICATION_TERMS:
            if term in statement:
                errs.append(f"{tid}: requirement-row adjudication language ({term!r})")
    q = output.get("single_most_material_question") or {}
    if not q.get("question"):
        errs.append("view output missing single_most_material_question")
    bad_q = set(q.get("event_ids_it_concerns") or []) - known_event_ids
    if bad_q:
        errs.append(f"view question cites unknown events: {sorted(bad_q)}")
    return errs


def _formation(state: Mapping[str, Any]) -> dict[str, Any]:
    return dict(state.get("thesis_formation") or
                {"plan": [], "completed_plan_items": [], "view_outputs": {},
                 "composition_output": None, "zoom_answered_questions": [],
                 "zoom_results": [], "receipts": []})


def _append(state: Mapping[str, Any], formation: dict, receipt: dict) -> dict:
    new_state = json.loads(json.dumps(dict(state)))
    formation = json.loads(json.dumps(formation))
    formation["receipts"] = formation.get("receipts", []) + [receipt]
    new_state["thesis_formation"] = formation
    return new_state


def begin_formation(state: Mapping[str, Any], plan: list[Mapping[str, Any]],
                    revision: int) -> dict[str, Any]:
    f = _formation(state)
    if f.get("plan"):
        raise ValueError("formation already begun for this board state")
    f["plan"] = [dict(p) for p in plan]
    return _append(state, f, {
        "receipt_type": "formation_plan_admitted",
        "receipt_id": "TFP-" + _hash([len(plan), revision]),
        "view_questions": [p["question"] for p in plan],
        "revision": revision})


def record_view_output(state: Mapping[str, Any], view_item: Mapping[str, Any],
                       compile_receipt: Mapping[str, Any],
                       output: Mapping[str, Any], *,
                       known_event_ids: set[str], revision: int) -> dict[str, Any]:
    errs = validate_view_output(output, known_event_ids)
    if errs:
        raise ValueError("view output rejected: " + "; ".join(errs))
    f = _formation(state)
    tag = f'{view_item["kind"]}:{_hash([view_item.get("params") or {}], 8)}'
    # the compiler owns identity: canonicalize model-chosen thesis ids to be
    # globally unique across views (three buyer views all emit "...-T1")
    output = json.loads(json.dumps(dict(output)))
    variant = compile_receipt.get("variant", "base")
    for i, t in enumerate(output.get("view_theses", []), start=1):
        t["thesis_id"] = f"{tag}-T{i}"
        # fresh-eyes finding #5 (2026-07-15): thread the RECEIPT's variant
        # onto the thesis here, at record time, rather than trusting the
        # worker to echo render_variant back onto its own output.
        t["render_variant"] = variant
    f["completed_plan_items"] = f.get("completed_plan_items", []) + [dict(view_item)]
    f["view_outputs"] = {**f.get("view_outputs", {}), tag: output}
    return _append(state, f, {
        "receipt_type": "view_output_recorded",
        "receipt_id": "TVO-" + _hash([tag, revision]),
        "view_tag": tag, "compile_id": compile_receipt.get("compile_id"),
        "thesis_count": len(output.get("view_theses", [])),
        "revision": revision})


def record_composition(state: Mapping[str, Any],
                       compile_receipt: Mapping[str, Any],
                       output: Mapping[str, Any], *, revision: int) -> dict[str, Any]:
    f = _formation(state)
    known = {t.get("thesis_id") for v in f.get("view_outputs", {}).values()
             for t in v.get("view_theses", [])}
    errs = validate_composed_output(output, known)
    mechanical_repairs: list[dict] = []
    if errs:
        # mechanical rung of the repair ladder: try ONCE before failing the
        # whole composition (DECISIONS.md 2026-07-13). Never a silent fix —
        # the repair records ride in the receipt below.
        repaired, mechanical_repairs = expand_range_citations(output, known)
        errs = validate_composed_output(repaired, known)
        if errs:
            raise ValueError("composition rejected: " + "; ".join(errs))
        output = repaired
    f["composition_output"] = json.loads(json.dumps(dict(output)))
    receipt = {
        "receipt_type": "composition_recorded",
        "receipt_id": "TCO-" + _hash([compile_receipt.get("compile_id"), revision]),
        "compile_id": compile_receipt.get("compile_id"),
        "composed_count": len(output.get("composed_theses", [])),
        "conflict_count": len(output.get("conflicts", [])),
        "revision": revision}
    if mechanical_repairs:
        receipt["mechanical_repairs"] = mechanical_repairs
    return _append(state, f, receipt)


def record_zoom(state: Mapping[str, Any], question: Mapping[str, Any],
                compile_receipt: Mapping[str, Any],
                output: Mapping[str, Any], *, revision: int) -> dict[str, Any]:
    if output.get("result") not in ("answered", "unchanged", "needs_external_route"):
        raise ValueError(f"zoom output has invalid result: {output.get('result')}")
    f = _formation(state)
    f["zoom_results"] = f.get("zoom_results", []) + [json.loads(json.dumps(dict(output)))]
    f["zoom_answered_questions"] = f.get("zoom_answered_questions", []) + [dict(question)]
    return _append(state, f, {
        "receipt_type": "zoom_recorded",
        "receipt_id": "TZR-" + _hash([question.get("question"), revision]),
        "compile_id": compile_receipt.get("compile_id"),
        "result": output.get("result"),
        "revision": revision})


# ---------------------------------------------------------------------------
# Buyer formation views (buyer-first: same pattern as supplier formation —
# held CPV/appointment substrate first, theses, then wider search only for
# gaps). Renders are aggregate-shaped: computed headers + bounded exemplar
# lanes, never 294 raw rows and never model counting.
# ---------------------------------------------------------------------------

BUYER_VIEW_KINDS = {"buyer_category_history", "buyer_relevant_subset",
                    "buyer_reference_winners", "buyer_specification",
                    "buyer_temporal"}

# deterministic relevant-subset rule (provenance: phase-0 oracle receipt,
# buyer_subset_analysis_receipt.json)
_RELEVANT_KW = re.compile(
    r"care|support|housing|homeless|respite|mental|justice|offend|addiction|"
    r"recovery|advocacy|carer|disabilit|autism|substance|domestic abuse|refuge|"
    r"social work|day service|supported living|befriend|welfare|vulnerab", re.I)
_SERVICE_FAMILIES = {
    "respite_short_breaks": r"respite|short break",
    "care_at_home": r"care at home|home care",
    "disability": r"disabilit|autism|learning",
    "mental_health": r"mental",
    "addiction_recovery": r"alcohol|drug|addiction|substance|recovery",
    "housing_homelessness": r"housing|homeless|accommodation",
    "carers_advice": r"carer|advice|advocacy",
    "children_families": r"child|famil|young|pupil|school",
    "justice": r"justice|offend|criminal|forensic",
}


def _buyer_events(buyer_profile: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return list((buyer_profile.get("appointment_history_overall") or {})
                .get("events") or [])


def _relevant_subset(events: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [e for e in events
            if _RELEVANT_KW.search((e.get("title") or "") + " " + (e.get("description") or ""))
            or any(str(c).startswith("85") for c in (e.get("cpvs") or []))]


def compile_buyer_view(kind: str, *, question: str,
                       buyer_profile: Mapping[str, Any],
                       opportunity: Mapping[str, Any],
                       requirement_rows: list[Mapping[str, Any]] | None = None,
                       frozen_supplier_ids: list[int] | None = None,
                       exemplar_cap: int = 8) -> dict[str, Any]:
    """Profile: buyer view formation. Deterministic aggregate renders."""
    if kind not in BUYER_VIEW_KINDS:
        raise ValueError(f"unknown buyer view kind: {kind}")
    events = _buyer_events(buyer_profile)
    rel = _relevant_subset(events)
    frozen = {int(s) for s in (frozen_supplier_ids or [])}
    lines: list[str] = []
    basis: dict[str, Any] = {"rule": kind}

    if kind == "buyer_category_history":
        cat = buyer_profile.get("opportunity_category_history") or {}
        overall = buyer_profile.get("overall_award_history") or {}
        lines = [
            "COMPUTED CATEGORY FACTS (deterministic — interpret, never recount). "
            "Cite each by the HANDLE on its left, copied verbatim:",
            f"  CAT:exact_primary_8    := {(cat.get('exact_primary_8') or {}).get('award_count')}"
            "   (exact-primary CPV family awards)",
            f"  CAT:exact_additional_8 := {(cat.get('exact_additional_8') or {}).get('award_count')}"
            "   (exact-additional family awards)",
            f"  CAT:six_digit_family   := {(cat.get('six_digit_family_including_exact') or {}).get('award_count')}"
            "   (six-digit family awards)",
            f"  ALL:award_count        := {overall.get('award_count')}"
            f"   ({overall.get('distinct_suppliers')} distinct winners, "
            f"date coverage {overall.get('date_coverage')}; overall recorded awards)",
            f"  REL:keyword_subset     := {len(rel)} rows"
            "   (care/support keyword filter, deterministic, BROADER than this tender's CPV family)",
            "The question of WHY this exact-category history is empty (new service? "
            "different commissioner? reclassification? ingest gap?) is an "
            "interpretation with live alternatives — never a single conclusion."]
        basis["counts_source"] = "opportunity_category_history + overall_award_history"
    elif kind == "buyer_relevant_subset":
        fams = []
        for fam, pat in _SERVICE_FAMILIES.items():
            hits = [e for e in rel if re.search(pat, e.get("title") or "", re.I)]
            dates = sorted((e.get("award_date") or "")[:4] for e in hits if e.get("award_date"))
            fams.append((fam, hits, dates))
        lines = ["SERVICE-FAMILY CLUSTERS over the relevant subset "
                 f"(REL:keyword_subset := {len(rel)} rows; counts computed). "
                 "Cite a family by the FAM:<name> handle on its header (copied "
                 "verbatim), or cite specific award events by their AWE id:"]
        for fam, hits, dates in fams:
            span = f"{dates[0]}–{dates[-1]}" if dates else "n/a"
            lines.append(f"\n== FAM:{fam} := {len(hits)} award rows, {span} ==")
            for e in hits[:3]:
                lines.append(f'  {e.get("event_id")} {e.get("award_date")} '
                             f'"{(e.get("title") or "")[:90]}"'
                             + (f' value={e.get("value")}' if e.get("value") else ""))
        basis["families"] = {f: len(h) for f, h, _ in fams}
    elif kind == "buyer_reference_winners":
        by_supplier: dict[int, list] = {}
        for e in rel:
            sid = e.get("supplier_id")
            if sid is not None:
                by_supplier.setdefault(int(sid), []).append(e)
        repeat = {s: evs for s, evs in by_supplier.items() if len(evs) > 1}
        contenders = {s: evs for s, evs in by_supplier.items() if s in frozen}
        lines = [
            "WINNER COMPOSITION (computed; reference entities are context, NEVER "
            "contenders; winner-only history is observed behaviour, never "
            "preference). Cite a count by the HANDLE on its left, a specific "
            "contender by its AWE id:",
            f"  REF:distinct_winners  := {len(by_supplier)}   (distinct winners in relevant subset)",
            f"  REF:repeat_winners    := {len(repeat)}   (winners with more than one relevant award)",
            f"  REF:frozen_contenders := {len(contenders)}   (frozen contenders appearing in this buyer's history)",
        ]
        for s, evs in sorted(contenders.items()):
            lines.append(f"  contender supplier_id={s}: " + "; ".join(
                f'{e.get("event_id")} {e.get("award_date")} "{(e.get("title") or "")[:60]}"'
                for e in evs[:3]))
        basis["contender_overlap_ids"] = sorted(contenders)
    elif kind == "buyer_specification":
        lines = ["THE SPECIFICATION AS BUYER INTENT (what this buyer is asking "
                 "for, in its own rows — what service model, cohort and provider "
                 "shape does it anticipate?):"]
        for r in (requirement_rows or []):
            lines.append(f'- {r["row_id"]} {"MANDATORY" if r.get("mandatory") else "scored"} '
                         f'[{r.get("classification")}]: {r["text"][:200]}')
    elif kind == "buyer_temporal":
        by_year = {}
        for e in events:
            if e.get("award_date"):
                by_year[e["award_date"][:4]] = by_year.get(e["award_date"][:4], 0) + 1
        rel_by_year = {}
        for e in rel:
            if e.get("award_date"):
                rel_by_year[e["award_date"][:4]] = rel_by_year.get(e["award_date"][:4], 0) + 1
        lines = ["TEMPORAL SHAPE (computed; recording-coverage artefacts are a "
                 "live alternative to real behaviour change). Cite an individual "
                 "year by its token copied verbatim, e.g. YEARS(all): 2022:117 —",
                 "  YEARS(all) := " + " ".join(f"{y}:{n}" for y, n in sorted(by_year.items())),
                 "  YEARS(rel) := " + " ".join(f"{y}:{n}" for y, n in sorted(rel_by_year.items())),
                 "  # 'all' = every recorded award by year; 'rel' = care/support "
                 "keyword subset by year (broader than this tender's CPV family — "
                 "not category counts)"]

    core = invariant_core(opportunity, question)
    framing = ("You are examining ONE VIEW of the BUYER's held procurement "
               "record. Form bounded buyer theses (what the record establishes "
               "about how this buyer commissions), with live competing "
               "interpretations wherever the evidence does not uniquely explain "
               "— winner-only award history never establishes preference.")
    handle_note = (
        "CITATION HANDLES — supporting_event_ids and contrary_or_neutral_event_ids "
        "accept ONLY these, each copied VERBATIM (never the prose describing them):\n"
        "  - award events:      AWE-<n>\n"
        "  - requirement rows:  B-<hex>\n"
        "  - computed structures shown above: the CAT:* / ALL:* / REL:* / REF:* / "
        "FAM:* handles and the YEARS(all|rel): YYYY:N temporal tokens.\n"
        "A computed aggregate is cited by its handle, never by the words describing "
        "it. A thesis about a computed count (e.g. the overall or exact-category "
        "totals) has no award event to cite — it MUST cite the structure handle it "
        "rests on, never an empty list.")
    prompt = "\n\n".join([core, framing, "\n".join(lines), handle_note,
                          VIEW_OUTPUT_SCHEMA])
    receipt = {
        "profile": "buyer_view_formation", "recipe_version": RECIPE_VERSION,
        "view_kind": kind, "question": question, "membership_basis": basis,
        "relevant_subset_size": len(rel), "event_count": len(events),
        "prompt_sha256_12": _hash(prompt),
        "compile_id": "CBV-" + _hash([kind, question]),
    }
    return {"prompt": prompt, "receipt": receipt}


def buyer_formation_plan() -> list[dict[str, Any]]:
    """Buyer-first: these views run BEFORE supplier formation."""
    return [
        {"kind": "buyer_category_history", "params": {},
         "question": "What does the buyer's exact-category and overall recorded "
                     "history establish about why this tender exists?"},
        {"kind": "buyer_relevant_subset", "params": {},
         "question": "How does this buyer commission care/support services — "
                     "what service architecture does the record show?"},
        {"kind": "buyer_reference_winners", "params": {},
         "question": "What organisation shapes has this buyer demonstrably "
                     "appointed, and which frozen contenders has it appointed before?"},
        {"kind": "buyer_specification", "params": {},
         "question": "What service model, cohort and provider shape does this "
                     "specification anticipate?"},
        {"kind": "buyer_temporal", "params": {},
         "question": "What is the temporal shape of the buyer's recorded "
                     "commissioning, and what changed?"},
    ]


def compile_alignment(buyer_theses: list[Mapping[str, Any]],
                      supplier_theses: list[Mapping[str, Any]], *,
                      opportunity: Mapping[str, Any],
                      requirement_rows: list[Mapping[str, Any]],
                      supplier_name: str) -> dict[str, Any]:
    """Profile: buyer_relative alignment — buyer theses × spec × supplier theses
    → bounded alignment/tension/applicability theses. Never a rank, never a
    winner, never a weight the buyer would assign (contract §4.2 family 11)."""
    prompt = "\n\n".join([
        invariant_core(opportunity,
                       f"Where does {supplier_name}'s evidenced account align "
                       "with or sit in tension against what this buyer's record "
                       "and specification establish?"),
        "You hold two thesis networks over the SAME tender: the BUYER's (how "
        "they commission, what the spec anticipates) and one SUPPLIER's "
        "(what their record establishes). Form BOUNDED buyer-relative theses:\n"
        "- alignment: an evidenced supplier property matching an evidenced "
        "buyer pattern or spec expectation;\n"
        "- tension: an evidenced mismatch;\n"
        "- applicability: supplier evidence made more/less relevant by a buyer "
        "thesis.\n"
        "Each cites buyer thesis ids AND supplier thesis ids (exact ids). You "
        "may NEVER state how much weight the buyer will give an alignment, who "
        "wins, viability, or requirement satisfaction — those are later, "
        "separately authorised judgements.",
        "BUYER THESES:\n" + json.dumps(buyer_theses, indent=1, sort_keys=True),
        f"SUPPLIER THESES ({supplier_name}):\n"
        + json.dumps(supplier_theses, indent=1, sort_keys=True),
        "REQUIREMENT ROWS:\n" + "\n".join(
            f'- {r["row_id"]} {"MANDATORY" if r.get("mandatory") else "scored"}: '
            f'{r["text"][:150]}' for r in requirement_rows),
        'Return STRICT JSON: {"alignment_theses": [{"thesis_id": "AL-T<n>", '
        '"kind": "alignment|tension|applicability", "statement": "...", '
        '"buyer_thesis_ids": [...], "supplier_thesis_ids": [...], '
        '"requirement_row_ids": [...], '
        '"competing_interpretations": [{"statement": "...", "status": "live"}], '
        '"missing_evidence": [...]}]}',
    ])
    receipt = {
        "profile": "buyer_relative_alignment", "recipe_version": RECIPE_VERSION,
        "buyer_thesis_count": len(buyer_theses),
        "supplier_thesis_count": len(supplier_theses),
        "prompt_sha256_12": _hash(prompt),
        "compile_id": "CAL-" + _hash([supplier_name, len(buyer_theses),
                                      len(supplier_theses)]),
    }
    return {"prompt": prompt, "receipt": receipt}


def validate_alignment_output(out: Mapping[str, Any], *,
                              known_buyer_ids: set[str],
                              known_supplier_ids: set[str],
                              requirement_rows: list[Mapping[str, Any]]
                              ) -> list[str]:
    """Alignment output gets the same discipline as composition (live-run
    finding: AL-T5 cited rows that did not bear on its claim; AL-T6 was
    speculative — bounded checks here, materiality pruning at the critic).

    fresh-eyes finding #4 (2026-07-15): the row-relevance guard was a row
    COUNT cap only (<=3), never an actual relevance check, despite the
    docstring/comment claiming otherwise. `requirement_rows` (row_id + text)
    replaces the bare `known_row_ids` set so a real content-overlap check is
    possible against each cited row's own text.
    """
    row_text_by_id = {r["row_id"]: r.get("text", "") for r in requirement_rows}
    known_row_ids = set(row_text_by_id)
    errs: list[str] = []
    theses = out.get("alignment_theses")
    if not isinstance(theses, list) or not theses:
        return ["alignment output has no alignment_theses"]
    for t in theses:
        tid = t.get("thesis_id") or "<missing id>"
        if t.get("kind") not in ("alignment", "tension", "applicability"):
            errs.append(f"{tid}: invalid kind {t.get('kind')!r}")
        if not t.get("statement"):
            errs.append(f"{tid}: empty statement")
        if not t.get("buyer_thesis_ids") or not t.get("supplier_thesis_ids"):
            errs.append(f"{tid}: must cite exact ids on BOTH sides")
        for ref in t.get("buyer_thesis_ids") or []:
            if _RANGE_CITE.search(str(ref)):
                errs.append(f"{tid}: range-shorthand buyer cite {ref!r}")
            elif ref not in known_buyer_ids:
                errs.append(f"{tid}: buyer thesis id does not resolve: {ref!r}")
        for ref in t.get("supplier_thesis_ids") or []:
            if _RANGE_CITE.search(str(ref)):
                errs.append(f"{tid}: range-shorthand supplier cite {ref!r}")
            elif ref not in known_supplier_ids:
                errs.append(f"{tid}: supplier thesis id does not resolve: {ref!r}")
        rows = t.get("requirement_row_ids") or []
        bad_rows = set(rows) - known_row_ids
        if bad_rows:
            errs.append(f"{tid}: requirement rows do not resolve: {sorted(bad_rows)}")
        if rows:
            if len(rows) > 3:
                errs.append(f"{tid}: cites {len(rows)} rows — an alignment "
                            "thesis addresses at most a few named rows")
            # row-relevance guard (the AL-T5 defect class): a cited row's own
            # text must share at least one content term with the thesis
            # statement — a count cap alone lets an irrelevant row through.
            claim_tokens = _content_tokens(t.get("statement") or "")
            irrelevant = sorted(
                rid for rid in rows if rid in row_text_by_id
                and not (_content_tokens(row_text_by_id[rid]) & claim_tokens))
            if irrelevant:
                errs.append(f"{tid}: cited row(s) {irrelevant} share no content "
                            "term with the thesis statement — row does not "
                            "bear on this claim")
        statement = (t.get("statement") or "").lower()
        for term in ROW_ADJUDICATION_TERMS:
            if term in statement:
                errs.append(f"{tid}: requirement-row adjudication language ({term!r})")
        errs += [f"{tid}: forbidden conclusion field: {p}" for p in _find_forbidden(t)]
        if "missing_evidence" not in t or "competing_interpretations" not in t:
            errs.append(f"{tid}: honest slots missing")
    return errs


def append_learning_ledger(path, entry: Mapping[str, Any]) -> None:
    """Track-13 learning ledger: one JSONL line per judged variant observation
    (variant, view_kind, unique_theses, error_catches, discipline_slips,
    surviving_thesis_ids as they become known). Append-only."""
    import pathlib
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as fh:
        fh.write(json.dumps(dict(entry), sort_keys=True) + "\n")

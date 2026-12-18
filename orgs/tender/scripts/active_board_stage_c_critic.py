#!/usr/bin/env python3
"""Stage C semantic critic — contract §5.1 critic triggers + §6.4 readiness condition 7.

Authority separation (contract §5.1, binding): "The critic tests competing
explanations and evidence/coverage asymmetry; it does not decide the transition."
This module never edits a thesis and never chooses a verdict on the transition's
behalf — it only (a) decides whether a critic is REQUIRED (`critic_predicate`,
pure), (b) builds a bounded, content-hashed packet for a different-family model
to challenge the proposal (`build_critic_packet`), (c) validates that model's
strict-JSON output contract, and (d) mints an append-only
`stage_c_critic_receipt.v1`. The GATE that refuses admission of an undispositioned
material challenge lives in `active_board_stage_c_thesis_admission.
apply_thesis_transition` (`validate_critic_gate` here is the pure predicate the
gate calls) — this module supplies evidence for that gate, never the ruling.

Receipt-coverage model (locked): a critic receipt is minted for EVERY admission
and EVERY applied transition, not only when `critic_predicate` fires — readiness
condition 7 (`active_board_stage_c_thesis_readiness.py`, not edited by this
slice) counts every supplier whose provenance carries an admission/transition/
external-plan receipt and fails any of them lacking ANY critic receipt, with no
"where required" filter. A non-triggering event mints a deterministic
`verdict: "not_required"` receipt (no model call, `model`/`prompt_sha256` null);
a triggering event mints the full model-called flow.

Two-layer shape (thesis-compiler convention, `active_board_stage_c_thesis_
compiler.py`): `build_critic_packet` is a PURE deterministic builder (no model
call, fully unit-testable) returning `{"prompt", "receipt", ...}` with a content
hash (`prompt_sha256`) over a canonical packet subset that EXCLUDES the critic
receipt and `critic_challenge_dispositions` themselves — so attaching either to
a proposal can never invalidate its own hash binding (fresh-eyes repair F4).
`run_critic` is the thin, model-calling caller (D9: tests monkeypatch this
module's `call_critic`/`flash_json`, never a live call in acceptance).

NOTE on scope (worker dissent, see worker report): the brief names
`active_board_stage_c_postures.py` as the T2 (`precise_exclusion`) hook site.
That file (read before this module was written) holds material-gap/downstream-
question contracts only — no posture-transition concept exists there. The real
`precise_exclusion` vocabulary lives in `active_board_stage_c_propagation.py`
(`RESEARCH_POSTURES`, `_derive_posture`), which is explicitly OUT of this
slice's allowed-edit scope and whose own docstring states "`precise_exclusion`
is never assigned here". Per the brief's own T2 clause ("at the thesis seam T2
is structurally not-computable today; document this... never silently"), T2 is
implemented here as a self-contained deterministic check over an OPTIONAL
`posture_proposal` argument to `critic_predicate` — there is no real production
call site for it yet in this codebase; it is exercised directly (predicate
calls / tests) until a posture-transition proposal shape and its own call site
are built. Neither `active_board_stage_c_postures.py` nor
`active_board_stage_c_propagation.py` is touched by this slice.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[3] / "kernel"))
from flash_json import flash_json  # noqa: E402

CRITIC_RECEIPT_V1 = "stage_c_critic_receipt.v1"
CRITIC_RECEIPT_TYPE = "stage_c_critic_receipt"
DEFAULT_CRITIC_MODEL = os.environ.get("TENDER_STAGE_C_CRITIC_MODEL", "z-ai/glm-5.2")

# ---------------------------------------------------------------------------
# D1 — trigger predicate
# ---------------------------------------------------------------------------

_ROW_ID_RE = re.compile(r"B-[0-9a-f]{12}")

# T1 fallback families (contract-honest stopgap for the known prose-trap gap
# until the formation-prompt fix lands — brief §D1 T1 repair note).
_T1_STATEMENT_PARSED_FAMILIES = {"requirement_relative_scope", "capability_scope"}

# A "negative/contradicted bearing": only a typed negative transition kind or
# an explicit contradicted/challenged epistemic status counts — statement-level
# negation is never inferred (brief §D1 T1 repair note, verbatim bar).
NEGATIVE_TRANSITION_KINDS = {"weakened"}
NEGATIVE_EPISTEMIC_STATUSES = {"challenged", "weakened"}

# T3: a thesis is "comparative" if its family is one of these, or it carries an
# explicit non-empty comparative cohort (brief §D1 T3).
COMPARATIVE_FAMILIES = {"field_topology", "buyer_relative_alignment"}


def _hash(value: Any, length: int = 20) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def _malformed(successor_thesis: Any) -> bool:
    """[F3 repair] An EMPTY structured list/block on a well-formed thesis is
    "present, no trigger" — never trips this. This fires only when a WHOLE
    expected block (`thesis`, `applicability_boundary`, successor status) is
    missing or malformed."""
    if not isinstance(successor_thesis, Mapping):
        return True
    thesis = successor_thesis.get("thesis")
    if not isinstance(thesis, Mapping):
        return True
    if not isinstance(thesis.get("applicability_boundary"), Mapping):
        return True
    status = successor_thesis.get("epistemic_status")
    if not isinstance(status, str) or not status.strip():
        return True
    return False


def state_subject_ref(state: Mapping[str, Any]) -> dict[str, Any]:
    """Every board_understanding in one supplier's (or buyer's) investigation
    state shares the same subject by construction (per-supplier lab exports,
    `active_board_stage_c_field_projection.py` docstring) — read it off the
    first understanding that carries one rather than threading a new parameter
    through the locked `admit_thesis_test`/`apply_thesis_transition`
    signatures. Empty state (no understandings yet) returns `{}`; the receipt
    then carries neither id (an edge case never hit by a promoted-then-admitted
    board in the real fixtures — see acceptance test 3)."""
    for u in state.get("board_understandings") or []:
        subjects = u.get("subjects")
        if not isinstance(subjects, Mapping):
            continue
        if "supplier_id" in subjects:
            try:
                return {"supplier_id": int(subjects["supplier_id"])}
            except (TypeError, ValueError):
                continue
        if "buyer_id" in subjects:
            return {"buyer_id": subjects["buyer_id"]}
    return {}


def _predecessor(successor_thesis: Any, state: Mapping[str, Any]) -> dict[str, Any] | None:
    if not isinstance(successor_thesis, Mapping):
        return None
    pid = successor_thesis.get("supersedes_understanding_id")
    if not pid:
        return None
    for u in state.get("board_understandings") or []:
        if u.get("understanding_id") == pid:
            return u
    return None


def _t1_mandatory_negative(proposal: Mapping[str, Any],
                           successor_thesis: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
    thesis = successor_thesis["thesis"]
    boundary = thesis.get("applicability_boundary") or {}
    row_ids = list(boundary.get("requirement_row_ids") or [])
    basis = "structured" if row_ids else None
    if not row_ids and thesis.get("family") in _T1_STATEMENT_PARSED_FAMILIES:
        text = " ".join(
            [str(successor_thesis.get("statement") or "")]
            + [str(v) for v in (successor_thesis.get("subjects") or {}).values()])
        found = sorted(set(_ROW_ID_RE.findall(text)))
        if found:
            row_ids, basis = found, "statement_parsed"
    if not row_ids:
        return False, {"basis": None, "requirement_row_ids": []}
    negative = (
        successor_thesis.get("epistemic_status") in NEGATIVE_EPISTEMIC_STATUSES
        or ((proposal or {}).get("transition") or {}).get("kind") in NEGATIVE_TRANSITION_KINDS
    )
    return negative, {"basis": basis, "requirement_row_ids": row_ids,
                      "negative_bearing": negative}


def _t2_precise_blocker(posture_proposal: Mapping[str, Any] | None) -> tuple[bool, dict[str, Any]]:
    """POSTURE seam, not the thesis seam (brief §D1 T2 repair note) — see this
    module's docstring for why this is a self-contained optional-argument check
    with no production call site yet, never a silent no-op."""
    if not isinstance(posture_proposal, Mapping):
        return False, {"reachable": False,
                       "reason": "no posture_proposal supplied — T2 has no wired "
                                 "production call site in this codebase yet "
                                 "(named limitation, brief §D1 T2)"}
    fires = posture_proposal.get("target_posture") == "precise_exclusion"
    return fires, {"reachable": True, "target_posture": posture_proposal.get("target_posture")}


def _t3_supported_comparative(successor_thesis: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
    thesis = successor_thesis["thesis"]
    family = thesis.get("family")
    cohort = thesis.get("comparative_cohort") or []
    is_comparative = family in COMPARATIVE_FAMILIES or bool(cohort)
    fires = is_comparative and successor_thesis.get("epistemic_status") == "supported"
    return fires, {"family": family, "is_comparative": is_comparative,
                  "comparative_cohort": list(cohort)}


def _t4_readiness_material(proposal: Mapping[str, Any], successor_thesis: Mapping[str, Any],
                           predecessor: Mapping[str, Any] | None,
                           state: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
    material_effect = successor_thesis.get("material_effect")
    now_supported = successor_thesis.get("epistemic_status") == "supported"
    was_supported = bool(predecessor) and predecessor.get("epistemic_status") == "supported"
    moved_supported_material = bool((now_supported or was_supported) and material_effect)

    closed_ids = sorted(set((proposal or {}).get("answers_question_ids") or []))
    by_qid = {q.get("question_id"): q for q in state.get("open_questions") or []}
    # No requirement-row materiality is wired to question objects at this seam
    # (that contract lives in active_board_stage_c_postures.py's material-gap
    # objects, out of scope for this slice) — `gate_decisive` is the closest
    # available proxy for "linked to a mandatory coordinate" until that wiring
    # lands; named limitation, receipted in basis below.
    mandatory_closed = sorted(
        qid for qid in closed_ids if (by_qid.get(qid) or {}).get("gate_decisive"))

    fires = moved_supported_material or bool(mandatory_closed)
    return fires, {
        "moved_supported_with_material_effect": moved_supported_material,
        "material_effect": material_effect,
        "now_supported": now_supported, "was_supported": was_supported,
        "mandatory_closed_question_ids": mandatory_closed,
        "limitation": "mandatory-coordinate linkage approximated via open_questions "
                      "gate_decisive; no requirement-row materiality wiring at this seam",
    }


def _t5_source_conflict(proposal: Mapping[str, Any],
                        successor_thesis: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
    contrary = successor_thesis.get("contrary_evidence_ids") or []
    disposed = bool((proposal or {}).get("contrary_evidence_disposition"))
    fires = bool(contrary) and not disposed
    return fires, {
        "contrary_evidence_ids": sorted(contrary), "disposed": disposed,
        "limitation": "source-version conflict detection requires MEU source data "
                      "not carried on theses at this seam; this checks only "
                      "contrary_evidence_ids presence/disposition (partial, per brief)",
    }


def _t6_high_impact_supersession(predecessor: Mapping[str, Any] | None) -> tuple[bool, dict[str, Any]]:
    fires = bool(predecessor) and predecessor.get("epistemic_status") == "supported"
    return fires, {
        "predecessor_understanding_id": (predecessor or {}).get("understanding_id"),
        "predecessor_status": (predecessor or {}).get("epistemic_status"),
    }


def critic_predicate(proposal: Mapping[str, Any] | None,
                     successor_thesis: Mapping[str, Any] | None,
                     state: Mapping[str, Any], *,
                     posture_proposal: Mapping[str, Any] | None = None,
                     ) -> tuple[bool, list[str], dict[str, Any]]:
    """Deterministic critic-required predicate over the six contract §5.1
    triggers. `proposal=None` is the promotion path (brief §D1 [F3 repair]):
    a fresh promotion has no transition, so this returns False deterministically
    without inspecting `successor_thesis`/`state` at all."""
    if proposal is None:
        return False, [], {"path": "promotion_no_transition"}

    if _malformed(successor_thesis):
        return True, ["malformed_input"], {
            "reason": "successor thesis/applicability_boundary/epistemic_status "
                      "block missing or malformed",
        }

    predecessor = _predecessor(successor_thesis, state)
    trigger_ids: list[str] = []
    basis: dict[str, Any] = {}

    t1_fired, t1_basis = _t1_mandatory_negative(proposal, successor_thesis)
    basis["T1_mandatory_negative"] = t1_basis
    if t1_fired:
        trigger_ids.append("T1_mandatory_negative")

    t2_fired, t2_basis = _t2_precise_blocker(posture_proposal)
    basis["T2_precise_blocker"] = t2_basis
    if t2_fired:
        trigger_ids.append("T2_precise_blocker")

    t3_fired, t3_basis = _t3_supported_comparative(successor_thesis)
    basis["T3_supported_comparative"] = t3_basis
    if t3_fired:
        trigger_ids.append("T3_supported_comparative")

    t4_fired, t4_basis = _t4_readiness_material(proposal, successor_thesis, predecessor, state)
    basis["T4_readiness_material"] = t4_basis
    if t4_fired:
        trigger_ids.append("T4_readiness_material")

    t5_fired, t5_basis = _t5_source_conflict(proposal, successor_thesis)
    basis["T5_source_conflict"] = t5_basis
    if t5_fired:
        trigger_ids.append("T5_source_conflict")

    t6_fired, t6_basis = _t6_high_impact_supersession(predecessor)
    basis["T6_high_impact_supersession"] = t6_basis
    if t6_fired:
        trigger_ids.append("T6_high_impact_supersession")

    return bool(trigger_ids), trigger_ids, basis


# ---------------------------------------------------------------------------
# D3/D4 — bounded packet + output contract
# ---------------------------------------------------------------------------

CRITIC_INSTRUCTIONS = (
    "You are the Stage C SEMANTIC CRITIC on a UK public-tender board's thesis "
    "transition. Authority separation (binding): you test competing explanations "
    "and evidence/coverage asymmetry; you do NOT decide the transition, you do "
    "NOT rank, and you carry no viability/ICP/Stage-D vocabulary. A "
    "material_challenge verdict does not veto anything by itself — the proposer "
    "answers each challenge on the record afterward, and a fully-answered "
    "material_challenge still admits.\n\n"
    "You are shown the predecessor thesis (if any) and the proposed successor "
    "verbatim, the literal text of the cited evidence, the successor's own "
    "listed competing interpretations, the linked question(s), the trigger(s) "
    "that made a critic mandatory here, and — where relevant — the comparative "
    "cohort's coverage states.\n\n"
    "Rule: 'researched vs unknown' coverage asymmetry between suppliers is "
    "something you may FLAG as an asymmetry; you must never treat it as "
    "evidence of a difference in capability, fit, or preference (contract §7 "
    "invalid-inference list applies to your own output).\n\n"
    "You MUST engage EVERY listed competing interpretation (restate it or "
    "extend it) before concluding the proposal excludes it. An empty "
    "competing_explanations list with verdict material_challenge is invalid.\n\n"
    "Return STRICT JSON only:\n"
    '{"competing_explanations": [{"statement": str, "evidence_basis": str, '
    '"why_proposal_does_not_exclude_it": str}], '
    '"coverage_asymmetry": [{"claim_span": str, "asymmetry": str}], '
    '"overclaims": [{"offending_text": str, "why_unsupported": str}], '
    '"underclaims": [{"what_was_lost": str, "evidence_basis": str}], '
    '"verdict": "no_material_challenge" | "material_challenge"}'
)


def _canonical_packet(proposal: Mapping[str, Any] | None,
                      successor_thesis: Mapping[str, Any],
                      predecessor_thesis: Mapping[str, Any] | None,
                      evidence_units: Mapping[str, Any],
                      trigger_ids: Sequence[str],
                      cohort_coverage: Mapping[str, Any]) -> dict[str, Any]:
    """[F4 repair] EXACTLY the D3 fields, sort_keys-serialized — excludes the
    critic receipt and `critic_challenge_dispositions` themselves, so attaching
    either to a proposal can never change this packet's hash."""
    return {
        "predecessor": ({
            "understanding_id": predecessor_thesis.get("understanding_id"),
            "statement": predecessor_thesis.get("statement"),
            "thesis": predecessor_thesis.get("thesis"),
        } if predecessor_thesis else None),
        "successor": {
            "understanding_id": successor_thesis.get("understanding_id"),
            "statement": successor_thesis.get("statement"),
            "thesis": successor_thesis.get("thesis"),
        },
        "cited_evidence": [
            {"evidence_id": eid, "text": text}
            for eid, text in sorted((evidence_units or {}).items())
        ],
        "competing_interpretations": list(
            ((successor_thesis.get("thesis") or {}).get("competing_interpretations")) or []),
        "linked_question_ids": sorted(set((proposal or {}).get("answers_question_ids") or [])),
        "trigger_ids": sorted(trigger_ids or []),
        "comparative_cohort_coverage": dict(cohort_coverage or {}),
    }


def _prompt_sha256(canonical_packet: Mapping[str, Any]) -> str:
    raw = json.dumps(canonical_packet, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def canonical_packet_for_gate(proposal: Mapping[str, Any] | None,
                              successor_thesis: Mapping[str, Any],
                              state: Mapping[str, Any]) -> dict[str, Any]:
    """The GATE's re-derivation (brief [F4 repair]): recomputes trigger_ids
    fresh from `critic_predicate` (never trusts a stored value) and reads
    `evidence_units`/`cohort_coverage` back off the proposal itself — so the
    packet is fully derivable from (proposal, successor_thesis, state) alone,
    exactly like the build-time call, and unaffected by anything the proposer
    later attaches (`critic_receipt`, `critic_challenge_dispositions`)."""
    _, trigger_ids, _ = critic_predicate(proposal, successor_thesis, state)
    predecessor = _predecessor(successor_thesis, state)
    evidence_units = (proposal or {}).get("critic_evidence_units") or {}
    cohort_coverage = (proposal or {}).get("critic_cohort_coverage") or {}
    return _canonical_packet(proposal, successor_thesis, predecessor, evidence_units,
                             trigger_ids, cohort_coverage)


def build_critic_packet(proposal: Mapping[str, Any] | None,
                        successor_thesis: Mapping[str, Any],
                        state: Mapping[str, Any], *,
                        evidence_units: Mapping[str, Any] | None = None,
                        cohort_coverage: Mapping[str, Any] | None = None,
                        posture_proposal: Mapping[str, Any] | None = None,
                        ) -> dict[str, Any]:
    """D2 pure builder: no model call. `evidence_units`/`cohort_coverage` fall
    back to whatever the proposal itself already carries under
    `critic_evidence_units`/`critic_cohort_coverage` — the same fields the gate
    reads at apply-time (`canonical_packet_for_gate`), so build-time and
    apply-time packets are byte-identical for an unmodified proposal."""
    required, trigger_ids, predicate_basis = critic_predicate(
        proposal, successor_thesis, state, posture_proposal=posture_proposal)
    predecessor = _predecessor(successor_thesis, state)
    resolved_evidence = evidence_units if evidence_units is not None \
        else (proposal or {}).get("critic_evidence_units") or {}
    resolved_cohort = cohort_coverage if cohort_coverage is not None \
        else (proposal or {}).get("critic_cohort_coverage") or {}
    canonical_packet = _canonical_packet(
        proposal, successor_thesis, predecessor, resolved_evidence, trigger_ids, resolved_cohort)
    prompt_sha256 = _prompt_sha256(canonical_packet)
    prompt = "\n\n".join([
        CRITIC_INSTRUCTIONS,
        f"TRIGGERS: {sorted(trigger_ids)}",
        "PACKET:",
        json.dumps(canonical_packet, indent=1, sort_keys=True, ensure_ascii=False),
    ])
    return {
        "prompt": prompt,
        "canonical_packet": canonical_packet,
        "prompt_sha256": prompt_sha256,
        "required": required,
        "trigger_ids": trigger_ids,
        "predicate_basis": predicate_basis,
        "receipt": {
            "profile": "stage_c_critic",
            "prompt_sha256": prompt_sha256,
            "trigger_ids": sorted(trigger_ids),
        },
    }


_DEGENERATE_RE = re.compile(r"^\.{2,}$|^(.)\1{2,}$")


def _is_degenerate(value: Any) -> bool:
    """glm-5.x is known to satisfy strict json_object mode with a placeholder
    like '...' in a long free-text field (kernel/flash_json.py docstring) —
    `require_key` alone only protects the top-level `verdict` string, never a
    list field, hence this separate walk (brief §D2 [F6]).

    List-valued fields (e.g. supporting_ids / evidence_ids) are degenerate only
    when empty or when they contain a degenerate element — a populated list of
    substantive id strings is valid.  The earlier `not isinstance(value, str)`
    short-circuit wrongly rejected every list field regardless of content."""
    if isinstance(value, list):
        return not value or any(_is_degenerate(item) for item in value)
    if not isinstance(value, str):
        return True
    text = value.strip()
    if not text:
        return True
    return bool(_DEGENERATE_RE.match(text))


def validate_critic_output(out: Any) -> list[str]:
    """D4 strict output-contract validator (schema + non-placeholder check)."""
    if not isinstance(out, Mapping):
        return ["critic output is not an object"]
    errs: list[str] = []
    verdict = out.get("verdict")
    if verdict not in ("no_material_challenge", "material_challenge"):
        errs.append(f"invalid verdict: {verdict!r}")
    for key in ("competing_explanations", "coverage_asymmetry", "overclaims", "underclaims"):
        val = out.get(key)
        if not isinstance(val, list):
            errs.append(f"{key} must be a list")
            continue
        for i, item in enumerate(val):
            if not isinstance(item, Mapping):
                errs.append(f"{key}[{i}] must be an object")
                continue
            for field, v in item.items():
                if _is_degenerate(v):
                    errs.append(f"{key}[{i}].{field} is empty or a placeholder value")
    if verdict == "material_challenge" and not out.get("competing_explanations"):
        errs.append("material_challenge verdict requires non-empty competing_explanations "
                    "(the critic must engage a competing interpretation, not just assert one)")
    return errs


# ---------------------------------------------------------------------------
# D2 — thin, model-calling caller
# ---------------------------------------------------------------------------

def call_critic(prompt: str, *, model: str | None = None) -> tuple[dict | None, str | None]:
    """`require_key="verdict"` catches an empty/degenerate verdict string;
    `validate_critic_output` catches everything `require_key` cannot (list
    fields) — brief §D2 [F6]."""
    use_model = model or DEFAULT_CRITIC_MODEL
    out = flash_json(prompt, model=use_model, temperature=0.0, attempts=2,
                     require_key="verdict", min_chars=3, stage="stage_c_critic")
    if not isinstance(out, Mapping) or out.get("error"):
        return None, (out.get("error") if isinstance(out, Mapping) else "non-object response")
    errs = validate_critic_output(out)
    if errs:
        return None, "critic output contract violated: " + "; ".join(errs)
    return dict(out), None


# ---------------------------------------------------------------------------
# D5 — receipt mint
# ---------------------------------------------------------------------------

def build_critic_receipt(*, admission_or_transition_id: Any, revision: int, verdict: str,
                         trigger_ids: Sequence[str], basis: Mapping[str, Any],
                         model: str | None = None, prompt_sha256: str | None = None,
                         challenge_lists: Mapping[str, Any] | None = None,
                         error: str | None = None,
                         supplier_id: Any = None, buyer_id: Any = None,
                         projection_hash: str | None = None,
                         created_at: str | None = None) -> dict[str, Any]:
    """`supplier_id` is always an int (matching readiness condition 7's
    `int(sid)` comparison); buyer/alignment receipts carry `buyer_id` and MUST
    NOT set `supplier_id` — mutually exclusive (brief §D5)."""
    if supplier_id is not None and buyer_id is not None:
        raise ValueError("critic receipt cannot carry both supplier_id and buyer_id")
    receipt: dict[str, Any] = {
        "receipt_type": CRITIC_RECEIPT_TYPE,
        "contract_version": CRITIC_RECEIPT_V1,
        # verdict is in the id tuple so a call_failed receipt and a later
        # successful retry on the same proposal/revision mint distinct ids
        # (worker DISSENT #3, adjudicated 2026-07-16 — D5 amendment).
        "receipt_id": "CTR-" + _hash([admission_or_transition_id, revision,
                                      prompt_sha256 or "deterministic", verdict]),
        "trigger_ids": sorted(trigger_ids or []),
        "basis": dict(basis or {}),
        "model": model,
        "prompt_sha256": prompt_sha256,
        "verdict": verdict,
        "revision": revision,
        "projection_hash": projection_hash,
        "created_at": created_at,
    }
    if supplier_id is not None:
        receipt["supplier_id"] = int(supplier_id)
    if buyer_id is not None:
        receipt["buyer_id"] = buyer_id
    challenge_lists = challenge_lists or {}
    for key in ("competing_explanations", "coverage_asymmetry", "overclaims", "underclaims"):
        receipt[key] = list(challenge_lists.get(key) or [])
    if error is not None:
        receipt["error"] = error
    return receipt


def not_required_receipt(*, admission_or_transition_id: Any, revision: int,
                         trigger_ids: Sequence[str] | None = None,
                         basis: Mapping[str, Any] | None = None,
                         supplier_id: Any = None, buyer_id: Any = None,
                         projection_hash: str | None = None,
                         created_at: str | None = None) -> dict[str, Any]:
    """D0 deterministic-coverage receipt: no model/prompt fields, no challenge
    lists (empty)."""
    return build_critic_receipt(
        admission_or_transition_id=admission_or_transition_id, revision=revision,
        verdict="not_required", trigger_ids=trigger_ids or [], basis=basis or {},
        model=None, prompt_sha256=None, supplier_id=supplier_id, buyer_id=buyer_id,
        projection_hash=projection_hash, created_at=created_at)


def run_critic(proposal: Mapping[str, Any] | None, successor_thesis: Mapping[str, Any] | None,
              state: Mapping[str, Any], *, admission_or_transition_id: Any, revision: int,
              evidence_units: Mapping[str, Any] | None = None,
              cohort_coverage: Mapping[str, Any] | None = None,
              posture_proposal: Mapping[str, Any] | None = None,
              model: str | None = None, projection_hash: str | None = None,
              created_at: str | None = None) -> dict[str, Any]:
    """The full D0/D2 flow for ONE admission or applied transition: computes the
    predicate; mints a deterministic `not_required` receipt with no model call
    if it does not fire; otherwise builds the packet and calls the model,
    minting either a full challenge receipt or (D2 [F6]) a `call_failed`
    receipt on error/exhausted attempts — the failure lands on the record and
    is retryable, and never satisfies the D6 gate. Intended to run BEFORE a
    transition proposal is submitted to `apply_thesis_transition` (no
    orchestrator wiring in this slice — see worker report non-goals): the
    caller attaches the returned receipt to the proposal as
    `proposal["critic_receipt"]` alongside `critic_challenge_dispositions`."""
    ref = state_subject_ref(state)
    required, trigger_ids, predicate_basis = critic_predicate(
        proposal, successor_thesis, state, posture_proposal=posture_proposal)
    if not required:
        return not_required_receipt(
            admission_or_transition_id=admission_or_transition_id, revision=revision,
            trigger_ids=[], basis=predicate_basis, projection_hash=projection_hash,
            created_at=created_at, **ref)

    packet = build_critic_packet(
        proposal, successor_thesis, state, evidence_units=evidence_units,
        cohort_coverage=cohort_coverage, posture_proposal=posture_proposal)
    use_model = model or DEFAULT_CRITIC_MODEL
    out, err = call_critic(packet["prompt"], model=use_model)
    if out is None:
        return build_critic_receipt(
            admission_or_transition_id=admission_or_transition_id, revision=revision,
            verdict="call_failed", trigger_ids=trigger_ids, basis=predicate_basis,
            model=use_model, prompt_sha256=packet["prompt_sha256"], error=err,
            projection_hash=projection_hash, created_at=created_at, **ref)
    return build_critic_receipt(
        admission_or_transition_id=admission_or_transition_id, revision=revision,
        verdict=out["verdict"], trigger_ids=trigger_ids, basis=predicate_basis,
        model=use_model, prompt_sha256=packet["prompt_sha256"], challenge_lists=out,
        projection_hash=projection_hash, created_at=created_at, **ref)


# ---------------------------------------------------------------------------
# D6 — gate predicate (called from apply_thesis_transition's errs block)
# ---------------------------------------------------------------------------

def _material_challenge_items(receipt: Mapping[str, Any]) -> list[tuple[str, int]]:
    items: list[tuple[str, int]] = []
    for item_type in ("competing_explanations", "overclaims"):
        for i, _ in enumerate(receipt.get(item_type) or []):
            items.append((item_type, i))
    return items


def validate_critic_gate(proposal: Mapping[str, Any] | None,
                         successor_thesis: Mapping[str, Any],
                         state: Mapping[str, Any]) -> list[str]:
    """D6: the proposal must carry (a) a critic receipt bound to THIS proposal
    and (b) one explicit disposition per material-challenge item. Returns error
    strings (empty = admit). Never mutates anything and never itself decides
    the transition — only whether the record is complete enough to admit it."""
    errs: list[str] = []
    attached = (proposal or {}).get("critic_receipt")
    if not isinstance(attached, Mapping):
        return ["critic-required transition carries no critic_receipt"]
    if attached.get("receipt_type") != CRITIC_RECEIPT_TYPE:
        errs.append("critic_receipt is not a stage_c_critic_receipt")
    if attached.get("verdict") == "call_failed":
        errs.append(f"critic call failed on record, cannot satisfy the gate: "
                    f"{attached.get('error')}")

    expected_hash = _prompt_sha256(canonical_packet_for_gate(proposal, successor_thesis, state))
    if attached.get("prompt_sha256") != expected_hash:
        errs.append("critic_receipt is stale: prompt_sha256 does not match the "
                    "re-derived canonical packet for this proposal")

    dispositions = (proposal or {}).get("critic_challenge_dispositions")
    if dispositions is None:
        dispositions = []
    if not isinstance(dispositions, list):
        errs.append("critic_challenge_dispositions must be a list")
        dispositions = []
    covered: set[tuple[Any, Any]] = set()
    for d in dispositions:
        if not isinstance(d, Mapping):
            errs.append("critic_challenge_dispositions entries must be objects")
            continue
        covered.add((d.get("item_type"), d.get("item_index")))
        disp = d.get("disposition")
        if disp not in ("answered_with_evidence", "accepted_narrowing"):
            errs.append(f"invalid critic_challenge_disposition: {disp!r}")
        if disp == "answered_with_evidence" and not d.get("cited_evidence_ids"):
            errs.append("answered_with_evidence disposition requires cited_evidence_ids")

    missing = [it for it in _material_challenge_items(attached) if it not in covered]
    if missing:
        errs.append(f"undispositioned material challenge item(s): {missing}")
    return errs

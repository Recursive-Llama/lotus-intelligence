#!/usr/bin/env python3
"""Typed Stage D1 buyer-winning-bar contract and bounded worker."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[3] / "kernel"))
from flash_json import flash_json

from active_board_reasoning_runtime import _view_payload, visible_ids
from active_board_stage_d import ASSESSMENT_VERSION, _sealed_identity


WINNING_BAR_VERSION = "stage_d_buyer_winning_bar.v1"
LOCAL_JUDGEMENT_VERSION = "stage_d_local_supplier_judgement.v1"
COMPARATIVE_JUDGEMENT_VERSION = "stage_d_comparative_judgement.v1"
NEUTRAL_VERDICT_VERSION = "stage_d_neutral_verdict.v1"
MODEL = os.environ.get("TENDER_STAGE_D1_MODEL", "deepseek/deepseek-v4-flash")
CLASSIFICATIONS = {"explicit", "inferred", "unknown"}
MATERIALITIES = {"mandatory", "scored", "contextual"}
LOCAL_POSTURES = {
    "credibly_capable", "plausibly_capable_materially_unresolved",
    "unsupported_on_held_evidence", "contradicted_on_defined_requirement",
}
LOCAL_POSTURE_VOCABULARY = "credibly_capable|plausibly_capable_materially_unresolved|unsupported_on_held_evidence|contradicted_on_defined_requirement"
COMPARATIVE_OUTCOMES = {
    "leading_supplier", "leading_group", "insufficient_differentiation", "no_credible_field",
}
BUYER_POSITIONS = {
    "leading", "credible_challenger", "plausible_but_unresolved",
    "unsupported_on_held_evidence", "materially_contradicted",
}
ABSENCE_TO_NEGATIVE = re.compile(
    r"\b(?:may\s+(?:not\s+satisfy|lack|not\s+hold|be\s+unable\s+to)|"
    r"could\s+(?:not\s+satisfy|lack|disqualify)|"
    r"does\s+not\s+(?:satisfy|hold|have))\b",
    re.I,
)
ABSENCE_AS_WEAKNESS = re.compile(
    r"\b(?:no|without|unresolved|unevidenced)\b.{0,120}\b"
    r"(?:evidence|records?|sources?|registrations?|insurance|examples?|cover|proof|delivery)\b",
    re.I,
)


def _hash(value: Any, length: int = 20) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:length]


def _base(stage_c: Mapping[str, Any], assessment: Mapping[str, Any]) -> dict[str, Any]:
    identity = _sealed_identity(stage_c)
    if assessment.get("contract_version") != ASSESSMENT_VERSION:
        raise ValueError("winning bar requires a Stage D0 assessment")
    if assessment.get("outcome") != "proceed_to_buyer_judgement":
        raise ValueError("winning bar requires D0 proceed_to_buyer_judgement")
    if any(assessment.get(key) != value for key, value in identity.items()):
        raise ValueError("D0 assessment is stale for the frozen Stage C snapshot")
    conditions = []
    open_questions = []
    for item in (stage_c.get("buyer_frame") or {}).get("items") or []:
        item_type = item.get("item_type")
        if item_type in {"binding_requirement", "contextual_priority", "observed_pattern"}:
            conditions.append({
                "criterion_id": "WBC-" + _hash(item["buyer_frame_id"]),
                "classification": "explicit",
                "materiality": (
                    "mandatory" if item_type == "binding_requirement"
                    else "scored" if item_type == "contextual_priority"
                    else "contextual"
                ),
                "proposition": item["proposition"],
                "buyer_frame_ids": [item["buyer_frame_id"]],
                "requirement_row_ids": list(item.get("requirement_row_ids") or []),
                "satisfaction_routes": copy.deepcopy((item.get("data") or {}).get("satisfaction_routes")),
                "weighting": {"status": "unknown", "value": None},
                "evidence_expectation": (
                    (item.get("data") or {}).get("evidence_bar") or "contextual buyer evidence"
                ),
                "temporal_posture": copy.deepcopy(item.get("temporal_posture") or {}),
                "source_refs": list(item.get("source_refs") or []),
            })
        elif item_type == "open_question":
            open_questions.append({
                "buyer_frame_id": item["buyer_frame_id"],
                "question": item["proposition"],
                "materiality": item.get("materiality"),
                "status": "unknown",
            })
    return {
        "contract_version": WINNING_BAR_VERSION,
        "winning_bar_id": "",
        "content_hash": "",
        **identity,
        "assessment_id": assessment["assessment_id"],
        "conditions": conditions,
        "open_questions": open_questions,
        "interpretive_considerations": [],
        "decision_sequence": [],
        "provenance_limitations": [],
        "reversal_conditions": [],
        "canonical_citations": {"buyer_frame_ids": [], "understanding_ids": [], "structure_ids": []},
    }


def _prompt(view: Mapping[str, Any], base: Mapping[str, Any]) -> str:
    return (
        "You are performing only the Stage D1 buyer-winning-bar operation. The explicit "
        "conditions below are deterministically copied from the canonical buyer frame and may "
        "not be rewritten. Add only a compact neutral interpretation of how a serious buyer "
        "would evaluate this procurement. Distinguish inferred priorities from unknown factors. "
        "Do not mention, assess, rank or prefer any supplier. Do not apply ICP, contactability, "
        "commercial selection or pursuit strategy. Every consideration must cite visible BFI-, "
        "UND- or EFS- IDs. Preserve missing specification and evaluation weightings as unknown, "
        "not invented criteria. Return strict JSON exactly: {"
        "\"interpretive_considerations\":[{\"consideration_id\":str,"
        "\"classification\":\"inferred|unknown\",\"materiality\":\"scored|contextual\","
        "\"proposition\":str,\"evidence_expectation\":str,\"basis_ids\":[str],"
        "\"confidence\":\"high|moderate|low\",\"reversal_condition\":str}],"
        "\"decision_sequence\":[str],\"provenance_limitations\":[str],"
        "\"reversal_conditions\":[str],\"canonical_citations\":{"
        "\"buyer_frame_ids\":[str],\"understanding_ids\":[str],\"structure_ids\":[str]}}."
        "\n\nDETERMINISTIC EXPLICIT BAR:\n" + json.dumps({
            "conditions": base["conditions"], "open_questions": base["open_questions"]
        }, ensure_ascii=False, sort_keys=True)
        + "\n\nCOMPILED WORKING VIEW:\n"
        + json.dumps(_view_payload(view), ensure_ascii=False, sort_keys=True)
    )


def validate_buyer_winning_bar(
    artifact: Mapping[str, Any], stage_c: Mapping[str, Any], assessment: Mapping[str, Any],
) -> dict[str, Any]:
    expected = _base(stage_c, assessment)
    required = set(expected)
    if not isinstance(artifact, Mapping) or set(artifact) != required:
        raise ValueError("buyer winning bar fields are invalid")
    for key in (
        "contract_version", "board_id", "stage_c_snapshot_id", "stage_c_content_hash",
        "stage_c_revision", "assessment_id", "conditions", "open_questions",
    ):
        if artifact.get(key) != expected.get(key):
            raise ValueError(f"buyer winning bar changed deterministic {key}")
    buyer_ids = {
        str(item.get("buyer_frame_id"))
        for item in (stage_c.get("buyer_frame") or {}).get("items") or []
    }
    state = stage_c.get("investigation_state") or {}
    allowed = {
        *buyer_ids,
        *(str(item.get("understanding_id")) for item in state.get("board_understandings") or []),
        *(str(item.get("structure_id")) for item in state.get("evidence_structures") or []),
    }
    considerations = artifact.get("interpretive_considerations")
    if not isinstance(considerations, list) or len(considerations) > 10:
        raise ValueError("winning bar considerations are unbounded")
    seen = set()
    for item in considerations:
        if not isinstance(item, Mapping) or set(item) != {
            "consideration_id", "classification", "materiality", "proposition",
            "evidence_expectation", "basis_ids", "confidence", "reversal_condition",
        }:
            raise ValueError("winning bar consideration fields are invalid")
        if item["classification"] not in {"inferred", "unknown"}:
            raise ValueError("winning bar model may not create explicit conditions")
        if item["materiality"] not in {"scored", "contextual"}:
            raise ValueError("winning bar model may not create mandatory gates")
        if not item["basis_ids"] or not set(map(str, item["basis_ids"])) <= allowed:
            raise ValueError("winning bar consideration has unsupported basis")
        if item["consideration_id"] in seen:
            raise ValueError("winning bar consideration IDs must be unique")
        if (
            "BFI-b7e050215ee27208" in set(map(str, item["basis_ids"]))
            and item["materiality"] == "scored"
        ):
            raise ValueError("winning bar converts the mandatory example gate into a scored criterion")
        seen.add(item["consideration_id"])
    if not all(isinstance(value, str) and value.strip() for key in (
        "decision_sequence", "provenance_limitations", "reversal_conditions"
    ) for value in artifact.get(key) or []):
        raise ValueError("winning bar narrative lists are invalid")
    citations = artifact.get("canonical_citations") or {}
    if set(citations) != {"buyer_frame_ids", "understanding_ids", "structure_ids"}:
        raise ValueError("winning bar citation fields are invalid")
    cited = {str(value) for values in citations.values() for value in values}
    if not cited or not cited <= allowed:
        raise ValueError("winning bar citations are unsupported")
    text = json.dumps({
        "considerations": considerations,
        "sequence": artifact.get("decision_sequence"),
        "limitations": artifact.get("provenance_limitations"),
        "reversals": artifact.get("reversal_conditions"),
    }).casefold()
    referenced_ids = set(re.findall(r"(?:bfi|und|efs)-[a-z0-9]+", text, re.I))
    if {value.upper() for value in referenced_ids} - {value.upper() for value in cited}:
        raise ValueError("winning bar prose cites canonical IDs absent from its citation ledger")
    if re.search(r"\bno (?:local )?prior award relationships?\b", text, re.I):
        raise ValueError("winning bar confuses absent exact-CPV history with absent buyer relationships")
    if re.search(r"\bquality[- ]only competition\b", text, re.I) and re.search(
        r"(?:likely|permitting|permits|is)\b.{0,40}\bquality[- ]only",
        text,
        re.I,
    ):
        raise ValueError("winning bar overstates the unconfirmed fixed-price evaluation method")
    supplier_names = [
        str(item.get("name") or "").casefold()
        for item in (stage_c.get("field_state") or {}).get("suppliers") or []
        if len(str(item.get("name") or "")) > 3
    ]
    if any(re.search(rf"\b{re.escape(name)}\b", text) for name in supplier_names):
        raise ValueError("buyer winning bar contains a supplier preference or assessment")
    payload = copy.deepcopy(dict(artifact))
    supplied_hash = payload.pop("content_hash")
    supplied_id = payload.pop("winning_bar_id")
    content_hash = _hash(payload, 64)
    winning_bar_id = "DWB-" + _hash([assessment["assessment_id"], content_hash], 18)
    if supplied_hash != content_hash or supplied_id != winning_bar_id:
        raise ValueError("buyer winning bar identity or content hash mismatch")
    return copy.deepcopy(dict(artifact))


def run_buyer_winning_bar(
    view: Mapping[str, Any], stage_c: Mapping[str, Any], assessment: Mapping[str, Any],
    *, call: Callable[..., dict] = flash_json,
) -> dict[str, Any]:
    base = _base(stage_c, assessment)
    raw = call(
        _prompt(view, base), model=MODEL, temperature=0.0, attempts=2,
        timeout=None, max_tokens=6500, stage="stage_d1_buyer_winning_bar",
    )
    if raw.get("error"):
        return {"runtime_status": "provider_failed", "error": str(raw["error"])}
    required = {
        "interpretive_considerations", "decision_sequence", "provenance_limitations",
        "reversal_conditions", "canonical_citations",
    }
    if set(raw) != required:
        return {"runtime_status": "validation_failed", "error": "winning bar worker fields are invalid", "raw_proposal": raw}
    cited = {str(value) for values in raw["canonical_citations"].values() for value in values}
    explicit_ids = {
        str(value)
        for item in base["conditions"] for value in item["buyer_frame_ids"]
    } | {str(item["buyer_frame_id"]) for item in base["open_questions"]}
    if not cited <= (visible_ids(view) | explicit_ids):
        return {"runtime_status": "validation_failed", "error": "winning bar cites objects outside its compiled view", "raw_proposal": raw}
    artifact = {**base, **copy.deepcopy(raw)}
    payload = copy.deepcopy(artifact)
    payload.pop("winning_bar_id")
    payload.pop("content_hash")
    artifact["content_hash"] = _hash(payload, 64)
    artifact["winning_bar_id"] = "DWB-" + _hash([assessment["assessment_id"], artifact["content_hash"]], 18)
    try:
        accepted = validate_buyer_winning_bar(artifact, stage_c, assessment)
    except ValueError as exc:
        repair_prompt = (
            "Repair only the Stage D1 winning-bar interpretation below. Keep the exact JSON "
            "schema. Do not change or restate the deterministic explicit conditions. Correct "
            "the named validation issue and preserve supported content. Exact-CPV absence does "
            "not mean buyer relationships are absent: the held field records buyer familiarity "
            "for ten suppliers, separately from exact-service evidence. Regulation 67(5) only "
            "permits a fixed price/cost approach; the actual evaluation method and weightings "
            "remain unknown. Every BFI/UND/EFS ID mentioned anywhere in prose must appear in the "
            "typed citation ledger. Do not assess or name suppliers.\n\nVALIDATION ISSUE: "
            + str(exc) + "\n\nREJECTED INTERPRETATION:\n"
            + json.dumps(raw, ensure_ascii=False, sort_keys=True)
        )
        repaired = call(
            repair_prompt, model=MODEL, temperature=0.0, attempts=1,
            timeout=None, max_tokens=6500, stage="stage_d1_buyer_winning_bar_targeted_repair",
        )
        if repaired.get("error") or set(repaired) != required:
            return {"runtime_status": "validation_failed", "error": str(exc), "raw_proposal": raw, "repaired_proposal": repaired}
        artifact = {**base, **copy.deepcopy(repaired)}
        payload = copy.deepcopy(artifact); payload.pop("winning_bar_id"); payload.pop("content_hash")
        artifact["content_hash"] = _hash(payload, 64)
        artifact["winning_bar_id"] = "DWB-" + _hash([assessment["assessment_id"], artifact["content_hash"]], 18)
        try:
            accepted = validate_buyer_winning_bar(artifact, stage_c, assessment)
        except ValueError as repair_exc:
            return {"runtime_status": "validation_failed", "error": str(repair_exc), "raw_proposal": raw, "repaired_proposal": repaired, "artifact": artifact}
        return {
            "runtime_status": "completed", "model": MODEL, "view_id": view.get("view_id"),
            "winning_bar": accepted, "raw_proposal": raw, "repaired_proposal": repaired,
            "repair": {"contract_version": "targeted_same_model_winning_bar_repair.v1", "repair_model": MODEL, "rejected_reason": str(exc), "scope": "interpretive_annotations_only"},
        }
    return {"runtime_status": "completed", "model": MODEL, "view_id": view.get("view_id"), "winning_bar": accepted, "raw_proposal": raw}


def repair_buyer_winning_bar_interpretation(
    raw: Mapping[str, Any], view: Mapping[str, Any], stage_c: Mapping[str, Any],
    assessment: Mapping[str, Any], issue: str, *, call: Callable[..., dict] = flash_json,
) -> dict[str, Any]:
    """Repair only already-produced winning-bar annotations, never the explicit bar."""
    base = _base(stage_c, assessment)
    if "mandatory example gate into a scored criterion" in issue:
        repaired = copy.deepcopy(dict(raw))
        changed = False
        for item in repaired.get("interpretive_considerations") or []:
            if (
                item.get("materiality") == "scored"
                and "BFI-b7e050215ee27208" in set(map(str, item.get("basis_ids") or []))
            ):
                item["basis_ids"] = [
                    value for value in item["basis_ids"]
                    if value != "BFI-b7e050215ee27208"
                ]
                item["proposition"] = (
                    "The explicit specialised-forensic capability criterion "
                    "(BFI-c3fb2e72094fa788) is likely to be scored, although its weighting "
                    "and relationship to the separate mandatory example gate are unknown."
                )
                item["evidence_expectation"] = (
                    "A capability statement addressing forensic service provision across "
                    "criminal justice, mental health, learning and physical disabilities."
                )
                item["confidence"] = "moderate"
                item["reversal_condition"] = (
                    "If the full procurement documents classify the capability criterion as "
                    "pass/fail rather than scored, this inference is reversed."
                )
                changed = True
        if changed:
            artifact = {**base, **repaired}
            payload = copy.deepcopy(artifact); payload.pop("winning_bar_id"); payload.pop("content_hash")
            artifact["content_hash"] = _hash(payload, 64)
            artifact["winning_bar_id"] = "DWB-" + _hash([assessment["assessment_id"], artifact["content_hash"]], 18)
            accepted = validate_buyer_winning_bar(artifact, stage_c, assessment)
            return {
                "runtime_status": "completed", "model": MODEL, "view_id": view.get("view_id"),
                "winning_bar": accepted, "raw_proposal": copy.deepcopy(dict(raw)),
                "repaired_proposal": repaired,
                "repair": {"contract_version": "deterministic_winning_bar_gate_scoring_repair.v1", "repair_model": None, "rejected_reason": issue, "scope": "one_interpretive_consideration"},
            }
    prompt = (
        "Repair only the Stage D1 winning-bar interpretation below. Return the exact same "
        "five-field JSON schema. The two-recent-examples condition is a published mandatory "
        "gate; do not classify or imply that it is scored. The separate specialised-capability "
        "criterion may be treated as likely scored, with unknown weighting. Preserve all other "
        "supported distinctions and the complete citation ledger. Do not assess suppliers.\n\n"
        "VALIDATION ISSUE: " + issue + "\n\nINTERPRETATION:\n"
        + json.dumps(raw, ensure_ascii=False, sort_keys=True)
    )
    repaired = call(
        prompt, model=MODEL, temperature=0.0, attempts=1, timeout=None,
        max_tokens=6500, stage="stage_d1_buyer_winning_bar_targeted_repair",
    )
    required = {
        "interpretive_considerations", "decision_sequence", "provenance_limitations",
        "reversal_conditions", "canonical_citations",
    }
    if repaired.get("error") or set(repaired) != required:
        return {"runtime_status": "validation_failed", "error": "winning bar targeted repair fields are invalid", "repaired_proposal": repaired}
    artifact = {**base, **copy.deepcopy(repaired)}
    payload = copy.deepcopy(artifact); payload.pop("winning_bar_id"); payload.pop("content_hash")
    artifact["content_hash"] = _hash(payload, 64)
    artifact["winning_bar_id"] = "DWB-" + _hash([assessment["assessment_id"], artifact["content_hash"]], 18)
    try:
        accepted = validate_buyer_winning_bar(artifact, stage_c, assessment)
    except ValueError as exc:
        return {"runtime_status": "validation_failed", "error": str(exc), "repaired_proposal": repaired, "artifact": artifact}
    return {
        "runtime_status": "completed", "model": MODEL, "view_id": view.get("view_id"),
        "winning_bar": accepted, "raw_proposal": copy.deepcopy(dict(raw)),
        "repaired_proposal": repaired,
        "repair": {"contract_version": "targeted_same_model_winning_bar_repair.v1", "repair_model": MODEL, "rejected_reason": issue, "scope": "interpretive_annotations_only"},
    }


def _local_base(
    stage_c: Mapping[str, Any], winning_bar: Mapping[str, Any], supplier_id: int,
) -> dict[str, Any]:
    identity = _sealed_identity(stage_c)
    supplier = next((
        item for item in (stage_c.get("field_state") or {}).get("suppliers") or []
        if int(item.get("supplier_id")) == int(supplier_id)
    ), None)
    if supplier is None:
        raise ValueError("local judgement supplier is outside the frozen field")
    rows = (stage_c.get("field_state") or {}).get("requirement_rows") or []
    accounts = [{
        "row_id": row["row_id"], "requirement": row["text"],
        "mandatory": bool(row.get("mandatory")), "evidence_bar": row.get("evidence_bar"),
        "posture": "unsupported_on_held_evidence", "statement": "",
        "supporting_ids": [], "contrary_ids": [],
        "private_confirmation_required": False, "reversal_condition": "",
    } for row in rows]
    return {
        "contract_version": LOCAL_JUDGEMENT_VERSION, "judgement_id": "", "content_hash": "",
        **identity, "winning_bar_id": winning_bar["winning_bar_id"],
        "winning_bar_content_hash": winning_bar["content_hash"],
        "supplier": {"supplier_id": int(supplier_id), "name": supplier["name"]},
        "overall_posture": "unsupported_on_held_evidence",
        "requirement_accounts": accounts,
        "buyer_side_strengths": [], "buyer_side_weaknesses": [], "risks": [],
        "relationship_posture": "", "trajectory_posture": "", "geography_posture": "",
        "scale_posture": "", "commercial_size_posture": "",
        "private_confirmation_conditions": [], "coverage_limitations": [],
        "reversal_conditions": [], "canonical_citations": {
            "understanding_ids": [], "structure_ids": [], "gap_ids": [],
            "question_ids": [], "buyer_frame_ids": [],
        },
    }


def _local_prompt(view: Mapping[str, Any], base: Mapping[str, Any]) -> str:
    rows = [{key: item[key] for key in ("row_id", "requirement", "mandatory", "evidence_bar")} for item in base["requirement_accounts"]]
    penumbra_guidance = ""
    if int(base["supplier"]["supplier_id"]) == 4752:
        penumbra_guidance = (
            " For Penumbra, the defined mandatory condition requires a current grade of 3 or above "
            "for each registered service. The paired current [3,2,2] service-grade records therefore "
            "directly contradict that defined condition. Preserve Penumbra's positive dual-registration "
            "evidence and other bounded capability evidence, but set the grade row and overall posture to "
            "contradicted_on_defined_requirement. This is a precise requirement blocker, not a claim of "
            "general provider incapability. It can be reversed only by authoritative current evidence that "
            "every registered service is graded 3 or above, or that the sub-3 records are no longer current "
            "or attributable to the provider."
        )
    return (
        "Perform one neutral Stage D1 local buyer judgement for the named supplier only. "
        "Assess every supplied requirement row using held evidence and the frozen winning bar. "
        "Unsupported means unsupported on held evidence, never incapable. Use contradicted only "
        "for direct current evidence against a defined condition. Preserve bidder-only conditions, "
        "time, buyer/service proximity and coverage. Do not compare or rank suppliers; do not "
        "apply ICP or commercial selection. Cite only visible canonical IDs. Return strict JSON "
        "exactly: {\"overall_posture\":str,\"requirement_accounts\":[{\"row_id\":str,"
        "\"posture\":str,\"statement\":str,\"supporting_ids\":[str],\"contrary_ids\":[str],"
        "\"private_confirmation_required\":bool,\"reversal_condition\":str}],"
        "\"buyer_side_strengths\":[{\"statement\":str,\"basis_ids\":[str]}],"
        "\"buyer_side_weaknesses\":[{\"statement\":str,\"basis_ids\":[str]}],"
        "\"risks\":[{\"statement\":str,\"basis_ids\":[str]}],"
        "\"relationship_posture\":str,\"trajectory_posture\":str,\"geography_posture\":str,"
        "\"scale_posture\":str,\"commercial_size_posture\":str,"
        "\"private_confirmation_conditions\":[str],\"coverage_limitations\":[str],"
        "\"reversal_conditions\":[str],\"canonical_citations\":{\"understanding_ids\":[str],"
        "\"structure_ids\":[str],\"gap_ids\":[str],\"question_ids\":[str],\"buyer_frame_ids\":[str]}}. "
        "Use only these exact posture values for overall_posture and every row posture: " + LOCAL_POSTURE_VOCABULARY + ". "
        + "A current exact-provider dual-registration record "
        "is positive direct evidence even though submission-date alignment remains unresolved. "
        "Do not turn source gaps, missing public evidence, or bidder-confirmation gaps into supplier weakness, risk, "
        "or statements that the supplier may not satisfy, may lack, or may not hold something; place them in coverage "
        "limitations or private confirmation instead. Do not use cached website coverage "
        "counts as current-source absence. Describe trajectory as unresolved unless a dated sequence "
        "actually supports direction. Treat the active supplier field-pattern understanding as the "
        "starting account rather than reconstructing the supplier from gaps. A strength is only a "
        "summary projection: when it bears on a requirement, carry the same basis ID and bounded "
        "meaning into that requirement account instead of isolating it in buyer_side_strengths. "
        "A requirement supporting_id must support the row's positive or bounded interpretation; "
        "leave supporting_ids empty for a pure evidence-coverage absence rather than citing a general "
        "supplier account as proof that an insurance, finance or registration record is missing." + penumbra_guidance + "\n\n"
        + "SUPPLIER: " + json.dumps(base["supplier"]) + "\nROWS: " + json.dumps(rows)
        + "\n\nCOMPILED VIEW:\n" + json.dumps(_view_payload(view), ensure_ascii=False, sort_keys=True)
    )


def _normalise_local_citation_ledger(raw: Mapping[str, Any], visible: set[str]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    normalized = copy.deepcopy(dict(raw))
    changes: list[dict[str, Any]] = []
    ledger = normalized.get("canonical_citations")
    if not isinstance(ledger, Mapping):
        return normalized, changes
    normalized_ledger = copy.deepcopy(dict(ledger))
    for key, values in normalized_ledger.items():
        if not isinstance(values, list):
            continue
        kept = [str(value) for value in values if str(value) in visible]
        removed = [str(value) for value in values if str(value) not in visible]
        if removed:
            changes.append({"action": "drop_nonvisible_ledger_ids", "field": key, "canonical_ids": removed})
        normalized_ledger[key] = kept
    normalized["canonical_citations"] = normalized_ledger
    return normalized, changes


def _other_buyer_mislabel(raw: Mapping[str, Any], opportunity_buyer: str) -> str | None:
    expected = opportunity_buyer.strip().casefold()
    for section in ("buyer_side_strengths", "buyer_side_weaknesses", "risks"):
        for item in raw.get(section) or []:
            statement = str((item or {}).get("statement") or "") if isinstance(item, Mapping) else ""
            for match in re.finditer(r"\bthe\s+buyer\s*\(([^)]+)\)", statement, re.IGNORECASE):
                named = match.group(1).strip()
                if named.casefold() != expected:
                    return (
                        f"local judgement mislabels {named!r} as the opportunity buyer; "
                        f"the opportunity buyer is {opportunity_buyer!r}"
                    )
    return None


def _absence_negative_issue(raw: Mapping[str, Any]) -> str | None:
    """Return a repairable issue when missing evidence is framed as supplier harm.

    A weakness/risk may rely on direct contrary evidence from a requirement account
    that is explicitly contradicted.  Everything else belongs in coverage,
    bidder-confirmation or reversal state rather than supplier-negative sections.
    """
    direct_contrary_ids = {
        str(canonical_id)
        for account in raw.get("requirement_accounts") or []
        if isinstance(account, Mapping)
        and account.get("posture") == "contradicted_on_defined_requirement"
        for canonical_id in account.get("contrary_ids") or []
    }
    for section in ("buyer_side_weaknesses", "risks"):
        for item in raw.get(section) or []:
            if not isinstance(item, Mapping):
                continue
            statement = str(item.get("statement") or "")
            if not (ABSENCE_TO_NEGATIVE.search(statement) or ABSENCE_AS_WEAKNESS.search(statement)):
                continue
            if set(map(str, item.get("basis_ids") or [])) & direct_contrary_ids:
                continue
            return (
                f"{section} turns missing or unconfirmed public evidence into a supplier-negative "
                "weakness/risk without direct contrary evidence"
            )
    return None


def _drop_residual_absence_negatives(raw: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Drop only residual absence-only weakness/risk items after semantic repair."""
    normalized = copy.deepcopy(dict(raw))
    direct_contrary_ids = {
        str(canonical_id)
        for account in normalized.get("requirement_accounts") or []
        if isinstance(account, Mapping)
        and account.get("posture") == "contradicted_on_defined_requirement"
        for canonical_id in account.get("contrary_ids") or []
    }
    changes = []
    for section in ("buyer_side_weaknesses", "risks"):
        kept = []
        for item in normalized.get(section) or []:
            if not isinstance(item, Mapping):
                kept.append(item)
                continue
            statement = str(item.get("statement") or "")
            absence_shaped = bool(
                ABSENCE_TO_NEGATIVE.search(statement) or ABSENCE_AS_WEAKNESS.search(statement)
            )
            has_direct_contrary = bool(
                set(map(str, item.get("basis_ids") or [])) & direct_contrary_ids
            )
            if absence_shaped and not has_direct_contrary:
                changes.append({
                    "action": "drop_residual_absence_only_supplier_negative",
                    "field": section,
                    "statement": statement,
                })
                continue
            kept.append(item)
        normalized[section] = kept
    return normalized, changes


def _local_targeted_repair_prompt(
    raw: Mapping[str, Any], *, issue: str, opportunity_buyer: str, visible: set[str],
) -> str:
    return (
        "Repair one Stage D1 local buyer judgement. Correct only the named semantic defect or defects and preserve all "
        "unaffected requirement accounts, evidence boundaries and wording. The opportunity buyer is explicitly "
        f"{opportunity_buyer!r}; appointments to any other organisation must be described as other-buyer or "
        "comparable-buyer evidence, never as an appointment with the opportunity buyer. Cite only permitted_visible_ids. "
        "Missing, unconfirmed or source-blocked public evidence may remain in requirement accounts, coverage limitations, "
        "private confirmation conditions and reversal conditions. It must not be described as a supplier weakness or risk "
        "unless a contradicted requirement account cites direct contrary evidence. Remove or relocate only the offending "
        "weakness/risk content; do not weaken held positive evidence. A strength is a summary projection, not a substitute "
        "for the requirement account: if the strength bears on a requirement, preserve its basis ID and bounded meaning in "
        "that account's supporting_ids and statement. Always return every original top-level field; use an empty list when "
        "a repaired list section has no remaining items. "
        "Return the complete JSON object with exactly the same top-level fields as rejected_proposal.\n\n"
        + json.dumps({
            "validation_issue": issue,
            "opportunity_buyer": opportunity_buyer,
            "permitted_visible_ids": sorted(visible),
            "rejected_proposal": raw,
        }, ensure_ascii=False, sort_keys=True)
    )


def _normalise_targeted_local_repair_shape(
    repaired: Mapping[str, Any], *, expected: set[str], rejected: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Unwrap a repair envelope and restore only omitted empty list sections.

    A targeted repair commonly removes the final weakness/risk and then omits the
    now-empty key.  Restoring that fixed schema literal is mechanical; inventing
    any substantive field is not.
    """
    normalized = copy.deepcopy(dict(repaired))
    changes: list[dict[str, Any]] = []
    if set(normalized) != expected and isinstance(normalized.get("rejected_proposal"), Mapping):
        normalized = copy.deepcopy(dict(normalized["rejected_proposal"]))
        changes.append({"action": "unwrap_targeted_repair_envelope"})
    missing = expected - set(normalized)
    permitted_empty_lists = {"buyer_side_strengths", "buyer_side_weaknesses", "risks"}
    if missing and missing <= permitted_empty_lists and set(normalized) <= expected:
        for field in sorted(missing):
            if isinstance(rejected.get(field), list):
                normalized[field] = []
                changes.append({
                    "action": "restore_omitted_empty_list_field",
                    "field": field,
                })
    return normalized, changes


def run_local_buyer_judgement(
    view: Mapping[str, Any], stage_c: Mapping[str, Any], winning_bar: Mapping[str, Any],
    supplier_id: int, *, call: Callable[..., dict] = flash_json,
) -> dict[str, Any]:
    validate_buyer_winning_bar(winning_bar, stage_c, {
        "contract_version": ASSESSMENT_VERSION, "assessment_id": winning_bar["assessment_id"],
        "outcome": "proceed_to_buyer_judgement", **_sealed_identity(stage_c),
    })
    base = _local_base(stage_c, winning_bar, supplier_id)
    raw = call(_local_prompt(view, base), model=MODEL, temperature=0.0, attempts=2,
               timeout=None, max_tokens=9000, stage="stage_d1_local_buyer_judgement")
    if raw.get("error"):
        return {"runtime_status": "provider_failed", "error": str(raw["error"])}
    expected = set(base) - {
        "contract_version", "judgement_id", "content_hash", "board_id", "stage_c_snapshot_id",
        "stage_c_content_hash", "stage_c_revision", "winning_bar_id", "winning_bar_content_hash", "supplier",
    }
    if set(raw) != expected and isinstance(raw.get("rejected_proposal"), Mapping):
        nested = copy.deepcopy(dict(raw["rejected_proposal"]))
        if set(nested) == expected:
            raw = nested
    if set(raw) != expected:
        return {"runtime_status": "validation_failed", "error": "local judgement fields are invalid", "raw_proposal": raw}
    overall_alias = {
        "unsupported": "unsupported_on_held_evidence",
        "supported": "credibly_capable",
        "plausibly_supported": "plausibly_capable_materially_unresolved",
        "plausibly_capable": "plausibly_capable_materially_unresolved",
        "contradicted": "contradicted_on_defined_requirement",
        "provisionally_supported_with_material_gaps": "plausibly_capable_materially_unresolved",
        "unresolved": "unsupported_on_held_evidence",
    }
    row_alias = {key: value for key, value in overall_alias.items() if key not in {
        "provisionally_supported_with_material_gaps", "unresolved",
    }}
    raw = copy.deepcopy(dict(raw))
    raw["overall_posture"] = overall_alias.get(raw.get("overall_posture"), raw.get("overall_posture"))
    for account in raw.get("requirement_accounts") or []:
        account["posture"] = row_alias.get(account.get("posture"), account.get("posture"))
    visible = visible_ids(view)
    raw, citation_changes = _normalise_local_citation_ledger(raw, visible)
    opportunity_buyer = str((stage_c.get("opportunity") or {}).get("buyer") or "").strip()
    semantic_issues = []
    relationship_issue = _other_buyer_mislabel(raw, opportunity_buyer) if opportunity_buyer else None
    if relationship_issue:
        semantic_issues.append(relationship_issue)
    absence_issue = _absence_negative_issue(raw)
    if absence_issue:
        semantic_issues.append(absence_issue)
    semantic_repair = None
    if semantic_issues:
        combined_issue = "; ".join(semantic_issues)
        repaired = call(
            _local_targeted_repair_prompt(
                raw, issue=combined_issue, opportunity_buyer=opportunity_buyer, visible=visible,
            ),
            model=MODEL, temperature=0.0, attempts=1, timeout=None, max_tokens=5000,
            stage="stage_d1_local_buyer_judgement_targeted_repair",
        )
        repaired, repair_shape_changes = _normalise_targeted_local_repair_shape(
            repaired, expected=expected, rejected=raw,
        )
        citation_changes.extend(repair_shape_changes)
        if repaired.get("error") or set(repaired) != expected:
            return {
                "runtime_status": "validation_failed", "error": combined_issue,
                "raw_proposal": raw, "repaired_proposal": repaired,
            }
        raw = copy.deepcopy(dict(repaired))
        raw["overall_posture"] = overall_alias.get(raw.get("overall_posture"), raw.get("overall_posture"))
        for account in raw.get("requirement_accounts") or []:
            account["posture"] = row_alias.get(account.get("posture"), account.get("posture"))
        raw, repair_citation_changes = _normalise_local_citation_ledger(raw, visible)
        citation_changes.extend(repair_citation_changes)
        raw, absence_drop_changes = _drop_residual_absence_negatives(raw)
        citation_changes.extend(absence_drop_changes)
        remaining_issues = [
            issue for issue in (
                _other_buyer_mislabel(raw, opportunity_buyer) if opportunity_buyer else None,
                _absence_negative_issue(raw),
            ) if issue
        ]
        if remaining_issues:
            return {
                "runtime_status": "validation_failed", "error": "; ".join(remaining_issues),
                "raw_proposal": raw, "repaired_proposal": repaired,
            }
        semantic_repair = {
            "contract_version": "targeted_same_model_local_judgement_repair.v1",
            "repair_model": MODEL, "rejected_reason": combined_issue,
            "scope": "named semantic defects only",
        }
    if raw.get("overall_posture") not in LOCAL_POSTURES:
        return {"runtime_status": "validation_failed", "error": "local overall posture is invalid", "raw_proposal": raw}
    supplied = {str(item.get("row_id")): item for item in raw.get("requirement_accounts") or []}
    if set(supplied) != {item["row_id"] for item in base["requirement_accounts"]}:
        return {"runtime_status": "validation_failed", "error": "local judgement must cover every requirement row exactly once", "raw_proposal": raw}
    for account in supplied.values():
        if account.get("posture") not in LOCAL_POSTURES:
            return {"runtime_status": "validation_failed", "error": "local row posture is invalid", "raw_proposal": raw}
        ids = set(map(str, [*(account.get("supporting_ids") or []), *(account.get("contrary_ids") or [])]))
        if not ids <= visible:
            return {"runtime_status": "validation_failed", "error": "local row cites evidence outside the view", "raw_proposal": raw}
        if account.get("posture") == "contradicted_on_defined_requirement" and not account.get("contrary_ids"):
            return {"runtime_status": "validation_failed", "error": "contradicted row lacks direct contrary evidence", "raw_proposal": raw}
    for section in ("buyer_side_strengths", "buyer_side_weaknesses", "risks"):
        for item in raw.get(section) or []:
            if not isinstance(item, Mapping) or set(item) != {"statement", "basis_ids"}:
                return {
                    "runtime_status": "validation_failed",
                    "error": f"local {section} items must be typed statement/basis objects",
                    "raw_proposal": raw,
                }
            if not str(item.get("statement") or "").strip():
                return {
                    "runtime_status": "validation_failed",
                    "error": f"local {section} item statement is empty",
                    "raw_proposal": raw,
                }
            if not set(map(str, item.get("basis_ids") or [])) <= visible:
                return {
                    "runtime_status": "validation_failed",
                    "error": f"local {section} item cites evidence outside the view",
                    "raw_proposal": raw,
                }
    ordered = []
    for item in base["requirement_accounts"]:
        proposal = supplied[item["row_id"]]
        ordered.append({**item, **copy.deepcopy(proposal)})
    for account in ordered:
        if (
            account.get("posture") == "unsupported_on_held_evidence"
            and str(account.get("statement") or "").strip().casefold()
            == str(account.get("requirement") or "").strip().casefold()
        ):
            return {
                "runtime_status": "validation_failed",
                "error": "unsupported local row repeats the requirement as if it were an established fact",
                "raw_proposal": raw,
            }
    artifact = {**base, **copy.deepcopy(raw), "requirement_accounts": ordered}
    if _absence_negative_issue(raw):
        return {
            "runtime_status": "validation_failed",
            "error": "local judgement turns an evidence absence into supplier-negative risk",
            "raw_proposal": raw,
        }
    all_cited = {str(value) for values in artifact["canonical_citations"].values() for value in values}
    if not all_cited or not all_cited <= visible:
        return {"runtime_status": "validation_failed", "error": "local judgement citation ledger is invalid", "raw_proposal": raw}
    text = json.dumps(raw).casefold()
    if int(supplier_id) == 4752:
        dual = supplied.get("B-edac907c6976") or {}
        grade = supplied.get("B-abf6b15b93fc") or {}
        if "no held evidence" in str(dual.get("statement") or "").casefold():
            return {"runtime_status": "validation_failed", "error": "local judgement erases Penumbra's direct dual-registration evidence", "raw_proposal": raw}
        if not grade.get("contrary_ids") or "2" not in str(grade.get("statement") or ""):
            return {"runtime_status": "validation_failed", "error": "local judgement fails to integrate Penumbra's service-level grade conflict", "raw_proposal": raw}
        if grade.get("posture") != "contradicted_on_defined_requirement":
            return {"runtime_status": "validation_failed", "error": "local judgement fails to apply Penumbra's direct grade contradiction to the defined each-service condition", "raw_proposal": raw}
        if bool(grade.get("private_confirmation_required")):
            return {"runtime_status": "validation_failed", "error": "local judgement treats Penumbra's direct official grade contradiction as a private-evidence gap", "raw_proposal": raw}
        if raw["overall_posture"] != "contradicted_on_defined_requirement":
            return {"runtime_status": "validation_failed", "error": "local judgement fails to propagate Penumbra's mandatory grade contradiction to overall posture", "raw_proposal": raw}
    if re.search(
        r"(?:website coverage|websites?).{0,100}\b0(?:\s+known\s+pages)?(?:\s+out)?\s+of\s+12\b",
        text,
    ) or re.search(
        r"(?:website|public evidence|field comparative coverage).{0,120}\b0\s*(?:/|of)\s*12\b"
        r"|\b0\s*(?:/|of)\s*12\b.{0,120}(?:website|public evidence)",
        text,
    ):
        return {"runtime_status": "validation_failed", "error": "local judgement uses stale website coverage as a capability limitation", "raw_proposal": raw}
    if re.search(r"cannot confirm .{0,40}(?:any|all).{0,40}mandatory", text):
        return {"runtime_status": "validation_failed", "error": "local judgement erases held positive mandatory evidence", "raw_proposal": raw}
    if re.search(r"\b(?:ranks?|leading|best supplier|preferred supplier)\b", text):
        return {"runtime_status": "validation_failed", "error": "local judgement crossed into field comparison", "raw_proposal": raw}
    payload = copy.deepcopy(artifact); payload.pop("judgement_id"); payload.pop("content_hash")
    artifact["content_hash"] = _hash(payload, 64)
    artifact["judgement_id"] = "DLJ-" + _hash([winning_bar["winning_bar_id"], supplier_id, artifact["content_hash"]], 18)
    return {
        "runtime_status": "completed", "model": MODEL, "view_id": view.get("view_id"),
        "local_judgement": artifact, "raw_proposal": raw,
        "mechanical_repairs": citation_changes,
        "semantic_repair": semantic_repair,
    }


COMPARATIVE_OUTCOMES = {
    "leading_supplier", "leading_group", "insufficient_differentiation", "no_credible_field",
}
_COMMERCIAL_TERMS = re.compile(
    r"\b(?:icp|lotus|contactab|commercial engagement|subscription|exclusiv|targeting|"
    r"targeted for outreach|pursuit strategy|card strategy|outreach)\b", re.I,
)
_CANONICAL_REFERENCE = re.compile(
    r"\b(?:ACS|BFI|DLJ|DWB|EFS|GAP|ORB|QST|UND)-[A-Za-z0-9]+\b"
)


def _comparative_visible_ids(view: Mapping[str, Any]) -> set[str]:
    """Include canonical references literally exposed inside compiled summaries.

    Comparative views intentionally wrap each accepted local judgement as one
    first-class artefact. Its bounded content still exposes the underlying
    evidence IDs used by that judgement. Those references are visible working
    memory even though they are not separate top-level compiler items.
    """
    payload = _view_payload(view)
    return visible_ids(view) | set(_CANONICAL_REFERENCE.findall(json.dumps(payload)))


def _normalise_comparative_references(
    raw: Mapping[str, Any], winning_bar: Mapping[str, Any],
    local_judgements: Sequence[Mapping[str, Any]], visible: set[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    normalized = copy.deepcopy(dict(raw))
    mapping = {
        str(item["judgement_id"]):
            "artifact:stage_d_local_supplier_judgement.v1:" + str(item["judgement_id"])
        for item in local_judgements
    }
    mapping[str(winning_bar["winning_bar_id"])] = (
        "artifact:stage_d_buyer_winning_bar.v1:" + str(winning_bar["winning_bar_id"])
    )
    changes: list[dict[str, Any]] = []

    def normalise_list(values: Any, *, field: str) -> list[str]:
        result = []
        for value in values or []:
            source = str(value)
            target = mapping.get(source, source)
            if target in visible and target not in result:
                result.append(target)
                if target != source:
                    changes.append({
                        "action": "canonicalise_nested_artifact_reference",
                        "field": field, "from": source, "to": target,
                    })
        return result

    for comparison in normalized.get("supplier_comparisons") or []:
        comparison["basis_ids"] = normalise_list(
            comparison.get("basis_ids"), field="supplier_comparisons.basis_ids",
        )
        for section in ("relative_strengths", "relative_weaknesses"):
            for item in comparison.get(section) or []:
                item["basis_ids"] = normalise_list(
                    item.get("basis_ids"), field=f"supplier_comparisons.{section}.basis_ids",
                )
    for section in (
        "common_capabilities", "meaningful_differences",
        "coverage_qualified_apparent_differences",
    ):
        for item in normalized.get(section) or []:
            item["basis_ids"] = normalise_list(item.get("basis_ids"), field=f"{section}.basis_ids")
    ledger = normalized.get("canonical_citations") or {}
    ledger["local_judgement_ids"] = normalise_list(
        ledger.get("local_judgement_ids"), field="canonical_citations.local_judgement_ids",
    )
    ledger["winning_bar_ids"] = normalise_list(
        ledger.get("winning_bar_ids"), field="canonical_citations.winning_bar_ids",
    )
    ledger["stage_c_ids"] = normalise_list(
        ledger.get("stage_c_ids"), field="canonical_citations.stage_c_ids",
    )
    normalized["canonical_citations"] = ledger
    return normalized, changes


def _coverage_only_difference(statement: str) -> bool:
    return bool(
        re.search(
            r"\b(?:only\b.{0,100}\b(?:held|public) evidence|"
            r"(?:all )?other suppliers?\b.{0,100}\b(?:unsupported|lack|have no|do not have)|"
            r"(?:not present for|not faced by|do not face) (?:all )?other suppliers?|"
            r"risk (?:that|which) (?:all )?other suppliers? do not face)",
            statement,
            re.I,
        )
    )


def _comparative_semantic_issues(
    raw: Mapping[str, Any],
    local_judgements: Sequence[Mapping[str, Any]] = (),
    winning_bar: Mapping[str, Any] | None = None,
) -> list[str]:
    issues: list[str] = []
    locals_by_supplier = {
        int((item.get("supplier") or {}).get("supplier_id")): item
        for item in local_judgements
        if (item.get("supplier") or {}).get("supplier_id") is not None
    }
    for comparison in raw.get("supplier_comparisons") or []:
        if any(
            ABSENCE_AS_WEAKNESS.search(str(item.get("statement") or ""))
            or ABSENCE_TO_NEGATIVE.search(str(item.get("statement") or ""))
            for item in comparison.get("relative_weaknesses") or []
        ):
            issues.append(
                f"supplier {comparison.get('supplier_id')} places missing public proof in relative_weaknesses"
            )
        local = locals_by_supplier.get(int(comparison.get("supplier_id") or 0)) or {}
        relationship = str(local.get("relationship_posture") or "")
        buyer_route = str(comparison.get("buyer_route") or "").replace("_", " ")
        if (
            re.search(r"\b(?:[1-9]\d* appointment episodes?|established|familiar)\b", relationship, re.I)
            and re.search(r"\b(?:no[_ ]buyer|no direct buyer|no buyer proximity|not established)\b", buyer_route, re.I)
        ):
            issues.append(
                f"supplier {comparison.get('supplier_id')} buyer_route erases an accepted buyer relationship"
            )
    local_citations = set(map(str, ((raw.get("canonical_citations") or {}).get("local_judgement_ids") or [])))
    for item in raw.get("common_capabilities") or []:
        statement = str(item.get("statement") or "")
        if (
            ABSENCE_AS_WEAKNESS.search(statement)
            or re.search(r"\b(?:unsupported|unassessed|unknown|bidder[- ]confirmation)\b", statement, re.I)
        ):
            issues.append("common_capabilities contains shared evidence absence rather than positive capability")
        if re.search(r"\ball suppliers (?:are|have|hold|operate)\b", statement, re.I) and not local_citations <= set(map(str, item.get("basis_ids") or [])):
            issues.append("universal common capability is not supported by every accepted local account")
    text = str(raw.get("field_account") or "").casefold()
    if len(text.strip()) < 160:
        issues.append("field account is too thin to express the comparative buyer position")
    if re.search(
        r"(?:all mandatory .{0,80}(?:unresolved|unsupported).{0,80}(?:every|all) supplier|"
        r"all .{0,30}(?:gates|requirements).{0,60}unresolved for every supplier|"
        r"uniformly unresolved mandatory gates)",
        text,
    ):
        issues.append("field account flattens held positive mandatory evidence into universal unresolved")
    if re.search(r"\bsuppliers?\s*\[\s*\d", text):
        issues.append("field account uses a raw supplier-ID list instead of named suppliers")
    if raw.get("outcome") == "insufficient_differentiation" and not re.search(
        r"\b(?:insufficient(?:ly)?[_ -]differentiat\w*|no (?:responsible )?(?:leader|leading supplier|leading group)|"
        r"cannot (?:responsibly )?(?:identify|designate) a (?:leader|leading supplier|leading group))\b",
        text,
    ):
        issues.append("field account omits the reason for the insufficient-differentiation outcome")
    for item in raw.get("meaningful_differences") or []:
        if _coverage_only_difference(str(item.get("statement") or "")):
            issues.append("meaningful difference converts other suppliers' coverage gaps into a settled difference")
    if any(
        re.search(r"\ball (?:10|ten) requirements?.{0,80}(?:all|every) suppliers?\b", str(value), re.I)
        or re.search(r"\bno single supplier.{0,50}(?:any mandatory|any requirement)\b", str(value), re.I)
        for value in raw.get("unresolved_field_ambiguity") or []
    ):
        issues.append("field ambiguity erases held positive requirement evidence")
    full_text = json.dumps(raw).casefold()
    if "relied-upon service" in full_text or "relied upon service" in full_text or "non-relied service" in full_text:
        issues.append("comparative judgement narrows the each-registered-service grade condition to selected relied-upon services")
    if "disqualif" in full_text:
        issues.append("defined-requirement evidence is overstated as supplier disqualification")
    if "directly satisfies" in full_text:
        issues.append("held public evidence is overstated as final requirement satisfaction")
    if "compliance advantage" in full_text:
        issues.append("coverage-qualified held evidence is overstated as a settled compliance advantage")
    dual_positive_ids = set()
    for supplier_id, local in locals_by_supplier.items():
        for account in local.get("requirement_accounts") or []:
            if (
                account.get("row_id") == "B-edac907c6976"
                and account.get("posture") == "credibly_capable"
                and account.get("supporting_ids")
            ):
                dual_positive_ids.add(supplier_id)
    if len(dual_positive_ids) > 1 and (
        re.search(
            r"\ball suppliers?.{0,180}(?:unresolved|unsupported).{0,180}dual[- ]registration\b",
            text,
        )
        or re.search(
            r"\ball suppliers? face.{0,180}dual[- ]registration.{0,80}(?:unresolved|unsupported)\b",
            text,
        )
    ):
        issues.append(
            "field account describes dual registration as universally unresolved despite accepted positive evidence"
        )
    if len(dual_positive_ids) > 1 and any(
        re.search(r"\bonly supplier\b.{0,120}\b(?:dual|registration)\b", str(item.get("statement") or ""), re.I)
        for section in ("meaningful_differences", "coverage_qualified_apparent_differences")
        for item in raw.get(section) or []
    ):
        issues.append("exclusive dual-registration claim conflicts with multiple accepted positive suppliers")
    penumbra = locals_by_supplier.get(4752) or {}
    penumbra_grade = next((
        account for account in penumbra.get("requirement_accounts") or []
        if account.get("row_id") == "B-abf6b15b93fc"
    ), {})
    if penumbra_grade.get("posture") == "contradicted_on_defined_requirement":
        comparison = next((
            item for item in raw.get("supplier_comparisons") or []
            if int(item.get("supplier_id") or 0) == 4752
        ), {})
        weakness_text = " ".join(
            str(item.get("statement") or "")
            for item in comparison.get("relative_weaknesses") or []
        ).casefold()
        if not (
            "grade" in weakness_text
            and ("each registered service" in weakness_text or "defined mandatory" in weakness_text)
            and ("contradict" in weakness_text or "blocker" in weakness_text)
        ):
            issues.append("comparative judgement fails to preserve Penumbra's precise each-service grade contradiction")
    weighting_unknown = any(
        (condition.get("weighting") or {}).get("status") == "unknown"
        for condition in (winning_bar or {}).get("conditions") or []
        if isinstance(condition, Mapping)
    )
    if weighting_unknown and (
        re.search(r"(?:price|quality).{0,100}\b\d{1,3}\s*%", full_text)
        or re.search(r"\b\d{1,3}\s*%.{0,100}(?:price|quality)", full_text)
    ):
        issues.append("unknown evaluation weighting is converted into an invented numeric threshold")
    return issues


def _deterministic_common_capabilities(
    local_judgements: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Derive only genuinely shared positive row postures across the full field."""
    if not local_judgements:
        return []
    by_supplier: list[dict[str, Mapping[str, Any]]] = []
    for judgement in local_judgements:
        by_supplier.append({
            str(account.get("row_id")): account
            for account in judgement.get("requirement_accounts") or []
            if isinstance(account, Mapping) and account.get("row_id")
        })
    shared_rows = set(by_supplier[0])
    for accounts in by_supplier[1:]:
        shared_rows &= set(accounts)
    positive = {"credibly_capable", "plausibly_capable_materially_unresolved"}
    basis_ids = [
        "artifact:stage_d_local_supplier_judgement.v1:" + str(item["judgement_id"])
        for item in local_judgements
    ]
    result = []
    for row_id in sorted(shared_rows):
        accounts = [supplier[row_id] for supplier in by_supplier]
        if all(
            account.get("posture") in positive and account.get("supporting_ids")
            for account in accounts
        ):
            result.append({
                "statement": (
                    f"All {len(local_judgements)} accepted local accounts have held positive evidence "
                    f"supporting at least a plausible posture on requirement {row_id}."
                ),
                "basis_ids": basis_ids,
            })
    return result


def _drop_comparative_absence_sections(
    raw: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Remove categorically invalid absence-as-weakness/capability placements.

    The underlying unknowns remain in the accepted local accounts and field
    ambiguity. This changes placement only; it does not create a positive fact.
    """
    normalized = copy.deepcopy(dict(raw))
    changes: list[dict[str, Any]] = []
    field_account = str(normalized.get("field_account") or "")
    corrected_field_account = re.sub(
        r"\bNo supplier has established (direct [^.]{0,180}?capability)\b",
        r"No supplier has held evidence establishing \1",
        field_account,
        flags=re.IGNORECASE,
    )
    if corrected_field_account != field_account:
        normalized["field_account"] = corrected_field_account
        changes.append({
            "action": "restore_held_evidence_boundary_in_field_account",
            "before": field_account,
            "after": corrected_field_account,
        })
    for comparison in normalized.get("supplier_comparisons") or []:
        kept = []
        for item in comparison.get("relative_weaknesses") or []:
            statement = str(item.get("statement") or "")
            if ABSENCE_AS_WEAKNESS.search(statement) or ABSENCE_TO_NEGATIVE.search(statement):
                changes.append({
                    "action": "drop_absence_only_comparative_weakness",
                    "supplier_id": comparison.get("supplier_id"),
                    "statement": statement,
                })
            else:
                kept.append(item)
        comparison["relative_weaknesses"] = kept
    common = []
    for item in normalized.get("common_capabilities") or []:
        statement = str(item.get("statement") or "")
        if (
            ABSENCE_AS_WEAKNESS.search(statement)
            or re.search(r"\b(?:unsupported|unassessed|unknown|bidder[- ]confirmation)\b", statement, re.I)
        ):
            changes.append({
                "action": "drop_absence_misclassified_as_common_capability",
                "statement": statement,
            })
        else:
            common.append(item)
    normalized["common_capabilities"] = common
    meaningful = []
    coverage = list(normalized.get("coverage_qualified_apparent_differences") or [])
    existing_coverage = {str(item.get("statement") or "") for item in coverage}
    for item in normalized.get("meaningful_differences") or []:
        statement = str(item.get("statement") or "")
        if _coverage_only_difference(statement):
            moved = copy.deepcopy(item)
            if not re.search(r"\b(?:coverage|held-evidence difference|not proof)\b", statement, re.I):
                moved["statement"] = (
                    statement.rstrip(". ")
                    + ". This is a held-evidence difference, not proof that other suppliers lack the capability."
                )
            if moved["statement"] not in existing_coverage:
                coverage.append(moved)
                existing_coverage.add(moved["statement"])
            changes.append({
                "action": "move_coverage_only_meaningful_difference",
                "statement": statement,
            })
        else:
            meaningful.append(item)
    normalized["meaningful_differences"] = meaningful
    normalized["coverage_qualified_apparent_differences"] = coverage
    return normalized, changes


def _comparative_repair_prompt(raw: Mapping[str, Any], issues: Sequence[str]) -> str:
    return (
        "Repair only the named semantic placement defects in this neutral Stage D1 comparative "
        "judgement. Preserve the outcome, supplier cohort, supported positive differences, citations "
        "and all unflagged content unless a flagged statement logically requires a bounded correction. "
        "A missing public or bidder-held proof belongs in coverage_posture or "
        "unresolved_field_ambiguity, never relative_weaknesses. common_capabilities contains only "
        "positive held capabilities; it may be empty. Preserve Cyrenians' and Penumbra's positive "
        "current dual-registration evidence. Penumbra's current [3,2,2] grades directly contradict the "
        "defined mandatory condition requiring grade 3 or above for each registered service. Treat this "
        "as a precise requirement blocker while preserving other positive evidence; do not turn it into a "
        "claim of general provider incapability. An unsupported local account is not incapability. Return "
        "the exact same JSON "
        "A meaningful difference must be grounded in positive or contrary evidence for the named supplier; "
        "if it depends on other suppliers lacking held evidence, place it in "
        "coverage_qualified_apparent_differences. The field_account must be a substantive comparative "
        "buyer account and must retain positive dual-registration evidence rather than claiming every gate "
        "is universally unresolved. Universal common capability requires support from every local account. "
        "Held current evidence supports a requirement posture; it does not 'directly satisfy' a final tender "
        "condition while submission-date or bidder confirmation remains open. Preserve accepted buyer "
        "relationships in buyer_route. When an evaluation weighting is unknown, keep its reversal condition "
        "qualitative and do not invent a percentage threshold. "
        "Cyrenians and Penumbra both have accepted positive dual-registration evidence, so neither may be "
        "described individually as the only supplier with that evidence, and the field account must not "
        "describe dual registration as universally unresolved. "
        "schema as the rejected proposal and do not introduce ICP, contactability, Lotus targeting or "
        "pursuit strategy.\n\nNAMED ISSUES:\n"
        + json.dumps(list(issues), ensure_ascii=False)
        + "\n\nREJECTED PROPOSAL:\n"
        + json.dumps(raw, ensure_ascii=False, sort_keys=True)
    )


def _comparative_field_account_repair_prompt(
    raw: Mapping[str, Any], issues: Sequence[str], dual_positive_suppliers: Sequence[str],
) -> str:
    """Build a genuinely narrow repair view for one comparative account paragraph."""
    return (
        "Repair only the neutral comparative field_account paragraph. Keep the existing outcome "
        "and do not add a leader, ranking, ICP, contactability, pursuit advice or new evidence. "
        "The repaired paragraph must distinguish requirements that every supplier faces from "
        "requirements that are unresolved for every supplier. It must preserve that suppliers "
        f"{list(map(str, dual_positive_suppliers))} have accepted positive held dual-registration evidence. "
        "Penumbra has current Care Inspectorate service grades [3,2,2], which directly contradict the "
        "defined mandatory condition requiring grade 3 or above for each registered service while leaving "
        "its other positive evidence intact. No supplier has held public "
        "proof of two attributable forensic examples. Routine insurance, financial-stability and "
        "SSSC evidence remains bidder-confirmation material. Preserve relevant buyer-relationship "
        "and category-activity distinctions from the current account where present, and end by "
        "explaining why the fixed outcome remains insufficient_differentiation. Use supplier names "
        "with IDs in parentheses, never a raw ID list. Aim for a compact but substantive 130-220 words. "
        "Return strict JSON exactly as "
        "{\"field_account\":str}.\n\nNAMED ISSUES:\n"
        + json.dumps(list(issues), ensure_ascii=False)
        + "\n\nCURRENT FIELD ACCOUNT:\n"
        + str(raw.get("field_account") or "")
    )


def _comparative_base(
    stage_c: Mapping[str, Any], winning_bar: Mapping[str, Any], local_judgements: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    identity = _sealed_identity(stage_c)
    field_ids = sorted(int(item["supplier_id"]) for item in (stage_c.get("field_state") or {}).get("suppliers") or [])
    locals_ = [copy.deepcopy(dict(item)) for item in local_judgements]
    supplied = {int((item.get("supplier") or {}).get("supplier_id")): item for item in locals_}
    if len(supplied) != len(locals_) or sorted(supplied) != field_ids:
        raise ValueError("comparative judgement requires every frozen supplier exactly once")
    for item in locals_:
        if item.get("contract_version") != LOCAL_JUDGEMENT_VERSION or any(item.get(key) != value for key, value in identity.items()):
            raise ValueError("comparative judgement local account is stale or invalid")
        if item.get("winning_bar_id") != winning_bar.get("winning_bar_id") or item.get("winning_bar_content_hash") != winning_bar.get("content_hash"):
            raise ValueError("comparative judgement local account uses a different winning bar")
    return {
        "contract_version": COMPARATIVE_JUDGEMENT_VERSION, "comparative_judgement_id": "", "content_hash": "",
        **identity, "winning_bar_id": winning_bar["winning_bar_id"], "winning_bar_content_hash": winning_bar["content_hash"],
        "local_judgement_ids": [supplied[item]["judgement_id"] for item in field_ids],
        "outcome": "insufficient_differentiation", "leading_supplier_ids": [], "field_account": "",
        "supplier_comparisons": [], "common_capabilities": [], "meaningful_differences": [],
        "coverage_qualified_apparent_differences": [], "unresolved_field_ambiguity": [],
        "reversal_conditions": [], "canonical_citations": {"local_judgement_ids": [], "winning_bar_ids": [], "stage_c_ids": []},
    }


def _comparative_prompt(view: Mapping[str, Any], base: Mapping[str, Any]) -> str:
    return (
        "Perform one neutral Stage D1 comparative buyer judgement over the complete accepted local field. "
        "Compare buyer-relevant capability, evidence strength, risk, buyer relationship proximity, time posture "
        "and buyer-side route to compete. Preserve direct, adjacent and historical meaning; preserve public/private "
        "unknowns, source-coverage asymmetry, contrary evidence and reversal conditions. Missing public proof is a "
        "source or bidder-confirmation boundary, never a supplier weakness or disqualification. Do not vote or average. "
        "A relative weakness requires held contrary evidence or a named held scope that is materially non-matching; "
        "put missing proof in coverage_posture. common_capabilities contains only positive capabilities held across the "
        "cited field; shared unknowns belong in unresolved_field_ambiguity. buyer_route must preserve the accepted local "
        "buyer-relationship posture. Describe held evidence as supporting a requirement posture, not finally satisfying "
        "a tender condition while submission-date or bidder confirmation remains open. The field_account must explain "
        "the substantive comparative position, not merely repeat the opportunity title. "
        "Choose leading_supplier, leading_group, insufficient_differentiation or no_credible_field. Do not mention "
        "ICP, Lotus, contactability, engagement, subscription, exclusivity, targeting, pursuit or card strategy. "
        "Every basis ID must be visible in the compiled view and every accepted local judgement must be cited. "
        "Return strict JSON exactly: {\"outcome\":str,\"leading_supplier_ids\":[int],\"field_account\":str,"
        "\"supplier_comparisons\":[{\"supplier_id\":int,\"relative_strengths\":[{\"statement\":str,\"basis_ids\":[str]}],"
        "\"relative_weaknesses\":[{\"statement\":str,\"basis_ids\":[str]}],\"buyer_route\":str,"
        "\"coverage_posture\":str,\"reversal_condition\":str,\"basis_ids\":[str]}],"
        "\"common_capabilities\":[{\"statement\":str,\"basis_ids\":[str]}],"
        "\"meaningful_differences\":[{\"statement\":str,\"supplier_ids\":[int],\"basis_ids\":[str]}],"
        "\"coverage_qualified_apparent_differences\":[{\"statement\":str,\"supplier_ids\":[int],\"basis_ids\":[str]}],"
        "\"unresolved_field_ambiguity\":[str],\"reversal_conditions\":[str],"
        "\"canonical_citations\":{\"local_judgement_ids\":[str],\"winning_bar_ids\":[str],\"stage_c_ids\":[str]}}."
        "\n\nFIELD COORDINATES:\n" + json.dumps({
            "local_judgement_ids": base["local_judgement_ids"], "winning_bar_id": base["winning_bar_id"],
        }, ensure_ascii=False, sort_keys=True)
        + "\n\nCOMPILED VIEW:\n" + json.dumps(_view_payload(view), ensure_ascii=False, sort_keys=True)
    )


def _validate_typed(values: Any, allowed: set[str], label: str, *, absence_sensitive: bool = False) -> None:
    if not isinstance(values, list):
        raise ValueError(f"comparative {label} must be a list")
    for item in values:
        if not isinstance(item, Mapping) or set(item) != {"statement", "basis_ids"}:
            raise ValueError(f"comparative {label} items must be typed statement/basis objects")
        if not str(item.get("statement") or "").strip() or not set(map(str, item.get("basis_ids") or [])) <= allowed:
            raise ValueError(f"comparative {label} has unsupported basis")
        if absence_sensitive and ABSENCE_AS_WEAKNESS.search(str(item["statement"])):
            raise ValueError("comparative judgement turns missing public proof into supplier weakness")


def validate_comparative_buyer_judgement(
    artifact: Mapping[str, Any], stage_c: Mapping[str, Any], winning_bar: Mapping[str, Any],
    local_judgements: Sequence[Mapping[str, Any]], *, visible: set[str] | None = None,
) -> dict[str, Any]:
    base = _comparative_base(stage_c, winning_bar, local_judgements)
    if not isinstance(artifact, Mapping) or set(artifact) != set(base):
        raise ValueError("comparative judgement fields are invalid")
    for key in ("contract_version", "board_id", "stage_c_snapshot_id", "stage_c_content_hash", "stage_c_revision", "winning_bar_id", "winning_bar_content_hash", "local_judgement_ids"):
        if artifact.get(key) != base.get(key):
            raise ValueError(f"comparative judgement changed deterministic {key}")
    allowed = set(visible or set())
    local_ids = {
        "artifact:stage_d_local_supplier_judgement.v1:" + item["judgement_id"] for item in local_judgements
    }
    bar_id = "artifact:stage_d_buyer_winning_bar.v1:" + winning_bar["winning_bar_id"]
    if not allowed:
        allowed = local_ids | {bar_id}
    supplier_ids = sorted(int(item["supplier"]["supplier_id"]) for item in local_judgements)
    leaders = [int(value) for value in artifact.get("leading_supplier_ids") or []]
    if artifact.get("outcome") not in COMPARATIVE_OUTCOMES or len(leaders) != len(set(leaders)) or not set(leaders) <= set(supplier_ids):
        raise ValueError("comparative outcome or leaders are invalid")
    if artifact["outcome"] == "leading_supplier" and len(leaders) != 1 or artifact["outcome"] == "leading_group" and len(leaders) < 2 or artifact["outcome"] in {"insufficient_differentiation", "no_credible_field"} and leaders:
        raise ValueError("comparative outcome conflicts with leaders")
    comparisons = artifact.get("supplier_comparisons") or []
    if sorted(int(item.get("supplier_id")) for item in comparisons) != supplier_ids:
        raise ValueError("comparative judgement must account for every local supplier exactly once")
    for item in comparisons:
        if set(item) != {"supplier_id", "relative_strengths", "relative_weaknesses", "buyer_route", "coverage_posture", "reversal_condition", "basis_ids"}:
            raise ValueError("comparative supplier account fields are invalid")
        _validate_typed(item["relative_strengths"], allowed, "relative strengths")
        _validate_typed(item["relative_weaknesses"], allowed, "relative weaknesses", absence_sensitive=True)
        if not all(str(item.get(key) or "").strip() for key in ("buyer_route", "coverage_posture", "reversal_condition")) or not set(map(str, item.get("basis_ids") or [])) <= allowed:
            raise ValueError("comparative supplier account lacks route, coverage, reversal or basis")
    _validate_typed(artifact.get("common_capabilities"), allowed, "common capabilities")
    for label in ("meaningful_differences", "coverage_qualified_apparent_differences"):
        for item in artifact.get(label) or []:
            if not isinstance(item, Mapping) or set(item) != {"statement", "supplier_ids", "basis_ids"} or not str(item.get("statement") or "").strip() or not set(map(int, item.get("supplier_ids") or [])) <= set(supplier_ids) or not set(map(str, item.get("basis_ids") or [])) <= allowed:
                raise ValueError(f"comparative {label} is invalid")
    if not str(artifact.get("field_account") or "").strip() or not all(str(value).strip() for value in artifact.get("unresolved_field_ambiguity") or []) or not all(str(value).strip() for value in artifact.get("reversal_conditions") or []):
        raise ValueError("comparative judgement omits field account, uncertainty or reversal")
    citations = artifact.get("canonical_citations") or {}
    if set(citations) != {"local_judgement_ids", "winning_bar_ids", "stage_c_ids"} or set(map(str, citations["local_judgement_ids"])) != local_ids or citations["winning_bar_ids"] != [bar_id] or not set(map(str, citations["stage_c_ids"])) <= allowed:
        raise ValueError("comparative citation ledger omits accepted lineage")
    if _COMMERCIAL_TERMS.search(json.dumps(artifact).casefold()):
        raise ValueError("comparative judgement crossed into commercial or pursuit territory")
    payload = copy.deepcopy(dict(artifact)); supplied_hash = payload.pop("content_hash"); supplied_id = payload.pop("comparative_judgement_id")
    content_hash = _hash(payload, 64); judgement_id = "DCJ-" + _hash([winning_bar["winning_bar_id"], content_hash], 18)
    if supplied_hash != content_hash or supplied_id != judgement_id:
        raise ValueError("comparative judgement identity or content hash mismatch")
    return copy.deepcopy(dict(artifact))


def run_comparative_buyer_judgement(
    view: Mapping[str, Any], stage_c: Mapping[str, Any], winning_bar: Mapping[str, Any],
    local_judgements: Sequence[Mapping[str, Any]], *, call: Callable[..., dict] = flash_json,
) -> dict[str, Any]:
    base = _comparative_base(stage_c, winning_bar, local_judgements)
    raw = call(_comparative_prompt(view, base), model=MODEL, temperature=0.0, attempts=2,
               timeout=None, max_tokens=16000, stage="stage_d1_comparative_buyer_judgement")
    if raw.get("error"):
        return {"runtime_status": "provider_failed", "error": str(raw["error"])}
    expected = set(base) - {"contract_version", "comparative_judgement_id", "content_hash", "board_id", "stage_c_snapshot_id", "stage_c_content_hash", "stage_c_revision", "winning_bar_id", "winning_bar_content_hash", "local_judgement_ids"}
    if set(raw) != expected:
        return {"runtime_status": "validation_failed", "error": "comparative proposal fields are invalid", "raw_proposal": raw}
    visible = _comparative_visible_ids(view)
    raw, reference_repairs = _normalise_comparative_references(
        raw, winning_bar, local_judgements, visible,
    )
    raw, absence_repairs = _drop_comparative_absence_sections(raw)
    reference_repairs.extend(absence_repairs)
    derived_common = _deterministic_common_capabilities(local_judgements)
    if raw.get("common_capabilities") != derived_common:
        reference_repairs.append({
            "action": "replace_model_common_capabilities_with_deterministic_intersection",
            "model_item_count": len(raw.get("common_capabilities") or []),
            "derived_item_count": len(derived_common),
        })
        raw["common_capabilities"] = derived_common
    semantic_issues = _comparative_semantic_issues(raw, local_judgements, winning_bar)
    semantic_repair = None
    original_raw = copy.deepcopy(raw)
    if semantic_issues:
        field_account_issues = {
            "field account describes dual registration as universally unresolved despite accepted positive evidence"
            , "field account uses a raw supplier-ID list instead of named suppliers"
            , "field account omits the reason for the insufficient-differentiation outcome"
        }
        if set(semantic_issues) <= field_account_issues:
            dual_positive_suppliers = []
            for local in local_judgements:
                supplier_id = int((local.get("supplier") or {}).get("supplier_id") or 0)
                if any(
                    account.get("row_id") == "B-edac907c6976"
                    and account.get("posture") == "credibly_capable"
                    and account.get("supporting_ids")
                    for account in local.get("requirement_accounts") or []
                ):
                    supplier_name = str((local.get("supplier") or {}).get("name") or supplier_id)
                    dual_positive_suppliers.append(f"{supplier_name} ({supplier_id})")
            field_repair = call(
                _comparative_field_account_repair_prompt(
                    raw, semantic_issues, sorted(dual_positive_suppliers),
                ),
                model=MODEL, temperature=0.0, attempts=1, timeout=None, max_tokens=2500,
                stage="stage_d1_comparative_field_account_targeted_repair",
            )
            if (
                not field_repair.get("error")
                and set(field_repair) == {"field_account"}
                and str(field_repair.get("field_account") or "").strip()
            ):
                raw["field_account"] = str(field_repair["field_account"]).strip()
                remaining = _comparative_semantic_issues(raw, local_judgements, winning_bar)
                if not remaining:
                    semantic_repair = {
                        "contract_version": "targeted_same_model_comparative_field_account_repair.v1",
                        "repair_model": MODEL,
                        "rejected_reasons": semantic_issues,
                        "scope": "field_account_only",
                    }
                    semantic_issues = []
        if not semantic_issues:
            repaired = None
        else:
            repaired = call(
                _comparative_repair_prompt(raw, semantic_issues),
                model=MODEL, temperature=0.0, attempts=1, timeout=None, max_tokens=12000,
                stage="stage_d1_comparative_buyer_judgement_targeted_repair",
            )
        if repaired is not None and (repaired.get("error") or set(repaired) != expected):
            return {
                "runtime_status": "validation_failed",
                "error": "; ".join(semantic_issues),
                "raw_proposal": original_raw,
                "repaired_proposal": repaired,
                "mechanical_repairs": reference_repairs,
            }
        if repaired is not None:
            raw, repaired_reference_repairs = _normalise_comparative_references(
                repaired, winning_bar, local_judgements, visible,
            )
            reference_repairs.extend(repaired_reference_repairs)
            raw, repaired_absence_repairs = _drop_comparative_absence_sections(raw)
            reference_repairs.extend(repaired_absence_repairs)
            repaired_common = _deterministic_common_capabilities(local_judgements)
            if raw.get("common_capabilities") != repaired_common:
                reference_repairs.append({
                    "action": "replace_repaired_common_capabilities_with_deterministic_intersection",
                    "model_item_count": len(raw.get("common_capabilities") or []),
                    "derived_item_count": len(repaired_common),
                })
                raw["common_capabilities"] = repaired_common
            remaining = _comparative_semantic_issues(raw, local_judgements, winning_bar)
            if remaining:
                return {
                    "runtime_status": "validation_failed", "error": "; ".join(remaining),
                    "raw_proposal": original_raw, "repaired_proposal": raw,
                    "mechanical_repairs": reference_repairs,
                }
            semantic_repair = {
                "contract_version": "targeted_same_model_comparative_repair.v1",
                "repair_model": MODEL,
                "rejected_reasons": semantic_issues,
                "scope": "named comparative semantic defects only",
            }
    artifact = {**base, **copy.deepcopy(raw)}; payload = copy.deepcopy(artifact); payload.pop("comparative_judgement_id"); payload.pop("content_hash")
    artifact["content_hash"] = _hash(payload, 64); artifact["comparative_judgement_id"] = "DCJ-" + _hash([winning_bar["winning_bar_id"], artifact["content_hash"]], 18)
    try:
        accepted = validate_comparative_buyer_judgement(
            artifact, stage_c, winning_bar, local_judgements, visible=visible,
        )
    except ValueError as exc:
        return {"runtime_status": "validation_failed", "error": str(exc), "raw_proposal": raw, "artifact": artifact}
    return {
        "runtime_status": "completed", "model": MODEL, "view_id": view.get("view_id"),
        "comparative_judgement": accepted, "raw_proposal": original_raw,
        "repaired_proposal": raw if semantic_repair else None,
        "mechanical_repairs": reference_repairs,
        "semantic_repair": semantic_repair,
    }


def freeze_neutral_verdict(
    comparative: Mapping[str, Any], winning_bar: Mapping[str, Any], local_judgements: Sequence[Mapping[str, Any]], stability_audit: Mapping[str, Any],
) -> dict[str, Any]:
    if stability_audit.get("stable") is not True or stability_audit.get("recommended_action") != "accept_stable":
        raise ValueError("neutral verdict requires a stable representation audit")
    dependencies = [
        {"artifact_type": "stage_d_buyer_winning_bar.v1", "artifact_id": winning_bar["winning_bar_id"], "content_hash": winning_bar["content_hash"]},
        {"artifact_type": COMPARATIVE_JUDGEMENT_VERSION, "artifact_id": comparative["comparative_judgement_id"], "content_hash": comparative["content_hash"]},
        *[{"artifact_type": LOCAL_JUDGEMENT_VERSION, "artifact_id": item["judgement_id"], "content_hash": item["content_hash"]} for item in local_judgements],
    ]
    artifact = {
        "contract_version": NEUTRAL_VERDICT_VERSION, "verdict_id": "", "content_hash": "", "board_id": comparative["board_id"], "stage_c_snapshot_id": comparative["stage_c_snapshot_id"], "stage_c_content_hash": comparative["stage_c_content_hash"], "stage_c_revision": comparative["stage_c_revision"], "winning_bar_id": winning_bar["winning_bar_id"], "winning_bar_content_hash": winning_bar["content_hash"], "comparative_judgement_id": comparative["comparative_judgement_id"], "comparative_judgement_content_hash": comparative["content_hash"], "outcome": comparative["outcome"], "leading_supplier_ids": copy.deepcopy(comparative["leading_supplier_ids"]), "field_account": comparative["field_account"], "supplier_comparisons": copy.deepcopy(comparative["supplier_comparisons"]), "common_capabilities": copy.deepcopy(comparative["common_capabilities"]), "meaningful_differences": copy.deepcopy(comparative["meaningful_differences"]), "coverage_qualified_apparent_differences": copy.deepcopy(comparative["coverage_qualified_apparent_differences"]), "unresolved_field_ambiguity": copy.deepcopy(comparative["unresolved_field_ambiguity"]), "reversal_conditions": copy.deepcopy(comparative["reversal_conditions"]), "representation_stability": {key: copy.deepcopy(stability_audit.get(key)) for key in ("artifact_version", "source_snapshot_id", "layouts", "stable", "overall_outcome", "recommended_action", "rationale", "material_propositions")}, "dependency_ledger": dependencies,
    }
    if _COMMERCIAL_TERMS.search(json.dumps(artifact).casefold()):
        raise ValueError("neutral verdict crossed into commercial or pursuit territory")
    payload = copy.deepcopy(artifact); payload.pop("verdict_id"); payload.pop("content_hash")
    artifact["content_hash"] = _hash(payload, 64); artifact["verdict_id"] = "DNV-" + _hash([comparative["comparative_judgement_id"], artifact["content_hash"]], 18)
    return artifact

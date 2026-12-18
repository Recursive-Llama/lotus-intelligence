#!/usr/bin/env python3
"""V2 pursuit-case contract and bounded planner.

The pursuit case is the first supplier-side strategy artefact.  It may combine
accepted buyer truth and selected-supplier truth into a route to compete, but it
cannot change the selected supplier, rewrite the neutral verdict or create a new
capability finding.  The writer and hook are sibling projections from the accepted
case; neither is allowed to reconstruct strategy from the board.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[3] / "kernel"))
from flash_json import flash_json

from active_board_reasoning_runtime import _view_payload


PURSUIT_CASE_VERSION = "pursuit_case.v1"
MODEL = os.environ.get("TENDER_PURSUIT_MODEL", "deepseek/deepseek-v4-flash")
PURSUIT_POSTURES = {"strong", "credible", "conditional", "no_defensible_case"}
THESIS_DISPOSITIONS = {"primary", "backup", "rejected"}
CONFIDENCE = {"high", "moderate", "low"}
MATERIALITIES = {"mandatory", "strategic", "useful"}

_ID = re.compile(
    r"\b(?:BFI|UND|EFS|GAP|WBC|DLJ|DCJ|DNV|S2S|SCI|AWE|BOF|REO|B)-[A-Za-z0-9-]+\b"
)
_ABSENCE_NEGATIVE = re.compile(
    r"\b(?:supplier|cyrenians|rival|competitor)\s+(?:does not|doesn't|lacks?|has no|cannot)\b",
    re.I,
)
_NEUTRAL_REWRITE = re.compile(
    r"\b(?:buyer(?:'s)?\s+(?:favourite|preferred supplier)|likely winner|clear leader|"
    r"best-placed supplier|front[- ]runner)\b",
    re.I,
)

_REPAIR_LEAF_PATTERNS = (
    re.compile(r"\b(?:new or rare service category|novel procurement)\b", re.I),
    re.compile(r"\blikely justice[- ]involved\b", re.I),
    re.compile(r"\bprice (?:weighting )?(?:is\s+)?(?:exceeds?|above|below|under)\s*\d+%|\b\d+%\s+price\b", re.I),
    re.compile(r"\bpartner(?:ing)? (?:is not permitted|is forbidden)|\bwhich the instructions forbid\b", re.I),
    re.compile(r"\bor examples? from adjacent services\b", re.I),
    re.compile(r"Care Inspectorate grades?.{0,180}\brelied[- ]upon services\b|\brelied[- ]upon services\b.{0,180}Care Inspectorate grades?", re.I | re.S),
    re.compile(r"adjacent community support experience with West Lothian", re.I),
    re.compile(r"test[- ]of[- ]change.{0,180}\b(?:will|would) be (?:weighed|scored) positively\b", re.I | re.S),
)


def _unsafe_local_claim(value: str) -> bool:
    local_terms = (
        r"\b(?:local knowledge|locally[- ]aware|locally[- ]informed|local systems knowledge|"
        r"local contextual understanding|understanding of local systems)\b"
    )
    if not re.search(local_terms, value, re.I):
        return False
    if re.search(
        r"\b(?:does not|doesn't|cannot|can't|do not)\s+(?:establish|prove|infer|claim).{0,80}"
        + local_terms,
        value, re.I | re.S,
    ):
        return False
    if re.search(
        r"\b(?:not|without)\s+(?:proven|confirmed|evidenced?)\s+" + local_terms,
        value, re.I | re.S,
    ):
        return False
    if re.search(r"\bneither establishes.{0,80}" + local_terms, value, re.I | re.S):
        return False
    return True


def _unsafe_adjacent_example_claim(value: str) -> bool:
    pattern = re.compile(
        r"\b(?:forensic support examples?|two[- ]example (?:gate|requirement)).{0,140}"
        r"\b(?:from adjacent work|adjacent examples?|bridge for the two[- ]example gate)\b|"
        r"\badjacent (?:work|examples?).{0,140}\b(?:forensic support examples?|two[- ]example (?:gate|requirement))\b",
        re.I | re.S,
    )
    if not pattern.search(value):
        return False
    if re.search(
        r"\badjacent (?:work|activity|examples?).{0,80}\b(?:is|are|does|do|cannot|can't)\s+"
        r"(?:not\s+)?(?:a\s+)?(?:substitute|replace|satisfy)",
        value, re.I | re.S,
    ):
        return False
    return True


def pursuit_semantic_issues(artifact: Mapping[str, Any]) -> list[str]:
    """Return material upstream-meaning violations in an otherwise valid case.

    These checks protect meanings already fixed by Stage C/D.  They do not judge
    whether the strategy is persuasive or replace the product critic.
    """
    def asserted_payload(value: Any, key: str = "") -> Any:
        if key in {"prohibited_claims", "must_not_claim"}:
            return None
        if isinstance(value, Mapping):
            return {
                item_key: asserted_payload(item, item_key)
                for item_key, item in value.items()
                if item_key not in {"prohibited_claims", "must_not_claim"}
            }
        if isinstance(value, list):
            return [asserted_payload(item) for item in value]
        return value

    asserted = asserted_payload(artifact)
    strings = list(_all_strings(asserted))

    def contains(pattern: str, flags: int = 0) -> bool:
        compiled = re.compile(pattern, flags)
        return any(compiled.search(value) for value in strings)

    issues: list[str] = []
    if contains(r"\b(?:new or rare service category|novel procurement)\b", re.I):
        issues.append(
            "zero recorded exact-CPV buyer history was converted into a new/rare or novel procurement; "
            "it only limits the predictive value of held buyer history"
        )
    if contains(r"\blikely justice[- ]involved\b", re.I):
        issues.append("an unobserved justice-involved service population was described as likely")
    if contains(
        r"\bprice (?:weighting )?(?:is\s+)?(?:exceeds?|above|below|under)\s*\d+%|\b\d+%\s+price\b",
        re.I,
    ):
        issues.append("invented numeric price-weighting pursue or stop thresholds are not held upstream")
    if contains(r"\bpartner(?:ing)? (?:is not permitted|is forbidden)|\bwhich the instructions forbid\b", re.I):
        issues.append(
            "partnerability was incorrectly described as forbidden; it may be assessed conditionally, "
            "but no available partner or satisfaction route may be invented"
        )
    if contains(r"\bor examples? from adjacent services\b", re.I):
        issues.append(
            "adjacent examples were offered as an alternative to the mandatory forensic-example proof; "
            "an example qualifies only if its actual scope, population, setting and dates meet the requirement"
        )
    if contains(
        r"Care Inspectorate grades?.{0,180}\brelied[- ]upon services\b|"
        r"\brelied[- ]upon services\b.{0,180}Care Inspectorate grades?",
        re.I | re.S,
    ):
        issues.append(
            "the inspection-grade gate was narrowed to relied-upon services; the held requirement says "
            "grade 3 or above for each registered service"
        )
    if any(_unsafe_local_claim(value) for value in strings):
        issues.append(
            "one recorded buyer appointment was converted into local knowledge; it supports bounded buyer "
            "familiarity only unless scope or outcome evidence establishes more"
        )
    if contains(r"adjacent community support experience with West Lothian", re.I):
        issues.append(
            "the West Lothian appointment was merged into adjacent community-support experience although "
            "its held scope is not linked to the exact-primary appointment"
        )
    if contains(r"test[- ]of[- ]change.{0,180}\b(?:will|would) be (?:weighed|scored) positively\b", re.I | re.S):
        issues.append(
            "test-of-change wording was converted into a positive scoring claim; innovation remains an "
            "inferred consideration with unknown evaluation weight"
        )
    if contains(r"\b\d+(?:\.\d+)?%\b"):
        issues.append("a numeric evaluation-weight threshold was introduced although actual weightings are unknown")
    if any(_unsafe_adjacent_example_claim(value) for value in strings):
        issues.append(
            "adjacent work was still used as a route to the mandatory forensic examples; only examples whose "
            "actual scope meets the proof test may satisfy that gate"
        )
    if contains(
        r"Care Inspectorate grades?.{0,180}\brelied[- ]upon service(?:s)?\b|"
        r"\brelied[- ]upon service(?:s)?\b.{0,180}Care Inspectorate grades?",
        re.I | re.S,
    ) and not any("inspection-grade gate was narrowed" in item for item in issues):
        issues.append(
            "the inspection-grade gate was narrowed to relied-upon services; the held requirement says "
            "grade 3 or above for each registered service"
        )
    if contains(r"\bgrades? for all registered services (?:are|is) below 3\b", re.I):
        issues.append("the grade blocker was weakened to all services being below 3; one registered service below 3 is material")
    if contains(r"\bcannot provide any .{0,80}(?:forensic )?(?:support )?examples?\b", re.I | re.S):
        issues.append("the two-example gate was weakened to inability to provide any example")
    if contains(r"\bwithout (?:extensive )?forensic[- ]specific examples?\b", re.I):
        issues.append("service-design or innovation was allowed to compensate for missing mandatory forensic examples")
    if contains(r"\b(?:or partner with|partnerability \(not permitted\)|curated example strategy)\b", re.I):
        issues.append(
            "an unconfirmed partner route or adjacent curated-example route was introduced; partnerability and the "
            "permitted satisfaction route remain unresolved"
        )
    if contains(r"\bappointment was not in forensic care\b", re.I):
        issues.append("the unresolved West Lothian appointment scope was converted into a negative forensic-scope claim")
    return issues


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _hash(value: Any, length: int = 64) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()[:length]


def _text(value: Any, label: str) -> str:
    result = str(value or "").strip()
    if not result:
        raise ValueError(f"{label} is required")
    return result


def _selection_supplier(selection: Mapping[str, Any]) -> int:
    if selection.get("contract_version") != "seat2_commercial_selection.v1":
        raise ValueError("pursuit planning requires a v2 Seat 2 selection")
    if selection.get("outcome") != "selected_supplier" or not selection.get("content_planning_permitted"):
        raise ValueError("pursuit planning requires a selected content-planning supplier")
    return int(selection["selected_supplier_id"])


def _local_supplier(local: Mapping[str, Any]) -> int:
    if local.get("contract_version") != "stage_d_local_supplier_judgement.v1":
        raise ValueError("pursuit planning requires an accepted local buyer judgement")
    return int((local.get("supplier") or {})["supplier_id"])


def _base(
    stage_c: Mapping[str, Any], winning_bar: Mapping[str, Any], local: Mapping[str, Any],
    verdict: Mapping[str, Any], selection: Mapping[str, Any],
) -> dict[str, Any]:
    supplier_id = _selection_supplier(selection)
    if _local_supplier(local) != supplier_id:
        raise ValueError("pursuit local account does not match selected supplier")
    if verdict.get("contract_version") != "stage_d_neutral_verdict.v1":
        raise ValueError("pursuit planning requires a frozen neutral verdict")
    if winning_bar.get("contract_version") != "stage_d_buyer_winning_bar.v1":
        raise ValueError("pursuit planning requires the accepted buyer winning bar")
    if local.get("winning_bar_id") != winning_bar.get("winning_bar_id"):
        raise ValueError("pursuit local account is stale for the winning bar")
    if verdict.get("winning_bar_id") != winning_bar.get("winning_bar_id"):
        raise ValueError("pursuit neutral verdict is stale for the winning bar")
    if selection.get("neutral_verdict_id") != verdict.get("verdict_id"):
        raise ValueError("pursuit selection is stale for the neutral verdict")
    if stage_c.get("snapshot_id") != verdict.get("stage_c_snapshot_id"):
        raise ValueError("pursuit Stage C snapshot is stale for the neutral verdict")
    return {
        "contract_version": PURSUIT_CASE_VERSION,
        "pursuit_case_id": "",
        "content_hash": "",
        "stage_c_snapshot_id": stage_c["snapshot_id"],
        "stage_c_content_hash": stage_c["content_hash"],
        "winning_bar_id": winning_bar["winning_bar_id"],
        "local_judgement_id": local["judgement_id"],
        "neutral_verdict_id": verdict["verdict_id"],
        "selection_id": selection["selection_id"],
        "selected_supplier": copy.deepcopy(local["supplier"]),
    }


def _all_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key)
            yield from _all_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _all_strings(item)


def _allowed_basis_ids(view: Mapping[str, Any]) -> set[str]:
    result = {
        str(item.get("canonical_id"))
        for section in view.get("working_memory") or []
        for item in section.get("items") or []
        if item.get("canonical_id")
    }
    for value in _all_strings(view.get("working_memory") or []):
        result.update(_ID.findall(value))
    return result


def _basis(value: Any, allowed: set[str], label: str, *, required: bool = True) -> list[str]:
    if not isinstance(value, list) or (required and not value):
        raise ValueError(f"{label} basis_ids are invalid")
    result = [str(item) for item in value]
    if len(result) != len(set(result)) or not set(result) <= allowed:
        raise ValueError(f"{label} cites unavailable or duplicate basis IDs")
    return result


def _proposal_fields() -> set[str]:
    return {
        "pursuit_posture", "buyer_opportunity_interpretation", "selected_supplier_position",
        "candidate_theses", "selected_primary_thesis_id", "backup_thesis_id", "win_themes",
        "proof_architecture", "weakness_treatment", "pursue_conditions",
        "do_not_pursue_conditions", "communication_contract", "no_defensible_case",
        "neutral_verdict_preserved", "selected_supplier_preserved", "canonical_citations",
    }


def _prompt(view: Mapping[str, Any], base: Mapping[str, Any], verdict: Mapping[str, Any]) -> str:
    return (
        "You are the v2 pursuit planner for one selected supplier and one UK public procurement. "
        "You do not write the card. Build the sanctioned strategy substrate from the compiled situation map. "
        "The neutral buyer verdict and selected supplier are immutable. This field may be insufficiently "
        "differentiated: do not manufacture a buyer favourite. A useful case may still explain how the selected "
        "supplier could compete, which held strengths create the opening, and which private proof must be supplied.\n\n"
        "First propose two or three genuinely distinct candidate theses. For every thesis keep buyer truth, "
        "supplier truth, the bounded inference created by combining them, what that combination does not establish, "
        "and the practical route to compete separate. Then select one primary, at most one backup, and two or three "
        "reinforcing win themes. Direct, adjacent, historical and unknown evidence retain their original strength. "
        "An award proves appointment, not quality. No public proof is a supplier question, not a supplier deficiency. "
        "Dual registration supports eligibility posture but does not prove forensic delivery. A prior buyer appointment "
        "supports familiarity, not preference or satisfactory performance.\n\n"
        "The proof architecture is part of the product: ask exact internal questions, state acceptable proof, why it "
        "matters, and how confirmed or unconfirmed answers change the route. Pair every weakness with a mitigation, "
        "partnerability posture or stop condition. Do not invent a partner. A no-defensible-case result is valid. "
        "Use only IDs visible in the compiled map for every basis_ids field. Do not reveal chain of thought; give concise "
        "decision rationales. Do not use em dashes.\n\n"
        "Return strict JSON with exactly this shape: {"
        "\"pursuit_posture\":\"strong|credible|conditional|no_defensible_case\","
        "\"buyer_opportunity_interpretation\":{\"what_is_being_bought\":str,"
        "\"what_matters_to_buyer\":[{\"statement\":str,\"basis_ids\":[str]}],"
        "\"evaluation_limitations\":[str]},"
        "\"selected_supplier_position\":{\"strengths\":[{\"statement\":str,\"basis_ids\":[str]}],"
        "\"relationship_and_trajectory\":str,\"relative_position\":str,"
        "\"honest_weaknesses\":[{\"statement\":str,\"basis_ids\":[str]}],"
        "\"evidence_limitations\":[str]},"
        "\"candidate_theses\":[{\"thesis_id\":\"PT1\",\"title\":str,"
        "\"buyer_truth\":str,\"supplier_truth\":str,\"combined_inference\":str,"
        "\"does_not_establish\":str,\"route_to_compete\":str,\"commercial_use\":str,"
        "\"basis_ids\":[str],\"confidence\":\"high|moderate|low\","
        "\"reversal_conditions\":[str],\"termination_conditions\":[str],"
        "\"disposition\":\"primary|backup|rejected\"}],"
        "\"selected_primary_thesis_id\":str|null,\"backup_thesis_id\":str|null,"
        "\"win_themes\":[{\"theme_id\":\"WT1\",\"theme\":str,\"how_it_reinforces\":str,"
        "\"field_opening\":str,\"must_not_claim\":str,\"basis_ids\":[str]}],"
        "\"proof_architecture\":[{\"question_id\":\"PQ1\",\"question\":str,"
        "\"evidence_needed\":str,\"why_it_matters\":str,"
        "\"materiality\":\"mandatory|strategic|useful\",\"effect_if_confirmed\":str,"
        "\"effect_if_not_confirmed\":str,\"basis_ids\":[str]}],"
        "\"weakness_treatment\":[{\"risk\":str,\"posture\":str,\"mitigation\":str,"
        "\"partnerability\":str,\"basis_ids\":[str]}],"
        "\"pursue_conditions\":[str],\"do_not_pursue_conditions\":[str],"
        "\"communication_contract\":{\"main_message\":str,\"honest_catch\":str,"
        "\"argument_order\":[str],\"permitted_claims\":[{\"claim\":str,"
        "\"required_qualifier\":str,\"basis_ids\":[str]}],\"prohibited_claims\":[str],"
        "\"citation_ledger\":[{\"claim_key\":str,\"basis_ids\":[str]}]},"
        "\"no_defensible_case\":{\"verdict\":bool,\"reason\":str},"
        "\"neutral_verdict_preserved\":true,\"selected_supplier_preserved\":true,"
        "\"canonical_citations\":{\"winning_bar_id\":str,\"local_judgement_id\":str,"
        "\"neutral_verdict_id\":str,\"selection_id\":str}}.\n\n"
        f"FIXED COORDINATES: {json.dumps(base, ensure_ascii=False, sort_keys=True)}\n"
        f"NEUTRAL OUTCOME: {verdict.get('outcome')}\n\nCOMPILED PURSUIT VIEW:\n"
        + json.dumps(_view_payload(view), ensure_ascii=False, sort_keys=True)
    )


def validate_pursuit_case(
    artifact: Mapping[str, Any], view: Mapping[str, Any], stage_c: Mapping[str, Any],
    winning_bar: Mapping[str, Any], local: Mapping[str, Any], verdict: Mapping[str, Any],
    selection: Mapping[str, Any],
) -> dict[str, Any]:
    base = _base(stage_c, winning_bar, local, verdict, selection)
    expected = set(base) | _proposal_fields()
    if not isinstance(artifact, Mapping) or set(artifact) != expected:
        raise ValueError("pursuit case fields are invalid")
    for key, value in base.items():
        if key not in {"pursuit_case_id", "content_hash"} and artifact.get(key) != value:
            raise ValueError(f"pursuit case changed immutable {key}")
    if artifact.get("pursuit_posture") not in PURSUIT_POSTURES:
        raise ValueError("pursuit posture is invalid")
    if artifact.get("neutral_verdict_preserved") is not True or artifact.get("selected_supplier_preserved") is not True:
        raise ValueError("pursuit case did not preserve upstream authority")
    allowed = _allowed_basis_ids(view)

    interpretation = artifact.get("buyer_opportunity_interpretation")
    if not isinstance(interpretation, Mapping) or set(interpretation) != {
        "what_is_being_bought", "what_matters_to_buyer", "evaluation_limitations",
    }:
        raise ValueError("pursuit buyer interpretation is invalid")
    _text(interpretation.get("what_is_being_bought"), "what is being bought")
    if not isinstance(interpretation.get("what_matters_to_buyer"), list) or not interpretation["what_matters_to_buyer"]:
        raise ValueError("pursuit buyer priorities are empty")
    for item in interpretation["what_matters_to_buyer"]:
        if set(item) != {"statement", "basis_ids"}:
            raise ValueError("pursuit buyer-priority fields are invalid")
        _text(item.get("statement"), "buyer priority")
        _basis(item.get("basis_ids"), allowed, "buyer priority")
    if not isinstance(interpretation.get("evaluation_limitations"), list):
        raise ValueError("pursuit evaluation limitations are invalid")

    position = artifact.get("selected_supplier_position")
    if not isinstance(position, Mapping) or set(position) != {
        "strengths", "relationship_and_trajectory", "relative_position",
        "honest_weaknesses", "evidence_limitations",
    }:
        raise ValueError("pursuit supplier position is invalid")
    for key in ("strengths", "honest_weaknesses"):
        if not isinstance(position.get(key), list):
            raise ValueError(f"pursuit supplier {key} are invalid")
        for item in position[key]:
            if set(item) != {"statement", "basis_ids"}:
                raise ValueError(f"pursuit supplier {key} fields are invalid")
            _text(item.get("statement"), f"supplier {key} statement")
            _basis(item.get("basis_ids"), allowed, f"supplier {key}")
    _text(position.get("relationship_and_trajectory"), "supplier relationship and trajectory")
    _text(position.get("relative_position"), "supplier relative position")
    if not isinstance(position.get("evidence_limitations"), list):
        raise ValueError("supplier evidence limitations are invalid")

    theses = artifact.get("candidate_theses")
    if not isinstance(theses, list) or not 2 <= len(theses) <= 4:
        raise ValueError("pursuit case requires two to four candidate theses")
    thesis_ids = []
    dispositions = []
    for thesis in theses:
        if set(thesis) != {
            "thesis_id", "title", "buyer_truth", "supplier_truth", "combined_inference",
            "does_not_establish", "route_to_compete", "commercial_use", "basis_ids",
            "confidence", "reversal_conditions", "termination_conditions", "disposition",
        }:
            raise ValueError("pursuit thesis fields are invalid")
        thesis_id = _text(thesis.get("thesis_id"), "thesis id")
        thesis_ids.append(thesis_id)
        for key in (
            "title", "buyer_truth", "supplier_truth", "combined_inference",
            "does_not_establish", "route_to_compete", "commercial_use",
        ):
            _text(thesis.get(key), f"thesis {key}")
        _basis(thesis.get("basis_ids"), allowed, f"thesis {thesis_id}")
        if thesis.get("confidence") not in CONFIDENCE or thesis.get("disposition") not in THESIS_DISPOSITIONS:
            raise ValueError("pursuit thesis confidence or disposition is invalid")
        if not isinstance(thesis.get("reversal_conditions"), list) or not isinstance(thesis.get("termination_conditions"), list):
            raise ValueError("pursuit thesis conditions are invalid")
        dispositions.append(thesis["disposition"])
    if len(thesis_ids) != len(set(thesis_ids)) or dispositions.count("primary") != 1 or dispositions.count("backup") > 1:
        raise ValueError("pursuit thesis selection is invalid")
    primary = artifact.get("selected_primary_thesis_id")
    backup = artifact.get("backup_thesis_id")
    primary_thesis = next((item for item in theses if item["thesis_id"] == primary), None)
    if primary_thesis is None or primary_thesis["disposition"] != "primary":
        raise ValueError("pursuit primary thesis coordinate is invalid")
    if backup is not None:
        backup_thesis = next((item for item in theses if item["thesis_id"] == backup), None)
        if backup_thesis is None or backup_thesis["disposition"] != "backup":
            raise ValueError("pursuit backup thesis coordinate is invalid")

    themes = artifact.get("win_themes")
    if not isinstance(themes, list) or not 2 <= len(themes) <= 3:
        raise ValueError("pursuit case requires two or three reinforcing themes")
    for item in themes:
        if set(item) != {"theme_id", "theme", "how_it_reinforces", "field_opening", "must_not_claim", "basis_ids"}:
            raise ValueError("pursuit win-theme fields are invalid")
        for key in ("theme_id", "theme", "how_it_reinforces", "field_opening", "must_not_claim"):
            _text(item.get(key), f"win theme {key}")
        _basis(item.get("basis_ids"), allowed, "win theme")

    questions = artifact.get("proof_architecture")
    if not isinstance(questions, list) or not questions:
        raise ValueError("pursuit proof architecture is empty")
    for item in questions:
        if set(item) != {
            "question_id", "question", "evidence_needed", "why_it_matters", "materiality",
            "effect_if_confirmed", "effect_if_not_confirmed", "basis_ids",
        }:
            raise ValueError("pursuit proof-question fields are invalid")
        for key in ("question_id", "question", "evidence_needed", "why_it_matters", "effect_if_confirmed", "effect_if_not_confirmed"):
            _text(item.get(key), f"proof question {key}")
        if item.get("materiality") not in MATERIALITIES:
            raise ValueError("pursuit proof-question materiality is invalid")
        _basis(item.get("basis_ids"), allowed, "proof question")

    treatments = artifact.get("weakness_treatment")
    if not isinstance(treatments, list) or not treatments:
        raise ValueError("pursuit weakness treatment is empty")
    for item in treatments:
        if set(item) != {"risk", "posture", "mitigation", "partnerability", "basis_ids"}:
            raise ValueError("pursuit weakness-treatment fields are invalid")
        for key in ("risk", "posture", "mitigation", "partnerability"):
            _text(item.get(key), f"weakness {key}")
        _basis(item.get("basis_ids"), allowed, "weakness treatment")

    for key in ("pursue_conditions", "do_not_pursue_conditions"):
        if not isinstance(artifact.get(key), list):
            raise ValueError(f"pursuit {key} are invalid")

    communication = artifact.get("communication_contract")
    if not isinstance(communication, Mapping) or set(communication) != {
        "main_message", "honest_catch", "argument_order", "permitted_claims",
        "prohibited_claims", "citation_ledger",
    }:
        raise ValueError("pursuit communication contract is invalid")
    _text(communication.get("main_message"), "communication main message")
    _text(communication.get("honest_catch"), "communication honest catch")
    if not isinstance(communication.get("argument_order"), list) or not communication["argument_order"]:
        raise ValueError("communication argument order is empty")
    for item in communication.get("permitted_claims") or []:
        if set(item) != {"claim", "required_qualifier", "basis_ids"}:
            raise ValueError("permitted-claim fields are invalid")
        _text(item.get("claim"), "permitted claim")
        _text(item.get("required_qualifier"), "permitted claim qualifier")
        _basis(item.get("basis_ids"), allowed, "permitted claim")
    if not isinstance(communication.get("prohibited_claims"), list):
        raise ValueError("prohibited claims are invalid")
    for item in communication.get("citation_ledger") or []:
        if set(item) != {"claim_key", "basis_ids"}:
            raise ValueError("citation-ledger fields are invalid")
        _text(item.get("claim_key"), "citation claim key")
        _basis(item.get("basis_ids"), allowed, "citation ledger")

    no_case = artifact.get("no_defensible_case")
    if not isinstance(no_case, Mapping) or set(no_case) != {"verdict", "reason"} or not isinstance(no_case.get("verdict"), bool):
        raise ValueError("pursuit no-defensible-case fields are invalid")
    _text(no_case.get("reason"), "no-defensible-case reason")
    if (artifact["pursuit_posture"] == "no_defensible_case") != no_case["verdict"]:
        raise ValueError("pursuit posture conflicts with no-defensible-case verdict")

    if artifact.get("canonical_citations") != {
        "winning_bar_id": winning_bar["winning_bar_id"],
        "local_judgement_id": local["judgement_id"],
        "neutral_verdict_id": verdict["verdict_id"],
        "selection_id": selection["selection_id"],
    }:
        raise ValueError("pursuit canonical lineage is invalid")
    # Guard asserted strategy, not explicit prohibitions/limitations that quote
    # the unsafe form in order to forbid it.
    asserted_parts = [
        interpretation.get("what_is_being_bought"),
        *[item.get("statement") for item in interpretation.get("what_matters_to_buyer") or []],
        *[item.get("statement") for item in position.get("strengths") or []],
        *[item.get("statement") for item in position.get("honest_weaknesses") or []],
        position.get("relationship_and_trajectory"), position.get("relative_position"),
        *[
            thesis.get(key) for thesis in theses
            for key in ("buyer_truth", "supplier_truth", "combined_inference", "route_to_compete", "commercial_use")
        ],
        *[item.get("theme") for item in themes],
        *[item.get("how_it_reinforces") for item in themes],
        *[item.get("field_opening") for item in themes],
        communication.get("main_message"), communication.get("honest_catch"),
        *[item.get("claim") for item in communication.get("permitted_claims") or []],
    ]
    prose = json.dumps(asserted_parts, ensure_ascii=False)
    if verdict.get("outcome") == "insufficient_differentiation" and _NEUTRAL_REWRITE.search(prose):
        raise ValueError("pursuit case rewrites the neutral no-leader verdict")
    if _ABSENCE_NEGATIVE.search(prose):
        raise ValueError("pursuit case turns missing public evidence into supplier inability")
    semantic_issues = pursuit_semantic_issues(artifact)
    if semantic_issues:
        raise ValueError("; ".join(semantic_issues))
    payload = copy.deepcopy(dict(artifact))
    supplied_hash = payload.pop("content_hash", None)
    supplied_id = payload.pop("pursuit_case_id", None)
    expected_hash = _hash(payload)
    if supplied_hash != expected_hash or supplied_id != "PC-" + _hash([expected_hash], 18):
        raise ValueError("pursuit case identity is invalid")
    return copy.deepcopy(dict(artifact))


_REPAIRABLE_ROOTS = {
    "buyer_opportunity_interpretation", "selected_supplier_position", "candidate_theses",
    "win_themes", "proof_architecture", "weakness_treatment", "pursue_conditions",
    "do_not_pursue_conditions", "communication_contract", "no_defensible_case",
}
_PROTECTED_PATH_KEYS = {
    "basis_ids", "canonical_citations", "thesis_id", "theme_id", "question_id",
    "selected_primary_thesis_id", "backup_thesis_id", "disposition", "confidence",
    "materiality", "verdict",
}


def _repair_patch_prompt(raw: Mapping[str, Any], error: str, verdict: Mapping[str, Any]) -> str:
    repairable_leaves = _repair_candidate_leaves(raw, error=error)
    existing_basis_ids = sorted({
        value for value in _all_strings(raw) if _ID.fullmatch(value)
    })
    return (
        "Produce a narrow string-replacement patch for one pursuit-case proposal that failed semantic validation. "
        "Correct every occurrence of the named upstream-meaning defects while preserving all unrelated content. "
        "Each replacement must be materially different from the current value. Rewrite the supplier-facing meaning; "
        "do not paste, negate, or paraphrase the validator error into the field. Follow the required correction "
        "attached to each offered leaf. "
        "Do not change IDs, basis_ids, citations, dispositions, confidence, materiality, selected supplier, neutral "
        "verdict, or strategy merely for style. Each path is a JSON path represented as an array of object keys and "
        "list indexes and must be one of the supplied repairable paths. Return strict JSON exactly: "
        "{\"replacements\":[{\"path\":[str|int],\"value\":str}],\"repair_complete\":true}. "
        "Use no more than 40 replacements and do not return the full proposal.\n\nVALIDATOR ERROR:\n"
        + error + "\n\nNEUTRAL OUTCOME:\n" + str(verdict.get("outcome"))
        + "\n\nPERMITTED EXISTING BASIS IDS (no new IDs):\n"
        + json.dumps(existing_basis_ids, ensure_ascii=False)
        + "\n\nREPAIRABLE OFFENDING STRING LEAVES:\n"
        + json.dumps(repairable_leaves, ensure_ascii=False, sort_keys=True)
    )


def _repair_candidate_leaves(raw: Mapping[str, Any], *, error: str = "") -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    patterns = list(_REPAIR_LEAF_PATTERNS)
    if "neutral" in error.lower() or "leader" in error.lower():
        patterns.append(_NEUTRAL_REWRITE)
    if "missing public evidence" in error.lower() or "supplier inability" in error.lower():
        patterns.append(_ABSENCE_NEGATIVE)

    def visit(value: Any, path: list[Any], key: str = "") -> None:
        if key in {"prohibited_claims", "must_not_claim"}:
            return
        if isinstance(value, str):
            if any(pattern.search(value) for pattern in patterns) or _unsafe_local_claim(value):
                candidates.append({
                    "path": copy.deepcopy(path), "value": value,
                    "required_correction": _repair_guidance(value, error=error),
                })
            return
        if isinstance(value, Mapping):
            for item_key, item in value.items():
                visit(item, [*path, item_key], item_key)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, [*path, index])

    visit(raw, [])
    return candidates


def _repair_guidance(value: str, *, error: str = "") -> list[str]:
    guidance: list[str] = []
    if re.search(r"\b(?:new or rare service category|novel procurement)\b", value, re.I):
        guidance.append(
            "State only that zero recorded exact-CPV buyer history limits the predictive value of held buyer "
            "history; do not characterise the procurement or category as new, novel or rare."
        )
    if re.search(r"\blikely justice[- ]involved\b", value, re.I):
        guidance.append(
            "Remove the unobserved population inference; adjacent work may be described only at the scope actually held."
        )
    if re.search(
        r"\bprice (?:weighting )?(?:is\s+)?(?:exceeds?|above|below|under)\s*\d+%|\b\d+%\s+price\b",
        value, re.I,
    ):
        guidance.append(
            "Remove the invented numeric threshold; require the actual evaluation weightings and assess their "
            "material effect without inventing a cutoff."
        )
    if re.search(r"\bpartner(?:ing)? (?:is not permitted|is forbidden)|\bwhich the instructions forbid\b", value, re.I):
        guidance.append(
            "State that partnerability and the permitted satisfaction route are unresolved and must be checked; "
            "do not invent either a prohibition or an available partner."
        )
    if re.search(r"\bor examples? from adjacent services\b", value, re.I):
        guidance.append(
            "Require two examples whose actual scope, population, setting and dates satisfy the forensic proof; "
            "adjacent classification alone is not an alternative satisfaction route."
        )
    if re.search(
        r"Care Inspectorate grades?.{0,180}\brelied[- ]upon services\b|"
        r"\brelied[- ]upon services\b.{0,180}Care Inspectorate grades?",
        value, re.I | re.S,
    ):
        guidance.append(
            "State the held gate exactly: grade 3 or above for each registered service, not only relied-upon services."
        )
    if _unsafe_local_claim(value):
        guidance.append(
            "State only that one recorded appointment supports bounded buyer familiarity unless scope or outcome "
            "evidence establishes more; do not infer local knowledge or performance."
        )
    if re.search(r"adjacent community support experience with West Lothian", value, re.I):
        guidance.append(
            "Separate the West Lothian appointment of unresolved scope from adjacent community-support evidence; "
            "do not describe them as the same experience."
        )
    if re.search(r"test[- ]of[- ]change.{0,180}\b(?:will|would) be (?:weighed|scored) positively\b", value, re.I | re.S):
        guidance.append(
            "Describe innovation only as an inferred possible consideration with unknown evaluation weight; do not "
            "claim positive scoring."
        )
    if ("neutral" in error.lower() or "leader" in error.lower()) and _NEUTRAL_REWRITE.search(value):
        guidance.append("Preserve the neutral verdict and do not introduce a buyer favourite, leader or winner.")
    if ("missing public evidence" in error.lower() or "supplier inability" in error.lower()) and _ABSENCE_NEGATIVE.search(value):
        guidance.append(
            "Recast missing public evidence as unresolved or requiring bidder confirmation; do not infer inability."
        )
    return guidance


def _apply_repair_patch(raw: Mapping[str, Any], patch: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not isinstance(patch, Mapping) or set(patch) != {"replacements", "repair_complete"}:
        raise ValueError("pursuit repair patch fields are invalid")
    if patch.get("repair_complete") is not True:
        raise ValueError("pursuit repair patch is incomplete")
    replacements = patch.get("replacements")
    if not isinstance(replacements, list) or not 1 <= len(replacements) <= 40:
        raise ValueError("pursuit repair patch replacement count is invalid")
    repaired = copy.deepcopy(dict(raw))
    receipt: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for item in replacements:
        if not isinstance(item, Mapping) or set(item) != {"path", "value"}:
            raise ValueError("pursuit repair replacement fields are invalid")
        path = item.get("path")
        value = item.get("value")
        if (
            not isinstance(path, list) or not path or len(path) > 8
            or not isinstance(path[0], str) or path[0] not in _REPAIRABLE_ROOTS
            or any(isinstance(part, bool) or not isinstance(part, (str, int)) for part in path)
            or any(isinstance(part, str) and part in _PROTECTED_PATH_KEYS for part in path)
            or not isinstance(value, str) or not value.strip()
        ):
            raise ValueError("pursuit repair replacement path or value is invalid")
        coordinate = tuple(path)
        if coordinate in seen:
            raise ValueError("pursuit repair patch contains duplicate paths")
        seen.add(coordinate)
        parent: Any = repaired
        for part in path[:-1]:
            if isinstance(parent, list):
                if not isinstance(part, int) or part < 0 or part >= len(parent):
                    raise ValueError("pursuit repair path does not resolve")
                parent = parent[part]
            elif isinstance(parent, Mapping):
                if not isinstance(part, str) or part not in parent:
                    raise ValueError("pursuit repair path does not resolve")
                parent = parent[part]
            else:
                raise ValueError("pursuit repair path crosses a scalar")
        leaf = path[-1]
        if isinstance(parent, list):
            if not isinstance(leaf, int) or leaf < 0 or leaf >= len(parent) or not isinstance(parent[leaf], str):
                raise ValueError("pursuit repair path does not end at a string")
            previous = parent[leaf]
            if previous.strip() == value.strip():
                raise ValueError("pursuit repair replacement is a no-op")
            parent[leaf] = value.strip()
        elif isinstance(parent, Mapping):
            if not isinstance(leaf, str) or leaf not in parent or not isinstance(parent[leaf], str):
                raise ValueError("pursuit repair path does not end at a string")
            previous = parent[leaf]
            if previous.strip() == value.strip():
                raise ValueError("pursuit repair replacement is a no-op")
            parent[leaf] = value.strip()
        else:
            raise ValueError("pursuit repair path does not end at a container")
        receipt.append({"path": path, "from": previous, "to": value.strip()})
    return repaired, receipt


def _apply_repair_patch_lenient(
    raw: Mapping[str, Any], patch: Mapping[str, Any], *,
    allowed_paths: Any = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply the safe subset of a model patch and receipt rejected coordinates.

    A semantic repair may correctly replace dozens of existing leaves while also
    proposing one additive or stale coordinate.  Rejecting the complete batch
    discards useful work; admitting the bad coordinate would weaken the
    replacement-only boundary.  This helper keeps both properties: every applied
    edit passes the strict single-replacement contract, and every rejected edit is
    retained for audit and the next validator-guided round.
    """
    if not isinstance(patch, Mapping) or set(patch) != {"replacements", "repair_complete"}:
        raise ValueError("pursuit repair patch fields are invalid")
    if patch.get("repair_complete") is not True:
        raise ValueError("pursuit repair patch is incomplete")
    replacements = patch.get("replacements")
    if not isinstance(replacements, list) or not 1 <= len(replacements) <= 40:
        raise ValueError("pursuit repair patch replacement count is invalid")

    repaired = copy.deepcopy(dict(raw))
    applied: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()
    allowed = {
        json.dumps(path, sort_keys=True, default=str)
        for path in (allowed_paths or [])
    } if allowed_paths is not None else None
    for item in replacements:
        coordinate = json.dumps((item or {}).get("path"), sort_keys=True, default=str)
        if allowed is not None and coordinate not in allowed:
            rejected.append({"replacement": copy.deepcopy(item), "reason": "path was not offered for repair"})
            continue
        if coordinate in seen:
            rejected.append({"replacement": copy.deepcopy(item), "reason": "duplicate path"})
            continue
        seen.add(coordinate)
        try:
            repaired, receipt = _apply_repair_patch(
                repaired, {"replacements": [copy.deepcopy(item)], "repair_complete": True},
            )
        except ValueError as exc:
            rejected.append({"replacement": copy.deepcopy(item), "reason": str(exc)})
            continue
        applied.extend(receipt)
    if not applied:
        raise ValueError("pursuit repair patch contained no applicable string replacements")
    return repaired, applied, rejected


def _seal(base: Mapping[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    artifact = {**copy.deepcopy(dict(base)), **copy.deepcopy(dict(raw))}
    payload = copy.deepcopy(artifact)
    payload.pop("pursuit_case_id")
    payload.pop("content_hash")
    artifact["content_hash"] = _hash(payload)
    artifact["pursuit_case_id"] = "PC-" + _hash([artifact["content_hash"]], 18)
    return artifact


def run_pursuit_planning(
    view: Mapping[str, Any], stage_c: Mapping[str, Any], winning_bar: Mapping[str, Any],
    local: Mapping[str, Any], verdict: Mapping[str, Any], selection: Mapping[str, Any],
    *, call: Callable[..., dict] = flash_json,
) -> dict[str, Any]:
    base = _base(stage_c, winning_bar, local, verdict, selection)
    raw = call(
        _prompt(view, base, verdict), model=MODEL, temperature=0.0, attempts=2,
        timeout=None, max_tokens=14000, stage="active_board_v2_pursuit_planning",
    )
    if not isinstance(raw, Mapping) or raw.get("error"):
        return {"runtime_status": "provider_failed", "error": str((raw or {}).get("error") or "non-object")}
    if set(raw) != _proposal_fields():
        return {"runtime_status": "validation_failed", "error": "pursuit proposal fields are invalid", "raw_proposal": raw}
    artifact = _seal(base, raw)
    repair = None
    try:
        accepted = validate_pursuit_case(artifact, view, stage_c, winning_bar, local, verdict, selection)
    except ValueError as exc:
        initial_error = str(exc)
        current_error = initial_error
        current = copy.deepcopy(dict(raw))
        rounds: list[dict[str, Any]] = []
        accepted = None
        for round_number in range(1, 4):
            repairable_leaves = _repair_candidate_leaves(current, error=current_error)
            if not repairable_leaves:
                return {
                    "runtime_status": "validation_failed", "error": current_error,
                    "raw_proposal": raw, "repaired_proposal": current,
                    "repair_rounds": rounds,
                    "repair_error": "validator failure has no safely identified repairable string leaves",
                }
            patch = call(
                _repair_patch_prompt(current, current_error, verdict), model=MODEL, temperature=0.0,
                attempts=2, timeout=None, max_tokens=6000,
                stage=f"active_board_v2_pursuit_planning_targeted_patch_repair_r{round_number}",
            )
            if not isinstance(patch, Mapping) or patch.get("error"):
                return {
                    "runtime_status": "validation_failed", "error": current_error,
                    "raw_proposal": raw, "repaired_proposal": current,
                    "repair_rounds": rounds, "repair_patch": patch,
                }
            try:
                repaired, patch_receipt, rejected_replacements = _apply_repair_patch_lenient(
                    current, patch,
                    allowed_paths=[item["path"] for item in repairable_leaves],
                )
            except ValueError as patch_exc:
                return {
                    "runtime_status": "validation_failed", "error": str(patch_exc),
                    "raw_proposal": raw, "repaired_proposal": current,
                    "repair_rounds": rounds, "repair_patch": patch,
                }
            artifact = _seal(base, repaired)
            round_receipt = {
                "round": round_number, "validator_input": current_error,
                "patch": copy.deepcopy(dict(patch)),
                "applied_replacements": patch_receipt,
                "rejected_replacements": rejected_replacements,
            }
            try:
                accepted = validate_pursuit_case(
                    artifact, view, stage_c, winning_bar, local, verdict, selection,
                )
            except ValueError as repair_exc:
                current_error = str(repair_exc)
                round_receipt["validator_output"] = current_error
                rounds.append(round_receipt)
                current = repaired
                continue
            round_receipt["validator_output"] = "accepted"
            rounds.append(round_receipt)
            current = repaired
            break
        if accepted is None:
            return {
                "runtime_status": "validation_failed", "error": current_error,
                "raw_proposal": raw, "repaired_proposal": current,
                "repair_rounds": rounds, "artifact": artifact,
            }
        repair = {
            "contract_version": "targeted_same_model_pursuit_patch_repair.v2",
            "rejected_reason": initial_error, "model": MODEL, "rounds": rounds,
        }
        raw = current
    return {
        "runtime_status": "completed", "model": MODEL, "view_id": view.get("view_id"),
        "pursuit_case": accepted, "raw_proposal": copy.deepcopy(dict(raw)),
        "semantic_repair": repair,
    }

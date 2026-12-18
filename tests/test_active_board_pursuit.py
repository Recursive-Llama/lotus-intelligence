import copy
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orgs/tender/scripts"))

from active_board_pursuit import (
    _apply_repair_patch, _apply_repair_patch_lenient, _seal,
    _repair_candidate_leaves, _repair_patch_prompt,
    pursuit_semantic_issues, validate_pursuit_case,
)


def _parents():
    stage_c = {"snapshot_id": "ACS-test", "content_hash": "stage-c-hash"}
    bar = {
        "contract_version": "stage_d_buyer_winning_bar.v1",
        "winning_bar_id": "DWB-test", "content_hash": "bar-hash",
    }
    local = {
        "contract_version": "stage_d_local_supplier_judgement.v1",
        "judgement_id": "DLJ-test", "content_hash": "local-hash",
        "winning_bar_id": "DWB-test", "supplier": {"supplier_id": 1, "name": "Regional Provider"},
    }
    verdict = {
        "contract_version": "stage_d_neutral_verdict.v1",
        "verdict_id": "DNV-test", "content_hash": "verdict-hash",
        "winning_bar_id": "DWB-test", "stage_c_snapshot_id": "ACS-test",
        "outcome": "insufficient_differentiation",
    }
    selection = {
        "contract_version": "seat2_commercial_selection.v1",
        "selection_id": "S2S-test", "content_hash": "selection-hash",
        "neutral_verdict_id": "DNV-test", "outcome": "selected_supplier",
        "selected_supplier_id": 1, "content_planning_permitted": True,
    }
    return stage_c, bar, local, verdict, selection


def _view():
    return {
        "working_memory": [{
            "section_id": "selected_supplier_truth_and_limits",
            "items": [{
                "canonical_id": "UND-1", "object_type": "board_understanding",
                "content": {"support": "bounded relationship and current registration"},
            }],
        }]
    }


def _proposal():
    return {
        "pursuit_posture": "conditional",
        "buyer_opportunity_interpretation": {
            "what_is_being_bought": "Specialist community support.",
            "what_matters_to_buyer": [{"statement": "Direct delivery proof matters.", "basis_ids": ["UND-1"]}],
            "evaluation_limitations": ["Evaluation weightings are not held."],
        },
        "selected_supplier_position": {
            "strengths": [{"statement": "Current adjacent regulated delivery is held.", "basis_ids": ["UND-1"]}],
            "relationship_and_trajectory": "One bounded buyer appointment is held; preference is not established.",
            "relative_position": "The neutral field remains insufficiently differentiated.",
            "honest_weaknesses": [{"statement": "Direct examples remain bidder confirmation.", "basis_ids": ["UND-1"]}],
            "evidence_limitations": ["No public performance evidence is held."],
        },
        "candidate_theses": [{
            "thesis_id": "PT1", "title": "Regulated bridge into specialist delivery",
            "buyer_truth": "The buyer requires specialist community support.",
            "supplier_truth": "Held evidence shows adjacent regulated delivery.",
            "combined_inference": "The supplier can frame a conditional route if direct examples are supplied.",
            "does_not_establish": "It does not establish forensic delivery or buyer preference.",
            "route_to_compete": "Lead with direct examples and use registration as supporting proof.",
            "commercial_use": "A precise proof-led opportunity read is useful.",
            "basis_ids": ["UND-1"], "confidence": "moderate",
            "reversal_conditions": ["Two qualifying examples would strengthen it."],
            "termination_conditions": ["No qualifying examples should stop pursuit."],
            "disposition": "primary",
        }, {
            "thesis_id": "PT2", "title": "Buyer familiarity as mobilisation support",
            "buyer_truth": "Mobilisation evidence may matter.",
            "supplier_truth": "One prior appointment is recorded.",
            "combined_inference": "Familiarity can support, but cannot carry, the case.",
            "does_not_establish": "It does not establish satisfaction or preference.",
            "route_to_compete": "Use only after direct delivery proof.",
            "commercial_use": "It reinforces the primary route.",
            "basis_ids": ["UND-1"], "confidence": "low",
            "reversal_conditions": ["Scope evidence could strengthen relevance."],
            "termination_conditions": ["Unrelated scope makes it non-leading."],
            "disposition": "backup",
        }],
        "selected_primary_thesis_id": "PT1", "backup_thesis_id": "PT2",
        "win_themes": [{
            "theme_id": "WT1", "theme": "Prove the specialist bridge",
            "how_it_reinforces": "It joins current regulated activity to direct examples.",
            "field_opening": "The field is not differentiated on public direct proof.",
            "must_not_claim": "Do not claim held forensic capability.", "basis_ids": ["UND-1"],
        }, {
            "theme_id": "WT2", "theme": "Use familiarity carefully",
            "how_it_reinforces": "It can reduce mobilisation uncertainty.",
            "field_opening": "A bounded buyer relationship is held.",
            "must_not_claim": "Do not claim buyer preference or satisfaction.", "basis_ids": ["UND-1"],
        }],
        "proof_architecture": [{
            "question_id": "PQ1", "question": "Which two qualifying examples will you rely on?",
            "evidence_needed": "Client, dates, scope, population, setting and reference.",
            "why_it_matters": "This is a mandatory proof gap.", "materiality": "mandatory",
            "effect_if_confirmed": "The primary route becomes credible.",
            "effect_if_not_confirmed": "Do not pursue on the current case.", "basis_ids": ["UND-1"],
        }],
        "weakness_treatment": [{
            "risk": "Direct examples are not publicly established.", "posture": "bidder_confirmation",
            "mitigation": "Obtain and test two attributable examples before bid commitment.",
            "partnerability": "Do not assume a partner; test whether the requirement must be held directly.",
            "basis_ids": ["UND-1"],
        }],
        "pursue_conditions": ["Two qualifying examples are confirmed."],
        "do_not_pursue_conditions": ["No qualifying examples can be evidenced."],
        "communication_contract": {
            "main_message": "There is a conditional route built on current regulated delivery and proof still to supply.",
            "honest_catch": "The public record does not establish the two direct examples.",
            "argument_order": ["Opportunity", "Route", "Proof", "Catch", "Questions"],
            "permitted_claims": [{
                "claim": "You have current adjacent regulated activity.",
                "required_qualifier": "Keep it adjacent, not forensic proof.", "basis_ids": ["UND-1"],
            }],
            "prohibited_claims": ["You are the buyer favourite."],
            "citation_ledger": [{"claim_key": "regulated_activity", "basis_ids": ["UND-1"]}],
        },
        "no_defensible_case": {"verdict": False, "reason": "A conditional proof-led case exists."},
        "neutral_verdict_preserved": True, "selected_supplier_preserved": True,
        "canonical_citations": {
            "winning_bar_id": "DWB-test", "local_judgement_id": "DLJ-test",
            "neutral_verdict_id": "DNV-test", "selection_id": "S2S-test",
        },
    }


def _case(proposal=None):
    stage_c, bar, local, verdict, selection = _parents()
    from active_board_pursuit import _base
    artifact = _seal(_base(stage_c, bar, local, verdict, selection), proposal or _proposal())
    return artifact, stage_c, bar, local, verdict, selection


def test_accepts_bounded_conditional_pursuit_case():
    artifact, stage_c, bar, local, verdict, selection = _case()
    accepted = validate_pursuit_case(artifact, _view(), stage_c, bar, local, verdict, selection)
    assert accepted["selected_primary_thesis_id"] == "PT1"
    assert accepted["pursuit_posture"] == "conditional"


def test_rejects_neutral_verdict_rewrite():
    proposal = _proposal()
    proposal["selected_supplier_position"]["relative_position"] = "The supplier is the clear leader."
    artifact, stage_c, bar, local, verdict, selection = _case(proposal)
    try:
        validate_pursuit_case(artifact, _view(), stage_c, bar, local, verdict, selection)
    except ValueError as exc:
        assert "neutral" in str(exc)
    else:
        raise AssertionError("neutral verdict rewrite should fail")


def test_rejects_missing_evidence_as_supplier_inability():
    proposal = _proposal()
    proposal["selected_supplier_position"]["honest_weaknesses"][0]["statement"] = (
        "The supplier lacks direct forensic capability."
    )
    artifact, stage_c, bar, local, verdict, selection = _case(proposal)
    try:
        validate_pursuit_case(artifact, _view(), stage_c, bar, local, verdict, selection)
    except ValueError as exc:
        assert "missing public evidence" in str(exc)
    else:
        raise AssertionError("absence-to-inability should fail")


def test_rejects_local_account_for_different_supplier():
    stage_c, bar, local, verdict, selection = _parents()
    local = copy.deepcopy(local)
    local["supplier"]["supplier_id"] = 2
    from active_board_pursuit import _base
    try:
        _base(stage_c, bar, local, verdict, selection)
    except ValueError as exc:
        assert "selected supplier" in str(exc)
    else:
        raise AssertionError("mismatched local account should fail")


def test_semantic_guard_preserves_upstream_meaning_in_pursuit_strategy():
    proposal = _proposal()
    proposal["pursue_conditions"].extend([
        "Proceed only if price weighting is below 30%.",
        "Treat zero buyer CPV history as a novel procurement.",
    ])
    proposal["weakness_treatment"][0]["partnerability"] = "Partnering is not permitted."
    issues = pursuit_semantic_issues(proposal)
    assert any("numeric price" in item for item in issues)
    assert any("new/rare" in item for item in issues)
    assert any("partnerability" in item for item in issues)


def test_semantic_guard_does_not_treat_explicit_prohibitions_as_assertions():
    proposal = _proposal()
    proposal["communication_contract"]["prohibited_claims"].extend([
        "Do not claim this is a novel procurement.",
        "Do not say price weighting is below 30%.",
    ])
    proposal["win_themes"][0]["must_not_claim"] = "Do not claim local systems knowledge."
    assert pursuit_semantic_issues(proposal) == []


def test_semantic_guard_accepts_bounded_denial_of_local_knowledge():
    proposal = _proposal()
    proposal["selected_supplier_position"]["relationship_and_trajectory"] = (
        "One recorded appointment supports bounded buyer familiarity; it does not establish local knowledge "
        "without scope or outcome evidence."
    )
    assert pursuit_semantic_issues(proposal) == []


def test_semantic_guard_accepts_not_proven_local_knowledge_wording():
    proposal = _proposal()
    proposal["selected_supplier_position"]["relationship_and_trajectory"] = (
        "The appointment gives bounded buyer familiarity, but not proven local knowledge, performance, "
        "or current preference."
    )
    assert pursuit_semantic_issues(proposal) == []


def test_semantic_guard_accepts_explicit_adjacent_non_substitution():
    proposal = _proposal()
    proposal["weakness_treatment"][0]["mitigation"] = (
        "Check the permitted satisfaction route; adjacent examples are not a substitute for the two-example gate."
    )
    assert pursuit_semantic_issues(proposal) == []


def test_targeted_patch_changes_only_permitted_string_leaves():
    proposal = _proposal()
    repaired, receipt = _apply_repair_patch(proposal, {
        "replacements": [{
            "path": ["pursue_conditions", 0],
            "value": "Two examples that meet the exact forensic proof test are confirmed.",
        }],
        "repair_complete": True,
    })
    assert repaired["pursue_conditions"][0].startswith("Two examples")
    assert repaired["candidate_theses"] == proposal["candidate_theses"]
    assert len(receipt) == 1

    try:
        _apply_repair_patch(proposal, {
            "replacements": [{
                "path": ["candidate_theses", 0, "basis_ids", 0], "value": "UND-invented",
            }],
            "repair_complete": True,
        })
    except ValueError as exc:
        assert "path" in str(exc)
    else:
        raise AssertionError("repair patch should not alter evidence IDs")


def test_lenient_patch_keeps_valid_replacements_and_receipts_invalid_addition():
    proposal = _proposal()
    repaired, applied, rejected = _apply_repair_patch_lenient(proposal, {
        "replacements": [{
            "path": ["pursue_conditions", 0],
            "value": "Two exact qualifying forensic examples are confirmed.",
        }, {
            "path": ["communication_contract", "prohibited_claims", 99],
            "value": "An attempted addition that must not be admitted.",
        }],
        "repair_complete": True,
    })
    assert repaired["pursue_conditions"][0].startswith("Two exact")
    assert len(applied) == 1
    assert len(rejected) == 1
    assert "string" in rejected[0]["reason"]


def test_repair_prompt_contains_only_validator_matched_leaves_not_full_proposal():
    proposal = _proposal()
    proposal["pursue_conditions"].append("Proceed only if price weighting is below 30%.")
    candidates = _repair_candidate_leaves(proposal)
    assert len(candidates) == 1
    assert candidates[0]["path"] == ["pursue_conditions", 1]
    assert candidates[0]["value"] == "Proceed only if price weighting is below 30%."
    assert "numeric threshold" in candidates[0]["required_correction"][0]
    prompt = _repair_patch_prompt(proposal, "numeric price threshold", {"outcome": "no_clear_leader"})
    assert "Proceed only if price weighting is below 30%." in prompt
    assert "Buyer familiarity as mobilisation support" not in prompt


def test_targeted_patch_rejects_no_op_replacement():
    proposal = _proposal()
    try:
        _apply_repair_patch(proposal, {
            "replacements": [{
                "path": ["pursue_conditions", 0],
                "value": proposal["pursue_conditions"][0],
            }],
            "repair_complete": True,
        })
    except ValueError as exc:
        assert "no-op" in str(exc)
    else:
        raise AssertionError("no-op repair should fail")

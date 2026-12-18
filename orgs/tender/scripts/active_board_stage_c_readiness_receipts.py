"""Deterministic, replayable receipts used by Stage C readiness v2.

The receipts in this module describe coverage and investigation posture only.  They
never turn a missing record into negative supplier evidence, and they deliberately
do not express a Stage D viability or selection conclusion.
"""

from __future__ import annotations

import copy
from typing import Any, Mapping, Sequence

from active_board_stage_c import _hash
from active_board_stage_c_intelligence import build_comparative_coverage_profile


COMPARATIVE_COVERAGE_RECEIPT_VERSION = "stage_c_comparative_coverage_receipt.v1"
FIELD_STABILITY_RECEIPT_VERSION = "stage_c_field_stability_receipt.v1"
REORIENTATION_CHECKPOINT_VERSION = "stage_c_reorientation_checkpoint.v1"

_POSTURES = {"present", "absent", "blocked"}
_ACTIONS = {
    "continue_current_route", "switch_question_or_route",
    "stop_for_stage_d_assessment", "stop_no_responsible_judgement",
}
_NON_TERMINAL_QUESTION_STATES = {"open", "funded", "queued", "in_progress", "pending"}
_SOURCE_AVAILABILITY = {
    "available", "blocked", "exhausted", "private_or_bidder_only", "unknown",
}
_TERMINAL_BASES = {
    "source_blocked", "unseeable_field", "budget_exhausted_provisional", "cannot_judge",
}


def _text(value: Any, label: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise ValueError(f"{label} is required")
    return value


def _ids(value: Any, label: str, *, allowed: set[int] | None = None, allow_empty: bool = False) -> list[int]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValueError(f"{label} must be a list")
    try:
        result = [int(item) for item in value]
    except (TypeError, ValueError):
        raise ValueError(f"{label} must contain supplier IDs") from None
    if len(result) != len(set(result)) or (not result and not allow_empty):
        raise ValueError(f"{label} must be unique and non-empty")
    if allowed is not None and not set(result) <= allowed:
        raise ValueError(f"{label} leaves the frozen supplier field")
    return result


def _identity(stage_c: Mapping[str, Any]) -> dict[str, Any]:
    required = ("board_id", "snapshot_id", "content_hash", "revision")
    if any(stage_c.get(key) in (None, "") for key in required):
        raise ValueError("receipt requires a sealed Stage C snapshot")
    revision = stage_c.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ValueError("Stage C revision is invalid")
    return {key: stage_c[key] for key in required}


def _sealed_identity(stage_c: Mapping[str, Any], label: str) -> dict[str, Any]:
    """Verify a complete Stage C artifact supplied by a trusted snapshot resolver."""
    if not isinstance(stage_c, Mapping) or stage_c.get("artifact_version") != "active_board_stage_c.v1":
        raise ValueError(f"{label} must be an actual sealed Stage C snapshot")
    identity = _identity(stage_c)
    created_at = _text(stage_c.get("created_at"), f"{label} created_at")
    payload = copy.deepcopy(dict(stage_c))
    supplied_snapshot_id = payload.pop("snapshot_id", None)
    supplied_content_hash = payload.pop("content_hash", None)
    expected_content_hash = _hash(payload, 64)
    expected_snapshot_id = "ACS-" + _hash([
        stage_c.get("board_id"), stage_c.get("revision"), created_at, expected_content_hash,
    ], 20)
    if supplied_content_hash != expected_content_hash or supplied_snapshot_id != expected_snapshot_id:
        raise ValueError(f"{label} seal or identity is forged")
    return identity


def _profile(stage_c: Mapping[str, Any]) -> dict[str, Any]:
    # This intentionally does not read an already-persisted profile.  A profile is
    # an evidence projection and must be recomputed from the board under review.
    return build_comparative_coverage_profile(stage_c, created_revision=int(stage_c["revision"]))


def _profile_identity(profile: Mapping[str, Any]) -> dict[str, str]:
    return {
        "structure_id": _text(profile.get("structure_id"), "comparative profile structure_id"),
        "content_hash": _text(profile.get("content_hash"), "comparative profile content_hash"),
        "source_state_hash": _text(profile.get("source_state_hash"), "comparative profile source_state_hash"),
    }


def _dimension_postures(
    profile: Mapping[str, Any], dimension_ids: Sequence[str], supplier_ids: Sequence[int], blocked: Mapping[str, str],
) -> dict[str, dict[str, str]]:
    dimensions = {str(item.get("dimension_id")): item for item in (profile.get("computed_values") or {}).get("dimensions") or []}
    if not dimension_ids or len(set(dimension_ids)) != len(dimension_ids) or not set(dimension_ids) <= set(dimensions):
        raise ValueError("material family dimension_ids do not resolve in current comparative profile")
    result: dict[str, dict[str, str]] = {}
    for supplier_id in supplier_ids:
        key = str(supplier_id)
        present = all((dimensions[dimension].get("values_by_supplier") or {}).get(key) is not None for dimension in dimension_ids)
        if key in blocked:
            if present:
                raise ValueError("blocked coverage posture conflicts with present comparative profile evidence")
            result[key] = {"posture": "blocked", "source_ref": blocked[key]}
        else:
            result[key] = {"posture": "present" if present else "absent"}
    return result


def build_comparative_coverage_receipt(
    stage_c: Mapping[str, Any], *, material_families: Sequence[Mapping[str, Any]],
    strong_comparative_claims: Sequence[Mapping[str, Any]],
    non_material_family_reasons: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build an input-derived comparative receipt for this exact board snapshot.

    A caller names only evidence families material to a stated strong claim.  The
    profile supplies each supplier's posture and every coverage floor result.
    """
    identity = _identity(stage_c)
    supplier_ids = _ids((stage_c.get("frozen_field") or {}).get("supplier_ids") or [], "frozen supplier cohort")
    profile = _profile(stage_c)
    family_inputs = list(material_families)
    claim_inputs = list(strong_comparative_claims)
    family_ids: set[str] = set()
    families: list[dict[str, Any]] = []
    for raw in family_inputs:
        if not isinstance(raw, Mapping):
            raise ValueError("material family must be an object")
        family_id = _text(raw.get("family_id"), "material family_id")
        if family_id in family_ids:
            raise ValueError("material family IDs must be unique")
        family_ids.add(family_id)
        dimensions = [_text(item, "material family dimension_id") for item in raw.get("dimension_ids") or []]
        blocked_raw = raw.get("blocked_supplier_source_refs") or {}
        if not isinstance(blocked_raw, Mapping):
            raise ValueError("blocked_supplier_source_refs must be an object")
        blocked = {str(int(key)): _text(value, "blocked coverage source_ref") for key, value in blocked_raw.items()}
        if not set(map(int, blocked)) <= set(supplier_ids):
            raise ValueError("blocked coverage supplier leaves the frozen supplier field")
        families.append({
            "family_id": family_id,
            "dimension_ids": dimensions,
            "why_needed": _text(raw.get("why_needed"), "material family why_needed"),
            "needed_for_claim_ids": sorted({_text(value, "comparative claim ID") for value in raw.get("needed_for_claim_ids") or []}),
            "postures_by_supplier": _dimension_postures(profile, dimensions, supplier_ids, blocked),
        })
    claims: list[dict[str, Any]] = []
    claim_ids: set[str] = set()
    for raw in claim_inputs:
        if not isinstance(raw, Mapping):
            raise ValueError("strong comparative claim must be an object")
        claim_id = _text(raw.get("claim_id"), "strong comparative claim ID")
        if claim_id in claim_ids:
            raise ValueError("strong comparative claim IDs must be unique")
        claim_ids.add(claim_id)
        cohort = _ids(raw.get("cohort_supplier_ids") or [], "claim cohort_supplier_ids", allowed=set(supplier_ids))
        claim_families = sorted({_text(value, "claim family_id") for value in raw.get("family_ids") or []})
        if not claim_families or not set(claim_families) <= family_ids:
            raise ValueError("strong comparative claim family_ids do not resolve")
        missing = sorted({supplier_id for family in families if family["family_id"] in claim_families
                          for supplier_id in cohort if family["postures_by_supplier"][str(supplier_id)]["posture"] != "present"})
        claims.append({
            "claim_id": claim_id, "description": _text(raw.get("description"), "strong comparative claim description"),
            "cohort_supplier_ids": cohort, "family_ids": claim_families,
            "floor_result": {"floor": "all_named_cohort_suppliers_present", "passed": not missing,
                             "coverage_only_missing_or_blocked_supplier_ids": missing},
        })
    if any(not family["needed_for_claim_ids"] or not set(family["needed_for_claim_ids"]) <= claim_ids for family in families):
        raise ValueError("each material family must name the strong comparative claim(s) for which it is needed")
    reasons = dict(non_material_family_reasons or {})
    all_dimensions = {str(item.get("dimension_id")) for item in (profile.get("computed_values") or {}).get("dimensions") or []}
    material_dimensions = {dimension for family in families for dimension in family["dimension_ids"]}
    if set(reasons) != all_dimensions - material_dimensions or any(not _text(reason, "non-material family reason") for reason in reasons.values()):
        raise ValueError("every current profile dimension must be material or have a non-material reason")
    all_present = all(
        posture["posture"] == "present" for family in families for posture in family["postures_by_supplier"].values()
    )
    status = "adequate" if all_present and all(claim["floor_result"]["passed"] for claim in claims) else "incomplete"
    receipt = {
        "receipt_id": "CCR-" + _hash([identity, _profile_identity(profile), families, claims], 16),
        "contract_version": COMPARATIVE_COVERAGE_RECEIPT_VERSION,
        **identity, "frozen_supplier_ids": supplier_ids,
        "current_comparative_profile": _profile_identity(profile),
        "material_families": families, "strong_comparative_claims": claims,
        "non_material_dimension_reasons": dict(sorted(reasons.items())), "status": status,
    }
    return receipt


def validate_comparative_coverage_receipt(stage_c: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(receipt, Mapping) or receipt.get("contract_version") != COMPARATIVE_COVERAGE_RECEIPT_VERSION:
        raise ValueError("invalid comparative coverage receipt contract")
    forbidden = {"comparable_coverage", "strong_comparative_claims_coverage_passed"} & set(receipt)
    if forbidden:
        raise ValueError("comparative coverage status is derived; unchecked boolean is not permitted")
    identity = _identity(stage_c)
    if any(receipt.get(key) != value for key, value in identity.items()):
        raise ValueError("comparative coverage receipt is stale for this Stage C snapshot")
    expected = build_comparative_coverage_receipt(
        stage_c, material_families=receipt.get("material_families") or [],
        strong_comparative_claims=receipt.get("strong_comparative_claims") or [],
        non_material_family_reasons=receipt.get("non_material_dimension_reasons") or {},
    )
    if dict(receipt) != expected:
        raise ValueError("comparative coverage receipt is not the current recomputed receipt")
    return copy.deepcopy(expected)


def _active_broad_question_ids(stage_c: Mapping[str, Any]) -> set[str]:
    frozen = set(_ids((stage_c.get("frozen_field") or {}).get("supplier_ids") or [], "frozen supplier cohort"))
    result = set()
    for question in (stage_c.get("investigation_state") or {}).get("uncertainties") or []:
        if str(question.get("status") or "") not in _NON_TERMINAL_QUESTION_STATES:
            continue
        ids = {int(value) for value in question.get("supplier_ids") or []}
        if question.get("scope") == "comparative_field" and ids == frozen:
            result.add(_text(question.get("question_id"), "broad question_id"))
    return result


def build_field_stability_receipt(
    stage_c: Mapping[str, Any], *, plausibly_capable_supplier_ids: Sequence[int], unknown_supplier_ids: Sequence[int],
    material_routes_or_questions: Sequence[Mapping[str, Any]], prior_stage_c: Mapping[str, Any] | None = None,
    prior_plausibly_capable_supplier_ids: Sequence[int] | None = None,
) -> dict[str, Any]:
    identity = _identity(stage_c)
    supplier_ids = _ids((stage_c.get("frozen_field") or {}).get("supplier_ids") or [], "frozen supplier cohort")
    plausible = _ids(plausibly_capable_supplier_ids, "plausibly_capable_supplier_ids", allowed=set(supplier_ids), allow_empty=True)
    unknown = _ids(unknown_supplier_ids, "unknown_supplier_ids", allowed=set(supplier_ids), allow_empty=True)
    if set(plausible) & set(unknown):
        raise ValueError("plausibly capable and unknown supplier IDs must not overlap")
    prior = None
    if prior_stage_c is not None:
        prior_identity = _sealed_identity(prior_stage_c, "prior Stage C snapshot")
        if prior_identity["board_id"] != identity["board_id"] or prior_identity["revision"] >= identity["revision"]:
            raise ValueError("stability comparison requires an earlier checkpoint for the same board")
        prior_frozen = _ids((prior_stage_c.get("frozen_field") or {}).get("supplier_ids") or [], "prior frozen supplier cohort")
        if prior_frozen != supplier_ids:
            raise ValueError("stability comparison requires the exact same frozen field")
        prior_cohort = _ids(prior_plausibly_capable_supplier_ids or [], "prior plausibly_capable_supplier_ids", allowed=set(supplier_ids), allow_empty=True)
        prior = {**prior_identity, "plausibly_capable_supplier_ids": prior_cohort,
                 "cohort_hash": _hash(prior_cohort, 32)}
    known = {item.get("question_id") for item in (stage_c.get("investigation_state") or {}).get("uncertainties") or []}
    routes = []
    for raw in material_routes_or_questions:
        if not isinstance(raw, Mapping):
            raise ValueError("material route/question must be an object")
        canonical_id = _text(raw.get("canonical_id"), "material route/question canonical_id")
        if canonical_id not in known:
            raise ValueError("material route/question canonical ID does not resolve")
        effect = str(raw.get("cohort_effect") or "")
        if effect not in {"could_add_or_remove", "cannot_alter"}:
            raise ValueError("material route/question cohort_effect is invalid")
        routes.append({"canonical_id": canonical_id, "route": _text(raw.get("route"), "material route"),
                       "source_availability": _source_availability(raw.get("source_availability")),
                       "cohort_effect": effect, "why_material": _text(raw.get("why_material"), "material route why_material")})
    if {item["canonical_id"] for item in routes} != _active_broad_question_ids(stage_c):
        raise ValueError("field stability receipt must account for every live broad field question")
    prior_ids = set((prior or {}).get("plausibly_capable_supplier_ids") or [])
    added, removed = sorted(set(plausible) - prior_ids), sorted(prior_ids - set(plausible))
    broad_live = any(
        item["cohort_effect"] != "cannot_alter"
        and item["source_availability"] in {"available", "unknown"}
        for item in routes
    )
    status = "unstable" if prior and (added or removed) else (
        "stable" if prior and not unknown and not broad_live else "not_established"
    )
    receipt = {
        "receipt_id": "FSR-" + _hash([identity, prior, plausible, unknown, routes], 16),
        "contract_version": FIELD_STABILITY_RECEIPT_VERSION, **identity,
        "frozen_supplier_ids": supplier_ids,
        "plausibly_capable_investigation_posture": {
            "supplier_ids": plausible, "unknown_supplier_ids": unknown,
            "basis": "coverage_qualified_investigation_posture", "stage_d_viability_asserted": False,
        },
        "prior_checkpoint": prior, "added_supplier_ids": added, "removed_supplier_ids": removed,
        "unknown_supplier_ids": unknown, "material_routes_or_questions": sorted(routes, key=lambda item: item["canonical_id"]),
        "status": status,
    }
    return receipt


def validate_field_stability_receipt(
    stage_c: Mapping[str, Any], receipt: Mapping[str, Any], *,
    prior_stage_c: Mapping[str, Any] | None = None,
    prior_plausibly_capable_supplier_ids: Sequence[int] | None = None,
) -> dict[str, Any]:
    if not isinstance(receipt, Mapping) or receipt.get("contract_version") != FIELD_STABILITY_RECEIPT_VERSION:
        raise ValueError("invalid field stability receipt contract")
    if {"stable", "field_stable"} & set(receipt):
        raise ValueError("field stability status is derived; unchecked boolean is not permitted")
    identity = _identity(stage_c)
    if any(receipt.get(key) != value for key, value in identity.items()):
        raise ValueError("field stability receipt is stale for this Stage C snapshot")
    posture = receipt.get("plausibly_capable_investigation_posture") or {}
    if posture.get("basis") != "coverage_qualified_investigation_posture" or posture.get("stage_d_viability_asserted") is not False:
        raise ValueError("field stability posture must not assert Stage D viability")
    prior = receipt.get("prior_checkpoint")
    prior_stage = None
    prior_cohort = None
    if prior is not None:
        if not isinstance(prior, Mapping):
            raise ValueError("prior stability checkpoint is invalid")
        required = {"board_id", "snapshot_id", "content_hash", "revision", "plausibly_capable_supplier_ids", "cohort_hash"}
        if not required <= set(prior) or prior.get("cohort_hash") != _hash(prior.get("plausibly_capable_supplier_ids") or [], 32):
            raise ValueError("prior stability checkpoint is not replayable")
        if prior_stage_c is None:
            raise ValueError("prior stability checkpoint requires an explicit trusted prior Stage C snapshot")
        prior_identity = _sealed_identity(prior_stage_c, "prior Stage C snapshot")
        if any(prior.get(key) != value for key, value in prior_identity.items()):
            raise ValueError("prior stability checkpoint identity does not match the trusted prior Stage C snapshot")
        prior_frozen = _ids(
            (prior_stage_c.get("frozen_field") or {}).get("supplier_ids") or [],
            "trusted prior frozen supplier cohort",
        )
        if prior_frozen != _ids(receipt.get("frozen_supplier_ids") or [], "receipt frozen supplier cohort"):
            raise ValueError("prior stability checkpoint frozen field does not match the trusted prior Stage C snapshot")
        if prior_plausibly_capable_supplier_ids is None:
            raise ValueError("prior stability checkpoint requires an explicit trusted prior investigation cohort")
        prior_cohort = _ids(
            prior_plausibly_capable_supplier_ids, "trusted prior plausibly_capable_supplier_ids",
            allowed=set(prior_frozen), allow_empty=True,
        )
        if prior.get("plausibly_capable_supplier_ids") != prior_cohort:
            raise ValueError("prior stability checkpoint cohort does not match the trusted prior investigation cohort")
        prior_stage = prior_stage_c
    expected = build_field_stability_receipt(
        stage_c,
        plausibly_capable_supplier_ids=posture.get("supplier_ids") or [], unknown_supplier_ids=receipt.get("unknown_supplier_ids") or [],
        material_routes_or_questions=receipt.get("material_routes_or_questions") or [],
        prior_stage_c=prior_stage, prior_plausibly_capable_supplier_ids=prior_cohort,
    )
    if dict(receipt) != expected:
        raise ValueError("field stability receipt is not input-derived")
    return copy.deepcopy(expected)


def _source_availability(value: Any) -> str:
    value = _text(value, "source availability")
    if value not in _SOURCE_AVAILABILITY:
        raise ValueError("source availability must be an exact enum")
    return value


def validate_reorientation_checkpoint(
    stage_c: Mapping[str, Any], checkpoint: Mapping[str, Any], *, stage_d_assessable: bool = False,
    comparative_coverage_adequate: bool = False, field_stable: bool = False,
) -> dict[str, Any]:
    """Validate one planner-owned proposal without making a route choice."""
    if not isinstance(checkpoint, Mapping) or checkpoint.get("contract_version") != REORIENTATION_CHECKPOINT_VERSION:
        raise ValueError("invalid reorientation checkpoint contract")
    allowed = {
        "contract_version", "board_id", "snapshot_id", "content_hash", "revision", "recommended_action",
        "material_changes", "active_question_id", "active_route", "alternative_question_or_route",
        "source_availability", "expected_decision_effect", "diminishing_return_evidence",
        "resource_budget", "resource_usage", "rationale", "supporting_canonical_ids",
        "terminal_basis", "terminal_canonical_blocker_ids", "terminal_receipt_ids",
        "no_viable_material_source_route_within_ceiling", "terminal_reason",
    }
    if set(checkpoint) - allowed:
        raise ValueError("reorientation checkpoint contains unsupported or model-private fields")
    identity = _identity(stage_c)
    if any(checkpoint.get(key) != value for key, value in identity.items()):
        raise ValueError("reorientation checkpoint is stale for this Stage C snapshot")
    action = str(checkpoint.get("recommended_action") or "")
    if action not in _ACTIONS:
        raise ValueError("reorientation checkpoint action is invalid")
    forbidden_words = ("winner", "rank", "select supplier", "viable supplier", "model reasoning")
    text = " ".join(str(checkpoint.get(key) or "") for key in ("rationale", "expected_decision_effect")) .lower()
    if any(word in text for word in forbidden_words):
        raise ValueError("reorientation checkpoint crosses the Stage C judgement boundary")
    required_text = ("active_question_id", "active_route", "alternative_question_or_route", "source_availability", "expected_decision_effect", "diminishing_return_evidence", "rationale")
    for key in required_text:
        _text(checkpoint.get(key), key)
    _source_availability(checkpoint.get("source_availability"))
    state = stage_c.get("investigation_state") or {}
    questions = {str(item.get("question_id")) for item in state.get("uncertainties") or []}
    if str(checkpoint.get("active_question_id")) not in questions:
        raise ValueError("reorientation checkpoint active question does not resolve")
    changes = checkpoint.get("material_changes")
    supporting = checkpoint.get("supporting_canonical_ids")
    if not isinstance(changes, list) or not all(_text(item, "material change") for item in changes):
        raise ValueError("reorientation checkpoint material_changes must be a text list")
    canonical_ids = questions | {
        str(item.get(key)) for collection, key in (
            ("research_tasks", "task_id"), ("evidence_structures", "structure_id"),
            ("board_understandings", "understanding_id"), ("trail", "trail_id"),
            ("material_gaps", "gap_id"), ("downstream_questions", "question_id"),
        ) for item in state.get(collection) or [] if item.get(key)
    }
    if not isinstance(supporting, list) or not supporting or not set(map(str, supporting)) <= canonical_ids:
        raise ValueError("reorientation checkpoint supporting canonical IDs do not resolve")
    budget = checkpoint.get("resource_budget") or {}
    usage = checkpoint.get("resource_usage") or {}
    if not isinstance(budget, Mapping) or not isinstance(usage, Mapping) or not budget or set(budget) != set(usage):
        raise ValueError("reorientation checkpoint requires configured resource budget and usage")
    for key in budget:
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in (budget[key], usage[key])) or usage[key] > budget[key]:
            raise ValueError("reorientation checkpoint resource budget/usage is invalid")
    if action == "stop_for_stage_d_assessment" and not (
        stage_d_assessable and comparative_coverage_adequate and field_stable
    ):
        raise ValueError("stop reorientation checkpoint lacks v2 assessability, coverage or stability preconditions")
    terminal_fields = {
        "terminal_basis", "terminal_canonical_blocker_ids", "terminal_receipt_ids",
        "no_viable_material_source_route_within_ceiling", "terminal_reason",
    }
    if action != "stop_no_responsible_judgement":
        if terminal_fields & set(checkpoint):
            raise ValueError("only stop_no_responsible_judgement may carry a terminal basis")
        return copy.deepcopy(dict(checkpoint))
    if checkpoint.get("terminal_basis") not in _TERMINAL_BASES:
        raise ValueError("stop_no_responsible_judgement requires a typed terminal_basis")
    blockers = checkpoint.get("terminal_canonical_blocker_ids")
    if not isinstance(blockers, list) or not blockers or not set(map(str, blockers)) <= canonical_ids:
        raise ValueError("terminal canonical blocker IDs do not resolve")
    receipt_ids = {
        str(item.get("receipt_id")) for item in state.get("receipts") or [] if item.get("receipt_id")
    }
    terminal_receipts = checkpoint.get("terminal_receipt_ids")
    if not isinstance(terminal_receipts, list) or not terminal_receipts or not set(map(str, terminal_receipts)) <= receipt_ids:
        raise ValueError("terminal receipt IDs do not resolve")
    if checkpoint.get("no_viable_material_source_route_within_ceiling") is not True:
        raise ValueError("stop_no_responsible_judgement requires no viable material source route within the configured ceiling")
    if _source_availability(checkpoint.get("source_availability")) in {"available", "unknown"} and any(
        usage[key] < budget[key] for key in budget
    ):
        raise ValueError("available or unknown source route retains capacity within the configured ceiling")
    terminal_reason = _text(checkpoint.get("terminal_reason"), "terminal_reason")
    prohibited_terminal_meanings = (
        "no_credible_field", "no credible field", "supplier inability", "supplier unable",
        "supplier is unable", "supplier cannot", "supplier lacks", "supplier capacity",
        "buyer pick", "buyer selection", "choose a supplier", "selected supplier",
        "buyer chooses", "buyer should choose",
    )
    terminal_text = " ".join((terminal_reason, str(checkpoint.get("rationale") or ""))).lower()
    if any(value in terminal_text for value in prohibited_terminal_meanings):
        raise ValueError("stop_no_responsible_judgement cannot express a field conclusion, supplier inability or buyer pick")
    return copy.deepcopy(dict(checkpoint))

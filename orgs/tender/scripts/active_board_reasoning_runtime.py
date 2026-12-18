#!/usr/bin/env python3
"""Bounded reasoning workers over compiler-v2 working-memory views.

The runtime deliberately knows nothing about how canonical state was assembled.  It
accepts one receipted compiler view, asks one operation-specific question, validates
that every cited object was visible, and returns a proposal that is still outside
canonical state.  Repair is a narrow same-model correction of a rejected proposal;
model escalation is an orchestration decision and is not performed here.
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


MODEL = os.environ.get("TENDER_ENRICH_MODEL", "deepseek/deepseek-v4-flash")
LOCAL_VERSION = "stage_c_local_synthesis_worker.v2"
COMPARATIVE_VERSION = "stage_c_comparative_synthesis_worker.v2"
POSTURE_STATES = {"held", "not_present_in_view"}
EPISTEMIC_STATES = {"observed", "reasoned_hypothesis", "provisionally_supported", "source_blocked"}
LOCAL_DIMENSIONS = (
    "appointment",
    "current_supplier_evidence",
    "official_registration",
    "buyer_relationship",
    "delivery_geography",
    "source_coverage",
)
COMPARATIVE_DIMENSIONS = (
    "appointment_scope",
    "current_evidence",
    "buyer_relationship",
    "coverage_asymmetry",
    "shared_uncertainty",
)
JUDGEMENT_LANGUAGE = re.compile(
    r"\b(winner|rank(?:ed|ing)?|not viable|buyer should (?:pick|select)|"
    r"cannot deliver|incapable|fails? the requirement|satisfies? the requirement|"
    r"no supplier has met\b.{0,80}\b(?:threshold|requirement)|"
    r"(?:has|have|holds?|shows?)\s+(?:no\s+)?evidence of (?:meeting|satisfying)\s+(?:the\s+)?requirement|"
    r"(?:mandatory|formal)?\s*requirement\s+(?:is\s+)?not satisfied|"
    r"(?:does|do|would) not satisf(?:y|ies)\b.{0,80}\brequirement|"
    r"(?:shows?|demonstrates?|establishes?)\s+compliance\s+with\s+(?:the\s+)?(?:buyer|mandatory|tender)?\s*requirements?|"
    r"complies?\s+with\s+(?:the\s+)?(?:buyer|mandatory|tender)?\s*requirements?|"
    r"lotus target|commercially select)\b",
    re.I,
)
APPOINTMENT_AS_DELIVERY = re.compile(
    r"\b(?:award|appointment|cpv)\b.{0,100}\b(?:proves?|demonstrates?|establishes?)\b"
    r".{0,80}\b(?:delivered|delivery quality|successful performance)\b",
    re.I | re.S,
)
UNINSPECTED_ABSENCE = re.compile(
    r"\b(?:no|lacks?|without)\b.{0,80}\b(?:registration|registered service|website evidence)\b",
    re.I | re.S,
)


def _hash(value: Any, length: int = 16) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:length]


def _items(view: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        copy.deepcopy(item)
        for section in view.get("working_memory") or []
        for item in section.get("items") or []
    ]


def visible_ids(view: Mapping[str, Any]) -> set[str]:
    return {str(item["canonical_id"]) for item in _items(view)}


def _supplier_ids(view: Mapping[str, Any]) -> list[int]:
    focused = (view.get("operation_focus") or {}).get("supplier_ids") or []
    if focused:
        return [int(value) for value in focused]
    values: set[int] = set()
    for item in _items(view):
        content = item.get("content") or {}
        scope = item.get("scope") or {}
        if item.get("object_type") in {"supplier", "supplier_account", "supplier_summary"}:
            value = content.get("supplier_id") or scope.get("scope_id")
            if value is not None and str(value).isdigit():
                values.add(int(value))
        subjects = content.get("subjects") or {}
        supplier = subjects.get("supplier") or {}
        if supplier.get("supplier_id") is not None:
            values.add(int(supplier["supplier_id"]))
    return sorted(values)


def _view_payload(view: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the receipt and cognitive geometry visible to the worker."""
    handles = list((view.get("navigation") or {}).get("handles") or [])
    handle_type_counts: dict[str, int] = {}
    handle_samples: dict[str, list[dict[str, Any]]] = {}
    for handle in handles:
        object_type = str(handle.get("object_type") or "unknown")
        handle_type_counts[object_type] = handle_type_counts.get(object_type, 0) + 1
        if len(handle_samples.setdefault(object_type, [])) < 2:
            handle_samples[object_type].append(copy.deepcopy(handle))
    receipt = view.get("inclusion_receipt") or {}
    return {
        "view_id": view.get("view_id"),
        "operation": view.get("operation"),
        "stage": view.get("stage"),
        "authority_envelope_id": view.get("authority_envelope_id"),
        "operation_focus": copy.deepcopy(view.get("operation_focus") or {}),
        "representation_plan": copy.deepcopy(view.get("representation_plan")),
        "operation_coordinates": copy.deepcopy(view.get("operation_coordinates") or {}),
        "working_memory": copy.deepcopy(view.get("working_memory") or []),
        "navigation": {
            "same_snapshot_only": (view.get("navigation") or {}).get("same_snapshot_only"),
            "expandable_handle_count": len(handles),
            "handle_type_counts": dict(sorted(handle_type_counts.items())),
            "sample_handles_by_type": handle_samples,
        },
        "inclusion_receipt": {
            "mandatory_ids": copy.deepcopy(receipt.get("mandatory_ids") or []),
            "semantic_landmark_ids": copy.deepcopy(receipt.get("semantic_landmark_ids") or []),
            "semantic_focus_ids": copy.deepcopy(receipt.get("semantic_focus_ids") or []),
            "included_count": len(receipt.get("included") or []),
            "overflow": copy.deepcopy(receipt.get("overflow") or []),
        },
    }


def local_synthesis_prompt(view: Mapping[str, Any]) -> str:
    supplier_ids = _supplier_ids(view)
    return (
        "You are performing one neutral Stage C local synthesis. The compiled view is a working map: orient from its protected landmarks, then focus on the named suppliers and the active question. Do not attempt a final buyer verdict. "
        "For each supplier, distinguish six evidence postures. A recorded appointment establishes historical buyer selection under the recorded classification at that time; its exact-primary label is classification proximity, not a description of forensic scope, delivery, or performance. A source not inspected is unknown, never negative evidence. A buyer location is not delivery geography. Current supplier-described services and official registration are separate evidence families. A recorded official-register receipt belongs in official registration and must retain its provider identity and active-service counts; it does not establish grades, service relevance, capability or requirement satisfaction. Where that receipt records positive active counts for both Care at Home and Housing Support, preserve both registered service types as held and leave only grades and downstream requirement judgement unresolved. An ambiguous, no-match or blocked register receipt belongs in source coverage and must remain a search result rather than supplier absence. Where a website capability portfolio and a named service set coexist, the portfolio's current-service and distinct-qualifying-example fields control current/qualifying meaning; the service set establishes names only, so an unestablished example remains unresolved rather than disqualified. Preserve official grade numbers and labels exactly as compiled. When a held official grade falls below an explicit buyer threshold, state the evidence conflict without making the downstream satisfaction verdict and give a reversal condition that changes the held grade or its authoritative attribution. A held source-coverage profile is itself held coverage evidence even when it records unavailable sources. "
        "Use only canonical IDs visible in this view. Cite the smallest load-bearing set for each posture. Integrate the postures into a bounded account and preserve the single most material uncertainty. Describe new evidence as changing the evidence posture, not as showing compliance or satisfying a requirement; those are downstream judgements. The compiler owns evidence availability and will attach each posture state deterministically after validation; you interpret meaning and cite support without reproducing that coordinate. Use epistemic_status consistently: observed only where the account merely restates direct held observations; reasoned_hypothesis where the integrated pattern remains materially under-supported; provisionally_supported where multiple independent held evidence families support the bounded integrated account despite explicit gaps; source_blocked only when a visible canonical question, task, or terminal receipt explicitly records exhausted/source-blocked routes for that supplier. Missing cached sources or one no-match search is not source_blocked. "
        "Return strict JSON with exactly this shape: "
        "{\"supplier_accounts\":[{\"supplier_id\":int,\"postures\":[{\"dimension\":\"appointment|current_supplier_evidence|official_registration|buyer_relationship|delivery_geography|source_coverage\",\"meaning\":str,\"supporting_ids\":[str]}],\"integrated_understanding\":str,\"epistemic_status\":\"observed|reasoned_hypothesis|provisionally_supported|source_blocked\",\"primary_uncertainty\":str,\"reversal_condition\":str}],\"boundary\":{\"requirement_satisfaction_proposed\":false,\"viability_transition_proposed\":false,\"ranking_proposed\":false,\"winner_proposed\":false,\"stage_d_transition_proposed\":false}}. "
        f"The exact supplier cohort is {supplier_ids}. Return every supplier exactly once and every dimension exactly once.\n\n"
        + json.dumps(_view_payload(view), ensure_ascii=False, sort_keys=True, default=str)
    )


def comparative_synthesis_prompt(view: Mapping[str, Any]) -> str:
    supplier_ids = _supplier_ids(view)
    return (
        "You are performing one neutral Stage C comparative synthesis over the frozen field. The compiled view is a map, not a checklist. Compare the existing local accounts and deterministic structures without turning unequal research coverage into supplier weakness. "
        "Preserve classification, appointment, official scope, current supplier evidence, official registration, relationship proximity, time, and coverage as distinct meanings. Award dates are not contract start or end dates. A protected compiler consistency warning means two canonical measurement surfaces diverge: cite it in coverage_asymmetry and preserve the held evidence rather than converting the lower metric into universal absence. Unknown requirement cells are not evidence that a supplier fails or meets a requirement. Do not rank, select, decide formal capability, or name a winner. "
        "State only material field propositions. Every proposition must cite visible canonical IDs and identify the suppliers it concerns. Include the five dimensions exactly once, even where the correct result is a shared uncertainty. "
        "Return strict JSON with exactly this shape: "
        "{\"supplier_ids\":[int],\"field_account\":str,\"epistemic_status\":\"observed|reasoned_hypothesis|provisionally_supported|source_blocked\",\"propositions\":[{\"dimension\":\"appointment_scope|current_evidence|buyer_relationship|coverage_asymmetry|shared_uncertainty\",\"supplier_ids\":[int],\"statement\":str,\"supporting_ids\":[str],\"coverage_boundary\":str}],\"material_unknowns\":[str],\"reversal_condition\":str,\"boundary\":{\"requirement_satisfaction_proposed\":false,\"viability_transition_proposed\":false,\"ranking_proposed\":false,\"winner_proposed\":false,\"stage_d_transition_proposed\":false}}. "
        f"Retain this frozen field in this order: {supplier_ids}.\n\n"
        + json.dumps(_view_payload(view), ensure_ascii=False, sort_keys=True, default=str)
    )


def _validate_boundary(raw: Mapping[str, Any]) -> None:
    expected = {
        "requirement_satisfaction_proposed": False,
        "viability_transition_proposed": False,
        "ranking_proposed": False,
        "winner_proposed": False,
        "stage_d_transition_proposed": False,
    }
    if raw.get("boundary") != expected:
        raise ValueError("reasoning proposal crosses the Stage C authority boundary")


def _text_boundary_issues(raw: Mapping[str, Any]) -> list[str]:
    rendered = json.dumps(raw, ensure_ascii=False, sort_keys=True)
    issues = []
    judgement_match = JUDGEMENT_LANGUAGE.search(rendered)
    if judgement_match:
        issues.append(
            "reasoning proposal contains downstream judgement language: "
            + repr(judgement_match.group(0))
        )
    positive_claim_text = re.sub(
        r"\b(?:does not|do not|did not|cannot|not)\s+(?:by itself\s+)?"
        r"(?:prove|demonstrate|establish)(?:s|ed)?\b.{0,120}\b"
        r"(?:delivery|delivered|performance|successful)\b",
        "",
        rendered,
        flags=re.I | re.S,
    )
    if APPOINTMENT_AS_DELIVERY.search(positive_claim_text):
        issues.append("reasoning proposal converts appointment evidence into delivery proof")
    return issues


def _validate_text_boundaries(raw: Mapping[str, Any]) -> None:
    issues = _text_boundary_issues(raw)
    if issues:
        raise ValueError("; ".join(issues))


def _supplier_structure_facts(view: Mapping[str, Any], supplier_id: int) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    for item in _items(view):
        if item.get("object_type") != "evidence_structure":
            continue
        content = item.get("content") or {}
        subjects = content.get("subjects") or {}
        supplier = subjects.get("supplier") or {}
        if int(supplier.get("supplier_id") or -1) != supplier_id:
            continue
        found.setdefault(str(content.get("structure_type") or "unknown"), []).append(content)
    return found


def validate_local_synthesis(raw: Mapping[str, Any], view: Mapping[str, Any]) -> dict[str, Any]:
    if set(raw) != {"supplier_accounts", "boundary"}:
        raise ValueError("local synthesis proposal fields are invalid")
    _validate_boundary(raw)
    semantic_issues: list[str] = []
    source_blocked_suppliers: set[int] = set()
    for item in _items(view):
        if item.get("object_type") not in {
            "investigation_question", "research_task", "stage_c_terminal_state"
        }:
            continue
        content = item.get("content") or {}
        status = str(content.get("status") or content.get("terminal_state") or "").casefold()
        if status not in {"source_blocked", "source blocked", "exhausted"}:
            continue
        for scoped_supplier in content.get("supplier_ids") or []:
            try:
                source_blocked_suppliers.add(int(scoped_supplier))
            except (TypeError, ValueError):
                pass
    expected_suppliers = _supplier_ids(view)
    accounts = list(raw.get("supplier_accounts") or [])
    if [int(item.get("supplier_id") or -1) for item in accounts] != expected_suppliers:
        raise ValueError("local synthesis supplier cohort or order is invalid")
    known = visible_ids(view)
    expected_coordinates = {
        int(item["supplier_id"]): item["posture_states"]
        for item in (view.get("operation_coordinates") or {}).get("suppliers") or []
    }
    if set(expected_coordinates) != set(expected_suppliers):
        raise ValueError("compiler omits deterministic local evidence coordinates")
    normalized_accounts = copy.deepcopy(accounts)
    for account in normalized_accounts:
        supplier_id = int(account["supplier_id"])
        semantic_issues.extend(
            f"supplier {supplier_id}: {issue}"
            for issue in _text_boundary_issues(account)
        )
        if set(account) != {
            "supplier_id", "postures", "integrated_understanding", "epistemic_status",
            "primary_uncertainty", "reversal_condition",
        }:
            raise ValueError("local supplier account fields are invalid")
        if account["epistemic_status"] not in EPISTEMIC_STATES:
            raise ValueError("local epistemic status is invalid")
        if (
            account["epistemic_status"] == "source_blocked"
            and supplier_id not in source_blocked_suppliers
        ):
            semantic_issues.append(
                f"supplier {supplier_id} claims source_blocked without a canonical exhausted-route receipt"
            )
        if any(not str(account.get(key) or "").strip() for key in (
            "integrated_understanding", "primary_uncertainty", "reversal_condition",
        )):
            raise ValueError("local account omits its understanding or uncertainty")
        postures = list(account.get("postures") or [])
        if [item.get("dimension") for item in postures] != list(LOCAL_DIMENSIONS):
            raise ValueError("local account must retain the fixed posture order")
        for posture in postures:
            if set(posture) != {"dimension", "meaning", "supporting_ids"}:
                raise ValueError("local posture fields are invalid")
            if not str(posture["meaning"] or "").strip():
                raise ValueError("local posture meaning is invalid")
            posture["state"] = expected_coordinates[supplier_id][posture["dimension"]]
            cited = set(map(str, posture.get("supporting_ids") or []))
            if not cited <= known:
                raise ValueError("local posture cites an object outside the compiled view")
            if posture["state"] == "held" and not cited:
                raise ValueError("held or conflicting local posture lacks visible support")
        structures = _supplier_structure_facts(view, int(account["supplier_id"]))
        posture_by_dimension = {item["dimension"]: item for item in postures}
        account_text = " ".join(str(account.get(key) or "") for key in (
            "integrated_understanding", "primary_uncertainty", "reversal_condition",
        ))
        all_account_text = account_text + " " + " ".join(
            str(item.get("meaning") or "") for item in postures
        )
        award_profiles = structures.get("award_relationship_value_temporal_profile") or []
        held_this_buyer = any(
            (item.get("computed_values") or {}).get("this_buyer_relationships")
            for item in award_profiles
        )
        if held_this_buyer and posture_by_dimension["buyer_relationship"]["state"] != "held":
            semantic_issues.append(
                f"supplier {account['supplier_id']} erases a held this-buyer relationship"
            )
        for award_profile in award_profiles:
            classification = (award_profile.get("computed_values") or {}).get(
                "classification_and_appointments"
            ) or {}
            exact_episode_ids = set(
                (classification.get("exact_primary") or {}).get("recorded_episode_ids") or []
            )
            this_buyer_episode_ids = {
                episode_id
                for relationship in (award_profile.get("computed_values") or {}).get(
                    "this_buyer_relationships"
                ) or []
                for episode_id in relationship.get("episode_ids") or []
            }
            if (
                exact_episode_ids
                and this_buyer_episode_ids
                and not (exact_episode_ids & this_buyer_episode_ids)
                and re.search(
                    r"\bexact-primary\b.{0,140}\bincluding\b.{0,100}"
                    r"\b(?:this buyer|west lothian)\b",
                    all_account_text,
                    re.I | re.S,
                )
            ):
                semantic_issues.append(
                    f"supplier {account['supplier_id']} merges a separate this-buyer episode into exact-primary history"
                )
        registration_profiles = structures.get("registration_profile") or []
        official_register_receipts = structures.get("official_register_receipt_profile") or []
        official_registration_structures = registration_profiles + official_register_receipts
        if official_registration_structures and posture_by_dimension["official_registration"]["state"] != "held":
            semantic_issues.append(
                f"supplier {account['supplier_id']} erases held current official registration evidence"
            )
        if (
            not official_registration_structures
            and re.search(
                r"\b(?:supplier|company|organisation|organization|it)\b.{0,35}"
                r"\b(?:lacks?|has no|is not registered|is unregistered|without)\b.{0,35}"
                r"\b(?:official )?registration\b",
                " ".join(str(account.get(key) or "") for key in (
                    "integrated_understanding", "primary_uncertainty", "reversal_condition",
                )),
                re.I | re.S,
            )
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} converts an uninspected registration route into supplier absence"
            )
        if (
            not official_registration_structures
            and re.search(
                r"\bno (?:current )?(?:official )?(?:care inspectorate )?registration\b"
                r"(?!\s+(?:evidence|receipt|profile))",
                " ".join(str(account.get(key) or "") for key in (
                    "integrated_understanding", "primary_uncertainty", "reversal_condition",
                )),
                re.I | re.S,
            )
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} converts an uninspected registration route into supplier absence"
            )
        if (
            not official_registration_structures
            and re.search(
                r"\b(?:absence|lack) of (?:a |an |current |official )*"
                r"(?:care inspectorate )?registration\b(?!\s+evidence)",
                " ".join(str(account.get(key) or "") for key in (
                    "integrated_understanding", "primary_uncertainty", "reversal_condition",
                )),
                re.I | re.S,
            )
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} converts an uninspected registration route into supplier absence"
            )
        website = structures.get("website_capability_portfolio") or []
        source_profiles = structures.get("source_coverage_profile") or []
        if source_profiles and posture_by_dimension["source_coverage"]["state"] != "held":
            semantic_issues.append(
                f"supplier {account['supplier_id']} treats a held source-coverage profile as uninspected"
            )
        if website and posture_by_dimension["current_supplier_evidence"]["state"] != "held":
            semantic_issues.append(
                f"supplier {account['supplier_id']} erases held current supplier evidence"
            )
        established = [
            int(((item.get("computed_values") or {}).get("distinct_qualifying_example_count_established") or 0))
            for item in website
        ]
        if re.search(r"\bexact-primary\b.{0,80}\bforensic[- ]adjacent\b", all_account_text, re.I | re.S):
            semantic_issues.append(
                f"supplier {account['supplier_id']} turns exact-primary classification into forensic scope"
            )
        if re.search(
            r"\bexact-primary(?: appointments?| episodes?)?\b.{0,50}"
            r"\bforensic(?: care| delivery| services?)\b",
            all_account_text, re.I | re.S,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} turns exact-primary classification into forensic scope"
            )
        targeted_site_inspected = any(
            str((item.get("coverage") or {}).get("targeted_supplier_site") or "") == "inspected"
            for item in website
        )
        if targeted_site_inspected and re.search(
            r"\bno (?:supplier )?website(?: or pack)? (?:has been|was) inspected\b|"
            r"\bno website sources? (?:have been|were) inspected\b",
            all_account_text, re.I,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} erases held targeted supplier-site inspection"
            )
        current_services = {
            str((item.get("computed_values") or {}).get("current_service") or "").strip()
            for item in website
            if str((item.get("computed_values") or {}).get("current_service") or "").strip()
        }
        named_service_sets = structures.get("service_example_set") or []
        other_named_services = {
            str(service.get("service_name") or "").strip()
            for item in named_service_sets
            for service in (item.get("computed_values") or {}).get("services") or []
            if str(service.get("service_name") or "").strip() not in current_services
        }
        current_meaning = str(posture_by_dimension["current_supplier_evidence"].get("meaning") or "")
        if (
            re.search(r"\b(?:supplier )?website describes\b", current_meaning, re.I)
            and any(name.casefold() in current_meaning.casefold() for name in other_named_services)
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} attributes a separately sourced named service to the supplier website"
            )
        if established and max(established) == 1 and re.search(
            r"\b(?:supplier-described )?current services include\b.{0,180}\band\b",
            all_account_text, re.I | re.S,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} turns a named service set into multiple current supplier-described services"
            )
        if established and max(established) == 1 and re.search(
            r"\bwebsite capability portfolio\b.{0,50}\b(?:names?|naming) two services\b",
            all_account_text, re.I | re.S,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} attributes the two-name service set to the one-service website portfolio"
            )
        minimum_grades = [
            item.get("minimum_assessed_grade") for item in registration_profiles
            if isinstance(item.get("minimum_assessed_grade"), (int, float))
        ]
        recorded_register_receipts = [
            item for item in official_register_receipts
            if (item.get("computed_values") or {}).get("terminal_status") == "register_recorded"
        ]
        uncertainty_and_reversal = " ".join(str(account.get(key) or "") for key in (
            "primary_uncertainty", "reversal_condition",
        ))
        if recorded_register_receipts:
            receipt_ids = {str(item.get("structure_id")) for item in recorded_register_receipts}
            cited_ids = set(map(str, posture_by_dimension["official_registration"].get("supporting_ids") or []))
            registration_meaning = str(posture_by_dimension["official_registration"].get("meaning") or "")
            expected_tokens = {
                str((item.get("computed_values") or {}).get("provider_number") or "").casefold()
                for item in recorded_register_receipts
            } - {""}
            if not receipt_ids & cited_ids:
                semantic_issues.append(
                    f"supplier {account['supplier_id']} does not cite its held official-register receipt"
                )
            if not (
                any(token in registration_meaning.casefold() for token in expected_tokens)
                or re.search(r"\b(?:active services?|care at home|housing support|official[- ]register)\b", registration_meaning, re.I)
            ):
                semantic_issues.append(
                    f"supplier {account['supplier_id']} fails to interpret its held official-register receipt"
                )
        dual_service_types_held = any(
            int(((item.get("computed_values") or {}).get("active_service_counts") or {}).get(
                "active_care_at_home", 0
            ) or 0) > 0
            and int(((item.get("computed_values") or {}).get("active_service_counts") or {}).get(
                "active_housing_support", 0
            ) or 0) > 0
            for item in recorded_register_receipts
        )
        if dual_service_types_held and (
            "dual registration" in uncertainty_and_reversal.casefold()
            or re.search(
                r"\bdual registration(?: status)?\b\s*(?:is|remains|was)?\s*"
                r"(?:not established|unknown|unresolved)\b|"
                r"\b(?:whether|uncertainty)\b.{0,180}\bdual registration\b",
                all_account_text, re.I | re.S,
            )
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} turns held dual registered service types back into uncertainty"
            )
        if recorded_register_receipts and re.search(
            r"\bno (?:current |official )?(?:supplier )?registration evidence (?:is )?(?:held|present|visible|available)\b",
            all_account_text, re.I,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} erases a held official-register receipt"
            )
        register_coverage_receipts = structures.get("official_register_coverage_receipt_profile") or []
        if register_coverage_receipts:
            receipt_ids = {str(item.get("structure_id")) for item in register_coverage_receipts}
            cited_ids = set(map(str, posture_by_dimension["source_coverage"].get("supporting_ids") or []))
            coverage_meaning = str(posture_by_dimension["source_coverage"].get("meaning") or "")
            if not receipt_ids & cited_ids:
                semantic_issues.append(
                    f"supplier {account['supplier_id']} does not cite held official-register coverage"
                )
            if "register" not in coverage_meaning.casefold():
                semantic_issues.append(
                    f"supplier {account['supplier_id']} omits held official-register coverage meaning"
                )
        if minimum_grades and min(minimum_grades) < 3 and "grade" not in uncertainty_and_reversal.casefold():
            semantic_issues.append(
                f"supplier {account['supplier_id']} omits the held below-adequate grade from material uncertainty"
            )
        if minimum_grades and min(minimum_grades) < 3 and not re.search(
            r"\b(?:grade|grades)\b.{0,80}\b(?:conflict|tension|below.{0,20}threshold)\b|"
            r"\b(?:conflict|tension|below.{0,20}threshold)\b.{0,80}\b(?:grade|grades)\b|"
            r"\bgrade\s*2\b.{0,100}\b3\s*(?:or|and)\s*above\b",
            all_account_text, re.I | re.S,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} fails to expose the held grade-versus-threshold conflict"
            )
        if minimum_grades and min(minimum_grades) < 3 and re.search(
            r"\bif\b.{0,100}\b(?:grade|grades)\b.{0,50}\bbelow\s*3\b|"
            r"\bif\b.{0,100}\bbelow[- ]adequate grade",
            str(account.get("reversal_condition") or ""), re.I | re.S,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} treats a held below-adequate grade as hypothetical future evidence"
            )
        if minimum_grades and min(minimum_grades) < 3 and re.search(
            r"\bbelow[- ]adequate services?\b.{0,100}\bnon[- ]relevant to (?:the )?required service classes\b",
            str(account.get("reversal_condition") or ""), re.I | re.S,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} invents non-relevance for held below-threshold registered services"
            )
        if established and max(established) < 2 and re.search(
            r"\b(?:two|2)[- ]service delivery account\b|"
            r"\b(?:two|2)\b.{0,60}\b(?:qualifying|forensic)\b.{0,40}\b(?:examples?|services?)\b.{0,40}\b(?:held|established|supported|demonstrated)\b",
            all_account_text, re.I | re.S,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} upgrades named services into two established qualifying examples"
            )
        if established and max(established) < 2 and re.search(
            r"\b(?:second|other|penumbra 365)\b.{0,80}\bdoes not qualif(?:y|ies)\b",
            all_account_text, re.I | re.S,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} turns an unestablished qualifying posture into disqualification"
            )
        if established and max(established) > 0 and re.search(
            r"\bno (?:confirmed|established) qualifying examples?\b",
            all_account_text, re.I,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} erases a held established qualifying-example count"
            )
        if re.search(r"\b(?:grade|minimum assessed grade)\s*2\s*\(?inadequate\)?", all_account_text, re.I):
            semantic_issues.append(
                f"supplier {account['supplier_id']} replaces the held grade-2 label with an invented label"
            )
        geography_profiles = structures.get("delivery_geography_evidence_profile") or []
        if geography_profiles and re.search(
            r"\bno delivery geography evidence (?:is )?(?:available|held|present)\b",
            account_text, re.I,
        ):
            semantic_issues.append(
                f"supplier {account['supplier_id']} erases a held geography coverage profile"
            )
        if re.search(r"\bgrades? above 3\b|\bgrade threshold above 3\b", all_account_text, re.I):
            semantic_issues.append(
                f"supplier {account['supplier_id']} changes the held threshold from 3-or-above to above-3"
            )
    if semantic_issues:
        raise ValueError("; ".join(dict.fromkeys(semantic_issues)))
    normalized = copy.deepcopy(dict(raw))
    normalized["supplier_accounts"] = normalized_accounts
    normalized.update({
        "contract_version": LOCAL_VERSION,
        "proposal_id": "LSP-" + _hash([view.get("view_id"), raw]),
        "view_id": view.get("view_id"),
        "status": "validated_proposal_not_committed",
    })
    return normalized


def validate_comparative_synthesis(raw: Mapping[str, Any], view: Mapping[str, Any]) -> dict[str, Any]:
    if set(raw) != {
        "supplier_ids", "field_account", "epistemic_status", "propositions",
        "material_unknowns", "reversal_condition", "boundary",
    }:
        raise ValueError("comparative synthesis proposal fields are invalid")
    _validate_boundary(raw)
    _validate_text_boundaries(raw)
    expected_suppliers = _supplier_ids(view)
    if list(map(int, raw.get("supplier_ids") or [])) != expected_suppliers:
        raise ValueError("comparative synthesis changes the frozen field")
    if raw.get("epistemic_status") not in EPISTEMIC_STATES:
        raise ValueError("comparative epistemic status is invalid")
    if not str(raw.get("field_account") or "").strip() or not str(raw.get("reversal_condition") or "").strip():
        raise ValueError("comparative synthesis omits its account or reversal condition")
    if not isinstance(raw.get("material_unknowns"), list) or not raw["material_unknowns"]:
        raise ValueError("comparative synthesis omits material unknowns")
    propositions = list(raw.get("propositions") or [])
    if [item.get("dimension") for item in propositions] != list(COMPARATIVE_DIMENSIONS):
        raise ValueError("comparative synthesis must retain the fixed dimension order")
    known = visible_ids(view)
    visible_items = {str(item.get("canonical_id")): item for item in _items(view)}
    current_evidence_accounts: dict[int, set[str]] = {}
    held_this_buyer_suppliers: set[int] = set()
    held_this_buyer_counts: dict[int, int] = {}
    below_threshold_registration_ids: set[str] = set()
    recorded_register_suppliers: set[int] = set()
    register_coverage_suppliers: set[int] = set()
    dual_registered_service_suppliers: set[int] = set()
    consistency_warning_ids = {
        canonical_id for canonical_id, item in visible_items.items()
        if item.get("object_type") == "compiler_consistency_warning"
    }
    for canonical_id, item in visible_items.items():
        content = item.get("content") or {}
        subjects = content.get("subjects") or {}
        supplier_id = subjects.get("supplier_id")
        if supplier_id is None:
            supplier_id = (subjects.get("supplier") or {}).get("supplier_id")
        if supplier_id is None:
            continue
        if item.get("object_type") == "board_understanding":
            statement = str(content.get("statement") or "").casefold()
            if "held website portfolio" in statement or "held website capability portfolio" in statement:
                current_evidence_accounts.setdefault(int(supplier_id), set()).add(canonical_id)
            relationship_match = re.search(
                r"relationship chronology separately records\s+(\d+)\s+appointment episode",
                statement,
            )
            if relationship_match and int(relationship_match.group(1)) > 0:
                held_this_buyer_suppliers.add(int(supplier_id))
                held_this_buyer_counts[int(supplier_id)] = int(relationship_match.group(1))
        elif item.get("object_type") == "evidence_structure":
            structure_type = str(content.get("structure_type") or "")
            terminal_status = str((content.get("computed_values") or {}).get("terminal_status") or "")
            if (
                structure_type in {"registration_profile", "website_capability_portfolio"}
                or (
                    structure_type == "official_register_receipt_profile"
                    and terminal_status == "register_recorded"
                )
            ):
                current_evidence_accounts.setdefault(int(supplier_id), set()).add(canonical_id)
            if structure_type == "official_register_receipt_profile" and terminal_status == "register_recorded":
                recorded_register_suppliers.add(int(supplier_id))
                counts = (content.get("computed_values") or {}).get("active_service_counts") or {}
                if int(counts.get("active_care_at_home") or 0) > 0 and int(counts.get("active_housing_support") or 0) > 0:
                    dual_registered_service_suppliers.add(int(supplier_id))
            if structure_type == "official_register_coverage_receipt_profile":
                register_coverage_suppliers.add(int(supplier_id))
            minimum_grade = content.get("minimum_assessed_grade")
            if minimum_grade is None:
                minimum_grade = (content.get("computed_values") or {}).get("minimum_assessed_grade")
            if structure_type == "registration_profile" and isinstance(minimum_grade, (int, float)) and minimum_grade < 3:
                below_threshold_registration_ids.add(canonical_id)
            if structure_type == "registration_profile":
                recorded_register_suppliers.add(int(supplier_id))
                class_counts = content.get("active_service_class_counts") or {}
                if int(class_counts.get("care_at_home") or 0) > 0 and int(class_counts.get("housing_support") or 0) > 0:
                    dual_registered_service_suppliers.add(int(supplier_id))
    for item in propositions:
        if set(item) != {"dimension", "supplier_ids", "statement", "supporting_ids", "coverage_boundary"}:
            raise ValueError("comparative proposition fields are invalid")
        scoped = list(map(int, item.get("supplier_ids") or []))
        if not scoped or not set(scoped) <= set(expected_suppliers):
            raise ValueError("comparative proposition supplier scope is invalid")
        cited = set(map(str, item.get("supporting_ids") or []))
        if not cited or not cited <= known:
            raise ValueError("comparative proposition lacks visible canonical support")
        if not str(item.get("statement") or "").strip() or not str(item.get("coverage_boundary") or "").strip():
            raise ValueError("comparative proposition omits its statement or coverage boundary")
    proposition_by_dimension = {item["dimension"]: item for item in propositions}
    if current_evidence_accounts:
        current = proposition_by_dimension["current_evidence"]
        current_statement = str(current.get("statement") or "")
        current_scope = set(map(int, current.get("supplier_ids") or []))
        current_citations = set(map(str, current.get("supporting_ids") or []))
        if not set(current_evidence_accounts) <= current_scope:
            raise ValueError("comparative current-evidence proposition omits a supplier with held current evidence")
        if any(not (support_ids & current_citations) for support_ids in current_evidence_accounts.values()):
            raise ValueError("comparative current-evidence proposition omits held current-evidence accounts")
        comparative_text = " ".join([
            str(raw.get("field_account") or ""),
            *(str(item.get("statement") or "") for item in propositions),
        ])
        if re.search(
            r"\b(?:none|no supplier|all suppliers? (?:lack|have no))\b.{0,120}"
            r"\b(?:current|website|supplier-source) evidence\b",
            comparative_text, re.I | re.S,
        ):
            raise ValueError("comparative synthesis erases held current supplier evidence")
        remaining_match = re.search(
            r"\b(?:remaining|all other)\s+(\d+)\s+suppliers?\b",
            str(current.get("statement") or ""), re.I,
        )
        if remaining_match and int(remaining_match.group(1)) != len(expected_suppliers) - len(current_evidence_accounts):
            raise ValueError("comparative current-evidence supplier count is arithmetically inconsistent")
        only_register_match = re.search(
            r"\bonly suppliers?\s+(.{1,180}?)\s+(?:have|has)\s+(?:current\s+)?"
            r"official\s+register\s+receipts?",
            current_statement, re.I | re.S,
        )
        if only_register_match:
            stated = {
                int(value) for value in re.findall(r"\b\d{3,6}\b", only_register_match.group(1))
            }
            if stated != recorded_register_suppliers:
                raise ValueError("comparative synthesis misstates recorded official-register suppliers")
        if register_coverage_suppliers and re.search(
            r"\b(?:no|without)\b.{0,100}\bofficial\s+register\s+receipts?\b",
            current_statement, re.I | re.S,
        ):
            raise ValueError("comparative synthesis erases held official-register coverage receipts")
        if register_coverage_suppliers and re.search(
            r"\ball other suppliers lack current identity-confirmed register or website "
            r"service evidence\b",
            current_statement,
            re.I,
        ):
            raise ValueError("comparative synthesis flattens inspected and uninspected register routes")
        typed_coverage_match = re.search(
            r"Suppliers\s+\[([^\]]*)\]\s+have ambiguous or no-match "
            r"official-register coverage receipts",
            current_statement,
            re.I,
        )
        if typed_coverage_match:
            stated_coverage = {
                int(value) for value in re.findall(r"\b\d+\b", typed_coverage_match.group(1))
            }
            coverage_only = register_coverage_suppliers - recorded_register_suppliers
            if stated_coverage != coverage_only:
                raise ValueError(
                    "comparative synthesis misstates ambiguous/no-match register coverage suppliers"
                )
    if below_threshold_registration_ids:
        current = proposition_by_dimension["current_evidence"]
        statement = str(current.get("statement") or "")
        if not below_threshold_registration_ids <= set(map(str, current.get("supporting_ids") or [])):
            raise ValueError("comparative current-evidence proposition omits held below-threshold grades")
        # The conflict may be stated after intervening current-evidence detail.  Requiring
        # the two phrases to sit within an arbitrary character window rejected an otherwise
        # explicit account and encouraged needless model repair.  Both concepts still have
        # to be present in the protected current-evidence proposition.
        if not (
            re.search(r"\bgrade\s*2\b", statement, re.I)
            and re.search(r"\b(?:threshold|below|conflict)\b", statement, re.I)
        ):
            raise ValueError("comparative synthesis flattens the held grade-2 conflict")
    buyer_statement = str(proposition_by_dimension["buyer_relationship"].get("statement") or "")
    stated_zero_relationship_suppliers: set[int] = set()
    for sentence in re.split(r"(?<=[.!?])\s+", buyer_statement):
        zero_match = re.search(
            r"(?:has|have|show|shows)\s+0\s+(?:recorded\s+)?appointment episodes?",
            sentence, re.I,
        )
        if zero_match:
            stated_zero_relationship_suppliers.update(
                int(value) for value in re.findall(r"\b\d{3,6}\b", sentence[:zero_match.start()])
            )
    erased_relationships = held_this_buyer_suppliers & stated_zero_relationship_suppliers
    if erased_relationships:
        raise ValueError(
            "comparative synthesis erases held this-buyer relationship for supplier "
            + ",".join(map(str, sorted(erased_relationships)))
        )
    for supplier_id, count in held_this_buyer_counts.items():
        if count <= 1:
            continue
        if not (
            re.search(
                rf"\b{supplier_id}\b.{{0,100}}\b{count}\s+(?:recorded\s+)?(?:appointment\s+)?episodes?\b",
                buyer_statement, re.I | re.S,
            )
            or re.search(
                rf"\b{count}\s+(?:recorded\s+)?(?:appointment\s+)?episodes?\b.{{0,100}}\b{supplier_id}\b",
                buyer_statement, re.I | re.S,
            )
        ):
            raise ValueError(
                f"comparative synthesis flattens held buyer-relationship count for supplier {supplier_id}"
            )
    if consistency_warning_ids:
        coverage_citations = set(map(
            str, proposition_by_dimension["coverage_asymmetry"].get("supporting_ids") or []
        ))
        if not consistency_warning_ids <= coverage_citations:
            raise ValueError("comparative synthesis omits the protected coverage-consistency warning")
    coverage_statement = str(proposition_by_dimension["coverage_asymmetry"].get("statement") or "")
    ambiguous_count_match = re.search(
        r"\bremaining\s+(\d+)\s+suppliers?\s+(?:have|show)\s+"
        r"(?:ambiguous|identity[- ]ambiguous|no[- ]match)",
        coverage_statement, re.I,
    )
    coverage_only_suppliers = register_coverage_suppliers - recorded_register_suppliers
    if ambiguous_count_match and int(ambiguous_count_match.group(1)) != len(coverage_only_suppliers):
        raise ValueError("comparative synthesis inflates ambiguous/no-match register coverage")
    unknowns_text = " ".join(map(str, raw.get("material_unknowns") or []))
    unknown_receipt_match = re.search(
        r"official\s+register\s+receipts?\s+for\s+(\d+)\s+of\s+(\d+)\s+suppliers?",
        unknowns_text, re.I,
    )
    if unknown_receipt_match and (
        int(unknown_receipt_match.group(2)) != len(expected_suppliers)
        or int(unknown_receipt_match.group(1))
        != len(expected_suppliers) - len(recorded_register_suppliers)
    ):
        raise ValueError("comparative material unknowns miscount recorded official-register evidence")
    if unknown_receipt_match:
        raise ValueError("comparative material unknowns conflate recorded evidence with coverage receipts")
    shared_text = " ".join([
        str(proposition_by_dimension["shared_uncertainty"].get("statement") or ""),
        *(map(str, raw.get("material_unknowns") or [])),
    ])
    if dual_registered_service_suppliers and re.search(
        r"\bno supplier has confirmed dual registration\b",
        shared_text, re.I,
    ):
        raise ValueError("comparative synthesis erases held dual registered service types")
    normalized = copy.deepcopy(dict(raw))
    normalized.update({
        "contract_version": COMPARATIVE_VERSION,
        "proposal_id": "CSP-" + _hash([view.get("view_id"), raw]),
        "view_id": view.get("view_id"),
        "status": "validated_proposal_not_committed",
    })
    return normalized


def _repair_prompt(view: Mapping[str, Any], raw: Mapping[str, Any], error: str) -> str:
    operation = str(view.get("operation") or "")
    cited_ids: set[str] = set()
    supplier_ids: set[int] = set()

    def inspect(value: Any) -> None:
        if isinstance(value, Mapping):
            if value.get("supplier_id") is not None:
                try:
                    supplier_ids.add(int(value["supplier_id"]))
                except (TypeError, ValueError):
                    pass
            for key, child in value.items():
                if key in {"supporting_ids", "supporting_understanding_ids"} and isinstance(child, list):
                    cited_ids.update(map(str, child))
                inspect(child)
        elif isinstance(value, list):
            for child in value:
                inspect(child)

    inspect(raw)
    error_suppliers = {int(value) for value in re.findall(r"supplier\s+(\d+)", error, re.I)}
    if error_suppliers:
        supplier_ids = error_suppliers
    relevant_items = []
    for item in _items(view):
        scope = item.get("scope") or {}
        scoped_supplier = int(scope.get("scope_id")) if (
            scope.get("scope_type") == "supplier" and str(scope.get("scope_id") or "").isdigit()
        ) else None
        if (
            item.get("canonical_id") in cited_ids
            or item.get("object_type") in {"investigation_question", "research_task"}
            or (
                operation == "stage_c_comparative_synthesis"
                and item.get("object_type") in {
                    "board_understanding", "comparative_coverage",
                    "compiler_consistency_warning", "evidence_structure_inventory",
                }
            )
            or (scoped_supplier is not None and scoped_supplier in supplier_ids)
        ):
            relevant_items.append(copy.deepcopy(item))
    if operation == "stage_c_local_synthesis":
        schema = (
            "{\"supplier_accounts\":[{\"supplier_id\":int,\"postures\":[{\"dimension\":"
            "\"appointment|current_supplier_evidence|official_registration|buyer_relationship|delivery_geography|source_coverage\","
            "\"meaning\":str,\"supporting_ids\":[str]}],\"integrated_understanding\":str,"
            "\"epistemic_status\":\"observed|reasoned_hypothesis|provisionally_supported|source_blocked\","
            "\"primary_uncertainty\":str,\"reversal_condition\":str}],\"boundary\":{"
            "\"requirement_satisfaction_proposed\":false,\"viability_transition_proposed\":false,"
            "\"ranking_proposed\":false,\"winner_proposed\":false,\"stage_d_transition_proposed\":false}}"
        )
    else:
        schema = (
            "{\"supplier_ids\":[int],\"field_account\":str,\"epistemic_status\":"
            "\"observed|reasoned_hypothesis|provisionally_supported|source_blocked\",\"propositions\":[{"
            "\"dimension\":\"appointment_scope|current_evidence|buyer_relationship|coverage_asymmetry|shared_uncertainty\","
            "\"supplier_ids\":[int],\"statement\":str,\"supporting_ids\":[str],\"coverage_boundary\":str}],"
            "\"material_unknowns\":[str],\"reversal_condition\":str,\"boundary\":{"
            "\"requirement_satisfaction_proposed\":false,\"viability_transition_proposed\":false,"
            "\"ranking_proposed\":false,\"winner_proposed\":false,\"stage_d_transition_proposed\":false}}"
        )
    repair_context = {
        "view_id": view.get("view_id"),
        "operation": operation,
        "operation_coordinates": copy.deepcopy(view.get("operation_coordinates") or {}),
        "affected_supplier_ids": sorted(supplier_ids),
        "visible_repair_objects": relevant_items,
    }
    return (
        "Repair one rejected JSON proposal. Change only the fields implicated by the validation issue while preserving the remaining supported account, exact supplier order, uncertainty, and visible canonical citations. This is correction, not new research. Compiler-owned availability coordinates are not model output. "
        "An official_register_coverage_receipt_profile is search-coverage evidence: cite and interpret it in source_coverage, never in official_registration. The official_registration posture may say that no recorded registration evidence is held, but must not say the supplier lacks registration. An official_register_receipt_profile with terminal_status register_recorded belongs in official_registration. "
        "Keep exact-primary appointment episodes separate from this-buyer episodes unless the compiled episode IDs overlap. Exact-primary is CPV classification proximity and must not be renamed forensic care, forensic delivery, or forensic scope. "
        "Use source_blocked only when the repair context contains a canonical exhausted/source-blocked route receipt for that supplier; otherwise use the bounded observed, reasoned_hypothesis, or provisionally_supported status that matches the account. "
        "If a recorded receipt has positive active Care at Home and Housing Support counts, preserve both registered service types as held; do not list dual service-type registration as unknown. Grades and downstream requirement satisfaction may remain unresolved. "
        "For comparative synthesis, preserve every local this-buyer episode exactly, and expose any held minimum grade 2 against the explicit grade-3-or-above threshold as an evidence conflict without deciding the final requirement cell. Distinguish suppliers with ambiguous/no-match register receipts from suppliers whose register route was not inspected. "
        f"Return only the strict JSON schema {schema}.\n\n"
        f"VALIDATION ISSUE: {error}\n\nREJECTED PROPOSAL:\n"
        + json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
        + "\n\nBOUNDED REPAIR CONTEXT:\n"
        + json.dumps(repair_context, ensure_ascii=False, sort_keys=True, default=str)
    )


def _deterministic_safe_repairs(
    view: Mapping[str, Any], raw: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Apply reproducible structural/citation fixes that require no semantic choice."""
    repaired = copy.deepcopy(dict(raw))
    actions: list[str] = []
    expected_suppliers = _supplier_ids(view)
    accounts_list = list(repaired.get("supplier_accounts") or [])
    actual_suppliers = [account.get("supplier_id") for account in accounts_list]
    if (
        len(actual_suppliers) == len(set(actual_suppliers))
        and set(actual_suppliers) == set(expected_suppliers)
        and actual_suppliers != expected_suppliers
    ):
        by_supplier = {int(account["supplier_id"]): account for account in accounts_list}
        repaired["supplier_accounts"] = [by_supplier[supplier_id] for supplier_id in expected_suppliers]
        actions.append("canonical_supplier_order")

    accounts = {
        int(account.get("supplier_id")): account
        for account in repaired.get("supplier_accounts") or []
        if str(account.get("supplier_id") or "").isdigit()
    }
    for supplier_id, account in accounts.items():
        postures = {item.get("dimension"): item for item in account.get("postures") or []}
        structures = _supplier_structure_facts(view, supplier_id)
        if not (structures.get("registration_profile") or structures.get("official_register_receipt_profile")):
            for field in ("integrated_understanding", "primary_uncertainty", "reversal_condition"):
                value = str(account.get(field) or "")
                normalised = re.sub(
                    r"\b(absence|lack) of (Care Inspectorate |official )?registration\b(?!\s+evidence)",
                    lambda match: match.group(0) + " evidence",
                    value,
                    flags=re.I,
                )
                normalised = re.sub(
                    r"\bno (current )?(official )?(Care Inspectorate )?registration\b"
                    r"(?!\s+(?:evidence|receipt|profile))",
                    lambda match: match.group(0) + " evidence is held",
                    normalised,
                    flags=re.I,
                )
                if normalised != value:
                    account[field] = normalised
                    actions.append(f"registration_unknown_wording:{supplier_id}:{field}")
        receipt_groups = [
            (
                "source_coverage",
                structures.get("official_register_coverage_receipt_profile") or [],
                lambda meaning, receipts: "register" in meaning,
                "official_register_coverage_citation",
            ),
            (
                "official_registration",
                [
                    item for item in structures.get("official_register_receipt_profile") or []
                    if (item.get("computed_values") or {}).get("terminal_status") == "register_recorded"
                ],
                lambda meaning, receipts: (
                    any(
                        str((item.get("computed_values") or {}).get("provider_number") or "").casefold() in meaning
                        for item in receipts
                        if (item.get("computed_values") or {}).get("provider_number")
                    )
                    or bool(re.search(
                        r"\b(?:active services?|care at home|housing support|official[- ]register)\b",
                        meaning,
                    ))
                ),
                "official_register_recorded_citation",
            ),
        ]
        for dimension, receipts, meaning_matches, action in receipt_groups:
            posture = postures.get(dimension) or {}
            meaning = str(posture.get("meaning") or "").casefold()
            if not receipts or not meaning_matches(meaning, receipts):
                continue
            existing = list(map(str, posture.get("supporting_ids") or []))
            before = list(existing)
            for item in receipts:
                receipt_id = str(item.get("structure_id") or "")
                if receipt_id and receipt_id not in existing:
                    existing.append(receipt_id)
            if existing != before:
                posture["supporting_ids"] = existing
                actions.append(f"{action}:{supplier_id}")
    if view.get("operation") == "stage_c_comparative_synthesis":
        visible = visible_ids(view)
        for proposition in repaired.get("propositions") or []:
            supporting = list(map(str, proposition.get("supporting_ids") or []))
            unsupported = [identifier for identifier in supporting if identifier not in visible]
            if not unsupported:
                continue
            proposition["supporting_ids"] = [
                identifier for identifier in supporting if identifier in visible
            ]
            statement = str(proposition.get("statement") or "")
            for identifier in unsupported:
                if identifier.startswith("CIR-"):
                    statement = re.sub(
                        rf"\ban official register receipt\s+{re.escape(identifier)}\s+and\s+"
                        r"an official registration profile\b",
                        "an official registration profile",
                        statement,
                        flags=re.I,
                    )
                    statement = statement.replace(identifier, "")
            proposition["statement"] = re.sub(r"\s{2,}", " ", statement).strip()
            actions.append("prune_unsupported_comparative_citations")
        recorded_register_suppliers: set[int] = set()
        coverage_register_suppliers: set[int] = set()
        for item in _items(view):
            if item.get("object_type") != "evidence_structure":
                continue
            content = item.get("content") or {}
            subjects = content.get("subjects") or {}
            supplier_id = subjects.get("supplier_id")
            if supplier_id is None:
                supplier_id = (subjects.get("supplier") or {}).get("supplier_id")
            if supplier_id is None:
                continue
            structure_type = str(content.get("structure_type") or "")
            terminal = str((content.get("computed_values") or {}).get("terminal_status") or "")
            if structure_type == "registration_profile" or (
                structure_type == "official_register_receipt_profile"
                and terminal == "register_recorded"
            ):
                recorded_register_suppliers.add(int(supplier_id))
            elif structure_type == "official_register_coverage_receipt_profile":
                coverage_register_suppliers.add(int(supplier_id))
        coverage_register_suppliers -= recorded_register_suppliers
        uninspected_register_suppliers = (
            set(expected_suppliers) - recorded_register_suppliers - coverage_register_suppliers
        )
        for index, unknown in enumerate(repaired.get("material_unknowns") or []):
            if re.search(r"official\s+register\s+receipts?\s+for\s+\d+\s+of\s+\d+", str(unknown), re.I):
                repaired["material_unknowns"][index] = (
                    "Recorded official-register provider evidence is held for suppliers "
                    f"{sorted(recorded_register_suppliers)}; suppliers "
                    f"{sorted(coverage_register_suppliers)} have ambiguous or no-match coverage "
                    f"receipts; suppliers {sorted(uninspected_register_suppliers)} have no held "
                    "inspection of that route. These are evidence-coverage states, not supplier "
                    "capability conclusions."
                )
                actions.append("typed_official_register_coverage_unknown")
        has_below_threshold_grade = any(
            item.get("object_type") == "evidence_structure"
            and str((item.get("content") or {}).get("structure_type") or "") == "registration_profile"
            and isinstance(
                (item.get("content") or {}).get("minimum_assessed_grade", (
                    (item.get("content") or {}).get("computed_values") or {}
                ).get("minimum_assessed_grade")),
                (int, float),
            )
            and (item.get("content") or {}).get("minimum_assessed_grade", (
                (item.get("content") or {}).get("computed_values") or {}
            ).get("minimum_assessed_grade")) < 3
            for item in _items(view)
        )
        current = next((
            item for item in repaired.get("propositions") or []
            if item.get("dimension") == "current_evidence"
        ), None)
        if current and coverage_register_suppliers:
            statement = str(current.get("statement") or "")
            typed_tail = (
                "Suppliers " + str(sorted(coverage_register_suppliers))
                + " have ambiguous or no-match official-register coverage receipts; suppliers "
                + str(sorted(uninspected_register_suppliers))
                + " have no held inspection of that register route. These are source-coverage "
                "states and do not establish supplier inability or absence of registration."
            )
            rewritten = re.sub(
                r"For all other suppliers, no identity-confirmed current supplier source "
                r"evidence or official register receipt is held; those routes are either not "
                r"inspected or resulted in ambiguous/no-match receipts\.?",
                typed_tail,
                statement,
                flags=re.I,
            )
            rewritten = re.sub(
                r"All other suppliers lack current identity-confirmed register or website "
                r"service evidence\.?",
                typed_tail,
                rewritten,
                flags=re.I,
            )
            if rewritten != statement:
                current["statement"] = rewritten
                actions.append("preserve_official_register_coverage_states")
        if has_below_threshold_grade and current:
            statement = str(current.get("statement") or "")
            if re.search(r"\bgrade\s*2\b", statement, re.I) and not re.search(
                r"\b(?:threshold|below|conflict)\b", statement, re.I
            ):
                current["statement"] = statement.rstrip() + (
                    " The held grade 2 is below the explicit grade-3-or-above threshold, "
                    "creating an evidence conflict without deciding the requirement cell."
                )
                actions.append("preserve_below_threshold_grade_conflict")
    return repaired, actions


def run_reasoning_worker(
    view: Mapping[str, Any], *, call: Callable[..., dict] = flash_json,
) -> dict[str, Any]:
    operation = str(view.get("operation") or "")
    if operation == "stage_c_local_synthesis":
        prompt = local_synthesis_prompt(view)
    elif operation == "stage_c_comparative_synthesis":
        prompt = comparative_synthesis_prompt(view)
    else:
        raise ValueError("reasoning runtime does not support this operation")
    raw = call(
        prompt, model=MODEL, temperature=0.0, attempts=2, timeout=None,
        max_tokens=9000, stage=f"compiler_v2_{operation}",
    )
    if raw.get("error"):
        return {"status": "provider_failed", "view_id": view.get("view_id"), "error": str(raw["error"])}
    return validate_or_targeted_repair(view, raw, call=call)


def validate_or_targeted_repair(
    view: Mapping[str, Any], raw: Mapping[str, Any],
    *, call: Callable[..., dict] = flash_json,
) -> dict[str, Any]:
    """Validate one existing proposal, then make at most one issue-specific Flash repair."""
    operation = str(view.get("operation") or "")
    if operation == "stage_c_local_synthesis":
        validator = validate_local_synthesis
    elif operation == "stage_c_comparative_synthesis":
        validator = validate_comparative_synthesis
    else:
        raise ValueError("reasoning runtime does not support this operation")
    try:
        proposal = validator(raw, view)
        proposal.update({"runtime_status": "completed", "model": MODEL, "repair": None})
        return proposal
    except ValueError as exc:
        deterministic, deterministic_actions = _deterministic_safe_repairs(view, raw)
        if deterministic_actions:
            try:
                proposal = validator(deterministic, view)
            except ValueError as deterministic_exc:
                repair_input = deterministic
                repair_error = deterministic_exc
            else:
                proposal.update({
                    "runtime_status": "completed", "model": MODEL,
                    "repair": {
                        "contract_version": "deterministic_safe_repair.v1",
                        "repair_model": None,
                        "rejected_reason": str(exc),
                        "raw_hash": _hash(raw, 64),
                        "repaired_hash": _hash(deterministic, 64),
                        "scope": "safe_structural_or_receipt_normalisation",
                        "actions": deterministic_actions,
                    },
                    "raw_proposal": copy.deepcopy(dict(raw)),
                })
                return proposal
        else:
            repair_input = raw
            repair_error = exc
        repaired = call(
            _repair_prompt(view, repair_input, str(repair_error)), model=MODEL, temperature=0.0,
            attempts=1, timeout=None, max_tokens=9000,
            stage=f"compiler_v2_{operation}_targeted_flash_repair",
        )
        if repaired.get("error"):
            return {
                "status": "repair_provider_failed", "view_id": view.get("view_id"),
                "initial_error": str(exc), "raw_proposal": copy.deepcopy(dict(raw)),
                "error": str(repaired["error"]),
            }
        try:
            post_repair, post_repair_actions = _deterministic_safe_repairs(view, repaired)
            proposal = validator(post_repair, view)
        except ValueError as repair_exc:
            return {
                "status": "validation_failed", "view_id": view.get("view_id"),
                "initial_error": str(exc), "error": str(repair_exc),
                "raw_proposal": copy.deepcopy(dict(raw)),
                "repaired_proposal": copy.deepcopy(dict(post_repair)),
            }
        proposal.update({
            "runtime_status": "completed", "model": MODEL,
            "repair": {
                "contract_version": "targeted_same_model_repair.v1",
                "repair_model": MODEL,
                "rejected_reason": str(repair_error),
                "raw_hash": _hash(raw, 64),
                "repaired_hash": _hash(post_repair, 64),
                "scope": "validation_issue_only",
                "prior_deterministic_actions": deterministic_actions,
                "post_model_deterministic_actions": post_repair_actions,
            },
            "raw_proposal": copy.deepcopy(dict(raw)),
        })
        return proposal

#!/usr/bin/env python3
"""Thesis-native Stage D0 entry envelope and deterministic D1 winning bar.

The 2026-07-13 ledger decision permits a non-ready Stage C terminal only to
reach formal no-responsible-judgement.  Accordingly, the old middle tier is
retired for this *thesis* operation: readiness alone determines whether D0 can
offer judgement outcomes.  The legacy Stage D handoff remains untouched.

The D1 winning bar is a native mapping of the sealed orientation frame.  Buyer
thesis understandings travel only in its qualifications block: B1b does not
let them create, remove, or change a typed condition.  The mapping from a
thesis understanding to a typed condition remains an explicit B1c design
decision.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Mapping, Sequence

import active_board_stage_c_comparative as comparative
import active_board_stage_c_thesis_readiness as thesis_readiness
from active_board_stage_c import bootstrap_buyer_frame
from active_board_stage_c_field_projection import (
    FIELD_PROJECTION_VERSION, assert_no_field_pattern, projection_hash,
)
from active_board_stage_c_thesis_admission import (
    UNDERSTANDING_V2, validate_thesis_understanding_v2,
)
from requirement_evidence import requirement_rows_hash


THESIS_ENTRY_VERSION = "stage_c_thesis_stage_d_input.v1"
THESIS_ENTRY_V2_VERSION = "stage_c_thesis_stage_d_input.v2"
_READY_OUTCOMES = (
    "proceed_to_buyer_judgement", "return_bounded_request",
    "no_credible_field", "cannot_judge",
)
_NONREADY_OUTCOMES = ("cannot_judge",)
_RECONCILIATION_CLASSES = (
    "understandings", "evidence_ids", "coverage_structure_ids",
    "register_dispositions", "critic_receipts", "open_questions",
    "comparative_accounts",
)
_D5_DISPOSITIONED_STATUSES = {"supported", "challenged", "weakened"}
_LEGACY_KEYS = {"stage_d_assessable", "stage_d_judgement_ready"}
_C7_UNDERSTANDING_FIELDS = (
    "understanding_id", "statement", "epistemic_status", "scope", "subjects",
    "supporting_evidence_ids", "supporting_structure_ids", "missing_evidence",
    "coverage_context", "temporal_posture", "material_effect", "reversal_test",
    "created_from_question_id", "opportunity_specific", "created_revision",
    "thesis", "supporting_understanding_ids", "contrary_evidence_ids",
    "supersedes_understanding_id",
)
_C7_THESIS_FIELDS = (
    "family", "proposition_kind", "interpretation_layer", "applicability_boundary",
    "competing_interpretations", "disconfirming_evidence_ids", "testable_predictions",
    "investigation_consequences", "validation",
)
_V2_REQUIRED_OPERATIONS = frozenset({
    # P2 is the thesis-enriched winning bar; P3/P4 are added by B1c-3/4.
    "buyer_winning_bar_thesis",
    "stage_d_condition_accounts_thesis",
    "stage_d_neutral_field_picture_thesis",
})


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _hash(value: Any, length: int = 64) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()[:length]


def _no_key(value: Any, forbidden: set[str], path: str = "$") -> None:
    if isinstance(value, Mapping):
        found = forbidden & set(value)
        if found:
            raise ValueError(f"forbidden legacy key {sorted(found)[0]} at {path}")
        for key, child in value.items():
            _no_key(child, forbidden, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _no_key(child, forbidden, f"{path}[{index}]")


def _active_v2(values: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    v2 = [dict(item) for item in values
          if item.get("contract_version") == UNDERSTANDING_V2]
    superseded = {str(item["supersedes_understanding_id"]) for item in v2
                  if item.get("supersedes_understanding_id")}
    return [item for item in v2
            if str(item.get("understanding_id")) not in superseded
            and item.get("epistemic_status") != "superseded"]


def _ids(values: Sequence[Mapping[str, Any]], key: str) -> list[str]:
    out: list[str] = []
    for value in values:
        identifier = value.get(key)
        if identifier is None or not str(identifier).strip():
            raise ValueError(f"{key} is required for reconciliation")
        out.append(str(identifier))
    if len(out) != len(set(out)):
        raise ValueError(f"duplicate {key} in source")
    return sorted(out)


def _understanding_evidence(values: Sequence[Mapping[str, Any]]) -> list[str]:
    ids: set[str] = set()
    for value in values:
        for key in ("supporting_evidence_ids", "contrary_evidence_ids"):
            ids.update(str(item) for item in (value.get(key) or []) if str(item))
        ids.update(str(item) for item in
                   ((value.get("thesis") or {}).get("disconfirming_evidence_ids") or [])
                   if str(item))
    return sorted(ids)


def _understanding_refs(manifests: Sequence[Mapping[str, Any]]) -> list[str]:
    """Understanding ids are supplier-local in the real projection fixture.
    Reconciliation therefore uses a subject-qualified object identity while
    manifests retain the literal promoted understanding ids."""
    refs = [
        f"{manifest.get('supplier_id')}:{understanding_id}"
        for manifest in manifests
        for understanding_id in (manifest.get("understanding_ids") or [])
    ]
    if len(refs) != len(set(refs)):
        raise ValueError("duplicate subject-qualified understanding reference")
    return sorted(refs)


def _source_understanding_refs(subject_id: Any,
                               understandings: Sequence[Mapping[str, Any]]) -> list[str]:
    refs = [f"{subject_id}:{item.get('understanding_id')}" for item in understandings]
    if any(item.endswith(":None") for item in refs) or len(refs) != len(set(refs)):
        raise ValueError("invalid duplicate or missing source understanding reference")
    return refs


def _receipt(source_ids: Sequence[str], included_ids: Sequence[str],
             omitted: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    return {
        "source_ids": sorted(set(map(str, source_ids))),
        "included_ids": sorted(set(map(str, included_ids))),
        "omitted": [copy.deepcopy(dict(item)) for item in omitted],
    }


def _validate_reconciliation(receipts: Mapping[str, Any]) -> None:
    if set(receipts) != set(_RECONCILIATION_CLASSES):
        raise ValueError("reconciliation receipts must cover every object class")
    for object_class in _RECONCILIATION_CLASSES:
        receipt = receipts[object_class]
        if not isinstance(receipt, Mapping):
            raise ValueError(f"{object_class} reconciliation receipt must be an object")
        source = receipt.get("source_ids")
        included = receipt.get("included_ids")
        omitted = receipt.get("omitted")
        if not isinstance(source, list) or not isinstance(included, list) or not isinstance(omitted, list):
            raise ValueError(f"{object_class} reconciliation receipt has invalid lists")
        source_ids = [str(item) for item in source]
        included_ids = [str(item) for item in included]
        if len(source_ids) != len(set(source_ids)) or len(included_ids) != len(set(included_ids)):
            raise ValueError(f"{object_class} reconciliation has duplicate source or included ids")
        omitted_ids: list[str] = []
        for item in omitted:
            if not isinstance(item, Mapping) or not str(item.get("id") or "").strip():
                raise ValueError(f"{object_class} reconciliation omission id is required")
            if not str(item.get("reason") or "").strip():
                raise ValueError(f"{object_class} reconciliation omission reason is required")
            omitted_ids.append(str(item["id"]))
        if len(omitted_ids) != len(set(omitted_ids)):
            raise ValueError(f"{object_class} reconciliation has duplicate omitted ids")
        if set(included_ids) & set(omitted_ids):
            raise ValueError(f"{object_class} reconciliation includes and omits the same id")
        if not set(included_ids) <= set(source_ids) or not set(omitted_ids) <= set(source_ids):
            raise ValueError(f"{object_class} reconciliation contains unknown id")
        if set(included_ids) | set(omitted_ids) != set(source_ids):
            raise ValueError(f"{object_class} reconciliation leaves source ids unaccounted")


def _verify_receipt(receipt: Mapping[str, Any]) -> None:
    supplied = receipt.get("receipt_hash")
    payload = {key: value for key, value in receipt.items() if key != "receipt_hash"}
    if supplied != thesis_readiness._hash(payload, 64):
        raise ValueError("thesis readiness receipt_hash is invalid")


def _verify_comparative_account(account: Mapping[str, Any], projection_digest: str) -> None:
    supplied = account.get("content_hash")
    payload = {key: value for key, value in account.items() if key != "content_hash"}
    if supplied != comparative._hash(payload):
        raise ValueError("comparative account content_hash is invalid")
    if account.get("projection_hash") != projection_digest:
        raise ValueError("comparative account does not bind projection_hash")


def _verify_projection_and_stage_b(projection: Mapping[str, Any], stage_b: Mapping[str, Any],
                                   requirement_rows: Sequence[Mapping[str, Any]]) -> None:
    if projection.get("contract_version") != FIELD_PROJECTION_VERSION:
        raise ValueError("thesis entry requires a field projection")
    if projection.get("projection_hash") != projection_hash(projection):
        raise ValueError("projection_hash is invalid")
    lineage = projection.get("lineage")
    if not isinstance(lineage, Mapping):
        raise ValueError("projection lineage is required")
    if lineage.get("requirement_rows_hash") != requirement_rows_hash(requirement_rows):
        raise ValueError("lineage requirement_rows_hash does not match requirement rows")
    if stage_b.get("snapshot_id") != lineage.get("stage_b_substrate_id"):
        raise ValueError("Stage B snapshot does not bind projection lineage")
    if stage_b.get("content_hash") != lineage.get("stage_b_content_hash"):
        raise ValueError("Stage B content hash does not bind projection lineage")


def _manifest(understandings: Sequence[Mapping[str, Any]], supplier: Mapping[str, Any]) -> dict[str, Any]:
    active = _active_v2(understandings)
    return {
        "supplier_id": supplier.get("supplier_id", supplier.get("buyer_id")),
        "active_promoted_understandings": [
            {
                "understanding_id": item.get("understanding_id"),
                "contract_version": item.get("contract_version"),
                # `epistemic_status` is the promoted-v2 disposition-bearing field
                # used by the final D5 rule.
                "epistemic_status": item.get("epistemic_status"),
                "supporting_evidence_ids": sorted(map(
                    str, item.get("supporting_evidence_ids") or [])),
                "contrary_evidence_ids": sorted(map(str, item.get("contrary_evidence_ids") or [])),
                "disconfirming_evidence_ids": sorted(map(
                    str, ((item.get("thesis") or {}).get("disconfirming_evidence_ids") or []))),
                "cited_requirement_row_ids": sorted(map(
                    str, ((item.get("thesis") or {}).get("applicability_boundary") or {}).get(
                        "requirement_row_ids") or [])),
            }
            for item in active
        ],
        "understanding_ids": _ids(active, "understanding_id"),
        "evidence_ids": _understanding_evidence(active),
        "coverage_structure_ids": sorted({str(item) for item in (
            supplier.get("coverage_structure_ids") or [])} | {
            str(item) for understanding in active
            for item in (understanding.get("supporting_structure_ids") or [])
        }),
        "register_disposition_ids": sorted(map(str, (supplier.get("register_dispositions") or {}).keys())),
        "open_question_ids": _ids(supplier.get("open_questions") or [], "question_id"),
    }


def _projection_understanding_sequences(
        projection: Mapping[str, Any],
) -> list[tuple[str, list[dict[str, Any]]]]:
    """Return the same promoted-understanding inputs consumed by ``_manifest``.

    The v2 envelope intentionally has no store lookup seam: these sequences are
    the authoritative promoted objects supplied to the entry builder already.
    """
    sequences: list[tuple[str, list[dict[str, Any]]]] = []
    for supplier_id in projection.get("lineage", {}).get("frozen_field_supplier_ids") or []:
        supplier = (projection.get("suppliers") or {}).get(str(supplier_id))
        if not isinstance(supplier, Mapping):
            raise ValueError("projection frozen cohort supplier is missing")
        subject_id = str(supplier.get("supplier_id") or "")
        if not subject_id:
            raise ValueError("projection supplier_id is required for v2 understanding projection")
        sequences.append((subject_id, [dict(item) for item in (
            supplier.get("board_understandings") or [])
            if isinstance(item, Mapping) and item.get("contract_version") == UNDERSTANDING_V2]))
    buyer = projection.get("buyer") or {}
    if not isinstance(buyer, Mapping):
        raise ValueError("projection buyer is required for v2 understanding projection")
    buyer_id = str(buyer.get("buyer_id") or "")
    if not buyer_id:
        raise ValueError("projection buyer_id is required for v2 understanding projection")
    sequences.append((buyer_id, [dict(item) for item in (buyer.get("board_understandings") or [])
                                if isinstance(item, Mapping)
                                and item.get("contract_version") == UNDERSTANDING_V2]))
    return sequences


def _understanding_ref(subject_id: str, understanding_id: Any) -> str:
    identifier = str(understanding_id or "").strip()
    if not identifier:
        raise ValueError("v2 understanding_id is required")
    return f"{subject_id}:{identifier}"


def _validate_c7_understanding(understanding: Mapping[str, Any]) -> None:
    """Validate the C7 full-node floor without projecting or normalising it."""
    missing = [key for key in _C7_UNDERSTANDING_FIELDS if key not in understanding]
    if missing:
        raise ValueError("envelope v2 understanding missing C7 field: " + missing[0])
    thesis = understanding.get("thesis")
    if not isinstance(thesis, Mapping):
        raise ValueError("envelope v2 understanding thesis block is required")
    thesis_missing = [key for key in _C7_THESIS_FIELDS if key not in thesis]
    if thesis_missing:
        raise ValueError("envelope v2 understanding thesis missing C7 field: " + thesis_missing[0])
    for edge_key in ("supporting_understanding_ids", "contrary_evidence_ids"):
        if not isinstance(understanding.get(edge_key), list):
            raise ValueError(f"envelope_v2_edge_presence requires {edge_key} list")
    errors = validate_thesis_understanding_v2(understanding)
    if errors:
        raise ValueError("envelope v2 promoted understanding is invalid: " + "; ".join(errors))


def _embedded_v2_understandings(
        understandings: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    embedded: list[dict[str, Any]] = []
    for understanding in _active_v2(understandings):
        _validate_c7_understanding(understanding)
        full = copy.deepcopy(understanding)
        embedded.append({"understanding": full, "content_hash": _hash(full)})
    return embedded


def _resolve_cited_ref(
        source_ref: str, cited_id: str,
        all_refs: Mapping[str, Mapping[str, Any]],
) -> str | None:
    """Resolve a literal Stage C dependency, preferring the source subject.

    Existing promoted ids can be supplier-local. A source-local reference is
    therefore authoritative; cross-subject dependencies must be globally
    unambiguous in the passed understanding sequences.
    """
    subject_id = source_ref.split(":", 1)[0]
    local_ref = f"{subject_id}:{cited_id}"
    if local_ref in all_refs:
        return local_ref
    matches = [ref for ref, item in all_refs.items()
               if str(item.get("understanding_id")) == cited_id]
    if len(matches) > 1:
        raise ValueError(f"ambiguous cited understanding dependency: {cited_id}")
    return matches[0] if matches else None


def _build_dependency_closure(
        sequences: Sequence[tuple[str, Sequence[Mapping[str, Any]]]],
) -> list[dict[str, Any]]:
    all_refs: dict[str, Mapping[str, Any]] = {}
    active_refs: set[str] = set()
    for subject_id, understandings in sequences:
        active_ids = {
            str(item.get("understanding_id")) for item in _active_v2(understandings)
        }
        for understanding in understandings:
            ref = _understanding_ref(subject_id, understanding.get("understanding_id"))
            if ref in all_refs:
                raise ValueError("duplicate subject-qualified v2 understanding reference")
            all_refs[ref] = understanding
            if str(understanding.get("understanding_id")) in active_ids:
                active_refs.add(ref)
    closure: list[dict[str, Any]] = []
    for subject_id, understandings in sequences:
        for understanding in _active_v2(understandings):
            source_ref = _understanding_ref(subject_id, understanding.get("understanding_id"))
            for cited in understanding.get("supporting_understanding_ids") or []:
                cited_id = str(cited or "").strip()
                if not cited_id:
                    raise ValueError("supporting_understanding_ids must contain ids")
                target_ref = _resolve_cited_ref(source_ref, cited_id, all_refs)
                if target_ref is None:
                    raise ValueError(
                        "cited understanding is absent without a named-absence receipt: " + cited_id)
                if target_ref in active_refs:
                    closure.append({
                        "source_understanding_ref": source_ref,
                        "cited_understanding_id": cited_id,
                        "status": "present",
                        "target_understanding_ref": target_ref,
                    })
                else:
                    target = all_refs[target_ref]
                    closure.append({
                        "source_understanding_ref": source_ref,
                        "cited_understanding_id": cited_id,
                        "status": "named_absent",
                        "target_understanding_ref": target_ref,
                        "reason": "superseded_or_inactive_promoted_v2:"
                                  + str(target.get("epistemic_status") or "unknown"),
                    })
    closure.sort(key=lambda item: (
        item["source_understanding_ref"], item["cited_understanding_id"],
        item["target_understanding_ref"], item["status"],
    ))
    return closure


def build_stage_d_thesis_entry(
        projection: Mapping[str, Any], readiness_receipt: Mapping[str, Any],
        stage_b: Mapping[str, Any], requirement_rows: Sequence[Mapping[str, Any],],
        comparative_account: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the immutable, thesis-native input for ``stage_d_sufficiency_thesis``."""
    if not all(isinstance(value, Mapping) for value in
               (projection, readiness_receipt, stage_b, comparative_account)):
        raise ValueError("thesis entry inputs must be mappings")
    if not isinstance(requirement_rows, (list, tuple)):
        raise ValueError("requirement rows must be an ordered list")
    _verify_projection_and_stage_b(projection, stage_b, requirement_rows)
    _verify_receipt(readiness_receipt)
    _verify_comparative_account(comparative_account, str(projection["projection_hash"]))
    if ((readiness_receipt.get("freeze_binding") or {}).get("lineage")
            != projection.get("lineage")):
        raise ValueError("readiness receipt does not bind projection lineage")

    supplier_manifests: list[dict[str, Any]] = []
    all_supplier_v2: list[dict[str, Any]] = []
    active_supplier_v2: list[dict[str, Any]] = []
    all_questions: list[dict[str, Any]] = []
    register_ids: set[str] = set()
    coverage_ids: set[str] = set()
    for supplier_id in projection.get("lineage", {}).get("frozen_field_supplier_ids") or []:
        supplier = (projection.get("suppliers") or {}).get(str(supplier_id))
        if not isinstance(supplier, Mapping):
            raise ValueError("projection frozen cohort supplier is missing")
        all_v2 = [dict(item) for item in (supplier.get("board_understandings") or [])
                  if item.get("contract_version") == UNDERSTANDING_V2]
        manifest = _manifest(all_v2, supplier)
        supplier_manifests.append(manifest)
        all_supplier_v2.extend(all_v2)
        active_supplier_v2.extend(_active_v2(all_v2))
        all_questions.extend(supplier.get("open_questions") or [])
        register_ids.update(map(str, (supplier.get("register_dispositions") or {}).keys()))
        coverage_ids.update(manifest["coverage_structure_ids"])

    buyer = projection.get("buyer") or {}
    all_buyer_v2 = [dict(item) for item in (buyer.get("board_understandings") or [])
                    if item.get("contract_version") == UNDERSTANDING_V2]
    active_buyer_v2 = _active_v2(all_buyer_v2)
    all_questions.extend(buyer.get("open_questions") or [])
    buyer_manifest = _manifest(all_buyer_v2, buyer)
    coverage_ids.update(buyer_manifest["coverage_structure_ids"])

    all_v2 = all_supplier_v2 + all_buyer_v2
    active_v2 = active_supplier_v2 + active_buyer_v2
    source_understanding_ids = sorted(
        ref for supplier in (projection.get("suppliers") or {}).values()
        for ref in _source_understanding_refs(
            supplier.get("supplier_id"),
            [item for item in (supplier.get("board_understandings") or [])
             if item.get("contract_version") == UNDERSTANDING_V2])
    ) + _source_understanding_refs(buyer.get("buyer_id"), all_buyer_v2)
    included_understanding_ids = _understanding_refs(supplier_manifests + [buyer_manifest])
    inactive_ids = sorted(set(source_understanding_ids) - set(included_understanding_ids))
    inactive_omissions = [{"id": item, "reason": "superseded_or_inactive_promoted_v2"}
                           for item in inactive_ids]

    source_evidence_ids = _understanding_evidence(all_v2)
    included_evidence_ids = _understanding_evidence(active_v2)
    inactive_evidence_omissions = [
        {"id": item, "reason": "only_referenced_by_superseded_or_inactive_understanding"}
        for item in sorted(set(source_evidence_ids) - set(included_evidence_ids))
    ]
    critic_receipts = list(projection.get("critic_receipts") or [])
    critic_ids = _ids(critic_receipts, "receipt_id") if critic_receipts else []
    question_ids = _ids(all_questions, "question_id") if all_questions else []
    comparative_id = str(comparative_account["content_hash"])

    receipt = copy.deepcopy(dict(readiness_receipt))
    allowed = list(_READY_OUTCOMES if receipt.get("ready_for_stage_d") is True
                   else _NONREADY_OUTCOMES)
    result: dict[str, Any] = {
        "contract_version": THESIS_ENTRY_VERSION,
        "lineage": copy.deepcopy(dict(projection["lineage"])),
        "projection_hash": projection["projection_hash"],
        "thesis_readiness_receipt": receipt,
        "frozen_cohort": [
            {"supplier_id": supplier.get("supplier_id"), "name": supplier.get("name")}
            for supplier in supplier_manifests
        ],
        "requirement_rows": copy.deepcopy(list(requirement_rows)),
        "buyer_frame_orientation": bootstrap_buyer_frame(stage_b),
        "buyer_account_manifest": buyer_manifest,
        "local_account_manifests": supplier_manifests,
        "comparative_account": copy.deepcopy(dict(comparative_account)),
        "allowed_stage_d_outcomes": allowed,
        "reconciliation_receipts": {
            "understandings": _receipt(source_understanding_ids, included_understanding_ids,
                                        inactive_omissions),
            "evidence_ids": _receipt(source_evidence_ids, included_evidence_ids,
                                      inactive_evidence_omissions),
            "coverage_structure_ids": _receipt(sorted(coverage_ids), sorted(coverage_ids)),
            "register_dispositions": _receipt(sorted(register_ids), sorted(register_ids)),
            "critic_receipts": _receipt(critic_ids, critic_ids),
            "open_questions": _receipt(question_ids, question_ids),
            "comparative_accounts": _receipt([comparative_id], [comparative_id]),
        },
    }
    assert_no_field_pattern(result)
    _no_key(result, _LEGACY_KEYS)
    result["content_hash"] = _hash(result)
    validate_stage_d_thesis_entry(result)
    return result


def build_stage_d_thesis_entry_v2(
        projection: Mapping[str, Any], readiness_receipt: Mapping[str, Any],
        stage_b: Mapping[str, Any], requirement_rows: Sequence[Mapping[str, Any],],
        comparative_account: Mapping[str, Any],
) -> dict[str, Any]:
    """Build C7's immutable full-node envelope beside the D0-only v1 seam.

    The shared metadata/reconciliation surface is deliberately inherited from
    v1. Only the active-understanding manifests are widened, directly from the
    promoted objects passed in ``projection``; no secondary store is queried.
    """
    result = build_stage_d_thesis_entry(
        projection, readiness_receipt, stage_b, requirement_rows, comparative_account)
    sequences = _projection_understanding_sequences(projection)
    full_by_subject = {
        subject_id: _embedded_v2_understandings(understandings)
        for subject_id, understandings in sequences
    }
    for manifest in result["local_account_manifests"] + [result["buyer_account_manifest"]]:
        subject_id = str(manifest.get("supplier_id", manifest.get("buyer_id")) or "")
        if subject_id not in full_by_subject:
            raise ValueError("v2 manifest subject has no promoted understanding input")
        manifest["active_promoted_understandings"] = copy.deepcopy(full_by_subject[subject_id])
    result["contract_version"] = THESIS_ENTRY_V2_VERSION
    result["understanding_dependency_closure"] = _build_dependency_closure(sequences)
    result["content_hash"] = _hash({key: value for key, value in result.items()
                                    if key != "content_hash"})
    validate_stage_d_thesis_entry_v2(result)
    return result


def validate_stage_d_thesis_entry(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the immutable envelope independently before thesis D0 uses it."""
    if not isinstance(envelope, Mapping) or envelope.get("contract_version") != THESIS_ENTRY_VERSION:
        raise ValueError("unsupported thesis Stage D entry envelope")
    _no_key(envelope, _LEGACY_KEYS)
    assert_no_field_pattern(envelope)
    payload = {key: value for key, value in envelope.items() if key != "content_hash"}
    if envelope.get("content_hash") != _hash(payload):
        raise ValueError("thesis entry envelope content_hash is invalid")
    lineage = envelope.get("lineage")
    if not isinstance(lineage, Mapping) or not envelope.get("projection_hash"):
        raise ValueError("thesis entry lineage and projection_hash are required")
    if lineage.get("requirement_rows_hash") != requirement_rows_hash(envelope.get("requirement_rows") or []):
        raise ValueError("thesis entry requirement rows do not match lineage")
    readiness = envelope.get("thesis_readiness_receipt")
    if not isinstance(readiness, Mapping):
        raise ValueError("thesis entry readiness receipt is required")
    _verify_receipt(readiness)
    if ((readiness.get("freeze_binding") or {}).get("lineage") != lineage
            or (readiness.get("freeze_binding") or {}).get("projection_hash") != envelope.get("projection_hash")):
        raise ValueError("thesis entry readiness receipt has stale freeze binding")
    expected_outcomes = list(_READY_OUTCOMES if readiness.get("ready_for_stage_d") is True
                             else _NONREADY_OUTCOMES)
    if envelope.get("allowed_stage_d_outcomes") != expected_outcomes:
        raise ValueError("thesis entry outcomes must derive only from readiness")
    account = envelope.get("comparative_account")
    if not isinstance(account, Mapping):
        raise ValueError("thesis entry comparative account is required")
    _verify_comparative_account(account, str(envelope["projection_hash"]))
    _validate_reconciliation(envelope.get("reconciliation_receipts") or {})
    receipts = envelope["reconciliation_receipts"]
    cohort_ids = [str(item.get("supplier_id")) for item in envelope.get("frozen_cohort") or []]
    manifest_ids = [str(item.get("supplier_id")) for item in envelope.get("local_account_manifests") or []]
    if cohort_ids != [str(item) for item in lineage.get("frozen_field_supplier_ids") or []] or cohort_ids != manifest_ids:
        raise ValueError("thesis entry cohort and local manifests must preserve lineage order")
    for manifest in envelope.get("local_account_manifests") or []:
        active = manifest.get("active_promoted_understandings") or []
        if {str(item.get("understanding_id")) for item in active if isinstance(item, Mapping)} != set(
                map(str, manifest.get("understanding_ids") or [])):
            raise ValueError("local manifest active understanding ids are inconsistent")
        if any(item.get("contract_version") != UNDERSTANDING_V2
               or not str(item.get("epistemic_status") or "").strip()
               for item in active if isinstance(item, Mapping)):
            raise ValueError("local manifest must contain active promoted v2 understandings")
    included_understandings = _understanding_refs(
        list(envelope.get("local_account_manifests") or [])
        + [envelope.get("buyer_account_manifest") or {}])
    manifests = list(envelope.get("local_account_manifests") or [])
    buyer_manifest = envelope.get("buyer_account_manifest") or {}
    if not isinstance(buyer_manifest, Mapping):
        raise ValueError("buyer account manifest is invalid")
    manifests_with_buyer = manifests + [buyer_manifest]
    included_evidence = sorted({str(item) for manifest in manifests_with_buyer
                                for item in (manifest.get("evidence_ids") or [])})
    included_coverage = sorted({str(item) for manifest in manifests_with_buyer
                                for item in (manifest.get("coverage_structure_ids") or [])})
    included_register = sorted({str(item) for manifest in manifests_with_buyer
                                for item in (manifest.get("register_disposition_ids") or [])})
    included_questions = sorted({str(item) for manifest in manifests_with_buyer
                                 for item in (manifest.get("open_question_ids") or [])})
    if receipts["understandings"]["included_ids"] != included_understandings:
        raise ValueError("understanding reconciliation does not match manifests")
    if receipts["evidence_ids"]["included_ids"] != included_evidence:
        raise ValueError("evidence reconciliation does not match manifests")
    if receipts["coverage_structure_ids"]["included_ids"] != included_coverage:
        raise ValueError("coverage reconciliation does not match manifests")
    if receipts["register_dispositions"]["included_ids"] != included_register:
        raise ValueError("register reconciliation does not match manifests")
    if receipts["open_questions"]["included_ids"] != included_questions:
        raise ValueError("question reconciliation does not match manifests")
    if receipts["comparative_accounts"]["included_ids"] != [str(account["content_hash"])]:
        raise ValueError("comparative account is not hash-accounted in reconciliation")
    return copy.deepcopy(dict(envelope))


def _v2_embedded_understandings(
        envelope: Mapping[str, Any],
) -> dict[str, Mapping[str, Any]]:
    """Verify full verbatim nodes and return them keyed by subject-qualified id."""
    embedded: dict[str, Mapping[str, Any]] = {}
    manifests = list(envelope.get("local_account_manifests") or []) + [
        envelope.get("buyer_account_manifest") or {}]
    for manifest in manifests:
        if not isinstance(manifest, Mapping):
            raise ValueError("v2 account manifest is invalid")
        subject_id = str(manifest.get("supplier_id", manifest.get("buyer_id")) or "")
        if not subject_id:
            raise ValueError("v2 account manifest subject is required")
        active = manifest.get("active_promoted_understandings")
        if not isinstance(active, list):
            raise ValueError("v2 active promoted understandings must be a list")
        ids: list[str] = []
        for item in active:
            if not isinstance(item, Mapping) or set(item) != {"understanding", "content_hash"}:
                raise ValueError("v2 embedded understanding must contain only object and content_hash")
            understanding = item.get("understanding")
            if not isinstance(understanding, Mapping):
                raise ValueError("v2 embedded understanding object is required")
            if item.get("content_hash") != _hash(understanding):
                raise ValueError("v2 embedded understanding content_hash is invalid")
            _validate_c7_understanding(understanding)
            ref = _understanding_ref(subject_id, understanding.get("understanding_id"))
            if ref in embedded:
                raise ValueError("duplicate v2 embedded understanding reference")
            embedded[ref] = understanding
            ids.append(str(understanding["understanding_id"]))
        if sorted(ids) != sorted(map(str, manifest.get("understanding_ids") or [])):
            raise ValueError("v2 embedded understanding ids do not match manifest")
    return embedded


def _v1_summary_from_full(understanding: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "understanding_id": understanding.get("understanding_id"),
        "contract_version": understanding.get("contract_version"),
        "epistemic_status": understanding.get("epistemic_status"),
        "supporting_evidence_ids": sorted(map(
            str, understanding.get("supporting_evidence_ids") or [])),
        "contrary_evidence_ids": sorted(map(str, understanding.get("contrary_evidence_ids") or [])),
        "disconfirming_evidence_ids": sorted(map(
            str, ((understanding.get("thesis") or {}).get("disconfirming_evidence_ids") or []))),
        "cited_requirement_row_ids": sorted(map(
            str, ((understanding.get("thesis") or {}).get("applicability_boundary") or {}).get(
                "requirement_row_ids") or [])),
    }


def _validate_v2_dependency_closure(
        embedded: Mapping[str, Mapping[str, Any]], closure: Any,
) -> None:
    if not isinstance(closure, list):
        raise ValueError("v2 understanding dependency closure is required")
    expected: set[tuple[str, str]] = set()
    for source_ref, understanding in embedded.items():
        for cited in understanding.get("supporting_understanding_ids") or []:
            cited_id = str(cited or "").strip()
            if not cited_id:
                raise ValueError("supporting_understanding_ids must contain ids")
            expected.add((source_ref, cited_id))
    received: set[tuple[str, str]] = set()
    graph: dict[str, set[str]] = {ref: set() for ref in embedded}
    for receipt in closure:
        if not isinstance(receipt, Mapping):
            raise ValueError("v2 dependency closure receipt must be an object")
        source_ref = str(receipt.get("source_understanding_ref") or "")
        cited_id = str(receipt.get("cited_understanding_id") or "")
        target_ref = str(receipt.get("target_understanding_ref") or "")
        status = receipt.get("status")
        key = (source_ref, cited_id)
        if key in received:
            raise ValueError("duplicate v2 dependency closure receipt")
        received.add(key)
        if source_ref not in embedded or key not in expected:
            raise ValueError("v2 dependency closure receipt cites an unknown edge")
        if status == "present":
            if target_ref not in embedded or str(embedded[target_ref].get("understanding_id")) != cited_id:
                raise ValueError("v2 present dependency is not embedded")
            if "reason" in receipt:
                raise ValueError("v2 present dependency cannot carry an absence reason")
            graph[source_ref].add(target_ref)
        elif status == "named_absent":
            if target_ref in embedded:
                raise ValueError("v2 named-absent dependency is unexpectedly embedded")
            if not str(receipt.get("reason") or "").strip():
                raise ValueError("v2 named-absent dependency requires a reason receipt")
        else:
            raise ValueError("v2 dependency closure status is invalid")
    if received != expected:
        raise ValueError("cited understanding is absent without a named-absence receipt")

    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(ref: str) -> None:
        if ref in visiting:
            raise ValueError("v2 supporting_understanding_ids dependency cycle")
        if ref in visited:
            return
        visiting.add(ref)
        for child in graph[ref]:
            visit(child)
        visiting.remove(ref)
        visited.add(ref)

    for ref in graph:
        visit(ref)


def validate_stage_d_thesis_entry_v2(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Validate C7's full promoted-v2 projection and dependency graph."""
    if not isinstance(envelope, Mapping) or envelope.get("contract_version") != THESIS_ENTRY_V2_VERSION:
        raise ValueError("unsupported v2 thesis Stage D entry envelope")
    _no_key(envelope, _LEGACY_KEYS)
    assert_no_field_pattern(envelope)
    payload = {key: value for key, value in envelope.items() if key != "content_hash"}
    if envelope.get("content_hash") != _hash(payload):
        raise ValueError("v2 thesis entry envelope content_hash is invalid")
    # Check the full-node C7 floor first so a truncated node receives the
    # specific projection failure, rather than a derived v1-summary error.
    embedded = _v2_embedded_understandings(envelope)

    # v1's deterministic lineage/readiness/reconciliation checks remain the
    # canonical shared envelope floor. Validate a version-local copy so this
    # function never changes the D0 v1 validator or its accepted bytes.
    v1_view = copy.deepcopy(dict(envelope))
    v1_view["contract_version"] = THESIS_ENTRY_VERSION
    v1_view.pop("understanding_dependency_closure", None)
    for manifest in list(v1_view.get("local_account_manifests") or []) + [
            v1_view.get("buyer_account_manifest") or {}]:
        if isinstance(manifest, Mapping):
            manifest["active_promoted_understandings"] = [
                _v1_summary_from_full(item["understanding"])
                for item in manifest.get("active_promoted_understandings") or []
                if isinstance(item, Mapping) and isinstance(item.get("understanding"), Mapping)
            ]
    v1_view["content_hash"] = _hash({key: value for key, value in v1_view.items()
                                     if key != "content_hash"})
    validate_stage_d_thesis_entry(v1_view)
    _validate_v2_dependency_closure(
        embedded, envelope.get("understanding_dependency_closure"))
    return copy.deepcopy(dict(envelope))


def operation_requires_v2_envelope(operation: str) -> bool:
    """Whether a thesis P2/P3/P4 operation is barred from the summary envelope."""
    return str(operation or "") in _V2_REQUIRED_OPERATIONS


def validate_stage_d_thesis_entry_for_operation(
        envelope: Mapping[str, Any], operation: str,
) -> dict[str, Any]:
    """Validate the entry version permitted for one thesis operation."""
    if operation_requires_v2_envelope(operation):
        if envelope.get("contract_version") != THESIS_ENTRY_V2_VERSION:
            raise ValueError(f"{operation} requires a v2 thesis entry envelope")
        return validate_stage_d_thesis_entry_v2(envelope)
    return validate_stage_d_thesis_entry(envelope)


def validate_thesis_d0_outcome(envelope: Mapping[str, Any], proposed_outcome: str) -> str:
    """Validate a thesis D0 proposed outcome without changing legacy Stage D."""
    validated = validate_stage_d_thesis_entry(envelope)
    outcome = str(proposed_outcome or "")
    if outcome not in validated["allowed_stage_d_outcomes"]:
        raise ValueError("thesis D0 outcome is not allowed by readiness")
    if outcome == "no_credible_field":
        account_hash = str((validated.get("comparative_account") or {}).get("content_hash") or "")
        receipt = (validated.get("reconciliation_receipts") or {}).get("comparative_accounts") or {}
        if account_hash not in receipt.get("included_ids", []):
            raise ValueError("no_credible_field requires a hash-accounted comparative account")
        for manifest in validated.get("local_account_manifests") or []:
            dispositions = manifest.get("active_promoted_understandings") or []
            if not any(str(item.get("epistemic_status")) in _D5_DISPOSITIONED_STATUSES
                       for item in dispositions if isinstance(item, Mapping)):
                raise ValueError(
                    "no_credible_field requires every frozen supplier to carry an active "
                    "promoted v2 understanding with a supported/challenged disposition"
                )
    return outcome


from active_board_stage_d_thesis_winning_bar import (  # noqa: E402
    THESIS_D0_ASSESSMENT_VERSION,
    THESIS_WINNING_BAR_VERSION,
    build_buyer_winning_bar_thesis,
    build_thesis_d0_assessment,
    validate_buyer_winning_bar_thesis,
    validate_thesis_d0_assessment,
)

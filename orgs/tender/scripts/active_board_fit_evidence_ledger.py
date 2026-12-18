"""NEW BUILD (thesis-first rebuild) — see ops/pipeline_rebuild_old_vs_new.md.

Deterministic, per-award facts for the Layer D supplier-fit rebuild.  This
module deliberately does not turn a receipt into a fit judgement.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Any, Mapping, Sequence

ARTIFACT_VERSION = "active_board_fit_evidence_ledger.v1"
FRAMEWORK_STATUSES = frozenset({"framework_appointment", "appointed"})
SIMILARITY_RANK = {"uncoded": 0, "other": 1, "same_division": 2, "same_family": 3, "exact_cpv": 4}


class FrozenDict(dict):
    """A JSON-serialisable mapping whose ordinary mutation methods are disabled."""

    def _immutable(self, *args: Any, **kwargs: Any) -> None:
        raise TypeError("receipt is immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _immutable


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return FrozenDict({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(_freeze(item) for item in value)
    return value


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _content_hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _as_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _cpvs(value: Any) -> list[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            value = [value]
    if not isinstance(value, Sequence) or isinstance(value, (bytes, bytearray)):
        return []
    return list(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))


def _division_cpv(code: str) -> bool:
    return len(code) >= 2 and code[:2].isdigit()


def _ocid_supplier_count(award: Mapping[str, Any]) -> int | None:
    """Return a runner-supplied real OCID count, or ``None`` when unresolved."""
    if not str(award.get("ocid") or "").strip():
        return None
    try:
        count = int(award.get("ocid_supplier_count"))
    except (TypeError, ValueError):
        return None
    return count if count >= 1 else None


def _has_multiple_ocid_suppliers(award: Mapping[str, Any]) -> bool:
    count = _ocid_supplier_count(award)
    return count is not None and count > 1


def _has_explicit_framework_status(award: Mapping[str, Any]) -> bool:
    return str(award.get("framework_status") or "").strip().casefold() in FRAMEWORK_STATUSES


def _delivery_status(award: Mapping[str, Any]) -> tuple[str, str, int | None]:
    """Classify delivery from the real OCID count, failing closed when absent.

    A multi-supplier OCID is not evidence that this supplier delivered the
    work.  A sole-supplier OCID is.  Explicit framework status remains useful
    where the count cannot be resolved; ``value_kind`` is deliberately only a
    value-sizing field.
    """
    count = _ocid_supplier_count(award)
    if count is not None:
        return ("framework_appointment", "ocid_supplier_count", count) if count > 1 else ("delivered", "ocid_supplier_count", count)
    if _has_explicit_framework_status(award):
        return "framework_appointment", "explicit_framework_status", None
    # The immediate D0 consumer accepts only delivered/framework_appointment.
    # Conservatively exclude this unresolved receipt from delivered experience;
    # the explicit basis keeps it distinguishable from a known framework.
    return "framework_appointment", "unknown", None


def _pair_similarity(award_cpv: str, opportunity_cpv: str) -> str:
    if award_cpv == opportunity_cpv:
        return "exact_cpv"
    if len(award_cpv) >= 3 and len(opportunity_cpv) >= 3 and award_cpv[:3] == opportunity_cpv[:3]:
        return "same_family"
    if _division_cpv(award_cpv) and _division_cpv(opportunity_cpv) and award_cpv[:2] == opportunity_cpv[:2]:
        return "same_division"
    return "other"


def _work_similarity(award: Mapping[str, Any], opportunity_cpvs: Sequence[Any]) -> tuple[str, dict[str, Any], list[str]]:
    award_cpvs = _cpvs(award.get("cpvs", award.get("cpvs_json")))
    opportunity_codes = _cpvs(opportunity_cpvs)
    usable_opportunity = [code for code in opportunity_codes if _division_cpv(code)]
    if not usable_opportunity:
        raise ValueError("opportunity_requires_at_least_one_division_level_cpv")
    usable_award = [code for code in award_cpvs if _division_cpv(code)]
    unknowns = []
    if not award_cpvs:
        unknowns.append("award_cpv_uncoded")
    elif not usable_award:
        unknowns.append("award_cpv_uncoded")
    if any(len(code) < 8 for code in usable_award):
        unknowns.append("award_cpv_sparse")
    if any(len(code) < 8 for code in usable_opportunity):
        unknowns.append("opportunity_cpv_sparse")
    if not usable_award:
        detail = {
            "basis": "no division-level award CPV is recorded",
            "award_cpvs": award_cpvs,
            "per_opportunity_cpv": [
                {"opportunity_cpv": code, "relation": "uncoded", "matching_award_cpvs": []}
                for code in usable_opportunity
            ],
        }
        return "uncoded", detail, unknowns
    per_opportunity = []
    best = "uncoded"
    for opportunity_cpv in usable_opportunity:
        pairs = [(_pair_similarity(award_cpv, opportunity_cpv), award_cpv) for award_cpv in usable_award]
        relation = max(pairs, key=lambda pair: (SIMILARITY_RANK[pair[0]], pair[1]))[0]
        matching = sorted(code for item_relation, code in pairs if item_relation == relation)
        per_opportunity.append({
            "opportunity_cpv": opportunity_cpv,
            "relation": relation,
            "matching_award_cpvs": matching,
        })
        if SIMILARITY_RANK[relation] > SIMILARITY_RANK[best]:
            best = relation
    return best, {
        "basis": "structured CPV equality, then three-digit family, then two-digit division across every opportunity CPV",
        "award_cpvs": award_cpvs,
        "per_opportunity_cpv": per_opportunity,
    }, unknowns


def build_buyer_relation_lookup(
    opportunity: Mapping[str, Any], buyer_contexts: Sequence[Mapping[str, Any]], *, as_of: Any | None = None,
) -> dict[str, Any]:
    """Adapt public buyer-topology contexts into the D0 pure-function input."""
    opportunity_buyer_id = opportunity.get("buyer_id")
    if opportunity_buyer_id is None:
        raise ValueError("opportunity_buyer_id_required")
    contexts = {
        str(context["buyer_id"]): dict(context)
        for context in buyer_contexts if context.get("buyer_id") is not None
    }
    return {
        "opportunity_buyer_id": int(opportunity_buyer_id),
        "contexts": contexts,
        "as_of": str(as_of or opportunity.get("as_of") or opportunity.get("created_at") or "")[:10] or None,
    }


def _lookup_context(lookup: Mapping[str, Any], buyer_id: Any) -> Mapping[str, Any] | None:
    if buyer_id is None:
        return None
    contexts = lookup.get("contexts") or {}
    return contexts.get(str(buyer_id)) or contexts.get(buyer_id)


def _family(context: Mapping[str, Any] | None) -> str | None:
    family = (context or {}).get("family") or {}
    value = family.get("family") if isinstance(family, Mapping) else family
    value = str(value or "").strip()
    return value if value and value != "unknown" else None


def _geography(context: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    geography = (context or {}).get("selected_geography") or (context or {}).get("geography")
    return geography if isinstance(geography, Mapping) else None


def _geography_is_unknown(context: Mapping[str, Any] | None) -> bool:
    geography = _geography(context)
    conflicts = ((context or {}).get("geography_conflicts") or {})
    return not geography or not geography.get("nation") or any(bool(value) for value in conflicts.values())


def _buyer_relation(award: Mapping[str, Any], lookup: Mapping[str, Any]) -> tuple[str, dict[str, Any], list[str]]:
    opportunity_buyer_id = lookup.get("opportunity_buyer_id")
    award_buyer_id = award.get("buyer_id")
    if opportunity_buyer_id is None:
        raise ValueError("buyer_relation_lookup_requires_opportunity_buyer_id")
    if award_buyer_id is not None and str(award_buyer_id) == str(opportunity_buyer_id):
        return "same_buyer", {"opportunity_buyer_id": opportunity_buyer_id, "award_buyer_id": award_buyer_id}, []
    opportunity_context = _lookup_context(lookup, opportunity_buyer_id)
    award_context = _lookup_context(lookup, award_buyer_id)
    unknowns = []
    if award_buyer_id is None:
        unknowns.append("award_buyer_id_missing")
    if not _family(opportunity_context):
        unknowns.append("opportunity_buyer_family_unknown")
    if not _family(award_context):
        unknowns.append("award_buyer_family_unknown")
    if _geography_is_unknown(opportunity_context):
        unknowns.append("opportunity_buyer_geography_unknown_or_conflicting")
    if _geography_is_unknown(award_context):
        unknowns.append("award_buyer_geography_unknown_or_conflicting")
    detail = {
        "opportunity_buyer_id": opportunity_buyer_id,
        "award_buyer_id": award_buyer_id,
        "opportunity_family": _family(opportunity_context),
        "award_family": _family(award_context),
        "opportunity_geography": dict(_geography(opportunity_context) or {}),
        "award_geography": dict(_geography(award_context) or {}),
        "geography_match_basis": "resolved_nation",
    }
    if unknowns:
        return "unknown", detail, unknowns
    same = _family(opportunity_context) == _family(award_context) and (
        _geography(opportunity_context) or {} ).get("nation") == (_geography(award_context) or {}).get("nation")
    return ("same_family_and_geography" if same else "different"), detail, unknowns


def _delivery_geography(
    award: Mapping[str, Any], delivery_status: str, lookup: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, list[str]]:
    if delivery_status != "delivered":
        return None, ["delivery_geography_not_evidenced_for_framework_appointment"]
    direct = award.get("delivery_jurisdiction") or award.get("delivery_geography")
    if isinstance(direct, Mapping):
        return {"jurisdiction": dict(direct), "source": "award_delivery_jurisdiction"}, []
    context = _lookup_context(lookup, award.get("buyer_id"))
    geography = _geography(context)
    resolution = (context or {}).get("delivery_reach_resolution")
    if geography and resolution:
        return {
            "jurisdiction": dict(geography),
            "resolution": resolution,
            "source": "buyer_topology_jurisdiction",
        }, []
    return None, ["delivered_work_geography_unknown"]


def _recency(award: Mapping[str, Any], lookup: Mapping[str, Any]) -> tuple[str | None, str, list[str]]:
    award_date = _as_date(award.get("award_date"))
    if award_date is None:
        return None, "undated", ["award_date_missing"]
    as_of = _as_date(lookup.get("as_of"))
    if as_of is None:
        raise ValueError("buyer_relation_lookup_requires_as_of_for_dated_recency")
    months = (as_of.year - award_date.year) * 12 + as_of.month - award_date.month
    if as_of.day < award_date.day:
        months -= 1
    if months <= 24:
        bucket = "≤24m"
    elif months <= 60:
        bucket = "≤60m"
    else:
        bucket = "older"
    unknowns = ["award_date_after_as_of"] if months < 0 else []
    return award_date.isoformat(), bucket, unknowns


def _evidence_ids(award: Mapping[str, Any], award_id: Any) -> tuple[str, ...]:
    values = list(award.get("evidence_object_ids") or [])
    if award.get("event_id"):
        values.append(award["event_id"])
    elif award_id is not None:
        values.append(f"AWE-{award_id}")
    return tuple(sorted({str(value) for value in values if str(value)}))


def build_award_receipt(
    award: Mapping[str, Any], *, opportunity_cpvs: Sequence[Any], buyer_relation_lookup: Mapping[str, Any],
) -> FrozenDict:
    """Build one immutable factual receipt; all classification inputs are explicit."""
    award_id = award.get("award_id", award.get("id"))
    if award_id is None:
        raise ValueError("award_id_required")
    delivery_status, delivery_status_basis, supplier_count = _delivery_status(award)
    similarity, similarity_detail, similarity_unknowns = _work_similarity(award, opportunity_cpvs)
    buyer_relation, buyer_detail, buyer_unknowns = _buyer_relation(award, buyer_relation_lookup)
    geography, geography_unknowns = _delivery_geography(award, delivery_status, buyer_relation_lookup)
    award_date, recency, recency_unknowns = _recency(award, buyer_relation_lookup)
    unknowns = sorted(set(
        similarity_unknowns + buyer_unknowns + geography_unknowns + recency_unknowns
        + (["ocid_supplier_count_unknown"] if delivery_status_basis == "unknown" else [])
        + (["award_value_unknown"] if award.get("value") is None else [])
    ))
    return _freeze({
        "award_id": award_id,
        "evidence_object_ids": _evidence_ids(award, award_id),
        "delivery_status": delivery_status,
        "delivery_status_basis": delivery_status_basis,
        **({"framework_supplier_count": supplier_count} if delivery_status == "framework_appointment" and supplier_count is not None else {}),
        "work_similarity": similarity,
        "work_similarity_detail": similarity_detail,
        "buyer_relation": buyer_relation,
        "buyer_relation_detail": buyer_detail,
        "geography": geography,
        "award_date": award_date,
        "recency": recency,
        "coverage_unknowns": unknowns,
    })


def _opportunity_cpvs(opportunity: Mapping[str, Any]) -> list[str]:
    values = list(opportunity.get("cpvs") or [])
    primary = opportunity.get("primary_cpv")
    if primary:
        values.insert(0, primary)
    values.extend(opportunity.get("additional_cpvs") or [])
    return list(dict.fromkeys(str(value) for value in values if str(value)))


def build_ledger(
    supplier: Mapping[str, Any] | int, awards: Sequence[Mapping[str, Any]], *, opportunity: Mapping[str, Any],
    buyer_relation_lookup: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a deterministic ledger whose receipt order cannot depend on input order."""
    supplier_id = supplier.get("supplier_id", supplier.get("id")) if isinstance(supplier, Mapping) else supplier
    if supplier_id is None:
        raise ValueError("supplier_id_required")
    cpvs = _opportunity_cpvs(opportunity)
    receipts = [build_award_receipt(row, opportunity_cpvs=cpvs, buyer_relation_lookup=buyer_relation_lookup) for row in awards]
    receipts.sort(key=lambda receipt: (str(receipt["award_id"]), _canonical(receipt)))
    ledger = {
        "artifact_version": ARTIFACT_VERSION,
        "supplier_id": int(supplier_id),
        "opportunity_ocid": opportunity.get("ocid") or opportunity.get("opportunity_ocid"),
        "receipts": receipts,
    }
    ledger["content_hash"] = _content_hash(ledger)
    return ledger


_CERT_RE = re.compile(r"\b(?:certificate|certification|certified|accredit(?:ation|ed)|iso\s*\d)", re.I)
_FINANCIAL_RE = re.compile(r"(?:[£$€]\s*\d|\b(?:turnover|revenue|insurance|financial|accounts?)\b).*(?:\b(?:at least|minimum|greater than|above|threshold)\b|[£$€]|\d)", re.I)
_DELIVERY_RE = re.compile(r"\b(?:deliver(?:ed|y|ing)?|provide|perform|complete|prior experience|track record)\b", re.I)
_SUBMISSION_RE = re.compile(r"\b(?:submit|submission|upload|response|tender return|deadline|attach)\b", re.I)


def classify_requirement(statement: Any) -> str:
    """Route a requirement without deciding whether any supplier meets it."""
    text = str(statement or "")
    if _CERT_RE.search(text):
        return "cert_shaped"
    if _FINANCIAL_RE.search(text):
        return "financial_threshold"
    if _DELIVERY_RE.search(text):
        return "delivery_obligation"
    if _SUBMISSION_RE.search(text):
        return "submission"
    return "narrative"

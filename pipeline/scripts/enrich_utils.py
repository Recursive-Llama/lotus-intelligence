"""Shared formatting and scoring helpers for Generator A."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

# Accounts state machine
ACCOUNTS_FILED = "filed"
ACCOUNTS_NEW_COMPANY = "new_company"
ACCOUNTS_STALE = "stale"
ACCOUNTS_OVERDUE = "overdue"
ACCOUNTS_UNKNOWN = "unknown"


def normalize_charge_id(value: str | int | None) -> str:
    if value is None:
        return ""
    return str(value).strip()


def match_charge_to_filing(charge: dict, filing_charge_number: str | None) -> bool:
    if not filing_charge_number:
        return False
    fid = normalize_charge_id(filing_charge_number)
    if normalize_charge_id(charge.get("charge_code")) == fid:
        return True
    if normalize_charge_id(charge.get("charge_number")) == fid:
        return True
    return False


def extract_parties(charge: dict) -> list[str]:
    names: list[str] = []
    for p in charge.get("persons_entitled") or []:
        name = (p.get("name") or "").strip()
        if name:
            names.append(name)
    return names


def charge_amount_line(charge: dict) -> str:
    particulars = charge.get("particulars") or {}
    desc = (particulars.get("description") or "").strip()
    if desc and desc.lower() not in ("n/a", "n/a."):
        return desc
    classification = (charge.get("classification") or {}).get("description") or ""
    if classification:
        return classification
    return "Amount not stated in filing"


def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def format_month_year(value: str | None) -> str:
    d = parse_iso_date(value)
    if not d:
        return "—"
    return d.strftime("%b %Y")


def company_age_months(date_of_creation: str | None) -> int | None:
    created = parse_iso_date(date_of_creation)
    if not created:
        return None
    return (date.today().year - created.year) * 12 + (date.today().month - created.month)


def locality_from_profile(profile: dict) -> str:
    addr = profile.get("registered_office_address") or {}
    for key in ("locality", "region", "postal_code", "address_line_1"):
        val = (addr.get(key) or "").strip()
        if val:
            return val
    return "UK"


def accounts_status_bundle(
    profile: dict,
    *,
    stale_after_days: int = 548,
    new_company_max_months: int = 18,
) -> dict[str, Any]:
    """
    Classify accounts for scoring and display.

    - new_company: incorporated <18mo, no accounts filed yet (normal)
    - filed: accounts on CH, period end within stale threshold
    - stale: old enough to have filed but last accounts >18mo or never filed when mature
    - overdue: CH flags accounts overdue
    """
    accounts = profile.get("accounts") or {}
    last = accounts.get("last_accounts") or {}
    made_up = last.get("made_up_to")
    created = profile.get("date_of_creation")
    age_months = company_age_months(created)
    mature = age_months is not None and age_months >= new_company_max_months

    if accounts.get("overdue"):
        return {
            "accounts_status": "Accounts filing overdue on CH",
            "accounts_state": ACCOUNTS_OVERDUE,
            "accounts_age_days": None,
            "accounts_stale": True,
        }

    if made_up:
        made_date = parse_iso_date(made_up)
        age_days = (date.today() - made_date).days if made_date else None
        stale = age_days is not None and age_days > stale_after_days
        acc_type = last.get("type") or "accounts"
        line = f"Accounts to {made_up[:10]} ({acc_type} on CH)"
        if stale:
            line += f" — stale ({age_days} days since period end)"
        return {
            "accounts_status": line,
            "accounts_state": ACCOUNTS_STALE if stale else ACCOUNTS_FILED,
            "accounts_age_days": age_days,
            "accounts_stale": stale,
        }

    next_acc = accounts.get("next_accounts") or {}
    if not mature and age_months is not None:
        due = next_acc.get("period_end_on") or next_acc.get("due_on")
        due_part = f" — first period due {due[:10]}" if due else ""
        return {
            "accounts_status": f"New company — no accounts filed yet on CH{due_part}",
            "accounts_state": ACCOUNTS_NEW_COMPANY,
            "accounts_age_days": None,
            "accounts_stale": False,
        }

    if mature:
        return {
            "accounts_status": "No accounts filed on CH — stale (company mature, none on record)",
            "accounts_state": ACCOUNTS_STALE,
            "accounts_age_days": None,
            "accounts_stale": True,
        }

    return {
        "accounts_status": "No accounts filed on CH — none on record",
        "accounts_state": ACCOUNTS_UNKNOWN,
        "accounts_age_days": None,
        "accounts_stale": False,
    }


def charge_register_summary(total_count: int, all_charges: list[dict], current_code: str | None) -> str:
    if total_count <= 1:
        return "No prior charges on CH. First secured borrowing."
    outstanding = sum(1 for c in all_charges if c.get("status") == "outstanding")
    satisfied = sum(1 for c in all_charges if c.get("status") in ("fully-satisfied", "satisfied"))
    parts = [f"{total_count} charges on register"]
    if outstanding:
        parts.append(f"{outstanding} outstanding")
    if satisfied:
        parts.append(f"{satisfied} satisfied")
    return ". ".join(parts) + "."


def secured_party_display(parties: list[str]) -> str:
    if not parties:
        return "Not stated in filing"
    if len(parties) == 1:
        return parties[0]
    if len(parties) <= 4:
        return "; ".join(parties)
    return f"{parties[0]}; {parties[1]} (+{len(parties) - 2} more on CH)"


def bank_matches(parties: list[str], allowlist: list[str]) -> bool:
    combined = secured_party_display(parties).lower()
    return any(bank.lower() in combined for bank in allowlist)


def sic_label(sic_codes: list[str] | None) -> str:
    if not sic_codes:
        return "—"
    return ", ".join(sic_codes[:2])


def priority_why(row: dict) -> str:
    parts: list[str] = []
    if row.get("first_secured_borrowing"):
        parts.append("first secured borrowing on CH")
    if row.get("bank_match"):
        parts.append("mainstream bank lender")
    state = row.get("accounts_state")
    if state == ACCOUNTS_FILED and row.get("accounts_age_days") is not None:
        if row["accounts_age_days"] <= 365:
            parts.append("accounts filed within 12mo")
    elif state == ACCOUNTS_STALE:
        parts.append("accounts stale (mature company)")
    flags = row.get("filing_pattern_flags") or ""
    if "Officer appointment filed" in flags:
        parts.append("recent officer filing on CH")
    if row.get("sic_codes"):
        parts.append(f"target SIC {sic_label(row['sic_codes'])}")
    if not parts:
        parts.append("MR01 in target sector window")
    return " · ".join(parts)


def priority_score(row: dict, weights: dict | None = None) -> int:
    w = weights or {}
    score = 0
    if row.get("bank_match"):
        score += int(w.get("bank_match", 2))
    if row.get("first_secured_borrowing"):
        score += int(w.get("first_secured_borrowing", 2))
    state = row.get("accounts_state")
    if state == ACCOUNTS_FILED:
        age = row.get("accounts_age_days")
        if age is not None and age <= 365:
            score += int(w.get("accounts_fresh_12mo", 2))
        elif age is not None and age <= 548:
            score += int(w.get("accounts_fresh_18mo", 1))
    elif state == ACCOUNTS_NEW_COMPANY:
        score += int(w.get("new_company_neutral", 0))
    elif state == ACCOUNTS_STALE:
        score += int(w.get("accounts_stale_signal", 1))
    if row.get("company_status") == "active":
        score += int(w.get("active", 1))
    return score


def build_headline(rows: list[dict], region_label: str, week_of: str) -> str:
    total = len(rows)
    priority = [r for r in rows if r.get("priority")]
    n_pri = len(priority)

    lender_counts: dict[str, int] = {}
    for r in priority:
        party = r.get("secured_party") or "Unknown"
        lender_counts[party] = lender_counts.get(party, 0) + 1

    lender_note = ""
    if lender_counts:
        top = max(lender_counts.items(), key=lambda x: x[1])
        if top[1] >= 2:
            lender_note = f" Dominant secured party in priority set: {top[0]} ({top[1]} rows)."
        elif n_pri == 1:
            lender_note = f" Priority secured party: {top[0]}."

    pre = sum(1 for r in rows if r.get("stack_stage") == "pre_event")
    post = sum(1 for r in rows if r.get("stack_stage") == "post_event")
    stage_note = ""
    if pre or post:
        stage_note = f" Stack mix: {pre} pre-event, {post} post-event."
    return (
        f"This week ({week_of}): {total} financing-transition trigger"
        f"{'s' if total != 1 else ''} in {region_label}. "
        f"{n_pri} in the priority queue for broker follow-up.{stage_note}{lender_note} "
        f"All rows link to source filings or public evidence — information only, not credit advice."
    )

"""Companies House REST client for Generator A (stdlib only)."""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from typing import Any

BASE_URL = "https://api.company-information.service.gov.uk"


class CHClient:
    def __init__(self, api_key: str | None = None, min_interval: float = 0.5):
        self.api_key = api_key or os.environ["COMPANIES_HOUSE_API_KEY"]
        self.min_interval = min_interval
        self._last_request = 0.0

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_request = time.monotonic()

    def get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        self._throttle()
        url = path if path.startswith("http") else f"{BASE_URL}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url)
        credentials = f"{self.api_key}:".encode()
        req.add_header("Authorization", "Basic " + base64.b64encode(credentials).decode())
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {}
            raise

    def advanced_search_companies(
        self,
        sic_code: str,
        *,
        company_status: str = "active",
        size: int = 500,
        start_index: int = 0,
    ) -> dict[str, Any]:
        return self.get(
            "/advanced-search/companies",
            {
                "sic_codes": sic_code,
                "company_status": company_status,
                "size": size,
                "start_index": start_index,
            },
        )

    def company_profile(self, company_number: str) -> dict[str, Any]:
        return self.get(f"/company/{company_number}")

    def search_companies(self, query: str, *, items_per_page: int = 10) -> list[dict[str, Any]]:
        data = self.get(
            "/search/companies",
            {"q": query, "items_per_page": items_per_page},
        )
        return list(data.get("items") or [])

    def company_charges(
        self, company_number: str, *, items_per_page: int = 50
    ) -> tuple[list[dict[str, Any]], int]:
        """First page only — prefer company_charges_all for enrichment."""
        return self.company_charges_all(company_number, items_per_page=items_per_page)

    def company_charges_all(
        self, company_number: str, *, items_per_page: int = 50
    ) -> tuple[list[dict[str, Any]], int]:
        items: list[dict[str, Any]] = []
        start = 0
        total = 0
        while True:
            data = self.get(
                f"/company/{company_number}/charges",
                {"items_per_page": items_per_page, "start_index": start},
            )
            page = list(data.get("items") or [])
            total = int(data.get("total_count") or len(page))
            items.extend(page)
            if not page or start + len(page) >= total:
                break
            start += len(page)
        return items, total

    def resolve_charge_for_filing(
        self,
        company_number: str,
        filing_charge_number: str | None,
    ) -> tuple[dict | None, list[dict[str, Any]], int, str]:
        """
        Match MR01 filing to a charge register entry.

        Returns (charge, all_charges, total_count, match_status).
        match_status: matched | unresolved | no_charges
        """
        from enrich_utils import match_charge_to_filing

        all_charges, total = self.company_charges_all(company_number)
        if not all_charges:
            return None, [], 0, "no_charges"
        if not filing_charge_number:
            return None, all_charges, total, "unresolved"
        for ch in all_charges:
            if match_charge_to_filing(ch, filing_charge_number):
                return ch, all_charges, total, "matched"
        return None, all_charges, total, "unresolved"

    def officers_summary(self, company_number: str) -> str:
        data = self.get(
            f"/company/{company_number}/officers",
            {"items_per_page": 35, "register_view": "true"},
        )
        items = data.get("items") or []
        active = [i for i in items if not i.get("resigned_on")]
        if not active:
            return "Officers: see CH"
        if len(active) == 1:
            o = active[0]
            name = o.get("name", "")
            role = (o.get("officer_role") or "officer").replace("-", " ")
            appointed = (o.get("appointed_on") or "")[:7]
            suffix = f" (appointed {appointed})" if appointed else ""
            return f"Sole {role}: {name}{suffix}"
        recent = sorted(active, key=lambda x: x.get("appointed_on") or "", reverse=True)[0]
        name = recent.get("name", "")
        role = (recent.get("officer_role") or "officer").replace("-", " ")
        appointed = (recent.get("appointed_on") or "")[:7]
        extra = f" — most recent appointment {name} ({role}, {appointed})" if appointed else ""
        return f"{len(active)} officers on CH{extra}"

    def charge_detail(self, company_number: str, charge: dict) -> dict[str, Any]:
        link = (charge.get("links") or {}).get("self") or ""
        if not link:
            return charge
        detail = self.get(link)
        return detail if detail else charge

    def filing_history_mr01_since(
        self, company_number: str, since: date, *, items_per_page: int = 25
    ) -> list[dict[str, Any]]:
        data = self.get(
            f"/company/{company_number}/filing-history",
            {"items_per_page": items_per_page},
        )
        hits: list[dict[str, Any]] = []
        for item in data.get("items") or []:
            if item.get("type") != "MR01":
                continue
            filed = _parse_date(item.get("date"))
            if filed and filed >= since:
                hits.append(item)
        return hits


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None

#!/usr/bin/env python3
"""Auto-logged page fetcher for Hermes.

When Hermes needs to fetch a URL during enrichment work, it calls this wrapper
instead of writing its own Playwright code. The wrapper does the fetch and
auto-writes a tool-log entry — so every URL Hermes loads is captured with real
wall-clock timestamp, response status, body length, and (optionally) extracted
text.

Usage (CLI):
    python fetch_page.py "https://example.com"            # plain text to stdout
    python fetch_page.py "https://example.com" --html     # raw HTML
    python fetch_page.py "https://example.com" --selector "main"  # text under selector
    python fetch_page.py "https://example.com" --json     # structured response

Usage (library):
    from fetch_page import fetch
    result = fetch("https://example.com")
    print(result["text"])           # rendered text content
    print(result["status"])
    print(result["title"])
"""

from __future__ import annotations

import sys, os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _ensure_venv import ensure_project_venv; ensure_project_venv("playwright")

import argparse
import json
import time
from typing import Any

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from tool_log import log_call
from _resilience import with_retry

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_2_1) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

# Lightweight stealth: override the most obvious automation fingerprints before
# any page script runs. Doesn't defeat hCaptcha/reCAPTCHA puzzles, but reliably
# gets us past Cloudflare/SiteGuard's JS bot-detection on a chunk of UK broker sites.
_STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'languages', { get: () => ['en-GB', 'en'] });
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
window.chrome = { runtime: {} };
const origQuery = window.navigator.permissions ? window.navigator.permissions.query : null;
if (origQuery) {
  window.navigator.permissions.query = (parameters) => (
    parameters.name === 'notifications'
      ? Promise.resolve({ state: Notification.permission })
      : origQuery(parameters)
  );
}
"""


@with_retry(
    kind="fetch_page",
    max_attempts=2,
    base_delay_s=3,
    second_delay_s=3,
    retryable=(PlaywrightTimeoutError, ConnectionError),
)
def fetch(
    url: str,
    *,
    selector: str | None = None,
    return_html: bool = False,
    timeout_ms: int = 30000,
    wait_for_networkidle: bool = True,
) -> dict[str, Any]:
    """Fetch a page. Auto-logs the call to the tool log."""
    t0 = time.time()
    result: dict[str, Any] = {"url": url}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"],
            )
            ctx = browser.new_context(
                user_agent=USER_AGENT,
                viewport={"width": 1920, "height": 1080},
                locale="en-GB",
                timezone_id="Europe/London",
                extra_http_headers={
                    "Accept-Language": "en-GB,en;q=0.9",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                },
            )
            ctx.add_init_script(_STEALTH_INIT_SCRIPT)
            page = ctx.new_page()
            response = page.goto(url, timeout=timeout_ms)
            if wait_for_networkidle:
                try:
                    page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 15000))
                except Exception:
                    pass  # don't fail just because networkidle didn't fire
            status = response.status if response else 0
            title = page.title() or ""
            final_url = page.url
            if selector:
                try:
                    text = page.eval_on_selector(selector, "el => el.innerText")
                except Exception:
                    text = page.eval_on_selector("body", "el => el.innerText")
            else:
                text = page.eval_on_selector("body", "el => el.innerText")
            html = page.content() if return_html else None
            browser.close()

        result.update({
            "status": status,
            "final_url": final_url,
            "title": title,
            "text": text,
            "text_length": len(text),
        })
        if html:
            result["html"] = html
        outcome = "ok" if 200 <= status < 400 else ("partial" if status >= 400 else "error")
        log_call(
            "fetch_page",
            input={"url": url, "selector": selector},
            outcome=outcome,
            result_summary=f"{status} {title[:40]!r} {len(text)}B body",
            duration_ms=int((time.time() - t0) * 1000),
        )
        return result
    except Exception as exc:
        log_call(
            "fetch_page",
            input={"url": url, "selector": selector},
            outcome="error",
            error=str(exc),
            duration_ms=int((time.time() - t0) * 1000),
        )
        result["error"] = str(exc)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--selector", help="CSS selector to extract text from (default: body)")
    parser.add_argument("--html", action="store_true", help="Print raw HTML instead of text")
    parser.add_argument("--json", action="store_true", help="Print full result as JSON")
    parser.add_argument("--timeout-ms", type=int, default=30000)
    args = parser.parse_args()

    result = fetch(
        args.url,
        selector=args.selector,
        return_html=args.html,
        timeout_ms=args.timeout_ms,
    )

    if args.json:
        # Don't dump html into stdout via --json unless explicitly asked
        result.pop("html", None)
        print(json.dumps(result, indent=2, default=str))
    elif args.html:
        print(result.get("html", ""))
    else:
        print(result.get("text", ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

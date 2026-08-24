"""Playwright adapter for JS-rendered / bot-protected portals.

eniSpace sits behind an F5/Volterra bot defence: the documented AJAX endpoint
returns ``HTTP 200`` with an empty body for a plain HTTP client *and* for a
``fetch()`` forged from inside the page. What does work is driving the portal's
own UI - load the page, click its search button, and read the HTML the site
itself renders. The adapter therefore supports three strategies, tried in order:

1. ``xhr_url``  - replay a request from the page context (works on many sites),
2. captured responses matching ``capture_url_pattern``,
3. ``click_selectors`` + the resulting rendered DOM (what eniSpace needs).
"""

from __future__ import annotations

import logging

from ..config import AppOptions, SourceConfig
from .base import Adapter, FetchError, FetchResult

logger = logging.getLogger(__name__)

DEFAULT_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_IN_PAGE_FETCH = """
async ({ url, method, headers }) => {
    try {
        const res = await fetch(url, {
            method,
            headers,
            credentials: 'include',
            cache: 'no-store',
        });
        const body = await res.text();
        return {
            ok: true,
            status: res.status,
            body,
            contentType: res.headers.get('content-type'),
        };
    } catch (err) {
        return { ok: false, status: 0, body: '', error: String(err) };
    }
}
"""


class BrowserAdapter(Adapter):
    name = "browser"

    def __init__(self, app: AppOptions) -> None:
        super().__init__(app)
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            raise FetchError(
                "Playwright is required for the browser adapter. "
                "Install it with: pip install playwright && playwright install chromium"
            ) from exc

    def fetch(self, source: SourceConfig) -> FetchResult:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import sync_playwright

        opts = source.browser
        captured: list[dict[str, str]] = []
        meta: dict[str, object] = {"adapter": self.name}

        def on_response(response) -> None:
            pattern = opts.capture_url_pattern
            if not pattern or pattern not in response.url:
                return
            try:
                body = response.text()
            except PlaywrightError:
                return
            if body.strip():
                captured.append({"url": response.url, "body": body})

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=opts.headless,
                args=["--disable-blink-features=AutomationControlled"],
            )
            try:
                context = browser.new_context(
                    user_agent=opts.user_agent or DEFAULT_BROWSER_UA,
                    locale=opts.locale,
                    viewport={"width": 1440, "height": 900},
                )
                page = context.new_page()
                page.on("response", on_response)

                try:
                    page.goto(source.url, wait_until=opts.wait_until, timeout=opts.timeout_ms)
                except PlaywrightTimeout:
                    logger.warning("[%s] goto(%s) timed out on '%s'; continuing with current DOM",
                                   source.id, source.url, opts.wait_until)

                for selector in opts.accept_cookies_selectors:
                    try:
                        page.locator(selector).first.click(timeout=3000)
                        break
                    except PlaywrightError:
                        continue

                clicked: list[str] = []
                for selector in opts.click_selectors:
                    try:
                        page.locator(selector).first.click(timeout=opts.timeout_ms)
                        clicked.append(selector)
                        page.wait_for_timeout(opts.wait_after_click_ms)
                    except PlaywrightError as exc:
                        logger.warning("[%s] click %r failed: %s", source.id, selector, str(exc)[:120])
                meta["clicked"] = clicked

                if opts.wait_for_selector:
                    try:
                        page.wait_for_selector(opts.wait_for_selector, timeout=opts.timeout_ms)
                    except PlaywrightTimeout:
                        logger.warning("[%s] selector %r never appeared", source.id, opts.wait_for_selector)

                if opts.wait_ms:
                    page.wait_for_timeout(opts.wait_ms)

                if opts.xhr_url:
                    result = page.evaluate(
                        _IN_PAGE_FETCH,
                        {"url": opts.xhr_url, "method": opts.xhr_method, "headers": opts.xhr_headers},
                    )
                    body = (result or {}).get("body", "")
                    if result and result.get("ok") and body.strip():
                        return FetchResult(
                            source_id=source.id,
                            url=opts.xhr_url,
                            status_code=result.get("status"),
                            content_type=result.get("contentType"),
                            text=body,
                            meta={**meta, "strategy": "in_page_xhr"},
                        )
                    logger.warning("[%s] in-page XHR returned no usable body (%s)",
                                   source.id, (result or {}).get("error") or result)

                if captured:
                    best = max(captured, key=lambda item: len(item["body"]))
                    return FetchResult(
                        source_id=source.id,
                        url=best["url"],
                        status_code=200,
                        content_type="application/json",
                        text=best["body"],
                        meta={**meta, "strategy": "captured_response", "captured": len(captured)},
                    )

                html = page.content()
                if not html.strip():
                    raise FetchError(f"Browser returned an empty document for {source.url}")
                return FetchResult(
                    source_id=source.id,
                    url=page.url,
                    status_code=200,
                    content_type="text/html",
                    text=html,
                    meta={**meta, "strategy": "rendered_html"},
                )
            finally:
                browser.close()

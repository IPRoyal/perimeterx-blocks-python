"""Render a page in Playwright when its content is built by JavaScript.

This is for one case only: the HTTP client got a normal page (not a block),
but the text you expect isn't in it, because the page fills itself in with
JavaScript. The browser loads the same URL through the same proxy and returns
the rendered HTML, which is classified again.

A HUMAN block page is never handed to the browser. If the browser itself gets
a block page, the result says so and nothing more happens. The browser runs
with Playwright's defaults: no changed user agent, no patches, no captcha
handling.

Needs: pip install playwright, then playwright install chromium.
"""

from __future__ import annotations

from typing import Optional
from urllib.parse import unquote, urlsplit

import px_diagnose as px
from px_client import Attempt, Result, SimpleResponse, redact


def playwright_proxy(proxy_url: Optional[str]) -> Optional[dict]:
    """Turn http://user:pass@host:port into Playwright's proxy settings."""
    if not proxy_url:
        return None
    parts = urlsplit(proxy_url)
    if not parts.hostname or not parts.port:
        raise ValueError(f"proxy URL needs a host and port: {redact(proxy_url)}")
    settings = {"server": f"{parts.scheme}://{parts.hostname}:{parts.port}"}
    if parts.username:
        settings["username"] = unquote(parts.username)
        settings["password"] = unquote(parts.password or "")
    return settings


def needs_javascript(html: str, expect_text: str) -> bool:
    """True when the text you expect isn't in the HTML the server sent."""
    return expect_text not in html


def render(url: str, *, proxy_url: Optional[str] = None, expect_text: Optional[str] = None,
           timeout_ms: int = 30_000, browser_name: str = "chromium") -> SimpleResponse:
    """Load url in a headless browser and return the status, headers and rendered HTML.

    With expect_text, waits until that text is on the page (or the timeout).
    """
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = getattr(p, browser_name).launch(headless=True)
        try:
            context = browser.new_context(proxy=playwright_proxy(proxy_url))
            page = context.new_page()
            response = page.goto(url, wait_until="load", timeout=timeout_ms)
            if expect_text:
                try:
                    page.get_by_text(expect_text).first.wait_for(timeout=timeout_ms)
                except PlaywrightTimeout:
                    pass  # classified below; the caller sees the text is missing
            status = response.status if response else 0
            headers = dict(response.headers) if response else {}
            return SimpleResponse(status, headers, page.content())
        finally:
            browser.close()


def fetch_or_render(client, url: str, expect_text: str, *, render_fn=render, log=print) -> Result:
    """Fetch with the HTTP client; render in a browser only if the page needs JavaScript.

    Returns the client's Result. When the browser was used, the result's
    response and diagnosis are the rendered page's, and an attempt is added
    with the action "rendered in a browser".
    """
    result = client.get(url)
    if not result.ok:
        return result  # blocks, rate limits and errors are handled (or reported) by the client
    if not needs_javascript(result.response.text, expect_text):
        return result
    proxy_url = client.pool.current()
    log(f"'{expect_text}' isn't in the server's HTML; rendering in a browser via {redact(proxy_url)}")
    rendered = render_fn(url, proxy_url=proxy_url, expect_text=expect_text)
    d = px.classify(rendered.status, rendered.headers, rendered.text)
    attempt = Attempt(client.pool.label, redact(proxy_url), d, action="rendered in a browser")
    result.attempts.append(attempt)
    result.response, result.diagnosis = rendered, d
    if d.kind == px.PX_BLOCK:
        result.stopped = f"stop: the browser got a HUMAN block page too; reference ID {d.uuid or 'n/a'}"
        log(result.stopped)
    elif expect_text not in rendered.text:
        result.stopped = f"rendered, but '{expect_text}' still isn't on the page"
        log(result.stopped)
    return result

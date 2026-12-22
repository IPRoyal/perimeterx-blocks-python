"""The browser step: only for normal pages that need JavaScript.

The first tests use a fake render function. The last ones start headless
Chromium through Playwright against a local page and the mock proxy; they're
skipped when Chromium can't start, unless REQUIRE_BROWSERS=1 (as in CI).
"""

import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

import px_diagnose as px
from px_browser import fetch_or_render, needs_javascript, playwright_proxy, render
from px_client import BlockAwareClient, ProxyListPool, RateLimiter, SimpleResponse
from conftest import FIXTURES, TARGET_URL, load_fixture


class Scripted:
    def __init__(self, *responses):
        self.responses = list(responses)

    def send(self, method, url, *, headers, proxy_url, timeout):
        return SimpleResponse(*self.responses.pop(0))


def client_with(*responses):
    return BlockAwareClient(
        ProxyListPool(["http://user:pw@proxy.example.com:8080"]),
        transport=Scripted(*responses),
        limiter=RateLimiter(0.0, sleep=lambda s: None),
        sleep=lambda s: None,
        rng=lambda: 0.0,
        max_blocks=1,
    )


def test_playwright_proxy_settings():
    assert playwright_proxy("http://us%40er:p%3Ass@gb.4g.iproyal.com:7001") == {
        "server": "http://gb.4g.iproyal.com:7001", "username": "us@er", "password": "p:ss"}
    assert playwright_proxy("http://proxy.example.com:8080") == {"server": "http://proxy.example.com:8080"}
    assert playwright_proxy(None) is None
    with pytest.raises(ValueError):
        playwright_proxy("http://user:pw@proxy.example.com")


def test_needs_javascript():
    _, _, shell = load_fixture("js_shell_200_minimal")
    _, _, page = load_fixture("ok_200_minimal")
    assert needs_javascript(shell, "Product list")
    assert not needs_javascript(page, "Product list")


def test_no_browser_when_the_text_is_there():
    calls = []
    result = fetch_or_render(client_with(load_fixture("ok_200_minimal")), "https://example.com/",
                             "Product list", render_fn=lambda *a, **k: calls.append(a), log=lambda m: None)
    assert result.ok and calls == []


def test_block_page_is_never_sent_to_the_browser():
    calls = []
    result = fetch_or_render(client_with(load_fixture("px_block_html_captured")), "https://example.com/",
                             "Product list", render_fn=lambda *a, **k: calls.append(a), log=lambda m: None)
    assert result.diagnosis.kind == px.PX_BLOCK
    assert calls == []
    assert result.stopped.startswith("stop: 1 HUMAN block")


def test_js_page_is_rendered_through_the_same_proxy():
    seen = {}

    def fake_render(url, *, proxy_url, expect_text):
        seen.update(url=url, proxy_url=proxy_url, expect_text=expect_text)
        return SimpleResponse(200, {}, "<div id='app'>Product list</div>")

    result = fetch_or_render(client_with(load_fixture("js_shell_200_minimal")), "https://example.com/",
                             "Product list", render_fn=fake_render, log=lambda m: None)
    assert result.ok and result.stopped == ""
    assert seen["proxy_url"] == "http://user:pw@proxy.example.com:8080"
    assert result.attempts[-1].action == "rendered in a browser"
    assert "Product list" in result.response.text


def test_block_in_the_browser_is_reported_and_stops():
    block = SimpleResponse(*load_fixture("px_block_html_captured"))
    result = fetch_or_render(client_with(load_fixture("js_shell_200_minimal")), "https://example.com/",
                             "Product list", render_fn=lambda url, **k: block, log=lambda m: None)
    assert result.diagnosis.kind == px.PX_BLOCK
    assert "the browser got a HUMAN block page too" in result.stopped


def test_rendered_page_still_missing_the_text():
    result = fetch_or_render(client_with(load_fixture("js_shell_200_minimal")), "https://example.com/",
                             "Product list", render_fn=lambda url, **k: SimpleResponse(200, {}, "<p>empty</p>"),
                             log=lambda m: None)
    assert "still isn't on the page" in result.stopped


# Real Chromium -------------------------------------------------------------------


def _chromium_or_skip():
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
    except Exception as exc:  # noqa: BLE001
        if os.environ.get("REQUIRE_BROWSERS") == "1":
            raise
        pytest.skip(f"Chromium can't start here: {exc}")


@pytest.fixture(scope="module")
def chromium():
    _chromium_or_skip()


@pytest.fixture
def local_site():
    class Handler(SimpleHTTPRequestHandler):
        extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".body": "text/html"}

        def log_message(self, *args):
            pass

    handler = partial(Handler, directory=FIXTURES)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_chromium_renders_a_javascript_page(chromium, local_site):
    page = render(f"{local_site}/js_shell_200_minimal.body", expect_text="Product list", timeout_ms=15_000)
    assert page.status == 200
    assert "Product list" in page.text


def test_chromium_through_the_mock_proxy_with_credentials(chromium, mock_proxy):
    mock_proxy.respond(*load_fixture("js_shell_200_minimal"))
    page = render(TARGET_URL, proxy_url=mock_proxy.url("user123", "pass321"),
                  expect_text="Product list", timeout_ms=15_000)
    assert "Product list" in page.text
    seen = [s for s in mock_proxy.seen if s["url"] == TARGET_URL]
    assert seen and seen[0]["username"] == "user123" and seen[0]["password"] == "pass321"


def test_chromium_block_page_is_classified(chromium, mock_proxy):
    mock_proxy.respond(*load_fixture("px_block_html_captured"))
    page = render(TARGET_URL, proxy_url=mock_proxy.url("user123", "pass321"), timeout_ms=15_000)
    d = px.classify(page.status, page.headers, page.text)
    assert page.status == 403
    assert d.kind == px.PX_BLOCK

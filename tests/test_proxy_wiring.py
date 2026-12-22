"""End to end through the local mock proxy, with Requests and HTTPX.

The mock proxy answers with the captured HUMAN responses, so these tests
check the whole path: proxy credentials, IPRoyal session options in the
password, cookies per session, the classifier and the retry steps. No network
needed.
"""

import json

import pytest

import px_diagnose as px
from proxy_config import proxy_url_from_env
from px_client import (
    BlockAwareClient,
    HttpxTransport,
    MobilePool,
    ProxyListPool,
    RateLimiter,
    RequestsTransport,
    ResidentialPool,
)
from conftest import TARGET_URL, load_fixture

TRANSPORTS = [RequestsTransport, HttpxTransport]
OK = (200, {"Content-Type": "text/html"}, "<p>Product list</p>")


def residential_via(mock_proxy, **kwargs):
    ids = iter(["sess0001", "sess0002", "sess0003", "sess0004"])
    return ResidentialPool(
        "user123", "pass321", host="127.0.0.1", port=mock_proxy.port,
        session_factory=lambda: next(ids), **kwargs,
    )


def client_for(transport_cls, pool, **kwargs):
    sleeps = []
    client = BlockAwareClient(
        pool,
        transport=transport_cls(),
        limiter=RateLimiter(0.0, sleep=lambda seconds: None),
        sleep=sleeps.append,
        rng=lambda: 0.0,
        **kwargs,
    )
    return client, sleeps


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_credentials_and_session_reach_the_proxy(mock_proxy, transport_cls):
    client, _ = client_for(transport_cls, residential_via(mock_proxy, country="us"))
    result = client.get(TARGET_URL)
    client.close()
    assert result.ok
    seen = mock_proxy.seen[0]
    assert seen["username"] == "user123"
    assert seen["password"] == "pass321_country-us_session-sess0001_lifetime-10m"
    assert seen["url"] == TARGET_URL
    assert seen["headers"]["User-Agent"].startswith("perimeterx-blocks-python/")
    echoed = json.loads(result.response.text)
    assert echoed["password"] == seen["password"]


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_block_then_new_session_through_the_proxy(mock_proxy, transport_cls):
    mock_proxy.respond(*load_fixture("px_block_html_captured"))
    mock_proxy.respond(*OK)
    client, sleeps = client_for(transport_cls, residential_via(mock_proxy))
    result = client.get(TARGET_URL)
    client.close()
    assert result.ok
    assert [a.diagnosis.kind for a in result.attempts] == [px.PX_BLOCK, px.OK]
    assert [s["password"].split("session-")[1][:8] for s in mock_proxy.seen] == ["sess0001", "sess0002"]
    assert sleeps == [20.0]


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_json_block_through_the_proxy_stops_after_two(mock_proxy, transport_cls):
    block = load_fixture("px_block_json_captured")
    mock_proxy.respond(*block)
    mock_proxy.respond(*block)
    client, _ = client_for(transport_cls, residential_via(mock_proxy))
    result = client.get(TARGET_URL, headers={"Accept": "application/json"})
    client.close()
    assert not result.ok
    assert result.report()["reference_id"] == "69c21806-fadb-11f1-b2cc-91235c657047"
    assert len(mock_proxy.seen) == 2


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_cookies_stay_on_their_ip(mock_proxy, transport_cls):
    # 1st: sets _pxhd on session 1. 2nd (same session): sends it back.
    # 3rd: a block, so 4th goes out on session 2 with no cookies.
    mock_proxy.respond(200, {"Content-Type": "text/html", "Set-Cookie": "_pxhd=abc123; Path=/"}, "<p>one</p>")
    mock_proxy.respond(*OK)
    mock_proxy.respond(*load_fixture("px_block_html_captured"))
    mock_proxy.respond(*OK)
    client, _ = client_for(transport_cls, residential_via(mock_proxy))
    first = client.get(TARGET_URL)
    assert first.diagnosis.human  # _pxhd seen
    client.get(TARGET_URL)
    client.get(TARGET_URL)
    client.close()
    cookies = [s["headers"].get("Cookie", "") for s in mock_proxy.seen]
    assert cookies[0] == ""
    assert "_pxhd=abc123" in cookies[1]
    assert "_pxhd=abc123" in cookies[2]
    assert cookies[3] == ""
    assert "session-sess0002" in mock_proxy.seen[3]["password"]


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_mobile_ports_through_the_proxy(mock_proxy, transport_cls):
    urls = [mock_proxy.url("mobile-a", "pw-a"), mock_proxy.url("mobile-b", "pw-b")]
    rotated = []

    class Rotator:
        def rotate(self, index):
            rotated.append(index)
            return 200

    mock_proxy.respond(*load_fixture("px_block_html_captured"))
    mock_proxy.respond(*OK)
    client, _ = client_for(transport_cls, MobilePool(urls, rotator=Rotator()))
    assert client.get(TARGET_URL).ok
    client.close()
    assert [s["username"] for s in mock_proxy.seen] == ["mobile-a", "mobile-b"]
    assert rotated == [0]


@pytest.mark.parametrize("transport_cls", TRANSPORTS)
def test_proxy_url_override(mock_proxy, transport_cls):
    url = proxy_url_from_env({"PROXY_URL": mock_proxy.url("any", "proxy"), "IPROYAL_USERNAME": "ignored"})
    client, _ = client_for(transport_cls, ProxyListPool([url]))
    assert client.get(TARGET_URL).ok
    client.close()
    assert mock_proxy.seen[0]["username"] == "any"


def test_missing_credentials_get_a_407(mock_proxy):
    import requests

    proxy = f"http://127.0.0.1:{mock_proxy.port}"
    r = requests.get(TARGET_URL, proxies={"http": proxy}, timeout=10)
    assert r.status_code == 407

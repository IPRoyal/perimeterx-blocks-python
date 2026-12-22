"""The fix applied for each case, with a scripted transport and injected sleep."""

import pytest

import px_diagnose as px
from px_client import BlockAwareClient, MobilePool, RateLimiter, ResidentialPool, SimpleResponse
from conftest import load_fixture

OK = (200, {"Content-Type": "text/html"}, "<p>Product list</p>")


class ScriptedTransport:
    """Returns the queued responses in order and records each request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.forgotten = []

    def send(self, method, url, *, headers, proxy_url, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "proxy": proxy_url})
        status, headers_out, body = self.responses.pop(0)
        return SimpleResponse(status, dict(headers_out), body)

    def forget(self, proxy_url):
        self.forgotten.append(proxy_url)


def residential():
    ids = iter(["sess0001", "sess0002", "sess0003", "sess0004", "sess0005", "sess0006"])
    return ResidentialPool("user", "pass", session_factory=lambda: next(ids))


def make_client(transport, **kwargs):
    sleeps = []  # backoff waits only; the rate limiter's short gaps go elsewhere
    logs = []
    client = BlockAwareClient(
        kwargs.pop("pool", None) or residential(),
        transport=transport,
        limiter=RateLimiter(0.0, sleep=lambda seconds: None),
        sleep=sleeps.append,
        rng=kwargs.pop("rng", lambda: 0.0),
        log=logs.append,
        **kwargs,
    )
    return client, sleeps, logs


def session_of(call):
    proxy = call["proxy"]
    return proxy.split("session-")[1][:8] if "session-" in proxy else proxy


# HUMAN block ----------------------------------------------------------------


def test_block_then_new_ip_then_ok():
    t = ScriptedTransport(load_fixture("px_block_html_captured"), OK)
    client, sleeps, _ = make_client(t)
    result = client.get("https://example.com/")
    assert result.ok
    assert sleeps == [20.0]
    assert [session_of(c) for c in t.calls] == ["sess0001", "sess0002"]
    assert t.forgotten == [t.calls[0]["proxy"]]  # cookies of the old IP dropped
    assert "new IP, fresh cookies" in result.attempts[0].action
    assert client.limiter.interval == 1.0  # the gap between requests widened


def test_two_blocks_in_a_row_stop_and_report():
    t = ScriptedTransport(load_fixture("px_block_json_captured"), load_fixture("px_block_html_captured"), OK)
    client, sleeps, logs = make_client(t)
    result = client.get("https://example.com/")
    assert not result.ok
    assert len(t.calls) == 2
    assert t.responses == [OK]  # never asked a third time
    assert result.diagnosis.kind == px.PX_BLOCK
    assert "reference ID 64b53835-fadb-11f1-a0c0-f3b859f8b746" in result.stopped
    report = result.report()
    assert report["blocks"] == 2
    assert report["reference_id"] == "64b53835-fadb-11f1-a0c0-f3b859f8b746"
    assert report["app_id"] == "PXHYx10rg3"
    assert report["action"] == "captcha"
    assert report["ok"] is False
    assert logs[-1] == result.stopped


def test_max_blocks_one_stops_at_once():
    t = ScriptedTransport(load_fixture("px_block_html_captured"), OK)
    client, sleeps, _ = make_client(t, max_blocks=1)
    result = client.get("https://example.com/")
    assert not result.ok
    assert sleeps == []
    assert len(t.calls) == 1


def test_max_blocks_three_backs_off_twice_with_doubling():
    b = load_fixture("px_block_html_action_b_minimal")
    t = ScriptedTransport(b, b, b)
    client, sleeps, _ = make_client(t, max_blocks=3)
    result = client.get("https://example.com/")
    assert sleeps == [20.0, 40.0]
    assert [session_of(c) for c in t.calls] == ["sess0001", "sess0002", "sess0003"]
    assert result.diagnosis.action == "block"


def test_block_wait_has_jitter():
    t = ScriptedTransport(load_fixture("px_block_html_captured"), OK)
    client, sleeps, _ = make_client(t, rng=lambda: 1.0)
    client.get("https://example.com/")
    assert sleeps == [30.0]  # 20 s plus the full 50% jitter


def test_mobile_block_on_one_port_without_rotation_says_so():
    t = ScriptedTransport(load_fixture("px_block_html_captured"), OK)
    client, _, logs = make_client(t, pool=MobilePool(["http://m:1@gb.4g.iproyal.com:7001"]))
    client.get("https://example.com/")
    assert any("one endpoint and no rotation set" in line for line in logs)


def test_mobile_block_moves_to_the_next_port():
    t = ScriptedTransport(load_fixture("px_block_html_captured"), OK)
    pool = MobilePool(["http://m:1@gb.4g.iproyal.com:7001", "http://m:1@gb.4g.iproyal.com:7002"])
    client, _, _ = make_client(t, pool=pool)
    assert client.get("https://example.com/").ok
    assert [c["proxy"][-4:] for c in t.calls] == ["7001", "7002"]


# Rate limits ----------------------------------------------------------------


def test_429_waits_retry_after_then_new_ip():
    t = ScriptedTransport(load_fixture("rate_limit_429_plain_minimal"), OK)
    client, sleeps, _ = make_client(t)
    result = client.get("https://example.com/")
    assert result.ok
    assert sleeps == [12.0]
    assert [session_of(c) for c in t.calls] == ["sess0001", "sess0002"]


def test_human_429_uses_the_rate_limit_base_and_doubles():
    r = load_fixture("px_ratelimit_429_minimal")
    t = ScriptedTransport(r, r, OK)
    client, sleeps, _ = make_client(t)
    assert client.get("https://example.com/").ok
    assert sleeps == [30.0, 60.0]


def test_rate_limits_dont_count_as_blocks():
    r = load_fixture("rate_limit_429_plain_minimal")
    t = ScriptedTransport(r, r, r, OK)
    client, _, _ = make_client(t, max_blocks=1)
    assert client.get("https://example.com/").ok


# Plain 403, 5xx, others ---------------------------------------------------------


def test_plain_403_new_ip_then_stop():
    f = load_fixture("forbidden_403_plain_minimal")
    t = ScriptedTransport(f, f, OK)
    client, sleeps, _ = make_client(t)
    result = client.get("https://example.com/")
    assert not result.ok
    assert [session_of(c) for c in t.calls] == ["sess0001", "sess0002"]
    assert result.stopped == "stop: 403 on two IPs; check the URL, method and headers"
    assert sleeps == []


def test_plain_403_then_ok_on_a_new_ip():
    f = load_fixture("forbidden_403_plain_minimal")
    t = ScriptedTransport(f, OK)
    client, _, _ = make_client(t)
    assert client.get("https://example.com/").ok


def test_default_headers_are_sent_and_yours_win():
    t = ScriptedTransport(OK)
    client, _, _ = make_client(t)
    client.get("https://example.com/", headers={"accept": "application/json", "X-Extra": "1"})
    sent = t.calls[0]["headers"]
    assert sent["User-Agent"].startswith("perimeterx-blocks-python/")
    assert sent["accept"] == "application/json"
    assert "Accept" not in sent
    assert sent["X-Extra"] == "1"
    assert sent["Accept-Language"] == "en-US,en;q=0.9"


def test_503_retries_on_the_same_ip():
    s = load_fixture("server_error_503_minimal")
    t = ScriptedTransport(s, s, OK)
    client, sleeps, _ = make_client(t)
    assert client.get("https://example.com/").ok
    assert sleeps == [5.0, 10.0]
    assert {session_of(c) for c in t.calls} == {"sess0001"}


def test_404_stops_at_once():
    t = ScriptedTransport((404, {}, "not found"), OK)
    client, _, _ = make_client(t)
    result = client.get("https://example.com/")
    assert result.diagnosis.kind == px.OTHER_ERROR
    assert len(t.calls) == 1
    assert result.stopped.startswith("stop: ")


def test_max_attempts_is_respected():
    s = load_fixture("server_error_503_minimal")
    t = ScriptedTransport(s, s, s)
    client, sleeps, _ = make_client(t, max_attempts=3)
    result = client.get("https://example.com/")
    assert len(t.calls) == 3
    assert result.stopped == "stop: 3 attempts used"
    assert len(sleeps) == 2


def test_ok_first_time():
    t = ScriptedTransport(OK)
    client, sleeps, _ = make_client(t)
    result = client.get("https://example.com/")
    assert result.ok and sleeps == [] and result.stopped == ""
    assert result.report()["attempts"] == 1


def test_attempts_show_redacted_proxies():
    t = ScriptedTransport(load_fixture("px_block_html_captured"), OK)
    client, _, _ = make_client(t)
    result = client.get("https://example.com/")
    assert all(":***@" in a.proxy for a in result.attempts)
    assert all("pass" not in a.proxy for a in result.attempts)


def test_max_blocks_must_be_positive():
    with pytest.raises(ValueError):
        BlockAwareClient(residential(), max_blocks=0)

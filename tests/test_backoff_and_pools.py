"""Backoff with jitter, the rate limiter, IP pools, mobile rotation and config."""

import pytest

from proxy_config import ProxyConfigError, mobile_rotation_from_env
from px_client import (
    ROTATE_API,
    ApiRotator,
    LinkRotator,
    MobilePool,
    ProxyListPool,
    RateLimiter,
    ResidentialPool,
    backoff_delay,
    pool_from_env,
    redact,
)

M1 = "http://u1:p1@gb.4g.iproyal.com:7001"
M2 = "http://u2:p2@gb.4g.iproyal.com:7002"


# Backoff ------------------------------------------------------------------


def test_backoff_doubles_from_base_without_jitter():
    zero = lambda: 0.0  # noqa: E731
    assert [backoff_delay(h, None, base=20, rng=zero) for h in range(4)] == [20, 40, 80, 160]


def test_backoff_jitter_adds_up_to_half():
    assert backoff_delay(0, None, base=20, jitter=0.5, rng=lambda: 1.0) == 30
    assert backoff_delay(0, None, base=20, jitter=0.5, rng=lambda: 0.5) == 25


def test_backoff_starts_at_retry_after_and_respects_cap():
    zero = lambda: 0.0  # noqa: E731
    assert backoff_delay(0, 12, base=30, rng=zero) == 12
    assert backoff_delay(1, 12, base=30, rng=zero) == 24
    assert backoff_delay(10, None, base=30, cap=600, rng=zero) == 600
    assert backoff_delay(0, 900, base=30, cap=600, rng=zero) == 900  # Retry-After wins


def test_backoff_is_random_by_default():
    values = {backoff_delay(0, None, base=20) for _ in range(20)}
    assert all(20 <= v <= 30 for v in values)
    assert len(values) > 1


# Rate limiter -------------------------------------------------------------


def test_rate_limiter_waits_for_the_gap():
    now = [100.0]
    slept = []
    limiter = RateLimiter(2.0, clock=lambda: now[0], sleep=slept.append)
    assert limiter.wait() == 0.0
    now[0] += 0.5
    assert limiter.wait() == 1.5
    assert slept == [1.5]


def test_rate_limiter_slow_down_doubles_and_caps():
    limiter = RateLimiter(0.0, max_interval=5.0, sleep=lambda s: None)
    assert limiter.slow_down() == 1.0
    assert limiter.slow_down() == 2.0
    assert limiter.slow_down() == 4.0
    assert limiter.slow_down() == 5.0


# Pools --------------------------------------------------------------------


def test_residential_new_session_on_next():
    ids = iter(["aaaa1111", "bbbb2222"])
    pool = ResidentialPool("user", "pass", country="us", session_factory=lambda: next(ids))
    assert "pass_country-us_session-aaaa1111_lifetime-10m" in pool.current()
    assert "session-bbbb2222" in pool.next()
    assert pool.changes_ip_on_next


def test_residential_rotating_has_no_session():
    pool = ResidentialPool("user", "pass", sticky=False)
    assert "session-" not in pool.current()
    assert pool.next() == pool.current()


def test_list_pool_cycles():
    pool = ProxyListPool(["http://a:1@h:1", "http://b:2@h:2"])
    assert pool.next() == "http://b:2@h:2"
    assert pool.next() == "http://a:1@h:1"
    with pytest.raises(ProxyConfigError):
        ProxyListPool([])


def test_single_proxy_cannot_change_ip_by_itself():
    assert not ProxyListPool(["http://a:1@h:1"]).changes_ip_on_next
    assert not MobilePool([M1]).changes_ip_on_next


class RecordingRotator:
    def __init__(self, status=200):
        self.calls = []
        self.status = status

    def rotate(self, index):
        self.calls.append(index)
        return self.status


def test_mobile_several_ports_switch_now_and_rotate_the_one_left():
    rotator = RecordingRotator()
    slept = []
    pool = MobilePool([M1, M2], rotator=rotator, sleep=slept.append)
    assert pool.next() == M2
    assert rotator.calls == [0]  # new IP requested for port 1 while port 2 is used
    assert pool.next() == M1
    assert rotator.calls == [0, 1]
    assert slept == []  # no waiting: the next port is already there


def test_rotating_mobile_proxy_counts_as_a_new_ip_each_time():
    pool = pool_from_env({"IPROYAL_MOBILE_URLS": M1, "IPROYAL_MOBILE_ROTATING": "true"})
    assert pool.per_request_ip and pool.changes_ip_on_next
    assert pool.next() == M1


def test_mobile_several_ports_without_rotator():
    pool = MobilePool([M1, M2])
    assert pool.changes_ip_on_next
    assert pool.next() == M2


def test_mobile_single_port_rotates_and_waits():
    rotator = RecordingRotator()
    slept, logs = [], []
    pool = MobilePool([M1], rotator=rotator, rotate_wait=15, sleep=slept.append, log=logs.append)
    assert pool.changes_ip_on_next
    assert pool.next() == M1
    assert rotator.calls == [0]
    assert slept == [15]
    assert "port 1 (HTTP 200)" in logs[0]


def test_mobile_single_port_checks_ip_until_it_changes():
    ips = iter(["198.51.100.1", "198.51.100.1", "198.51.100.1", "198.51.100.2"])
    slept, logs = [], []
    pool = MobilePool([M1], rotator=RecordingRotator(), rotate_wait=10, rotate_timeout=60,
                      ip_check=lambda url: next(ips), sleep=slept.append, log=logs.append)
    pool.next()
    assert slept == [10, 10, 10]
    assert "new IP after 30s" in logs[-1]


def test_mobile_single_port_gives_up_after_timeout():
    slept, logs = [], []
    pool = MobilePool([M1], rotator=RecordingRotator(), rotate_wait=10, rotate_timeout=30,
                      ip_check=lambda url: "198.51.100.1", sleep=slept.append, log=logs.append)
    assert pool.rotate_and_wait() is False
    assert slept == [10, 10, 10]
    assert "IP unchanged after 30s" in logs[-1]


def test_mobile_port_without_key_is_logged():
    logs = []
    pool = MobilePool([M1, M2], rotator=ApiRotator("token", ["key1"], http_post=lambda u, h: 200),
                      log=logs.append)
    pool.next()  # rotates port 1: has a key
    pool.next()  # rotates port 2: no key
    assert "port 1 (HTTP 200)" in logs[0]
    assert "no rotation key or link for port 2" in logs[1]


# Rotators -----------------------------------------------------------------


def test_api_rotator_follows_the_documented_call():
    calls = []
    rotator = ApiRotator("tok123", ["key-a", "key-b"], http_post=lambda url, headers: calls.append((url, headers)) or 200)
    assert rotator.rotate(1) == 200
    url, headers = calls[0]
    assert url == "https://apid.iproyal.com/v1/reseller/orders/4g/rotate-ip/key-b"
    assert url == ROTATE_API.format(key="key-b")
    assert headers == {"X-Access-Token": "tok123", "Content-Type": "application/json"}
    assert rotator.rotate(5) is None


def test_api_rotator_needs_token_and_keys():
    with pytest.raises(ProxyConfigError):
        ApiRotator("", ["k"])
    with pytest.raises(ProxyConfigError):
        ApiRotator("t", [])


def test_link_rotator_opens_the_link():
    calls = []
    rotator = LinkRotator(["https://example.test/rotate/abc"], http_get=lambda url, h: calls.append(url) or 200)
    assert rotator.rotate(0) == 200
    assert calls == ["https://example.test/rotate/abc"]
    assert rotator.rotate(1) is None
    with pytest.raises(ProxyConfigError):
        LinkRotator([])


# Config -------------------------------------------------------------------


def test_rotation_settings_from_env():
    env = {"IPROYAL_API_TOKEN": " tok ", "IPROYAL_MOBILE_ROTATE_KEYS": "a, b,", "IPROYAL_MOBILE_ROTATE_LINKS": ""}
    assert mobile_rotation_from_env(env) == {"api_token": "tok", "keys": ["a", "b"], "links": []}


def test_pool_from_env_prefers_proxy_url():
    pool = pool_from_env({"PROXY_URL": "http://x:y@proxy.example.com:8080", "IPROYAL_MOBILE_URLS": M1})
    assert pool.label == "PROXY_URL"
    assert pool.current() == "http://x:y@proxy.example.com:8080"


def test_pool_from_env_mobile_by_default_with_api_rotator():
    env = {"IPROYAL_MOBILE_URLS": f"{M1},{M2}", "IPROYAL_USERNAME": "u", "IPROYAL_PASSWORD": "p",
           "IPROYAL_API_TOKEN": "tok", "IPROYAL_MOBILE_ROTATE_KEYS": "k1,k2"}
    pool = pool_from_env(env)
    assert isinstance(pool, MobilePool)
    assert isinstance(pool.rotator, ApiRotator)


def test_pool_from_env_mobile_with_link_rotator():
    env = {"IPROYAL_MOBILE_URLS": M1, "IPROYAL_MOBILE_ROTATE_LINKS": "https://example.test/rotate/abc"}
    assert isinstance(pool_from_env(env).rotator, LinkRotator)


def test_pool_from_env_mobile_without_rotation():
    assert pool_from_env({"IPROYAL_MOBILE_URLS": M1}).rotator is None


def test_pool_from_env_residential_when_chosen_or_alone():
    both = {"IPROYAL_MOBILE_URLS": M1, "IPROYAL_USERNAME": "u", "IPROYAL_PASSWORD": "p",
            "IPROYAL_PROXY_TYPE": "residential"}
    assert isinstance(pool_from_env(both), ResidentialPool)
    assert isinstance(pool_from_env({"IPROYAL_USERNAME": "u", "IPROYAL_PASSWORD": "p"}), ResidentialPool)


def test_pool_from_env_errors():
    with pytest.raises(ProxyConfigError):
        pool_from_env({})
    with pytest.raises(ProxyConfigError):
        pool_from_env({"IPROYAL_PROXY_TYPE": "isp", "IPROYAL_MOBILE_URLS": M1})
    with pytest.raises(ProxyConfigError):
        pool_from_env({"IPROYAL_PROXY_TYPE": "mobile"})
    with pytest.raises(ProxyConfigError):
        pool_from_env({"IPROYAL_MOBILE_URLS": "gb.4g.iproyal.com:7001"})


def test_redact():
    assert redact(M1) == "http://u1:***@gb.4g.iproyal.com:7001"
    assert redact("http://proxy.example.com:8080") == "http://proxy.example.com:8080"

"""An HTTP client wrapper that reads each response and applies a plain fix.

- HUMAN (PerimeterX) block page or block JSON: back off with jitter, widen the
  gap between requests, and retry once more from a new IP with a fresh cookie
  jar. After max_blocks blocks on one request, stop and report the reference ID.
  The client never solves the captcha or challenge on the page.
- 429: wait for Retry-After (or back off with jitter), slow down, new IP.
- A 403 with no HUMAN marker: one new IP, then stop.
- 5xx: back off and retry on the same IP.

Cookies are kept per proxy URL, so they stay with the IP they were set on.
A new IP starts with an empty cookie jar.

Requests and HTTPX are supported through small transport classes. Sleeping,
the clock and the random jitter are injectable, so the retry logic can be
tested without waiting.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Mapping, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit

import px_diagnose as px
from proxy_config import (
    DEFAULT_HOST,
    ProxyConfigError,
    build_proxy_url,
    mobile_proxy_urls_from_env,
    mobile_rotation_from_env,
    new_session_id,
)

DEFAULT_HEADERS = {
    # Name your own tool and a contact here. Don't claim to be a browser.
    "User-Agent": "perimeterx-blocks-python/1.0 (+https://github.com/IPRoyal/perimeterx-blocks-python)",
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

ROTATE_API = "https://apid.iproyal.com/v1/reseller/orders/4g/rotate-ip/{key}"


# --------------------------------------------------------------------------
# Responses and transports
# --------------------------------------------------------------------------


@dataclass
class SimpleResponse:
    status: int
    headers: Dict[str, str]
    text: str


class RequestsTransport:
    """Sends requests with Requests. One Session (cookie jar) per proxy URL."""

    def __init__(self) -> None:
        import requests

        self._requests = requests
        self._sessions: Dict[str, "requests.Session"] = {}

    def send(self, method, url, *, headers, proxy_url, timeout) -> SimpleResponse:
        session = self._sessions.get(proxy_url)
        if session is None:
            session = self._sessions[proxy_url] = self._requests.Session()
        proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
        r = session.request(method, url, headers=headers, proxies=proxies, timeout=timeout)
        return SimpleResponse(r.status_code, dict(r.headers), r.text)

    def cookies(self, proxy_url) -> Dict[str, str]:
        session = self._sessions.get(proxy_url)
        return session.cookies.get_dict() if session else {}

    def forget(self, proxy_url) -> None:
        """Drop the cookie jar for this proxy URL (its IP has changed)."""
        session = self._sessions.pop(proxy_url, None)
        if session:
            session.close()

    def close(self) -> None:
        for session in self._sessions.values():
            session.close()
        self._sessions.clear()


class HttpxTransport:
    """Sends requests with HTTPX. One Client (cookie jar) per proxy URL."""

    def __init__(self) -> None:
        import httpx

        self._httpx = httpx
        self._clients: Dict[str, "httpx.Client"] = {}

    def send(self, method, url, *, headers, proxy_url, timeout) -> SimpleResponse:
        client = self._clients.get(proxy_url)
        if client is None:
            # HTTPX 0.28 takes a single proxy= URL (proxies= was removed).
            client = self._clients[proxy_url] = self._httpx.Client(
                proxy=proxy_url or None, timeout=timeout, follow_redirects=True
            )
        r = client.request(method, url, headers=headers)
        return SimpleResponse(r.status_code, dict(r.headers), r.text)

    def cookies(self, proxy_url) -> Dict[str, str]:
        client = self._clients.get(proxy_url)
        return dict(client.cookies) if client else {}

    def forget(self, proxy_url) -> None:
        client = self._clients.pop(proxy_url, None)
        if client:
            client.close()

    def close(self) -> None:
        for client in self._clients.values():
            client.close()
        self._clients.clear()


# --------------------------------------------------------------------------
# Mobile IP rotation (IPRoyal)
# --------------------------------------------------------------------------


def _default_post(url, headers):
    import requests

    return requests.post(url, headers=headers, timeout=30).status_code


def _default_get(url, headers):
    import requests

    return requests.get(url, headers=headers, timeout=30).status_code


class ApiRotator:
    """Asks IPRoyal's API for a new IP on a dedicated mobile proxy.

    POST https://apid.iproyal.com/v1/reseller/orders/4g/rotate-ip/{key} with the
    X-Access-Token header (dashboard → Settings → API). One key per proxy, in
    the same order as the proxy URLs.
    https://docs.iproyal.com/proxies/mobile/api/proxies
    """

    def __init__(self, api_token: str, keys: Sequence[str], *, http_post=_default_post) -> None:
        if not api_token or not keys:
            raise ProxyConfigError("the rotation API needs IPROYAL_API_TOKEN and IPROYAL_MOBILE_ROTATE_KEYS")
        self._token = api_token
        self._keys = list(keys)
        self._post = http_post

    def rotate(self, index: int) -> Optional[int]:
        if index >= len(self._keys):
            return None
        url = ROTATE_API.format(key=self._keys[index])
        return self._post(url, {"X-Access-Token": self._token, "Content-Type": "application/json"})


class LinkRotator:
    """Opens the rotation link from the dashboard (order → Details → Proxy Access).

    IPRoyal's docs show the link but not how to call it; this sends a plain GET,
    as a browser does when you open it. Check it once by hand before relying
    on it, or use ApiRotator, which follows the documented API.
    https://docs.iproyal.com/proxies/mobile/dashboard/order-configuration
    """

    def __init__(self, links: Sequence[str], *, http_get=_default_get) -> None:
        if not links:
            raise ProxyConfigError("set IPROYAL_MOBILE_ROTATE_LINKS")
        self._links = list(links)
        self._get = http_get

    def rotate(self, index: int) -> Optional[int]:
        if index >= len(self._links):
            return None
        return self._get(self._links[index], {})


# --------------------------------------------------------------------------
# IP pools
# --------------------------------------------------------------------------


class ProxyListPool:
    """A fixed list of proxy URLs. next() moves to the next one in the list."""

    label = "list"

    def __init__(self, urls: Sequence[str], *, label: Optional[str] = None) -> None:
        if not urls:
            raise ProxyConfigError("the proxy list is empty")
        self._urls = list(urls)
        self._index = 0
        if label:
            self.label = label

    @property
    def changes_ip_on_next(self) -> bool:
        return len(self._urls) > 1

    def current(self) -> str:
        return self._urls[self._index]

    def next(self) -> str:
        self._index = (self._index + 1) % len(self._urls)
        return self.current()


class MobilePool(ProxyListPool):
    """IPRoyal mobile proxies: one host and port per order, from the dashboard.

    A dedicated mobile proxy keeps its IP until it's rotated: the Rotate IP
    button, the rotation link, the API, or the automatic interval set for the
    order. Rotating mobile proxies get a new IP on each request: set
    per_request_ip=True (IPROYAL_MOBILE_ROTATING=true) for those.

    next() with several ports moves to the next port at once and, if a rotator
    is set, asks for a new IP on the port it just left (IPRoyal's advice, since
    a new IP can take time to arrive). With one port and a rotator, it asks for
    a new IP and waits rotate_wait seconds; with ip_check set, it then checks
    the exit IP until it changes or rotate_timeout passes.
    """

    label = "mobile"

    def __init__(
        self,
        urls: Sequence[str],
        *,
        rotator=None,
        rotate_wait: float = 15.0,
        rotate_timeout: float = 120.0,
        ip_check: Optional[Callable[[str], str]] = None,
        per_request_ip: bool = False,
        sleep: Callable[[float], None] = time.sleep,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(urls)
        self.rotator = rotator
        self.per_request_ip = per_request_ip  # rotating mobile proxies: a new IP on each request
        self.rotate_wait = rotate_wait
        self.rotate_timeout = rotate_timeout
        self._ip_check = ip_check
        self._sleep = sleep
        self._log = log or (lambda message: None)

    @property
    def changes_ip_on_next(self) -> bool:
        return len(self._urls) > 1 or self.rotator is not None or self.per_request_ip

    @classmethod
    def from_env(cls, env: Mapping[str, str], **kwargs) -> "MobilePool":
        urls = mobile_proxy_urls_from_env(env)
        if not urls:
            raise ProxyConfigError("set IPROYAL_MOBILE_URLS for mobile proxies")
        rotation = mobile_rotation_from_env(env)
        if env.get("IPROYAL_MOBILE_ROTATING", "").strip().lower() in ("1", "true", "yes"):
            kwargs.setdefault("per_request_ip", True)
        if "rotator" not in kwargs:
            if rotation["api_token"] and rotation["keys"]:
                kwargs["rotator"] = ApiRotator(rotation["api_token"], rotation["keys"])
            elif rotation["links"]:
                kwargs["rotator"] = LinkRotator(rotation["links"])
        return cls(urls, **kwargs)

    def _request_rotation(self, index: int) -> None:
        status = self.rotator.rotate(index)
        if status is None:
            self._log(f"mobile: no rotation key or link for port {index + 1}")
        else:
            self._log(f"mobile: asked for a new IP on port {index + 1} (HTTP {status})")

    def rotate_and_wait(self) -> bool:
        """Ask for a new IP on the current port and wait for it.

        Returns False if ip_check is set and the IP didn't change within
        rotate_timeout.
        """
        url = self.current()
        before = self._ip_check(url) if self._ip_check else None
        self._request_rotation(self._index)
        waited = 0.0
        while True:
            self._sleep(self.rotate_wait)
            waited += self.rotate_wait
            if self._ip_check is None:
                return True
            after = self._ip_check(url)
            if after and after != before:
                self._log(f"mobile: new IP after {waited:g}s")
                return True
            if waited >= self.rotate_timeout:
                self._log(f"mobile: IP unchanged after {waited:g}s; carriers can take longer")
                return False

    def next(self) -> str:
        left = self._index
        if len(self._urls) > 1:
            super().next()
            if self.rotator is not None:
                self._request_rotation(left)
        elif self.rotator is not None:
            self.rotate_and_wait()
        return self.current()


class ResidentialPool:
    """IPRoyal residential proxies through geo.iproyal.com.

    sticky=True (default): one IP per 8-character session ID, so cookies stay
    on one IP. next() starts a new session, which gives a new IP.
    sticky=False: no session, so IPRoyal assigns a new IP to each request.
    """

    label = "residential"
    changes_ip_on_next = True

    def __init__(
        self,
        username: str,
        password: str,
        *,
        sticky: bool = True,
        lifetime: str = "10m",
        session_factory: Callable[[], str] = new_session_id,
        **options,
    ) -> None:
        self._username = username
        self._password = password
        self._sticky = sticky
        self._lifetime = lifetime
        self._session_factory = session_factory
        self._options = options  # host, port, scheme, country, state, city
        self._session = session_factory() if sticky else None
        self.current()  # validate the settings now

    @classmethod
    def from_env(cls, env: Mapping[str, str], **kwargs) -> "ResidentialPool":
        def get(key):
            value = env.get(key, "").strip()
            return value or None

        username, password = get("IPROYAL_USERNAME"), get("IPROYAL_PASSWORD")
        if not username or not password:
            raise ProxyConfigError("set IPROYAL_USERNAME and IPROYAL_PASSWORD for residential proxies")
        port = get("IPROYAL_PORT")
        options = {
            "host": get("IPROYAL_HOST") or DEFAULT_HOST,
            "port": int(port) if port else None,
            "scheme": get("IPROYAL_SCHEME") or "http",
            "country": get("IPROYAL_COUNTRY"),
            "state": get("IPROYAL_STATE"),
            "city": get("IPROYAL_CITY"),
        }
        if get("IPROYAL_LIFETIME"):
            options["lifetime"] = get("IPROYAL_LIFETIME")
        options.update(kwargs)
        return cls(username, password, **options)

    @property
    def session(self) -> Optional[str]:
        return self._session

    def current(self) -> str:
        return build_proxy_url(
            self._username,
            self._password,
            session=self._session,
            lifetime=self._lifetime if self._session else None,
            **self._options,
        )

    def next(self) -> str:
        if self._sticky:
            self._session = self._session_factory()
        return self.current()


def pool_from_env(env: Mapping[str, str], **mobile_kwargs):
    """Return the IP pool the environment describes.

    PROXY_URL wins. Otherwise IPROYAL_PROXY_TYPE picks mobile or residential;
    left empty, mobile is used when IPROYAL_MOBILE_URLS is set, residential
    when only IPROYAL_USERNAME and IPROYAL_PASSWORD are.
    """
    proxy_url = env.get("PROXY_URL", "").strip()
    if proxy_url:
        return ProxyListPool([proxy_url], label="PROXY_URL")
    kind = env.get("IPROYAL_PROXY_TYPE", "").strip().lower()
    if kind not in ("", "mobile", "residential"):
        raise ProxyConfigError("IPROYAL_PROXY_TYPE must be mobile or residential")
    if not kind:
        if env.get("IPROYAL_MOBILE_URLS", "").strip():
            kind = "mobile"
        elif env.get("IPROYAL_USERNAME", "").strip():
            kind = "residential"
        else:
            raise ProxyConfigError(
                "No proxy configured. Copy .env.example to .env and set IPROYAL_MOBILE_URLS "
                "(or the residential settings), or set PROXY_URL to use another proxy."
            )
    if kind == "mobile":
        return MobilePool.from_env(env, **mobile_kwargs)
    return ResidentialPool.from_env(env)


def redact(proxy_url: str) -> str:
    """Hide the password in a proxy URL for logs."""
    parts = urlsplit(proxy_url)
    if parts.password is None:
        return proxy_url
    netloc = f"{parts.username}:***@{parts.hostname}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


# --------------------------------------------------------------------------
# Rate limiting and backoff
# --------------------------------------------------------------------------


class RateLimiter:
    """Keeps a minimum gap between requests. slow_down() widens the gap."""

    def __init__(self, min_interval: float = 1.0, *, max_interval: float = 60.0,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.interval = min_interval
        self.max_interval = max_interval
        self._clock = clock
        self._sleep = sleep
        self._last: Optional[float] = None

    def wait(self) -> float:
        waited = 0.0
        if self._last is not None:
            waited = self.interval - (self._clock() - self._last)
            if waited > 0:
                self._sleep(waited)
            else:
                waited = 0.0
        self._last = self._clock()
        return waited

    def slow_down(self, factor: float = 2.0) -> float:
        self.interval = min(self.max_interval, max(self.interval * factor, 1.0))
        return self.interval


def backoff_delay(hits: int, retry_after: Optional[float], *, base: float, cap: float = 600.0,
                  jitter: float = 0.5, rng: Callable[[], float] = random.random) -> float:
    """Seconds to wait after the (hits + 1)-th failure in a row.

    Starts at Retry-After (or base when there is none), doubles each time up to
    cap, then adds a random 0 to jitter share on top, so several clients don't
    retry at the same moment. A Retry-After above cap still wins.
    """
    first = retry_after if retry_after is not None else base
    delay = min(cap, first * (2 ** hits))
    delay += delay * jitter * rng()
    return round(max(delay, retry_after or 0.0), 3)


# --------------------------------------------------------------------------
# The client
# --------------------------------------------------------------------------


@dataclass
class Attempt:
    pool: str
    proxy: str  # password redacted
    diagnosis: px.Diagnosis
    action: str = ""


@dataclass
class Result:
    response: SimpleResponse
    diagnosis: px.Diagnosis
    attempts: List[Attempt] = field(default_factory=list)
    stopped: str = ""

    @property
    def ok(self) -> bool:
        return self.diagnosis.kind == px.OK

    def report(self) -> dict:
        """A short report for logs or a ticket to the site owner."""
        d = self.diagnosis
        return {
            "ok": self.ok,
            "kind": d.kind,
            "status": d.status,
            "action": d.action,
            "app_id": d.app_id,
            "reference_id": d.uuid,
            "attempts": len(self.attempts),
            "blocks": sum(1 for a in self.attempts if a.diagnosis.kind == px.PX_BLOCK),
            "stopped": self.stopped,
            "signals": list(d.signals),
        }


class BlockAwareClient:
    def __init__(
        self,
        pool,
        *,
        transport=None,
        limiter: Optional[RateLimiter] = None,
        max_attempts: int = 5,
        max_blocks: int = 2,
        block_base: float = 20.0,
        rate_limit_base: float = 30.0,
        server_error_base: float = 5.0,
        max_backoff: float = 600.0,
        jitter: float = 0.5,
        rng: Callable[[], float] = random.random,
        default_headers: Optional[Mapping[str, str]] = None,
        timeout: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        if max_blocks < 1:
            raise ValueError("max_blocks must be 1 or more")
        self.pool = pool
        self.transport = transport or RequestsTransport()
        self.limiter = limiter or RateLimiter(1.0, sleep=sleep)
        self.max_attempts = max_attempts
        self.max_blocks = max_blocks
        self.block_base = block_base
        self.rate_limit_base = rate_limit_base
        self.server_error_base = server_error_base
        self.max_backoff = max_backoff
        self.jitter = jitter
        self._rng = rng
        self.default_headers = dict(DEFAULT_HEADERS if default_headers is None else default_headers)
        self.timeout = timeout
        self._sleep = sleep
        self._log = log or (lambda message: None)

    def get(self, url: str, headers: Optional[Mapping[str, str]] = None) -> Result:
        return self.request("GET", url, headers=headers)

    def _delay(self, hits, retry_after, base) -> float:
        return backoff_delay(hits, retry_after, base=base, cap=self.max_backoff,
                             jitter=self.jitter, rng=self._rng)

    def _new_ip(self) -> None:
        old = self.pool.current()
        self.pool.next()
        forget = getattr(self.transport, "forget", None)
        if forget:
            forget(old)  # the cookies belong to the old IP
        if not self.pool.changes_ip_on_next:
            self._log(
                f"{self.pool.label}: one endpoint and no rotation set, so the IP changes on "
                "that proxy's own rotation, not now"
            )

    def request(self, method: str, url: str, headers: Optional[Mapping[str, str]] = None) -> Result:
        sent_headers = dict(self.default_headers)
        present = {k.lower(): k for k in sent_headers}
        for key, value in (headers or {}).items():  # yours win
            sent_headers.pop(present.get(key.lower(), key), None)
            sent_headers[key] = value
        new_ip_for_403 = False
        rate_hits = blocks = server_hits = 0
        attempts: List[Attempt] = []
        stopped = ""

        for number in range(1, self.max_attempts + 1):
            self.limiter.wait()
            proxy_url = self.pool.current()
            response = self.transport.send(
                method, url, headers=sent_headers, proxy_url=proxy_url, timeout=self.timeout
            )
            d = px.classify(response.status, response.headers, response.text)
            attempt = Attempt(self.pool.label, redact(proxy_url), d)
            attempts.append(attempt)
            self._log(f"attempt {number} via {attempt.pool}: {d.summary()}")

            if d.kind == px.OK:
                break
            if number == self.max_attempts:
                stopped = f"stop: {self.max_attempts} attempts used"
                attempt.action = stopped
                self._log(stopped)
                break

            if d.kind == px.PX_BLOCK:
                blocks += 1
                if blocks >= self.max_blocks:
                    stopped = (f"stop: {blocks} HUMAN block{'s' if blocks != 1 else ''} on this request. Don't retry this site now; "
                               f"reference ID {d.uuid or 'n/a'}")
                    attempt.action = stopped
                    self._log(stopped)
                    break
                delay = self._delay(blocks - 1, None, self.block_base)
                interval = self.limiter.slow_down()
                attempt.action = f"HUMAN block ({d.action or 'unknown'}): wait {delay:g}s, request gap now {interval:g}s, new IP, fresh cookies"
                self._log(attempt.action)
                self._sleep(delay)
                self._new_ip()
                continue

            if d.kind == px.RATE_LIMITED:
                delay = self._delay(rate_hits, d.retry_after, self.rate_limit_base)
                rate_hits += 1
                interval = self.limiter.slow_down()
                attempt.action = f"rate limited: wait {delay:g}s, request gap now {interval:g}s, new IP"
                self._log(attempt.action)
                self._sleep(delay)
                self._new_ip()
                continue

            if d.kind == px.FORBIDDEN:
                if not new_ip_for_403:
                    new_ip_for_403 = True
                    attempt.action = "403 with no HUMAN marker: new IP"
                    self._log(attempt.action)
                    self._new_ip()
                    continue
                stopped = "stop: 403 on two IPs; check the URL, method and headers"
                attempt.action = stopped
                self._log(stopped)
                break

            if d.kind == px.SERVER_ERROR:
                delay = self._delay(server_hits, d.retry_after, self.server_error_base)
                server_hits += 1
                attempt.action = f"server error: wait {delay:g}s, same IP"
                self._log(attempt.action)
                self._sleep(delay)
                continue

            stopped = "stop: " + (d.advice[0] if d.advice else "no automatic fix for this case")
            attempt.action = stopped
            self._log(stopped)
            break

        return Result(response, d, attempts, stopped)

    def close(self) -> None:
        close = getattr(self.transport, "close", None)
        if close:
            close()

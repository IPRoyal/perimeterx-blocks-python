"""Live check through IPRoyal mobile and residential proxies.

Run it before publishing and after any change:

    python scripts/live_check.py

It reads the same settings as the examples (.env or environment):
IPROYAL_MOBILE_URLS and/or IPROYAL_USERNAME + IPROYAL_PASSWORD. Rotation is
checked only if IPROYAL_API_TOKEN + IPROYAL_MOBILE_ROTATE_KEYS (or
IPROYAL_MOBILE_ROTATE_LINKS) are set. About 10 small requests, plus up to
2 minutes of IP checks for the rotation. Exits with 1 if any check fails.

What it checks:
1. Each mobile proxy answers and shows its exit IP.
2. If rotation is set: asking for a new IP on the first mobile proxy changes
   its exit IP within 2 minutes (carriers can take longer; a timeout is
   reported, not hidden).
3. A sticky residential session keeps one IP; a new session gets another.
4. httpbin.org/status/429 through the proxy is classified as a rate limit, and
   the client moves to a new IP for the retry (the wait is skipped here).
   A HUMAN block can't be triggered on purpose, so the block path is covered
   by the offline tests on real captured responses.
5. If Playwright is installed: Chromium loads an IP page through the proxy,
   with the proxy's username and password.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import requests  # noqa: E402

import px_diagnose as px  # noqa: E402
from px_client import (  # noqa: E402
    DEFAULT_HEADERS,
    BlockAwareClient,
    MobilePool,
    RateLimiter,
    ResidentialPool,
    redact,
)
from proxy_config import load_dotenv_if_present, mobile_proxy_urls_from_env  # noqa: E402

IP_URL = "https://ipv4.icanhazip.com"
RATE_LIMIT_URL = "https://httpbin.org/status/429"


def exit_ip(proxy_url):
    r = requests.get(IP_URL, headers=DEFAULT_HEADERS,
                     proxies={"http": proxy_url, "https": proxy_url}, timeout=30)
    return r.text.strip()


def main() -> int:
    load_dotenv_if_present()
    env = dict(os.environ)
    env.pop("PROXY_URL", None)
    failures = []
    browser_proxy = None

    mobile_urls = mobile_proxy_urls_from_env(env)
    for url in mobile_urls:
        try:
            print("mobile", redact(url), "->", exit_ip(url))
        except requests.RequestException as exc:
            failures.append(f"mobile {redact(url)}: {exc}")
    if mobile_urls:
        browser_proxy = mobile_urls[0]
        pool = MobilePool.from_env(env, rotate_wait=10, rotate_timeout=120, ip_check=exit_ip, log=print)
        if pool.rotator is None:
            print("mobile rotation: not set, skipped")
        elif not pool.rotate_and_wait():  # first port, first key or link
            failures.append("mobile rotation: IP unchanged after 2 minutes")

    if env.get("IPROYAL_USERNAME", "").strip():
        pool = ResidentialPool.from_env(env)
        browser_proxy = browser_proxy or pool.current()
        sticky = [exit_ip(pool.current()) for _ in range(2)]
        print("residential sticky session, 2 requests:", ", ".join(sticky))
        if len(set(sticky)) != 1:
            failures.append("sticky session returned more than one IP")
        print("residential new session:", exit_ip(pool.next()))

        r = requests.get(RATE_LIMIT_URL, headers=DEFAULT_HEADERS,
                         proxies={"http": pool.current(), "https": pool.current()}, timeout=30)
        d = px.classify(r.status_code, dict(r.headers), r.text)
        print("httpbin 429 through the proxy:", d.summary())
        if d.kind != px.RATE_LIMITED:
            failures.append(f"429 classified as {d.summary()}")

        waits = []
        client = BlockAwareClient(pool, max_attempts=2, sleep=waits.append, limiter=RateLimiter(1.0))
        session_before = pool.session
        result = client.get(RATE_LIMIT_URL)
        client.close()
        print(f"client on 429: {len(result.attempts)} attempts, session {session_before} -> {pool.session}")
        if len(result.attempts) != 2 or len(waits) != 1 or pool.session == session_before:
            failures.append("client did not wait and move to a new session after a 429")

    if not mobile_urls and not env.get("IPROYAL_USERNAME", "").strip():
        print("Set IPROYAL_MOBILE_URLS or IPROYAL_USERNAME and IPROYAL_PASSWORD.")
        return 1

    try:
        from px_browser import render

        page = render(IP_URL, proxy_url=browser_proxy, timeout_ms=60_000)
        print("Chromium through", redact(browser_proxy), "->", page.status)
        if page.status != 200:
            failures.append(f"Chromium through the proxy got HTTP {page.status}")
    except ImportError:
        print("Playwright not installed: browser check skipped")
    except Exception as exc:  # noqa: BLE001
        failures.append(f"Chromium through the proxy: {exc}")

    if failures:
        print("\nFAILED:\n- " + "\n- ".join(failures))
        return 1
    print("\nAll live checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

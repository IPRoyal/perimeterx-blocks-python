# Detect and Handle PerimeterX (HUMAN) Blocks in Python

<a href="https://iproyal.com/mobile-proxies/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=perimeterx-blocks-python&utm_term=readme-product"><img width="2180" height="550" alt="IPRoyal mobile proxies" src="https://github.com/user-attachments/assets/c857fdbc-882d-4089-af87-cfa93408311d"></a>

[![tests](https://github.com/IPRoyal/perimeterx-blocks-python/actions/workflows/test.yml/badge.svg)](https://github.com/IPRoyal/perimeterx-blocks-python/actions/workflows/test.yml)

When PerimeterX (now HUMAN Security) blocks a request to a website that uses their services, the site returns a 403 status code and a block page. If the request asked for JSON, the block comes back as JSON instead.

This repository reads an HTTP response and determines if it's a HUMAN Security block, a rate limit, or something else. It also returns the reference ID that HUMAN Security has attached to the block.

For each case, it then takes a plain step: wait with jitter, slow down, and keep cookies with the IP they were set on. It tries again once with a fresh mobile IP, and if the blocks continue, it stops and reports.

It will never try to solve the captcha or complete the challenge presented on the page.

This repo goes with IPRoyal's [PerimeterX guide](https://iproyal.com/blog/perimeterx-bypass/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=perimeterx-blocks-python&utm_term=readme-blog).

## The target site's terms

A HUMAN block means that the website owner does not want such traffic (at least not at the current rate). Before you start sending requests to a website, read its terms of use and `robots.txt`, and make sure your use case is allowed.

If you require regular access to the data, consider asking the website for an API or some other data feed. Include the reference ID provided by the block when contacting the website.

## Quick start

```bash
git clone https://github.com/IPRoyal/perimeterx-blocks-python.git
cd perimeterx-blocks-python
pip install -r requirements.txt

# No account needed: classify a real HUMAN block page, then watch each fix run
python examples/diagnose_response.py --fixture px_block_html_captured
python examples/offline_demo.py
```

With proxies, copy `.env.example` to `.env`, add your mobile proxy URLs, then run `python examples/fetch_with_fixes.py https://example.com/page`. Python 3.10 or newer.

## Which proxy this uses and why

The client's one proxy-side step is requesting a new IP address for a retry attempt, which happens after the client has already waited and slowed down. [IPRoyal mobile proxies](https://iproyal.com/mobile-proxies/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=perimeterx-blocks-python&utm_term=readme-product) allow getting a new IP either through changing the port or through requesting a rotation, both of which are supported in the client.

IPRoyal's mobile IPs are provided through mobile carrier networks, using physical devices with 3G, 4G, or 5G SIM cards ([IPRoyal docs: Mobile](https://docs.iproyal.com/proxies/mobile)). Each order has its own host, port, and credentials, which can be found in the dashboard under the order's Proxy Access panel ([Using Proxy Strings](https://docs.iproyal.com/proxies/mobile/using-proxy-strings)).

There are two plans to choose from:

- **Dedicated mobile proxies** keep their IP until it's rotated: with the Rotate IP button, the rotation link, IPRoyal's API, or automatically every 3 to 6 minutes, depending on location. The 1-day plan rotates by hand only ([Order Configuration](https://docs.iproyal.com/proxies/mobile/dashboard/order-configuration)).
- **Rotating mobile proxies** get a new IP on each request. Set `IPROYAL_MOBILE_ROTATING=true` for those.

A new IP may not be issued immediately. For US proxies, the carrier may take up to 30 minutes. So, IPRoyal recommends keeping several ports, switching between them, and then requesting a new IP for the port you switched away from ([Troubleshooting](https://docs.iproyal.com/proxies/mobile/troubleshooting)).

`MobilePool` does just that:

- **Several ports:** each retry moves to the next port at once. If rotation is set, the client also asks for a new IP on the port it just left, so that port is ready later.
- **One port with rotation set:** the client asks for a new IP and waits `rotate_wait` seconds (15 by default, our choice). With `ip_check`, it checks the exit IP until it changes or `rotate_timeout` passes.
- **One port, no rotation:** the client logs that the IP will change on the proxy's own schedule, not now.

IP rotation is performed through IPRoyal's API, with a `POST https://apid.iproyal.com/v1/reseller/orders/4g/rotate-ip/{key}` request and your `X-Access-Token` header ([API: Rotate IP](https://docs.iproyal.com/proxies/mobile/api/proxies)).

Make sure to set the `IPROYAL_API_TOKEN` environment variable and add one key per proxy under `IPROYAL_MOBILE_ROTATE_KEYS`.

Alternatively, you can copy the rotation links from the IPRoyal dashboard and paste them into `IPROYAL_MOBILE_ROTATE_LINKS`. IPRoyal's documentation shows the link but doesn't explain how to call it, so our client simply performs a GET request, as a web browser would.

We recommend testing out one of the links manually before adding it to `IPROYAL_MOBILE_ROTATE_LINKS` to check that it works as expected.

**[IPRoyal residential proxies](https://iproyal.com/residential-proxies/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=perimeterx-blocks-python&utm_term=readme-product)** are also compatible with our client. To use them, leave `IPROYAL_MOBILE_URLS` empty or specify `IPROYAL_PROXY_TYPE=residential`, and fill out the residential proxy configuration.

IPRoyal residential proxies use the `geo.iproyal.com` endpoint and have various options that can be set through the password ([IPRoyal docs](https://docs.iproyal.com/proxies/residential/proxy)):

- **Sticky sessions:** `_session-` with 8 letters or digits keeps one IP for `_lifetime-` (1 second to 7 days). The client starts a new session, which means a new IP, for each retry.
- **Targeting:** country, US state, or city.

Whether a site treats mobile and residential IPs differently is up to the site.

## How it works

### 1. Read the response

`px_diagnose.classify()` takes a status code, headers, and body from any HTTP client and sends nothing itself:

```python
import requests
import px_diagnose as px

r = requests.get("https://example.com/page", timeout=30)
d = px.classify(r.status_code, r.headers, r.text)

print(d.kind)     # px_block, rate_limited, forbidden, server_error, other_error or ok
print(d.action)   # captcha, block, challenge or rate_limit
print(d.uuid)     # HUMAN's reference ID for this block
print(d.signals)  # which markers matched, and where each one comes from
```

All of the markers were taken either from HUMAN's documentation, their open-source enforcers ([perimeterx-java-sdk](https://github.com/PerimeterX/perimeterx-java-sdk), maintained, and [perimeterx-node-core](https://github.com/PerimeterX/perimeterx-node-core), archived in October 2025), or actual block responses.

The table below lists all the markers and their source:

| Marker | What it shows | Source |
|---|---|---|
| HTTP 403 | A block. Both enforcers send 403 for the captcha, block, and challenge actions. | Enforcer source |
| HTTP 429 with "Reached maximum requests limitation" | HUMAN's rate limit action | Enforcer source (`ratelimit.mustache`) |
| JSON with `appId`, `blockScript`, and `uuid` (plus `jsClientSrc`, `firstPartyEnabled`, `vid`, `hostUrl`) | A block, sent when the request's `Accept` header is `application/json` | [HUMAN docs: Advanced Blocking Response](https://docs.humansecurity.com/applications/advanced-blocking-response) |
| JSON with `action`, `uuid`, `appId`, `page` | A block for a request that sent HUMAN's token in a header (mobile apps) | Enforcer source |
| A `captcha.js` script plus `window._pxUuid` (with `window._pxAppId`, meta `px-captcha`, the title "Access to this page has been denied") | HUMAN's HTML block page | Enforcer source (`block_template.mustache`), and the real capture |
| `a=` in the captcha script URL | The action: `c` captcha, `b` block, `j` challenge, `r` rate limit | Enforcer source (`parseAction()`) |
| `Set-Cookie: _pxhd` | The site uses HUMAN. Not a block by itself. | [HUMAN docs: Use of cookies & web storage](https://docs.humansecurity.com/applications/use-of-cookies-web-storage) |
| `X-Px-Blocked: 1` | Seen on the real captures; not in HUMAN's docs, so it's only noted next to another marker | Real capture (2026-12-18) |

All other `_px` cookies, e.g., `_px3`, `_pxvid` etc., are set by HUMAN's JavaScript code in the browser, per the same cookie page. As such, they will never be returned to an HTTP client and are not checked for by the classifier.

A few of these markers may also be present on regular pages of a website protected by HUMAN. Older versions of the sensor snippet set `window._pxAppId`, and HUMAN's documentation for setting up the JSON block response includes adding a `<div id="px-captcha">` element to pages.

However, by themselves, these values only set `d.human = True`. A page is considered a block only if it also contains the captcha script and a reference ID.

### 2. Respond to it

```python
from px_client import ApiRotator, BlockAwareClient, MobilePool, RateLimiter

pool = MobilePool(
    ["http://user:pass@gb.4g.iproyal.com:7001", "http://user:pass@gb.4g.iproyal.com:7002"],
    rotator=ApiRotator("your-api-token", ["rotation-key-1", "rotation-key-2"]),
)
client = BlockAwareClient(pool, limiter=RateLimiter(3.0), max_blocks=2, log=print)

result = client.get("https://example.com/page")
print(result.ok, result.diagnosis.summary())
print(result.report())  # kind, action, reference ID, attempts, why it stopped
```

| Case | What the client does |
|---|---|
| **HUMAN block** (`px_block`) | Waits (20 s, doubling, plus up to 50% random jitter), widens the gap between requests, and retries from a new IP with an empty cookie jar. After `max_blocks` blocks on one request (2 by default), it stops and reports the reference ID. |
| **Rate limit** (429, HUMAN's or the site's) | Waits at least `Retry-After` (or 30 s, doubling, with jitter), widens the gap between requests, then retries from a new IP. |
| **403 with no HUMAN marker** | One retry from a new IP, then stops: check the URL, method, and headers. |
| **5xx** | Waits (5 s, doubling, with jitter) and retries on the same IP. |
| **Other 4xx** | Stops. |

These base waits are the default values provided by the repository, not by HUMAN. They can be adjusted through `block_base`, `rate_limit_base`, and `server_error_base`. `max_attempts` (default is 5) limits the entire run.

Cookies are stored per proxy URL. So, the `_pxhd` cookie and any others stay associated with the same IP they were set on. When the IP is changed, the new IP starts with an empty cookie jar.

The client sends a `User-Agent` header that identifies it as this tool, as well as `Accept` and `Accept-Language`. If you specify your own headers, those will take precedence.

If you want to use HTTPX instead of the default Requests, you can append `--httpx` to the fetch example or pass `transport=HttpxTransport()`.

### 3. Render in a browser only when the page needs JavaScript

Some websites may return an empty or partially filled HTML document that is then completed through JavaScript. For such cases, `px_browser.fetch_or_render()` will first attempt to fetch the page using the HTTP client.

If it's a regular HTML page that doesn't contain the text you specify, `px_browser.fetch_or_render()` will load the same URL with Playwright (using the same proxy) and classify the rendered page again:

```python
from px_browser import fetch_or_render

result = fetch_or_render(client, "https://example.com/products", "Product list")
```

HUMAN block pages are never sent to the browser. If Playwright also receives a block page, the result will be marked as such and no further processing is done.

Browser rendering is done through Playwright without any modifications: the user agent stays at Playwright's default, and there are no patches or captcha handling.

It needs `pip install -r requirements-browser.txt` and `python -m playwright install chromium`.

## Examples

| Script | What it shows |
|---|---|
| [`examples/diagnose_response.py`](examples/diagnose_response.py) | Classifies a saved fixture (`--fixture`) or one live request (`--json` asks for HUMAN's JSON block, `--proxy` goes through `.env`) |
| [`examples/offline_demo.py`](examples/offline_demo.py) | Each fix running on the saved responses, with no account or network |
| [`examples/fetch_with_fixes.py`](examples/fetch_with_fixes.py) | Fetches URLs through your proxies and prints each step and a report |
| [`examples/render_if_needed.py`](examples/render_if_needed.py) | The browser step, for pages that need JavaScript |

## Changes from the guide's code

- **It reads the response.** The guide's snippets print success on a 200 and "blocked" on anything else. Here the classifier names the case, and a HUMAN block, a rate limit, and a plain 403 each get their own step.
- **The User-Agent names the tool.** The guide sends a Chrome 91 browser string, from 2021. The client sends `perimeterx-blocks-python/1.0` with this repo's URL.
- **Cookies stay with their IP.** The guide's cookie example passes `cookies=session.cookies.get_dict()` to a `Session` that already sends them. Here each proxy IP has its own cookie jar, dropped when the IP changes.
- **A new IP is actually new.** The guide's "Rotating IP Addresses" example uses one fixed proxy. Here a retry moves to another mobile port, asks IPRoyal's API for a new IP, or starts a new residential session.
- **Retries have limits.** The guide has no retry. The client backs off with jitter, slows down, and stops after `max_blocks`.
- **Timeouts are set.** The guide's requests have none; the client uses 30 seconds.
- **The browser is for JavaScript pages.** The guide's Playwright docstring says it waits for network idle, but the code waits for `domcontentloaded`. Here the browser waits for `load` and the text you name, and keeps Playwright's default user agent.

## Using another proxy

Set `PROXY_URL` in `.env` and the client uses it instead of the IPRoyal settings:

```bash
PROXY_URL=http://user:pass@proxy.example.com:8080
```

In the code, `ProxyListPool(["http://user:pass@host:port", ...])` can be initialized with an arbitrary list of proxy URLs, and it moves to the next one on every retry.

Additionally, any object that has `current()`, `next()`, `label`, and `changes_ip_on_next` can be used as a pool.

For SOCKS5, you'll have to install either `requests[socks]` or `httpx[socks]`.

For mobile SOCKS5, the port is listed in your dashboard under each order. Note that IPRoyal recommends using HTTP with its mobile proxies.

If you want to use SOCKS5 with residential proxies, simply set the `IPROYAL_SCHEME=socks5` environment variable. It will automatically use port `32325`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m playwright install chromium
pytest
```

The offline tests need no proxy account and no network. They cover:

- the classifier on every fixture: two real HUMAN block responses (the HTML page and the JSON block), plus hand-built minimal fixtures for the other cases (sources in [`tests/fixtures/README.md`](tests/fixtures/README.md))
- backoff with jitter and the rate limiter, with sleep, the clock, and the random numbers injected, so no test waits
- mobile port switching, IP rotation through the API and the rotation link, residential sessions, and the config
- the whole path through a local mock proxy with Requests and HTTPX, including which cookies reach which IP
- headless Chromium on a local JavaScript page and through the mock proxy with credentials

They run on every push ([`test.yml`](.github/workflows/test.yml)).

The live check sends about 10 small requests through IPRoyal. If rotation is enabled, the test takes up to 2 more minutes as it checks the IPs:

```bash
python scripts/live_check.py
```

It checks that each mobile proxy responds, that a rotation request changes the exit IP, and that a sticky residential session keeps its IP. It also verifies that if a 429 status code is received from httpbin.org, the library classifies it and retries the request from a new IP.

Finally, the test checks that Chromium is able to load a website through the provided proxy.

There's no way to deliberately make a HUMAN block happen. As such, the offline tests with the real captures take care of the block path.

On GitHub, the live check can be manually triggered through the Actions tab ([`live-check.yml`](.github/workflows/live-check.yml)). It will use the `IPROYAL_USERNAME` and `IPROYAL_PASSWORD` secrets, plus `IPROYAL_MOBILE_URLS`, `IPROYAL_API_TOKEN`, and `IPROYAL_MOBILE_ROTATE_KEYS` if provided.

## Project layout

```
px_diagnose.py           classifier: HUMAN block, rate limit, plain 403 and others, with the reference ID
px_client.py             client: backoff with jitter, rate limiter, cookies per IP, mobile and residential pools, rotation
px_browser.py            optional Playwright step for pages that need JavaScript
proxy_config.py          builds proxy URLs from .env (IPRoyal mobile and residential, or PROXY_URL)
examples/                diagnose a response, offline demo, fetch with fixes, render if needed
scripts/live_check.py    live run through IPRoyal
tests/                   offline tests, fixtures and a local mock proxy
```

## Read the full guide

IPRoyal's [PerimeterX guide](https://iproyal.com/blog/perimeterx-bypass/?utm_source=Github&utm_medium=Repo&utm_campaign=repos&utm_content=perimeterx-blocks-python&utm_term=readme-blog) explains what PerimeterX is and its approach to distinguishing humans from bots. It goes over how PerimeterX uses behavioral data, device fingerprints, machine learning, and shared threat data.

## License

[MIT](LICENSE)

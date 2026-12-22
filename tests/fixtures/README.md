# Test fixtures

Each fixture is two files: `<name>.json` (status code, response headers, source) and `<name>.body` (the response body).

## Real captures (2026-12-18)

Zillow uses HUMAN (PerimeterX) and answers plain scripted requests to its search pages with a block. Two requests were sent from one machine, 8 seconds apart, with the User-Agent `perimeterx-blocks-python (+https://github.com/IPRoyal/perimeterx-blocks-python)` and no proxy. No captcha was opened or solved, and no further requests were sent.

| Fixture | Request | Response |
|---|---|---|
| `px_block_html_captured` | `GET https://www.zillow.com/homes/for_sale/New-York,-NY_rb/`, `Accept: text/html` | HTTP 403, HUMAN's HTML block page (captcha action, `a=c`) |
| `px_block_json_captured` | same URL, `Accept: application/json` | HTTP 403, HUMAN's JSON block (Advanced Blocking Response) |

Changes made to the captures:

- Only the headers the classifier reads, or that show where the response came from, are kept: `Content-Type`, `Server`, `X-Px-Blocked`.
- The bodies are as Zillow sent them. They hold no IP address: the `b=` value in the captcha URL is the requested URL in base64, and `h=` is the method (`GET`). The `uuid` values are HUMAN's reference IDs for these two blocks.

## Hand-built minimal fixtures

These are not captures. Each one holds only the markers its source describes, so the classifier and client can be tested on cases that can't be triggered on purpose.

| Fixture | Built from |
|---|---|
| `px_block_html_action_b_minimal` | The block page markers in HUMAN's block template (`window._pxAppId`, `window._pxUuid`, meta `px-captcha`, a `captcha.js` URL), with the block action `a=b`. Sources: [perimeterx-java-sdk templates](https://github.com/PerimeterX/perimeterx-java-sdk/tree/master/perimeterx-sdk/src/main/resources/com/perimeterx/api/blockhandler/templates), [perimeterx-node-core `getProps()`](https://github.com/PerimeterX/perimeterx-node-core/blob/master/lib/pxenforcer.js) for the `a=` codes |
| `px_mobile_json_minimal` | The JSON block HUMAN sends when the token comes in a header (mobile SDKs): `action`, `uuid`, `vid`, `appId`, `page` (base64 HTML), `collectorUrl`. Source: `DefaultBlockHandler.java` in perimeterx-java-sdk and `pxenforcer.js` in perimeterx-node-core |
| `px_ratelimit_429_minimal` | HUMAN's rate limit page (`ratelimit.mustache`) with HTTP 429, which both enforcers send for the rate limit action |
| `ok_200_human_sensor_minimal` | A normal page on a site that uses HUMAN: `Set-Cookie: _pxhd` ([HUMAN docs: Use of cookies & web storage](https://docs.humansecurity.com/applications/use-of-cookies-web-storage)) and a sensor script. Not a block |
| `rate_limit_429_plain_minimal` | A plain 429 with `Retry-After: 12` and no HUMAN marker |
| `forbidden_403_plain_minimal` | A 403 with no HUMAN marker |
| `server_error_503_minimal` | A 503 with no `Retry-After` |
| `ok_200_minimal` | A normal page that holds the text "Product list" |
| `js_shell_200_minimal` | A page that adds "Product list" with JavaScript after it loads, for the browser tests |

All app IDs, reference IDs and cookie values in the hand-built fixtures (`PXexample1`, `00000000-0000-4000-8000-000000000001` and similar) are made up.

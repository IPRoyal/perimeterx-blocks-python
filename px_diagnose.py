"""Read an HTTP response and say whether it's a PerimeterX (HUMAN) block.

PerimeterX is now part of HUMAN Security, and its enforcers still use the
PerimeterX names in their responses. The checks below come from three places,
and each marker says which:

- HUMAN's docs:
  - Advanced Blocking Response: when the request's Accept header is
    application/json, the block comes back as JSON with appId, jsClientSrc,
    firstPartyEnabled, vid, uuid, hostUrl and blockScript.
    https://docs.humansecurity.com/applications/advanced-blocking-response
  - Cookies: _pxhd is set by the server (an HTTP cookie); _px, _px2, _px3,
    _pxvid and the others are set by JavaScript in the browser.
    https://docs.humansecurity.com/applications/use-of-cookies-web-storage
- HUMAN's own enforcer source: PerimeterX/perimeterx-java-sdk
  (DefaultBlockHandler.java and its templates/, maintained) and
  PerimeterX/perimeterx-node-core (lib/pxenforcer.js and lib/templates/,
  archived 2025-10-29). Both agree:
  - a block is HTTP 403; the rate limit action is HTTP 429 with a page that
    says "Too Many Requests";
  - the HTML block page sets window._pxAppId, window._pxUuid, window._pxVid,
    has the meta description "px-captcha" and the title "Access to this page
    has been denied", and loads captcha.js with the action in ?a=
    (c = captcha, b = block, j = challenge, r = rate limit);
  - with the token in a header (mobile SDKs), the block is JSON with action,
    uuid, vid, appId, page and collectorUrl.
- A real response (Zillow, captured 2026-12-18): the same page and JSON as
  above, plus the header X-Px-Blocked: 1. That header isn't in HUMAN's docs,
  so it only counts next to another marker.

Nothing here sends a request. classify() takes the status code, headers and
body text, so it works with any HTTP client.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import List, Mapping, Optional
from urllib.parse import parse_qs, urlsplit

OK = "ok"
PX_BLOCK = "px_block"              # HUMAN block page or block JSON (captcha, block or challenge)
RATE_LIMITED = "rate_limited"      # HTTP 429, from HUMAN's rate limit action or the site itself
FORBIDDEN = "forbidden"            # a 403 with no HUMAN marker
SERVER_ERROR = "server_error"      # 5xx
OTHER_ERROR = "other_error"        # any other 4xx

ACTIONS = {"c": "captcha", "b": "block", "j": "challenge", "r": "rate_limit"}

DOCS = {
    "abr": "https://docs.humansecurity.com/applications/advanced-blocking-response",
    "cookies": "https://docs.humansecurity.com/applications/use-of-cookies-web-storage",
    "source": "https://github.com/PerimeterX/perimeterx-node-core/blob/master/lib/pxenforcer.js",
}

ADVICE = {
    PX_BLOCK: [
        "The site's HUMAN (PerimeterX) enforcer blocked this request. The page is meant for a person "
        "in a browser; this client doesn't solve it.",
        "Slow down: wait, then send fewer requests to this site.",
        "A retry from a new IP, with a fresh cookie jar, is the one automatic step. If blocks continue, stop.",
        "Check the site's terms and robots.txt, and ask the site owner for API access or a data feed. "
        "Give them the reference ID (uuid).",
    ],
    RATE_LIMITED: [
        "Wait for Retry-After if the response has one, then retry with exponential backoff.",
        "Lower your request rate for this site.",
    ],
    FORBIDDEN: [
        "A 403 with no HUMAN marker: check the URL, method and headers first.",
        "Send a User-Agent that names your client, plus Accept and Accept-Language.",
    ],
    SERVER_ERROR: ["A server error: retry later with backoff."],
    OTHER_ERROR: ["Check the request: this status has no automatic fix."],
}

_ABR_KEYS = {"appId", "blockScript", "uuid"}
_MOBILE_KEYS = {"action", "uuid", "appId", "page"}
_JS_VAR_RE = re.compile(r"window\._px(AppId|Uuid|Vid)\s*=\s*['\"]([^'\"]*)['\"]")
_CAPTCHA_SRC_RE = re.compile(r"""['"]([^'"]*/captcha(?:/captcha)?\.js\?[^'"]*)['"]""")
_TITLE = "access to this page has been denied"


@dataclass
class Diagnosis:
    kind: str
    status: int
    human: bool = False                 # a HUMAN (PerimeterX) marker was found
    action: Optional[str] = None        # captcha, block, challenge or rate_limit
    app_id: Optional[str] = None
    uuid: Optional[str] = None          # HUMAN's reference ID for this block
    vid: Optional[str] = None
    body_format: Optional[str] = None   # html, json, mobile_json or text
    retry_after: Optional[float] = None
    signals: List[str] = field(default_factory=list)
    advice: List[str] = field(default_factory=list)

    def summary(self) -> str:
        head = f"{self.kind} (HTTP {self.status}"
        if self.action:
            head += f", {self.action}"
        head += ")"
        parts = [head]
        if self.app_id:
            parts.append(f"app {self.app_id}")
        if self.uuid:
            parts.append(f"reference ID {self.uuid}")
        if self.retry_after is not None:
            parts.append(f"retry after {self.retry_after:g}s")
        return ", ".join(parts)


def _lower(headers: Mapping[str, str]) -> dict:
    return {str(k).lower(): str(v) for k, v in dict(headers).items()}


def parse_retry_after(value: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    """Seconds to wait from a Retry-After value (delay seconds or an HTTP date)."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    now = now or datetime.now(timezone.utc)
    return max(0.0, (when - now).total_seconds())


def _action_from_script(src: Optional[str]) -> Optional[str]:
    if not src:
        return None
    code = parse_qs(urlsplit(src).query).get("a", [None])[0]
    return ACTIONS.get(code, code)


def _set_cookie_names(headers: Mapping[str, str]) -> List[str]:
    """Cookie names from Set-Cookie (one header, or several joined by commas)."""
    raw = _lower(headers).get("set-cookie", "")
    return re.findall(r"(?:^|,)\s*([A-Za-z0-9_\-]+)=", raw)


def _from_json(body: str, d: Diagnosis) -> bool:
    text = body.lstrip()
    if not text.startswith("{"):
        return False
    try:
        data = json.loads(text)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    if _ABR_KEYS <= data.keys():
        d.body_format = "json"
        d.signals.append("JSON block response with appId, blockScript and uuid (HUMAN docs: ABR)")
        d.app_id, d.uuid, d.vid = data.get("appId"), data.get("uuid"), data.get("vid") or None
        d.action = _action_from_script(data.get("blockScript"))
        return True
    if _MOBILE_KEYS <= data.keys():
        d.body_format = "mobile_json"
        d.signals.append("JSON block response with action, uuid, appId and page (HUMAN enforcer source)")
        d.app_id, d.uuid, d.vid = data.get("appId"), data.get("uuid"), data.get("vid") or None
        d.action = data.get("action")
        return True
    return False


def _from_html(body: str, d: Diagnosis) -> bool:
    """True for HUMAN's block page: a captcha.js script plus window._pxUuid.

    Normal pages on a HUMAN-protected site can also set window._pxAppId (older
    sensor snippets did, per HUMAN's sensor changelog) or hold a
    <div id="px-captcha"> (HUMAN's ABR setup), so those alone only mark the
    site as using HUMAN.
    """
    found = dict((name.lower(), value) for name, value in _JS_VAR_RE.findall(body))
    lowered = body.lower()
    script = _CAPTCHA_SRC_RE.search(body)
    captcha_js = bool(script) and any(
        marker in script.group(1) for marker in ("px-cdn.net", "px-cloud.net", "/captcha/captcha.js")
    )
    if not captcha_js and not found and "px-captcha" not in lowered:
        return False
    d.human = True
    if not (captcha_js and "uuid" in found):
        d.signals.append("HUMAN script on the page (window._pxAppId or px-captcha), not a block page")
        return False
    d.body_format = "html"
    markers = ["captcha.js", "window._pxUuid"]
    if 'content="px-captcha"' in lowered:
        markers.append('meta "px-captcha"')
    d.signals.append("block page: " + ", ".join(markers) + " (HUMAN enforcer source)")
    if _TITLE in lowered:
        d.signals.append("title: Access to this page has been denied")
    d.app_id = found.get("appid") or None
    d.uuid = found.get("uuid") or None
    d.vid = found.get("vid") or None
    d.action = _action_from_script(script.group(1))
    return True


def classify(status: int, headers: Mapping[str, str], body: str = "") -> Diagnosis:
    """Say which case a response is: HUMAN block, rate limit, plain 403, ok or other."""
    h = _lower(headers)
    body = body or ""
    d = Diagnosis(kind=OK, status=status)
    d.retry_after = parse_retry_after(h.get("retry-after"))

    if "_pxhd" in _set_cookie_names(headers):
        d.human = True
        d.signals.append("Set-Cookie: _pxhd (HUMAN docs: set by the server)")

    blocked = _from_json(body, d) or _from_html(body, d)
    if blocked:
        d.human = True
        if h.get("x-px-blocked", "").strip() == "1":
            d.signals.append("X-Px-Blocked: 1 (seen on real responses; not in HUMAN's docs)")

    if status == 429:
        d.kind = RATE_LIMITED
        lowered = body.lower()
        if "reached maximum requests limitation" in lowered:
            d.human = True
            d.action = "rate_limit"
            d.signals.append("rate limit page: 'Reached maximum requests limitation' (HUMAN enforcer source)")
    elif blocked:
        d.kind = PX_BLOCK
        if d.action == "rate_limit":
            d.kind = RATE_LIMITED
    elif status < 400:
        d.kind = OK
    elif status == 403:
        d.kind = FORBIDDEN
    elif status >= 500:
        d.kind = SERVER_ERROR
    else:
        d.kind = OTHER_ERROR

    if d.body_format is None and body:
        content_type = h.get("content-type", "").lower()
        d.body_format = "json" if "json" in content_type else "html" if "html" in content_type else "text"
    d.advice = list(ADVICE.get(d.kind, []))
    return d


def is_human_block(status: int, headers: Mapping[str, str], body: str = "") -> bool:
    """True when the response is a HUMAN (PerimeterX) block page or block JSON."""
    return classify(status, headers, body).kind == PX_BLOCK

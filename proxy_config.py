"""Build proxy URLs from environment variables.

Two IPRoyal products are supported, plus any other proxy:

- Mobile proxies (the default in this repo): each order has its own host, port
  and credentials, shown in the dashboard. Put one or more of them in
  IPROYAL_MOBILE_URLS as full URLs.
  https://docs.iproyal.com/proxies/mobile/using-proxy-strings
- Residential proxies: one endpoint, geo.iproyal.com, with targeting and
  session options in the password, for example
  ``password_country-us_session-ab12cd34_lifetime-10m``.
  https://docs.iproyal.com/proxies/residential/proxy
- PROXY_URL: any other proxy. It overrides every IPROYAL_* setting.
"""

from __future__ import annotations

import os
import re
import secrets
import string
from typing import List, Mapping, Optional
from urllib.parse import quote

DEFAULT_HOST = "geo.iproyal.com"
DEFAULT_HTTP_PORT = 12321
DEFAULT_SOCKS5_PORT = 32325

_SESSION_RE = re.compile(r"^[A-Za-z0-9]{8}$")
_LIFETIME_RE = re.compile(r"^(\d+)([smhd])$")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_MAX_LIFETIME_SECONDS = 7 * 86400

# Characters IPRoyal uses in the password suffix stay readable in the URL.
_SAFE_CHARS = "-_.~,"


class ProxyConfigError(ValueError):
    """Raised when the proxy settings are missing or invalid."""


def new_session_id() -> str:
    """Return a random 8-character alphanumeric session ID."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(8))


def _check_lifetime(lifetime: str) -> None:
    match = _LIFETIME_RE.match(lifetime)
    if not match:
        raise ProxyConfigError(
            f"lifetime {lifetime!r} must be a number and one unit: s, m, h or d (e.g. 10m)"
        )
    seconds = int(match.group(1)) * _UNIT_SECONDS[match.group(2)]
    if not 1 <= seconds <= _MAX_LIFETIME_SECONDS:
        raise ProxyConfigError(f"lifetime {lifetime!r} must be between 1s and 7d")


def build_password(
    password: str,
    *,
    country: Optional[str] = None,
    state: Optional[str] = None,
    city: Optional[str] = None,
    session: Optional[str] = None,
    lifetime: Optional[str] = None,
) -> str:
    """Append IPRoyal targeting and session options to a password.

    No session means a new IP with each request. A session keeps the same IP
    for ``lifetime`` (default 10m when a session is set).
    """
    parts = [password]
    if country:
        parts.append(f"country-{country.lower()}")
    if state:
        if not country or country.lower() != "us":
            raise ProxyConfigError("state targeting needs country 'us'")
        parts.append(f"state-{state.lower().replace(' ', '')}")
    if city:
        if not country:
            raise ProxyConfigError("city targeting needs a country as well")
        parts.append(f"city-{city.lower().replace(' ', '')}")
    if lifetime and not session:
        raise ProxyConfigError("lifetime only applies to a sticky session; set a session too")
    if session:
        if not _SESSION_RE.match(session):
            raise ProxyConfigError("session must be exactly 8 letters or digits")
        lifetime = lifetime or "10m"
        _check_lifetime(lifetime)
        parts.append(f"session-{session}")
        parts.append(f"lifetime-{lifetime}")
    return "_".join(parts)


def build_proxy_url(
    username: str,
    password: str,
    *,
    host: str = DEFAULT_HOST,
    port: Optional[int] = None,
    scheme: str = "http",
    country: Optional[str] = None,
    state: Optional[str] = None,
    city: Optional[str] = None,
    session: Optional[str] = None,
    lifetime: Optional[str] = None,
) -> str:
    """Return a proxy URL such as http://user:pass_country-us@geo.iproyal.com:12321."""
    if not username or not password:
        raise ProxyConfigError("username and password are required")
    if scheme not in ("http", "socks5"):
        raise ProxyConfigError("scheme must be 'http' or 'socks5'")
    if port is None:
        port = DEFAULT_SOCKS5_PORT if scheme == "socks5" else DEFAULT_HTTP_PORT
    full_password = build_password(
        password, country=country, state=state, city=city, session=session, lifetime=lifetime
    )
    user = quote(username, safe=_SAFE_CHARS)
    secret = quote(full_password, safe=_SAFE_CHARS)
    return f"{scheme}://{user}:{secret}@{host}:{port}"


def _get(env: Mapping[str, str], key: str) -> Optional[str]:
    value = env.get(key, "").strip()
    return value or None


def proxy_url_from_env(env: Optional[Mapping[str, str]] = None, **overrides) -> str:
    """Build the proxy URL from environment variables.

    PROXY_URL wins if it's set. Otherwise the IPROYAL_* variables are used.
    Keyword overrides (country=..., session=...) replace the matching
    environment value, which is handy in examples.
    """
    env = os.environ if env is None else env
    proxy_url = _get(env, "PROXY_URL")
    if proxy_url:
        return proxy_url

    username = _get(env, "IPROYAL_USERNAME")
    password = _get(env, "IPROYAL_PASSWORD")
    if not username or not password:
        raise ProxyConfigError(
            "No proxy configured. Copy .env.example to .env and set IPROYAL_USERNAME "
            "and IPROYAL_PASSWORD, or set PROXY_URL to use another proxy."
        )

    port = _get(env, "IPROYAL_PORT")
    settings = {
        "host": _get(env, "IPROYAL_HOST") or DEFAULT_HOST,
        "port": int(port) if port else None,
        "scheme": _get(env, "IPROYAL_SCHEME") or "http",
        "country": _get(env, "IPROYAL_COUNTRY"),
        "state": _get(env, "IPROYAL_STATE"),
        "city": _get(env, "IPROYAL_CITY"),
        "session": _get(env, "IPROYAL_SESSION"),
        "lifetime": _get(env, "IPROYAL_LIFETIME"),
    }
    settings.update(overrides)
    if not settings["session"]:
        settings["lifetime"] = None
    return build_proxy_url(username, password, **settings)


def build_mobile_proxy_url(
    host: str, port: int, username: str, password: str, *, scheme: str = "http"
) -> str:
    """Return a mobile proxy URL such as http://user:pass@gb.4g.iproyal.com:7001.

    IPRoyal mobile proxies have their own host, port and credentials per order,
    shown in the dashboard's Proxy Access panel. See
    https://docs.iproyal.com/proxies/mobile/using-proxy-strings
    """
    if not host or not port or not username or not password:
        raise ProxyConfigError("host, port, username and password are required")
    if scheme not in ("http", "socks5"):
        raise ProxyConfigError("scheme must be 'http' or 'socks5'")
    user = quote(username, safe=_SAFE_CHARS)
    secret = quote(password, safe=_SAFE_CHARS)
    return f"{scheme}://{user}:{secret}@{host}:{int(port)}"


def mobile_proxy_urls_from_env(env: Optional[Mapping[str, str]] = None) -> List[str]:
    """Read IPROYAL_MOBILE_URLS: one or more full proxy URLs, comma-separated.

    Returns an empty list when it isn't set.
    """
    env = os.environ if env is None else env
    raw = _get(env, "IPROYAL_MOBILE_URLS") or ""
    urls = [part.strip() for part in raw.split(",") if part.strip()]
    for url in urls:
        if "://" not in url or "@" not in url:
            raise ProxyConfigError(
                "each IPROYAL_MOBILE_URLS entry must look like http://username:password@host:port"
            )
    return urls


def _split(env: Mapping[str, str], key: str) -> List[str]:
    raw = _get(env, key) or ""
    return [part.strip() for part in raw.split(",") if part.strip()]


def mobile_rotation_from_env(env: Optional[Mapping[str, str]] = None) -> dict:
    """Read the optional mobile IP rotation settings.

    Returns {"api_token": ..., "keys": [...], "links": [...]}. Keys and links
    are matched to IPROYAL_MOBILE_URLS by position (first key, first URL).
    """
    env = os.environ if env is None else env
    return {
        "api_token": _get(env, "IPROYAL_API_TOKEN"),
        "keys": _split(env, "IPROYAL_MOBILE_ROTATE_KEYS"),
        "links": _split(env, "IPROYAL_MOBILE_ROTATE_LINKS"),
    }


def load_dotenv_if_present() -> None:
    """Load a .env file from the current directory if python-dotenv is installed."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv()

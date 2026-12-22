"""Diagnose one response: is it a HUMAN (PerimeterX) block, and what to do.

    python examples/diagnose_response.py --fixture px_block_html_captured   # offline
    python examples/diagnose_response.py https://example.com/page          # one request
    python examples/diagnose_response.py --json https://example.com/page   # ask for JSON
    python examples/diagnose_response.py --proxy https://example.com/page

Without --proxy the request goes out directly. With --proxy it uses the proxy
in .env (the first IPRoyal mobile proxy, residential, or PROXY_URL). --json
sends Accept: application/json, so a HUMAN block comes back as JSON.
"""

import argparse
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import px_diagnose as px  # noqa: E402
from px_client import DEFAULT_HEADERS, pool_from_env  # noqa: E402
from proxy_config import load_dotenv_if_present  # noqa: E402


def from_fixture(name: str):
    base = os.path.join(ROOT, "tests", "fixtures", name)
    with open(base + ".json", encoding="utf-8") as fh:
        meta = json.load(fh)
    with open(base + ".body", encoding="utf-8") as fh:
        return meta["status"], meta["headers"], fh.read()


def from_url(url: str, use_proxy: bool, want_json: bool):
    import requests

    proxies = None
    if use_proxy:
        load_dotenv_if_present()
        proxy_url = pool_from_env(dict(os.environ)).current()
        proxies = {"http": proxy_url, "https": proxy_url}
    headers = dict(DEFAULT_HEADERS)
    if want_json:
        headers["Accept"] = "application/json"
    r = requests.get(url, headers=headers, proxies=proxies, timeout=30)
    return r.status_code, dict(r.headers), r.text


def print_diagnosis(d: px.Diagnosis) -> None:
    print("Case:        ", d.kind)
    print("HTTP status: ", d.status)
    print("HUMAN:       ", "yes" if d.human else "no sign of it")
    if d.action:
        print("Action:      ", d.action)
    if d.app_id:
        print("App ID:      ", d.app_id)
    if d.uuid:
        print("Reference ID:", d.uuid)
    if d.retry_after is not None:
        print("Retry after: ", f"{d.retry_after:g}s")
    if d.signals:
        print("Signals:")
        for line in d.signals:
            print("  -", line)
    if d.advice:
        print("What to do:")
        for line in d.advice:
            print("  -", line)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", nargs="?", help="URL to request once")
    parser.add_argument("--fixture", help="classify a saved fixture from tests/fixtures instead")
    parser.add_argument("--proxy", action="store_true", help="send the request through the proxy in .env")
    parser.add_argument("--json", action="store_true", help="send Accept: application/json")
    args = parser.parse_args()
    if args.fixture:
        status, headers, body = from_fixture(args.fixture)
    elif args.url:
        status, headers, body = from_url(args.url, args.proxy, args.json)
    else:
        parser.error("give a URL or --fixture NAME")
    print_diagnosis(px.classify(status, headers, body))


if __name__ == "__main__":
    main()

"""See each fix run without a proxy account or network access.

    python examples/offline_demo.py

A scripted transport replays the saved responses from tests/fixtures (two of
them real HUMAN block responses), and waits are printed instead of slept.
"""

import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from px_client import BlockAwareClient, MobilePool, RateLimiter, SimpleResponse  # noqa: E402

OK = (200, {"Content-Type": "text/html"}, "<p>Product list</p>")


def fixture(name):
    base = os.path.join(ROOT, "tests", "fixtures", name)
    with open(base + ".json", encoding="utf-8") as fh:
        meta = json.load(fh)
    with open(base + ".body", encoding="utf-8") as fh:
        return meta["status"], meta["headers"], fh.read()


class Replay:
    def __init__(self, *responses):
        self.responses = list(responses)

    def send(self, method, url, *, headers, proxy_url, timeout):
        status, headers_out, body = self.responses.pop(0)
        return SimpleResponse(status, dict(headers_out), body)


class PrintRotator:
    def rotate(self, index):
        print(f"  (would ask IPRoyal for a new IP on port {index + 1})")
        return 200


def run(title, responses, **kwargs):
    print(f"\n== {title}")
    log = lambda line: print("  " + line)  # noqa: E731
    pool = MobilePool(["http://demo:demo@gb.4g.iproyal.com:7001",
                       "http://demo:demo@gb.4g.iproyal.com:7002"], rotator=PrintRotator(), log=log)
    client = BlockAwareClient(
        pool,
        transport=Replay(*responses),
        limiter=RateLimiter(0.0, sleep=lambda s: None),
        sleep=lambda s: print(f"  (would wait {s:g}s)"),
        log=log,
        **kwargs,
    )
    result = client.get("https://example.com/")
    print("  result:", result.diagnosis.summary())
    if not result.ok:
        print("  report:", json.dumps(result.report()))


def main() -> None:
    run("HUMAN block page: back off, next mobile port, then OK", [fixture("px_block_html_captured"), OK])
    run("Two HUMAN blocks in a row: stop and report",
        [fixture("px_block_json_captured"), fixture("px_block_html_captured")])
    run("429 with Retry-After: wait, slow down, new IP", [fixture("rate_limit_429_plain_minimal"), OK])
    run("HUMAN's rate limit page (429)", [fixture("px_ratelimit_429_minimal"), OK])
    run("403 with no HUMAN marker: one new IP, then stop",
        [fixture("forbidden_403_plain_minimal"), fixture("forbidden_403_plain_minimal")])


if __name__ == "__main__":
    main()

"""Fetch URLs and apply the fix for each response as it comes.

    python examples/fetch_with_fixes.py https://example.com/a https://example.com/b
    python examples/fetch_with_fixes.py --httpx --max-blocks 1 https://example.com/a

Proxies come from .env: IPRoyal mobile proxies (with optional IP rotation),
residential proxies, or a single PROXY_URL. Each step is printed as it
happens, and a short report is printed for each URL.

Only send requests a site's terms allow. A block or a 429 means the site wants
fewer requests from you: this client waits, slows down and stops after
--max-blocks blocks on one URL.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from px_client import (  # noqa: E402
    BlockAwareClient,
    HttpxTransport,
    RateLimiter,
    RequestsTransport,
    pool_from_env,
)
from proxy_config import load_dotenv_if_present  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("urls", nargs="+")
    parser.add_argument("--httpx", action="store_true", help="use HTTPX instead of Requests")
    parser.add_argument("--gap", type=float, default=3.0, help="seconds between requests (default 3)")
    parser.add_argument("--max-blocks", type=int, default=2,
                        help="stop after this many HUMAN blocks on one URL (default 2)")
    args = parser.parse_args()

    load_dotenv_if_present()
    log = lambda line: print("  " + line)  # noqa: E731
    pool = pool_from_env(dict(os.environ), log=log)  # log= goes to the mobile pool's rotation steps
    print(f"IP type: {pool.label}")

    client = BlockAwareClient(
        pool,
        transport=HttpxTransport() if args.httpx else RequestsTransport(),
        limiter=RateLimiter(args.gap),
        max_blocks=args.max_blocks,
        log=log,
    )
    try:
        for url in args.urls:
            print(url)
            result = client.get(url)
            if result.ok:
                print(f"  done: HTTP {result.diagnosis.status}, {len(result.response.text)} characters")
            else:
                print("  not fixed:", json.dumps(result.report(), indent=2))
    finally:
        client.close()


if __name__ == "__main__":
    main()

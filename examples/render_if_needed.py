"""Fetch a page, and use a browser only if its content needs JavaScript.

    python examples/render_if_needed.py https://example.com/products "Product list"

The HTTP client goes first. If the response is a normal page but the text you
name isn't in it, Playwright loads the same URL through the same proxy and the
rendered page is checked again. A HUMAN block page is reported and never sent
to the browser.

Needs: pip install -r requirements-browser.txt, then
python -m playwright install chromium.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from px_browser import fetch_or_render  # noqa: E402
from px_client import BlockAwareClient, RateLimiter, pool_from_env  # noqa: E402
from proxy_config import load_dotenv_if_present  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url")
    parser.add_argument("expect_text", help="text the page shows once its content is there")
    args = parser.parse_args()

    load_dotenv_if_present()
    log = lambda line: print("  " + line)  # noqa: E731
    client = BlockAwareClient(pool_from_env(dict(os.environ), log=log), limiter=RateLimiter(3.0), log=log)
    try:
        result = fetch_or_render(client, args.url, args.expect_text, log=log)
    finally:
        client.close()
    found = args.expect_text in result.response.text
    print("found" if found else "not found", json.dumps(result.report(), indent=2))


if __name__ == "__main__":
    main()

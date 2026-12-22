import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "examples"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mock_proxy import MockProxy  # noqa: E402

# A plain-HTTP target, so clients send the request to the proxy as-is
# instead of opening a CONNECT tunnel. The mock proxy answers it itself.
TARGET_URL = "http://example.test/page"


def load_fixture(name: str):
    """Return (status, headers, body) for tests/fixtures/<name>.json + .body."""
    with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as fh:
        meta = json.load(fh)
    with open(os.path.join(FIXTURES, name + ".body"), encoding="utf-8") as fh:
        body = fh.read()
    return meta["status"], meta["headers"], body


def fixture_names():
    return sorted(name[:-5] for name in os.listdir(FIXTURES) if name.endswith(".json"))


@pytest.fixture
def mock_proxy():
    with MockProxy() as proxy:
        yield proxy

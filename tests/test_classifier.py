"""The classifier on every fixture, plus edge cases built in the test."""

import base64
import json
from datetime import datetime, timezone

import pytest

import px_diagnose as px
from conftest import fixture_names, load_fixture

EXPECTED = {
    # name: (kind, human, action, body_format)
    "px_block_html_captured": (px.PX_BLOCK, True, "captcha", "html"),
    "px_block_json_captured": (px.PX_BLOCK, True, "captcha", "json"),
    "px_block_html_action_b_minimal": (px.PX_BLOCK, True, "block", "html"),
    "px_mobile_json_minimal": (px.PX_BLOCK, True, "captcha", "mobile_json"),
    "px_ratelimit_429_minimal": (px.RATE_LIMITED, True, "rate_limit", "html"),
    "rate_limit_429_plain_minimal": (px.RATE_LIMITED, False, None, "text"),
    "forbidden_403_plain_minimal": (px.FORBIDDEN, False, None, "html"),
    "ok_200_minimal": (px.OK, False, None, "html"),
    "ok_200_human_sensor_minimal": (px.OK, True, None, "html"),
    "js_shell_200_minimal": (px.OK, False, None, "html"),
    "server_error_503_minimal": (px.SERVER_ERROR, False, None, "text"),
}


def test_every_fixture_has_an_expectation():
    assert set(fixture_names()) == set(EXPECTED)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_fixture(name):
    status, headers, body = load_fixture(name)
    d = px.classify(status, headers, body)
    kind, human, action, body_format = EXPECTED[name]
    assert d.kind == kind
    assert d.human is human
    assert d.action == action
    assert d.body_format == body_format
    assert d.advice == px.ADVICE.get(kind, [])


def test_real_html_capture_details():
    d = px.classify(*load_fixture("px_block_html_captured"))
    assert d.app_id == "PXHYx10rg3"
    assert d.uuid == "64b53835-fadb-11f1-a0c0-f3b859f8b746"
    assert d.vid is None  # empty on a first visit
    assert any("X-Px-Blocked" in s for s in d.signals)
    assert any("title" in s for s in d.signals)
    assert "reference ID 64b53835" in d.summary()


def test_real_json_capture_details():
    d = px.classify(*load_fixture("px_block_json_captured"))
    assert d.app_id == "PXHYx10rg3"
    assert d.uuid == "69c21806-fadb-11f1-b2cc-91235c657047"
    assert any("ABR" in s for s in d.signals)


def test_html_capture_without_x_px_blocked_is_still_a_block():
    status, headers, body = load_fixture("px_block_html_captured")
    headers = {k: v for k, v in headers.items() if k != "X-Px-Blocked"}
    assert px.classify(status, headers, body).kind == px.PX_BLOCK


def test_x_px_blocked_alone_is_not_a_block():
    d = px.classify(403, {"X-Px-Blocked": "1"}, "Forbidden")
    assert d.kind == px.FORBIDDEN
    assert d.human is False


def test_block_json_with_status_200_still_counts():
    _, headers, body = load_fixture("px_block_json_captured")
    assert px.classify(200, headers, body).kind == px.PX_BLOCK


def test_block_json_with_rate_limit_action():
    data = {"appId": "PXexample1", "uuid": "u-1", "vid": "",
            "blockScript": "/example1/captcha/captcha.js?a=r&u=u-1&v=&m=0"}
    d = px.classify(403, {"Content-Type": "application/json"}, json.dumps(data))
    assert d.kind == px.RATE_LIMITED
    assert d.action == "rate_limit"


def test_unknown_action_code_is_kept_as_is():
    data = {"appId": "PXexample1", "uuid": "u-1", "blockScript": "/x/captcha/captcha.js?a=z"}
    d = px.classify(403, {}, json.dumps(data))
    assert d.kind == px.PX_BLOCK
    assert d.action == "z"


def test_px_captcha_div_on_a_normal_page_is_not_a_block():
    body = '<html><body><div id="px-captcha"></div><p>Product list</p></body></html>'
    d = px.classify(200, {"Content-Type": "text/html"}, body)
    assert d.kind == px.OK
    assert d.human is True


def test_captcha_script_without_uuid_is_not_a_block():
    body = "<script src='//captcha.px-cdn.net/PXexample1/captcha.js?a=c'></script>"
    d = px.classify(403, {"Content-Type": "text/html"}, body)
    assert d.kind == px.FORBIDDEN
    assert d.human is True


def test_mobile_json_page_decodes_to_html():
    _, _, body = load_fixture("px_mobile_json_minimal")
    page = base64.b64decode(json.loads(body)["page"]).decode()
    assert "Access to this page has been denied" in page


@pytest.mark.parametrize("body", ["[1, 2]", "{not json", '{"appId": "x"}', ""])
def test_json_that_isnt_a_block(body):
    assert px.classify(403, {"Content-Type": "application/json"}, body).kind == px.FORBIDDEN


def test_pxhd_among_several_cookies():
    d = px.classify(200, {"Set-Cookie": "session=1; Path=/, _pxhd=abc; Path=/"}, "ok")
    assert d.human is True
    assert d.kind == px.OK


def test_other_status_codes():
    assert px.classify(404, {}, "").kind == px.OTHER_ERROR
    assert px.classify(500, {}, "").kind == px.SERVER_ERROR
    assert px.classify(301, {}, "").kind == px.OK


def test_is_human_block():
    assert px.is_human_block(*load_fixture("px_block_html_captured"))
    assert not px.is_human_block(*load_fixture("ok_200_human_sensor_minimal"))


def test_retry_after_seconds_and_date():
    assert px.parse_retry_after("12") == 12.0
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    assert px.parse_retry_after("Fri, 18 Dec 2026 12:00:30 GMT", now=now) == 30.0
    assert px.parse_retry_after("Fri, 18 Dec 2026 11:00:00 GMT", now=now) == 0.0
    assert px.parse_retry_after("soon") is None
    assert px.parse_retry_after(None) is None


def test_header_names_are_case_insensitive():
    status, headers, body = load_fixture("rate_limit_429_plain_minimal")
    d = px.classify(status, {k.lower(): v for k, v in headers.items()}, body)
    assert d.retry_after == 12.0

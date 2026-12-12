"""Offline report boundaries, including malformed inputs and literal source text."""

import json
import re
from hashlib import sha256

import pytest

from novatriage_minion.models import NovaTriageReport, SolidityAuditResult
from novatriage_minion.reports import (
    ASSETS,
    ReportError,
    json_report,
    parse_report,
    render_report,
)


def sample(name: str) -> bytes:
    return (ASSETS / f"{name}.json").read_bytes()


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b"", "Empty input"),
        (b"\xef\xbb\xbf \r\n", "Empty input"),
        (b"\xff", "UTF-8"),
        (b'{\n"target":}', "line 2, column 10"),
        (b"{}{}", "Invalid JSON"),
        (b'{"report":null}', "Invalid report"),
        (b'{"report":{"a":1,"a":2}}', "Duplicate JSON key"),
        (b'{"n":1e400}', "finite numbers"),
        (b'{"n":NaN}', "finite numbers"),
        (rb'{"name":"\ud800"}', "valid Unicode"),
        (b"[]", "Expected a triage report"),
        (b'{"findings":[]}', "Expected a triage report"),
        (b'{"target_name":"x"}', "overall_risk_score"),
    ],
)
def test_reject_invalid_input(raw, reason):
    with pytest.raises(ReportError, match=reason):
        parse_report(raw)


@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("lines_scanned", 0, "No lines were scanned"),
        ("lines_scanned", True, "lines_scanned"),
        ("contract_label", "  ", "cannot be blank"),
        ("finding_count", 2, "does not match"),
        ("risk_score", -1, "risk_score"),
        ("risk_score", 101, "risk_score"),
        ("risk_score", "55", "risk_score"),
        ("risk_tier", "OK", "risk_tier"),
    ],
)
def test_scan_boundaries(key, value, reason):
    scan = json.loads(sample("handoff"))["solidity_audit"]
    scan[key] = value
    with pytest.raises(ReportError, match=reason):
        parse_report(json.dumps(scan).encode())


@pytest.mark.parametrize(
    ("key", "value"),
    [("line", 0), ("line", 219), ("line", 1.5), ("severity", "??"), ("title", "  "), ("rule_id", "")],
)
def test_bad_finding_identifies_row(key, value):
    raw = json.loads(sample("handoff"))
    raw["solidity_audit"]["findings"][1][key] = value
    with pytest.raises(ReportError, match=r"findings\.1"):
        parse_report(json.dumps(raw).encode())


def test_wrapped_audit_and_artifact_are_identical_without_session_metadata():
    original = sample("handoff")
    envelope = {
        "report": json.loads(original),
        "session_id": "private-session",
        "diagnostics": {"foo": 1},
    }
    report = parse_report(b"\xef\xbb\xbf" + json.dumps(envelope).encode())
    assert isinstance(report, NovaTriageReport)
    assert report.overall_risk_score == 55
    for fmt in ("json", "markdown", "html"):
        result = render_report(report, fmt)
        assert result == render_report(parse_report(original), fmt)
        assert "private-session" not in result
    assert parse_report(json_report(report).encode()) == report


def test_scan_only_does_not_gain_workflow_claims():
    report = parse_report(sample("quiet"))
    assert isinstance(report, SolidityAuditResult)
    assert json.loads(json_report(report)) == json.loads(sample("quiet"))
    md = render_report(report, "markdown")
    assert "SCAN ONLY" in md and "CLEAR" not in md
    assert "No findings were recorded" in md
    assert "36 lines" in md and "0/100" in md


def test_partial_preflight_distinguishes_zero_and_missing():
    raw = json.loads(sample("partial"))
    md = render_report(parse_report(json.dumps(raw).encode()), "markdown")
    assert "MANUAL_REVIEW" in md and "USD 0.00" in md
    assert "Missing evidence" in md and "GoPlus request timed out" in md
    assert "200 / —" in md and "No response to the x402 challenge" in md
    raw["token_preflight"] = raw["x402_probe"] = None
    md = render_report(parse_report(json.dumps(raw).encode()), "markdown")
    assert "USD 0.00" not in md
    assert "No token preflight recorded" in md and "No x402 response recorded" in md


def test_special_text_reopens_in_html_json_and_markdown_in_source_order():
    raw = json.loads(sample("handoff"))
    raw["target_name"] = "QA | 复核 <b>六月</b>"
    finding = raw["solidity_audit"]["findings"][0]
    finding["line"] = 1
    raw["solidity_audit"]["findings"][-1]["line"] = 218
    finding["snippet"] = "  <think>\n\n    ```\n</script><b>end</b>"
    finding["remediation"] = "[fake link](test) <aside>"
    report = parse_report(json.dumps(raw).encode())
    md = render_report(report, "markdown")
    assert "复核 &lt;b&gt;六月&lt;/b&gt;" in md
    assert r"\[fake link\]" in md and "<aside>" not in md
    assert "````text\n" + finding["snippet"] + "\n````\n" in md
    assert md.index("L1 ·") < md.index("L72 ·") < md.index("L218 ·")
    page = render_report(report, "html")
    assert "</script><b>end</b>" not in page
    payload = json.loads(re.search(r'id="data">(.*?)</script>', page, re.DOTALL)[1])
    assert payload["markdown"] == md
    assert payload["json"] == json_report(report)
    assert json.loads(payload["json"])["solidity_audit"] == raw["solidity_audit"]
    assert payload["id"] == sha256(payload["json"].encode()).hexdigest()
    assert payload["view"]["score"] == 55
    assert payload["view"]["verdict"] == "MANUAL_REVIEW"

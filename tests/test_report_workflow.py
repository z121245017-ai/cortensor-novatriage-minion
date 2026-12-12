"""Policy transitions and per-run artifact receipts, using local fixtures only."""

import json
import logging
from pathlib import Path

import pytest

from novatriage_minion import tools
from novatriage_minion.agent import run_novatriage_workflow
from novatriage_minion.cli import main
from novatriage_minion.local_model import _parse_kv_hints, format_hints
from novatriage_minion.models import (
    SubagentDelegationSummary,
    TokenPreflightResult,
    X402ProbeResult,
)
from novatriage_minion.policy import NovaTriageApprovalGate
from novatriage_minion.reports import ASSETS, ReportError, parse_report
from novatriage_minion.tools import ReportArtifact, report_writer


@pytest.mark.parametrize("allow_handoffs", [True, False])
@pytest.mark.parametrize("allow_write", [True, False])
def test_approval_sequences_are_isolated(allow_handoffs, allow_write):
    gate = NovaTriageApprovalGate(
        allow_report_write=allow_write, allow_read_only_handoffs=allow_handoffs
    )
    steps = [
        ("unknown", False),
        ("transfer_to_solidity_auditor_minion", allow_handoffs),
        ("publish_emergency_freeze_notice", False),
        (" write_triage_report ", allow_write),
        ("transfer_to_recon_minion", allow_handoffs),
        ("write_triage_report", False),
        ("", False),
    ]
    for index, (name, expected) in enumerate(steps):
        assert gate(name, {}, str(index)) is expected
    assert [(d.approval_id, d.tool_name, d.decision) for d in gate.decisions] == [
        (str(i), name.strip(), "approved" if allowed else "denied")
        for i, (name, allowed) in enumerate(steps)
    ]
    assert gate.decisions[5].reason == (
        "single_use_write_already_consumed" if allow_write else "write_triage_report_denied_by_policy"
    )
    assert NovaTriageApprovalGate(allow_report_write=True)("write_triage_report", {}, "3")


def test_report_artifact_validates_path_and_detects_later_changes(tmp_path):
    path = tmp_path / "release.json"
    path.write_bytes(b"old")
    artifact = ReportArtifact(path, SubagentDelegationSummary(agent_name="local", role="QA"))
    write = report_writer(artifact)
    source = (ASSETS / "handoff.json").read_bytes()
    report = parse_report(source)
    assert artifact.receipt(report) is None
    with pytest.raises(ReportError, match="output path"):
        write(str(tmp_path / "other.json"), source.decode())
    with pytest.raises(ReportError, match="complete triage report"):
        write(str(path), (ASSETS / "quiet.json").read_text(encoding="utf-8"))
    with pytest.raises(ReportError, match="Invalid JSON"):
        write(str(path), "{")
    assert not artifact.written and path.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [path]
    receipt = write(str(path), source.decode())
    assert receipt["bytes"] == len(path.read_bytes())
    artifact.include_check(report)
    artifact.include_check(report)
    assert [d.agent_name for d in report.delegations] == ["Release desk", "local"]
    assert artifact.receipt(report) == str(path)
    path.write_bytes(b"other contents")
    with pytest.raises(ReportError, match="differs"):
        artifact.receipt(report)


def test_local_audit_envelope_roundtrip_then_write_disabled(tmp_path, monkeypatch, capsys):
    """Use the real loopback provider. Only the two third-party data sources are replaced."""
    calls = []

    def token_snapshot(address, *, chain_id):
        calls.append("token")
        return TokenPreflightResult(
            token_address=address,
            chain_id=chain_id,
            dexscreener_ok=False,
            goplus_ok=False,
            errors=["offline fixture"],
        )

    def service_snapshot(**kwargs):
        calls.append("service")
        return X402ProbeResult(base_url="https://example.invalid", challenge_error="no receipt")

    monkeypatch.setattr(tools, "fetch_token_preflight", token_snapshot)
    monkeypatch.setattr(tools, "probe_x402_service", service_snapshot)
    fixture = Path(__file__).resolve().parents[1] / "samples" / "SafeTreasury.sol"
    contract = tmp_path / "六月 交接, QA.sol"
    contract.write_bytes(fixture.read_bytes())
    workspace = tmp_path / "review 02; 交接"
    previous = logging.root.manager.disable
    assert main(["audit", "--contract", str(contract), "--workspace", str(workspace), "--json"]) == 0
    assert logging.root.manager.disable == previous
    first = capsys.readouterr().out
    envelope = json.loads(first)
    assert envelope["report"]["target_name"] == contract.name
    assert calls == ["token", "service"]
    assert [d["decision"] for d in envelope["approval_decisions"]] == ["approved"] * 3
    assert len(envelope["report"]["delegations"]) == 3
    path = Path(envelope["written_report_path"])
    original = path.read_bytes()
    assert json.loads(original) == envelope["report"]
    incoming = tmp_path / "audit.json"
    incoming.write_text(first, encoding="utf-8")
    assert main(["report", str(incoming), "-f", "json"]) == 0
    assert capsys.readouterr().out.encode() == original
    assert main(["report", str(path)]) == 0
    summary = capsys.readouterr().out
    assert "offline fixture" in summary and "no receipt" in summary
    assert calls == ["token", "service"]

    second = run_novatriage_workflow(
        workspace_dir=workspace,
        contract_path=contract,
        allow_report_write=False,
        run_bounded_subagent_check=False,
        run_followup=False,
        schedule_watchlist=False,
    )
    assert second.report.memory_hits
    assert second.written_report_path is None
    assert len(second.report.delegations) == 2
    assert all(d["tool_name"] != "write_triage_report" for d in second.approval_decisions)
    assert path.read_bytes() == original


def test_local_hint_roundtrip_and_legacy_fields():
    fields = {
        "target_name": '编号 42, "复审".sol',
        "output_path": r"C:\work files\June; output_path=two.json",
        "empty": "",
    }
    assert _parse_kv_hints("Triage " + format_hints(**fields)) == fields
    assert _parse_kv_hints("Run target_name=a.sol, chain_id=base;") == {
        "target_name": "a.sol",
        "chain_id": "base",
    }

"""Read and present existing NovaTriage results without starting a workflow."""

from __future__ import annotations

import html
import json
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from pydantic import ValidationError

from .models import NovaTriageReport, SolidityAuditResult

Report = NovaTriageReport | SolidityAuditResult
ASSETS = files(__package__) / "report_assets"
SAMPLES = ("handoff", "partial", "quiet")
FORMATS = {".md": "markdown", ".markdown": "markdown", ".json": "json", ".html": "html"}


class ReportError(ValueError):
    """An actionable report input or output error."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReportError("Duplicate JSON key. Supply one value per field.")
        result[key] = value
    return result


def parse_report(raw: bytes) -> Report:
    """Accept an audit artifact, the CLI envelope, or a scan. Never infer a verdict."""
    try:
        text = raw.decode("utf-8-sig")
        if not text.strip():
            raise ReportError("Empty input. Supply a saved report or try --sample handoff.")
        data = json.loads(text, object_pairs_hook=_unique_object)
        # Reject NaN, overflowing exponents and unpaired surrogates before any output.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except ReportError:
        raise
    except json.JSONDecodeError as exc:
        raise ReportError(f"Invalid JSON at line {exc.lineno}, column {exc.colno}.") from exc
    except (ValueError, RecursionError) as exc:
        raise ReportError("Expected UTF-8 JSON with finite numbers and valid Unicode.") from exc

    if isinstance(data, dict) and "report" in data:
        data = data["report"]
        model = NovaTriageReport
    elif isinstance(data, dict) and ("solidity_audit" in data or "target_name" in data):
        model = NovaTriageReport
    elif isinstance(data, dict) and "contract_label" in data:
        model = SolidityAuditResult
    else:
        raise ReportError("Expected a triage report, audit --json output, or scan-sol JSON.")

    try:
        result = model.model_validate(data, strict=True)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        field = ".".join(map(str, error["loc"])) or "report"
        raise ReportError(f"Invalid {field}. {error['msg']}.") from exc

    audit = audit_of(result)
    if not audit.contract_label.strip() or (
        isinstance(result, NovaTriageReport) and not result.target_name.strip()
    ):
        raise ReportError("Target and contract names cannot be blank.")
    if audit.lines_scanned <= 0:
        raise ReportError("No lines were scanned. A missing scan cannot serve as a clean report.")
    if audit.finding_count != len(audit.findings):
        raise ReportError("finding_count does not match the findings list.")
    for index, finding in enumerate(audit.findings):
        if not 1 <= finding.line <= audit.lines_scanned:
            raise ReportError(f"findings.{index}.line is outside the scanned file.")
        if not finding.rule_id.strip() or not finding.title.strip():
            raise ReportError(f"findings.{index} needs a rule ID and title.")
    return result


def audit_of(report: Report) -> SolidityAuditResult:
    return report.solidity_audit if isinstance(report, NovaTriageReport) else report


def json_report(report: Report) -> str:
    return (
        json.dumps(
            report.model_dump(mode="json"), ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2
        )
        + "\n"
    )


@dataclass(frozen=True)
class Overview:
    target: str
    score: int
    tier: str
    verdict: str
    summary: str
    evidence: list[tuple[str, str]]
    gaps: list[str]


def overview(report: Report) -> Overview:
    audit = audit_of(report)
    evidence = [
        ("Source", audit.contract_label),
        ("Scanned", f"{audit.lines_scanned:,} lines"),
        ("Static score", f"{audit.risk_score}/100 · {audit.risk_tier}"),
    ]
    if isinstance(report, SolidityAuditResult):
        return Overview(
            audit.contract_label,
            audit.risk_score,
            audit.risk_tier,
            "SCAN ONLY",
            "Static results only. No workflow verdict or external checks are included.",
            evidence,
            [],
        )

    gaps = []
    token = report.token_preflight
    if token is None:
        gaps.append("No token preflight recorded.")
    else:
        evidence.append(("Token", f"{token.symbol or token.token_address} · {token.chain_id}"))
        for name, ok in (("DexScreener", token.dexscreener_ok), ("GoPlus", token.goplus_ok)):
            evidence.append((name, "Responded" if ok else "Unavailable"))
            if not ok:
                gaps.append(f"{name} did not return a usable response.")
        if token.liquidity_usd is not None:
            evidence.append(("Liquidity", f"USD {token.liquidity_usd:,.2f}"))
        gaps.extend(token.errors)
    probe = report.x402_probe
    if probe is None:
        gaps.append("No x402 response recorded.")
    else:
        statuses = (probe.discovery_status, probe.challenge_status)
        evidence.append(("x402 HTTP", " / ".join(str(s) if s is not None else "—" for s in statuses)))
        if probe.challenge_error:
            gaps.append(probe.challenge_error)
        elif statuses != (200, 402):
            gaps.append("Incomplete x402 discovery or challenge response.")
    evidence.append(("Delegations", str(len(report.delegations))))
    return Overview(
        report.target_name,
        report.overall_risk_score,
        report.overall_risk_tier,
        report.recommendation,
        report.executive_summary,
        evidence,
        gaps,
    )


def _inline(value: str) -> str:
    # Keep untrusted report text out of Markdown links, headings and raw HTML.
    plain = html.escape(" ".join(value.split()), quote=False)
    return re.sub(r"([\\*_{}\[\]()#|~`])", r"\\\1", plain)


def markdown_report(report: Report, view: Overview) -> str:
    audit = audit_of(report)
    lines = [
        f"# {_inline(view.target)}",
        "",
        f"**{view.verdict}** · {view.tier} · {view.score}/100",
        "",
        _inline(view.summary),
        "",
    ]
    if view.gaps:
        lines.extend(["## Missing evidence", ""])
        lines.extend(f"- {_inline(gap)}" for gap in view.gaps)
        lines.append("")
    lines.extend(["## Recorded checks", ""])
    lines.extend(f"- **{key}** · {_inline(value)}" for key, value in view.evidence)
    lines.extend(["", f"## Findings ({audit.finding_count})", ""])
    if not audit.findings:
        lines.append("No findings were recorded in this scan.")
    for index, item in enumerate(audit.findings, 1):
        lines.extend(
            [
                f"### {index}. {_inline(item.title)}",
                "",
                f"**{item.severity}** · L{item.line} · {_inline(item.rule_id)}",
                "",
            ]
        )
        if item.snippet:
            longest = max((len(run) for run in re.findall(r"`+", item.snippet)), default=0)
            fence = "`" * max(3, longest + 1)
            lines.extend([fence + "text", item.snippet, fence, ""])
        lines.extend([_inline(item.remediation), ""])
    if isinstance(report, NovaTriageReport) and report.delegations:
        lines.extend(["", "## Delegations", ""])
        for step in report.delegations:
            lines.append(
                f"- {_inline(step.agent_name)} · {_inline(step.run_state)} · {_inline(step.summary)}"
            )
    return "\n".join(lines).rstrip() + "\n"


def render_report(report: Report, fmt: str) -> str:
    if fmt == "json":
        return json_report(report)
    view = overview(report)
    markdown = markdown_report(report, view)
    if fmt == "markdown":
        return markdown
    if fmt != "html":
        raise ReportError("Use markdown, json or html.")
    canonical = json_report(report)
    payload = {
        "view": asdict(view),
        "id": sha256(canonical.encode()).hexdigest(),
        "json": canonical,
        "markdown": markdown,
    }
    # A literal '<' can close even an application/json script element.
    encoded = json.dumps(payload, ensure_ascii=False).replace("<", r"\u003c")
    template = (ASSETS / "review.html").read_text(encoding="utf-8")
    template = template.replace(
        "__NOVATRIAGE_STYLE__", (ASSETS / "review.css").read_text(encoding="utf-8")
    )
    template = template.replace(
        "__NOVATRIAGE_SCRIPT__", (ASSETS / "review.js").read_text(encoding="utf-8")
    )
    return template.replace("__NOVATRIAGE_DATA__", encoded)


def output_format(fmt: str | None, output: Path | None) -> str:
    if output is None:
        return fmt or "markdown"
    inferred = FORMATS.get(output.suffix.lower())
    if fmt and inferred and fmt != inferred:
        raise ReportError("The output extension conflicts with --format.")
    if not fmt and not inferred:
        raise ReportError("Use a .md, .json or .html extension, or set --format.")
    return fmt or inferred


def save_report(path: Path, content: str, *, replace: bool = False) -> None:
    """Publish complete UTF-8 bytes. Only the approved workflow can replace an artifact."""
    with TemporaryDirectory(dir=path.parent) as staging:
        prepared = Path(staging) / "report"
        prepared.write_bytes(content.encode("utf-8"))
        if replace:
            prepared.replace(path)
        else:
            # Exclusive creation, including when two exports race for the same name.
            path.hardlink_to(prepared)

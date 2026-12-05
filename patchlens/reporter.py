from __future__ import annotations

from dataclasses import asdict, dataclass, field
import html
import json
import os
import shlex
from typing import Any, Literal, Mapping, Sequence

from patchlens import __version__
from patchlens.ast_signals import StructuralSignal
from patchlens.config import CustomRuleConfig
from patchlens.git_parser import ParsedDiff
from patchlens.heuristics import BUILTIN_RULES, HeuristicReport, RiskLevel, RuleMeta
from patchlens.llm_client import LLMReviewResult
from patchlens.metrics import DiffMetrics
from patchlens.providers import ProviderPreset
from patchlens.redactor import RedactionResult
from patchlens.splitter import CommitGroup
from patchlens.storage import HistoryRecord, HistoryStats

_ANSI_RESET = "\033[0m"
_ANSI_BOLD = "\033[1m"
_ANSI_DIM = "\033[2m"
_ANSI_RED = "\033[31m"
_ANSI_GREEN = "\033[32m"
_ANSI_YELLOW = "\033[33m"
_ANSI_CYAN = "\033[36m"

_SARIF_SCHEMA = (
    "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json"
)


@dataclass
class ReviewBundle:
    repo_path: str
    branch: str
    diff_target: str
    mode: str
    model: str
    created_at: str
    parsed_diff: ParsedDiff
    heuristics: HeuristicReport
    llm_review: LLMReviewResult | None
    risk_level: RiskLevel
    record_id: int | None = None
    metrics: DiffMetrics | None = None
    signals: list[StructuralSignal] = field(default_factory=list)
    baselined_count: int = 0
    redaction: RedactionResult | None = None


def compute_overall_risk(
    heuristics: HeuristicReport,
    llm_review: LLMReviewResult | None,
) -> RiskLevel:
    severities = [f.severity for f in heuristics.findings]
    if llm_review is not None:
        severities.extend(c.severity for c in llm_review.comments)

    high_count = sum(1 for s in severities if s == "high")
    medium_count = sum(1 for s in severities if s == "medium")
    low_count = sum(1 for s in severities if s == "low")

    if high_count >= 1 or medium_count >= 3:
        return "HIGH"
    if medium_count >= 1 or low_count >= 5:
        return "MEDIUM"
    return "LOW"


def _use_color(no_color: bool) -> bool:
    if no_color:
        return False
    if os.environ.get("NO_COLOR") is not None:
        return False
    return True


def _paint(text: str, code: str, enabled: bool) -> str:
    return f"{code}{text}{_ANSI_RESET}" if enabled else text


def _risk_color(risk: str) -> str:
    if risk == "HIGH":
        return _ANSI_RED
    if risk == "MEDIUM":
        return _ANSI_YELLOW
    return _ANSI_GREEN


def _severity_color(severity: str) -> str:
    val = severity.lower()
    if val == "high":
        return _ANSI_RED
    if val == "medium":
        return _ANSI_YELLOW
    return _ANSI_CYAN


def _format_location(file_path: str, line: int | None) -> str:
    return f"{file_path}:{line}" if line is not None else file_path


def _metrics_dict(metrics: DiffMetrics | None) -> dict[str, Any] | None:
    if metrics is None:
        return None
    return {
        "source_files": metrics.source_files,
        "test_files": metrics.test_files,
        "doc_files": metrics.doc_files,
        "binary_files": metrics.binary_files,
        "branch_delta": metrics.branch_delta,
        "languages": metrics.languages,
        "hotspots": [
            {
                "path": h.path,
                "language": h.language,
                "status": h.status,
                "additions": h.additions,
                "deletions": h.deletions,
                "branch_delta": h.branch_delta,
            }
            for h in metrics.hotspots
        ],
    }


def _bundle_to_dict(bundle: ReviewBundle) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "record_id": bundle.record_id,
        "created_at": bundle.created_at,
        "repo_path": bundle.repo_path,
        "branch": bundle.branch,
        "diff_target": bundle.diff_target,
        "mode": bundle.mode,
        "model": bundle.model,
        "risk_level": bundle.risk_level,
        "stats": {
            "files_changed": bundle.parsed_diff.file_count,
            "additions": bundle.parsed_diff.total_additions,
            "deletions": bundle.parsed_diff.total_deletions,
            "ignored_files": bundle.parsed_diff.ignored_files,
            "truncated": bundle.parsed_diff.truncated,
            "suppressed": bundle.heuristics.stats.get("suppressed", 0),
            "baselined": bundle.baselined_count,
            "redacted": bundle.redaction.count if bundle.redaction else 0,
        },
        "summary": bundle.llm_review.summary if bundle.llm_review else "",
        "heuristic_findings": [asdict(f) for f in bundle.heuristics.findings],
        "structural_signals": [asdict(s) for s in bundle.signals],
        "llm_comments": [asdict(c) for c in bundle.llm_review.comments] if bundle.llm_review else [],
    }
    if bundle.metrics is not None:
        payload["metrics"] = _metrics_dict(bundle.metrics)
    return payload


def _render_text(bundle: ReviewBundle, *, no_color: bool) -> str:
    color = _use_color(no_color)
    lines: list[str] = []

    title = _paint("patchlens review", _ANSI_BOLD, color)
    risk_badge = _paint(f"[{bundle.risk_level}]", _ANSI_BOLD + _risk_color(bundle.risk_level), color)
    lines.append(f"{title}  {risk_badge}")
    lines.append(
        _paint(
            f"Target: {bundle.diff_target} | Branch: {bundle.branch} | Mode: {bundle.mode}",
            _ANSI_DIM,
            color,
        )
    )
    lines.append(
        f"Diff: {bundle.parsed_diff.file_count} files, "
        f"+{bundle.parsed_diff.total_additions} / -{bundle.parsed_diff.total_deletions}"
    )

    if bundle.metrics is not None and bundle.metrics.languages:
        lang_summary = ", ".join(f"{k}({v})" for k, v in list(bundle.metrics.languages.items())[:5])
        lines.append(f"Languages: {lang_summary} | Branch delta: {bundle.metrics.branch_delta:+d}")

    suppressed = bundle.heuristics.stats.get("suppressed", 0)
    filter_parts: list[str] = []
    if bundle.parsed_diff.ignored_files:
        filter_parts.append(f"{len(bundle.parsed_diff.ignored_files)} ignored file(s)")
    if suppressed:
        filter_parts.append(f"{suppressed} suppressed")
    if bundle.baselined_count:
        filter_parts.append(f"{bundle.baselined_count} baselined")
    if bundle.redaction and bundle.redaction.count:
        filter_parts.append(f"{bundle.redaction.count} secret(s) redacted before upload")
    if filter_parts:
        lines.append("Filtered: " + ", ".join(filter_parts))

    if bundle.parsed_diff.truncated:
        lines.append(_paint("Note: diff was truncated at max_diff_chars.", _ANSI_YELLOW, color))

    if bundle.signals:
        lines.append("")
        lines.append(_paint("Structural signals:", _ANSI_BOLD, color))
        for sig in bundle.signals:
            tag = _paint(f"[{sig.severity.upper()}]", _ANSI_BOLD + _severity_color(sig.severity), color)
            loc = _format_location(sig.file_path, sig.line)
            lines.append(f"  {tag} {loc} ({sig.kind}) {sig.message}")

    lines.append("")
    lines.append(_paint("Static checks:", _ANSI_BOLD, color))
    if not bundle.heuristics.findings:
        lines.append("  No static risk patterns triggered.")
    else:
        for finding in bundle.heuristics.findings:
            tag = _paint(
                f"[{finding.severity.upper()}]",
                _ANSI_BOLD + _severity_color(finding.severity),
                color,
            )
            loc = _format_location(finding.file_path, finding.line)
            lines.append(f"  {tag} {loc} ({finding.rule_id}) {finding.message}")
            if finding.snippet:
                lines.append(_paint(f"    > {finding.snippet}", _ANSI_DIM, color))
            if finding.suggestion:
                lines.append(f"    fix: {finding.suggestion}")

    if bundle.llm_review is not None:
        lines.append("")
        lines.append(_paint(f"LLM review ({bundle.llm_review.model}):", _ANSI_BOLD, color))
        lines.append(f"  Summary: {bundle.llm_review.summary}")
        if bundle.llm_review.comments:
            for comment in bundle.llm_review.comments:
                tag = _paint(
                    f"[{comment.severity.upper()}]",
                    _ANSI_BOLD + _severity_color(comment.severity),
                    color,
                )
                loc = _format_location(comment.file_path, comment.line)
                conf_txt = f" ({int(comment.confidence * 100)}%)" if comment.confidence < 1.0 else ""
                lines.append(f"  {tag} {loc}{conf_txt} {comment.issue}")
                if comment.suggestion:
                    lines.append(f"    suggestion: {comment.suggestion}")
        else:
            lines.append("  No additional LLM comments.")

    if bundle.record_id is not None:
        lines.append("")
        lines.append(_paint(f"Saved as history #{bundle.record_id}", _ANSI_DIM, color))

    return "\n".join(lines)


def _render_markdown(bundle: ReviewBundle) -> str:
    lines: list[str] = [
        "# Patchlens Review Report",
        "",
        f"- **Risk Level:** `{bundle.risk_level}`",
        f"- **Target:** `{bundle.diff_target}`",
        f"- **Branch:** `{bundle.branch}`",
        f"- **Mode:** `{bundle.mode}`" + (f" (`{bundle.model}`)" if bundle.model else ""),
        (
            f"- **Diff Stats:** {bundle.parsed_diff.file_count} files, "
            f"+{bundle.parsed_diff.total_additions} / -{bundle.parsed_diff.total_deletions}"
        ),
        f"- **Created:** `{bundle.created_at}`",
    ]
    if bundle.record_id is not None:
        lines.append(f"- **History ID:** `#{bundle.record_id}`")
    if bundle.baselined_count:
        lines.append(f"- **Baselined Findings Skipped:** {bundle.baselined_count}")

    if bundle.metrics is not None and bundle.metrics.hotspots:
        lines.extend(["", "## Hotspots", ""])
        for h in bundle.metrics.hotspots[:5]:
            lines.append(
                f"- `{h.path}` ({h.language}, +{h.additions}/-{h.deletions}, branch delta {h.branch_delta:+d})"
            )

    if bundle.signals:
        lines.extend(["", "## Structural Signals", ""])
        for sig in bundle.signals:
            loc = _format_location(sig.file_path, sig.line)
            lines.append(f"- **[{sig.severity.upper()}]** `{loc}` (`{sig.kind}`): {sig.message}")

    lines.extend(["", "## Static Checks", ""])
    if not bundle.heuristics.findings:
        lines.append("No static risk patterns triggered.")
    else:
        for finding in bundle.heuristics.findings:
            loc = _format_location(finding.file_path, finding.line)
            lines.append(
                f"- **[{finding.severity.upper()}]** `{loc}` (`{finding.rule_id}`): {finding.message}"
            )
            if finding.suggestion:
                lines.append(f"  - Suggestion: {finding.suggestion}")

    if bundle.llm_review is not None:
        lines.extend(["", f"## AI Review ({bundle.llm_review.model})", ""])
        lines.append(bundle.llm_review.summary)
        lines.append("")
        if bundle.llm_review.comments:
            for comment in bundle.llm_review.comments:
                loc = _format_location(comment.file_path, comment.line)
                lines.append(f"- **[{comment.severity.upper()}]** `{loc}`: {comment.issue}")
                if comment.suggestion:
                    lines.append(f"  - Suggestion: {comment.suggestion}")
        else:
            lines.append("No additional AI comments.")

    return "\n".join(lines)


def _render_html(bundle: ReviewBundle) -> str:
    esc = html.escape
    risk_class = bundle.risk_level.lower()

    static_rows = []
    for f in bundle.heuristics.findings:
        loc = esc(_format_location(f.file_path, f.line))
        sev = esc(f.severity.upper())
        sev_cls = esc(f.severity.lower())
        snippet_html = f"<pre><code>{esc(f.snippet)}</code></pre>" if f.snippet else ""
        suggestion_html = f"<div class='hint'>Fix: {esc(f.suggestion)}</div>" if f.suggestion else ""
        static_rows.append(
            f"<li class='finding {sev_cls}'>"
            f"<span class='badge {sev_cls}'>{sev}</span> "
            f"<code>{loc}</code> <span class='rule'>({esc(f.rule_id)})</span> "
            f"{esc(f.message)}{snippet_html}{suggestion_html}</li>"
        )
    static_html = (
        f"<ul class='findings'>{''.join(static_rows)}</ul>"
        if static_rows
        else "<p class='muted'>No static risk patterns triggered.</p>"
    )

    signals_section = ""
    if bundle.signals:
        sig_rows = "".join(
            f"<li class='finding {esc(s.severity)}'>"
            f"<span class='badge {esc(s.severity)}'>{esc(s.severity.upper())}</span> "
            f"<code>{esc(_format_location(s.file_path, s.line))}</code> "
            f"<span class='rule'>({esc(s.kind)})</span> {esc(s.message)}</li>"
            for s in bundle.signals
        )
        signals_section = f"<section class='card'><h2>Structural Signals</h2><ul class='findings'>{sig_rows}</ul></section>"

    hotspot_section = ""
    if bundle.metrics is not None and bundle.metrics.hotspots:
        rows = "".join(
            f"<tr><td><code>{esc(h.path)}</code></td><td>{esc(h.language)}</td>"
            f"<td>+{h.additions}/-{h.deletions}</td><td>{h.branch_delta:+d}</td></tr>"
            for h in bundle.metrics.hotspots
        )
        hotspot_section = (
            "<section class='card'>"
            "<h2>Hotspots</h2>"
            "<table><thead><tr><th>File</th><th>Language</th><th>Churn</th><th>Branch Delta</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></section>"
        )

    if bundle.llm_review is not None:
        comment_rows = []
        for c in bundle.llm_review.comments:
            loc = esc(_format_location(c.file_path, c.line))
            sev = esc(c.severity.upper())
            sev_cls = esc(c.severity.lower())
            sugg = f"<div class='hint'>Suggestion: {esc(c.suggestion)}</div>" if c.suggestion else ""
            comment_rows.append(
                f"<li class='finding {sev_cls}'>"
                f"<span class='badge {sev_cls}'>{sev}</span> "
                f"<code>{loc}</code> {esc(c.issue)}{sugg}</li>"
            )
        comments_block = (
            f"<ul class='findings'>{''.join(comment_rows)}</ul>"
            if comment_rows
            else "<p class='muted'>No additional AI comments.</p>"
        )
        llm_section = (
            f"<section class='card'>"
            f"<h2>AI Review ({esc(bundle.llm_review.model)})</h2>"
            f"<p>{esc(bundle.llm_review.summary)}</p>"
            f"{comments_block}</section>"
        )
    else:
        llm_section = ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Patchlens Review Report</title>
<style>
  :root {{
    --bg: #0f1419;
    --card: #161d26;
    --border: #263140;
    --text: #e6edf3;
    --muted: #8b949e;
    --high: #f85149;
    --medium: #d29922;
    --low: #3fb950;
    --accent: #58a6ff;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 24px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
  }}
  .container {{ max-width: 960px; margin: 0 auto; }}
  header {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
    margin-bottom: 20px;
  }}
  h1 {{ margin: 0; font-size: 1.5rem; }}
  h2 {{ margin-top: 0; font-size: 1.15rem; }}
  .card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 16px 20px;
    margin-bottom: 16px;
  }}
  .meta-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
  }}
  .meta-label {{ font-size: 0.78rem; color: var(--muted); text-transform: uppercase; }}
  .meta-val {{ font-weight: 600; word-break: break-word; }}
  .badge {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 0.75rem;
    font-weight: 700;
    letter-spacing: 0.04em;
  }}
  .badge.high {{ background: rgba(248, 81, 73, 0.2); color: var(--high); border: 1px solid var(--high); }}
  .badge.medium {{ background: rgba(210, 153, 34, 0.2); color: var(--medium); border: 1px solid var(--medium); }}
  .badge.low {{ background: rgba(63, 185, 80, 0.2); color: var(--low); border: 1px solid var(--low); }}
  .findings {{ list-style: none; padding: 0; margin: 0; }}
  .finding {{
    padding: 10px 12px;
    border: 1px solid var(--border);
    border-radius: 6px;
    margin-bottom: 10px;
  }}
  .rule {{ color: var(--muted); font-size: 0.88rem; }}
  .hint {{ margin-top: 6px; color: var(--accent); font-size: 0.92rem; }}
  .muted {{ color: var(--muted); }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.92rem; }}
  th, td {{ text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-weight: 600; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.9em; }}
  pre {{
    margin: 8px 0 0;
    padding: 8px 10px;
    background: #0b0f14;
    border-radius: 4px;
    overflow-x: auto;
  }}
</style>
</head>
<body>
  <div class="container">
    <header>
      <h1>patchlens review</h1>
      <span class="badge {esc(risk_class)}">RISK: {esc(bundle.risk_level)}</span>
    </header>
    <section class="card meta-grid">
      <div><div class="meta-label">Target</div><div class="meta-val">{esc(bundle.diff_target)}</div></div>
      <div><div class="meta-label">Branch</div><div class="meta-val">{esc(bundle.branch)}</div></div>
      <div><div class="meta-label">Mode</div><div class="meta-val">{esc(bundle.mode)}</div></div>
      <div><div class="meta-label">Diff Stats</div><div class="meta-val">{bundle.parsed_diff.file_count} files (+{bundle.parsed_diff.total_additions} / -{bundle.parsed_diff.total_deletions})</div></div>
    </section>
    {hotspot_section}
    {signals_section}
    <section class="card">
      <h2>Static Checks</h2>
      {static_html}
    </section>
    {llm_section}
  </div>
</body>
</html>
"""


def _sarif_level(severity: str) -> str:
    sev = severity.lower()
    if sev == "high":
        return "error"
    if sev == "medium":
        return "warning"
    return "note"


def _render_sarif(bundle: ReviewBundle) -> str:
    rules_by_id: dict[str, dict[str, Any]] = {}
    for meta in BUILTIN_RULES:
        rules_by_id[meta.id] = {
            "id": meta.id,
            "name": meta.id,
            "shortDescription": {"text": meta.summary},
            "defaultConfiguration": {"level": _sarif_level(meta.default_severity)},
            "properties": {"category": meta.category},
        }

    results: list[dict[str, Any]] = []
    for f in bundle.heuristics.findings:
        if f.rule_id not in rules_by_id:
            rules_by_id[f.rule_id] = {
                "id": f.rule_id,
                "name": f.rule_id,
                "shortDescription": {"text": f.message},
                "defaultConfiguration": {"level": _sarif_level(f.severity)},
            }
        msg_text = f"{f.message} Fix: {f.suggestion}" if f.suggestion else f.message
        location: dict[str, Any] = {
            "physicalLocation": {
                "artifactLocation": {"uri": f.file_path},
            }
        }
        if f.line is not None and f.line > 0:
            location["physicalLocation"]["region"] = {"startLine": f.line}
        results.append(
            {
                "ruleId": f.rule_id,
                "level": _sarif_level(f.severity),
                "message": {"text": msg_text},
                "locations": [location],
            }
        )

    if bundle.llm_review is not None:
        llm_rule_id = "llm-review"
        rules_by_id.setdefault(
            llm_rule_id,
            {
                "id": llm_rule_id,
                "name": llm_rule_id,
                "shortDescription": {"text": "LLM-assisted code review comment"},
            },
        )
        for c in bundle.llm_review.comments:
            msg_text = f"{c.issue} Suggestion: {c.suggestion}" if c.suggestion else c.issue
            location = {
                "physicalLocation": {
                    "artifactLocation": {"uri": c.file_path},
                }
            }
            if c.line is not None and c.line > 0:
                location["physicalLocation"]["region"] = {"startLine": c.line}
            results.append(
                {
                    "ruleId": llm_rule_id,
                    "level": _sarif_level(c.severity),
                    "message": {"text": msg_text},
                    "locations": [location],
                }
            )

    sarif = {
        "$schema": _SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "patchlens",
                        "version": __version__,
                        "informationUri": "https://github.com/sadsada342/patchlens",
                        "rules": list(rules_by_id.values()),
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(sarif, indent=2, ensure_ascii=False)


def _gh_escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _gh_escape_prop(text: str) -> str:
    return (
        _gh_escape(text)
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def _render_github(bundle: ReviewBundle) -> str:
    lines: list[str] = []
    for f in bundle.heuristics.findings:
        cmd = "error" if f.severity == "high" else ("warning" if f.severity == "medium" else "notice")
        loc_parts = [f"file={_gh_escape_prop(f.file_path)}"] if f.file_path and f.file_path != "(diff)" else []
        if f.line is not None and f.line > 0 and loc_parts:
            loc_parts.append(f"line={f.line}")
        loc_parts.append(f"title={_gh_escape_prop(f.rule_id)}")
        props = ",".join(loc_parts)
        msg = f"{f.message} Fix: {f.suggestion}" if f.suggestion else f.message
        lines.append(f"::{cmd} {props}::{_gh_escape(msg)}")

    if bundle.llm_review is not None:
        for c in bundle.llm_review.comments:
            cmd = "error" if c.severity == "high" else ("warning" if c.severity == "medium" else "notice")
            loc_parts = [f"file={_gh_escape_prop(c.file_path)}"] if c.file_path and c.file_path != "(diff)" else []
            if c.line is not None and c.line > 0 and loc_parts:
                loc_parts.append(f"line={c.line}")
            loc_parts.append("title=patchlens-llm")
            msg = f"{c.issue} Suggestion: {c.suggestion}" if c.suggestion else c.issue
            lines.append(f"::{cmd} {','.join(loc_parts)}::{_gh_escape(msg)}")

    lines.append(
        f"::notice title=patchlens::Risk={bundle.risk_level} "
        f"({bundle.parsed_diff.file_count} files, +{bundle.parsed_diff.total_additions}/-{bundle.parsed_diff.total_deletions}, "
        f"{len(bundle.heuristics.findings)} static finding(s))"
    )
    return "\n".join(lines)


def render_report(
    bundle: ReviewBundle,
    fmt: Literal["text", "json", "markdown", "html", "sarif", "github"] = "text",
    *,
    no_color: bool = False,
) -> str:
    if fmt == "text":
        return _render_text(bundle, no_color=no_color)
    if fmt == "json":
        return json.dumps(_bundle_to_dict(bundle), indent=2, ensure_ascii=False)
    if fmt == "markdown":
        return _render_markdown(bundle)
    if fmt == "html":
        return _render_html(bundle)
    if fmt == "sarif":
        return _render_sarif(bundle)
    if fmt == "github":
        return _render_github(bundle)
    raise ValueError(f"unsupported report format: {fmt}")


def render_history_list(records: Sequence[HistoryRecord], *, no_color: bool = False) -> str:
    if not records:
        return "No saved reviews found."

    color = _use_color(no_color)
    lines = [_paint("ID   Risk     Target            Branch            Diff           Created", _ANSI_BOLD, color)]
    for rec in records:
        risk_text = f"{rec.risk_level:<6}"
        risk_col = _paint(risk_text, _risk_color(rec.risk_level), color)
        diff_stat = f"{rec.files_changed}f +{rec.additions}/-{rec.deletions}"
        branch_col = rec.branch[:16]
        lines.append(
            f"{rec.id:<4} {risk_col}   {rec.diff_target:<16}  {branch_col:<16}  {diff_stat:<13}  {rec.created_at}"
        )
    return "\n".join(lines)


def render_history_detail(record: HistoryRecord, *, no_color: bool = False) -> str:
    color = _use_color(no_color)
    risk_badge = _paint(
        f"[{record.risk_level}]",
        _ANSI_BOLD + _risk_color(record.risk_level),
        color,
    )
    lines = [
        f"{_paint(f'History #{record.id}', _ANSI_BOLD, color)}  {risk_badge}",
        f"Created: {record.created_at}",
        f"Repo: {record.repo_path} (branch: {record.branch})",
        f"Target: {record.diff_target} | Mode: {record.mode}" + (f" ({record.model})" if record.model else ""),
        f"Stats: {record.files_changed} files, +{record.additions} / -{record.deletions}",
    ]
    if record.summary:
        lines.extend(["", f"Summary: {record.summary}"])

    lines.extend(["", _paint("Static findings:", _ANSI_BOLD, color)])
    if not record.findings:
        lines.append("  None.")
    else:
        for item in record.findings:
            sev = str(item.get("severity", "low")).upper()
            loc = _format_location(str(item.get("file_path", "")), item.get("line"))
            rule_id = item.get("rule_id", "")
            msg = item.get("message", "")
            lines.append(f"  [{sev}] {loc} ({rule_id}) {msg}")

    if record.llm_comments:
        lines.extend(["", _paint("LLM comments:", _ANSI_BOLD, color)])
        for item in record.llm_comments:
            sev = str(item.get("severity", "low")).upper()
            loc = _format_location(str(item.get("file_path", "")), item.get("line"))
            issue = item.get("issue", "")
            suggestion = item.get("suggestion", "")
            lines.append(f"  [{sev}] {loc} {issue}")
            if suggestion:
                lines.append(f"    suggestion: {suggestion}")

    return "\n".join(lines)


def render_history_stats(stats: HistoryStats, *, no_color: bool = False) -> str:
    color = _use_color(no_color)
    lines = [
        _paint("History summary", _ANSI_BOLD, color),
        f"Total reviews: {stats.total_reviews}",
        (
            "By risk: "
            f"HIGH={stats.by_risk.get('HIGH', 0)}, "
            f"MEDIUM={stats.by_risk.get('MEDIUM', 0)}, "
            f"LOW={stats.by_risk.get('LOW', 0)}"
        ),
        f"Total lines reviewed: +{stats.total_additions} / -{stats.total_deletions}",
    ]
    if stats.top_rules:
        lines.append("")
        lines.append(_paint("Most frequent rules:", _ANSI_BOLD, color))
        for rule_id, count in stats.top_rules:
            lines.append(f"  {rule_id:<24} {count}")
    return "\n".join(lines)


def render_rules_list(
    rules: Sequence[RuleMeta],
    custom_rules: Sequence[CustomRuleConfig],
    disabled: Sequence[str],
    overrides: Mapping[str, str],
    *,
    no_color: bool = False,
) -> str:
    color = _use_color(no_color)
    disabled_set = set(disabled)
    lines = [_paint("ID                       Severity  Category  Status    Summary", _ANSI_BOLD, color)]

    for meta in rules:
        eff_sev = overrides.get(meta.id, meta.default_severity)
        status = "disabled" if meta.id in disabled_set else "enabled"
        sev_col = _paint(f"{eff_sev:<8}", _severity_color(eff_sev), color)
        lines.append(f"{meta.id:<24} {sev_col}  {meta.category:<8}  {status:<8}  {meta.summary}")

    for rule in custom_rules:
        eff_sev = overrides.get(rule.id, rule.severity)
        status = "disabled" if rule.id in disabled_set else "enabled"
        sev_col = _paint(f"{eff_sev:<8}", _severity_color(eff_sev), color)
        lines.append(f"{rule.id:<24} {sev_col}  {'custom':<8}  {status:<8}  {rule.message}")

    return "\n".join(lines)


def render_rule_detail(meta: RuleMeta, *, no_color: bool = False) -> str:
    color = _use_color(no_color)
    langs = ", ".join(meta.languages) if meta.languages else "all"
    return "\n".join(
        [
            f"{_paint(meta.id, _ANSI_BOLD, color)} [{meta.default_severity.upper()}]",
            f"Category:  {meta.category}",
            f"Languages: {langs}",
            f"Summary:   {meta.summary}",
            f"Example:   {meta.example}",
        ]
    )


def render_doctor_report(info: Mapping[str, str], *, no_color: bool = False) -> str:
    color = _use_color(no_color)
    lines = [_paint("patchlens doctor", _ANSI_BOLD, color)]
    for key, val in info.items():
        lines.append(f"  {key:<20} {val}")
    return "\n".join(lines)


def render_providers_list(
    presets: Sequence[ProviderPreset],
    active_provider: str,
    ollama_models: Sequence[str] = (),
    *,
    ollama_probed: bool = False,
    ollama_url: str = "",
    no_color: bool = False,
) -> str:
    color = _use_color(no_color)
    lines = [_paint("Name        Auth      Default Model             Endpoint", _ANSI_BOLD, color)]
    for p in presets:
        mark = "*" if p.name == active_provider else " "
        auth = "env key" if p.requires_key else "local"
        lines.append(f"{mark}{p.name:<10} {auth:<8}  {p.default_model:<24}  {p.base_url}")
    if ollama_probed:
        lines.append("")
        if ollama_models:
            lines.append("Detected local Ollama models: " + ", ".join(ollama_models))
        else:
            target = ollama_url or "http://127.0.0.1:11434"
            lines.append(f"No Ollama models detected at {target} (is Ollama running?).")
    return "\n".join(lines)


def render_split_plan(groups: Sequence[CommitGroup], *, no_color: bool = False) -> str:
    if not groups:
        return "No changes to split."
    color = _use_color(no_color)
    lines = [_paint(f"Suggested commit groups ({len(groups)}):", _ANSI_BOLD, color)]
    for idx, g in enumerate(groups, start=1):
        lines.append("")
        lines.append(
            f"{idx}. {_paint(g.suggested_message, _ANSI_BOLD, color)}  "
            f"(+{g.additions}/-{g.deletions}, {g.reason})"
        )
        for fpath in g.files:
            lines.append(f"   - {fpath}")
        quoted = " ".join(shlex.quote(p) for p in g.files)
        msg_q = shlex.quote(g.suggested_message)
        lines.append(_paint(f"   git add -- {quoted} && git commit -m {msg_q}", _ANSI_DIM, color))
    return "\n".join(lines)


def render_payload_preview(
    diff_text: str,
    redaction: RedactionResult | None,
    *,
    provider_name: str,
    model: str,
    est_tokens: int,
    est_cost_usd: float,
    guide_files: Sequence[str] = (),
    guide_text: str = "",
    system_prompt: str = "",
    omitted_files: Sequence[str] = (),
    no_color: bool = False,
) -> str:
    color = _use_color(no_color)
    lines = [
        _paint("patchlens payload preview (dry-run, nothing sent)", _ANSI_BOLD, color),
        f"Provider: {provider_name} | Model: {model}",
        f"Estimated input tokens: ~{est_tokens} (est. cost: ${est_cost_usd:.5f})",
        f"Project guides included: {', '.join(guide_files) if guide_files else 'none'}",
    ]
    if redaction is not None:
        lines.append(
            f"Redacted secrets: {redaction.count}"
            + (f" ({redaction.categories})" if redaction.categories else "")
        )
    if omitted_files:
        lines.append(f"Omitted due to max_diff_chars: {', '.join(omitted_files)}")
    if system_prompt:
        lines.extend(["", "=== System Prompt ===", system_prompt])
    if guide_text:
        lines.extend(["", "=== Project Guides (redacted) ===", guide_text])
    lines.extend(["", "=== Diff Payload ===", diff_text])
    return "\n".join(lines)

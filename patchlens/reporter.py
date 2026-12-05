"""Output formatters for terminal text, JSON, Markdown, and standalone HTML."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import html
import json
import os
from typing import Any, Literal, Sequence

from patchlens.git_parser import ParsedDiff
from patchlens.heuristics import Finding, HeuristicReport, RiskLevel
from patchlens.llm_client import LLMReviewResult
from patchlens.storage import HistoryRecord

_ANSI_RESET = "\033[0m"
_ANSI_BOLD = "\033[1m"
_ANSI_DIM = "\033[2m"
_ANSI_RED = "\033[31m"
_ANSI_GREEN = "\033[32m"
_ANSI_YELLOW = "\033[33m"
_ANSI_CYAN = "\033[36m"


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
    if not enabled:
        return text
    return f"{code}{text}{_ANSI_RESET}"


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


def _bundle_to_dict(bundle: ReviewBundle) -> dict[str, Any]:
    return {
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
        },
        "summary": bundle.llm_review.summary if bundle.llm_review else "",
        "heuristic_findings": [asdict(f) for f in bundle.heuristics.findings],
        "llm_comments": [asdict(c) for c in bundle.llm_review.comments] if bundle.llm_review else [],
    }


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
    if bundle.parsed_diff.ignored_files:
        lines.append(f"Ignored: {len(bundle.parsed_diff.ignored_files)} file(s)")
    if bundle.parsed_diff.truncated:
        lines.append(_paint("Note: diff was truncated at max_diff_chars.", _ANSI_YELLOW, color))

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
                lines.append(f"  {tag} {loc} {comment.issue}")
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
    <section class="card">
      <h2>Static Checks</h2>
      {static_html}
    </section>
    {llm_section}
  </div>
</body>
</html>
"""


def render_report(
    bundle: ReviewBundle,
    fmt: Literal["text", "json", "markdown", "html"] = "text",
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
    raise ValueError(f"Unsupported report format: {fmt}")


def render_history_list(records: Sequence[HistoryRecord], *, no_color: bool = False) -> str:
    if not records:
        return "No saved reviews found."

    color = _use_color(no_color)
    lines = [_paint("ID   Risk     Target            Diff           Created", _ANSI_BOLD, color)]
    for rec in records:
        risk_text = f"{rec.risk_level:<6}"
        risk_col = _paint(risk_text, _risk_color(rec.risk_level), color)
        diff_stat = f"{rec.files_changed}f +{rec.additions}/-{rec.deletions}"
        lines.append(
            f"{rec.id:<4} {risk_col}   {rec.diff_target:<16}  {diff_stat:<13}  {rec.created_at}"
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

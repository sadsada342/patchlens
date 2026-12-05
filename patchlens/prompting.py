from __future__ import annotations

from pathlib import PurePosixPath
from typing import Sequence

from patchlens.git_parser import DiffFile, ParsedDiff
from patchlens.heuristics import Finding, HeuristicReport
from patchlens.metrics import DiffMetrics, is_source_file, is_test_file


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def prioritize_files(parsed: ParsedDiff, findings: Sequence[Finding]) -> list[DiffFile]:
    """Order files so risky and core source files appear first if truncation hits."""
    risk_scores: dict[str, int] = {}
    weight = {"high": 100, "medium": 30, "low": 5}
    for f in findings:
        risk_scores[f.file_path] = risk_scores.get(f.file_path, 0) + weight.get(f.severity, 0)

    def sort_key(df: DiffFile) -> tuple[int, int, int, str]:
        if df.is_binary:
            tier = 0
        elif risk_scores.get(df.path, 0) > 0:
            tier = 4
        elif is_source_file(df):
            tier = 3
        elif is_test_file(df.path):
            tier = 2
        else:
            tier = 1
        return (tier, risk_scores.get(df.path, 0), df.churn, df.path)

    return sorted(parsed.files, key=sort_key, reverse=True)


def _render_file_block(diff_file: DiffFile) -> str:
    header = f"--- {diff_file.path} ({diff_file.status}, {diff_file.language}) ---"
    lines = [header]
    if diff_file.is_binary:
        lines.append("[binary file]")
    else:
        for hunk in diff_file.hunks:
            sig = f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@"
            if hunk.header:
                sig = f"{sig} {hunk.header}"
            lines.append(sig)
            for ln in hunk.lines:
                if ln.kind == "add":
                    lines.append(f"[L{ln.new_lineno}] + {ln.content}")
                elif ln.kind == "del":
                    lines.append(f"[L{ln.old_lineno}] - {ln.content}")
                else:
                    lines.append(f"[L{ln.new_lineno}]   {ln.content}")
    return "\n".join(lines) + "\n"


def build_prompt_diff(
    parsed: ParsedDiff,
    findings: Sequence[Finding] = (),
    *,
    max_chars: int = 60000,
) -> tuple[str, bool, list[str]]:
    """Build a prioritized diff string within max_chars, returning omitted paths."""
    ordered = prioritize_files(parsed, findings)
    chunks: list[str] = []
    omitted: list[str] = []
    size = 0
    truncated = parsed.truncated

    for idx, diff_file in enumerate(ordered):
        block = _render_file_block(diff_file)
        if size + len(block) > max_chars:
            remaining = max_chars - size
            if remaining > 120 and not chunks:
                chunks.append(block[:remaining].rstrip() + "\n... [truncated]")
                omitted.extend(f.path for f in ordered[idx + 1 :])
            else:
                omitted.extend(f.path for f in ordered[idx:])
            truncated = True
            break
        chunks.append(block)
        size += len(block)

    return "\n".join(chunks).strip(), truncated, omitted


def _infer_scope(paths: Sequence[str]) -> str:
    if not paths:
        return ""
    if len(paths) == 1:
        stem = PurePosixPath(paths[0]).stem
        return stem[:20] if stem else ""

    tops: list[str] = []
    for p in paths:
        parts = PurePosixPath(p.replace("\\", "/")).parts
        if len(parts) > 1:
            tops.append(parts[0])
        else:
            tops.append(PurePosixPath(p).stem)
    unique = set(tops)
    if len(unique) == 1:
        return next(iter(unique))[:20]
    return ""


def offline_commit_message(parsed: ParsedDiff, metrics: DiffMetrics) -> str:
    """Synthesize a deterministic Conventional Commits message without calling an API."""
    paths = [f.path for f in parsed.files]
    scope = _infer_scope(paths)

    if parsed.file_count == 0:
        return "chore: update workspace"

    if metrics.doc_files == parsed.file_count:
        commit_type = "docs"
    elif metrics.test_files == parsed.file_count:
        commit_type = "test"
    elif all(p.startswith(".github/") for p in paths):
        commit_type = "ci"
    elif metrics.source_files == 0:
        commit_type = "chore"
    elif all(f.status == "added" for f in parsed.files):
        commit_type = "feat"
    elif parsed.total_deletions > parsed.total_additions:
        commit_type = "refactor"
    else:
        commit_type = "feat" if parsed.total_additions >= 30 else "chore"

    prefix = f"{commit_type}({scope})" if scope else commit_type
    if len(paths) == 1:
        target = PurePosixPath(paths[0]).name
        action = {"added": "add", "deleted": "remove", "renamed": "rename"}.get(
            parsed.files[0].status, "update"
        )
        subject = f"{prefix}: {action} {target}"
    else:
        subject = f"{prefix}: update {parsed.file_count} files (+{parsed.total_additions}/-{parsed.total_deletions})"

    return subject[:72]


def offline_pr_description(
    parsed: ParsedDiff,
    metrics: DiffMetrics,
    heuristics: HeuristicReport,
    *,
    base_branch: str = "main",
    commits: Sequence[str] | None = None,
) -> str:
    """Build a structured PR template offline from local diff metrics and checks."""
    lines = [
        "## Summary",
        "",
        (
            f"Changes targeting `{base_branch}` across {parsed.file_count} file(s) "
            f"(+{parsed.total_additions} / -{parsed.total_deletions})."
        ),
        "",
        "## Changes",
        "",
    ]

    for f in parsed.files[:25]:
        lines.append(f"- `{f.path}` ({f.status}, +{f.additions}/-{f.deletions})")
    if parsed.file_count > 25:
        lines.append(f"- ...and {parsed.file_count - 25} more file(s)")

    if commits:
        lines.extend(["", "## Commits", ""])
        for c in commits[:20]:
            lines.append(f"- {c}")

    lines.extend(["", "## Testing", ""])
    if metrics.test_files > 0:
        lines.append(f"- Updated {metrics.test_files} test file(s).")
    else:
        lines.append("- No test files modified in this diff.")

    lines.extend(["", "## Risks", ""])
    lines.append(f"- Offline static scan risk level: **{heuristics.risk_level}**")
    if heuristics.findings:
        for finding in heuristics.findings[:10]:
            loc = f"{finding.file_path}:{finding.line}" if finding.line else finding.file_path
            lines.append(f"- `[{finding.severity.upper()}]` `{loc}` ({finding.rule_id}): {finding.message}")
    else:
        lines.append("- No static risk patterns flagged.")

    return "\n".join(lines)

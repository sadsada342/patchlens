from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

from patchlens.ast_signals import StructuralSignal, analyze_structural_signals
from patchlens.git_parser import (
    get_commit_log,
    get_git_diff,
    get_latest_tag,
    parse_unified_diff,
    validate_git_ref,
)

_CONV_RE = re.compile(r"^([a-zA-Z]+)(?:\(([^)]+)\))?(!)?:\s*(.+)$")


@dataclass
class ReleaseSummary:
    from_ref: str
    to_ref: str
    commits_by_section: dict[str, list[str]] = field(default_factory=dict)
    total_commits: int = 0
    files_changed: int = 0
    additions: int = 0
    deletions: int = 0
    signals: list[StructuralSignal] = field(default_factory=list)


def _bucket_for_commit(subject: str) -> tuple[str, str]:
    # Log entries arrive as "<short_sha> <subject>".
    parts = subject.split(" ", 1)
    sha = parts[0] if len(parts) == 2 else ""
    msg = parts[1] if len(parts) == 2 else subject

    m = _CONV_RE.match(msg)
    if not m:
        return "Other", f"{msg} ({sha})" if sha else msg

    ctype = m.group(1).lower()
    scope = m.group(2)
    breaking = bool(m.group(3))
    desc = m.group(4).strip()
    formatted = f"**{scope}:** {desc}" if scope else desc
    if sha:
        formatted = f"{formatted} ({sha})"

    if breaking:
        return "Breaking Changes", formatted
    mapping = {
        "feat": "Features",
        "fix": "Fixes",
        "perf": "Performance",
        "refactor": "Refactors",
        "security": "Security",
        "docs": "Documentation",
    }
    return mapping.get(ctype, "Other"), formatted


def collect_release_summary(
    repo_root: Path,
    *,
    from_ref: str | None = None,
    to_ref: str = "HEAD",
) -> ReleaseSummary:
    clean_to = validate_git_ref(to_ref, "--to ref")
    resolved_from = validate_git_ref(from_ref, "--from ref") if from_ref else get_latest_tag(repo_root)

    ast_base: str | None
    if resolved_from:
        rev_range = f"{resolved_from}..{clean_to}"
        commits = get_commit_log(repo_root, rev_range=rev_range, limit=200)
        raw_diff = get_git_diff(repo_root, rev_range=rev_range)
        display_from = resolved_from
        ast_base = resolved_from
    else:
        commits = get_commit_log(repo_root, rev_range=clean_to, limit=50)
        if len(commits) > 1:
            oldest_sha = commits[-1].split(" ", 1)[0]
            rev_range = f"{oldest_sha}..{clean_to}"
            raw_diff = get_git_diff(repo_root, rev_range=rev_range)
            display_from = oldest_sha
            ast_base = oldest_sha
        else:
            raw_diff = ""
            display_from = "root"
            ast_base = None

    sections: dict[str, list[str]] = {}
    for entry in commits:
        section, item = _bucket_for_commit(entry)
        sections.setdefault(section, []).append(item)

    parsed = parse_unified_diff(raw_diff)
    signals = analyze_structural_signals(
        parsed,
        repo_root=repo_root,
        base_ref=ast_base,
        to_ref=clean_to,
    )

    return ReleaseSummary(
        from_ref=display_from,
        to_ref=clean_to,
        commits_by_section=sections,
        total_commits=len(commits),
        files_changed=parsed.file_count,
        additions=parsed.total_additions,
        deletions=parsed.total_deletions,
        signals=signals,
    )


def render_offline_release_notes(summary: ReleaseSummary, *, version_label: str = "Unreleased") -> str:
    lines = [
        f"## [{version_label}]",
        "",
        (
            f"Range: `{summary.from_ref}..{summary.to_ref}` "
            f"({summary.total_commits} commit(s), {summary.files_changed} file(s), "
            f"+{summary.additions}/-{summary.deletions})"
        ),
        "",
    ]

    ordered_sections = (
        "Breaking Changes",
        "Security",
        "Features",
        "Fixes",
        "Performance",
        "Refactors",
        "Documentation",
        "Other",
    )
    for sec in ordered_sections:
        items = summary.commits_by_section.get(sec)
        if not items:
            continue
        lines.append(f"### {sec}")
        for item in items:
            lines.append(f"- {item}")
        lines.append("")

    if summary.signals:
        lines.append("### Notable API / Schema / Dependency Changes")
        for sig in summary.signals[:20]:
            lines.append(f"- `{sig.file_path}`: {sig.message}")
        lines.append("")

    return "\n".join(lines).rstrip()

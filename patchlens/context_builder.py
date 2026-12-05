from __future__ import annotations

import ast
from pathlib import Path
from typing import Sequence

from patchlens.ast_signals import StructuralSignal
from patchlens.config import resolve_repo_path
from patchlens.git_parser import DiffFile, ParsedDiff
from patchlens.heuristics import Finding
from patchlens.prompting import build_prompt_diff

DEFAULT_GUIDE_FILES: tuple[str, ...] = (
    "PATCHLENS.md",
    "AGENTS.md",
    "CLAUDE.md",
    ".cursorrules",
    ".github/copilot-instructions.md",
)


def discover_project_guides(
    repo_root: Path,
    extra_files: Sequence[str] = (),
    *,
    max_chars: int = 4000,
) -> tuple[str, list[str]]:
    """Load local project instruction files so reviews match repo conventions."""
    candidates: list[str] = list(DEFAULT_GUIDE_FILES)
    for item in extra_files:
        if item not in candidates:
            candidates.append(item)

    sections: list[str] = []
    loaded: list[str] = []
    used = 0

    for rel in candidates:
        try:
            path = resolve_repo_path(repo_root, rel)
        except ValueError:
            continue
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue

        header = f"[{rel}]"
        budget = max_chars - used - len(header) - 4
        if budget <= 100:
            break
        excerpt = text[:budget].rstrip()
        if len(text) > budget:
            excerpt += "\n... [truncated]"
        block = f"{header}\n{excerpt}"
        sections.append(block)
        loaded.append(rel)
        used += len(block) + 2

    return "\n\n".join(sections), loaded


def _python_enclosing_headers(source: str, target_lines: Sequence[int]) -> list[str]:
    if not target_lines:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    headers: list[str] = []
    seen: set[str] = set()
    lines = source.splitlines()

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        start = node.lineno
        end = getattr(node, "end_lineno", start) or start
        if any(start <= ln <= end for ln in target_lines):
            sig_line = lines[start - 1].strip() if 0 <= start - 1 < len(lines) else node.name
            label = f"L{start}: {sig_line}"
            if label not in seen:
                seen.add(label)
                headers.append(label)

    headers.sort(key=lambda item: int(item[1 : item.find(":")]))
    return headers[:6]


def extract_hunk_context(
    repo_root: Path,
    diff_file: DiffFile,
    *,
    context_lines: int = 8,
) -> list[str]:
    """Pull enclosing declarations and a small line window around changed hunks."""
    if context_lines <= 0 or diff_file.is_binary or diff_file.status == "deleted":
        return []

    try:
        disk_path = resolve_repo_path(repo_root, diff_file.path)
    except ValueError:
        return []
    if not disk_path.is_file():
        return []
    try:
        source = disk_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    file_lines = source.splitlines()
    if not file_lines:
        return []

    touched: list[int] = []
    hunk_covered: set[int] = set()
    for hunk in diff_file.hunks:
        for ln in hunk.lines:
            if ln.new_lineno is not None:
                hunk_covered.add(ln.new_lineno)
                if ln.kind == "add":
                    touched.append(ln.new_lineno)

    notes: list[str] = []
    if diff_file.language == "python":
        enclosing = _python_enclosing_headers(source, touched)
        if enclosing:
            notes.append("Enclosing definitions: " + " | ".join(enclosing))

    if diff_file.hunks and context_lines > 0:
        first_start = diff_file.hunks[0].new_start
        win_start = max(1, first_start - context_lines)
        snippet_lines: list[str] = []
        for lineno in range(win_start, first_start):
            if lineno not in hunk_covered and 0 <= lineno - 1 < len(file_lines):
                snippet_lines.append(f"[ctx L{lineno}] {file_lines[lineno - 1]}")
        if snippet_lines:
            notes.extend(snippet_lines[-context_lines:])

    return notes


def build_enriched_prompt_diff(
    parsed: ParsedDiff,
    findings: Sequence[Finding] = (),
    *,
    repo_root: Path | None = None,
    max_chars: int = 60000,
    context_lines: int = 8,
    signals: Sequence[StructuralSignal] = (),
) -> tuple[str, bool, list[str]]:
    """Combine prioritized diff text with structural signals and surrounding context."""
    prefix_blocks: list[str] = []

    if signals:
        sig_lines = ["=== Structural Signals ==="]
        for sig in signals[:20]:
            loc = f"{sig.file_path}:{sig.line}" if sig.line else sig.file_path
            sig_lines.append(f"- [{sig.severity.upper()}] {loc} ({sig.kind}) {sig.message}")
        prefix_blocks.append("\n".join(sig_lines))

    if repo_root is not None and context_lines > 0:
        ctx_lines: list[str] = []
        for df in parsed.files[:10]:
            ctx = extract_hunk_context(repo_root, df, context_lines=context_lines)
            if ctx:
                ctx_lines.append(f"[{df.path}]")
                ctx_lines.extend(ctx)
        if ctx_lines:
            prefix_blocks.append("=== Surrounding Context ===\n" + "\n".join(ctx_lines[:80]))

    prefix = "\n\n".join(prefix_blocks)
    if prefix:
        prefix += "\n\n"
    remaining_budget = max(1000, max_chars - len(prefix))
    diff_body, truncated, omitted = build_prompt_diff(parsed, findings, max_chars=remaining_budget)
    return (prefix + diff_body).strip(), truncated, omitted

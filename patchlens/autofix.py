from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Sequence

from patchlens.config import resolve_repo_path
from patchlens.git_parser import ParsedDiff
from patchlens.heuristics import Finding

_BREAKPOINT_ONLY_RE = re.compile(
    r"^(\s*)(?:breakpoint\s*\(\s*\)|i?pdb\.set_trace\s*\(\s*\)|debugger\s*;?)\s*(?:(?:#|//).*)?$"
)
_BARE_EXCEPT_LINE_RE = re.compile(r"^(\s*)except\s*:(.*)$")
_YAML_LOAD_RE = re.compile(r"\byaml\.load\s*\(")


@dataclass(frozen=True)
class FixPatch:
    file_path: str
    rule_id: str
    line: int
    description: str
    original_line: str
    replacement_line: str | None


def _strip_py_comment(line: str) -> str:
    quote: str | None = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if quote:
            if ch == "\\" and quote in {"'", '"'}:
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in {"'", '"'}:
            quote = ch
        elif ch == "#":
            return line[:idx]
    return line


def _yaml_call_has_loader(lines: Sequence[str], start_idx: int) -> bool:
    m = _YAML_LOAD_RE.search(lines[start_idx])
    if not m:
        return True
    depth = 0
    started = False
    parts: list[str] = []
    for pos in range(start_idx, min(len(lines), start_idx + 12)):
        code = _strip_py_comment(lines[pos])
        seg = code[m.start() :] if pos == start_idx else code
        parts.append(seg)
        in_quote: str | None = None
        esc = False
        for ch in seg:
            if esc:
                esc = False
                continue
            if in_quote:
                if ch == "\\":
                    esc = True
                elif ch == in_quote:
                    in_quote = None
                continue
            if ch in {"'", '"'}:
                in_quote = ch
            elif ch == "(":
                depth += 1
                started = True
            elif ch == ")":
                depth -= 1
                if started and depth <= 0:
                    return bool(re.search(r"\bLoader\s*=", " ".join(parts)))
    return bool(re.search(r"\bLoader\s*=", " ".join(parts)))


def _compute_replacement(rule_id: str, lines: Sequence[str], idx: int) -> tuple[str | None, str] | None:
    disk_line = lines[idx]
    if rule_id == "debug-breakpoint" and _BREAKPOINT_ONLY_RE.match(disk_line):
        return None, "Remove standalone debugger breakpoint line."

    if rule_id == "bare-except":
        m = _BARE_EXCEPT_LINE_RE.match(disk_line)
        if m:
            indent, rest = m.group(1), m.group(2)
            return f"{indent}except Exception:{rest}", "Narrow bare except: to except Exception:."

    if rule_id == "unsafe-deserialization":
        if _YAML_LOAD_RE.search(disk_line) and not _yaml_call_has_loader(lines, idx):
            updated = _YAML_LOAD_RE.sub("yaml.safe_load(", disk_line, count=1)
            return updated, "Replace yaml.load(...) with yaml.safe_load(...)."

    return None


def plan_fixes(
    parsed: ParsedDiff,
    findings: Sequence[Finding],
    repo_root: Path,
) -> list[FixPatch]:
    """Build deterministic, line-verified fix patches for safe static findings."""
    del parsed
    patches: list[FixPatch] = []
    seen: set[tuple[str, int, str]] = set()
    file_cache: dict[str, list[str]] = {}

    for finding in findings:
        if finding.line is None or finding.line <= 0:
            continue
        key = (finding.file_path, finding.line, finding.rule_id)
        if key in seen:
            continue

        try:
            disk_path = resolve_repo_path(repo_root, finding.file_path)
        except ValueError:
            continue
        if not disk_path.is_file():
            continue

        if finding.file_path not in file_cache:
            try:
                file_cache[finding.file_path] = disk_path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue

        lines = file_cache[finding.file_path]
        idx = finding.line - 1
        if idx >= len(lines):
            continue

        disk_line = lines[idx]
        computed = _compute_replacement(finding.rule_id, lines, idx)
        if computed is None:
            continue

        replacement, desc = computed
        seen.add(key)
        patches.append(
            FixPatch(
                file_path=finding.file_path,
                rule_id=finding.rule_id,
                line=finding.line,
                description=desc,
                original_line=disk_line,
                replacement_line=replacement,
            )
        )

    return patches


def render_fix_diff(patches: Sequence[FixPatch]) -> str:
    if not patches:
        return "No safe auto-fixes available."
    blocks: list[str] = []
    for p in patches:
        blocks.append(f"--- {p.file_path}:{p.line} ({p.rule_id}) {p.description}")
        blocks.append(f"- {p.original_line}")
        if p.replacement_line is not None:
            blocks.append(f"+ {p.replacement_line}")
    return "\n".join(blocks)


def apply_fixes(patches: Sequence[FixPatch], repo_root: Path) -> int:
    """Apply planned line edits in reverse line order per file to keep indices valid."""
    by_file: dict[str, list[FixPatch]] = {}
    for p in patches:
        by_file.setdefault(p.file_path, []).append(p)

    applied = 0
    for rel_path, file_patches in by_file.items():
        try:
            disk_path = resolve_repo_path(repo_root, rel_path)
        except ValueError:
            continue
        if not disk_path.is_file():
            continue
        raw = disk_path.read_text(encoding="utf-8", errors="replace")
        newline = "\r\n" if "\r\n" in raw else "\n"
        had_trailing_nl = raw.endswith("\n")
        lines = raw.splitlines()

        for patch in sorted(file_patches, key=lambda item: item.line, reverse=True):
            idx = patch.line - 1
            if not (0 <= idx < len(lines)):
                continue
            if lines[idx] != patch.original_line:
                continue
            if patch.replacement_line is None:
                lines.pop(idx)
            else:
                lines[idx] = patch.replacement_line
            applied += 1

        new_text = newline.join(lines)
        if had_trailing_nl and lines:
            new_text += newline
        disk_path.write_text(new_text, encoding="utf-8")

    return applied

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re

from patchlens.config import resolve_repo_path
from patchlens.git_parser import DiffFile, ParsedDiff, get_file_at_ref, parse_rev_range
from patchlens.rules.base import is_comment_line

_DEPENDENCY_FILES = {
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    "package.json",
    "cargo.toml",
    "go.mod",
}
_DESTRUCTIVE_SQL_RE = re.compile(
    r"\b(?:DROP\s+(?:TABLE|DATABASE|SCHEMA|COLUMN)|TRUNCATE\s+(?:TABLE\s+)?[A-Za-z_\"`\[]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class StructuralSignal:
    kind: str
    severity: str
    file_path: str
    line: int | None
    message: str


def _format_arg_spec(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = node.args
    parts: list[str] = []

    positional = list(args.posonlyargs) + list(args.args)
    n_pos = len(positional)
    n_def = len(args.defaults)
    first_def_idx = n_pos - n_def

    for idx, arg in enumerate(positional):
        suffix = "=..." if idx >= first_def_idx else ""
        slash = "/" if idx < len(args.posonlyargs) else ""
        parts.append(f"{arg.arg}{suffix}{slash}")

    if args.vararg:
        parts.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        parts.append("*")

    for idx, arg in enumerate(args.kwonlyargs):
        has_default = idx < len(args.kw_defaults) and args.kw_defaults[idx] is not None
        suffix = "=..." if has_default else ""
        parts.append(f"{arg.arg}{suffix}")

    if args.kwarg:
        parts.append(f"**{args.kwarg.arg}")

    sig = ", ".join(parts)
    return f"async ({sig})" if isinstance(node, ast.AsyncFunctionDef) else f"({sig})"


def _extract_python_symbols(source: str) -> dict[str, tuple[str, int, str]]:
    """Return mapping of symbol_qualname -> (kind, lineno, signature)."""
    tree = ast.parse(source)
    symbols: dict[str, tuple[str, int, str]] = {}

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols[node.name] = ("function", node.lineno, _format_arg_spec(node))
        elif isinstance(node, ast.ClassDef):
            symbols[node.name] = ("class", node.lineno, "")
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qname = f"{node.name}.{member.name}"
                    symbols[qname] = ("method", member.lineno, _format_arg_spec(member))
    return symbols


def _is_public_symbol(qualname: str) -> bool:
    for part in qualname.split("."):
        if part.startswith("_") and not (part.startswith("__") and part.endswith("__")):
            return False
    return True


def _read_new_python_source(
    diff_file: DiffFile,
    repo_root: Path,
    *,
    staged: bool,
    to_ref: str | None = None,
) -> str | None:
    if to_ref is not None:
        return get_file_at_ref(to_ref, diff_file.path, cwd=repo_root)
    if staged:
        return get_file_at_ref("", diff_file.path, cwd=repo_root)
    try:
        disk_path = resolve_repo_path(repo_root, diff_file.path)
    except ValueError:
        return None
    if not disk_path.is_file():
        return None
    try:
        return disk_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _python_ast_signals(
    diff_file: DiffFile,
    repo_root: Path,
    *,
    base_ref: str | None,
    to_ref: str | None,
    staged: bool,
) -> list[StructuralSignal]:
    if diff_file.status == "added" or not base_ref:
        return []

    old_ref_path = diff_file.old_path or diff_file.path
    old_src = get_file_at_ref(base_ref, old_ref_path, cwd=repo_root)
    if old_src is None:
        return []

    try:
        old_syms = _extract_python_symbols(old_src)
    except SyntaxError:
        return []

    if diff_file.status == "deleted":
        new_syms: dict[str, tuple[str, int, str]] = {}
    else:
        new_src = _read_new_python_source(diff_file, repo_root, staged=staged, to_ref=to_ref)
        if new_src is None:
            return []
        try:
            new_syms = _extract_python_symbols(new_src)
        except SyntaxError:
            return []

    signals: list[StructuralSignal] = []
    for name, (kind, old_line, old_sig) in old_syms.items():
        if name.startswith("test_") or ".test_" in name:
            if name not in new_syms:
                signals.append(
                    StructuralSignal(
                        kind="test-removed",
                        severity="low",
                        file_path=diff_file.path,
                        line=old_line,
                        message=f"Test '{name}' was removed.",
                    )
                )
            continue

        if not _is_public_symbol(name):
            continue

        if name not in new_syms:
            signals.append(
                StructuralSignal(
                    kind="symbol-removed",
                    severity="medium",
                    file_path=diff_file.path,
                    line=old_line,
                    message=f"Public {kind} '{name}' was removed or renamed.",
                )
            )
            continue

        new_kind, new_line, new_sig = new_syms[name]
        if kind in {"function", "method"} and new_kind in {"function", "method"} and old_sig != new_sig:
            signals.append(
                StructuralSignal(
                    kind="signature-changed",
                    severity="medium",
                    file_path=diff_file.path,
                    line=new_line,
                    message=f"Signature changed for '{name}': {old_sig} -> {new_sig}.",
                )
            )

    return signals


def _is_migration_or_sql(path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    return norm.endswith(".sql") or "migration" in norm


def analyze_structural_signals(
    parsed: ParsedDiff,
    repo_root: Path | None = None,
    *,
    base_ref: str | None = "HEAD",
    to_ref: str | None = None,
    staged: bool = False,
    rev_range: str | None = None,
) -> list[StructuralSignal]:
    """Detect deterministic API, dependency, test, and schema signals from a diff."""
    eff_base = base_ref
    eff_to = to_ref
    if rev_range and repo_root is not None:
        eff_base, eff_to = parse_rev_range(rev_range, cwd=repo_root)

    signals: list[StructuralSignal] = []

    for diff_file in parsed.files:
        if diff_file.is_binary:
            continue

        fname = PurePosixPath(diff_file.path.replace("\\", "/")).name.lower()
        if fname in _DEPENDENCY_FILES or (fname.startswith("requirements") and fname.endswith(".txt")):
            signals.append(
                StructuralSignal(
                    kind="dependency-changed",
                    severity="low",
                    file_path=diff_file.path,
                    line=None,
                    message=f"Dependency manifest '{diff_file.path}' modified (+{diff_file.additions}/-{diff_file.deletions}).",
                )
            )

        if _is_migration_or_sql(diff_file.path):
            for hunk in diff_file.hunks:
                for ln in hunk.lines:
                    if ln.kind != "add" or is_comment_line(ln.content, diff_file.language):
                        continue
                    code_part = ln.content.split("--", 1)[0] if diff_file.language == "sql" else ln.content
                    if _DESTRUCTIVE_SQL_RE.search(code_part):
                        signals.append(
                            StructuralSignal(
                                kind="destructive-sql",
                                severity="high",
                                file_path=diff_file.path,
                                line=ln.new_lineno,
                                message="Destructive DDL statement (DROP/TRUNCATE) in migration or SQL file.",
                            )
                        )

        if repo_root is not None and diff_file.language == "python":
            signals.extend(
                _python_ast_signals(
                    diff_file,
                    repo_root,
                    base_ref=eff_base,
                    to_ref=eff_to,
                    staged=staged,
                )
            )

    return signals

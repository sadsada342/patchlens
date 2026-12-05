"""Git subprocess wrappers and unified diff parser."""

from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Literal, Sequence

_DIFF_HEADER_RE = re.compile(r'^diff --git ("?a/.+?"?|a/\S+) ("?b/.+?"?|b/\S+)$')
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")

_EXT_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cc": "cpp",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".ps1": "powershell",
    ".sql": "sql",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".xml": "xml",
    ".md": "markdown",
    ".txt": "text",
}

_NAME_LANGUAGE_MAP: dict[str, str] = {
    "Dockerfile": "dockerfile",
    "Makefile": "makefile",
    "Jenkinsfile": "groovy",
}


class GitError(RuntimeError):
    """Raised when a git command fails or git is unavailable."""


@dataclass
class DiffLine:
    kind: Literal["add", "del", "context"]
    content: str
    old_lineno: int | None
    new_lineno: int | None


@dataclass
class DiffHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    header: str
    lines: list[DiffLine] = field(default_factory=list)


@dataclass
class DiffFile:
    old_path: str
    new_path: str
    status: str
    language: str
    is_binary: bool = False
    hunks: list[DiffHunk] = field(default_factory=list)

    @property
    def path(self) -> str:
        return self.new_path if self.new_path and self.new_path != "/dev/null" else self.old_path

    @property
    def additions(self) -> int:
        return sum(1 for hunk in self.hunks for line in hunk.lines if line.kind == "add")

    @property
    def deletions(self) -> int:
        return sum(1 for hunk in self.hunks for line in hunk.lines if line.kind == "del")


@dataclass
class ParsedDiff:
    files: list[DiffFile] = field(default_factory=list)
    ignored_files: list[str] = field(default_factory=list)
    truncated: bool = False
    raw_chars: int = 0

    @property
    def total_additions(self) -> int:
        return sum(f.additions for f in self.files)

    @property
    def total_deletions(self) -> int:
        return sum(f.deletions for f in self.files)

    @property
    def file_count(self) -> int:
        return len(self.files)


def _run_git(args: list[str], cwd: Path | str | None = None) -> str:
    work_dir = str(cwd) if cwd is not None else None
    try:
        # Force UTF-8 with replacement so Windows locale defaults do not crash on non-ASCII diffs.
        proc = subprocess.run(
            ["git", *args],
            cwd=work_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitError("git executable not found in PATH") from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise GitError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout


def get_repo_root(cwd: Path | str | None = None) -> Path:
    out = _run_git(["rev-parse", "--show-toplevel"], cwd=cwd).strip()
    return Path(out)


def get_current_branch(cwd: Path | str | None = None) -> str:
    try:
        branch = _run_git(["symbolic-ref", "--short", "HEAD"], cwd=cwd).strip()
        if branch:
            return branch
    except GitError:
        pass
    try:
        short_sha = _run_git(["rev-parse", "--short", "HEAD"], cwd=cwd).strip()
        if short_sha:
            return f"HEAD@{short_sha}"
    except GitError:
        pass
    return "HEAD"


def get_commit_log(
    cwd: Path | str | None = None,
    *,
    rev_range: str | None = None,
    limit: int = 20,
) -> list[str]:
    args = ["log", f"-n{limit}", "--pretty=format:%h %s"]
    if rev_range:
        args.append(rev_range)
    try:
        out = _run_git(args, cwd=cwd)
    except GitError:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def get_git_diff(
    cwd: Path | str | None = None,
    *,
    staged: bool = False,
    rev_range: str | None = None,
) -> str:
    if staged and rev_range:
        raise ValueError("Cannot combine --staged with --range.")

    args = ["diff", "--no-color", "--unified=3"]
    if staged:
        args.append("--cached")
    elif rev_range:
        args.append(rev_range)
    return _run_git(args, cwd=cwd)


def detect_language(path: str) -> str:
    pure = PurePosixPath(path.replace("\\", "/"))
    if pure.name in _NAME_LANGUAGE_MAP:
        return _NAME_LANGUAGE_MAP[pure.name]
    return _EXT_LANGUAGE_MAP.get(pure.suffix.lower(), "text")


def should_ignore(path: str, patterns: Sequence[str]) -> bool:
    if not patterns:
        return False
    norm = path.replace("\\", "/").lstrip("./")
    if not norm:
        return False

    parts = norm.split("/")
    basename = parts[-1]

    for pattern in patterns:
        pat = pattern.replace("\\", "/").strip()
        if not pat:
            continue
        if fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(basename, pat):
            return True
        if pat.endswith("/*"):
            prefix = pat[:-2].rstrip("/")
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
        for idx in range(len(parts)):
            sub = "/".join(parts[idx:])
            if fnmatch.fnmatch(sub, pat):
                return True
    return False


def _clean_diff_path(raw: str, prefix: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if value.startswith(prefix):
        return value[len(prefix) :]
    return value


def _split_git_header_paths(line: str) -> tuple[str, str]:
    match = _DIFF_HEADER_RE.match(line)
    if match:
        return _clean_diff_path(match.group(1), "a/"), _clean_diff_path(match.group(2), "b/")

    rest = line[len("diff --git ") :].strip()
    marker = " b/"
    idx = rest.find(marker)
    if idx != -1:
        old_p = _clean_diff_path(rest[:idx], "a/")
        new_p = _clean_diff_path(rest[idx + 1 :], "b/")
        return old_p, new_p
    return rest, rest


def parse_unified_diff(
    raw_diff: str,
    ignore_patterns: Sequence[str] | None = None,
    max_chars: int | None = None,
) -> ParsedDiff:
    """Parse git unified diff output into structured files, hunks, and lines."""
    if not raw_diff:
        return ParsedDiff(raw_chars=0)

    patterns = tuple(ignore_patterns or ())
    files: list[DiffFile] = []
    ignored_files: list[str] = []
    truncated = False

    current_file: DiffFile | None = None
    current_hunk: DiffHunk | None = None
    skip_current_file = False
    old_line = 0
    new_line = 0
    accumulated_chars = 0

    def _finalize_current() -> None:
        if current_file is not None and not skip_current_file:
            files.append(current_file)

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            if max_chars is not None and accumulated_chars >= max_chars:
                truncated = True
                break
            _finalize_current()
            old_path, new_path = _split_git_header_paths(line)
            candidate_path = new_path or old_path
            if should_ignore(candidate_path, patterns):
                ignored_files.append(candidate_path)
                current_file = None
                current_hunk = None
                skip_current_file = True
                continue

            skip_current_file = False
            current_file = DiffFile(
                old_path=old_path,
                new_path=new_path,
                status="modified",
                language=detect_language(candidate_path),
            )
            current_hunk = None
            accumulated_chars += len(line) + 1
            continue

        if current_file is None or skip_current_file:
            continue

        if max_chars is not None and accumulated_chars >= max_chars:
            truncated = True
            break

        accumulated_chars += len(line) + 1

        if line.startswith("new file mode "):
            current_file.status = "added"
        elif line.startswith("deleted file mode "):
            current_file.status = "deleted"
        elif line.startswith("rename from "):
            current_file.status = "renamed"
            current_file.old_path = line[len("rename from ") :].strip()
        elif line.startswith("rename to "):
            current_file.status = "renamed"
            current_file.new_path = line[len("rename to ") :].strip()
            current_file.language = detect_language(current_file.new_path)
        elif line.startswith("Binary files ") and line.endswith(" differ"):
            current_file.is_binary = True
        elif line == "GIT binary patch":
            current_file.is_binary = True
        elif line.startswith("--- "):
            path = line[4:].strip()
            if path != "/dev/null":
                current_file.old_path = _clean_diff_path(path, "a/")
        elif line.startswith("+++ "):
            path = line[4:].strip()
            if path != "/dev/null":
                current_file.new_path = _clean_diff_path(path, "b/")
                current_file.language = detect_language(current_file.new_path)
        elif line.startswith("@@ "):
            match = _HUNK_HEADER_RE.match(line)
            if not match:
                continue
            old_start = int(match.group(1))
            # Unified diff omits ",count" when a hunk affects a single line.
            old_count = int(match.group(2)) if match.group(2) is not None else 1
            new_start = int(match.group(3))
            new_count = int(match.group(4)) if match.group(4) is not None else 1
            header = match.group(5).strip()
            current_hunk = DiffHunk(
                old_start=old_start,
                old_count=old_count,
                new_start=new_start,
                new_count=new_count,
                header=header,
            )
            current_file.hunks.append(current_hunk)
            old_line = old_start
            new_line = new_start
        elif current_hunk is not None:
            if line == r"\ No newline at end of file":
                continue
            if line.startswith("+"):
                current_hunk.lines.append(
                    DiffLine(kind="add", content=line[1:], old_lineno=None, new_lineno=new_line)
                )
                new_line += 1
            elif line.startswith("-"):
                current_hunk.lines.append(
                    DiffLine(kind="del", content=line[1:], old_lineno=old_line, new_lineno=None)
                )
                old_line += 1
            elif line.startswith(" "):
                current_hunk.lines.append(
                    DiffLine(kind="context", content=line[1:], old_lineno=old_line, new_lineno=new_line)
                )
                old_line += 1
                new_line += 1

    _finalize_current()
    return ParsedDiff(
        files=files,
        ignored_files=ignored_files,
        truncated=truncated,
        raw_chars=len(raw_diff),
    )


def format_diff_for_prompt(parsed: ParsedDiff, max_chars: int = 60000) -> tuple[str, bool]:
    """Render parsed diff into a line-numbered text block suitable for LLM prompts."""
    chunks: list[str] = []
    size = 0
    truncated = parsed.truncated

    for diff_file in parsed.files:
        header = f"=== File: {diff_file.path} ({diff_file.status}, {diff_file.language}) ==="
        block_lines = [header]
        if diff_file.is_binary:
            block_lines.append("[binary file]")
        else:
            for hunk in diff_file.hunks:
                hunk_sig = (
                    f"@@ -{hunk.old_start},{hunk.old_count} "
                    f"+{hunk.new_start},{hunk.new_count} @@"
                )
                if hunk.header:
                    hunk_sig = f"{hunk_sig} {hunk.header}"
                block_lines.append(hunk_sig)
                for diff_line in hunk.lines:
                    if diff_line.kind == "add":
                        block_lines.append(f"[L{diff_line.new_lineno}] + {diff_line.content}")
                    elif diff_line.kind == "del":
                        block_lines.append(f"[L{diff_line.old_lineno}] - {diff_line.content}")
                    else:
                        block_lines.append(f"[L{diff_line.new_lineno}]   {diff_line.content}")

        block_text = "\n".join(block_lines) + "\n"
        if size + len(block_text) > max_chars:
            remaining = max_chars - size
            if remaining > len(header) + 20:
                chunks.append(block_text[:remaining].rstrip() + "\n... [truncated]")
            truncated = True
            break
        chunks.append(block_text)
        size += len(block_text)

    return "\n".join(chunks).strip(), truncated

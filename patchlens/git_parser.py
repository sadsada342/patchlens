from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
import hashlib
from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Literal, Sequence

_DIFF_HEADER_RE = re.compile(r'^diff --git ("?a/.+?"?|a/\S+) ("?b/.+?"?|b/\S+)$')
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_OCTAL_ESCAPE_RE = re.compile(r"\\([0-7]{3})")

_EXT_LANG: dict[str, str] = {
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
    ".kts": "kotlin",
    ".swift": "swift",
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
    ".ini": "ini",
    ".tf": "hcl",
    ".xml": "xml",
    ".md": "markdown",
    ".rst": "text",
    ".txt": "text",
}

_FILENAME_LANG: dict[str, str] = {
    "Dockerfile": "dockerfile",
    "Containerfile": "dockerfile",
    "Makefile": "makefile",
    "GNUmakefile": "makefile",
    "Jenkinsfile": "groovy",
    "Justfile": "makefile",
}


class GitError(RuntimeError):
    """Raised when invoking git fails or the working directory is not a repo."""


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
    old_mode: str = ""
    new_mode: str = ""
    hunks: list[DiffHunk] = field(default_factory=list)

    @property
    def path(self) -> str:
        return self.new_path if self.new_path and self.new_path != "/dev/null" else self.old_path

    @property
    def additions(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "add")

    @property
    def deletions(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "del")

    @property
    def churn(self) -> int:
        return self.additions + self.deletions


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
    def total_churn(self) -> int:
        return self.total_additions + self.total_deletions

    @property
    def file_count(self) -> int:
        return len(self.files)


def validate_git_ref(value: str, label: str = "git ref") -> str:
    """Reject flag-like refs (leading '-') or control/whitespace characters."""
    val = value.strip()
    if not val:
        raise ValueError(f"{label} cannot be empty")
    if val.startswith("-"):
        raise ValueError(f"invalid {label} '{value}': cannot start with '-'")
    if any(ch.isspace() or ord(ch) < 32 for ch in val):
        raise ValueError(f"invalid {label} '{value}': contains whitespace or control characters")
    return val


def _run_git(args: list[str], cwd: Path | str | None = None) -> str:
    work_dir = str(cwd) if cwd is not None else None
    try:
        # Windows default codepages choke on UTF-8 symbols in diffs unless forced.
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
        raise GitError("git not found in PATH") from exc

    if proc.returncode != 0:
        msg = proc.stderr.strip() or proc.stdout.strip() or f"exit status {proc.returncode}"
        raise GitError(f"git {' '.join(args)} failed: {msg}")
    return proc.stdout


def get_git_version() -> str:
    return _run_git(["--version"]).strip()


def get_repo_root(cwd: Path | str | None = None) -> Path:
    return Path(_run_git(["rev-parse", "--show-toplevel"], cwd=cwd).strip())


def get_git_dir(cwd: Path | str | None = None) -> Path:
    """Resolve the actual .git directory (works for submodules and worktrees)."""
    raw = _run_git(["rev-parse", "--git-dir"], cwd=cwd).strip()
    path = Path(raw)
    if path.is_absolute():
        return path
    base = Path(cwd) if cwd is not None else Path.cwd()
    return (base / path).resolve()


def get_current_branch(cwd: Path | str | None = None) -> str:
    try:
        branch = _run_git(["symbolic-ref", "--short", "HEAD"], cwd=cwd).strip()
        if branch:
            return branch
    except GitError:
        pass
    try:
        sha = _run_git(["rev-parse", "--short", "HEAD"], cwd=cwd).strip()
        if sha:
            return f"HEAD@{sha}"
    except GitError:
        pass
    return "HEAD"


def parse_rev_range(rev_range: str | None, cwd: Path | str | None = None) -> tuple[str | None, str | None]:
    """Resolve a git revision or range expression into (base_ref, to_ref)."""
    if not rev_range or not rev_range.strip():
        return None, None
    cleaned = validate_git_ref(rev_range, "revision range")
    if "..." in cleaned:
        left, right = cleaned.split("...", 1)
        left_ref = validate_git_ref(left or "HEAD", "base ref")
        to_ref = validate_git_ref(right or "HEAD", "target ref")
        try:
            merge_base = _run_git(["merge-base", left_ref, to_ref], cwd=cwd).strip()
            if merge_base:
                return merge_base, to_ref
        except GitError:
            pass
        return left_ref, to_ref
    if ".." in cleaned:
        left, right = cleaned.split("..", 1)
        left_ref = validate_git_ref(left or "HEAD", "base ref")
        to_ref = validate_git_ref(right or "HEAD", "target ref")
        return left_ref, to_ref
    return cleaned, None


def get_commit_log(
    cwd: Path | str | None = None,
    *,
    rev_range: str | None = None,
    limit: int = 20,
) -> list[str]:
    args = ["log", f"-n{limit}", "--pretty=format:%h %s"]
    if rev_range:
        cleaned = validate_git_ref(rev_range, "revision range")
        args.extend([cleaned, "--"])
    try:
        out = _run_git(args, cwd=cwd)
    except GitError:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def get_staged_files(cwd: Path | str | None = None) -> list[str]:
    out = _run_git(["diff", "--cached", "--name-only"], cwd=cwd)
    return [line.strip() for line in out.splitlines() if line.strip()]


def get_untracked_files(cwd: Path | str | None = None) -> list[str]:
    try:
        out = _run_git(["ls-files", "--others", "--exclude-standard"], cwd=cwd)
    except GitError:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def get_file_at_ref(ref: str, rel_path: str, cwd: Path | str | None = None) -> str | None:
    if ref:
        ref = validate_git_ref(ref, "git ref")
    if "\x00" in rel_path or "\n" in rel_path or "\r" in rel_path:
        raise ValueError("invalid file path for git show")
    posix_rel = rel_path.replace("\\", "/").lstrip("./")
    spec = f"{ref}:{posix_rel}" if ref else f":{posix_rel}"
    try:
        return _run_git(["show", spec], cwd=cwd)
    except GitError:
        return None


def get_latest_tag(cwd: Path | str | None = None) -> str | None:
    try:
        tag = _run_git(["describe", "--tags", "--abbrev=0"], cwd=cwd).strip()
        return tag or None
    except GitError:
        return None


def get_status_fingerprint(cwd: Path | str | None = None, *, staged: bool = False) -> str:
    """Hash current working tree or index state to detect edits in watch mode."""
    porcelain = _run_git(["status", "--porcelain"], cwd=cwd)
    if staged:
        staged_lines = "\n".join(line for line in porcelain.splitlines() if line and line[0] not in {" ", "?"})
        parts = [staged_lines, _run_git(["diff", "--cached", "--no-color"], cwd=cwd)]
    else:
        parts = [
            porcelain,
            _run_git(["diff", "--no-color"], cwd=cwd),
            _run_git(["diff", "--cached", "--no-color"], cwd=cwd),
        ]
    return hashlib.sha256("\0".join(parts).encode("utf-8", errors="replace")).hexdigest()


def get_git_diff(
    cwd: Path | str | None = None,
    *,
    staged: bool = False,
    rev_range: str | None = None,
) -> str:
    if staged and rev_range:
        raise ValueError("cannot combine --staged with --range")

    args = ["diff", "--no-color", "--unified=3"]
    if staged:
        args.append("--cached")
    elif rev_range:
        cleaned = validate_git_ref(rev_range, "revision range")
        args.extend([cleaned, "--"])
    return _run_git(args, cwd=cwd)


def detect_language(path: str) -> str:
    pure = PurePosixPath(path.replace("\\", "/"))
    if pure.name in _FILENAME_LANG:
        return _FILENAME_LANG[pure.name]
    if pure.name.startswith("Dockerfile."):
        return "dockerfile"
    return _EXT_LANG.get(pure.suffix.lower(), "text")


def should_ignore(path: str, patterns: Sequence[str]) -> bool:
    if not patterns:
        return False
    norm = path.replace("\\", "/").lstrip("./")
    if not norm:
        return False

    parts = norm.split("/")
    basename = parts[-1]

    for raw_pat in patterns:
        pat = raw_pat.replace("\\", "/").strip()
        if not pat:
            continue
        if fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(basename, pat):
            return True
        if pat.endswith("/*"):
            prefix = pat[:-2].rstrip("/")
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
        for idx in range(len(parts)):
            if fnmatch.fnmatch("/".join(parts[idx:]), pat):
                return True
    return False


def _unquote_git_path(raw: str) -> str:
    """Decode C-style quoted paths emitted by git for spaces or non-ASCII bytes."""
    val = raw.strip()
    if not (len(val) >= 2 and val[0] == '"' and val[-1] == '"'):
        return val
    inner = val[1:-1]
    buf = bytearray()
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch == "\\" and i + 1 < len(inner):
            octal = _OCTAL_ESCAPE_RE.match(inner, i)
            if octal:
                buf.append(int(octal.group(1), 8))
                i = octal.end()
                continue
            nxt = inner[i + 1]
            escape_map = {"n": b"\n", "t": b"\t", "r": b"\r", '"': b'"', "\\": b"\\"}
            buf.extend(escape_map.get(nxt, nxt.encode("utf-8")))
            i += 2
            continue
        buf.extend(ch.encode("utf-8"))
        i += 1
    return buf.decode("utf-8", errors="replace")


def _strip_diff_prefix(raw: str, prefix: str) -> str:
    decoded = _unquote_git_path(raw)
    if decoded.startswith(prefix):
        return decoded[len(prefix) :]
    return decoded


def _parse_git_header(line: str) -> tuple[str, str]:
    match = _DIFF_HEADER_RE.match(line)
    if match:
        return _strip_diff_prefix(match.group(1), "a/"), _strip_diff_prefix(match.group(2), "b/")

    rest = line[len("diff --git ") :].strip()
    marker = " b/"
    idx = rest.find(marker)
    if idx != -1:
        return _strip_diff_prefix(rest[:idx], "a/"), _strip_diff_prefix(rest[idx + 1 :], "b/")
    return rest, rest


def parse_unified_diff(
    raw_diff: str,
    ignore_patterns: Sequence[str] | None = None,
    max_chars: int | None = None,
) -> ParsedDiff:
    if not raw_diff:
        return ParsedDiff(raw_chars=0)

    patterns = tuple(ignore_patterns or ())
    files: list[DiffFile] = []
    ignored: list[str] = []
    truncated = False

    cur_file: DiffFile | None = None
    cur_hunk: DiffHunk | None = None
    skip_file = False
    old_line = 0
    new_line = 0
    old_rem = 0
    new_rem = 0
    seen_chars = 0

    def flush() -> None:
        if cur_file is not None and not skip_file:
            files.append(cur_file)

    for line in raw_diff.splitlines():
        # Inside an active hunk's remaining line counts, '+' / '-' lines (like '++ x' or '--- sql comment')
        # belong to file content and must never be parsed as diff headers.
        if cur_hunk is not None and (old_rem > 0 or new_rem > 0) and not skip_file and cur_file is not None:
            if max_chars is not None and seen_chars >= max_chars:
                truncated = True
                break
            seen_chars += len(line) + 1
            if line == r"\ No newline at end of file":
                continue
            if line.startswith("+"):
                cur_hunk.lines.append(DiffLine("add", line[1:], None, new_line))
                new_line += 1
                new_rem = max(0, new_rem - 1)
                continue
            if line.startswith("-"):
                cur_hunk.lines.append(DiffLine("del", line[1:], old_line, None))
                old_line += 1
                old_rem = max(0, old_rem - 1)
                continue
            if line.startswith(" ") or line == "":
                content = line[1:] if line.startswith(" ") else ""
                cur_hunk.lines.append(DiffLine("context", content, old_line, new_line))
                old_line += 1
                new_line += 1
                old_rem = max(0, old_rem - 1)
                new_rem = max(0, new_rem - 1)
                continue

        if line.startswith("diff --git "):
            if max_chars is not None and seen_chars >= max_chars:
                truncated = True
                break
            flush()
            old_p, new_p = _parse_git_header(line)
            target = new_p or old_p
            if should_ignore(target, patterns):
                ignored.append(target)
                cur_file = None
                cur_hunk = None
                old_rem = 0
                new_rem = 0
                skip_file = True
                continue

            skip_file = False
            cur_file = DiffFile(
                old_path=old_p,
                new_path=new_p,
                status="modified",
                language=detect_language(target),
            )
            cur_hunk = None
            old_rem = 0
            new_rem = 0
            seen_chars += len(line) + 1
            continue

        if cur_file is None or skip_file:
            continue

        if max_chars is not None and seen_chars >= max_chars:
            truncated = True
            break

        seen_chars += len(line) + 1

        if line.startswith("new file mode "):
            cur_file.status = "added"
            cur_file.new_mode = line.split()[-1]
        elif line.startswith("deleted file mode "):
            cur_file.status = "deleted"
            cur_file.old_mode = line.split()[-1]
        elif line.startswith("old mode "):
            cur_file.old_mode = line.split()[-1]
        elif line.startswith("new mode "):
            cur_file.new_mode = line.split()[-1]
        elif line.startswith("rename from "):
            cur_file.status = "renamed"
            cur_file.old_path = _unquote_git_path(line[len("rename from ") :])
        elif line.startswith("rename to "):
            cur_file.status = "renamed"
            cur_file.new_path = _unquote_git_path(line[len("rename to ") :])
            cur_file.language = detect_language(cur_file.new_path)
        elif (line.startswith("Binary files ") and line.endswith(" differ")) or line == "GIT binary patch":
            cur_file.is_binary = True
        elif line.startswith("--- "):
            p = line[4:].strip()
            if p != "/dev/null":
                cur_file.old_path = _strip_diff_prefix(p, "a/")
        elif line.startswith("+++ "):
            p = line[4:].strip()
            if p != "/dev/null":
                cur_file.new_path = _strip_diff_prefix(p, "b/")
                cur_file.language = detect_language(cur_file.new_path)
        elif line.startswith("@@ "):
            m = _HUNK_HEADER_RE.match(line)
            if not m:
                continue
            old_start = int(m.group(1))
            # git omits ",1" when a hunk touches a single line.
            old_count = int(m.group(2)) if m.group(2) is not None else 1
            new_start = int(m.group(3))
            new_count = int(m.group(4)) if m.group(4) is not None else 1
            cur_hunk = DiffHunk(
                old_start=old_start,
                old_count=old_count,
                new_start=new_start,
                new_count=new_count,
                header=m.group(5).strip(),
            )
            cur_file.hunks.append(cur_hunk)
            old_line = old_start
            new_line = new_start
            old_rem = old_count
            new_rem = new_count
        elif cur_hunk is not None:
            if line == r"\ No newline at end of file":
                continue
            if line.startswith("+"):
                cur_hunk.lines.append(DiffLine("add", line[1:], None, new_line))
                new_line += 1
            elif line.startswith("-"):
                cur_hunk.lines.append(DiffLine("del", line[1:], old_line, None))
                old_line += 1
            elif line.startswith(" "):
                cur_hunk.lines.append(DiffLine("context", line[1:], old_line, new_line))
                old_line += 1
                new_line += 1

    flush()
    return ParsedDiff(
        files=files,
        ignored_files=ignored,
        truncated=truncated,
        raw_chars=len(raw_diff),
    )


def format_diff_for_prompt(parsed: ParsedDiff, max_chars: int = 60000) -> tuple[str, bool]:
    chunks: list[str] = []
    size = 0
    truncated = parsed.truncated

    for f in parsed.files:
        header = f"--- {f.path} ({f.status}, {f.language}) ---"
        lines = [header]
        if f.is_binary:
            lines.append("[binary file]")
        else:
            for hunk in f.hunks:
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

        block = "\n".join(lines) + "\n"
        if size + len(block) > max_chars:
            remaining = max_chars - size
            if remaining > len(header) + 20:
                chunks.append(block[:remaining].rstrip() + "\n... [truncated]")
            truncated = True
            break
        chunks.append(block)
        size += len(block)

    return "\n".join(chunks).strip(), truncated

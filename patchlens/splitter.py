from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath

from patchlens.git_parser import DiffFile, ParsedDiff
from patchlens.metrics import is_test_file

_DEP_FILENAMES = {
    "pyproject.toml",
    "package.json",
    "package-lock.json",
    "poetry.lock",
    "cargo.toml",
    "cargo.lock",
    "go.mod",
    "go.sum",
    "requirements.txt",
    "requirements-dev.txt",
}


@dataclass
class CommitGroup:
    label: str
    suggested_message: str
    files: list[str]
    reason: str
    additions: int
    deletions: int


def _stem_key(path: str) -> str:
    name = PurePosixPath(path.replace("\\", "/")).stem.lower()
    for prefix in ("test_",):
        if name.startswith(prefix):
            name = name[len(prefix) :]
    for suffix in ("_test", ".test", ".spec"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name


def _classify_bucket(df: DiffFile) -> tuple[str, str, str]:
    norm = df.path.replace("\\", "/")
    fname = PurePosixPath(norm).name.lower()

    if norm.startswith(".github/") or fname in {".gitlab-ci.yml", "jenkinsfile"}:
        return ("ci", "ci: update workflow and repository templates", "CI/CD configuration")
    if fname in _DEP_FILENAMES or norm.endswith(".lock"):
        return ("deps", "chore(deps): update dependency manifests", "Dependencies & lockfiles")
    if df.language in {"markdown", "text"}:
        return ("docs", "docs: update documentation", "Documentation")
    if is_test_file(norm):
        return (f"mod:{_stem_key(norm)}", "", "Module source and tests")
    if df.language in {"json", "yaml", "toml", "ini"}:
        return ("config", "chore(config): update configuration files", "Configuration")
    return (f"mod:{_stem_key(norm)}", "", "Module source and tests")


def suggest_commit_splits(parsed: ParsedDiff) -> list[CommitGroup]:
    """Group changed files into coherent commits (pairing tests with matching modules)."""
    if parsed.file_count == 0:
        return []

    buckets: dict[str, list[DiffFile]] = {}
    meta: dict[str, tuple[str, str]] = {}

    for df in parsed.files:
        key, msg, reason = _classify_bucket(df)
        buckets.setdefault(key, []).append(df)
        meta[key] = (msg, reason)

    groups: list[CommitGroup] = []
    for key, files in buckets.items():
        add_total = sum(f.additions for f in files)
        del_total = sum(f.deletions for f in files)
        paths = [f.path for f in files]
        preset_msg, reason = meta[key]

        if key.startswith("mod:"):
            mod_name = key[4:] or "core"
            has_src = any(not is_test_file(f.path) for f in files)
            has_tests = any(is_test_file(f.path) for f in files)
            if not has_src and has_tests:
                label = f"test:{mod_name}"
                suggested = f"test({mod_name}): update {mod_name} tests"
                reason = "Test-only changes"
            elif all(f.status == "added" for f in files if not is_test_file(f.path)):
                label = mod_name
                suggested = f"feat({mod_name}): add {mod_name}"
            elif del_total > add_total:
                label = mod_name
                suggested = f"refactor({mod_name}): simplify {mod_name}"
            else:
                label = mod_name
                suggested = f"feat({mod_name}): update {mod_name}"
                if has_src and has_tests:
                    reason = "Source edits paired with matching tests"
        else:
            label = key
            suggested = preset_msg

        groups.append(
            CommitGroup(
                label=label,
                suggested_message=suggested,
                files=paths,
                reason=reason,
                additions=add_total,
                deletions=del_total,
            )
        )

    groups.sort(key=lambda g: (g.label in {"ci", "deps", "docs"}, -(g.additions + g.deletions), g.label))
    return groups

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
import re

from patchlens.git_parser import DiffFile, ParsedDiff

_TEST_PATH_HINTS = (
    "test/",
    "tests/",
    "__tests__/",
    "spec/",
    "specs/",
)
_BRANCH_TOKENS_RE = re.compile(
    r"\b(?:if|elif|else\s+if|for|while|except|catch|case|switch)\b|&&|\|\||\?"
)
_DOC_LANGUAGES = {"markdown", "text"}
_CONFIG_LANGUAGES = {"json", "yaml", "toml", "ini", "xml"}


@dataclass
class FileHotspot:
    path: str
    language: str
    status: str
    additions: int
    deletions: int
    branch_delta: int

    @property
    def churn(self) -> int:
        return self.additions + self.deletions


@dataclass
class DiffMetrics:
    files_changed: int = 0
    source_files: int = 0
    test_files: int = 0
    doc_files: int = 0
    binary_files: int = 0
    additions: int = 0
    deletions: int = 0
    branch_delta: int = 0
    languages: dict[str, int] = field(default_factory=dict)
    hotspots: list[FileHotspot] = field(default_factory=list)


def is_test_file(path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    pure = PurePosixPath(norm)
    name = pure.name

    if any(hint in f"/{norm}" for hint in _TEST_PATH_HINTS):
        return True
    if name.startswith("test_") or name.endswith("_test.py") or name.endswith("_test.go"):
        return True
    if ".test." in name or ".spec." in name:
        return True
    return False


def is_source_file(diff_file: DiffFile) -> bool:
    if diff_file.is_binary:
        return False
    if is_test_file(diff_file.path):
        return False
    return diff_file.language not in _DOC_LANGUAGES and diff_file.language not in _CONFIG_LANGUAGES


def _file_branch_delta(diff_file: DiffFile) -> int:
    if diff_file.is_binary or diff_file.language in _DOC_LANGUAGES or diff_file.language in _CONFIG_LANGUAGES:
        return 0
    delta = 0
    for hunk in diff_file.hunks:
        for line in hunk.lines:
            if line.kind == "add":
                delta += len(_BRANCH_TOKENS_RE.findall(line.content))
            elif line.kind == "del":
                delta -= len(_BRANCH_TOKENS_RE.findall(line.content))
    return delta


def compute_metrics(parsed: ParsedDiff, *, top_n: int = 5) -> DiffMetrics:
    languages: dict[str, int] = {}
    hotspots: list[FileHotspot] = []
    source_files = 0
    test_files = 0
    doc_files = 0
    binary_files = 0
    total_branch_delta = 0

    for f in parsed.files:
        if f.is_binary:
            binary_files += 1
        elif is_test_file(f.path):
            test_files += 1
        elif f.language in _DOC_LANGUAGES:
            doc_files += 1
        elif is_source_file(f):
            source_files += 1

        languages[f.language] = languages.get(f.language, 0) + f.churn
        b_delta = _file_branch_delta(f)
        total_branch_delta += b_delta
        hotspots.append(
            FileHotspot(
                path=f.path,
                language=f.language,
                status=f.status,
                additions=f.additions,
                deletions=f.deletions,
                branch_delta=b_delta,
            )
        )

    hotspots.sort(key=lambda h: (h.churn, abs(h.branch_delta), h.path), reverse=True)
    sorted_langs = dict(sorted(languages.items(), key=lambda kv: (-kv[1], kv[0])))

    return DiffMetrics(
        files_changed=parsed.file_count,
        source_files=source_files,
        test_files=test_files,
        doc_files=doc_files,
        binary_files=binary_files,
        additions=parsed.total_additions,
        deletions=parsed.total_deletions,
        branch_delta=total_branch_delta,
        languages=sorted_langs,
        hotspots=hotspots[:top_n],
    )

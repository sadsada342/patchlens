from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Literal, Sequence

from patchlens.git_parser import ParsedDiff
from patchlens.metrics import DiffMetrics

Severity = Literal["low", "medium", "high"]
RiskLevel = Literal["LOW", "MEDIUM", "HIGH"]

SEVERITY_RANK: dict[str, int] = {"low": 1, "medium": 2, "high": 3}

_SUPPRESS_RE = re.compile(
    r"(?:#|//|--|/\*|<!--)\s*patchlens\s*:\s*ignore(?:\[([^\]]+)\])?",
    re.IGNORECASE,
)

_PLACEHOLDER_HINTS = (
    "your_",
    "your-",
    "example",
    "changeme",
    "change_me",
    "dummy",
    "placeholder",
    "replace_me",
    "sample",
    "xxxx",
    "****",
)
_PLACEHOLDER_WRAP_RE = re.compile(r"^(?:<[^>\s]{1,64}>|\{[^}\s]{1,64}\}|\[[^\]\s]{1,64}\])$")
_ENV_TEMPLATE_RE = re.compile(r"\$\{[A-Za-z0-9_.-]{1,64}\}")
_EXACT_PLACEHOLDERS = frozenset({"password", "passwd", "pass", "secret", "token", "test", "none", "null"})


@dataclass(frozen=True)
class RuleMeta:
    id: str
    category: str
    default_severity: Severity
    summary: str
    example: str
    languages: tuple[str, ...] = ()


@dataclass
class Finding:
    rule_id: str
    severity: Severity
    file_path: str
    line: int | None
    message: str
    suggestion: str
    snippet: str = ""
    source: str = "heuristic"


@dataclass
class HeuristicReport:
    findings: list[Finding] = field(default_factory=list)
    risk_level: RiskLevel = "LOW"
    stats: dict[str, int] = field(default_factory=dict)


@dataclass
class RuleContext:
    parsed: ParsedDiff
    metrics: DiffMetrics
    large_diff_threshold: int = 400
    large_file_threshold: int = 250


def calculate_risk_level(findings: Sequence[Finding]) -> RiskLevel:
    high_count = sum(1 for f in findings if f.severity == "high")
    medium_count = sum(1 for f in findings if f.severity == "medium")
    low_count = sum(1 for f in findings if f.severity == "low")

    if high_count >= 1 or medium_count >= 3:
        return "HIGH"
    if medium_count >= 1 or low_count >= 5:
        return "MEDIUM"
    return "LOW"


def parse_inline_suppression(line: str) -> set[str] | Literal["*"] | None:
    """Parse `# patchlens: ignore` or `# patchlens: ignore[rule-a, rule-b]`."""
    m = _SUPPRESS_RE.search(line)
    if not m:
        return None
    raw_list = m.group(1)
    if not raw_list:
        return "*"
    ids = {part.strip() for part in raw_list.split(",") if part.strip()}
    return ids or "*"


def is_comment_line(content: str, language: str) -> bool:
    stripped = content.lstrip()
    if not stripped:
        return False
    if language in {"python", "shell", "yaml", "toml", "ruby", "dockerfile", "makefile", "ini", "hcl"}:
        return stripped.startswith("#")
    if language in {"javascript", "typescript", "go", "rust", "java", "kotlin", "swift", "c", "cpp", "csharp", "php"}:
        return stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*")
    if language == "sql":
        return stripped.startswith("--")
    return False


def is_placeholder_secret(value: str) -> bool:
    lowered = value.strip().lower()
    if len(set(lowered)) <= 2 or lowered in _EXACT_PLACEHOLDERS:
        return True
    if _PLACEHOLDER_WRAP_RE.match(lowered) or _ENV_TEMPLATE_RE.search(value.strip()):
        return True
    return any(hint in lowered for hint in _PLACEHOLDER_HINTS)


def shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts: dict[str, int] = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    length = len(text)
    entropy = 0.0
    for count in counts.values():
        p = count / length
        entropy -= p * math.log2(p)
    return entropy

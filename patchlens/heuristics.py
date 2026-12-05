"""Offline static heuristics for git diffs."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Literal, Sequence

from patchlens.git_parser import DiffFile, ParsedDiff

Severity = Literal["low", "medium", "high"]
RiskLevel = Literal["LOW", "MEDIUM", "HIGH"]

_TEXT_ONLY_LANGUAGES = {"markdown", "text"}

_PEM_HEADER_RE = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
_KNOWN_TOKEN_RE = re.compile(
    r"""(?x)
    \b(?:
        xai-[A-Za-z0-9_-]{20,}
        | sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}
        | gh[pousr]_[A-Za-z0-9]{20,}
        | AKIA[0-9A-Z]{16}
        | xox[baprs]-[A-Za-z0-9-]{10,}
        | AIza[0-9A-Za-z_-]{35}
    )\b
    """
)
_GENERIC_SECRET_ASSIGN_RE = re.compile(
    r"""(?ix)
    \b(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key|client[_-]?secret)\b
    \s*[:=]\s*
    (["'])([A-Za-z0-9_/+=-]{16,})\1
    """
)
_PASSWORD_ASSIGN_RE = re.compile(
    r"""(?ix)
    \b(?:password|passwd|db_password|db_pass)\b
    \s*[:=]\s*
    (["'])([^"'\s]{4,})\1
    """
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
    "test",
    "password",
    "xxxx",
    "****",
    "<",
    "${",
)

_EVAL_EXEC_RE = re.compile(r"\b(eval|exec)\s*\(")
_SUBPROCESS_CALL_RE = re.compile(r"\bsubprocess\.(?:run|Popen|call|check_call|check_output)\b|\bPopen\s*\(")
_SHELL_TRUE_RE = re.compile(r"\bshell\s*=\s*True\b")
_BREAKPOINT_RE = re.compile(r"\bbreakpoint\s*\(|\bi?pdb\.set_trace\s*\(")
_JS_DEBUGGER_RE = re.compile(r"^\s*debugger\s*;?\s*(?://.*)?$")
_CONSOLE_LOG_RE = re.compile(r"\bconsole\.log\s*\(")
_BARE_EXCEPT_RE = re.compile(r"^\s*except\s*:\s*(?:#.*)?$")
_TODO_FIXME_RE = re.compile(r"\b(TODO|FIXME)\b")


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


def calculate_risk_level(findings: Sequence[Finding]) -> RiskLevel:
    high_count = sum(1 for f in findings if f.severity == "high")
    medium_count = sum(1 for f in findings if f.severity == "medium")
    low_count = sum(1 for f in findings if f.severity == "low")

    if high_count >= 1 or medium_count >= 3:
        return "HIGH"
    if medium_count >= 1 or low_count >= 5:
        return "MEDIUM"
    return "LOW"


def _is_placeholder(secret_value: str) -> bool:
    lowered = secret_value.strip().lower()
    if len(set(lowered)) <= 2:
        return True
    return any(hint in lowered for hint in _PLACEHOLDER_HINTS)


def _is_comment_line(content: str, language: str) -> bool:
    stripped = content.lstrip()
    if not stripped:
        return False
    if language == "python":
        return stripped.startswith("#")
    if language in {"javascript", "typescript", "go", "rust", "java", "kotlin", "c", "cpp", "csharp", "php"}:
        return stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*")
    if language in {"shell", "yaml", "toml", "ruby", "dockerfile", "makefile"}:
        return stripped.startswith("#")
    return False


def _detect_secrets(diff_file: DiffFile, line_no: int | None, content: str) -> list[Finding]:
    found: list[Finding] = []
    snippet = content.strip()[:160]

    if _PEM_HEADER_RE.search(content):
        found.append(
            Finding(
                rule_id="secret-key",
                severity="high",
                file_path=diff_file.path,
                line=line_no,
                message="Private key block detected in added code.",
                suggestion="Remove the private key from source control and load it from a secret store or local file outside git.",
                snippet=snippet,
            )
        )
        return found

    token_match = _KNOWN_TOKEN_RE.search(content)
    if token_match and not _is_placeholder(token_match.group(0)):
        found.append(
            Finding(
                rule_id="secret-key",
                severity="high",
                file_path=diff_file.path,
                line=line_no,
                message="Possible API token or cloud credential detected.",
                suggestion="Move credentials to environment variables and rotate the exposed token if it is real.",
                snippet=snippet,
            )
        )
        return found

    generic_match = _GENERIC_SECRET_ASSIGN_RE.search(content)
    if generic_match and not _is_placeholder(generic_match.group(2)):
        found.append(
            Finding(
                rule_id="secret-key",
                severity="high",
                file_path=diff_file.path,
                line=line_no,
                message="Possible hardcoded API key or token literal.",
                suggestion="Read secrets from environment variables or a secret manager instead of committing literals.",
                snippet=snippet,
            )
        )
        return found

    pw_match = _PASSWORD_ASSIGN_RE.search(content)
    if pw_match and not _is_placeholder(pw_match.group(2)):
        found.append(
            Finding(
                rule_id="hardcoded-password",
                severity="high",
                file_path=diff_file.path,
                line=line_no,
                message="Possible hardcoded password literal.",
                suggestion="Load passwords from environment variables or a secrets vault.",
                snippet=snippet,
            )
        )

    return found


def analyze_diff(
    parsed: ParsedDiff,
    *,
    large_diff_threshold: int = 400,
    large_file_threshold: int = 250,
) -> HeuristicReport:
    """Run offline static risk checks across added lines in a parsed diff."""
    findings: list[Finding] = []

    for diff_file in parsed.files:
        if diff_file.is_binary:
            continue

        file_churn = diff_file.additions + diff_file.deletions
        if file_churn > large_file_threshold:
            findings.append(
                Finding(
                    rule_id="large-diff",
                    severity="medium",
                    file_path=diff_file.path,
                    line=None,
                    message=f"Large file change ({file_churn} lines changed in {diff_file.path}).",
                    suggestion="Consider splitting unrelated edits into smaller commits for safer review.",
                )
            )

        is_code_file = diff_file.language not in _TEXT_ONLY_LANGUAGES

        for hunk in diff_file.hunks:
            # Track recent subprocess calls across a few lines to catch multiline shell=True kwargs.
            subprocess_lookback = 0

            for diff_line in hunk.lines:
                if diff_line.kind != "add":
                    if subprocess_lookback > 0 and diff_line.kind == "context":
                        subprocess_lookback -= 1
                    continue

                content = diff_line.content
                line_no = diff_line.new_lineno
                snippet = content.strip()[:160]

                findings.extend(_detect_secrets(diff_file, line_no, content))

                if _TODO_FIXME_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="todo-fixme",
                            severity="low",
                            file_path=diff_file.path,
                            line=line_no,
                            message="New TODO/FIXME comment added.",
                            suggestion="Track follow-up work in an issue or resolve it before merging if critical.",
                            snippet=snippet,
                        )
                    )

                if not is_code_file or _is_comment_line(content, diff_file.language):
                    if subprocess_lookback > 0:
                        subprocess_lookback -= 1
                    continue

                if _EVAL_EXEC_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="dangerous-eval",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Use of eval()/exec() can execute arbitrary code.",
                            suggestion="Replace with ast.literal_eval(), explicit dispatch maps, or structured parsing.",
                            snippet=snippet,
                        )
                    )

                if diff_file.language == "python":
                    has_subprocess = bool(_SUBPROCESS_CALL_RE.search(content))
                    has_shell_true = bool(_SHELL_TRUE_RE.search(content))
                    if (has_subprocess or subprocess_lookback > 0) and has_shell_true:
                        findings.append(
                            Finding(
                                rule_id="subprocess-shell-true",
                                severity="high",
                                file_path=diff_file.path,
                                line=line_no,
                                message="subprocess called with shell=True risks command injection.",
                                suggestion="Pass an argument list with shell=False (the default).",
                                snippet=snippet,
                            )
                        )
                        subprocess_lookback = 0
                    elif has_subprocess:
                        subprocess_lookback = 6
                    elif subprocess_lookback > 0:
                        subprocess_lookback -= 1

                    if _BARE_EXCEPT_RE.match(content):
                        findings.append(
                            Finding(
                                rule_id="bare-except",
                                severity="medium",
                                file_path=diff_file.path,
                                line=line_no,
                                message="Bare 'except:' catches SystemExit and KeyboardInterrupt.",
                                suggestion="Catch specific exception classes (or Exception at minimum).",
                                snippet=snippet,
                            )
                        )

                if _BREAKPOINT_RE.search(content) or (
                    diff_file.language in {"javascript", "typescript"} and _JS_DEBUGGER_RE.match(content)
                ):
                    findings.append(
                        Finding(
                            rule_id="debug-breakpoint",
                            severity="medium",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Debug breakpoint left in code.",
                            suggestion="Remove interactive debugger statements before committing.",
                            snippet=snippet,
                        )
                    )

                if _CONSOLE_LOG_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="console-log",
                            severity="low",
                            file_path=diff_file.path,
                            line=line_no,
                            message="console.log() added.",
                            suggestion="Remove debug logging or route through the application logger.",
                            snippet=snippet,
                        )
                    )

    total_churn = parsed.total_additions + parsed.total_deletions
    if total_churn > large_diff_threshold:
        severity: Severity = "high" if total_churn > large_diff_threshold * 2.5 else "medium"
        findings.append(
            Finding(
                rule_id="large-diff",
                severity=severity,
                file_path="(diff)",
                line=None,
                message=f"Diff touches {total_churn} lines across {parsed.file_count} files.",
                suggestion="Break large patches into focused changes so defects are easier to spot.",
            )
        )

    risk_level = calculate_risk_level(findings)
    stats = {
        "files_changed": parsed.file_count,
        "additions": parsed.total_additions,
        "deletions": parsed.total_deletions,
        "high": sum(1 for f in findings if f.severity == "high"),
        "medium": sum(1 for f in findings if f.severity == "medium"),
        "low": sum(1 for f in findings if f.severity == "low"),
        "total_findings": len(findings),
    }
    return HeuristicReport(findings=findings, risk_level=risk_level, stats=stats)

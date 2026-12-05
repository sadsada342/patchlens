from __future__ import annotations

import re

from patchlens.rules.base import Finding, RuleContext, RuleMeta, is_comment_line

RULES: tuple[RuleMeta, ...] = (
    RuleMeta(
        id="debug-breakpoint",
        category="quality",
        default_severity="medium",
        summary="Leftover breakpoint(), pdb.set_trace(), or JS debugger statement.",
        example="breakpoint()",
    ),
    RuleMeta(
        id="console-log",
        category="quality",
        default_severity="low",
        summary="Added console.log() statement.",
        example="console.log(state);",
        languages=("javascript", "typescript"),
    ),
    RuleMeta(
        id="bare-except",
        category="quality",
        default_severity="medium",
        summary="Bare except: catches SystemExit and KeyboardInterrupt.",
        example="except:",
        languages=("python",),
    ),
    RuleMeta(
        id="mutable-default-arg",
        category="quality",
        default_severity="medium",
        summary="Python function default uses a mutable list or dict literal.",
        example="def add_item(item, bucket=[]):",
        languages=("python",),
    ),
    RuleMeta(
        id="todo-fixme",
        category="quality",
        default_severity="low",
        summary="New TODO, FIXME, HACK, or XXX note added.",
        example="# TODO: handle retry timeout",
    ),
    RuleMeta(
        id="broad-ignore",
        category="quality",
        default_severity="low",
        summary="Blanket lint/type suppression without a specific error code.",
        example="# type: ignore",
    ),
)

_SKIP_LANGS = {"markdown", "text"}

_BREAKPOINT_RE = re.compile(r"\bbreakpoint\s*\(|\bi?pdb\.set_trace\s*\(")
_JS_DEBUGGER_RE = re.compile(r"^\s*debugger\s*;?\s*(?://.*)?$")
_CONSOLE_LOG_RE = re.compile(r"\bconsole\.log\s*\(")
_BARE_EXCEPT_RE = re.compile(r"^\s*except\s*:(?:\s*.*)?$")
_MUTABLE_DEFAULT_RE = re.compile(r"^\s*(?:async\s+)?def\s+\w+\([^)]*=\s*(?:\[\s*\]|\{\s*\})")
_TODO_RE = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b")
_BROAD_NOQA_RE = re.compile(r"#\s*noqa\b(?!\s*:)")
_BROAD_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore\b(?!\s*\[)")
_TS_IGNORE_RE = re.compile(r"//\s*@ts-ignore\b")


def check(ctx: RuleContext) -> list[Finding]:
    findings: list[Finding] = []

    for diff_file in ctx.parsed.files:
        if diff_file.is_binary:
            continue

        is_code = diff_file.language not in _SKIP_LANGS

        for hunk in diff_file.hunks:
            for diff_line in hunk.lines:
                if diff_line.kind != "add":
                    continue

                content = diff_line.content
                line_no = diff_line.new_lineno
                snippet = content.strip()[:160]

                if _TODO_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="todo-fixme",
                            severity="low",
                            file_path=diff_file.path,
                            line=line_no,
                            message="New TODO/FIXME/HACK marker added.",
                            suggestion="File an issue or resolve before merge if blocking.",
                            snippet=snippet,
                        )
                    )

                if diff_file.language == "python" and (
                    _BROAD_NOQA_RE.search(content) or _BROAD_TYPE_IGNORE_RE.search(content)
                ):
                    findings.append(
                        Finding(
                            rule_id="broad-ignore",
                            severity="low",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Blanket lint or type ignore without error code.",
                            suggestion="Scope suppressions to specific codes, e.g. # type: ignore[arg-type].",
                            snippet=snippet,
                        )
                    )
                elif diff_file.language in {"javascript", "typescript"} and _TS_IGNORE_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="broad-ignore",
                            severity="low",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Blanket @ts-ignore suppresses all type errors on the next line.",
                            suggestion="Prefer @ts-expect-error with an explanation or fix the type mismatch.",
                            snippet=snippet,
                        )
                    )

                if not is_code or is_comment_line(content, diff_file.language):
                    continue

                if _BREAKPOINT_RE.search(content) or (
                    diff_file.language in {"javascript", "typescript"} and _JS_DEBUGGER_RE.match(content)
                ):
                    findings.append(
                        Finding(
                            rule_id="debug-breakpoint",
                            severity="medium",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Interactive debugger breakpoint left in code.",
                            suggestion="Remove debug breakpoints before committing.",
                            snippet=snippet,
                        )
                    )

                if diff_file.language in {"javascript", "typescript"} and _CONSOLE_LOG_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="console-log",
                            severity="low",
                            file_path=diff_file.path,
                            line=line_no,
                            message="console.log() left in diff.",
                            suggestion="Remove debug logging or route through your logger.",
                            snippet=snippet,
                        )
                    )

                if diff_file.language == "python":
                    if _BARE_EXCEPT_RE.match(content):
                        findings.append(
                            Finding(
                                rule_id="bare-except",
                                severity="medium",
                                file_path=diff_file.path,
                                line=line_no,
                                message="Bare 'except:' catches SystemExit and KeyboardInterrupt.",
                                suggestion="Catch specific exceptions or Exception.",
                                snippet=snippet,
                            )
                        )
                    if _MUTABLE_DEFAULT_RE.match(content):
                        findings.append(
                            Finding(
                                rule_id="mutable-default-arg",
                                severity="medium",
                                file_path=diff_file.path,
                                line=line_no,
                                message="Mutable default argument ([] or {}) in function signature.",
                                suggestion="Default to None and allocate inside the function body.",
                                snippet=snippet,
                            )
                        )

    return findings

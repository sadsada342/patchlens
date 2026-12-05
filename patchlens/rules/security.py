from __future__ import annotations

import re

from patchlens.rules.base import Finding, RuleContext, RuleMeta, is_comment_line

RULES: tuple[RuleMeta, ...] = (
    RuleMeta(
        id="dangerous-eval",
        category="security",
        default_severity="high",
        summary="Direct call to eval() or exec().",
        example="eval(user_expr)",
    ),
    RuleMeta(
        id="subprocess-shell-true",
        category="security",
        default_severity="high",
        summary="subprocess called with shell=True or os.system().",
        example="subprocess.run(cmd, shell=True)",
        languages=("python",),
    ),
    RuleMeta(
        id="unsafe-deserialization",
        category="security",
        default_severity="high",
        summary="pickle/marshal load or yaml.load() without SafeLoader.",
        example="yaml.load(payload)",
        languages=("python",),
    ),
    RuleMeta(
        id="sql-string-format",
        category="security",
        default_severity="high",
        summary="SQL query built via f-string, %, .format(), or concatenation inside execute().",
        example='cursor.execute(f"SELECT * FROM users WHERE id={uid}")',
    ),
    RuleMeta(
        id="tls-verify-disabled",
        category="security",
        default_severity="high",
        summary="TLS certificate verification disabled.",
        example="requests.get(url, verify=False)",
    ),
    RuleMeta(
        id="xss-sink",
        category="security",
        default_severity="medium",
        summary="DOM sink (innerHTML, dangerouslySetInnerHTML, document.write).",
        example="el.innerHTML = userInput;",
        languages=("javascript", "typescript", "html"),
    ),
    RuleMeta(
        id="weak-hash",
        category="security",
        default_severity="medium",
        summary="MD5 or SHA-1 used without usedforsecurity=False.",
        example="hashlib.md5(pw.encode())",
        languages=("python",),
    ),
)

_SKIP_LANGS = {"markdown", "text"}

_EVAL_EXEC_RE = re.compile(r"(?<![.\w])(eval|exec)\s*\(")
_SUBPROCESS_CALL_RE = re.compile(r"\bsubprocess\.(?:run|Popen|call|check_call|check_output)\b|\bPopen\s*\(")
_SHELL_TRUE_RE = re.compile(r"\bshell\s*=\s*True\b")
_OS_SYSTEM_RE = re.compile(r"\bos\.system\s*\(")
_PICKLE_RE = re.compile(r"\b(?:pickle|cPickle|marshal)\.loads?\s*\(")
_YAML_LOAD_RE = re.compile(r"\byaml\.load\s*\(")
_YAML_SAFE_RE = re.compile(r"\b(?:SafeLoader|CSafeLoader|BaseLoader)\b")
_SQL_EXEC_RE = re.compile(
    r"""(?ix)
    \.execute(?:many)?\s*\(\s*
    (?:
        f["'][^"']*\b(?:SELECT|INSERT|UPDATE|DELETE|DROP)\b
        | ["'][^"']*\b(?:SELECT|INSERT|UPDATE|DELETE|DROP)\b[^"']*["']\s*(?:%|\+|\.format\s*\()
    )
    """
)
_TLS_FALSE_RE = re.compile(
    r"\bverify\s*=\s*False\b|ssl\._create_unverified_context\b|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*[\"']?0[\"']?(?:\b|$)"
)
_XSS_SINK_RE = re.compile(r"\bdangerouslySetInnerHTML\b|\.innerHTML\s*=|\bdocument\.write\s*\(")
_WEAK_HASH_RE = re.compile(r"\bhashlib\.(?:md5|sha1)\s*\(")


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


def _yaml_call_has_safe_loader(hunk_lines: list, start_idx: int) -> bool:
    """Inspect yaml.load(...) across multiline arguments (ignoring Python comments)."""
    m = _YAML_LOAD_RE.search(hunk_lines[start_idx].content)
    if not m:
        return False

    depth = 0
    started = False
    parts: list[str] = []
    for offset in range(12):
        pos = start_idx + offset
        if pos >= len(hunk_lines):
            break
        ln = hunk_lines[pos]
        if ln.kind == "del":
            continue
        code = _strip_py_comment(ln.content)
        segment = code[m.start() :] if offset == 0 else code
        parts.append(segment)

        in_quote: str | None = None
        esc = False
        for ch in segment:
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
                    return bool(_YAML_SAFE_RE.search(" ".join(parts)))
    return bool(_YAML_SAFE_RE.search(" ".join(parts)))


def check(ctx: RuleContext) -> list[Finding]:
    findings: list[Finding] = []

    for diff_file in ctx.parsed.files:
        if diff_file.is_binary or diff_file.language in _SKIP_LANGS:
            continue

        for hunk in diff_file.hunks:
            # Keep a short window after subprocess.* (including context lines) so multiline kwargs catch shell=True.
            subprocess_lookback = 0

            for idx, diff_line in enumerate(hunk.lines):
                if diff_line.kind != "add":
                    if diff_line.kind == "context":
                        if diff_file.language == "python" and _SUBPROCESS_CALL_RE.search(diff_line.content):
                            subprocess_lookback = 6
                        elif subprocess_lookback > 0:
                            subprocess_lookback -= 1
                    continue

                content = diff_line.content
                if is_comment_line(content, diff_file.language):
                    if subprocess_lookback > 0:
                        subprocess_lookback -= 1
                    continue

                line_no = diff_line.new_lineno
                snippet = content.strip()[:160]

                if _EVAL_EXEC_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="dangerous-eval",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="eval()/exec() executes arbitrary code.",
                            suggestion="Use ast.literal_eval(), explicit dispatch, or a structured parser.",
                            snippet=snippet,
                        )
                    )

                if _SQL_EXEC_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="sql-string-format",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="SQL query formatted directly inside execute().",
                            suggestion="Pass parameters as a tuple/dict to execute() instead of interpolating strings.",
                            snippet=snippet,
                        )
                    )

                if _TLS_FALSE_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="tls-verify-disabled",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="TLS certificate verification disabled.",
                            suggestion="Provide a custom CA bundle instead of disabling certificate verification.",
                            snippet=snippet,
                        )
                    )

                if diff_file.language in {"javascript", "typescript", "html"} and _XSS_SINK_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="xss-sink",
                            severity="medium",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Potential DOM XSS sink.",
                            suggestion="Use textContent or sanitize HTML before inserting into the DOM.",
                            snippet=snippet,
                        )
                    )

                if diff_file.language == "python":
                    has_sub = bool(_SUBPROCESS_CALL_RE.search(content))
                    has_shell = bool(_SHELL_TRUE_RE.search(content))
                    if (has_sub or subprocess_lookback > 0) and has_shell:
                        findings.append(
                            Finding(
                                rule_id="subprocess-shell-true",
                                severity="high",
                                file_path=diff_file.path,
                                line=line_no,
                                message="subprocess called with shell=True.",
                                suggestion="Pass an argv list and leave shell=False.",
                                snippet=snippet,
                            )
                        )
                        subprocess_lookback = 0
                    elif _OS_SYSTEM_RE.search(content):
                        findings.append(
                            Finding(
                                rule_id="subprocess-shell-true",
                                severity="high",
                                file_path=diff_file.path,
                                line=line_no,
                                message="os.system() invokes a subshell.",
                                suggestion="Use subprocess.run([...], check=True) without a shell.",
                                snippet=snippet,
                            )
                        )
                    elif has_sub:
                        subprocess_lookback = 6
                    elif subprocess_lookback > 0:
                        subprocess_lookback -= 1

                    if _PICKLE_RE.search(content):
                        findings.append(
                            Finding(
                                rule_id="unsafe-deserialization",
                                severity="high",
                                file_path=diff_file.path,
                                line=line_no,
                                message="Unsafe pickle/marshal deserialization.",
                                suggestion="Prefer JSON or another data-only format for untrusted payloads.",
                                snippet=snippet,
                            )
                        )
                    elif _YAML_LOAD_RE.search(content) and not _yaml_call_has_safe_loader(hunk.lines, idx):
                        findings.append(
                            Finding(
                                rule_id="unsafe-deserialization",
                                severity="high",
                                file_path=diff_file.path,
                                line=line_no,
                                message="yaml.load() called without SafeLoader.",
                                suggestion="Use yaml.safe_load() or pass Loader=yaml.SafeLoader.",
                                snippet=snippet,
                            )
                        )

                    if _WEAK_HASH_RE.search(content) and "usedforsecurity=False" not in content:
                        findings.append(
                            Finding(
                                rule_id="weak-hash",
                                severity="medium",
                                file_path=diff_file.path,
                                line=line_no,
                                message="Weak hash algorithm (MD5/SHA-1).",
                                suggestion="Use SHA-256+ for integrity/auth, or pass usedforsecurity=False for checksums.",
                                snippet=snippet,
                            )
                        )

    return findings

from __future__ import annotations

import re

from patchlens.rules.base import (
    Finding,
    RuleContext,
    RuleMeta,
    is_placeholder_secret,
    shannon_entropy,
)

RULES: tuple[RuleMeta, ...] = (
    RuleMeta(
        id="secret-key",
        category="secrets",
        default_severity="high",
        summary="Private key block, known API token prefix, JWT, or hardcoded key literal.",
        example='API_KEY = "xai-..."',
    ),
    RuleMeta(
        id="high-entropy-secret",
        category="secrets",
        default_severity="medium",
        summary="High-entropy string assigned to a key/token/secret variable.",
        example='webhook_secret = "9fK2mP8xQ4vL7nR1zW6cT3bY"',
    ),
    RuleMeta(
        id="hardcoded-password",
        category="secrets",
        default_severity="high",
        summary="Hardcoded password literal in added code.",
        example='DB_PASSWORD = "prod-password"',
    ),
)

_PEM_HEADER_RE = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
_KNOWN_TOKEN_RE = re.compile(
    r"""(?x)
    \b(?:
        xai-[A-Za-z0-9_-]{20,}
        | sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}
        | sk_live_[0-9A-Za-z]{20,}
        | rk_live_[0-9A-Za-z]{20,}
        | gh[pousr]_[A-Za-z0-9]{20,}
        | github_pat_[A-Za-z0-9_]{20,}
        | AKIA[0-9A-Z]{16}
        | xox[baprs]-[A-Za-z0-9-]{10,}
        | AIza[0-9A-Za-z_-]{35}
    )\b
    """
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_GENERIC_SECRET_ASSIGN_RE = re.compile(
    r"""(?ix)
    \b(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key|client[_-]?secret)\b
    \s*[:=]\s*
    (["'])([A-Za-z0-9_/+=-]{16,})\1
    """
)
_UNQUOTED_SECRET_ASSIGN_RE = re.compile(
    r"""(?ix)
    \b(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key|client[_-]?secret)\b
    \s*[:=]\s*
    (?![\"'])([A-Za-z0-9_/+=-]{16,})
    """
)
_SUSPICIOUS_VAR_ASSIGN_RE = re.compile(
    r"""(?ix)
    \b[A-Za-z0-9_]*(?:secret|token|key|credential|signing|bearer)[A-Za-z0-9_]*\b
    \s*[:=]\s*
    (["'])([^"'\s]{20,})\1
    """
)
_PASSWORD_ASSIGN_RE = re.compile(
    r"""(?ix)
    \b(?:password|passwd|db_password|db_pass)\b
    \s*[:=]\s*
    (["'])([^"'\r\n]{4,})\1
    """
)
_UNQUOTED_PASSWORD_RE = re.compile(
    r"""(?ix)
    \b(?:password|passwd|db_password|db_pass)\b
    \s*[:=]\s*
    (?![\"'])([^\s#\"'\r\n]{4,})
    """
)
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_HEX_40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_NON_SECRET_UNQUOTED = frozenset({"true", "false", "null", "none", "env", "required", "optional"})


def _looks_non_secret_value(val: str) -> bool:
    if is_placeholder_secret(val):
        return True
    if val.startswith(("http://", "https://", "/", "./", "$", "os.", "env.")):
        return True
    if "(" in val or "[" in val or val.lower() in _NON_SECRET_UNQUOTED:
        return True
    if _UUID_RE.match(val) or _HEX_40_RE.match(val):
        return True
    return False


def check(ctx: RuleContext) -> list[Finding]:
    findings: list[Finding] = []

    for diff_file in ctx.parsed.files:
        if diff_file.is_binary:
            continue

        for hunk in diff_file.hunks:
            for diff_line in hunk.lines:
                if diff_line.kind != "add":
                    continue

                content = diff_line.content
                line_no = diff_line.new_lineno
                snippet = content.strip()[:160]
                matched_secret_key = False

                if _PEM_HEADER_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="secret-key",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Private key block added to diff.",
                            suggestion="Keep private keys outside the repo and load them at runtime.",
                            snippet=snippet,
                        )
                    )
                    matched_secret_key = True
                elif (tok := _KNOWN_TOKEN_RE.search(content)) and not is_placeholder_secret(tok.group(0)):
                    findings.append(
                        Finding(
                            rule_id="secret-key",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Possible API token or cloud key in added line.",
                            suggestion="Read credentials from env vars and rotate the token if it was live.",
                            snippet=snippet,
                        )
                    )
                    matched_secret_key = True
                elif _JWT_RE.search(content):
                    findings.append(
                        Finding(
                            rule_id="secret-key",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Hardcoded JWT token in added line.",
                            suggestion="Generate or inject test tokens at test runtime instead of committing signed tokens.",
                            snippet=snippet,
                        )
                    )
                    matched_secret_key = True
                elif (gen := _GENERIC_SECRET_ASSIGN_RE.search(content)) and not _looks_non_secret_value(gen.group(2)):
                    findings.append(
                        Finding(
                            rule_id="secret-key",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Hardcoded API key or token assignment.",
                            suggestion="Move secret values to environment variables or a secret store.",
                            snippet=snippet,
                        )
                    )
                    matched_secret_key = True
                elif (ugen := _UNQUOTED_SECRET_ASSIGN_RE.search(content)) and not _looks_non_secret_value(ugen.group(1)):
                    findings.append(
                        Finding(
                            rule_id="secret-key",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Hardcoded unquoted API key or token assignment.",
                            suggestion="Move secret values to environment variables or a secret store.",
                            snippet=snippet,
                        )
                    )
                    matched_secret_key = True

                if not matched_secret_key:
                    ent_match = _SUSPICIOUS_VAR_ASSIGN_RE.search(content)
                    if ent_match:
                        candidate = ent_match.group(2)
                        if not _looks_non_secret_value(candidate) and shannon_entropy(candidate) >= 4.2:
                            findings.append(
                                Finding(
                                    rule_id="high-entropy-secret",
                                    severity="medium",
                                    file_path=diff_file.path,
                                    line=line_no,
                                    message="High-entropy literal assigned to secret-like variable.",
                                    suggestion="Verify this is not a real credential; load secrets from env vars.",
                                    snippet=snippet,
                                )
                            )

                pw_match = _PASSWORD_ASSIGN_RE.search(content)
                if pw_match and not is_placeholder_secret(pw_match.group(2)):
                    findings.append(
                        Finding(
                            rule_id="hardcoded-password",
                            severity="high",
                            file_path=diff_file.path,
                            line=line_no,
                            message="Possible hardcoded password literal.",
                            suggestion="Read passwords from environment variables or a vault.",
                            snippet=snippet,
                        )
                    )
                else:
                    upw_match = _UNQUOTED_PASSWORD_RE.search(content)
                    if upw_match and not _looks_non_secret_value(upw_match.group(1)):
                        findings.append(
                            Finding(
                                rule_id="hardcoded-password",
                                severity="high",
                                file_path=diff_file.path,
                                line=line_no,
                                message="Possible hardcoded unquoted password value.",
                                suggestion="Read passwords from environment variables or a vault.",
                                snippet=snippet,
                            )
                        )

    return findings

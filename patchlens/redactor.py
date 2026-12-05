from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Sequence

from patchlens.rules.base import is_placeholder_secret

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
)
_PEM_LINE_RE = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
_KNOWN_TOKEN_RE = re.compile(
    r"""(?x)
    \b(?:
        xai-[A-Za-z0-9_-]{20,}
        | sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}
        | sk_live_[0-9A-Za-z]{20,}
        | rk_live_[0-9A-Za-z]{20,}
        | gh[pousr]_[A-Za-z0-9]{20,}
        | AKIA[0-9A-Z]{16}
        | xox[baprs]-[A-Za-z0-9-]{10,}
        | AIza[0-9A-Za-z_-]{35}
    )\b
    """
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_CONN_STR_RE = re.compile(
    r"\b((?:postgres|postgresql|mysql|mongodb|redis|amqp)s?://[^:\s/]+:)([^@\s]+)(@[^\s'\"]+)",
    re.IGNORECASE,
)
_SECRET_ASSIGN_RE = re.compile(
    r"""(?ix)
    (\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key|client[_-]?secret|password|passwd|db_password|db_pass)\b\s*[:=]\s*)(["'])([^"'\n]{4,})(\2)
    """
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


@dataclass
class RedactionResult:
    text: str
    count: int = 0
    categories: dict[str, int] = field(default_factory=dict)


def redact_text(
    text: str,
    *,
    custom_patterns: Sequence[str] = (),
    redact_emails: bool = False,
) -> RedactionResult:
    """Mask private keys, tokens, DB passwords, and custom patterns before remote upload."""
    if not text:
        return RedactionResult(text="", count=0)

    counts: dict[str, int] = {}
    total = 0

    def _tag(category: str) -> str:
        nonlocal total
        total += 1
        counts[category] = counts.get(category, 0) + 1
        return f"[REDACTED:{category}#{counts[category]}]"

    out = _PEM_BLOCK_RE.sub(lambda _m: _tag("PRIVATE_KEY"), text)
    out = _PEM_LINE_RE.sub(lambda _m: _tag("PRIVATE_KEY"), out)

    def _sub_token(m: re.Match[str]) -> str:
        val = m.group(0)
        if is_placeholder_secret(val):
            return val
        return _tag("API_KEY")

    out = _KNOWN_TOKEN_RE.sub(_sub_token, out)
    out = _JWT_RE.sub(lambda _m: _tag("JWT"), out)
    out = _CONN_STR_RE.sub(lambda m: f"{m.group(1)}{_tag('DB_PASS')}{m.group(3)}", out)

    def _sub_assign(m: re.Match[str]) -> str:
        val = m.group(3)
        if is_placeholder_secret(val) or "[REDACTED:" in val:
            return m.group(0)
        return f"{m.group(1)}{m.group(2)}{_tag('SECRET')}{m.group(4)}"

    out = _SECRET_ASSIGN_RE.sub(_sub_assign, out)

    if redact_emails:
        out = _EMAIL_RE.sub(lambda _m: _tag("EMAIL"), out)

    for raw_pat in custom_patterns:
        regex = re.compile(raw_pat)
        out = regex.sub(lambda _m: _tag("CUSTOM"), out)

    return RedactionResult(text=out, count=total, categories=counts)

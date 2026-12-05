from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
import time
from typing import Any, Callable, Sequence
import urllib.error
import urllib.request

from patchlens import __version__
from patchlens.config import Config
from patchlens.heuristics import Finding, Severity
from patchlens.providers import is_local_url

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_FENCED_BLOCK_RE = re.compile(r"```(?:json|markdown|md)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class LLMError(RuntimeError):
    """Raised when an API call fails or returns unparseable output."""


@dataclass
class ReviewComment:
    severity: Severity
    file_path: str
    line: int | None
    issue: str
    suggestion: str
    confidence: float = 1.0
    category: str = "general"


@dataclass
class LLMReviewResult:
    summary: str
    comments: list[ReviewComment] = field(default_factory=list)
    model: str = ""
    usage: dict[str, Any] = field(default_factory=dict)


def _normalize_severity(raw: Any) -> Severity:
    val = str(raw or "").strip().lower()
    if val in {"high", "critical", "error"}:
        return "high"
    if val in {"medium", "warn", "warning", "moderate"}:
        return "medium"
    return "low"


def _coerce_line(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int) and raw > 0:
        return raw
    if isinstance(raw, str):
        digits = raw.strip().lstrip("L")
        if digits.isdigit():
            val = int(digits)
            return val if val > 0 else None
    return None


def _coerce_confidence(raw: Any) -> float:
    if raw is None or isinstance(raw, bool):
        return 0.85
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0.85
    return max(0.0, min(1.0, val))


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if not cleaned:
        raise LLMError("empty response from model")

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    for match in _FENCED_BLOCK_RE.finditer(cleaned):
        candidate = match.group(1).strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    raise LLMError("could not parse JSON object from model response")


def _strip_wrapping_fences(text: str) -> str:
    cleaned = text.strip()
    match = _FENCED_BLOCK_RE.fullmatch(cleaned)
    if match:
        return match.group(1).strip()
    return cleaned


class LLMClient:
    """Minimal client for OpenAI/xAI/Ollama-compatible /chat/completions endpoints."""

    def __init__(
        self,
        config: Config,
        *,
        max_retries: int = 3,
        base_backoff: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.max_retries = max(0, max_retries)
        self.base_backoff = max(0.0, base_backoff)
        self._sleep = sleep_fn

    def _endpoint(self) -> str:
        return f"{self.config.base_url.rstrip('/')}/chat/completions"

    def _retry_delay(self, attempt: int, retry_after: str | None = None) -> float:
        if retry_after:
            try:
                parsed = float(retry_after.strip())
                if parsed >= 0:
                    return parsed
            except ValueError:
                pass
        return self.base_backoff * (2**attempt)

    def _post_chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> dict[str, Any]:
        local_endpoint = is_local_url(self.config.base_url)
        if not self.config.api_key and not local_endpoint:
            raise LLMError(
                "no API key configured; set XAI_API_KEY, GROK_API_KEY, or OPENAI_API_KEY, "
                "switch to --provider ollama, or pass --offline"
            )

        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Content-Type": "application/json",
            "User-Agent": f"patchlens/{__version__}",
        }
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        fallback_no_json_mode = False
        url = self._endpoint()

        for attempt in range(self.max_retries + 1):
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")

            try:
                with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
            except urllib.error.HTTPError as exc:
                err_body = ""
                try:
                    err_body = exc.read().decode("utf-8", errors="replace")
                except OSError:
                    pass

                # Some OpenAI-compatible proxies or Ollama builds reject response_format; retry once without it.
                if exc.code == 400 and json_mode and not fallback_no_json_mode and "response_format" in err_body:
                    payload.pop("response_format", None)
                    fallback_no_json_mode = True
                    continue

                if exc.code in _RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    self._sleep(self._retry_delay(attempt, retry_after))
                    continue

                snippet = err_body.strip()[:300]
                detail = f": {snippet}" if snippet else ""
                raise LLMError(f"API request failed with HTTP {exc.code}{detail}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.max_retries:
                    self._sleep(self._retry_delay(attempt))
                    continue
                raise LLMError(f"API connection failed: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise LLMError(f"API returned invalid JSON: {exc}") from exc

        raise LLMError("API request exhausted retries")

    @staticmethod
    def _extract_content(response_data: dict[str, Any]) -> str:
        choices = response_data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError("API response contained no choices")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LLMError("API response contained empty message content")
        return content

    def review_diff(
        self,
        diff_text: str,
        heuristic_findings: Sequence[Finding] | None = None,
        *,
        lang: str | None = None,
        project_context: str = "",
        no_nits: bool = False,
        min_confidence: float = 0.0,
    ) -> LLMReviewResult:
        target_lang = lang or self.config.lang
        static_notes = ""
        if heuristic_findings:
            lines = [
                f"- [{f.severity.upper()}] {f.file_path}:{f.line or '?'} ({f.rule_id}) {f.message}"
                for f in heuristic_findings[:20]
            ]
            static_notes = "\nLocal static findings already flagged (skip repeating them unless adding context):\n" + "\n".join(lines)

        guide_block = f"\n\nProject guidelines:\n{project_context}" if project_context else ""
        nit_rule = (
            "Ignore formatting, naming preferences, docstrings, or style nits; "
            "report ONLY genuine bugs, security flaws, broken invariants, or data-loss risks. "
            if no_nits
            else ""
        )

        system_prompt = (
            "Review this git diff as a senior engineer. "
            "Look for bugs, security issues, edge cases, race conditions, and broken contracts. "
            f"{nit_rule}"
            "Only reference files and line numbers present in the diff. "
            f"Write in language '{target_lang}' and reply with ONLY a JSON object matching:\n"
            '{"summary": "short paragraph", "comments": ['
            '{"severity": "low|medium|high", "category": "bug|security|performance|maintainability|nit", '
            '"confidence": 0.9, "file_path": "path", "line": 12, '
            '"issue": "what is wrong", "suggestion": "concrete fix"}]}'
        )
        user_prompt = f"Review this diff:{static_notes}{guide_block}\n\n```diff\n{diff_text}\n```"

        raw_response = self._post_chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.2,
            json_mode=True,
        )
        content = self._extract_content(raw_response)
        parsed = _extract_json_object(content)

        summary = str(parsed.get("summary") or "No summary provided.").strip()
        raw_comments = parsed.get("comments") or []
        comments: list[ReviewComment] = []
        if isinstance(raw_comments, list):
            for item in raw_comments:
                if not isinstance(item, dict):
                    continue
                issue = str(item.get("issue") or "").strip()
                if not issue:
                    continue
                category = str(item.get("category") or "general").strip().lower()
                confidence = _coerce_confidence(item.get("confidence"))
                if no_nits and category == "nit":
                    continue
                if confidence < min_confidence:
                    continue
                comments.append(
                    ReviewComment(
                        severity=_normalize_severity(item.get("severity")),
                        file_path=str(item.get("file_path") or "(diff)").strip(),
                        line=_coerce_line(item.get("line")),
                        issue=issue,
                        suggestion=str(item.get("suggestion") or "").strip(),
                        confidence=confidence,
                        category=category,
                    )
                )

        usage = raw_response.get("usage")
        model = str(raw_response.get("model") or self.config.model)
        return LLMReviewResult(
            summary=summary,
            comments=comments,
            model=model,
            usage=usage if isinstance(usage, dict) else {},
        )

    def generate_commit_message(self, diff_text: str, *, lang: str | None = None) -> str:
        target_lang = lang or self.config.lang
        system_prompt = (
            "Write a concise Conventional Commits message for this git diff. "
            "Format: `<type>(<optional scope>): <imperative subject>` (feat, fix, refactor, docs, test, chore, ci). "
            "Keep the subject line under 72 chars. Add a short body only when multiple unrelated areas changed. "
            f"Write in language '{target_lang}'. Output ONLY the commit message without code fences or quotes."
        )
        raw_response = self._post_chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Diff:\n```diff\n{diff_text}\n```"},
            ],
            temperature=0.2,
            json_mode=False,
        )
        msg = _strip_wrapping_fences(self._extract_content(raw_response))
        if len(msg) >= 2 and msg[0] == msg[-1] and msg[0] in {'"', "'"}:
            msg = msg[1:-1].strip()
        return msg

    def generate_pr_description(
        self,
        diff_text: str,
        *,
        base_branch: str = "main",
        commits: Sequence[str] | None = None,
        lang: str | None = None,
    ) -> str:
        target_lang = lang or self.config.lang
        commit_section = ""
        if commits:
            commit_section = "\nCommits in branch:\n" + "\n".join(f"- {c}" for c in commits[:30])

        system_prompt = (
            "Write a direct, factual GitHub pull request description in Markdown based only on the diff and commit list. "
            "Use sections: `## Summary`, `## Changes`, `## Testing`, `## Risks`. "
            "Do not invent test runs that are not evidenced in the diff. "
            f"Write in language '{target_lang}'."
        )
        user_prompt = (
            f"Target base branch: {base_branch}{commit_section}\n\n"
            f"Diff:\n```diff\n{diff_text}\n```"
        )
        raw_response = self._post_chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.2,
            json_mode=False,
        )
        return _strip_wrapping_fences(self._extract_content(raw_response))

    def generate_release_notes(
        self,
        summary_markdown: str,
        *,
        version_label: str = "Unreleased",
        lang: str | None = None,
    ) -> str:
        target_lang = lang or self.config.lang
        system_prompt = (
            "Turn this release summary into concise, clear release notes in Keep-a-Changelog Markdown. "
            "Highlight breaking changes or risky migrations first. Only state facts present in the summary. "
            f"Write in language '{target_lang}'."
        )
        user_prompt = f"Release label: {version_label}\n\n{summary_markdown}"
        raw_response = self._post_chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.2,
            json_mode=False,
        )
        return _strip_wrapping_fences(self._extract_content(raw_response))

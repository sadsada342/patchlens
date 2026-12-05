from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch
import urllib.error

from patchlens.config import load_config
from patchlens.git_parser import parse_unified_diff
from patchlens.heuristics import analyze_diff
from patchlens.llm_client import LLMClient, LLMError
from patchlens.metrics import compute_metrics
from patchlens.prompting import build_prompt_diff, offline_commit_message, offline_pr_description


class _FakeHTTPResponse:
    def __init__(self, body: str) -> None:
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _http_error(code: int, body: str = "", headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://api.x.ai/v1/chat/completions",
        code=code,
        msg=f"HTTP {code}",
        hdrs=headers or {},
        fp=io.BytesIO(body.encode("utf-8")),
    )


class TestLLMClientAndPrompting(unittest.TestCase):
    def test_review_diff_retries_on_429_and_parses_fenced_json(self) -> None:
        cfg = load_config()
        cfg.api_key = "test-key"
        sleeps: list[float] = []
        client = LLMClient(cfg, max_retries=2, base_backoff=0.5, sleep_fn=sleeps.append)

        payload = {
            "model": "grok-3-mini",
            "choices": [
                {
                    "message": {
                        "content": (
                            "```json\n"
                            '{"summary": "Looks risky.", "comments": ['
                            '{"severity": "high", "file_path": "app.py", "line": 7, '
                            '"issue": "SQL injection", "suggestion": "Use parameters"}'
                            "]}\n```"
                        )
                    }
                }
            ],
        }
        side_effects = [
            _http_error(429, "rate limited", headers={"Retry-After": "0.25"}),
            _http_error(503, "upstream busy"),
            _FakeHTTPResponse(json.dumps(payload)),
        ]

        with patch("urllib.request.urlopen", side_effect=side_effects):
            result = client.review_diff("[L7] + cursor.execute(q)")

        self.assertEqual(sleeps, [0.25, 1.0])
        self.assertEqual(result.summary, "Looks risky.")
        self.assertEqual(len(result.comments), 1)
        self.assertEqual(result.comments[0].severity, "high")
        self.assertEqual(result.comments[0].line, 7)

    def test_response_format_400_falls_back_once(self) -> None:
        cfg = load_config()
        cfg.api_key = "test-key"
        client = LLMClient(cfg, max_retries=1)

        with patch(
            "urllib.request.urlopen",
            side_effect=[
                _http_error(400, '{"error": "response_format is not supported"}'),
                _FakeHTTPResponse(
                    json.dumps({"choices": [{"message": {"content": '{"summary": "ok", "comments": []}'}}]})
                ),
            ],
        ):
            res = client.review_diff("[L1] + x = 1")
        self.assertEqual(res.summary, "ok")

    def test_non_retryable_401_raises_immediately(self) -> None:
        cfg = load_config()
        cfg.api_key = "bad-key"
        sleeps: list[float] = []
        client = LLMClient(cfg, max_retries=3, sleep_fn=sleeps.append)

        with patch("urllib.request.urlopen", side_effect=_http_error(401, "unauthorized")):
            with self.assertRaises(LLMError) as ctx:
                client.review_diff("+ x = 1")
        self.assertEqual(sleeps, [])
        self.assertIn("401", str(ctx.exception))

    def test_commit_and_pr_generation(self) -> None:
        cfg = load_config()
        cfg.api_key = "test-key"
        client = LLMClient(cfg)

        with patch(
            "urllib.request.urlopen",
            side_effect=[
                _FakeHTTPResponse(json.dumps({"choices": [{"message": {"content": '"feat(cli): add flag"'}}]})),
                _FakeHTTPResponse(json.dumps({"choices": [{"message": {"content": "## Summary\nAdded flag"}}]})),
            ],
        ):
            commit_msg = client.generate_commit_message("+ parser.add_argument('--x')")
            pr_body = client.generate_pr_description("+ parser.add_argument('--x')", base_branch="main")

        self.assertEqual(commit_msg, "feat(cli): add flag")
        self.assertIn("## Summary", pr_body)

    def test_prompt_prioritization_and_offline_generators(self) -> None:
        raw = "\n".join(
            [
                "diff --git a/README.md b/README.md",
                "--- a/README.md",
                "+++ b/README.md",
                "@@ -1 +1,2 @@",
                " # Title",
                "+Extra docs line that is moderately long",
                "diff --git a/src/runner.py b/src/runner.py",
                "new file mode 100644",
                "--- /dev/null",
                "+++ b/src/runner.py",
                "@@ -0,0 +1 @@",
                "+eval(cmd)",
            ]
        )
        parsed = parse_unified_diff(raw)
        heur = analyze_diff(parsed)
        metrics = compute_metrics(parsed)

        text, truncated, omitted = build_prompt_diff(parsed, heur.findings, max_chars=140)
        self.assertTrue(truncated)
        self.assertIn("src/runner.py", text)
        self.assertIn("README.md", omitted)

        commit_msg = offline_commit_message(parsed, metrics)
        self.assertIn(":", commit_msg)

        pr_text = offline_pr_description(parsed, metrics, heur, base_branch="main", commits=["abc1234 init"])
        self.assertIn("## Summary", pr_text)
        self.assertIn("dangerous-eval", pr_text)

    def test_local_endpoint_allows_empty_key_and_filters_nits_confidence(self) -> None:
        cfg = load_config()
        cfg.base_url = "http://127.0.0.1:11434/v1"
        cfg.model = "qwen2.5-coder:7b"
        cfg.api_key = ""
        client = LLMClient(cfg)

        payload = {
            "model": "qwen2.5-coder:7b",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "summary": "Mixed findings.",
                                "comments": [
                                    {
                                        "severity": "low",
                                        "category": "nit",
                                        "confidence": 0.9,
                                        "file_path": "a.py",
                                        "line": 1,
                                        "issue": "Rename var",
                                        "suggestion": "Use x",
                                    },
                                    {
                                        "severity": "medium",
                                        "category": "bug",
                                        "confidence": 0.4,
                                        "file_path": "a.py",
                                        "line": 2,
                                        "issue": "Low conf",
                                        "suggestion": "Check",
                                    },
                                    {
                                        "severity": "high",
                                        "category": "security",
                                        "confidence": 0.95,
                                        "file_path": "a.py",
                                        "line": 3,
                                        "issue": "Real issue",
                                        "suggestion": "Fix it",
                                    },
                                ],
                            }
                        )
                    }
                }
            ],
        }
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(json.dumps(payload))):
            res = client.review_diff("[L1] + x = 1", no_nits=True, min_confidence=0.7)
        self.assertEqual(len(res.comments), 1)
        self.assertEqual(res.comments[0].issue, "Real issue")

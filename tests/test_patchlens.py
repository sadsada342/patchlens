from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from patchlens import cli
from patchlens.config import DEFAULT_BASE_URL, DEFAULT_MODEL, load_config, write_config_template
from patchlens.git_parser import (
    detect_language,
    format_diff_for_prompt,
    parse_unified_diff,
    should_ignore,
)
from patchlens.heuristics import analyze_diff, calculate_risk_level
from patchlens.llm_client import LLMClient, LLMError, LLMReviewResult, ReviewComment
from patchlens.reporter import ReviewBundle, compute_overall_risk, render_report
from patchlens.storage import HistoryStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent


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


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return proc.stdout


@contextlib.contextmanager
def _clean_patchlens_env(extra: dict[str, str] | None = None):
    keys = (
        "XAI_API_KEY",
        "GROK_API_KEY",
        "OPENAI_API_KEY",
        "PATCHLENS_BASE_URL",
        "PATCHLENS_MODEL",
        "PATCHLENS_LANG",
        "PATCHLENS_DB",
        "NO_COLOR",
    )
    saved = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        if extra:
            os.environ.update(extra)
        yield
    finally:
        for k, val in saved.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val


@contextlib.contextmanager
def _chdir(path: Path):
    prev = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(prev)


class TestConfig(unittest.TestCase):
    def test_defaults_and_file_loading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with _clean_patchlens_env():
                cfg = load_config(cwd=root)
                self.assertEqual(cfg.base_url, DEFAULT_BASE_URL)
                self.assertEqual(cfg.model, DEFAULT_MODEL)
                self.assertEqual(cfg.lang, "en")
                self.assertEqual(cfg.api_key, "")

                (root / ".patchlens.json").write_text(
                    json.dumps(
                        {
                            "api_key": "file-key",
                            "base_url": "https://example.local/v1/",
                            "model": "custom-model",
                            "lang": "zh-TW",
                            "max_diff_chars": 1234,
                            "timeout": 15,
                            "ignore_patterns": ["*.tmp"],
                        }
                    ),
                    encoding="utf-8",
                )
                cfg2 = load_config(cwd=root)
                self.assertEqual(cfg2.api_key, "file-key")
                self.assertEqual(cfg2.base_url, "https://example.local/v1")
                self.assertEqual(cfg2.model, "custom-model")
                self.assertEqual(cfg2.lang, "zh-TW")
                self.assertEqual(cfg2.max_diff_chars, 1234)
                self.assertEqual(cfg2.timeout, 15)
                self.assertEqual(cfg2.ignore_patterns, ["*.tmp"])

    def test_env_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".patchlens.json").write_text(
                json.dumps(
                    {
                        "api_key": "from-file",
                        "base_url": "https://from-file/v1",
                        "model": "file-model",
                        "lang": "en",
                    }
                ),
                encoding="utf-8",
            )
            with _clean_patchlens_env(
                {
                    "OPENAI_API_KEY": "openai-key",
                    "GROK_API_KEY": "grok-key",
                    "XAI_API_KEY": "xai-key",
                    "PATCHLENS_BASE_URL": "https://env.example/v1/",
                    "PATCHLENS_MODEL": "env-model",
                    "PATCHLENS_LANG": "ja",
                }
            ):
                cfg = load_config(cwd=root)
                self.assertEqual(cfg.api_key, "xai-key")
                self.assertEqual(cfg.base_url, "https://env.example/v1")
                self.assertEqual(cfg.model, "env-model")
                self.assertEqual(cfg.lang, "ja")

            with _clean_patchlens_env({"OPENAI_API_KEY": "openai-key", "GROK_API_KEY": "grok-key"}):
                self.assertEqual(load_config(cwd=root).api_key, "grok-key")

            with _clean_patchlens_env({"OPENAI_API_KEY": "openai-key"}):
                self.assertEqual(load_config(cwd=root).api_key, "openai-key")

    def test_write_config_template_respects_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            created = write_config_template(root)
            self.assertTrue(created.is_file())
            with self.assertRaises(FileExistsError):
                write_config_template(root, force=False)
            overwritten = write_config_template(root, force=True)
            data = json.loads(overwritten.read_text(encoding="utf-8"))
            self.assertEqual(data["base_url"], DEFAULT_BASE_URL)
            self.assertNotIn("api_key", data)


class TestGitParser(unittest.TestCase):
    def test_parse_unified_diff_linenos_ignore_and_binary(self) -> None:
        raw = "\n".join(
            [
                "diff --git a/app.py b/app.py",
                "index 1111111..2222222 100644",
                "--- a/app.py",
                "+++ b/app.py",
                "@@ -10,3 +10,4 @@ def run():",
                " def run():",
                "-    old_call()",
                "+    new_call()",
                "+    extra_call()",
                "     return True",
                "\\ No newline at end of file",
                "diff --git a/poetry.lock b/poetry.lock",
                "index 1111111..3333333 100644",
                "--- a/poetry.lock",
                "+++ b/poetry.lock",
                "@@ -1 +1 @@",
                "-a",
                "+b",
                "diff --git a/dist/bundle.min.js b/dist/bundle.min.js",
                "new file mode 100644",
                "--- /dev/null",
                "+++ b/dist/bundle.min.js",
                "@@ -0,0 +1 @@",
                "+console.log(1);",
                "diff --git a/logo.png b/logo.png",
                "new file mode 100644",
                "Binary files /dev/null and b/logo.png differ",
            ]
        )

        parsed = parse_unified_diff(raw, ignore_patterns=["*.lock", "dist/*", "*.min.js"])
        self.assertEqual(parsed.ignored_files, ["poetry.lock", "dist/bundle.min.js"])
        self.assertEqual(parsed.file_count, 2)

        py_file = parsed.files[0]
        self.assertEqual(py_file.path, "app.py")
        self.assertEqual(py_file.language, "python")
        self.assertEqual(py_file.additions, 2)
        self.assertEqual(py_file.deletions, 1)

        lines = py_file.hunks[0].lines
        self.assertEqual([(l.kind, l.old_lineno, l.new_lineno) for l in lines], [
            ("context", 10, 10),
            ("del", 11, None),
            ("add", None, 11),
            ("add", None, 12),
            ("context", 12, 13),
        ])

        bin_file = parsed.files[1]
        self.assertTrue(bin_file.is_binary)
        self.assertEqual(bin_file.status, "added")

    def test_truncation_and_language_and_ignore(self) -> None:
        self.assertEqual(detect_language("src/main.ts"), "typescript")
        self.assertEqual(detect_language("Dockerfile"), "dockerfile")
        self.assertTrue(should_ignore("web/dist/app.js", ["dist/*"]))
        self.assertTrue(should_ignore("assets/app.min.js", ["*.min.js"]))
        self.assertFalse(should_ignore("src/app.py", ["*.lock", "dist/*"]))

        raw = "\n".join(
            [
                "diff --git a/a.py b/a.py",
                "--- a/a.py",
                "+++ b/a.py",
                "@@ -1 +1 @@",
                "-x = 1",
                "+x = 2",
                "diff --git a/b.py b/b.py",
                "--- a/b.py",
                "+++ b/b.py",
                "@@ -1 +1 @@",
                "-y = 1",
                "+y = 2",
            ]
        )
        parsed = parse_unified_diff(raw, max_chars=90)
        self.assertTrue(parsed.truncated)

        full = parse_unified_diff(raw)
        prompt_text, prompt_trunc = format_diff_for_prompt(full, max_chars=60)
        self.assertTrue(prompt_trunc)
        self.assertIn("[truncated]", prompt_text)


class TestHeuristics(unittest.TestCase):
    def test_detects_risky_patterns_and_ignores_placeholders(self) -> None:
        raw = "\n".join(
            [
                "diff --git a/service.py b/service.py",
                "new file mode 100644",
                "--- /dev/null",
                "+++ b/service.py",
                "@@ -0,0 +1,16 @@",
                "+import subprocess",
                "+API_KEY = 'xai-1234567890abcdefghij123456'",
                "+SAFE_EXAMPLE = 'your_api_key_placeholder'",
                "+DB_PASSWORD = 's3cr3tValue!'",
                "+SAMPLE_PASS = 'changeme'",
                "+def run(cmd):",
                "+    eval(cmd)",
                "+    subprocess.run(",
                "+        cmd,",
                "+        shell=True,",
                "+    )",
                "+    breakpoint()",
                "+    try:",
                "+        pass",
                "+    except:",
                "+        # TODO: narrow exception",
                "+        pass",
                "diff --git a/ui.ts b/ui.ts",
                "new file mode 100644",
                "--- /dev/null",
                "+++ b/ui.ts",
                "@@ -0,0 +1,2 @@",
                "+console.log('debug');",
                "+debugger;",
            ]
        )
        parsed = parse_unified_diff(raw)
        report = analyze_diff(parsed)

        rule_ids = {f.rule_id for f in report.findings}
        self.assertIn("secret-key", rule_ids)
        self.assertIn("hardcoded-password", rule_ids)
        self.assertIn("dangerous-eval", rule_ids)
        self.assertIn("subprocess-shell-true", rule_ids)
        self.assertIn("debug-breakpoint", rule_ids)
        self.assertIn("bare-except", rule_ids)
        self.assertIn("todo-fixme", rule_ids)
        self.assertIn("console-log", rule_ids)

        secret_findings = [f for f in report.findings if f.rule_id == "secret-key"]
        self.assertEqual(len(secret_findings), 1)
        pw_findings = [f for f in report.findings if f.rule_id == "hardcoded-password"]
        self.assertEqual(len(pw_findings), 1)
        self.assertEqual(report.risk_level, "HIGH")

    def test_large_diff_and_risk_thresholds(self) -> None:
        lines = ["diff --git a/big.py b/big.py", "--- a/big.py", "+++ b/big.py", "@@ -0,0 +1,12 @@"]
        lines.extend(f"+x_{i} = {i}" for i in range(12))
        parsed = parse_unified_diff("\n".join(lines))
        report = analyze_diff(parsed, large_diff_threshold=10, large_file_threshold=10)
        self.assertTrue(any(f.rule_id == "large-diff" for f in report.findings))
        self.assertEqual(calculate_risk_level(report.findings), "MEDIUM")


class TestStorage(unittest.TestCase):
    def test_save_list_and_get(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "nested" / "history.db"
            with _clean_patchlens_env({"PATCHLENS_DB": str(db_file)}):
                store = HistoryStore()
                first_id = store.save_review(
                    created_at="2026-01-01T00:00:00+00:00",
                    repo_path="/repo",
                    branch="main",
                    diff_target="staged",
                    mode="offline",
                    model="",
                    risk_level="LOW",
                    files_changed=1,
                    additions=3,
                    deletions=1,
                    summary="Clean diff",
                    findings=[],
                    llm_comments=[],
                )
                second_id = store.save_review(
                    created_at="2026-01-02T00:00:00+00:00",
                    repo_path="/repo",
                    branch="feat/auth",
                    diff_target="working-tree",
                    mode="llm",
                    model="grok-3-mini",
                    risk_level="HIGH",
                    files_changed=2,
                    additions=20,
                    deletions=5,
                    summary="Secret detected",
                    findings=[],
                    llm_comments=[
                        ReviewComment(
                            severity="high",
                            file_path="auth.py",
                            line=14,
                            issue="Hardcoded key",
                            suggestion="Use env var",
                        )
                    ],
                )
                records = store.list_reviews(limit=10)
                self.assertEqual([r.id for r in records], [second_id, first_id])
                fetched = store.get_review(second_id)
                self.assertIsNotNone(fetched)
                assert fetched is not None
                self.assertEqual(fetched.branch, "feat/auth")
                self.assertEqual(fetched.llm_comments[0]["file_path"], "auth.py")
                self.assertIsNone(store.get_review(9999))


class TestLLMClient(unittest.TestCase):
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


class TestReporter(unittest.TestCase):
    def test_all_report_formats_and_xss_escape(self) -> None:
        raw = "\n".join(
            [
                "diff --git a/app.py b/app.py",
                "--- a/app.py",
                "+++ b/app.py",
                "@@ -1 +1,2 @@",
                " x = 1",
                "+eval(user_input)",
            ]
        )
        parsed = parse_unified_diff(raw)
        heuristics = analyze_diff(parsed)
        llm_res = LLMReviewResult(
            summary="Summary with <script>alert(1)</script>",
            comments=[
                ReviewComment(
                    severity="medium",
                    file_path="app.py",
                    line=2,
                    issue="Avoid eval",
                    suggestion="Use literal_eval",
                )
            ],
            model="grok-3-mini",
        )
        bundle = ReviewBundle(
            repo_path="/tmp/repo",
            branch="main",
            diff_target="staged",
            mode="llm",
            model="grok-3-mini",
            created_at="2026-01-01T00:00:00+00:00",
            parsed_diff=parsed,
            heuristics=heuristics,
            llm_review=llm_res,
            risk_level=compute_overall_risk(heuristics, llm_res),
            record_id=1,
        )

        text_colored = render_report(bundle, fmt="text", no_color=False)
        text_plain = render_report(bundle, fmt="text", no_color=True)
        self.assertIn("\033[", text_colored)
        self.assertNotIn("\033[", text_plain)
        self.assertIn("[HIGH]", text_plain)

        json_out = json.loads(render_report(bundle, fmt="json"))
        self.assertEqual(json_out["risk_level"], "HIGH")
        self.assertEqual(len(json_out["heuristic_findings"]), 1)
        self.assertEqual(len(json_out["llm_comments"]), 1)

        md_out = render_report(bundle, fmt="markdown")
        self.assertIn("# Patchlens Review Report", md_out)
        self.assertIn("`HIGH`", md_out)

        html_out = render_report(bundle, fmt="html")
        self.assertIn("<!DOCTYPE html>", html_out)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)


class TestCLIEndToEnd(unittest.TestCase):
    def _init_repo(self, root: Path) -> None:
        _git(root, "init", "-b", "main")
        _git(root, "config", "user.name", "Test User")
        _git(root, "config", "user.email", "test@example.com")
        (root / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        _git(root, "add", "app.py")
        _git(root, "commit", "-m", "chore: initial commit")

    def test_end_to_end_review_history_init_commit_and_pr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            db_path = root / "history.db"
            self._init_repo(repo)

            with _clean_patchlens_env({"PATCHLENS_DB": str(db_path)}), _chdir(repo):
                # 1. init
                out_init = io.StringIO()
                with contextlib.redirect_stdout(out_init):
                    rc = cli.main(["init"])
                self.assertEqual(rc, 0)
                self.assertTrue((repo / ".patchlens.json").is_file())

                # 2. staged risky change + offline review across formats + fail-on
                (repo / "app.py").write_text(
                    "def greet(expr):\n    return eval(expr)\n",
                    encoding="utf-8",
                )
                _git(repo, "add", "app.py")

                out_json = io.StringIO()
                with contextlib.redirect_stdout(out_json):
                    rc_fail = cli.main(["review", "--staged", "--offline", "--format", "json", "--fail-on", "high"])
                self.assertEqual(rc_fail, 2)
                report_data = json.loads(out_json.getvalue())
                self.assertEqual(report_data["risk_level"], "HIGH")
                rec_id = report_data["record_id"]
                self.assertIsNotNone(rec_id)

                html_file = root / "report.html"
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    rc_html = cli.main(
                        ["review", "--staged", "--offline", "--format", "html", "--output", str(html_file)]
                    )
                self.assertEqual(rc_html, 0)
                self.assertTrue(html_file.is_file())
                self.assertIn("<!DOCTYPE html>", html_file.read_text(encoding="utf-8"))

                # 3. history list and detail
                out_hist = io.StringIO()
                with contextlib.redirect_stdout(out_hist):
                    rc_hist = cli.main(["history", "--no-color", "--limit", "5"])
                self.assertEqual(rc_hist, 0)
                self.assertIn("HIGH", out_hist.getvalue())

                out_detail = io.StringIO()
                with contextlib.redirect_stdout(out_detail):
                    rc_detail = cli.main(["history", "--no-color", "--show", str(rec_id)])
                self.assertEqual(rc_detail, 0)
                self.assertIn("dangerous-eval", out_detail.getvalue())

                # 4. commit --apply and pr --base with mocked LLMClient
                os.environ["XAI_API_KEY"] = "xai-dummy-for-mocked-cli-test"
                with patch.object(LLMClient, "generate_commit_message", return_value="fix(app): validate expr"):
                    out_commit = io.StringIO()
                    with contextlib.redirect_stdout(out_commit):
                        rc_commit = cli.main(["commit", "--apply"])
                    self.assertEqual(rc_commit, 0)
                    self.assertIn("fix(app): validate expr", _git(repo, "log", "-1", "--pretty=%s"))

                # Commit on a feature branch to test --range and pr
                _git(repo, "checkout", "-b", "feat/readme")
                (repo / "notes.md").write_text("# Notes\nAdded docs\n", encoding="utf-8")
                _git(repo, "add", "notes.md")
                _git(repo, "commit", "-m", "docs: add notes")

                out_range = io.StringIO()
                with contextlib.redirect_stdout(out_range):
                    rc_range = cli.main(["review", "--range", "main..HEAD", "--offline", "--no-color"])
                self.assertEqual(rc_range, 0)
                self.assertIn("[LOW]", out_range.getvalue())

                with patch.object(LLMClient, "generate_pr_description", return_value="## Summary\nDocs update"):
                    out_pr = io.StringIO()
                    with contextlib.redirect_stdout(out_pr):
                        rc_pr = cli.main(["pr", "--base", "main"])
                    self.assertEqual(rc_pr, 0)
                    self.assertIn("## Summary", out_pr.getvalue())

    def test_python_module_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "patchlens", "--help"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("patchlens", proc.stdout)
        self.assertIn("review", proc.stdout)


if __name__ == "__main__":
    unittest.main()

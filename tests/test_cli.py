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

from patchlens import cli
from patchlens.llm_client import LLMClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent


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
def _clean_env(extra: dict[str, str] | None = None):
    keys = (
        "XAI_API_KEY",
        "GROK_API_KEY",
        "OPENAI_API_KEY",
        "PATCHLENS_BASE_URL",
        "PATCHLENS_MODEL",
        "PATCHLENS_LANG",
        "PATCHLENS_DB",
        "PATCHLENS_PROVIDER",
        "PATCHLENS_PROFILE",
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


class TestCLIEndToEnd(unittest.TestCase):
    def _init_repo(self, root: Path) -> None:
        _git(root, "init", "-b", "main")
        _git(root, "config", "user.name", "Test User")
        _git(root, "config", "user.email", "test@example.com")
        (root / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        _git(root, "add", "app.py")
        _git(root, "commit", "-m", "chore: initial commit")

    def test_end_to_end_cli_workflows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            db_path = root / "history.db"
            self._init_repo(repo)

            with _clean_env({"PATCHLENS_DB": str(db_path)}), _chdir(repo):
                out_init = io.StringIO()
                with contextlib.redirect_stdout(out_init):
                    self.assertEqual(cli.main(["init"]), 0)
                self.assertTrue((repo / ".patchlens.json").is_file())

                (repo / "app.py").write_text(
                    "def greet(expr):\n    # TODO: check input\n    return eval(expr)\n",
                    encoding="utf-8",
                )
                _git(repo, "add", "app.py")

                # Review JSON + --fail-on high
                out_json = io.StringIO()
                with contextlib.redirect_stdout(out_json):
                    rc_fail = cli.main(
                        ["review", "--staged", "--offline", "--format", "json", "--fail-on", "high"]
                    )
                self.assertEqual(rc_fail, 2)
                report_data = json.loads(out_json.getvalue())
                self.assertEqual(report_data["risk_level"], "HIGH")
                rec_id = report_data["record_id"]
                self.assertIsNotNone(rec_id)

                # Review SARIF to file
                sarif_file = root / "out.sarif"
                with contextlib.redirect_stderr(io.StringIO()):
                    rc_sarif = cli.main(
                        [
                            "review",
                            "--staged",
                            "--offline",
                            "--format",
                            "sarif",
                            "--disable-rule",
                            "todo-fixme",
                            "--no-save",
                            "--output",
                            str(sarif_file),
                        ]
                    )
                self.assertEqual(rc_sarif, 0)
                sarif_data = json.loads(sarif_file.read_text(encoding="utf-8"))
                self.assertEqual(sarif_data["version"], "2.1.0")
                self.assertEqual(len(sarif_data["runs"][0]["results"]), 1)

                # Review HTML to file
                html_file = root / "report.html"
                with contextlib.redirect_stderr(io.StringIO()):
                    rc_html = cli.main(
                        ["review", "--staged", "--offline", "--format", "html", "--output", str(html_file)]
                    )
                self.assertEqual(rc_html, 0)
                self.assertIn("<!DOCTYPE html>", html_file.read_text(encoding="utf-8"))

                # History list, stats, detail, delete, prune
                out_hist = io.StringIO()
                with contextlib.redirect_stdout(out_hist):
                    self.assertEqual(cli.main(["history", "--no-color", "--risk", "high"]), 0)
                self.assertIn("HIGH", out_hist.getvalue())

                out_stats = io.StringIO()
                with contextlib.redirect_stdout(out_stats):
                    self.assertEqual(cli.main(["history", "--no-color", "--stats"]), 0)
                self.assertIn("Total reviews:", out_stats.getvalue())

                out_detail = io.StringIO()
                with contextlib.redirect_stdout(out_detail):
                    self.assertEqual(cli.main(["history", "--no-color", "--show", str(rec_id)]), 0)
                self.assertIn("dangerous-eval", out_detail.getvalue())

                # Rules + doctor + hook
                out_rules = io.StringIO()
                with contextlib.redirect_stdout(out_rules):
                    self.assertEqual(cli.main(["rules", "--json"]), 0)
                self.assertIn("sql-string-format", out_rules.getvalue())

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(["hook", "install", "--fail-on", "medium"]), 0)
                out_hook_st = io.StringIO()
                with contextlib.redirect_stdout(out_hook_st):
                    self.assertEqual(cli.main(["hook", "status"]), 0)
                self.assertIn("fail-on=medium", out_hook_st.getvalue())

                out_doc = io.StringIO()
                with contextlib.redirect_stdout(out_doc):
                    self.assertEqual(cli.main(["doctor", "--no-color"]), 0)
                self.assertIn("git_hooks", out_doc.getvalue())
                self.assertIn("redaction", out_doc.getvalue())

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(["hook", "uninstall"]), 0)

                # Bare patchlens overview, providers, completions, split, baseline, fix, release
                out_over = io.StringIO()
                with contextlib.redirect_stdout(out_over):
                    self.assertEqual(cli.main([]), 0)
                self.assertIn("Common commands:", out_over.getvalue())

                out_prov = io.StringIO()
                with contextlib.redirect_stdout(out_prov):
                    self.assertEqual(cli.main(["providers", "--no-color"]), 0)
                self.assertIn("ollama", out_prov.getvalue())

                out_comp = io.StringIO()
                with contextlib.redirect_stdout(out_comp):
                    self.assertEqual(cli.main(["completions", "bash"]), 0)
                self.assertIn("_patchlens_complete", out_comp.getvalue())

                out_split = io.StringIO()
                with contextlib.redirect_stdout(out_split):
                    self.assertEqual(cli.main(["split", "--staged", "--no-color"]), 0)
                self.assertIn("app.py", out_split.getvalue())

                out_payload = io.StringIO()
                with contextlib.redirect_stdout(out_payload):
                    self.assertEqual(cli.main(["review", "--staged", "--show-payload", "--no-color"]), 0)
                self.assertIn("Estimated input tokens:", out_payload.getvalue())

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(["baseline", "create", "--staged"]), 0)
                out_base_rev = io.StringIO()
                with contextlib.redirect_stdout(out_base_rev):
                    self.assertEqual(cli.main(["review", "--staged", "--offline", "--format", "json", "--no-save"]), 0)
                self.assertEqual(json.loads(out_base_rev.getvalue())["stats"]["baselined"], 2)
                (repo / ".patchlens-baseline.json").unlink()

                # Commit offline preview and online --apply
                out_commit_off = io.StringIO()
                with contextlib.redirect_stdout(out_commit_off):
                    self.assertEqual(cli.main(["commit", "--staged", "--offline"]), 0)
                self.assertIn("app.py", out_commit_off.getvalue())

                os.environ["XAI_API_KEY"] = "xai-dummy-for-mocked-cli-test"
                with patch.object(LLMClient, "generate_commit_message", return_value="fix(app): validate expr"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(cli.main(["commit", "--apply"]), 0)
                    self.assertIn("fix(app): validate expr", _git(repo, "log", "-1", "--pretty=%s"))

                # Feature branch for --range and pr (--offline + mocked)
                _git(repo, "checkout", "-b", "feat/readme")
                (repo / "notes.md").write_text("# Notes\nAdded docs\n", encoding="utf-8")
                _git(repo, "add", "notes.md")
                _git(repo, "commit", "-m", "docs: add notes")

                out_range = io.StringIO()
                with contextlib.redirect_stdout(out_range):
                    self.assertEqual(cli.main(["review", "--range", "main..HEAD", "--offline", "--no-color"]), 0)
                self.assertIn("[LOW]", out_range.getvalue())

                out_pr_off = io.StringIO()
                with contextlib.redirect_stdout(out_pr_off):
                    self.assertEqual(cli.main(["pr", "--base", "main", "--offline"]), 0)
                self.assertIn("## Summary", out_pr_off.getvalue())

                with patch.object(LLMClient, "generate_pr_description", return_value="## Summary\nDocs update"):
                    out_pr = io.StringIO()
                    with contextlib.redirect_stdout(out_pr):
                        self.assertEqual(cli.main(["pr", "--base", "main"]), 0)
                    self.assertIn("## Summary", out_pr.getvalue())

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(["history", "--prune", "1"]), 0)

                out_rel = io.StringIO()
                with contextlib.redirect_stdout(out_rel):
                    self.assertEqual(cli.main(["release", "--offline", "--version", "v0.3.0"]), 0)
                self.assertIn("## [v0.3.0]", out_rel.getvalue())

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
        self.assertIn("doctor", proc.stdout)
        self.assertIn("hook", proc.stdout)

    def test_large_diff_not_truncated_before_static_rules_and_pr_excludes_main_commits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            db_path = root / "history.db"
            self._init_repo(repo)

            with _clean_env({"PATCHLENS_DB": str(db_path)}), _chdir(repo):
                # Large diff >60KB (max_diff_chars set to 500) must still run static rules on trailing files
                (repo / ".patchlens.json").write_text(
                    json.dumps(
                        {
                            "max_diff_chars": 500,
                            "custom_rules": [
                                {"id": "custom-rule", "pattern": r"FORBIDDEN", "severity": "medium"}
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                (repo / "a_big.txt").write_text(("big line padding\n" * 60), encoding="utf-8")
                (repo / "z_secret.py").write_text(
                    'KEY = "xai-1234567890abcdefghijklmnop"\neval(user_input)\n',
                    encoding="utf-8",
                )
                _git(repo, "add", "a_big.txt", "z_secret.py")

                out_large = io.StringIO()
                with contextlib.redirect_stdout(out_large):
                    rc = cli.main(["review", "--staged", "--offline", "--format", "json"])
                self.assertEqual(rc, 0)
                data = json.loads(out_large.getvalue())
                rule_ids = {f["rule_id"] for f in data["heuristic_findings"]}
                self.assertIn("secret-key", rule_ids)
                self.assertIn("dangerous-eval", rule_ids)

                # Saved DB record must NOT store raw secret key plaintext
                db_bytes = db_path.read_bytes()
                self.assertNotIn(b"xai-1234567890abcdefghijklmnop", db_bytes)

                # Custom rule inspectable via --show and zsh completion includes '--'
                out_rule = io.StringIO()
                with contextlib.redirect_stdout(out_rule):
                    self.assertEqual(cli.main(["rules", "--show", "custom-rule", "--no-color"]), 0)
                self.assertIn("FORBIDDEN", out_rule.getvalue())

                out_zsh = io.StringIO()
                with contextlib.redirect_stdout(out_zsh):
                    self.assertEqual(cli.main(["completions", "zsh"]), 0)
                self.assertIn("_values 'flags' -- ", out_zsh.getvalue())

                # PR commit list must NOT include unrelated commits pushed to main after branch point
                (repo / "a_big.txt").unlink()
                (repo / "z_secret.py").unlink()
                _git(repo, "reset")
                _git(repo, "checkout", "-b", "feat/clean")
                (repo / "feat.py").write_text("def f():\n    return 1\n", encoding="utf-8")
                _git(repo, "add", "feat.py")
                _git(repo, "commit", "-m", "feat: feature change")

                _git(repo, "checkout", "main")
                (repo / "main_only.txt").write_text("unrelated main commit\n", encoding="utf-8")
                _git(repo, "add", "main_only.txt")
                _git(repo, "commit", "-m", "chore: unrelated main commit")

                _git(repo, "checkout", "feat/clean")
                out_pr = io.StringIO()
                with contextlib.redirect_stdout(out_pr):
                    self.assertEqual(cli.main(["pr", "--base", "main", "--offline"]), 0)
                pr_text = out_pr.getvalue()
                self.assertIn("feat: feature change", pr_text)
                self.assertNotIn("unrelated main commit", pr_text)

from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest

from patchlens.config import load_config
from patchlens.git_parser import get_git_diff, parse_unified_diff
from patchlens.heuristics import analyze_diff
from patchlens.interactive import run_setup_wizard, run_triage
from patchlens.release import collect_release_summary, render_offline_release_notes
from patchlens.watcher import watch_repo


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout


class TestReleaseWatcherAndInteractive(unittest.TestCase):
    def _init_repo(self, root: Path) -> None:
        _git(root, "init", "-b", "main")
        _git(root, "config", "user.name", "Test")
        _git(root, "config", "user.email", "test@example.com")

    def test_release_notes_from_tags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            (repo / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "chore: init")
            _git(repo, "tag", "v0.1.0")

            (repo / "app.py").write_text("def run(strict=True):\n    return 2\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "feat(core)!: add strict flag")

            (repo / "README.md").write_text("# Docs\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "docs: add readme")

            summary = collect_release_summary(repo)
            self.assertEqual(summary.from_ref, "v0.1.0")
            self.assertIn("Breaking Changes", summary.commits_by_section)
            self.assertIn("Documentation", summary.commits_by_section)

            md = render_offline_release_notes(summary, version_label="v0.2.0")
            self.assertIn("## [v0.2.0]", md)
            self.assertIn("Breaking Changes", md)
            self.assertIn("Signature changed", md)

    def test_watch_repo_detects_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "chore: init")

            cfg = load_config(cwd=repo)
            outputs: list[str] = []

            def fake_sleep(_sec: float) -> None:
                (repo / "app.py").write_text("eval(input())\n", encoding="utf-8")

            rc = watch_repo(
                repo,
                cfg,
                interval=0.01,
                max_iterations=2,
                sleep_fn=fake_sleep,
                output_fn=outputs.append,
            )
            self.assertEqual(rc, 0)
            joined = "\n".join(outputs)
            self.assertIn("clean", joined)
            self.assertIn("HIGH", joined)
            self.assertIn("dangerous-eval", joined)

    def test_interactive_setup_and_triage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "chore: init")

            answers = iter(["ollama", "no-nits", "n", "y"])
            logs: list[str] = []
            cfg_path = run_setup_wizard(
                repo,
                input_fn=lambda _p: next(answers),
                output_fn=logs.append,
            )
            self.assertTrue(cfg_path.is_file())
            self.assertTrue((repo / ".git" / "hooks" / "pre-commit").is_file())

            (repo / "app.py").write_text(
                "def f():\n    eval(x)\n    breakpoint()\n    except_val = 1\n    # TODO: check\n",
                encoding="utf-8",
            )
            cfg = load_config(cwd=repo)
            parsed = parse_unified_diff(get_git_diff(repo))
            heur = analyze_diff(parsed)

            # First finding: inline ignore; second: autofix; third (TODO): baseline
            triage_answers = iter(["i", "f", "b"])
            triage_logs: list[str] = []
            counts = run_triage(
                repo,
                parsed,
                heur,
                cfg,
                input_fn=lambda _p: next(triage_answers, "q"),
                output_fn=triage_logs.append,
            )
            self.assertEqual(counts["ignored"], 1)
            self.assertEqual(counts["fixed"], 1)
            self.assertEqual(counts["baselined"], 1)
            disk_text = (repo / "app.py").read_text(encoding="utf-8")
            self.assertIn("patchlens: ignore[dangerous-eval]", disk_text)
            self.assertNotIn("breakpoint()", disk_text)
            self.assertTrue((repo / ".patchlens-baseline.json").is_file())

    def test_triage_deletion_offset_merge_ignore_and_release_to_ref(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            (repo / "mod.py").write_text("def api(a):\n    return a\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "chore: initial")

            # Single-commit release without tags must succeed cleanly
            single_summary = collect_release_summary(repo)
            self.assertEqual(single_summary.from_ref, "root")

            # Tag v0.1.0, break api() in v0.2.0, then restore in HEAD: release --from v0.1.0 --to v0.2.0 must see v0.2.0
            _git(repo, "tag", "v0.1.0")
            (repo / "mod.py").write_text("def api(a, b):\n    return a + b\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "feat!: add b")
            _git(repo, "tag", "v0.2.0")
            (repo / "mod.py").write_text("def api(a):\n    return a\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "fix: revert b")

            rel = collect_release_summary(repo, from_ref="v0.1.0", to_ref="v0.2.0")
            self.assertTrue(any(s.kind == "signature-changed" for s in rel.signals))

            # Triage: breakpoint() at line 2 removed via [f], bare except: shifted from line 4 -> line 3 gets [i]
            (repo / "triage_mod.py").write_text(
                "def work():\n    breakpoint()\n    try:\n        except_dummy = 1\n    except:\n        return 1\n",
                encoding="utf-8",
            )
            parsed = parse_unified_diff(get_git_diff(repo))
            raw_untracked = "\n".join(
                [
                    "diff --git a/triage_mod.py b/triage_mod.py",
                    "new file mode 100644",
                    "--- /dev/null",
                    "+++ b/triage_mod.py",
                    "@@ -0,0 +1,6 @@",
                    "+def work():",
                    "+    breakpoint()",
                    "+    try:",
                    "+        eval('x')",
                    "+    except:",
                    "+        return 1",
                ]
            )
            (repo / "triage_mod.py").write_text(
                "def work():\n    breakpoint()\n    try:\n        eval('x')\n    except:\n        return 1\n",
                encoding="utf-8",
            )
            heur = analyze_diff(parse_unified_diff(raw_untracked))
            # Order from security + quality: eval (line 4), breakpoint (line 2), except (line 5)
            # Test explicit order where breakpoint runs before bare-except
            heur.findings.sort(key=lambda f: f.line or 0)
            answers = iter(["f", "i", "i"])
            run_triage(
                repo,
                parse_unified_diff(raw_untracked),
                heur,
                load_config(cwd=repo),
                input_fn=lambda _p: next(answers, "q"),
                output_fn=lambda _m: None,
            )
            after_lines = (repo / "triage_mod.py").read_text(encoding="utf-8").splitlines()
            self.assertIn("patchlens: ignore[dangerous-eval]", after_lines[2])
            self.assertIn("patchlens: ignore[bare-except]", after_lines[3])
            self.assertEqual(after_lines[4].strip(), "return 1")

            # Setup from subdir targets repo root and prompts before overwriting
            sub = repo / "sub"
            sub.mkdir()
            (repo / ".patchlens.json").write_text('{"lang": "zh-TW"}\n', encoding="utf-8")
            wiz_decline = iter(["n"])
            kept = run_setup_wizard(sub, input_fn=lambda _p: next(wiz_decline), output_fn=lambda _m: None)
            self.assertEqual(kept.resolve(), (repo / ".patchlens.json").resolve())
            self.assertIn("zh-TW", kept.read_text(encoding="utf-8"))

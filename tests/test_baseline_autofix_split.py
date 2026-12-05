from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from patchlens.autofix import apply_fixes, plan_fixes, render_fix_diff
from patchlens.baseline import filter_baselined, load_baseline, prune_baseline, save_baseline
from patchlens.git_parser import parse_unified_diff
from patchlens.heuristics import analyze_diff
from patchlens.reporter import render_split_plan
from patchlens.splitter import CommitGroup, suggest_commit_splits


class TestBaselineAutofixAndSplit(unittest.TestCase):
    def test_baseline_survives_line_shift_and_prunes_resolved(self) -> None:
        raw_v1 = "\n".join(
            [
                "diff --git a/app.py b/app.py",
                "--- a/app.py",
                "+++ b/app.py",
                "@@ -1 +1,3 @@",
                " x = 1",
                "+eval(a)",
                "+breakpoint()",
            ]
        )
        findings_v1 = analyze_diff(parse_unified_diff(raw_v1)).findings

        with tempfile.TemporaryDirectory() as tmp:
            bpath = Path(tmp) / ".patchlens-baseline.json"
            save_baseline(bpath, findings_v1)
            loaded = load_baseline(bpath)
            self.assertEqual(len(loaded), 2)

            # Same eval(a) shifted down by 5 lines, plus a brand-new eval(b)
            raw_v2 = "\n".join(
                [
                    "diff --git a/app.py b/app.py",
                    "--- a/app.py",
                    "+++ b/app.py",
                    "@@ -5 +5,3 @@",
                    " x = 1",
                    "+eval(a)",
                    "+eval(b)",
                ]
            )
            findings_v2 = analyze_diff(parse_unified_diff(raw_v2)).findings
            remaining, skipped = filter_baselined(findings_v2, loaded)
            self.assertEqual(skipped, 1)
            self.assertEqual(len(remaining), 1)
            self.assertIn("eval(b)", remaining[0].snippet)

            removed = prune_baseline(bpath, findings_v2)
            self.assertEqual(removed, 1)
            self.assertEqual(len(load_baseline(bpath)), 1)

    def test_autofix_plan_preview_and_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            target = repo / "svc.py"
            target.write_text(
                "import yaml\n\ndef load(raw):\n    breakpoint()\n    try:\n        return yaml.load(raw)\n    except:\n        return {}\n",
                encoding="utf-8",
            )
            raw = "\n".join(
                [
                    "diff --git a/svc.py b/svc.py",
                    "new file mode 100644",
                    "--- /dev/null",
                    "+++ b/svc.py",
                    "@@ -0,0 +1,8 @@",
                    "+import yaml",
                    "+",
                    "+def load(raw):",
                    "+    breakpoint()",
                    "+    try:",
                    "+        return yaml.load(raw)",
                    "+    except:",
                    "+        return {}",
                ]
            )
            parsed = parse_unified_diff(raw)
            findings = analyze_diff(parsed).findings
            patches = plan_fixes(parsed, findings, repo)
            self.assertEqual(len(patches), 3)

            preview = render_fix_diff(patches)
            self.assertIn("yaml.safe_load(", preview)
            self.assertIn("except Exception:", preview)

            count = apply_fixes(patches, repo)
            self.assertEqual(count, 3)
            after = target.read_text(encoding="utf-8")
            self.assertNotIn("breakpoint()", after)
            self.assertIn("yaml.safe_load(raw)", after)
            self.assertIn("except Exception:", after)

    def test_commit_splitter_pairs_module_and_tests_and_separates_docs_ci(self) -> None:
        raw = "\n".join(
            [
                "diff --git a/src/auth.py b/src/auth.py",
                "--- a/src/auth.py",
                "+++ b/src/auth.py",
                "@@ -1 +1,2 @@",
                " pass",
                "+def ok(): return True",
                "diff --git a/tests/test_auth.py b/tests/test_auth.py",
                "--- a/tests/test_auth.py",
                "+++ b/tests/test_auth.py",
                "@@ -1 +1,2 @@",
                " pass",
                "+def test_ok(): pass",
                "diff --git a/README.md b/README.md",
                "--- a/README.md",
                "+++ b/README.md",
                "@@ -1 +1,2 @@",
                " # Doc",
                "+line",
                "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml",
                "--- a/.github/workflows/ci.yml",
                "+++ b/.github/workflows/ci.yml",
                "@@ -1 +1,2 @@",
                " name: CI",
                "+# note",
            ]
        )
        groups = suggest_commit_splits(parse_unified_diff(raw))
        by_label = {g.label: g for g in groups}
        self.assertEqual(set(by_label), {"auth", "docs", "ci"})
        self.assertEqual(sorted(by_label["auth"].files), ["src/auth.py", "tests/test_auth.py"])

    def test_baseline_redacts_secret_multiline_safe_yaml_untouched_and_split_quotes(self) -> None:
        raw_secret = "\n".join(
            [
                "diff --git a/cfg.py b/cfg.py",
                "--- a/cfg.py",
                "+++ b/cfg.py",
                "@@ -1 +1,2 @@",
                " x = 1",
                "+API_KEY = 'xai-1234567890abcdefghijklmnop'",
            ]
        )
        secret_findings = analyze_diff(parse_unified_diff(raw_secret)).findings
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            bpath = repo / ".patchlens-baseline.json"
            save_baseline(bpath, secret_findings)
            raw_json = bpath.read_text(encoding="utf-8")
            self.assertNotIn("xai-1234567890abcdefghijklmnop", raw_json)
            self.assertIn("[REDACTED:", raw_json)
            remaining, skipped = filter_baselined(secret_findings, load_baseline(bpath))
            self.assertEqual(skipped, 1)
            self.assertEqual(remaining, [])

            # Multiline yaml.load(..., Loader=yaml.SafeLoader) must NOT be rewritten to yaml.safe_load
            yml_file = repo / "loader.py"
            yml_file.write_text(
                "import yaml\ndata = yaml.load(\n    raw,\n    Loader=yaml.SafeLoader,\n)\n",
                encoding="utf-8",
            )
            raw_yml = "\n".join(
                [
                    "diff --git a/loader.py b/loader.py",
                    "new file mode 100644",
                    "--- /dev/null",
                    "+++ b/loader.py",
                    "@@ -0,0 +1,5 @@",
                    "+import yaml",
                    "+data = yaml.load(",
                    "+    raw,",
                    "+    Loader=yaml.SafeLoader,",
                    "+)",
                ]
            )
            parsed_yml = parse_unified_diff(raw_yml)
            self.assertEqual(analyze_diff(parsed_yml).findings, [])
            self.assertEqual(plan_fixes(parsed_yml, [], repo), [])

        plan = render_split_plan(
            [
                CommitGroup(
                    label="weird",
                    suggested_message='fix: quote $(id) "now"',
                    files=["foo_$(touch pwned).py"],
                    additions=1,
                    deletions=0,
                    reason="test",
                )
            ],
            no_color=True,
        )
        self.assertIn("git add -- 'foo_$(touch pwned).py'", plan)
        self.assertIn("git commit -m 'fix: quote $(id) \"now\"'", plan)

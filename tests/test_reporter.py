from __future__ import annotations

import json
import unittest

from patchlens.config import CustomRuleConfig
from patchlens.git_parser import parse_unified_diff
from patchlens.heuristics import BUILTIN_RULES, analyze_diff
from patchlens.llm_client import LLMReviewResult, ReviewComment
from patchlens.metrics import compute_metrics
from patchlens.reporter import (
    ReviewBundle,
    compute_overall_risk,
    render_history_stats,
    render_report,
    render_rules_list,
)
from patchlens.storage import HistoryStats


class TestReporter(unittest.TestCase):
    def test_all_formats_including_sarif_and_xss_escape(self) -> None:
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
        metrics = compute_metrics(parsed)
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
            metrics=metrics,
        )

        text_colored = render_report(bundle, fmt="text", no_color=False)
        text_plain = render_report(bundle, fmt="text", no_color=True)
        self.assertIn("\033[", text_colored)
        self.assertNotIn("\033[", text_plain)
        self.assertIn("[HIGH]", text_plain)
        self.assertIn("Languages:", text_plain)

        json_out = json.loads(render_report(bundle, fmt="json"))
        self.assertEqual(json_out["risk_level"], "HIGH")
        self.assertIn("metrics", json_out)
        self.assertEqual(len(json_out["heuristic_findings"]), 1)
        self.assertEqual(len(json_out["llm_comments"]), 1)

        md_out = render_report(bundle, fmt="markdown")
        self.assertIn("# Patchlens Review Report", md_out)
        self.assertIn("## Hotspots", md_out)

        html_out = render_report(bundle, fmt="html")
        self.assertIn("<!DOCTYPE html>", html_out)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)

        sarif_out = json.loads(render_report(bundle, fmt="sarif"))
        self.assertEqual(sarif_out["version"], "2.1.0")
        run = sarif_out["runs"][0]
        self.assertEqual(run["tool"]["driver"]["name"], "patchlens")
        self.assertEqual(len(run["results"]), 2)
        self.assertEqual(run["results"][0]["ruleId"], "dangerous-eval")
        self.assertEqual(run["results"][0]["level"], "error")
        self.assertEqual(
            run["results"][0]["locations"][0]["physicalLocation"]["region"]["startLine"],
            2,
        )

        gh_out = render_report(bundle, fmt="github")
        self.assertIn("::error file=app.py,line=2,title=dangerous-eval::", gh_out)
        self.assertIn("::notice title=patchlens::Risk=HIGH", gh_out)

    def test_rules_and_history_stats_renderers(self) -> None:
        rules_txt = render_rules_list(
            BUILTIN_RULES,
            [CustomRuleConfig(id="custom-check", pattern="foo", message="Custom msg")],
            disabled=["todo-fixme"],
            overrides={"console-log": "medium"},
            no_color=True,
        )
        self.assertIn("secret-key", rules_txt)
        self.assertIn("custom-check", rules_txt)
        self.assertIn("disabled", rules_txt)

        stats_txt = render_history_stats(
            HistoryStats(
                total_reviews=4,
                by_risk={"HIGH": 1, "MEDIUM": 1, "LOW": 2},
                total_additions=120,
                total_deletions=30,
                top_rules=[("dangerous-eval", 2)],
            ),
            no_color=True,
        )
        self.assertIn("Total reviews: 4", stats_txt)
        self.assertIn("dangerous-eval", stats_txt)

    def test_github_annotations_escape_property_delimiters(self) -> None:
        parsed = parse_unified_diff(
            "\n".join(
                [
                    "diff --git a/a.py b/a.py",
                    "--- a/a.py",
                    "+++ b/a.py",
                    "@@ -1 +1,2 @@",
                    " x = 1",
                    "+eval(x)",
                ]
            )
        )
        heur = analyze_diff(parsed)
        heur.findings[0].file_path = "dir,name:v1%0A\n::stop-commands::x"
        heur.findings[0].rule_id = "rule,id:x\n::error::y"
        llm_res = LLMReviewResult(
            summary="ok",
            comments=[
                ReviewComment(
                    severity="high",
                    file_path="b.py\n::add-mask::secret",
                    line=2,
                    issue="bad",
                    suggestion="",
                )
            ],
            model="m",
        )
        bundle = ReviewBundle(
            repo_path="/r",
            branch="main",
            diff_target="staged",
            mode="llm",
            model="m",
            created_at="2026-01-01T00:00:00+00:00",
            parsed_diff=parsed,
            heuristics=heur,
            llm_review=llm_res,
            risk_level="HIGH",
        )
        gh = render_report(bundle, fmt="github")
        for line in gh.splitlines():
            self.assertTrue(line.startswith("::"), f"unexpected injected command line: {line!r}")
        self.assertIn("dir%2Cname%3Av1%250A%0A%3A%3Astop-commands%3A%3Ax", gh)
        self.assertIn("b.py%0A%3A%3Aadd-mask%3A%3Asecret", gh)

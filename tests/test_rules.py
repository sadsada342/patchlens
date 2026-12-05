from __future__ import annotations

from pathlib import Path
import unittest

from patchlens.config import CustomRuleConfig
from patchlens.git_parser import parse_unified_diff
from patchlens.heuristics import analyze_diff, calculate_risk_level

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class TestRules(unittest.TestCase):
    def test_secrets_and_security_and_quality_rules(self) -> None:
        raw = "\n".join(
            [
                "diff --git a/service.py b/service.py",
                "new file mode 100644",
                "--- /dev/null",
                "+++ b/service.py",
                "@@ -0,0 +1,22 @@",
                "+import hashlib",
                "+import requests",
                "+import subprocess",
                "+API_KEY = 'xai-1234567890abcdefghij123456'",
                "+SAFE_EXAMPLE = 'your_api_key_placeholder'",
                "+DB_PASSWORD = 's3cr3tValue!'",
                "+SAMPLE_PASS = 'changeme'",
                "+WEBHOOK_SECRET = '9fK2mP8xQ4vL7nR1zW6cT3bY5'",
                "+SAFE_URL = 'https://example.com/webhooks/very-long-url-token'",
                "+def run(cmd, bucket=[]):",
                "+    eval(cmd)",
                "+    subprocess.run(",
                "+        cmd,",
                "+        shell=True,",
                "+    )",
                "+    requests.get('https://int.local', verify=False)",
                "+    digest = hashlib.md5(b'abc').hexdigest()",
                "+    breakpoint()",
                "+    try:",
                "+        pass",
                "+    except:",
                "+        # TODO: narrow exception",
                "+        pass  # type: ignore",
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
        for expected in (
            "secret-key",
            "high-entropy-secret",
            "hardcoded-password",
            "dangerous-eval",
            "subprocess-shell-true",
            "tls-verify-disabled",
            "weak-hash",
            "debug-breakpoint",
            "bare-except",
            "mutable-default-arg",
            "todo-fixme",
            "broad-ignore",
            "console-log",
        ):
            self.assertIn(expected, rule_ids, f"expected rule {expected} to trigger")

        self.assertEqual(len([f for f in report.findings if f.rule_id == "secret-key"]), 1)
        self.assertEqual(len([f for f in report.findings if f.rule_id == "high-entropy-secret"]), 1)
        self.assertEqual(len([f for f in report.findings if f.rule_id == "hardcoded-password"]), 1)
        self.assertEqual(report.risk_level, "HIGH")

    def test_fixture_sql_deserialization_and_xss(self) -> None:
        raw = (FIXTURES / "sample_security.diff").read_text(encoding="utf-8")
        report = analyze_diff(parse_unified_diff(raw))
        rule_ids = {f.rule_id for f in report.findings}
        self.assertIn("sql-string-format", rule_ids)
        self.assertIn("unsafe-deserialization", rule_ids)
        self.assertIn("xss-sink", rule_ids)
        self.assertIn("broad-ignore", rule_ids)
        self.assertIn("console-log", rule_ids)

    def test_inline_suppression_overrides_disabled_and_min_severity(self) -> None:
        raw = "\n".join(
            [
                "diff --git a/app.py b/app.py",
                "--- a/app.py",
                "+++ b/app.py",
                "@@ -1 +1,4 @@",
                " def f():",
                "+    eval(x)  # patchlens: ignore[dangerous-eval]",
                "+    eval(y)",
                "+    # TODO: follow up",
            ]
        )
        parsed = parse_unified_diff(raw)
        report = analyze_diff(
            parsed,
            severity_overrides={"todo-fixme": "medium"},
            min_severity="medium",
        )
        self.assertEqual(report.stats["suppressed"], 1)
        self.assertEqual(len([f for f in report.findings if f.rule_id == "dangerous-eval"]), 1)
        todo = [f for f in report.findings if f.rule_id == "todo-fixme"][0]
        self.assertEqual(todo.severity, "medium")

        disabled_report = analyze_diff(parsed, disabled_rules=["dangerous-eval", "todo-fixme"])
        self.assertEqual(disabled_report.findings, [])

    def test_custom_rules_and_size_rules(self) -> None:
        lines = ["diff --git a/src/big.py b/src/big.py", "--- a/src/big.py", "+++ b/src/big.py", "@@ -0,0 +1,105 @@"]
        lines.extend(f"+x_{i} = {i}" for i in range(104))
        lines.append("+print('hello')")
        parsed = parse_unified_diff("\n".join(lines))

        report = analyze_diff(
            parsed,
            large_diff_threshold=50,
            large_file_threshold=50,
            custom_rules=[
                CustomRuleConfig(
                    id="no-print",
                    pattern=r"\bprint\s*\(",
                    severity="low",
                    message="Avoid print() in src.",
                    languages=["python"],
                    paths=["src/*"],
                )
            ],
        )
        rule_ids = {f.rule_id for f in report.findings}
        self.assertIn("large-diff", rule_ids)
        self.assertIn("missing-tests", rule_ids)
        self.assertIn("no-print", rule_ids)
        self.assertEqual(calculate_risk_level(report.findings), "MEDIUM")

    def test_precision_and_recall_edge_cases(self) -> None:
        raw = "\n".join(
            [
                "diff --git a/edge.py b/edge.py",
                "--- a/edge.py",
                "+++ b/edge.py",
                "@@ -1,5 +1,11 @@",
                " def run(cmd):",
                "+    model.eval()",
                '+    msg = "console.log(\'not js\')"',
                "     subprocess.run(",
                "         cmd,",
                "-        shell=False,",
                "+        shell=True,",
                "     )",
                "+    data = yaml.load(raw)  # SafeLoader",
                "+    try: pass",
                "+    except: pass",
                "+    PASSWORD = 'pass phrase 123'",
                "+    DB_PASS = 'MyP@ss<word99!'",
                "diff --git a/env.sh b/env.sh",
                "--- a/env.sh",
                "+++ b/env.sh",
                "@@ -1 +1,3 @@",
                " # cfg",
                "+export NODE_TLS_REJECT_UNAUTHORIZED=0",
                "+DB_PASSWORD=RealProdPass99!",
            ]
        )
        findings = analyze_diff(parse_unified_diff(raw)).findings
        by_rule = {}
        for f in findings:
            by_rule.setdefault(f.rule_id, []).append(f)

        self.assertNotIn("dangerous-eval", by_rule)
        self.assertNotIn("console-log", by_rule)
        self.assertIn("subprocess-shell-true", by_rule)
        self.assertIn("unsafe-deserialization", by_rule)
        self.assertIn("bare-except", by_rule)
        self.assertEqual(len(by_rule.get("hardcoded-password", [])), 3)
        self.assertIn("tls-verify-disabled", by_rule)

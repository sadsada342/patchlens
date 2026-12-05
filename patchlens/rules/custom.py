from __future__ import annotations

import re
from typing import Sequence

from patchlens.config import CustomRuleConfig
from patchlens.git_parser import ParsedDiff, should_ignore
from patchlens.rules.base import Finding, Severity


def run_custom_rules(parsed: ParsedDiff, custom_rules: Sequence[CustomRuleConfig]) -> list[Finding]:
    if not custom_rules:
        return []

    compiled = [
        (rule, re.compile(rule.pattern))
        for rule in custom_rules
    ]
    findings: list[Finding] = []

    for diff_file in parsed.files:
        if diff_file.is_binary:
            continue

        for rule, regex in compiled:
            if rule.languages and diff_file.language not in rule.languages:
                continue
            if rule.paths and not should_ignore(diff_file.path, rule.paths):
                continue

            sev: Severity = rule.severity if rule.severity in {"low", "medium", "high"} else "medium"  # type: ignore[assignment]
            for hunk in diff_file.hunks:
                for diff_line in hunk.lines:
                    if diff_line.kind != "add":
                        continue
                    if regex.search(diff_line.content):
                        findings.append(
                            Finding(
                                rule_id=rule.id,
                                severity=sev,
                                file_path=diff_file.path,
                                line=diff_line.new_lineno,
                                message=rule.message,
                                suggestion=rule.suggestion,
                                snippet=diff_line.content.strip()[:160],
                                source="custom",
                            )
                        )
    return findings

from __future__ import annotations

from patchlens.metrics import is_source_file
from patchlens.rules.base import Finding, RuleContext, RuleMeta, Severity

RULES: tuple[RuleMeta, ...] = (
    RuleMeta(
        id="large-diff",
        category="size",
        default_severity="medium",
        summary="Single file or total diff exceeds configured line churn threshold.",
        example="(patch touches > 400 lines)",
    ),
    RuleMeta(
        id="missing-tests",
        category="size",
        default_severity="low",
        summary="Substantial source changes (>= 100 added lines) with no test files touched.",
        example="(120 lines added to src/ with 0 test changes)",
    ),
)


def check(ctx: RuleContext) -> list[Finding]:
    findings: list[Finding] = []

    source_additions = 0
    for diff_file in ctx.parsed.files:
        if diff_file.is_binary:
            continue

        if is_source_file(diff_file):
            source_additions += diff_file.additions

        if diff_file.churn > ctx.large_file_threshold:
            findings.append(
                Finding(
                    rule_id="large-diff",
                    severity="medium",
                    file_path=diff_file.path,
                    line=None,
                    message=f"Large file churn ({diff_file.churn} lines changed in {diff_file.path}).",
                    suggestion="Split unrelated changes into smaller commits when practical.",
                )
            )

    total_churn = ctx.parsed.total_churn
    if total_churn > ctx.large_diff_threshold:
        sev: Severity = "high" if total_churn > ctx.large_diff_threshold * 2.5 else "medium"
        findings.append(
            Finding(
                rule_id="large-diff",
                severity=sev,
                file_path="(diff)",
                line=None,
                message=f"Diff touches {total_churn} lines across {ctx.parsed.file_count} files.",
                suggestion="Consider splitting large patches into smaller, reviewable commits.",
            )
        )

    if source_additions >= 100 and ctx.metrics.test_files == 0:
        findings.append(
            Finding(
                rule_id="missing-tests",
                severity="low",
                file_path="(diff)",
                line=None,
                message=f"{source_additions} source lines added without corresponding test updates.",
                suggestion="Add unit or integration tests covering the new behavior if applicable.",
            )
        )

    return findings

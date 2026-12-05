from __future__ import annotations

from typing import Mapping, Sequence

from patchlens.config import Config, CustomRuleConfig
from patchlens.git_parser import ParsedDiff
from patchlens.metrics import compute_metrics
from patchlens.rules import custom, quality, secrets, security, size
from patchlens.rules.base import (
    SEVERITY_RANK,
    Finding,
    HeuristicReport,
    RiskLevel,
    RuleContext,
    RuleMeta,
    Severity,
    calculate_risk_level,
    parse_inline_suppression,
)

BUILTIN_RULES: tuple[RuleMeta, ...] = (
    *secrets.RULES,
    *security.RULES,
    *quality.RULES,
    *size.RULES,
)

_RULES_BY_ID: dict[str, RuleMeta] = {r.id: r for r in BUILTIN_RULES}

__all__ = [
    "BUILTIN_RULES",
    "Finding",
    "HeuristicReport",
    "RiskLevel",
    "RuleMeta",
    "Severity",
    "analyze_diff",
    "calculate_risk_level",
    "get_rule_meta",
]


def get_rule_meta(rule_id: str) -> RuleMeta | None:
    return _RULES_BY_ID.get(rule_id)


def _suppressed_map(parsed: ParsedDiff) -> dict[tuple[str, int], set[str] | str]:
    suppressions: dict[tuple[str, int], set[str] | str] = {}
    for f in parsed.files:
        if f.is_binary:
            continue
        for hunk in f.hunks:
            for ln in hunk.lines:
                if ln.kind == "add" and ln.new_lineno is not None:
                    sup = parse_inline_suppression(ln.content)
                    if sup is not None:
                        suppressions[(f.path, ln.new_lineno)] = sup
    return suppressions


def analyze_diff(
    parsed: ParsedDiff,
    *,
    config: Config | None = None,
    large_diff_threshold: int | None = None,
    large_file_threshold: int | None = None,
    disabled_rules: Sequence[str] | None = None,
    severity_overrides: Mapping[str, str] | None = None,
    custom_rules: Sequence[CustomRuleConfig] | None = None,
    min_severity: Severity = "low",
) -> HeuristicReport:
    """Run all enabled built-in and custom static checks against a parsed diff."""
    eff_diff_thresh = (
        large_diff_threshold
        if large_diff_threshold is not None
        else (config.large_diff_threshold if config is not None else 400)
    )
    eff_file_thresh = (
        large_file_threshold
        if large_file_threshold is not None
        else (config.large_file_threshold if config is not None else 250)
    )

    disabled: set[str] = set(config.disabled_rules if config is not None else ())
    if disabled_rules:
        disabled.update(disabled_rules)

    overrides: dict[str, str] = dict(config.severity_overrides if config is not None else {})
    if severity_overrides:
        overrides.update({k: v.lower() for k, v in severity_overrides.items()})

    eff_custom = list(config.custom_rules if config is not None else ())
    if custom_rules:
        eff_custom.extend(custom_rules)

    metrics = compute_metrics(parsed)
    ctx = RuleContext(
        parsed=parsed,
        metrics=metrics,
        large_diff_threshold=eff_diff_thresh,
        large_file_threshold=eff_file_thresh,
    )

    raw_findings: list[Finding] = []
    for checker in (secrets.check, security.check, quality.check, size.check):
        raw_findings.extend(checker(ctx))
    raw_findings.extend(custom.run_custom_rules(parsed, eff_custom))

    suppressions = _suppressed_map(parsed)
    min_rank = SEVERITY_RANK.get(min_severity, 1)

    kept: list[Finding] = []
    suppressed_count = 0

    for finding in raw_findings:
        if finding.rule_id in disabled:
            suppressed_count += 1
            continue

        if finding.line is not None:
            sup = suppressions.get((finding.file_path, finding.line))
            if sup == "*" or (isinstance(sup, set) and finding.rule_id in sup):
                suppressed_count += 1
                continue

        if finding.rule_id in overrides:
            new_sev = overrides[finding.rule_id]
            if new_sev in SEVERITY_RANK:
                finding.severity = new_sev  # type: ignore[assignment]

        if SEVERITY_RANK.get(finding.severity, 1) < min_rank:
            continue

        kept.append(finding)

    risk_level = calculate_risk_level(kept)
    stats = {
        "files_changed": parsed.file_count,
        "additions": parsed.total_additions,
        "deletions": parsed.total_deletions,
        "high": sum(1 for f in kept if f.severity == "high"),
        "medium": sum(1 for f in kept if f.severity == "medium"),
        "low": sum(1 for f in kept if f.severity == "low"),
        "total_findings": len(kept),
        "suppressed": suppressed_count,
    }
    return HeuristicReport(findings=kept, risk_level=risk_level, stats=stats)

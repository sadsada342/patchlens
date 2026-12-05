from __future__ import annotations

# Backward-compatible facade; rules live under patchlens/rules/.
from patchlens.rules import (
    BUILTIN_RULES,
    Finding,
    HeuristicReport,
    RiskLevel,
    RuleMeta,
    Severity,
    analyze_diff,
    calculate_risk_level,
    get_rule_meta,
)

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

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class ReviewProfile:
    name: str
    description: str
    min_severity: str = "low"
    min_confidence: float = 0.0
    no_nits: bool = False
    disabled_rules: tuple[str, ...] = ()
    severity_overrides: Mapping[str, str] = field(default_factory=dict)
    fail_on: str | None = None
    context_lines: int = 8


BUILTIN_PROFILES: dict[str, ReviewProfile] = {
    "balanced": ReviewProfile(
        name="balanced",
        description="Default balance of static checks and LLM signal filtering.",
        min_severity="low",
        min_confidence=0.5,
        no_nits=False,
        context_lines=8,
    ),
    "no-nits": ReviewProfile(
        name="no-nits",
        description="Drops style nits, TODOs, console.log, and low-confidence LLM remarks.",
        min_severity="medium",
        min_confidence=0.7,
        no_nits=True,
        disabled_rules=("todo-fixme", "console-log", "broad-ignore", "missing-tests"),
        context_lines=8,
    ),
    "security": ReviewProfile(
        name="security",
        description="Focuses on leaked credentials, injection risks, TLS, and unsafe deserialization.",
        min_severity="medium",
        min_confidence=0.65,
        no_nits=True,
        disabled_rules=("todo-fixme", "console-log", "broad-ignore", "missing-tests", "mutable-default-arg"),
        fail_on="high",
        context_lines=10,
    ),
    "strict": ReviewProfile(
        name="strict",
        description="High-bar gate that upgrades bare-except/mutable defaults and fails on medium+.",
        min_severity="low",
        min_confidence=0.4,
        no_nits=False,
        severity_overrides={"bare-except": "high", "mutable-default-arg": "high"},
        fail_on="medium",
        context_lines=12,
    ),
    "quick": ReviewProfile(
        name="quick",
        description="Fast triage pass with compact context and medium+ threshold.",
        min_severity="medium",
        min_confidence=0.75,
        no_nits=True,
        context_lines=4,
    ),
}


def resolve_profile(
    name: str,
    custom_profiles: Mapping[str, Mapping[str, Any]] | None = None,
) -> ReviewProfile:
    key = name.strip().lower()
    if custom_profiles and key in custom_profiles:
        raw = custom_profiles[key]
        base = BUILTIN_PROFILES.get(str(raw.get("extends") or "balanced"), BUILTIN_PROFILES["balanced"])
        disabled = tuple(raw.get("disabled_rules", base.disabled_rules))
        overrides = dict(base.severity_overrides)
        if isinstance(raw.get("severity_overrides"), Mapping):
            overrides.update({str(k): str(v).lower() for k, v in raw["severity_overrides"].items()})
        return ReviewProfile(
            name=key,
            description=str(raw.get("description") or f"Custom profile '{key}'"),
            min_severity=str(raw.get("min_severity") or base.min_severity).lower(),
            min_confidence=float(raw.get("min_confidence", base.min_confidence)),
            no_nits=bool(raw.get("no_nits", base.no_nits)),
            disabled_rules=disabled,
            severity_overrides=overrides,
            fail_on=raw.get("fail_on", base.fail_on),
            context_lines=int(raw.get("context_lines", base.context_lines)),
        )

    if key in BUILTIN_PROFILES:
        return BUILTIN_PROFILES[key]

    available = sorted(set(BUILTIN_PROFILES) | set(custom_profiles or ()))
    raise ValueError(f"unknown profile '{name}' (available: {', '.join(available)})")


def list_profiles() -> list[ReviewProfile]:
    return list(BUILTIN_PROFILES.values())

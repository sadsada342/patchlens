from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

_VALID_SEVERITIES = {"low", "medium", "high"}
_VALID_FAIL_ON = {"medium", "high"}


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
        extends_raw = raw.get("extends")
        if extends_raw is None:
            base = BUILTIN_PROFILES["balanced"]
        else:
            if not isinstance(extends_raw, str):
                raise ValueError(f"profile '{key}.extends' must be a string")
            ext_key = extends_raw.strip().lower()
            if ext_key not in BUILTIN_PROFILES:
                raise ValueError(f"profile '{key}' extends unknown built-in profile '{extends_raw}'")
            base = BUILTIN_PROFILES[ext_key]

        raw_desc = raw.get("description")
        if raw_desc is not None and not isinstance(raw_desc, str):
            raise ValueError(f"profile '{key}.description' must be a string")
        description = raw_desc if raw_desc is not None else f"Custom profile '{key}'"

        raw_disabled = raw.get("disabled_rules")
        if raw_disabled is None:
            disabled = base.disabled_rules
        elif isinstance(raw_disabled, (list, tuple)) and all(isinstance(x, str) for x in raw_disabled):
            disabled = tuple(x.strip() for x in raw_disabled if x.strip())
        else:
            raise ValueError(f"profile '{key}.disabled_rules' must be a list of rule ID strings")

        overrides = dict(base.severity_overrides)
        raw_overrides = raw.get("severity_overrides")
        if raw_overrides is not None:
            if not isinstance(raw_overrides, Mapping):
                raise ValueError(f"profile '{key}.severity_overrides' must be a JSON object")
            for k, v in raw_overrides.items():
                if not isinstance(k, str) or not isinstance(v, str):
                    raise ValueError(f"profile '{key}.severity_overrides' keys and values must be strings")
                norm_v = v.strip().lower()
                if norm_v not in _VALID_SEVERITIES:
                    raise ValueError(f"profile '{key}' has invalid override severity '{v}' for '{k}'")
                overrides[k.strip()] = norm_v

        raw_min_sev = raw.get("min_severity")
        if raw_min_sev is None:
            min_severity = base.min_severity
        elif isinstance(raw_min_sev, str) and raw_min_sev.strip().lower() in _VALID_SEVERITIES:
            min_severity = raw_min_sev.strip().lower()
        else:
            raise ValueError(f"profile '{key}.min_severity' must be low, medium, or high")

        raw_min_conf = raw.get("min_confidence")
        if raw_min_conf is None:
            min_confidence = base.min_confidence
        elif (
            not isinstance(raw_min_conf, bool)
            and isinstance(raw_min_conf, (int, float))
            and 0.0 <= float(raw_min_conf) <= 1.0
        ):
            min_confidence = float(raw_min_conf)
        else:
            raise ValueError(f"profile '{key}.min_confidence' must be a number between 0.0 and 1.0")

        raw_no_nits = raw.get("no_nits")
        if raw_no_nits is None:
            no_nits = base.no_nits
        elif isinstance(raw_no_nits, bool):
            no_nits = raw_no_nits
        else:
            raise ValueError(f"profile '{key}.no_nits' must be a boolean")

        if "fail_on" in raw:
            raw_fail_on = raw["fail_on"]
            if raw_fail_on is None:
                fail_on = None
            elif isinstance(raw_fail_on, str) and raw_fail_on.strip().lower() in _VALID_FAIL_ON:
                fail_on = raw_fail_on.strip().lower()
            else:
                raise ValueError(f"profile '{key}.fail_on' must be null, medium, or high")
        else:
            fail_on = base.fail_on

        raw_ctx = raw.get("context_lines")
        if raw_ctx is None:
            context_lines = base.context_lines
        elif not isinstance(raw_ctx, bool) and isinstance(raw_ctx, int) and raw_ctx >= 0:
            context_lines = raw_ctx
        else:
            raise ValueError(f"profile '{key}.context_lines' must be a non-negative integer")

        return ReviewProfile(
            name=key,
            description=description,
            min_severity=min_severity,
            min_confidence=min_confidence,
            no_nits=no_nits,
            disabled_rules=disabled,
            severity_overrides=overrides,
            fail_on=fail_on,
            context_lines=context_lines,
        )

    if key in BUILTIN_PROFILES:
        return BUILTIN_PROFILES[key]

    available = sorted(set(BUILTIN_PROFILES) | set(custom_profiles or ()))
    raise ValueError(f"unknown profile '{name}' (available: {', '.join(available)})")


def list_profiles() -> list[ReviewProfile]:
    return list(BUILTIN_PROFILES.values())

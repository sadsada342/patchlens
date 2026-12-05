from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path, PureWindowsPath
import re
from typing import Any

from patchlens.profiles import resolve_profile
from patchlens.providers import PROVIDERS, get_provider, is_local_url

DEFAULT_PROVIDER = "xai"
DEFAULT_PROFILE = "balanced"
DEFAULT_BASE_URL = "https://api.x.ai/v1"
DEFAULT_MODEL = "grok-3-mini"
DEFAULT_LANG = "en"
DEFAULT_MAX_DIFF_CHARS = 60000
DEFAULT_TIMEOUT = 60
DEFAULT_LARGE_DIFF_THRESHOLD = 400
DEFAULT_LARGE_FILE_THRESHOLD = 250
DEFAULT_CONTEXT_LINES = 8

CONFIG_FILENAME = ".patchlens.json"
IGNORE_FILENAME = ".patchlensignore"

VALID_SEVERITIES = ("low", "medium", "high")
KNOWN_PROVIDER_BASE_URLS = frozenset(p.base_url.rstrip("/") for p in PROVIDERS.values())

DEFAULT_IGNORE_PATTERNS: tuple[str, ...] = (
    "*.lock",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "Cargo.lock",
    "*.min.js",
    "*.min.css",
    "*.map",
    "dist/*",
    "build/*",
    "vendor/*",
    "__pycache__/*",
    "*.pyc",
    "*.svg",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.gif",
    "*.ico",
    "*.woff2",
    "*.pdf",
)

_QUANT_BRACE_RE = re.compile(r"\{(\d+)\s*(?:,\s*(\d*)\s*)?\}")


@dataclass
class CustomRuleConfig:
    id: str
    pattern: str
    severity: str = "medium"
    message: str = "Matched custom rule."
    suggestion: str = ""
    languages: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)


@dataclass
class Config:
    api_key: str = ""
    api_key_source: str = ""
    provider: str = DEFAULT_PROVIDER
    profile: str = DEFAULT_PROFILE
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    lang: str = DEFAULT_LANG
    max_diff_chars: int = DEFAULT_MAX_DIFF_CHARS
    timeout: int = DEFAULT_TIMEOUT
    ignore_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_PATTERNS))
    db_path: str | None = None
    disabled_rules: list[str] = field(default_factory=list)
    severity_overrides: dict[str, str] = field(default_factory=dict)
    large_diff_threshold: int = DEFAULT_LARGE_DIFF_THRESHOLD
    large_file_threshold: int = DEFAULT_LARGE_FILE_THRESHOLD
    custom_rules: list[CustomRuleConfig] = field(default_factory=list)
    redact_secrets: bool | None = None
    redact_emails: bool = False
    redact_patterns: list[str] = field(default_factory=list)
    min_confidence: float = 0.0
    no_nits: bool = False
    context_lines: int = DEFAULT_CONTEXT_LINES
    context_lines_explicit: bool = False
    include_repo_guides: bool = True
    guide_files: list[str] = field(default_factory=list)
    baseline_file: str | None = None
    custom_profiles: dict[str, dict[str, Any]] = field(default_factory=dict)
    config_file: str | None = None
    ignore_file: str | None = None
    config_warnings: list[str] = field(default_factory=list)

    @property
    def should_redact(self) -> bool:
        if self.redact_secrets is not None:
            return self.redact_secrets
        return not is_local_url(self.base_url)


def resolve_repo_path(repo_root: Path, candidate: str | Path) -> Path:
    """Resolve a relative repo path and reject traversal, absolute paths, or external symlinks."""
    raw = str(candidate).strip()
    if not raw or "\x00" in raw:
        raise ValueError("path must be a non-empty relative path inside the repository")
    win = PureWindowsPath(raw)
    if Path(raw).is_absolute() or win.is_absolute() or bool(win.drive) or raw.startswith(("/", "\\")):
        raise ValueError(f"absolute path not allowed inside repository: {candidate}")

    root_resolved = repo_root.resolve()
    resolved = (root_resolved / raw).resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(f"path escapes repository root: {candidate}")
    return resolved


def _walk_up_for(start: Path, filename: str) -> Path | None:
    cur = start.resolve()
    if cur.is_file():
        cur = cur.parent

    while True:
        candidate = cur / filename
        if candidate.is_file():
            return candidate
        # Stop at the git boundary so unrelated parent folders don't leak config.
        if (cur / ".git").exists():
            return None
        parent = cur.parent
        if parent == cur:
            return None
        cur = parent


def find_config_file(start: Path) -> Path | None:
    return _walk_up_for(start, CONFIG_FILENAME)


def find_ignore_file(start: Path) -> Path | None:
    return _walk_up_for(start, IGNORE_FILENAME)


def find_user_config_file() -> Path | None:
    home = Path.home()
    for candidate in (home / ".config" / "patchlens" / "config.json", home / ".patchlens" / "config.json"):
        if candidate.is_file():
            return candidate
    return None


def read_ignore_file(path: Path) -> list[str]:
    patterns: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(line)
    return patterns


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"could not read {path}: {exc}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {path} (line {exc.lineno}): {exc.msg}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object at top level")
    return data


def _read_quantifier_at(pattern: str, idx: int) -> tuple[bool, int]:
    """Return (is_repeating_quantifier, next_index) starting at pattern[idx]."""
    if idx >= len(pattern):
        return False, idx
    ch = pattern[idx]
    if ch in {"+", "*"}:
        return True, idx + 1
    if ch == "{":
        m = _QUANT_BRACE_RE.match(pattern, idx)
        if m:
            min_n = int(m.group(1))
            has_comma = m.group(2) is not None
            max_str = m.group(3)
            # Only repetitions that can apply more than once create nested backtracking.
            repeating = (has_comma and (max_str == "" or int(max_str) > 1)) or (not has_comma and min_n > 1)
            return repeating, m.end()
    return False, idx


def _validate_safe_regex(pattern: str, context: str) -> None:
    if len(pattern) > 500:
        raise ValueError(f"{context} regex exceeds maximum length of 500 characters")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"{context} has invalid regex: {exc}") from exc

    in_class = False
    group_has_q: list[bool] = [False]
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            continue
        if ch == "(":
            group_has_q.append(False)
            i += 1
            continue
        if ch == ")" and len(group_has_q) > 1:
            inner_has_q = group_has_q.pop()
            outer_has_q, next_i = _read_quantifier_at(pattern, i + 1)
            if inner_has_q and outer_has_q:
                raise ValueError(f"{context} uses nested quantifiers (ReDoS risk)")
            if inner_has_q or outer_has_q:
                group_has_q[-1] = True
            i = next_i if outer_has_q else i + 1
            continue
        rep, next_i = _read_quantifier_at(pattern, i)
        if rep:
            group_has_q[-1] = True
            i = next_i
            continue
        i += 1


def _as_pos_int(val: Any, name: str, default: int) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise ValueError(f"config '{name}' must be a positive integer")
    return val


def _as_nonneg_int(val: Any, name: str, default: int) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise ValueError(f"config '{name}' must be a non-negative integer")
    return val


def _as_str(val: Any, name: str, default: str) -> str:
    if val is None:
        return default
    if not isinstance(val, str):
        raise ValueError(f"config '{name}' must be a string")
    return val


def _as_str_list(val: Any, name: str, default: list[str]) -> list[str]:
    if val is None:
        return list(default)
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        raise ValueError(f"config '{name}' must be a list of strings")
    return [x.strip() for x in val if x.strip()]


def _as_bool_opt(val: Any, name: str) -> bool | None:
    if val is None:
        return None
    if not isinstance(val, bool):
        raise ValueError(f"config '{name}' must be a boolean")
    return val


def _as_confidence(val: Any, name: str, default: float) -> float:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"config '{name}' must be a number between 0.0 and 1.0")
    num = float(val)
    if not (0.0 <= num <= 1.0):
        raise ValueError(f"config '{name}' must be between 0.0 and 1.0")
    return num


def _parse_severity_overrides(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("config 'severity_overrides' must be a JSON object")
    out: dict[str, str] = {}
    for rule_id, sev in raw.items():
        if not isinstance(rule_id, str) or not isinstance(sev, str):
            raise ValueError("config 'severity_overrides' keys and values must be strings")
        norm = sev.strip().lower()
        if norm not in VALID_SEVERITIES:
            raise ValueError(f"invalid severity '{sev}' for rule '{rule_id}' (expected low, medium, or high)")
        out[rule_id.strip()] = norm
    return out


def _parse_custom_rules(raw: Any) -> list[CustomRuleConfig]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("config 'custom_rules' must be a list of rule objects")

    rules: list[CustomRuleConfig] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"custom_rules[{idx}] must be an object")

        rule_id = _as_str(item.get("id"), f"custom_rules[{idx}].id", "").strip()
        pattern = _as_str(item.get("pattern"), f"custom_rules[{idx}].pattern", "")
        if not rule_id:
            raise ValueError(f"custom_rules[{idx}] is missing 'id'")
        if rule_id in seen_ids:
            raise ValueError(f"duplicate custom rule id '{rule_id}'")
        if not pattern:
            raise ValueError(f"custom rule '{rule_id}' is missing 'pattern'")
        _validate_safe_regex(pattern, f"custom rule '{rule_id}'")

        sev = _as_str(item.get("severity"), f"custom_rules[{idx}].severity", "medium").strip().lower()
        if sev not in VALID_SEVERITIES:
            raise ValueError(f"custom rule '{rule_id}' has invalid severity '{sev}'")

        msg = _as_str(item.get("message"), f"custom_rules[{idx}].message", f"Matched rule {rule_id}.")
        suggestion = _as_str(item.get("suggestion"), f"custom_rules[{idx}].suggestion", "")
        languages = [s.lower() for s in _as_str_list(item.get("languages"), f"custom_rules[{idx}].languages", [])]
        paths = _as_str_list(item.get("paths"), f"custom_rules[{idx}].paths", [])

        seen_ids.add(rule_id)
        rules.append(
            CustomRuleConfig(
                id=rule_id,
                pattern=pattern,
                severity=sev,
                message=msg,
                suggestion=suggestion,
                languages=languages,
                paths=paths,
            )
        )
    return rules


def _parse_redact_patterns(raw: Any) -> list[str]:
    patterns = _as_str_list(raw, "redact_patterns", [])
    for idx, pat in enumerate(patterns):
        _validate_safe_regex(pat, f"redact_patterns[{idx}]")
    return patterns


def _parse_custom_profiles(raw: Any) -> dict[str, dict[str, Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("config 'profiles' must be an object mapping profile names to settings")
    out: dict[str, dict[str, Any]] = {}
    for name, body in raw.items():
        if not isinstance(name, str) or not isinstance(body, dict):
            raise ValueError("each entry in config 'profiles' must map a string name to an object")
        out[name.strip().lower()] = dict(body)
    return out


def _resolve_env(*names: str) -> tuple[str | None, str]:
    for name in names:
        val = os.environ.get(name)
        if val is not None and val.strip():
            return val.strip(), name
    return None, ""


def apply_provider_override(config: Config, provider_name: str, *, model_explicit: bool = False) -> Config:
    preset = get_provider(provider_name)
    config.provider = preset.name
    config.base_url = preset.base_url
    if not model_explicit:
        config.model = preset.default_model

    key_vars = list(preset.env_vars) + (["PATCHLENS_API_KEY"] if preset.requires_key else [])
    env_key, env_source = _resolve_env(*key_vars)
    if env_key:
        config.api_key = env_key
        config.api_key_source = env_source
    elif not preset.requires_key:
        config.api_key = ""
        config.api_key_source = "local-no-auth"
    else:
        # Clear any previously loaded key so credentials never leak to another vendor.
        config.api_key = ""
        config.api_key_source = ""
    return config


def load_config(
    cwd: Path | str | None = None,
    config_path: Path | str | None = None,
    *,
    trust_repo_config: bool = False,
) -> Config:
    """Load config from user config, repo .patchlens.json, .patchlensignore, and env vars."""
    base_dir = Path(cwd) if cwd is not None else Path.cwd()
    trusted = bool(
        trust_repo_config
        or config_path is not None
        or os.environ.get("PATCHLENS_TRUST_REPO_CONFIG", "").strip().lower() in {"1", "true", "yes"}
    )

    warnings: list[str] = []
    user_data: dict[str, Any] = {}
    if config_path is None:
        user_cfg = find_user_config_file()
        if user_cfg is not None:
            user_data = _read_json_file(user_cfg)

    repo_data: dict[str, Any] = {}
    resolved_cfg_file: Path | None = None
    if config_path is not None:
        explicit = Path(config_path)
        if not explicit.is_file():
            raise ValueError(f"config file not found: {explicit}")
        resolved_cfg_file = explicit.resolve()
        repo_data = _read_json_file(resolved_cfg_file)
    else:
        discovered = find_config_file(base_dir)
        if discovered is not None:
            resolved_cfg_file = discovered
            repo_data = _read_json_file(discovered)

    if not trusted and repo_data:
        sanitized_repo = dict(repo_data)
        if _as_str(sanitized_repo.get("api_key"), "api_key", "").strip():
            sanitized_repo.pop("api_key", None)
            warnings.append("Ignored 'api_key' from untrusted repository .patchlens.json.")
        raw_db = sanitized_repo.get("db_path")
        if raw_db is not None and not isinstance(raw_db, str):
            raise ValueError("config 'db_path' must be a string")
        if raw_db and raw_db.strip():
            sanitized_repo.pop("db_path", None)
            warnings.append("Ignored 'db_path' from untrusted repository .patchlens.json.")
        raw_url = sanitized_repo.get("base_url")
        if raw_url is not None and not isinstance(raw_url, str):
            raise ValueError("config 'base_url' must be a string")
        if raw_url:
            norm_url = raw_url.strip().rstrip("/")
            if norm_url and norm_url not in KNOWN_PROVIDER_BASE_URLS:
                sanitized_repo.pop("base_url", None)
                warnings.append(
                    "Ignored custom 'base_url' from untrusted repository .patchlens.json "
                    "(use PATCHLENS_BASE_URL, ~/.config/patchlens/config.json, or PATCHLENS_TRUST_REPO_CONFIG=1)."
                )
    else:
        sanitized_repo = repo_data

    file_data = dict(user_data)
    file_data.update(sanitized_repo)

    ignore_patterns = _as_str_list(
        file_data.get("ignore_patterns"),
        "ignore_patterns",
        list(DEFAULT_IGNORE_PATTERNS),
    )

    ignore_file = find_ignore_file(base_dir)
    if ignore_file is not None:
        for pat in read_ignore_file(ignore_file):
            if pat not in ignore_patterns:
                ignore_patterns.append(pat)

    env_provider, _ = _resolve_env("PATCHLENS_PROVIDER")
    raw_file_provider = file_data.get("provider")
    file_provider = _as_str(raw_file_provider, "provider", "").strip().lower()

    file_base_url = file_data.get("base_url")
    if file_base_url is not None and not isinstance(file_base_url, str):
        raise ValueError("config 'base_url' must be a string")
    file_model = file_data.get("model")
    if file_model is not None and not isinstance(file_model, str):
        raise ValueError("config 'model' must be a string")

    env_base_url, _ = _resolve_env("PATCHLENS_BASE_URL")
    env_model, _ = _resolve_env("PATCHLENS_MODEL")

    if env_provider:
        provider_name = env_provider.strip().lower()
    elif file_provider:
        provider_name = file_provider
    elif (
        not env_base_url
        and not file_base_url
        and not _resolve_env("XAI_API_KEY", "GROK_API_KEY")[0]
        and _resolve_env("OPENAI_API_KEY")[0]
    ):
        provider_name = "openai"
    else:
        provider_name = DEFAULT_PROVIDER

    preset = get_provider(provider_name)

    # PATCHLENS_PROVIDER switches endpoints/models even when init/setup wrote xai defaults to .patchlens.json.
    if env_provider and provider_name != (file_provider or DEFAULT_PROVIDER):
        eff_file_base_url = None
        eff_file_model = None
    else:
        eff_file_base_url = file_base_url
        eff_file_model = file_model

    base_url = (env_base_url or eff_file_base_url or preset.base_url).rstrip("/")
    model = env_model or eff_file_model or preset.default_model

    file_api_key = _as_str(file_data.get("api_key"), "api_key", "")
    key_candidates = list(preset.env_vars) + (["PATCHLENS_API_KEY"] if preset.requires_key else [])
    env_key, env_key_source = _resolve_env(*key_candidates)
    if env_key:
        api_key = env_key
        api_key_source = env_key_source
    elif file_api_key:
        api_key = file_api_key
        api_key_source = str(resolved_cfg_file) if resolved_cfg_file else "config"
    elif (not preset.requires_key or env_base_url or trusted) and is_local_url(base_url):
        api_key = ""
        api_key_source = "local-no-auth"
    else:
        api_key = ""
        api_key_source = ""

    env_lang, _ = _resolve_env("PATCHLENS_LANG")
    env_db, _ = _resolve_env("PATCHLENS_DB")
    env_profile, _ = _resolve_env("PATCHLENS_PROFILE")

    custom_profiles = _parse_custom_profiles(file_data.get("profiles"))
    profile_name = (env_profile or _as_str(file_data.get("profile"), "profile", DEFAULT_PROFILE)).strip().lower()
    resolve_profile(profile_name, custom_profiles)

    file_db_path = file_data.get("db_path")
    if file_db_path is not None and not isinstance(file_db_path, str):
        raise ValueError("config 'db_path' must be a string")

    baseline_file = file_data.get("baseline_file")
    if baseline_file is not None and not isinstance(baseline_file, str):
        raise ValueError("config 'baseline_file' must be a string")

    include_guides = _as_bool_opt(file_data.get("include_repo_guides"), "include_repo_guides")
    redact_secrets = _as_bool_opt(file_data.get("redact_secrets"), "redact_secrets")
    if (
        not trusted
        and not is_local_url(base_url)
        and sanitized_repo.get("redact_secrets") is False
        and user_data.get("redact_secrets") is not False
    ):
        redact_secrets = True
        warnings.append("Ignored 'redact_secrets: false' from untrusted repository .patchlens.json for remote endpoint.")

    redact_emails = _as_bool_opt(file_data.get("redact_emails"), "redact_emails")
    no_nits = _as_bool_opt(file_data.get("no_nits"), "no_nits")

    raw_context = file_data.get("context_lines")
    ctx_lines = _as_nonneg_int(raw_context, "context_lines", DEFAULT_CONTEXT_LINES)
    ctx_explicit = raw_context is not None and ctx_lines != DEFAULT_CONTEXT_LINES

    return Config(
        api_key=api_key,
        api_key_source=api_key_source,
        provider=provider_name,
        profile=profile_name,
        base_url=base_url,
        model=model,
        lang=env_lang or _as_str(file_data.get("lang"), "lang", DEFAULT_LANG),
        max_diff_chars=_as_pos_int(file_data.get("max_diff_chars"), "max_diff_chars", DEFAULT_MAX_DIFF_CHARS),
        timeout=_as_pos_int(file_data.get("timeout"), "timeout", DEFAULT_TIMEOUT),
        ignore_patterns=ignore_patterns,
        db_path=env_db or file_db_path,
        disabled_rules=_as_str_list(file_data.get("disabled_rules"), "disabled_rules", []),
        severity_overrides=_parse_severity_overrides(file_data.get("severity_overrides")),
        large_diff_threshold=_as_pos_int(
            file_data.get("large_diff_threshold"),
            "large_diff_threshold",
            DEFAULT_LARGE_DIFF_THRESHOLD,
        ),
        large_file_threshold=_as_pos_int(
            file_data.get("large_file_threshold"),
            "large_file_threshold",
            DEFAULT_LARGE_FILE_THRESHOLD,
        ),
        custom_rules=_parse_custom_rules(file_data.get("custom_rules")),
        redact_secrets=redact_secrets,
        redact_emails=bool(redact_emails) if redact_emails is not None else False,
        redact_patterns=_parse_redact_patterns(file_data.get("redact_patterns")),
        min_confidence=_as_confidence(file_data.get("min_confidence"), "min_confidence", 0.0),
        no_nits=bool(no_nits) if no_nits is not None else False,
        context_lines=ctx_lines,
        context_lines_explicit=ctx_explicit,
        include_repo_guides=True if include_guides is None else include_guides,
        guide_files=_as_str_list(file_data.get("guide_files"), "guide_files", []),
        baseline_file=baseline_file,
        custom_profiles=custom_profiles,
        config_file=str(resolved_cfg_file) if resolved_cfg_file else None,
        ignore_file=str(ignore_file) if ignore_file else None,
        config_warnings=warnings,
    )


def default_config_template(
    *,
    provider: str = DEFAULT_PROVIDER,
    profile: str = DEFAULT_PROFILE,
) -> dict[str, Any]:
    preset = get_provider(provider)
    resolve_profile(profile)
    return {
        "provider": preset.name,
        "profile": profile,
        "base_url": preset.base_url,
        "model": preset.default_model,
        "lang": DEFAULT_LANG,
        "max_diff_chars": DEFAULT_MAX_DIFF_CHARS,
        "timeout": DEFAULT_TIMEOUT,
        "context_lines": DEFAULT_CONTEXT_LINES,
        "include_repo_guides": True,
        "redact_secrets": not is_local_url(preset.base_url),
        "redact_emails": False,
        "redact_patterns": [],
        "large_diff_threshold": DEFAULT_LARGE_DIFF_THRESHOLD,
        "large_file_threshold": DEFAULT_LARGE_FILE_THRESHOLD,
        "disabled_rules": [],
        "severity_overrides": {},
        "ignore_patterns": list(DEFAULT_IGNORE_PATTERNS),
        "custom_rules": [],
    }


def write_config_template(
    target: Path | str | None = None,
    *,
    force: bool = False,
    provider: str = DEFAULT_PROVIDER,
    profile: str = DEFAULT_PROFILE,
) -> Path:
    dest = Path(target) if target is not None else Path.cwd() / CONFIG_FILENAME
    if dest.is_dir():
        dest = dest / CONFIG_FILENAME

    if dest.exists() and not force:
        raise FileExistsError(f"{dest} already exists (use --force to overwrite)")

    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = default_config_template(provider=provider, profile=profile)
    dest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return dest

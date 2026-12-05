from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any

DEFAULT_BASE_URL = "https://api.x.ai/v1"
DEFAULT_MODEL = "grok-3-mini"
DEFAULT_LANG = "en"
DEFAULT_MAX_DIFF_CHARS = 60000
DEFAULT_TIMEOUT = 60
DEFAULT_LARGE_DIFF_THRESHOLD = 400
DEFAULT_LARGE_FILE_THRESHOLD = 250

CONFIG_FILENAME = ".patchlens.json"
IGNORE_FILENAME = ".patchlensignore"

VALID_SEVERITIES = ("low", "medium", "high")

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
    config_file: str | None = None
    ignore_file: str | None = None


def _walk_up_for(start: Path, filename: str) -> Path | None:
    cur = start.resolve()
    if cur.is_file():
        cur = cur.parent

    while True:
        candidate = cur / filename
        if candidate.is_file():
            return candidate
        # Don't bleed settings across unrelated parent directories outside a repo.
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


def _as_pos_int(val: Any, name: str, default: int) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise ValueError(f"config '{name}' must be a positive integer")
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
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"custom rule '{rule_id}' has invalid regex: {exc}") from exc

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


def _resolve_env(*names: str) -> tuple[str | None, str]:
    for name in names:
        val = os.environ.get(name)
        if val is not None and val.strip():
            return val.strip(), name
    return None, ""


def load_config(
    cwd: Path | str | None = None,
    config_path: Path | str | None = None,
) -> Config:
    """Load config from .patchlens.json, .patchlensignore, and environment variables.

    Env vars override file settings. Ignore patterns from .patchlensignore are
    appended after config ignore_patterns.
    """
    base_dir = Path(cwd) if cwd is not None else Path.cwd()

    file_data: dict[str, Any] = {}
    resolved_cfg_file: Path | None = None
    if config_path is not None:
        explicit = Path(config_path)
        if not explicit.is_file():
            raise ValueError(f"config file not found: {explicit}")
        resolved_cfg_file = explicit.resolve()
        file_data = _read_json_file(resolved_cfg_file)
    else:
        discovered = find_config_file(base_dir)
        if discovered is not None:
            resolved_cfg_file = discovered
            file_data = _read_json_file(discovered)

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

    file_api_key = _as_str(file_data.get("api_key"), "api_key", "")
    file_base_url = _as_str(file_data.get("base_url"), "base_url", DEFAULT_BASE_URL)
    file_model = _as_str(file_data.get("model"), "model", DEFAULT_MODEL)
    file_lang = _as_str(file_data.get("lang"), "lang", DEFAULT_LANG)
    file_db_path = file_data.get("db_path")
    if file_db_path is not None and not isinstance(file_db_path, str):
        raise ValueError("config 'db_path' must be a string")

    env_key, env_key_source = _resolve_env("XAI_API_KEY", "GROK_API_KEY", "OPENAI_API_KEY")
    if env_key:
        api_key = env_key
        api_key_source = env_key_source
    elif file_api_key:
        api_key = file_api_key
        api_key_source = str(resolved_cfg_file) if resolved_cfg_file else "config"
    else:
        api_key = ""
        api_key_source = ""

    env_base_url, _ = _resolve_env("PATCHLENS_BASE_URL")
    env_model, _ = _resolve_env("PATCHLENS_MODEL")
    env_lang, _ = _resolve_env("PATCHLENS_LANG")
    env_db, _ = _resolve_env("PATCHLENS_DB")

    return Config(
        api_key=api_key,
        api_key_source=api_key_source,
        base_url=(env_base_url or file_base_url).rstrip("/"),
        model=env_model or file_model,
        lang=env_lang or file_lang,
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
        config_file=str(resolved_cfg_file) if resolved_cfg_file else None,
        ignore_file=str(ignore_file) if ignore_file else None,
    )


def default_config_template() -> dict[str, Any]:
    return {
        "base_url": DEFAULT_BASE_URL,
        "model": DEFAULT_MODEL,
        "lang": DEFAULT_LANG,
        "max_diff_chars": DEFAULT_MAX_DIFF_CHARS,
        "timeout": DEFAULT_TIMEOUT,
        "large_diff_threshold": DEFAULT_LARGE_DIFF_THRESHOLD,
        "large_file_threshold": DEFAULT_LARGE_FILE_THRESHOLD,
        "disabled_rules": [],
        "severity_overrides": {},
        "ignore_patterns": list(DEFAULT_IGNORE_PATTERNS),
        "custom_rules": [],
    }


def write_config_template(target: Path | str | None = None, *, force: bool = False) -> Path:
    dest = Path(target) if target is not None else Path.cwd() / CONFIG_FILENAME
    if dest.is_dir():
        dest = dest / CONFIG_FILENAME

    if dest.exists() and not force:
        raise FileExistsError(f"{dest} already exists (use --force to overwrite)")

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(default_config_template(), indent=2) + "\n", encoding="utf-8")
    return dest

"""Configuration loading and template generation for patchlens."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "https://api.x.ai/v1"
DEFAULT_MODEL = "grok-3-mini"
DEFAULT_LANG = "en"
DEFAULT_MAX_DIFF_CHARS = 60000
DEFAULT_TIMEOUT = 60
CONFIG_FILENAME = ".patchlens.json"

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
    "*.pdf",
)


@dataclass
class Config:
    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    lang: str = DEFAULT_LANG
    max_diff_chars: int = DEFAULT_MAX_DIFF_CHARS
    timeout: int = DEFAULT_TIMEOUT
    ignore_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_PATTERNS))
    db_path: str | None = None


def find_config_file(start: Path) -> Path | None:
    """Walk upward from start looking for .patchlens.json, stopping at the repo root."""
    current = start.resolve()
    if current.is_file():
        current = current.parent

    while True:
        candidate = current / CONFIG_FILENAME
        if candidate.is_file():
            return candidate
        if (current / ".git").exists():
            return None
        parent = current.parent
        if parent == current:
            return None
        current = parent


def _read_json_config(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Failed to read config file {path}: {exc}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in config file {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a JSON object at top level.")
    return data


def _coerce_int(value: Any, name: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"Config field '{name}' must be a positive integer.")
    return value


def _coerce_str(value: Any, name: str, default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"Config field '{name}' must be a string.")
    return value


def _first_env(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value is not None and value.strip():
            return value.strip()
    return None


def load_config(
    cwd: Path | str | None = None,
    config_path: Path | str | None = None,
) -> Config:
    """Load configuration from .patchlens.json and environment variables.

    Environment variables always take precedence over file values.
    """
    base_dir = Path(cwd) if cwd is not None else Path.cwd()

    file_data: dict[str, Any] = {}
    if config_path is not None:
        explicit = Path(config_path)
        if not explicit.is_file():
            raise ValueError(f"Config file not found: {explicit}")
        file_data = _read_json_config(explicit)
    else:
        discovered = find_config_file(base_dir)
        if discovered is not None:
            file_data = _read_json_config(discovered)

    raw_ignore = file_data.get("ignore_patterns")
    if raw_ignore is None:
        ignore_patterns = list(DEFAULT_IGNORE_PATTERNS)
    elif isinstance(raw_ignore, list) and all(isinstance(p, str) for p in raw_ignore):
        ignore_patterns = list(raw_ignore)
    else:
        raise ValueError("Config field 'ignore_patterns' must be a list of strings.")

    file_api_key = _coerce_str(file_data.get("api_key"), "api_key", "")
    file_base_url = _coerce_str(file_data.get("base_url"), "base_url", DEFAULT_BASE_URL)
    file_model = _coerce_str(file_data.get("model"), "model", DEFAULT_MODEL)
    file_lang = _coerce_str(file_data.get("lang"), "lang", DEFAULT_LANG)
    file_db_path = file_data.get("db_path")
    if file_db_path is not None and not isinstance(file_db_path, str):
        raise ValueError("Config field 'db_path' must be a string.")

    api_key = _first_env("XAI_API_KEY", "GROK_API_KEY", "OPENAI_API_KEY") or file_api_key
    base_url = (_first_env("PATCHLENS_BASE_URL") or file_base_url).rstrip("/")
    model = _first_env("PATCHLENS_MODEL") or file_model
    lang = _first_env("PATCHLENS_LANG") or file_lang
    db_path = _first_env("PATCHLENS_DB") or file_db_path

    max_diff_chars = _coerce_int(
        file_data.get("max_diff_chars"),
        "max_diff_chars",
        DEFAULT_MAX_DIFF_CHARS,
    )
    timeout = _coerce_int(file_data.get("timeout"), "timeout", DEFAULT_TIMEOUT)

    return Config(
        api_key=api_key,
        base_url=base_url,
        model=model,
        lang=lang,
        max_diff_chars=max_diff_chars,
        timeout=timeout,
        ignore_patterns=ignore_patterns,
        db_path=db_path,
    )


def default_config_template() -> dict[str, Any]:
    """Return a clean .patchlens.json template without secrets."""
    return {
        "base_url": DEFAULT_BASE_URL,
        "model": DEFAULT_MODEL,
        "lang": DEFAULT_LANG,
        "max_diff_chars": DEFAULT_MAX_DIFF_CHARS,
        "timeout": DEFAULT_TIMEOUT,
        "ignore_patterns": list(DEFAULT_IGNORE_PATTERNS),
    }


def write_config_template(target: Path | str | None = None, *, force: bool = False) -> Path:
    """Write a starter .patchlens.json file to target (directory or file path)."""
    dest = Path(target) if target is not None else Path.cwd() / CONFIG_FILENAME
    if dest.is_dir():
        dest = dest / CONFIG_FILENAME

    if dest.exists() and not force:
        raise FileExistsError(f"{dest} already exists (use --force to overwrite)")

    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(default_config_template(), indent=2) + "\n"
    dest.write_text(payload, encoding="utf-8")
    return dest

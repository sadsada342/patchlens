from __future__ import annotations

from dataclasses import dataclass
import json
from urllib.parse import urlparse
import urllib.error
import urllib.request


@dataclass(frozen=True)
class ProviderPreset:
    name: str
    base_url: str
    default_model: str
    env_vars: tuple[str, ...]
    requires_key: bool
    input_cost_per_m: float
    output_cost_per_m: float
    notes: str


PROVIDERS: dict[str, ProviderPreset] = {
    "xai": ProviderPreset(
        name="xai",
        base_url="https://api.x.ai/v1",
        default_model="grok-3-mini",
        env_vars=("XAI_API_KEY", "GROK_API_KEY"),
        requires_key=True,
        input_cost_per_m=0.30,
        output_cost_per_m=0.50,
        notes="xAI Grok API (default).",
    ),
    "openai": ProviderPreset(
        name="openai",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        env_vars=("OPENAI_API_KEY",),
        requires_key=True,
        input_cost_per_m=0.15,
        output_cost_per_m=0.60,
        notes="OpenAI API.",
    ),
    "ollama": ProviderPreset(
        name="ollama",
        base_url="http://127.0.0.1:11434/v1",
        default_model="qwen2.5-coder:7b",
        env_vars=("OLLAMA_API_KEY",),
        requires_key=False,
        input_cost_per_m=0.0,
        output_cost_per_m=0.0,
        notes="Local Ollama server (no key required, zero cloud egress).",
    ),
    "lmstudio": ProviderPreset(
        name="lmstudio",
        base_url="http://127.0.0.1:1234/v1",
        default_model="local-model",
        env_vars=("LMSTUDIO_API_KEY",),
        requires_key=False,
        input_cost_per_m=0.0,
        output_cost_per_m=0.0,
        notes="Local LM Studio OpenAI-compatible server.",
    ),
    "openrouter": ProviderPreset(
        name="openrouter",
        base_url="https://openrouter.ai/api/v1",
        default_model="x-ai/grok-3-mini",
        env_vars=("OPENROUTER_API_KEY",),
        requires_key=True,
        input_cost_per_m=0.30,
        output_cost_per_m=0.50,
        notes="OpenRouter multi-model gateway.",
    ),
    "deepseek": ProviderPreset(
        name="deepseek",
        base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        env_vars=("DEEPSEEK_API_KEY",),
        requires_key=True,
        input_cost_per_m=0.27,
        output_cost_per_m=1.10,
        notes="DeepSeek API.",
    ),
    "groq": ProviderPreset(
        name="groq",
        base_url="https://api.groq.com/openai/v1",
        default_model="llama-3.3-70b-versatile",
        env_vars=("GROQ_API_KEY",),
        requires_key=True,
        input_cost_per_m=0.59,
        output_cost_per_m=0.79,
        notes="GroqCloud OpenAI-compatible inference.",
    ),
}


def get_provider(name: str) -> ProviderPreset:
    key = name.strip().lower()
    if key not in PROVIDERS:
        valid = ", ".join(sorted(PROVIDERS))
        raise ValueError(f"unknown provider '{name}' (available: {valid})")
    return PROVIDERS[key]


def list_providers() -> list[ProviderPreset]:
    return list(PROVIDERS.values())


def is_local_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def estimate_cost_usd(
    provider_name: str,
    input_tokens: int,
    output_tokens: int = 800,
) -> float:
    preset = PROVIDERS.get(provider_name.strip().lower())
    if preset is None:
        return 0.0
    in_cost = (max(0, input_tokens) / 1_000_000.0) * preset.input_cost_per_m
    out_cost = (max(0, output_tokens) / 1_000_000.0) * preset.output_cost_per_m
    return round(in_cost + out_cost, 6)


def probe_ollama_models(base_url: str = "http://127.0.0.1:11434", timeout: float = 2.0) -> list[str]:
    """Query local Ollama /api/tags; returns an empty list if Ollama is not running."""
    parsed = urlparse(base_url)
    root = f"{parsed.scheme or 'http'}://{parsed.netloc or '127.0.0.1:11434'}"
    url = f"{root}/api/tags"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return []

    models = data.get("models")
    if not isinstance(models, list):
        return []
    names: list[str] = []
    for item in models:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            names.append(item["name"])
    return names

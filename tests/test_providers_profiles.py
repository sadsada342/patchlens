from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch
import urllib.error

from patchlens.profiles import BUILTIN_PROFILES, list_profiles, resolve_profile
from patchlens.providers import (
    PROVIDERS,
    estimate_cost_usd,
    get_provider,
    is_local_url,
    list_providers,
    probe_ollama_models,
)


class _FakeResp:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class TestProvidersAndProfiles(unittest.TestCase):
    def test_provider_presets_local_check_and_cost(self) -> None:
        self.assertIn("xai", PROVIDERS)
        self.assertIn("ollama", PROVIDERS)
        self.assertGreaterEqual(len(list_providers()), 7)

        ollama = get_provider("ollama")
        self.assertFalse(ollama.requires_key)
        self.assertTrue(is_local_url(ollama.base_url))
        self.assertFalse(is_local_url(get_provider("xai").base_url))
        self.assertEqual(estimate_cost_usd("ollama", 10000), 0.0)
        self.assertGreater(estimate_cost_usd("xai", 100000, 10000), 0.0)

        with self.assertRaises(ValueError):
            get_provider("unknown-vendor")

    def test_probe_ollama_models_handles_success_and_offline(self) -> None:
        with patch(
            "urllib.request.urlopen",
            return_value=_FakeResp({"models": [{"name": "qwen2.5-coder:7b"}, {"name": "llama3.1:8b"}]}),
        ):
            models = probe_ollama_models()
        self.assertEqual(models, ["qwen2.5-coder:7b", "llama3.1:8b"])

        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("connection refused")):
            self.assertEqual(probe_ollama_models(), [])

    def test_profiles_builtin_and_custom(self) -> None:
        self.assertGreaterEqual(len(list_profiles()), 5)
        sec = resolve_profile("security")
        self.assertTrue(sec.no_nits)
        self.assertEqual(sec.fail_on, "high")

        custom = resolve_profile(
            "team-strict",
            custom_profiles={
                "team-strict": {
                    "extends": "no-nits",
                    "min_confidence": 0.9,
                    "fail_on": "medium",
                }
            },
        )
        self.assertEqual(custom.min_confidence, 0.9)
        self.assertEqual(custom.fail_on, "medium")
        self.assertIn("todo-fixme", custom.disabled_rules)

        with self.assertRaises(ValueError):
            resolve_profile("does-not-exist")

        with self.assertRaises(ValueError):
            resolve_profile("broken", custom_profiles={"broken": {"disabled_rules": "todo-fixme"}})
        with self.assertRaises(ValueError):
            resolve_profile("broken2", custom_profiles={"broken2": {"extends": "nonexistent"}})

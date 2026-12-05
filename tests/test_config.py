from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from patchlens.config import DEFAULT_BASE_URL, DEFAULT_MODEL, load_config, write_config_template


@contextlib.contextmanager
def clean_env(extra: dict[str, str] | None = None):
    keys = (
        "XAI_API_KEY",
        "GROK_API_KEY",
        "OPENAI_API_KEY",
        "PATCHLENS_BASE_URL",
        "PATCHLENS_MODEL",
        "PATCHLENS_LANG",
        "PATCHLENS_DB",
        "PATCHLENS_PROVIDER",
        "PATCHLENS_PROFILE",
    )
    saved = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        if extra:
            os.environ.update(extra)
        yield
    finally:
        for k, val in saved.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val


class TestConfig(unittest.TestCase):
    def test_defaults_and_json_loading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with clean_env():
                cfg = load_config(cwd=root)
                self.assertEqual(cfg.base_url, DEFAULT_BASE_URL)
                self.assertEqual(cfg.model, DEFAULT_MODEL)
                self.assertEqual(cfg.lang, "en")
                self.assertEqual(cfg.api_key, "")

                (root / ".patchlens.json").write_text(
                    json.dumps(
                        {
                            "api_key": "file-key",
                            "base_url": "https://example.local/v1/",
                            "model": "custom-model",
                            "lang": "zh-TW",
                            "max_diff_chars": 1234,
                            "timeout": 15,
                            "ignore_patterns": ["*.tmp"],
                            "disabled_rules": ["todo-fixme"],
                            "severity_overrides": {"console-log": "medium"},
                            "custom_rules": [
                                {
                                    "id": "no-print",
                                    "pattern": r"\bprint\(",
                                    "severity": "low",
                                    "languages": ["python"],
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                cfg2 = load_config(cwd=root)
                self.assertEqual(cfg2.api_key, "file-key")
                self.assertEqual(cfg2.base_url, "https://example.local/v1")
                self.assertEqual(cfg2.model, "custom-model")
                self.assertEqual(cfg2.lang, "zh-TW")
                self.assertEqual(cfg2.max_diff_chars, 1234)
                self.assertEqual(cfg2.timeout, 15)
                self.assertEqual(cfg2.ignore_patterns, ["*.tmp"])
                self.assertEqual(cfg2.disabled_rules, ["todo-fixme"])
                self.assertEqual(cfg2.severity_overrides, {"console-log": "medium"})
                self.assertEqual(cfg2.custom_rules[0].id, "no-print")

    def test_patchlensignore_appends_patterns_and_respects_repo_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outer = Path(tmp)
            (outer / ".patchlensignore").write_text("should-not-load/*\n", encoding="utf-8")

            repo = outer / "repo"
            (repo / ".git").mkdir(parents=True)
            (repo / ".patchlensignore").write_text("# comment\n\ngenerated/*\n*.snap\n", encoding="utf-8")
            sub = repo / "src" / "pkg"
            sub.mkdir(parents=True)

            with clean_env():
                cfg = load_config(cwd=sub)
                self.assertIn("generated/*", cfg.ignore_patterns)
                self.assertIn("*.snap", cfg.ignore_patterns)
                self.assertNotIn("should-not-load/*", cfg.ignore_patterns)

    def test_env_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".patchlens.json").write_text(
                json.dumps(
                    {
                        "api_key": "from-file",
                        "base_url": "https://from-file/v1",
                        "model": "file-model",
                        "lang": "en",
                    }
                ),
                encoding="utf-8",
            )
            with clean_env(
                {
                    "OPENAI_API_KEY": "openai-key",
                    "GROK_API_KEY": "grok-key",
                    "XAI_API_KEY": "xai-key",
                    "PATCHLENS_BASE_URL": "https://env.example/v1/",
                    "PATCHLENS_MODEL": "env-model",
                    "PATCHLENS_LANG": "ja",
                }
            ):
                cfg = load_config(cwd=root)
                self.assertEqual(cfg.api_key, "xai-key")
                self.assertEqual(cfg.api_key_source, "XAI_API_KEY")
                self.assertEqual(cfg.base_url, "https://env.example/v1")
                self.assertEqual(cfg.model, "env-model")
                self.assertEqual(cfg.lang, "ja")

            with clean_env({"OPENAI_API_KEY": "openai-key", "GROK_API_KEY": "grok-key"}):
                self.assertEqual(load_config(cwd=root).api_key, "grok-key")

            with clean_env({"OPENAI_API_KEY": "openai-key"}):
                self.assertEqual(load_config(cwd=root).api_key, "openai-key")

    def test_invalid_custom_rules_and_overrides_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / ".patchlens.json"

            cfg_file.write_text(json.dumps({"severity_overrides": {"x": "critical"}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(cwd=root)

            cfg_file.write_text(
                json.dumps({"custom_rules": [{"id": "bad", "pattern": "[unclosed"}]}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_config(cwd=root)

    def test_write_config_template_respects_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            created = write_config_template(root)
            self.assertTrue(created.is_file())
            with self.assertRaises(FileExistsError):
                write_config_template(root, force=False)
            overwritten = write_config_template(root, force=True)
            data = json.loads(overwritten.read_text(encoding="utf-8"))
            self.assertEqual(data["base_url"], DEFAULT_BASE_URL)
            self.assertIn("custom_rules", data)
            self.assertNotIn("api_key", data)

    def test_provider_profile_and_redaction_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with clean_env({"PATCHLENS_PROVIDER": "ollama", "PATCHLENS_PROFILE": "no-nits"}):
                cfg = load_config(cwd=root)
                self.assertEqual(cfg.provider, "ollama")
                self.assertEqual(cfg.profile, "no-nits")
                self.assertEqual(cfg.base_url, "http://127.0.0.1:11434/v1")
                self.assertFalse(cfg.should_redact)

            (root / ".patchlens.json").write_text(
                json.dumps({"provider": "openai", "redact_patterns": [r"SECRET-\d+"], "min_confidence": 0.6}),
                encoding="utf-8",
            )
            with clean_env({"OPENAI_API_KEY": "sk-test-openai"}):
                cfg2 = load_config(cwd=root)
                self.assertEqual(cfg2.api_key, "sk-test-openai")
                self.assertTrue(cfg2.should_redact)
                self.assertEqual(cfg2.min_confidence, 0.6)

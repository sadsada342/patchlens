from __future__ import annotations

import unittest

from patchlens.redactor import redact_text


class TestRedactor(unittest.TestCase):
    def test_redacts_tokens_keys_jwts_db_urls_and_preserves_placeholders(self) -> None:
        sample = "\n".join(
            [
                "-----BEGIN RSA PRIVATE KEY-----",
                "MIIBOgIBAAJBALeFakeKeyMaterialLineOne",
                "-----END RSA PRIVATE KEY-----",
                'XAI_KEY = "xai-1234567890abcdefghijklmnop"',
                'PLACEHOLDER = "your_api_key_placeholder"',
                'JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sigValue1234567"',
                'DSN = "postgresql://admin:Sup3rSecretPass!@db.internal:5432/prod"',
                'DB_PASSWORD = "realPassword99"',
                'EMAIL = "dev@company.com"',
                'INTERNAL = "CORP-998877"',
            ]
        )

        res = redact_text(sample, custom_patterns=[r"CORP-\d+"], redact_emails=True)
        self.assertGreaterEqual(res.count, 7)
        self.assertNotIn("MIIBOgIBAAJBALeFakeKeyMaterialLineOne", res.text)
        self.assertNotIn("xai-1234567890abcdefghijklmnop", res.text)
        self.assertNotIn("Sup3rSecretPass!", res.text)
        self.assertNotIn("realPassword99", res.text)
        self.assertNotIn("dev@company.com", res.text)
        self.assertNotIn("CORP-998877", res.text)
        self.assertIn("your_api_key_placeholder", res.text)
        self.assertIn("postgresql://admin:[REDACTED:DB_PASS#", res.text)
        self.assertIn("[REDACTED:PRIVATE_KEY#", res.text)
        self.assertIn("[REDACTED:CUSTOM#", res.text)

    def test_emails_untouched_by_default(self) -> None:
        res = redact_text("Contact ops@example.org for access.")
        self.assertEqual(res.count, 0)
        self.assertIn("ops@example.org", res.text)

    def test_redacts_unquoted_env_angle_pass_truncated_pem_srv_and_bearer(self) -> None:
        sample = "\n".join(
            [
                "-----BEGIN OPENSSH PRIVATE KEY-----",
                "+b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAlwAAAAdzc2gtcn",
                "DB_PASSWORD=RealProdPass99!",
                'DB_PASS = "MyP@ss<word99!"',
                'GH_FINE = "github_pat_11ABCDEFG01234567890_secretTokenHere"',
                'MONGO = "mongodb+srv://admin:SrvSecret99@cluster0.example.net/prod"',
                'REDIS = "rediss://:RedisSecret99@cache.internal:6379/0"',
                'HDR = "Authorization: Bearer super_secret_bearer_token_123"',
                "DB_PASSWORD=${DB_PASS}",
            ]
        )
        res = redact_text(sample)
        self.assertNotIn("b3BlbnNzaC1rZXktdjE", res.text)
        self.assertNotIn("RealProdPass99!", res.text)
        self.assertNotIn("MyP@ss<word99!", res.text)
        self.assertNotIn("github_pat_11ABCDEFG", res.text)
        self.assertNotIn("SrvSecret99", res.text)
        self.assertNotIn("RedisSecret99", res.text)
        self.assertNotIn("super_secret_bearer_token_123", res.text)
        self.assertIn("${DB_PASS}", res.text)

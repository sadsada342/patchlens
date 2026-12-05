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

from __future__ import annotations

from pathlib import Path
import unittest

from patchlens.git_parser import parse_unified_diff
from patchlens.metrics import compute_metrics, is_test_file

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class TestMetrics(unittest.TestCase):
    def test_is_test_file_patterns(self) -> None:
        self.assertTrue(is_test_file("tests/test_auth.py"))
        self.assertTrue(is_test_file("pkg/handler_test.go"))
        self.assertTrue(is_test_file("web/button.spec.tsx"))
        self.assertFalse(is_test_file("src/auth.py"))

    def test_compute_metrics_from_fixture(self) -> None:
        raw = (FIXTURES / "sample_mixed.diff").read_text(encoding="utf-8")
        parsed = parse_unified_diff(raw)
        metrics = compute_metrics(parsed)

        self.assertEqual(metrics.files_changed, 3)
        self.assertEqual(metrics.source_files, 1)
        self.assertEqual(metrics.test_files, 1)
        self.assertEqual(metrics.doc_files, 1)
        self.assertEqual(metrics.branch_delta, 1)
        self.assertEqual(metrics.languages["python"], 10)
        self.assertEqual(metrics.hotspots[0].path, "src/auth.py")

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from patchlens.heuristics import Finding
from patchlens.llm_client import ReviewComment
from patchlens.storage import HistoryStore


class TestStorage(unittest.TestCase):
    def _save_sample(
        self,
        store: HistoryStore,
        *,
        branch: str = "main",
        risk: str = "LOW",
        rule_id: str | None = None,
    ) -> int:
        findings = []
        if rule_id:
            findings.append(
                Finding(
                    rule_id=rule_id,
                    severity="high" if risk == "HIGH" else "low",
                    file_path="app.py",
                    line=10,
                    message="sample",
                    suggestion="fix",
                )
            )
        return store.save_review(
            created_at="2026-01-01T00:00:00+00:00",
            repo_path="/repo",
            branch=branch,
            diff_target="staged",
            mode="offline",
            model="",
            risk_level=risk,
            files_changed=1,
            additions=5,
            deletions=2,
            summary="Summary",
            findings=findings,
            llm_comments=[
                ReviewComment(
                    severity="low",
                    file_path="app.py",
                    line=1,
                    issue="note",
                    suggestion="",
                )
            ],
        )

    def test_save_filter_delete_prune_and_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "nested" / "history.db"
            prev = os.environ.get("PATCHLENS_DB")
            os.environ["PATCHLENS_DB"] = str(db_file)
            try:
                store = HistoryStore()
                id1 = self._save_sample(store, branch="main", risk="LOW")
                id2 = self._save_sample(store, branch="feat/auth", risk="HIGH", rule_id="secret-key")
                id3 = self._save_sample(store, branch="feat/auth", risk="HIGH", rule_id="secret-key")

                all_rows = store.list_reviews(limit=10)
                self.assertEqual([r.id for r in all_rows], [id3, id2, id1])

                filtered = store.list_reviews(branch="feat/auth", risk_level="high")
                self.assertEqual([r.id for r in filtered], [id3, id2])

                stats = store.get_stats()
                self.assertEqual(stats.total_reviews, 3)
                self.assertEqual(stats.by_risk["HIGH"], 2)
                self.assertEqual(stats.top_rules[0], ("secret-key", 2))

                self.assertTrue(store.delete_review(id1))
                self.assertFalse(store.delete_review(9999))
                self.assertIsNone(store.get_review(id1))

                removed = store.prune_reviews(keep_latest=1)
                self.assertEqual(removed, 1)
                remaining = store.list_reviews()
                self.assertEqual([r.id for r in remaining], [id3])

                nid = store.add_note(
                    repo_path="/repo",
                    diff_target="staged",
                    file_path="app.py",
                    line=12,
                    body="Check null branch",
                )
                notes = store.list_notes(repo_path="/repo", diff_target="staged")
                self.assertEqual(len(notes), 1)
                self.assertEqual(notes[0]["body"], "Check null branch")
                self.assertTrue(store.delete_note(nid))

                store.set_file_reviewed(repo_path="/repo", diff_target="staged", file_path="app.py", reviewed=True)
                self.assertEqual(store.get_reviewed_files(repo_path="/repo", diff_target="staged"), {"app.py"})
            finally:
                if prev is None:
                    os.environ.pop("PATCHLENS_DB", None)
                else:
                    os.environ["PATCHLENS_DB"] = prev

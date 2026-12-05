from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest

from patchlens.hooks import (
    hook_status,
    install_hook,
    install_pre_commit_hook,
    pre_commit_hook_status,
    uninstall_hook,
    uninstall_pre_commit_hook,
)


class TestHooks(unittest.TestCase):
    def _init_repo(self, root: Path) -> None:
        subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)

    def test_install_status_and_uninstall_fresh_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)

            st0 = pre_commit_hook_status(repo)
            self.assertFalse(st0.exists)
            self.assertFalse(st0.installed)

            hook_path = install_pre_commit_hook(repo, fail_on="medium")
            self.assertTrue(hook_path.is_file())
            st1 = pre_commit_hook_status(repo)
            self.assertTrue(st1.installed)
            self.assertEqual(st1.fail_on, "medium")

            with self.assertRaises(FileExistsError):
                install_pre_commit_hook(repo, fail_on="high", force=False)

            install_pre_commit_hook(repo, fail_on="high", force=True)
            self.assertEqual(pre_commit_hook_status(repo).fail_on, "high")

            self.assertTrue(uninstall_pre_commit_hook(repo))
            self.assertFalse(hook_path.exists())
            self.assertFalse(uninstall_pre_commit_hook(repo))

    def test_preserves_existing_custom_hook_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            hook_path = repo / ".git" / "hooks" / "pre-commit"
            hook_path.parent.mkdir(parents=True, exist_ok=True)
            hook_path.write_text("#!/bin/sh\necho custom-check\n", encoding="utf-8")

            install_pre_commit_hook(repo, fail_on="high")
            content = hook_path.read_text(encoding="utf-8")
            self.assertIn("echo custom-check", content)
            self.assertIn("patchlens review --staged", content)

            self.assertTrue(uninstall_pre_commit_hook(repo))
            self.assertTrue(hook_path.is_file())
            after = hook_path.read_text(encoding="utf-8")
            self.assertIn("echo custom-check", after)
            self.assertNotIn("patchlens", after)

    def test_pre_push_hook_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_repo(repo)
            path = install_hook(repo, hook_type="pre-push", fail_on="medium")
            self.assertTrue(path.is_file())
            st = hook_status(repo, hook_type="pre-push")
            self.assertTrue(st.installed)
            self.assertEqual(st.fail_on, "medium")
            self.assertIn("--range", path.read_text(encoding="utf-8"))
            self.assertTrue(uninstall_hook(repo, hook_type="pre-push"))
            self.assertFalse(path.exists())

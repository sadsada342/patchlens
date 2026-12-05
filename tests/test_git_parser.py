from __future__ import annotations

import unittest

from patchlens.git_parser import (
    detect_language,
    format_diff_for_prompt,
    parse_unified_diff,
    should_ignore,
)


class TestGitParser(unittest.TestCase):
    def test_parse_unified_diff_linenos_ignore_and_binary(self) -> None:
        raw = "\n".join(
            [
                "diff --git a/app.py b/app.py",
                "index 1111111..2222222 100644",
                "--- a/app.py",
                "+++ b/app.py",
                "@@ -10,3 +10,4 @@ def run():",
                " def run():",
                "-    old_call()",
                "+    new_call()",
                "+    extra_call()",
                "     return True",
                "\\ No newline at end of file",
                "diff --git a/poetry.lock b/poetry.lock",
                "index 1111111..3333333 100644",
                "--- a/poetry.lock",
                "+++ b/poetry.lock",
                "@@ -1 +1 @@",
                "-a",
                "+b",
                "diff --git a/dist/bundle.min.js b/dist/bundle.min.js",
                "new file mode 100644",
                "--- /dev/null",
                "+++ b/dist/bundle.min.js",
                "@@ -0,0 +1 @@",
                "+console.log(1);",
                "diff --git a/logo.png b/logo.png",
                "new file mode 100644",
                "Binary files /dev/null and b/logo.png differ",
            ]
        )

        parsed = parse_unified_diff(raw, ignore_patterns=["*.lock", "dist/*", "*.min.js"])
        self.assertEqual(parsed.ignored_files, ["poetry.lock", "dist/bundle.min.js"])
        self.assertEqual(parsed.file_count, 2)

        py_file = parsed.files[0]
        self.assertEqual(py_file.path, "app.py")
        self.assertEqual(py_file.language, "python")
        self.assertEqual(py_file.additions, 2)
        self.assertEqual(py_file.deletions, 1)

        lines = py_file.hunks[0].lines
        self.assertEqual(
            [(ln.kind, ln.old_lineno, ln.new_lineno) for ln in lines],
            [
                ("context", 10, 10),
                ("del", 11, None),
                ("add", None, 11),
                ("add", None, 12),
                ("context", 12, 13),
            ],
        )

        bin_file = parsed.files[1]
        self.assertTrue(bin_file.is_binary)
        self.assertEqual(bin_file.status, "added")

    def test_octal_quoted_non_ascii_and_renamed_paths(self) -> None:
        raw = "\n".join(
            [
                'diff --git "a/docs/\\346\\270\\254\\350\\251\\246.txt" "b/docs/\\346\\270\\254\\350\\251\\246.txt"',
                "new file mode 100644",
                "--- /dev/null",
                '+++ "b/docs/\\346\\270\\254\\350\\251\\246.txt"',
                "@@ -0,0 +1 @@",
                "+hello",
                "diff --git a/old_name.py b/new_name.py",
                "similarity index 90%",
                "rename from old_name.py",
                "rename to new_name.py",
            ]
        )
        parsed = parse_unified_diff(raw)
        self.assertEqual(parsed.files[0].path, "docs/測試.txt")
        self.assertEqual(parsed.files[1].status, "renamed")
        self.assertEqual(parsed.files[1].old_path, "old_name.py")
        self.assertEqual(parsed.files[1].new_path, "new_name.py")

    def test_truncation_language_and_ignore(self) -> None:
        self.assertEqual(detect_language("src/main.ts"), "typescript")
        self.assertEqual(detect_language("Dockerfile.prod"), "dockerfile")
        self.assertTrue(should_ignore("web/dist/app.js", ["dist/*"]))
        self.assertTrue(should_ignore("assets/app.min.js", ["*.min.js"]))
        self.assertFalse(should_ignore("src/app.py", ["*.lock", "dist/*"]))

        raw = "\n".join(
            [
                "diff --git a/a.py b/a.py",
                "--- a/a.py",
                "+++ b/a.py",
                "@@ -1 +1 @@",
                "-x = 1",
                "+x = 2",
                "diff --git a/b.py b/b.py",
                "--- a/b.py",
                "+++ b/b.py",
                "@@ -1 +1 @@",
                "-y = 1",
                "+y = 2",
            ]
        )
        parsed = parse_unified_diff(raw, max_chars=90)
        self.assertTrue(parsed.truncated)

        full = parse_unified_diff(raw)
        prompt_text, prompt_trunc = format_diff_for_prompt(full, max_chars=60)
        self.assertTrue(prompt_trunc)
        self.assertIn("[truncated]", prompt_text)

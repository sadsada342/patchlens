from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest

from patchlens.ast_signals import analyze_structural_signals
from patchlens.context_builder import build_enriched_prompt_diff, discover_project_guides
from patchlens.git_parser import get_git_diff, parse_unified_diff
from patchlens.heuristics import analyze_diff


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout


class TestAstSignalsAndContext(unittest.TestCase):
    def test_ast_signature_symbol_test_dependency_and_sql_signals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.name", "Test")
            _git(repo, "config", "user.email", "test@example.com")

            (repo / "api.py").write_text(
                "def fetch(user_id):\n    return user_id\n\ndef legacy():\n    return 1\n",
                encoding="utf-8",
            )
            (repo / "tests").mkdir()
            (repo / "tests" / "test_api.py").write_text(
                "def test_fetch():\n    assert True\n",
                encoding="utf-8",
            )
            (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
            (repo / "AGENTS.md").write_text("Always validate user IDs before querying.\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "chore: base")

            (repo / "api.py").write_text(
                "def fetch(user_id, strict=True):\n    return user_id if strict else None\n",
                encoding="utf-8",
            )
            (repo / "tests" / "test_api.py").write_text("# removed test\n", encoding="utf-8")
            (repo / "pyproject.toml").write_text(
                '[project]\nname = "demo"\ndependencies = ["httpx>=0.27"]\n',
                encoding="utf-8",
            )
            (repo / "migrations").mkdir()
            (repo / "migrations" / "002_drop.sql").write_text("DROP TABLE old_sessions;\n", encoding="utf-8")
            _git(repo, "add", "migrations/002_drop.sql")

            # Use working-tree + staged separately; check AST signals on api.py & tests/test_api.py & pyproject.toml
            raw = get_git_diff(repo, staged=False)
            parsed = parse_unified_diff(raw)
            signals = analyze_structural_signals(parsed, repo_root=repo, staged=False)
            kinds = {s.kind for s in signals}
            self.assertIn("signature-changed", kinds)
            self.assertIn("symbol-removed", kinds)
            self.assertIn("test-removed", kinds)
            self.assertIn("dependency-changed", kinds)

            staged_parsed = parse_unified_diff(get_git_diff(repo, staged=True))
            staged_signals = analyze_structural_signals(staged_parsed, repo_root=repo, staged=True)
            self.assertEqual([s.kind for s in staged_signals], ["destructive-sql"])

            guides, loaded = discover_project_guides(repo)
            self.assertEqual(loaded, ["AGENTS.md"])
            self.assertIn("Always validate user IDs", guides)

            heur = analyze_diff(parsed)
            enriched, _, _ = build_enriched_prompt_diff(
                parsed,
                heur.findings,
                repo_root=repo,
                context_lines=4,
                signals=signals,
            )
            self.assertIn("=== Structural Signals ===", enriched)
            self.assertIn("Enclosing definitions:", enriched)

    def test_guides_block_traversal_and_range_and_deleted_py_signals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            secret_outside = root / "outside.txt"
            secret_outside.write_text("TOP_SECRET_FILE", encoding="utf-8")

            repo = root / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.name", "Test")
            _git(repo, "config", "user.email", "test@example.com")
            (repo / "mod.py").write_text(
                "def greet(name='world'):\n    return name\n",
                encoding="utf-8",
            )
            (repo / "obsolete.py").write_text(
                "def old_api():\n    return 1\n\ndef test_old_api():\n    assert True\n",
                encoding="utf-8",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "chore: base")

            # Change async/default, delete obsolete.py, add SQL comment + TRUNCATE without TABLE in feat branch
            (repo / "mod.py").write_text(
                "async def greet(name):\n    return name\n",
                encoding="utf-8",
            )
            (repo / "obsolete.py").unlink()
            (repo / "migrations").mkdir()
            (repo / "migrations" / "003.sql").write_text(
                "-- DROP TABLE only_in_comment;\nTRUNCATE users;\n",
                encoding="utf-8",
            )
            _git(repo, "checkout", "-b", "feat/changes")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "feat: break greet and truncate")

            guides, loaded = discover_project_guides(
                repo,
                extra_files=[str(secret_outside), "../outside.txt"],
            )
            self.assertEqual(loaded, [])
            self.assertNotIn("TOP_SECRET_FILE", guides)

            parsed_range = parse_unified_diff(get_git_diff(repo, rev_range="main..HEAD"))
            sigs = analyze_structural_signals(parsed_range, repo_root=repo, rev_range="main..HEAD")
            kinds = [s.kind for s in sigs]
            self.assertIn("signature-changed", kinds)
            self.assertIn("symbol-removed", kinds)
            self.assertIn("test-removed", kinds)
            self.assertEqual(kinds.count("destructive-sql"), 1)

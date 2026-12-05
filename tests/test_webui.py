from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import urllib.request

from patchlens.config import load_config
from patchlens.webui import create_ui_server


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


class TestWebUI(unittest.TestCase):
    def test_webui_endpoints_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.name", "Test")
            _git(repo, "config", "user.email", "test@example.com")
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "chore: init")

            (repo / "app.py").write_text("def run(expr):\n    return eval(expr)\n", encoding="utf-8")

            prev_db = os.environ.get("PATCHLENS_DB")
            os.environ["PATCHLENS_DB"] = str(root / "ui.db")
            try:
                cfg = load_config(cwd=repo)
                server = create_ui_server(repo, cfg, host="127.0.0.1", port=0)
                port = server.server_address[1]
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base = f"http://127.0.0.1:{port}"

                try:
                    with urllib.request.urlopen(f"{base}/") as resp:
                        html_body = resp.read().decode("utf-8")
                    self.assertIn("patchlens", html_body)

                    with urllib.request.urlopen(f"{base}/api/review") as resp:
                        review_json = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(review_json["risk_level"], "HIGH")
                    self.assertEqual(review_json["files"][0]["path"], "app.py")

                    req_note = urllib.request.Request(
                        f"{base}/api/notes",
                        data=json.dumps({"file_path": "app.py", "line": 2, "body": "Replace eval"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_note) as resp:
                        created = json.loads(resp.read().decode("utf-8"))
                    note_id = created["id"]

                    req_status = urllib.request.Request(
                        f"{base}/api/file-status",
                        data=json.dumps({"file_path": "app.py", "reviewed": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_status) as resp:
                        self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

                    with urllib.request.urlopen(f"{base}/api/review") as resp:
                        refreshed = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(refreshed["reviewed_files"], ["app.py"])
                    self.assertEqual(len(refreshed["notes"]), 1)

                    req_del = urllib.request.Request(f"{base}/api/notes/{note_id}", method="DELETE")
                    with urllib.request.urlopen(req_del) as resp:
                        self.assertTrue(json.loads(resp.read().decode("utf-8"))["deleted"])

                    with urllib.request.urlopen(f"{base}/api/export?format=sarif") as resp:
                        sarif = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(sarif["version"], "2.1.0")
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)
            finally:
                if prev_db is None:
                    os.environ.pop("PATCHLENS_DB", None)
                else:
                    os.environ["PATCHLENS_DB"] = prev_db

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from patchlens.config import load_config
from patchlens.storage import HistoryStore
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
    def test_webui_endpoints_roundtrip_and_security_controls(self) -> None:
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
            db_path = root / "ui.db"
            os.environ["PATCHLENS_DB"] = str(db_path)
            try:
                # Seed a note belonging to a different repository to test IDOR isolation
                other_note_id = HistoryStore(db_path).add_note(
                    repo_path="/other/repo",
                    diff_target="staged",
                    file_path="secret.py",
                    line=1,
                    body="Belongs to another repo",
                )

                cfg = load_config(cwd=repo)
                with self.assertRaises(ValueError):
                    create_ui_server(repo, cfg, host="0.0.0.0", port=0)

                server = create_ui_server(repo, cfg, host="127.0.0.1", port=0)
                port = server.server_address[1]
                token = server.session_token  # type: ignore[attr-defined]
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base = f"http://127.0.0.1:{port}"
                auth_hdr = {"X-Patchlens-Token": token}

                try:
                    with urllib.request.urlopen(f"{base}/") as resp:
                        html_body = resp.read().decode("utf-8")
                        csp = resp.headers.get("Content-Security-Policy", "")
                    self.assertIn("patchlens", html_body)
                    self.assertIn(token, html_body)
                    self.assertIn("Diff-wide findings", html_body)
                    self.assertIn("default-src 'none'", csp)

                    # DNS Rebinding: bad Host header rejected with 403
                    bad_host_req = urllib.request.Request(
                        f"{base}/api/review",
                        headers={"Host": "rebind.evil.example", **auth_hdr},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_host:
                        urllib.request.urlopen(bad_host_req)
                    self.assertEqual(ctx_host.exception.code, 403)

                    # Missing session token rejected with 403
                    with self.assertRaises(urllib.error.HTTPError) as ctx_tok:
                        urllib.request.urlopen(f"{base}/api/review")
                    self.assertEqual(ctx_tok.exception.code, 403)

                    # Cross-site POST with evil Origin rejected with 403
                    bad_origin_req = urllib.request.Request(
                        f"{base}/api/notes",
                        data=json.dumps({"file_path": "app.py", "body": "csrf"}).encode("utf-8"),
                        headers={"Content-Type": "application/json", "Origin": "https://evil.example", **auth_hdr},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_orig:
                        urllib.request.urlopen(bad_origin_req)
                    self.assertEqual(ctx_orig.exception.code, 403)

                    # Wrong Content-Type rejected with 415
                    bad_ctype_req = urllib.request.Request(
                        f"{base}/api/notes",
                        data=b'{"file_path":"app.py","body":"x"}',
                        headers={"Content-Type": "text/plain", **auth_hdr},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_ctype:
                        urllib.request.urlopen(bad_ctype_req)
                    self.assertEqual(ctx_ctype.exception.code, 415)

                    # Oversized Content-Length rejected with 413
                    big_req = urllib.request.Request(
                        f"{base}/api/notes",
                        data=b"{}",
                        headers={
                            "Content-Type": "application/json",
                            "Content-Length": str(2_000_000),
                            **auth_hdr,
                        },
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_big:
                        urllib.request.urlopen(big_req)
                    self.assertEqual(ctx_big.exception.code, 413)

                    # Valid authenticated requests succeed
                    with urllib.request.urlopen(urllib.request.Request(f"{base}/api/review", headers=auth_hdr)) as resp:
                        review_json = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(review_json["risk_level"], "HIGH")
                    self.assertEqual(review_json["files"][0]["path"], "app.py")

                    req_note = urllib.request.Request(
                        f"{base}/api/notes",
                        data=json.dumps({"file_path": "app.py", "line": 2, "body": "Replace eval"}).encode("utf-8"),
                        headers={"Content-Type": "application/json", **auth_hdr},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_note) as resp:
                        created = json.loads(resp.read().decode("utf-8"))
                    note_id = created["id"]

                    req_status = urllib.request.Request(
                        f"{base}/api/file-status",
                        data=json.dumps({"file_path": "app.py", "reviewed": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json", **auth_hdr},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_status) as resp:
                        self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

                    with urllib.request.urlopen(urllib.request.Request(f"{base}/api/review", headers=auth_hdr)) as resp:
                        refreshed = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(refreshed["reviewed_files"], ["app.py"])
                    self.assertEqual(len(refreshed["notes"]), 1)

                    # Cross-repo note deletion returns 404 and leaves other repo note intact
                    del_other = urllib.request.Request(
                        f"{base}/api/notes/{other_note_id}",
                        headers=auth_hdr,
                        method="DELETE",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_idor:
                        urllib.request.urlopen(del_other)
                    self.assertEqual(ctx_idor.exception.code, 404)
                    self.assertEqual(len(HistoryStore(db_path).list_notes(repo_path="/other/repo")), 1)

                    req_del = urllib.request.Request(
                        f"{base}/api/notes/{note_id}",
                        headers=auth_hdr,
                        method="DELETE",
                    )
                    with urllib.request.urlopen(req_del) as resp:
                        self.assertTrue(json.loads(resp.read().decode("utf-8"))["deleted"])

                    with urllib.request.urlopen(f"{base}/api/export?format=sarif&token={token}") as resp:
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

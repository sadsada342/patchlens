from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Sequence

from patchlens.heuristics import Finding
from patchlens.llm_client import ReviewComment
from patchlens.redactor import redact_snippet

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    repo_path TEXT NOT NULL,
    branch TEXT NOT NULL,
    diff_target TEXT NOT NULL,
    mode TEXT NOT NULL,
    model TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    files_changed INTEGER NOT NULL,
    additions INTEGER NOT NULL,
    deletions INTEGER NOT NULL,
    summary TEXT NOT NULL,
    findings_json TEXT NOT NULL,
    llm_comments_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    repo_path TEXT NOT NULL,
    diff_target TEXT NOT NULL,
    file_path TEXT NOT NULL,
    line INTEGER,
    author TEXT NOT NULL,
    body TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_reviews (
    repo_path TEXT NOT NULL,
    diff_target TEXT NOT NULL,
    file_path TEXT NOT NULL,
    reviewed INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (repo_path, diff_target, file_path)
);
"""


@dataclass
class HistoryRecord:
    id: int
    created_at: str
    repo_path: str
    branch: str
    diff_target: str
    mode: str
    model: str
    risk_level: str
    files_changed: int
    additions: int
    deletions: int
    summary: str
    findings: list[dict[str, Any]]
    llm_comments: list[dict[str, Any]]


@dataclass
class HistoryStats:
    total_reviews: int
    by_risk: dict[str, int]
    total_additions: int
    total_deletions: int
    top_rules: list[tuple[str, int]]


def resolve_db_path(explicit: str | Path | None = None) -> Path:
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser()
    env_path = os.environ.get("PATCHLENS_DB")
    if env_path and env_path.strip():
        return Path(env_path.strip()).expanduser()
    return Path.home() / ".patchlens" / "history.db"


class HistoryStore:
    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = resolve_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            with conn:
                conn.executescript(_SCHEMA_SQL)
        if os.name != "nt":
            try:
                self.db_path.parent.chmod(0o700)
                self.db_path.chmod(0o600)
            except OSError:
                pass

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def save_review(
        self,
        *,
        created_at: str,
        repo_path: str,
        branch: str,
        diff_target: str,
        mode: str,
        model: str,
        risk_level: str,
        files_changed: int,
        additions: int,
        deletions: int,
        summary: str,
        findings: Sequence[Finding],
        llm_comments: Sequence[ReviewComment],
    ) -> int:
        sanitized_findings = []
        for f in findings:
            item = asdict(f)
            if item.get("snippet"):
                item["snippet"] = redact_snippet(str(item["snippet"]))
            sanitized_findings.append(item)
        findings_payload = json.dumps(sanitized_findings, ensure_ascii=False)
        comments_payload = json.dumps([asdict(c) for c in llm_comments], ensure_ascii=False)

        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    INSERT INTO reviews (
                        created_at, repo_path, branch, diff_target, mode, model,
                        risk_level, files_changed, additions, deletions,
                        summary, findings_json, llm_comments_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        created_at,
                        repo_path,
                        branch,
                        diff_target,
                        mode,
                        model,
                        risk_level,
                        files_changed,
                        additions,
                        deletions,
                        summary,
                        findings_payload,
                        comments_payload,
                    ),
                )
                return int(cursor.lastrowid)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> HistoryRecord:
        return HistoryRecord(
            id=int(row["id"]),
            created_at=str(row["created_at"]),
            repo_path=str(row["repo_path"]),
            branch=str(row["branch"]),
            diff_target=str(row["diff_target"]),
            mode=str(row["mode"]),
            model=str(row["model"]),
            risk_level=str(row["risk_level"]),
            files_changed=int(row["files_changed"]),
            additions=int(row["additions"]),
            deletions=int(row["deletions"]),
            summary=str(row["summary"]),
            findings=json.loads(row["findings_json"] or "[]"),
            llm_comments=json.loads(row["llm_comments_json"] or "[]"),
        )

    def list_reviews(
        self,
        limit: int = 20,
        *,
        branch: str | None = None,
        risk_level: str | None = None,
        repo_path: str | None = None,
    ) -> list[HistoryRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if branch:
            clauses.append("branch = ?")
            params.append(branch)
        if risk_level:
            clauses.append("risk_level = ?")
            params.append(risk_level.upper())
        if repo_path:
            clauses.append("repo_path = ?")
            params.append(repo_path)

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        safe_limit = max(1, limit)
        params.append(safe_limit)

        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM reviews{where_sql} ORDER BY id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def get_review(self, review_id: int) -> HistoryRecord | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM reviews WHERE id = ?",
                (review_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def delete_review(self, review_id: int) -> bool:
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute("DELETE FROM reviews WHERE id = ?", (review_id,))
                return cursor.rowcount > 0

    def prune_reviews(self, keep_latest: int) -> int:
        keep = max(0, keep_latest)
        with closing(self._connect()) as conn:
            with conn:
                if keep == 0:
                    cursor = conn.execute("DELETE FROM reviews")
                    return int(cursor.rowcount)
                cursor = conn.execute(
                    """
                    DELETE FROM reviews
                    WHERE id NOT IN (
                        SELECT id FROM reviews ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (keep,),
                )
                return int(cursor.rowcount)

    def get_stats(self) -> HistoryStats:
        by_risk = {"HIGH": 0, "MEDIUM": 0, "LOW": 0}
        rule_counts: dict[str, int] = {}

        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT risk_level, additions, deletions, findings_json FROM reviews"
            ).fetchall()

        total_add = 0
        total_del = 0
        for row in rows:
            risk = str(row["risk_level"]).upper()
            by_risk[risk] = by_risk.get(risk, 0) + 1
            total_add += int(row["additions"])
            total_del += int(row["deletions"])
            for finding in json.loads(row["findings_json"] or "[]"):
                rid = str(finding.get("rule_id") or "")
                if rid:
                    rule_counts[rid] = rule_counts.get(rid, 0) + 1

        top_rules = sorted(rule_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        return HistoryStats(
            total_reviews=len(rows),
            by_risk=by_risk,
            total_additions=total_add,
            total_deletions=total_del,
            top_rules=top_rules,
        )

    def add_note(
        self,
        *,
        repo_path: str,
        diff_target: str,
        file_path: str,
        line: int | None,
        body: str,
        author: str = "you",
    ) -> int:
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    INSERT INTO review_notes (created_at, repo_path, diff_target, file_path, line, author, body)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (created_at, repo_path, diff_target, file_path, line, author, body),
                )
                return int(cursor.lastrowid)

    def list_notes(self, *, repo_path: str, diff_target: str | None = None) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            if diff_target:
                rows = conn.execute(
                    "SELECT * FROM review_notes WHERE repo_path = ? AND diff_target = ? ORDER BY id ASC",
                    (repo_path, diff_target),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM review_notes WHERE repo_path = ? ORDER BY id ASC",
                    (repo_path,),
                ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "created_at": str(r["created_at"]),
                "repo_path": str(r["repo_path"]),
                "diff_target": str(r["diff_target"]),
                "file_path": str(r["file_path"]),
                "line": int(r["line"]) if r["line"] is not None else None,
                "author": str(r["author"]),
                "body": str(r["body"]),
            }
            for r in rows
        ]

    def delete_note(
        self,
        note_id: int,
        *,
        repo_path: str | None = None,
        diff_target: str | None = None,
    ) -> bool:
        clauses = ["id = ?"]
        params: list[Any] = [note_id]
        if repo_path is not None:
            clauses.append("repo_path = ?")
            params.append(repo_path)
        if diff_target is not None:
            clauses.append("diff_target = ?")
            params.append(diff_target)
        sql = "DELETE FROM review_notes WHERE " + " AND ".join(clauses)
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(sql, tuple(params))
                return cursor.rowcount > 0

    def set_file_reviewed(
        self,
        *,
        repo_path: str,
        diff_target: str,
        file_path: str,
        reviewed: bool,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO file_reviews (repo_path, diff_target, file_path, reviewed, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(repo_path, diff_target, file_path)
                    DO UPDATE SET reviewed = excluded.reviewed, updated_at = excluded.updated_at
                    """,
                    (repo_path, diff_target, file_path, 1 if reviewed else 0, now),
                )

    def get_reviewed_files(self, *, repo_path: str, diff_target: str) -> set[str]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT file_path FROM file_reviews WHERE repo_path = ? AND diff_target = ? AND reviewed = 1",
                (repo_path, diff_target),
            ).fetchall()
        return {str(r["file_path"]) for r in rows}

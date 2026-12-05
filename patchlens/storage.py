"""SQLite storage for review history."""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Sequence

from patchlens.heuristics import Finding
from patchlens.llm_client import ReviewComment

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


def resolve_db_path(explicit: str | Path | None = None) -> Path:
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser()
    env_path = os.environ.get("PATCHLENS_DB")
    if env_path and env_path.strip():
        return Path(env_path.strip()).expanduser()
    return Path.home() / ".patchlens" / "history.db"


class HistoryStore:
    """Persist and query patchlens review records in SQLite."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = resolve_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            with conn:
                conn.executescript(_SCHEMA_SQL)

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
        findings_payload = json.dumps([asdict(f) for f in findings], ensure_ascii=False)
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

    def list_reviews(self, limit: int = 20) -> list[HistoryRecord]:
        safe_limit = max(1, limit)
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM reviews ORDER BY id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def get_review(self, review_id: int) -> HistoryRecord | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM reviews WHERE id = ?",
                (review_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Sequence

from patchlens.config import resolve_repo_path
from patchlens.heuristics import Finding
from patchlens.redactor import redact_snippet

BASELINE_FILENAME = ".patchlens-baseline.json"


def resolve_baseline_path(
    repo_root: Path,
    explicit: str | Path | None = None,
    *,
    allow_external: bool = False,
) -> Path:
    if explicit is not None and str(explicit).strip():
        if allow_external:
            p = Path(explicit)
            return p if p.is_absolute() else (repo_root / p)
        return resolve_repo_path(repo_root, explicit)
    return repo_root / BASELINE_FILENAME


def finding_fingerprint(finding: Finding) -> str:
    """Stable hash ignoring line number so shifted lines stay baselined."""
    norm_snippet = " ".join((finding.snippet or finding.message).split())
    raw = f"{finding.rule_id}|{finding.file_path.replace(chr(92), '/')}|{norm_snippet}"
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def load_baseline(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid baseline file {path}: {exc}") from exc
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return {}
    return {str(k): dict(v) for k, v in entries.items() if isinstance(v, dict)}


def save_baseline(path: Path, findings: Sequence[Finding], *, merge: bool = False) -> Path:
    entries: dict[str, dict[str, str]] = load_baseline(path) if merge and path.is_file() else {}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for finding in findings:
        fp = finding_fingerprint(finding)
        entries[fp] = {
            "rule_id": finding.rule_id,
            "file_path": finding.file_path,
            "snippet": redact_snippet(finding.snippet)[:120],
            "added_at": entries.get(fp, {}).get("added_at", now),
        }

    payload = {
        "version": 1,
        "updated_at": now,
        "entries": entries,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def filter_baselined(
    findings: Sequence[Finding],
    baseline: dict[str, dict[str, str]],
) -> tuple[list[Finding], int]:
    if not baseline:
        return list(findings), 0
    kept: list[Finding] = []
    skipped = 0
    for finding in findings:
        if finding_fingerprint(finding) in baseline:
            skipped += 1
        else:
            kept.append(finding)
    return kept, skipped


def prune_baseline(path: Path, current_findings: Sequence[Finding]) -> int:
    """Remove baseline entries that no longer match any active finding."""
    entries = load_baseline(path)
    if not entries:
        return 0
    active_fps = {finding_fingerprint(f) for f in current_findings}
    stale = [fp for fp in entries if fp not in active_fps]
    if not stale:
        return 0
    for fp in stale:
        entries.pop(fp, None)

    payload = {
        "version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "entries": entries,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return len(stale)

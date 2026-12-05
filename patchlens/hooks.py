from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat

from patchlens.git_parser import get_git_dir

_START_MARKER = "# >>> patchlens pre-commit >>>"
_END_MARKER = "# <<< patchlens pre-commit <<<"
_FAIL_ON_RE = re.compile(r"--fail-on\s+(medium|high)")


@dataclass
class HookStatus:
    hook_path: Path
    exists: bool
    installed: bool
    fail_on: str | None = None


def _hook_path(cwd: Path | str | None = None) -> Path:
    return get_git_dir(cwd) / "hooks" / "pre-commit"


def _render_block(fail_on: str) -> str:
    return "\n".join(
        [
            _START_MARKER,
            f"python -m patchlens review --staged --offline --fail-on {fail_on} --no-save",
            _END_MARKER,
        ]
    )


def _extract_block(text: str) -> tuple[int, int] | None:
    start = text.find(_START_MARKER)
    if start == -1:
        return None
    end = text.find(_END_MARKER, start)
    if end == -1:
        return None
    return start, end + len(_END_MARKER)


def _make_executable(path: Path) -> None:
    if os.name == "nt":
        return
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def pre_commit_hook_status(cwd: Path | str | None = None) -> HookStatus:
    path = _hook_path(cwd)
    if not path.is_file():
        return HookStatus(hook_path=path, exists=False, installed=False, fail_on=None)

    text = path.read_text(encoding="utf-8", errors="replace")
    span = _extract_block(text)
    if span is None:
        return HookStatus(hook_path=path, exists=True, installed=False, fail_on=None)

    block = text[span[0] : span[1]]
    m = _FAIL_ON_RE.search(block)
    fail_on = m.group(1) if m else None
    return HookStatus(hook_path=path, exists=True, installed=True, fail_on=fail_on)


def install_pre_commit_hook(
    cwd: Path | str | None = None,
    *,
    fail_on: str = "high",
    force: bool = False,
) -> Path:
    """Install or update the patchlens pre-commit hook without clobbering existing hooks."""
    if fail_on not in {"medium", "high"}:
        raise ValueError("fail_on must be 'medium' or 'high'")

    path = _hook_path(cwd)
    path.parent.mkdir(parents=True, exist_ok=True)
    block = _render_block(fail_on)

    if path.is_file():
        existing = path.read_text(encoding="utf-8", errors="replace")
        span = _extract_block(existing)
        if span is not None:
            if not force:
                raise FileExistsError(f"patchlens hook already installed in {path} (use --force to update)")
            updated = existing[: span[0]] + block + existing[span[1] :]
        else:
            sep = "\n" if existing.endswith("\n") or not existing else "\n\n"
            updated = existing + sep + block + "\n"
        path.write_text(updated, encoding="utf-8")
    else:
        content = "#!/bin/sh\nset -e\n\n" + block + "\n"
        path.write_text(content, encoding="utf-8")

    _make_executable(path)
    return path


def uninstall_pre_commit_hook(cwd: Path | str | None = None) -> bool:
    """Remove only the patchlens block from .git/hooks/pre-commit."""
    path = _hook_path(cwd)
    if not path.is_file():
        return False

    existing = path.read_text(encoding="utf-8", errors="replace")
    span = _extract_block(existing)
    if span is None:
        return False

    before = existing[: span[0]].rstrip()
    after = existing[span[1] :].lstrip("\r\n")
    remainder = (before + ("\n" + after if after else "")).strip()

    # Delete the file if nothing besides the boilerplate header remains.
    if not remainder or remainder in {"#!/bin/sh", "#!/bin/sh\nset -e"}:
        path.unlink()
    else:
        path.write_text(remainder + "\n", encoding="utf-8")
    return True

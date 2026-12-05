from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import stat
import sys
from typing import Literal

from patchlens.git_parser import get_git_dir

HookType = Literal["pre-commit", "pre-push"]

_FAIL_ON_RE = re.compile(r"--fail-on\s+(medium|high)")
_EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


@dataclass
class HookStatus:
    hook_path: Path
    exists: bool
    installed: bool
    fail_on: str | None = None
    hook_type: str = "pre-commit"


def _markers(hook_type: HookType) -> tuple[str, str]:
    return (
        f"# >>> patchlens {hook_type} >>>",
        f"# <<< patchlens {hook_type} <<<",
    )


def _hook_path(cwd: Path | str | None = None, hook_type: HookType = "pre-commit") -> Path:
    return get_git_dir(cwd) / "hooks" / hook_type


def _runner_prelude() -> list[str]:
    exe_posix = shlex.quote(Path(sys.executable).as_posix())
    return [
        f"if [ -x {exe_posix} ]; then",
        f"  _PATCHLENS_PY={exe_posix}",
        'elif command -v patchlens >/dev/null 2>&1; then',
        '  _PATCHLENS_PY=""',
        'elif command -v python3 >/dev/null 2>&1; then',
        '  _PATCHLENS_PY="python3"',
        "else",
        '  _PATCHLENS_PY="python"',
        "fi",
    ]


def _render_block(hook_type: HookType, fail_on: str) -> str:
    start, end = _markers(hook_type)
    lines = [start, *_runner_prelude()]

    if hook_type == "pre-commit":
        args = f"review --staged --offline --fail-on {fail_on} --no-save"
        lines.extend(
            [
                'if [ -n "$_PATCHLENS_PY" ]; then',
                f'  "$_PATCHLENS_PY" -m patchlens {args}',
                "else",
                f"  patchlens {args}",
                "fi",
                end,
            ]
        )
        return "\n".join(lines)

    # pre-push falls back to HEAD~1..HEAD or the empty tree on a single-commit repo.
    args = f'review --range "$range" --offline --fail-on {fail_on} --no-save'
    lines.extend(
        [
            'range="@{u}..HEAD"',
            'if ! git rev-parse --abbrev-ref --symbolic-full-name "@{u}" >/dev/null 2>&1; then',
            "  if git rev-parse --verify HEAD~1 >/dev/null 2>&1; then",
            '    range="HEAD~1..HEAD"',
            "  else",
            f'    range="{_EMPTY_TREE_SHA}..HEAD"',
            "  fi",
            "fi",
            'if [ -n "$_PATCHLENS_PY" ]; then',
            f'  "$_PATCHLENS_PY" -m patchlens {args}',
            "else",
            f"  patchlens {args}",
            "fi",
            end,
        ]
    )
    return "\n".join(lines)


def _extract_block(text: str, hook_type: HookType) -> tuple[int, int] | None:
    start_marker, end_marker = _markers(hook_type)
    start = text.find(start_marker)
    if start == -1:
        return None
    end = text.find(end_marker, start)
    if end == -1:
        return None
    return start, end + len(end_marker)


def _make_executable(path: Path) -> None:
    if os.name == "nt":
        return
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def hook_status(cwd: Path | str | None = None, *, hook_type: HookType = "pre-commit") -> HookStatus:
    path = _hook_path(cwd, hook_type)
    if not path.is_file():
        return HookStatus(hook_path=path, exists=False, installed=False, fail_on=None, hook_type=hook_type)

    text = path.read_text(encoding="utf-8", errors="replace")
    span = _extract_block(text, hook_type)
    if span is None:
        return HookStatus(hook_path=path, exists=True, installed=False, fail_on=None, hook_type=hook_type)

    block = text[span[0] : span[1]]
    m = _FAIL_ON_RE.search(block)
    fail_on = m.group(1) if m else None
    return HookStatus(hook_path=path, exists=True, installed=True, fail_on=fail_on, hook_type=hook_type)


def install_hook(
    cwd: Path | str | None = None,
    *,
    hook_type: HookType = "pre-commit",
    fail_on: str = "high",
    force: bool = False,
) -> Path:
    if fail_on not in {"medium", "high"}:
        raise ValueError("fail_on must be 'medium' or 'high'")
    if hook_type not in {"pre-commit", "pre-push"}:
        raise ValueError("hook_type must be 'pre-commit' or 'pre-push'")

    path = _hook_path(cwd, hook_type)
    path.parent.mkdir(parents=True, exist_ok=True)
    block = _render_block(hook_type, fail_on)

    if path.is_file():
        existing = path.read_text(encoding="utf-8", errors="replace")
        span = _extract_block(existing, hook_type)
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


def uninstall_hook(cwd: Path | str | None = None, *, hook_type: HookType = "pre-commit") -> bool:
    path = _hook_path(cwd, hook_type)
    if not path.is_file():
        return False

    existing = path.read_text(encoding="utf-8", errors="replace")
    span = _extract_block(existing, hook_type)
    if span is None:
        return False

    before = existing[: span[0]].rstrip()
    after = existing[span[1] :].lstrip("\r\n")
    remainder = (before + ("\n" + after if after else "")).strip()

    if not remainder or remainder in {"#!/bin/sh", "#!/bin/sh\nset -e"}:
        path.unlink()
    else:
        path.write_text(remainder + "\n", encoding="utf-8")
    return True


def pre_commit_hook_status(cwd: Path | str | None = None) -> HookStatus:
    return hook_status(cwd, hook_type="pre-commit")


def install_pre_commit_hook(
    cwd: Path | str | None = None,
    *,
    fail_on: str = "high",
    force: bool = False,
) -> Path:
    return install_hook(cwd, hook_type="pre-commit", fail_on=fail_on, force=force)


def uninstall_pre_commit_hook(cwd: Path | str | None = None) -> bool:
    return uninstall_hook(cwd, hook_type="pre-commit")

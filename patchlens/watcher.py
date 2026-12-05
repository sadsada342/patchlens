from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Callable

from patchlens.ast_signals import analyze_structural_signals
from patchlens.config import Config
from patchlens.git_parser import get_git_diff, get_status_fingerprint, parse_unified_diff
from patchlens.heuristics import analyze_diff


def watch_repo(
    repo_root: Path,
    config: Config,
    *,
    interval: float = 2.0,
    staged: bool = False,
    min_severity: str = "low",
    max_iterations: int | None = None,
    stop_event: threading.Event | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    output_fn: Callable[[str], None] = print,
) -> int:
    """Poll git status/diff for changes and print compact offline risk updates."""
    last_fp: str | None = None
    iterations = 0
    scope_label = "staged" if staged else "working-tree"
    output_fn(f"Watching {repo_root} ({scope_label}, interval={interval}s). Press Ctrl+C to stop.")

    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            if max_iterations is not None and iterations >= max_iterations:
                break

            iterations += 1
            fp = get_status_fingerprint(repo_root)
            if fp != last_fp:
                last_fp = fp
                raw = get_git_diff(repo_root, staged=staged)
                now = datetime.now().strftime("%H:%M:%S")
                if not raw.strip():
                    output_fn(f"[{now}] clean (no {scope_label} changes)")
                else:
                    parsed = parse_unified_diff(
                        raw,
                        ignore_patterns=config.ignore_patterns,
                        max_chars=config.max_diff_chars,
                    )
                    report = analyze_diff(
                        parsed,
                        config=config,
                        min_severity=min_severity,  # type: ignore[arg-type]
                    )
                    signals = analyze_structural_signals(parsed, repo_root=repo_root, staged=staged)
                    output_fn(
                        f"[{now}] {report.risk_level} | "
                        f"{parsed.file_count} file(s) +{parsed.total_additions}/-{parsed.total_deletions} | "
                        f"{len(report.findings)} finding(s), {len(signals)} signal(s)"
                    )
                    for f in report.findings[:5]:
                        loc = f"{f.file_path}:{f.line}" if f.line else f.file_path
                        output_fn(f"  [{f.severity.upper()}] {loc} ({f.rule_id}) {f.message}")

            if stop_event is not None and stop_event.is_set():
                break
            if max_iterations is not None and iterations >= max_iterations:
                break
            sleep_fn(interval)
    except KeyboardInterrupt:
        output_fn("Stopped watching.")

    return 0

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from typing import Callable

from patchlens.autofix import apply_fixes, plan_fixes
from patchlens.baseline import BASELINE_FILENAME, resolve_baseline_path, save_baseline
from patchlens.config import CONFIG_FILENAME, Config, resolve_repo_path, write_config_template
from patchlens.git_parser import GitError, ParsedDiff, get_repo_root
from patchlens.heuristics import HeuristicReport
from patchlens.hooks import install_pre_commit_hook
from patchlens.profiles import BUILTIN_PROFILES
from patchlens.providers import PROVIDERS, get_provider
from patchlens.rules.base import _SUPPRESS_RE, parse_inline_suppression

_SLASH_COMMENT_LANGS = {"javascript", "typescript", "go", "rust", "java", "kotlin", "swift", "csharp", "php", "c", "cpp"}


def _comment_wrapper(language: str) -> tuple[str, str]:
    if language in _SLASH_COMMENT_LANGS:
        return "// ", ""
    if language == "sql":
        return "-- ", ""
    if language in {"css", "scss"}:
        return "/* ", " */"
    if language in {"html", "xml"}:
        return "<!-- ", " -->"
    return "# ", ""


def _resolve_target_idx(lines: list[str], preferred_idx: int, expected_snippet: str) -> int | None:
    if not (0 <= preferred_idx < len(lines)):
        return None
    target = expected_snippet.strip()
    if not target or target in lines[preferred_idx] or lines[preferred_idx].strip() == target:
        return preferred_idx
    for delta in range(1, 6):
        for cand in (preferred_idx - delta, preferred_idx + delta):
            if 0 <= cand < len(lines) and (target in lines[cand] or lines[cand].strip() == target):
                return cand
    return None


def _append_inline_ignore(
    repo_root: Path,
    file_path: str,
    line_no: int,
    rule_id: str,
    language: str,
    *,
    expected_snippet: str = "",
) -> bool:
    if line_no <= 0:
        return False
    try:
        disk_path = resolve_repo_path(repo_root, file_path)
    except ValueError:
        return False
    if not disk_path.is_file():
        return False

    raw = disk_path.read_text(encoding="utf-8", errors="replace")
    newline = "\r\n" if "\r\n" in raw else "\n"
    had_trailing = raw.endswith("\n")
    lines = raw.splitlines()
    idx = _resolve_target_idx(lines, line_no - 1, expected_snippet)
    if idx is None:
        return False

    line_text = lines[idx]
    existing_sup = parse_inline_suppression(line_text)
    if existing_sup == "*" or (isinstance(existing_sup, set) and rule_id in existing_sup):
        return True

    if isinstance(existing_sup, set):
        m = _SUPPRESS_RE.search(line_text)
        if m and m.group(1) is not None:
            merged = ", ".join(sorted(existing_sup | {rule_id}))
            lines[idx] = line_text[: m.start(1)] + merged + line_text[m.end(1) :]
        else:
            prefix, suffix = _comment_wrapper(language)
            lines[idx] = f"{line_text} {prefix}patchlens: ignore[{rule_id}]{suffix}"
    else:
        prefix, suffix = _comment_wrapper(language)
        lines[idx] = f"{line_text} {prefix}patchlens: ignore[{rule_id}]{suffix}"

    updated = newline.join(lines) + (newline if had_trailing and lines else "")
    disk_path.write_text(updated, encoding="utf-8")
    return True


def _disable_rule_in_config(repo_root: Path, rule_id: str) -> Path:
    cfg_path = repo_root / CONFIG_FILENAME
    if cfg_path.is_file():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    else:
        cfg_path = write_config_template(repo_root)
        data = json.loads(cfg_path.read_text(encoding="utf-8"))

    disabled = list(data.get("disabled_rules") or [])
    if rule_id not in disabled:
        disabled.append(rule_id)
    data["disabled_rules"] = disabled
    cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return cfg_path


def run_setup_wizard(
    cwd: Path,
    *,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> Path:
    """Interactive 4-step setup writing .patchlens.json without storing secrets on disk."""
    try:
        target_dir = get_repo_root(cwd)
    except GitError:
        target_dir = cwd

    existing_cfg = target_dir / CONFIG_FILENAME
    if existing_cfg.exists():
        ans = input_fn(f"{existing_cfg} already exists. Overwrite it? [y/N]: ").strip().lower()
        if ans not in {"y", "yes"}:
            output_fn(f"Kept existing {existing_cfg}")
            return existing_cfg

    output_fn("patchlens setup (press Enter to keep defaults)")
    output_fn("Providers: " + ", ".join(PROVIDERS.keys()) + ", offline")
    raw_prov = input_fn("Provider [xai]: ").strip().lower() or "xai"
    offline_only = raw_prov == "offline"
    provider_name = "xai" if offline_only else raw_prov
    preset = get_provider(provider_name)

    output_fn("Profiles: " + ", ".join(BUILTIN_PROFILES.keys()))
    profile_name = input_fn("Review profile [balanced]: ").strip().lower() or "balanced"

    redact_ans = input_fn("Redact secrets before remote LLM calls? [Y/n]: ").strip().lower()
    redact_secrets = redact_ans not in {"n", "no"}

    hook_ans = input_fn("Install local git pre-commit hook (--fail-on high)? [y/N]: ").strip().lower()
    install_hook = hook_ans in {"y", "yes"}

    dest = write_config_template(
        target_dir,
        force=True,
        provider=provider_name,
        profile=profile_name,
    )
    data = json.loads(dest.read_text(encoding="utf-8"))
    data["redact_secrets"] = redact_secrets
    dest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    output_fn(f"Wrote {dest}")

    if install_hook:
        try:
            hook_path = install_pre_commit_hook(target_dir, fail_on="high", force=True)
            output_fn(f"Installed pre-commit hook at {hook_path}")
        except Exception as exc:
            output_fn(f"Skipped hook install ({exc})")

    if offline_only:
        output_fn("Run offline reviews anytime with: patchlens review --offline")
    elif preset.requires_key:
        env_var = preset.env_vars[0]
        output_fn(f"Next: set {env_var} in your shell (never committed to .patchlens.json).")
    else:
        output_fn(f"Using local endpoint {preset.base_url} (model: {preset.default_model}).")

    return dest


def run_triage(
    repo_root: Path,
    parsed: ParsedDiff,
    heuristics: HeuristicReport,
    config: Config,
    *,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> dict[str, int]:
    """Walk through static findings interactively to ignore, baseline, autofix, or disable."""
    counts = {"skipped": 0, "ignored": 0, "baselined": 0, "fixed": 0, "disabled": 0}
    if not heuristics.findings:
        output_fn("No static findings to triage.")
        return counts

    lang_by_path = {f.path: f.language for f in parsed.files}
    baseline_path = resolve_baseline_path(repo_root, config.baseline_file)
    line_offsets: dict[str, int] = {}

    for idx, finding in enumerate(heuristics.findings, start=1):
        offset = line_offsets.get(finding.file_path, 0)
        eff_line = max(1, finding.line + offset) if finding.line is not None else None
        adjusted = replace(finding, line=eff_line) if eff_line != finding.line else finding

        loc = f"{finding.file_path}:{eff_line}" if eff_line else finding.file_path
        output_fn(f"\n[{idx}/{len(heuristics.findings)}] [{finding.severity.upper()}] {loc} ({finding.rule_id})")
        output_fn(f"  {finding.message}")
        if finding.snippet:
            output_fn(f"  > {finding.snippet}")

        fix_candidates = plan_fixes(parsed, [adjusted], repo_root)
        actions = "[s]kip, [b]aseline, [d]isable rule, [q]uit"
        if eff_line is not None:
            actions = "[s]kip, [i]gnore line, " + actions[len("[s]kip, ") :]
        if fix_candidates:
            actions = "[f]ix, " + actions

        try:
            choice = input_fn(f"Action ({actions}) [s]: ").strip().lower() or "s"
        except EOFError:
            break

        if choice in {"q", "quit"}:
            break
        if choice in {"f", "fix"} and fix_candidates:
            n = apply_fixes(fix_candidates, repo_root)
            counts["fixed"] += n
            if n > 0:
                for patch in fix_candidates:
                    if patch.replacement_line is None:
                        line_offsets[patch.file_path] = line_offsets.get(patch.file_path, 0) - 1
            output_fn(f"  Applied {n} fix(es).")
        elif choice in {"i", "ignore"} and eff_line is not None:
            lang = lang_by_path.get(finding.file_path, "python")
            if _append_inline_ignore(
                repo_root,
                finding.file_path,
                eff_line,
                finding.rule_id,
                lang,
                expected_snippet=finding.snippet,
            ):
                counts["ignored"] += 1
                output_fn(f"  Added inline ignore in {finding.file_path}:{eff_line}.")
            else:
                counts["skipped"] += 1
                output_fn(f"  Could not match {finding.file_path}:{eff_line} on disk; skipped.")
        elif choice in {"b", "baseline"}:
            save_baseline(baseline_path, [finding], merge=True)
            counts["baselined"] += 1
            output_fn(f"  Added finding to {BASELINE_FILENAME}.")
        elif choice in {"d", "disable"}:
            cfg_file = _disable_rule_in_config(repo_root, finding.rule_id)
            counts["disabled"] += 1
            output_fn(f"  Disabled '{finding.rule_id}' in {cfg_file.name}.")
        else:
            counts["skipped"] += 1

    output_fn(
        "Triage complete: "
        + ", ".join(f"{k}={v}" for k, v in counts.items() if v > 0 or k == "skipped")
    )
    return counts

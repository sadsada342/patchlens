from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import subprocess
import sys
from typing import Sequence

from patchlens import __version__
from patchlens.ast_signals import analyze_structural_signals
from patchlens.autofix import apply_fixes, plan_fixes, render_fix_diff
from patchlens.baseline import (
    filter_baselined,
    load_baseline,
    prune_baseline,
    resolve_baseline_path,
    save_baseline,
)
from patchlens.completions import generate_completion
from patchlens.config import Config, apply_provider_override, load_config, write_config_template
from patchlens.context_builder import build_enriched_prompt_diff, discover_project_guides
from patchlens.git_parser import (
    GitError,
    ParsedDiff,
    get_commit_log,
    get_current_branch,
    get_git_diff,
    get_git_version,
    get_repo_root,
    get_staged_files,
    parse_unified_diff,
)
from patchlens.heuristics import (
    BUILTIN_RULES,
    HeuristicReport,
    RuleMeta,
    Severity,
    analyze_diff,
    calculate_risk_level,
    get_rule_meta,
)
from patchlens.hooks import hook_status, install_hook, uninstall_hook
from patchlens.interactive import run_setup_wizard, run_triage
from patchlens.llm_client import LLMClient, LLMError, LLMReviewResult
from patchlens.metrics import compute_metrics
from patchlens.profiles import resolve_profile
from patchlens.prompting import build_prompt_diff, estimate_tokens, offline_commit_message, offline_pr_description
from patchlens.providers import estimate_cost_usd, is_local_url, list_providers, probe_ollama_models
from patchlens.redactor import RedactionResult, redact_text
from patchlens.release import collect_release_summary, render_offline_release_notes
from patchlens.reporter import (
    ReviewBundle,
    compute_overall_risk,
    render_doctor_report,
    render_history_detail,
    render_history_list,
    render_history_stats,
    render_payload_preview,
    render_providers_list,
    render_report,
    render_rule_detail,
    render_rules_list,
    render_split_plan,
)
from patchlens.splitter import suggest_commit_splits
from patchlens.storage import HistoryStore
from patchlens.watcher import watch_repo


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="patchlens",
        description="Local-first git diff risk analyzer and Grok/Ollama/OpenAI code review workbench.",
    )
    parser.add_argument("--version", action="version", version=f"patchlens {__version__}")
    parser.add_argument(
        "--no-color",
        dest="global_no_color",
        action="store_true",
        help="Disable ANSI color sequences in terminal output.",
    )

    subparsers = parser.add_subparsers(dest="command", required=False)

    review_p = subparsers.add_parser("review", help="Analyze a git diff locally and/or with an LLM.")
    target_group = review_p.add_mutually_exclusive_group()
    target_group.add_argument("--staged", action="store_true", help="Inspect staged changes (--cached).")
    target_group.add_argument("--range", dest="rev_range", help="Inspect a git revision range (e.g. main..HEAD).")
    review_p.add_argument("--offline", action="store_true", help="Run static heuristics only (no API calls).")
    review_p.add_argument(
        "--format",
        dest="fmt",
        choices=("text", "json", "markdown", "html", "sarif", "github"),
        default="text",
        help="Output format (default: text).",
    )
    review_p.add_argument("--output", help="Write the rendered report to a file instead of stdout.")
    review_p.add_argument(
        "--fail-on",
        choices=("medium", "high"),
        default=None,
        help="Exit with code 2 when overall risk meets or exceeds threshold.",
    )
    review_p.add_argument(
        "--min-severity",
        choices=("low", "medium", "high"),
        default=None,
        help="Minimum static finding severity to display.",
    )
    review_p.add_argument(
        "--min-confidence",
        type=float,
        default=None,
        help="Drop LLM comments below confidence (0.0-1.0).",
    )
    review_p.add_argument("--no-nits", action="store_true", help="Suppress nit-level LLM comments and style noise.")
    review_p.add_argument(
        "--disable-rule",
        action="append",
        default=[],
        metavar="RULE_ID",
        help="Disable a rule for this run (repeatable).",
    )
    review_p.add_argument("--provider", help="Provider preset (xai, openai, ollama, lmstudio, openrouter, deepseek, groq).")
    review_p.add_argument("--profile", help="Review profile (balanced, no-nits, security, strict, quick).")
    review_p.add_argument("--model", help="Override configured model for this run.")
    redact_group = review_p.add_mutually_exclusive_group()
    redact_group.add_argument("--redact", action="store_true", help="Force secret redaction before sending to LLM.")
    redact_group.add_argument("--no-redact", action="store_true", help="Disable automatic secret redaction.")
    review_p.add_argument(
        "--show-payload",
        "--dry-run",
        dest="show_payload",
        action="store_true",
        help="Preview the exact redacted prompt diff and estimated cost without calling the API.",
    )
    review_p.add_argument("--baseline", help="Path to baseline JSON (defaults to .patchlens-baseline.json if present).")
    ctx_group = review_p.add_mutually_exclusive_group()
    ctx_group.add_argument("--context", action="store_true", help="Include surrounding code context and project guide files.")
    ctx_group.add_argument("--no-context", action="store_true", help="Send raw diff lines only without surrounding context.")
    review_p.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")
    review_p.add_argument("--no-save", action="store_true", help="Do not persist this review in SQLite history.")

    commit_p = subparsers.add_parser("commit", help="Generate a Conventional Commits message from the diff.")
    commit_p.add_argument("--staged", action="store_true", help="Use staged diff (default checks staged then working tree).")
    commit_p.add_argument("--apply", action="store_true", help="Commit staged changes immediately with the generated message.")
    commit_p.add_argument("--offline", action="store_true", help="Generate a deterministic commit message without API calls.")
    commit_p.add_argument("--provider", help="Override configured provider preset.")
    commit_p.add_argument("--model", help="Override configured model for this run.")

    pr_p = subparsers.add_parser("pr", help="Generate a GitHub pull request description in Markdown.")
    pr_p.add_argument("--base", default="main", help="Base branch to compare against HEAD (default: main).")
    pr_p.add_argument("--output", help="Write the PR description to a file.")
    pr_p.add_argument("--offline", action="store_true", help="Build a structured Markdown draft without API calls.")
    pr_p.add_argument("--provider", help="Override configured provider preset.")
    pr_p.add_argument("--model", help="Override configured model for this run.")

    rel_p = subparsers.add_parser("release", help="Generate changelog/release notes from git history.")
    rel_p.add_argument("--from", dest="from_ref", help="Start tag or ref (defaults to latest tag).")
    rel_p.add_argument("--to", dest="to_ref", default="HEAD", help="End ref (default: HEAD).")
    rel_p.add_argument("--version", dest="version_label", default="Unreleased", help="Heading version label.")
    rel_p.add_argument("--offline", action="store_true", help="Generate release notes locally without API calls.")
    rel_p.add_argument("--output", help="Write release notes to a file.")
    rel_p.add_argument("--provider", help="Override configured provider preset.")
    rel_p.add_argument("--model", help="Override configured model.")

    ui_p = subparsers.add_parser("ui", help="Start a local browser workbench for reviewing diffs.")
    ui_target = ui_p.add_mutually_exclusive_group()
    ui_target.add_argument("--staged", action="store_true", help="Inspect staged changes.")
    ui_target.add_argument("--range", dest="rev_range", help="Inspect a git revision range.")
    ui_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    ui_p.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765).")
    ui_p.add_argument("--profile", help="Review profile to apply.")
    ui_p.add_argument("--no-open", action="store_true", help="Do not open a browser window automatically.")
    ui_p.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow binding the local UI server to non-loopback addresses.",
    )

    triage_p = subparsers.add_parser("triage", help="Interactively ignore, baseline, or fix static findings.")
    triage_target = triage_p.add_mutually_exclusive_group()
    triage_target.add_argument("--staged", action="store_true", help="Inspect staged changes.")
    triage_target.add_argument("--range", dest="rev_range", help="Inspect a git revision range.")
    triage_p.add_argument("--profile", help="Review profile to apply.")
    triage_p.add_argument("--no-baseline", action="store_true", help="Include baselined findings during triage.")

    fix_p = subparsers.add_parser("fix", help="Preview or apply safe deterministic fixes for static findings.")
    fix_p.add_argument("--staged", action="store_true", help="Scan staged diff instead of working tree.")
    fix_p.add_argument("--apply", action="store_true", help="Write fixes to disk (default prints dry-run preview).")
    fix_p.add_argument("--profile", help="Review profile to apply.")

    watch_p = subparsers.add_parser("watch", help="Continuously watch repo changes and report diff risk.")
    watch_p.add_argument("--staged", action="store_true", help="Watch staged diff.")
    watch_p.add_argument("--interval", type=float, default=2.0, help="Poll interval in seconds (default: 2.0).")
    watch_p.add_argument("--profile", help="Review profile to apply.")

    split_p = subparsers.add_parser("split", help="Suggest clean Conventional Commit groupings for current changes.")
    split_p.add_argument("--staged", action="store_true", help="Inspect staged changes.")
    split_p.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")

    base_p = subparsers.add_parser("baseline", help="Manage .patchlens-baseline.json for legacy findings.")
    base_sub = base_p.add_subparsers(dest="baseline_action", required=True)
    base_create = base_sub.add_parser("create", help="Record current findings into the baseline file.")
    base_create.add_argument("--staged", action="store_true")
    base_create.add_argument("--range", dest="rev_range")
    base_create.add_argument("--profile", help="Review profile to apply.")
    base_sub.add_parser("status", help="Show count of entries in the baseline file.")
    base_prune = base_sub.add_parser("prune", help="Remove stale baseline entries no longer in current diff.")
    base_prune.add_argument("--staged", action="store_true")
    base_prune.add_argument("--range", dest="rev_range")
    base_prune.add_argument("--profile", help="Review profile to apply.")

    history_p = subparsers.add_parser("history", help="List, filter, or manage saved review history.")
    history_p.add_argument("--limit", type=int, default=20, help="Maximum number of entries to list (default: 20).")
    history_p.add_argument("--show", type=int, dest="show_id", help="Show full details for a saved review ID.")
    history_p.add_argument("--branch", help="Filter listed reviews by branch name.")
    history_p.add_argument("--risk", choices=("low", "medium", "high"), help="Filter listed reviews by risk level.")
    history_p.add_argument("--stats", action="store_true", help="Show aggregate stats across saved reviews.")
    history_p.add_argument("--delete", type=int, dest="delete_id", help="Delete a saved review by ID.")
    history_p.add_argument("--prune", type=int, metavar="KEEP", help="Delete older reviews, keeping only the latest KEEP entries.")
    history_p.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")

    rules_p = subparsers.add_parser("rules", help="List built-in and custom static rules.")
    rules_p.add_argument("--show", dest="rule_id", help="Show details for a single built-in rule ID.")
    rules_p.add_argument("--json", action="store_true", dest="as_json", help="Print rule metadata as JSON.")
    rules_p.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")

    prov_p = subparsers.add_parser("providers", help="List supported LLM providers and endpoints.")
    prov_p.add_argument("--probe-ollama", action="store_true", help="Query local Ollama server for installed models.")
    prov_p.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")

    hook_p = subparsers.add_parser("hook", help="Manage local git pre-commit / pre-push hooks.")
    hook_sub = hook_p.add_subparsers(dest="hook_action", required=True)
    hook_install = hook_sub.add_parser("install", help="Install patchlens into a git hook.")
    hook_install.add_argument("--type", dest="hook_type", choices=("pre-commit", "pre-push"), default="pre-commit")
    hook_install.add_argument("--fail-on", choices=("medium", "high"), default="high")
    hook_install.add_argument("--force", action="store_true", help="Replace an existing patchlens hook block.")
    hook_uninstall = hook_sub.add_parser("uninstall", help="Remove patchlens from a git hook.")
    hook_uninstall.add_argument("--type", dest="hook_type", choices=("pre-commit", "pre-push"), default="pre-commit")
    hook_status_p = hook_sub.add_parser("status", help="Show git hook installation status.")
    hook_status_p.add_argument("--type", dest="hook_type", choices=("pre-commit", "pre-push"), default="pre-commit")

    doctor_p = subparsers.add_parser("doctor", help="Check local git, config, provider, and DB status.")
    doctor_p.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")

    subparsers.add_parser("setup", help="Interactive 4-step configuration wizard.")

    init_p = subparsers.add_parser("init", help="Create a starter .patchlens.json config file.")
    init_p.add_argument("--force", action="store_true", help="Overwrite an existing .patchlens.json.")
    init_p.add_argument("--provider", default="xai", help="Provider preset for generated config (default: xai).")
    init_p.add_argument("--profile", default="balanced", help="Default review profile (default: balanced).")

    comp_p = subparsers.add_parser("completions", help="Print shell autocompletion script.")
    comp_p.add_argument("shell", choices=("bash", "zsh", "powershell"))

    return parser


def _write_text_output(path_str: str, content: str) -> Path:
    dest = Path(path_str)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content + ("" if content.endswith("\n") else "\n"), encoding="utf-8")
    return dest


def _should_fail(risk_level: str, fail_on: str | None) -> bool:
    if fail_on is None:
        return False
    if fail_on == "high":
        return risk_level == "HIGH"
    if fail_on == "medium":
        return risk_level in {"MEDIUM", "HIGH"}
    return False


def _mask_secret(value: str) -> str:
    if not value:
        return "(not set)"
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"


def _emit_config_warnings(config: Config) -> None:
    for msg in config.config_warnings:
        print(f"warning: {msg}", file=sys.stderr)


def _prepare_config(cwd: Path, provider: str | None = None, model: str | None = None) -> Config:
    config = load_config(cwd=cwd)
    _emit_config_warnings(config)
    if provider:
        apply_provider_override(config, provider, model_explicit=bool(model))
    if model:
        config.model = model
    return config


def _cmd_overview(cwd: Path) -> int:
    config = load_config(cwd=cwd)
    print(f"patchlens {__version__} | provider={config.provider} ({config.model}) | profile={config.profile}")
    try:
        repo_root = get_repo_root(cwd)
        branch = get_current_branch(repo_root)
        staged_files = get_staged_files(repo_root)
        unstaged = parse_unified_diff(get_git_diff(repo_root, staged=False), ignore_patterns=config.ignore_patterns)
        st = hook_status(repo_root, hook_type="pre-commit")
        hook_msg = f"pre-commit={st.fail_on}" if st.installed else "pre-commit=off"
        print(
            f"Repo: {repo_root.name} ({branch}) | staged={len(staged_files)} file(s), "
            f"unstaged={unstaged.file_count} file(s) | {hook_msg}"
        )
    except GitError:
        print("Directory is not a git repository.")

    print("")
    print("Common commands:")
    print("  patchlens review --offline --staged       Check staged changes locally")
    print("  patchlens review --show-payload           Preview redacted LLM prompt & cost")
    print("  patchlens ui                              Open local browser review workbench")
    print("  patchlens triage                          Interactively ignore/baseline/fix findings")
    print("  patchlens setup                           Configure provider, profile, and hooks")
    print("  patchlens --help                          Show all commands and flags")
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = _prepare_config(cwd, provider=args.provider, model=args.model)
    profile = resolve_profile(args.profile or config.profile, config.custom_profiles)

    eff_min_sev = args.min_severity or profile.min_severity
    eff_min_conf = args.min_confidence if args.min_confidence is not None else max(config.min_confidence, profile.min_confidence)
    eff_no_nits = bool(args.no_nits or config.no_nits or profile.no_nits)
    eff_fail_on = args.fail_on if args.fail_on is not None else profile.fail_on

    if args.redact:
        do_redact = True
    elif args.no_redact:
        do_redact = False
    else:
        do_redact = config.should_redact

    if not args.offline and not args.show_payload and not config.api_key and not is_local_url(config.base_url):
        print(
            "error: No API key found. Set XAI_API_KEY (or GROK_API_KEY / OPENAI_API_KEY), "
            "switch to --provider ollama, or pass --offline to run static checks only.",
            file=sys.stderr,
        )
        return 1

    repo_root = get_repo_root(cwd)
    branch = get_current_branch(repo_root)
    raw_diff = get_git_diff(repo_root, staged=args.staged, rev_range=args.rev_range)

    if args.staged:
        diff_target = "staged"
    elif args.rev_range:
        diff_target = args.rev_range
    else:
        diff_target = "working-tree"

    parsed = parse_unified_diff(
        raw_diff,
        ignore_patterns=config.ignore_patterns,
    )
    no_color = bool(args.global_no_color or args.no_color)

    if not raw_diff.strip() or (parsed.file_count == 0 and not parsed.ignored_files):
        if args.fmt == "text":
            msg = "No changes found to review."
            if args.output:
                _write_text_output(args.output, msg)
                print(f"Report written to {args.output}", file=sys.stderr)
            else:
                print(msg)
            return 0

        empty_heuristics = analyze_diff(ParsedDiff())
        empty_bundle = ReviewBundle(
            repo_path=str(repo_root),
            branch=branch,
            diff_target=diff_target,
            mode="offline" if args.offline else "llm",
            model="" if args.offline else config.model,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            parsed_diff=parsed,
            heuristics=empty_heuristics,
            llm_review=None,
            risk_level="LOW",
            metrics=compute_metrics(parsed),
        )
        rendered = render_report(empty_bundle, fmt=args.fmt, no_color=no_color)
        if args.output:
            _write_text_output(args.output, rendered)
            print(f"Report written to {args.output}", file=sys.stderr)
        else:
            print(rendered)
        return 0

    metrics = compute_metrics(parsed)
    disabled_combined = list(profile.disabled_rules) + list(args.disable_rule)
    heuristics: HeuristicReport = analyze_diff(
        parsed,
        config=config,
        disabled_rules=disabled_combined,
        severity_overrides=profile.severity_overrides,
        min_severity=eff_min_sev,  # type: ignore[arg-type]
    )

    baseline_path = resolve_baseline_path(
        repo_root,
        args.baseline or config.baseline_file,
        allow_external=bool(args.baseline),
    )
    baselined_count = 0
    if baseline_path.is_file():
        baseline_entries = load_baseline(baseline_path)
        filtered_findings, baselined_count = filter_baselined(heuristics.findings, baseline_entries)
        heuristics.findings = filtered_findings
        heuristics.risk_level = calculate_risk_level(filtered_findings)

    signals = analyze_structural_signals(
        parsed,
        repo_root=repo_root,
        staged=args.staged,
        rev_range=args.rev_range,
    )

    use_context = not args.no_context
    if args.no_context:
        ctx_lines = 0
    elif args.context or args.profile or not config.context_lines_explicit:
        ctx_lines = profile.context_lines
    else:
        ctx_lines = config.context_lines

    guide_text = ""
    guide_files: list[str] = []
    if use_context and config.include_repo_guides:
        guide_text, guide_files = discover_project_guides(repo_root, config.guide_files)

    redaction_res: RedactionResult | None = None
    llm_review: LLMReviewResult | None = None

    if args.show_payload or (not args.offline and parsed.file_count > 0):
        prompt_diff, prompt_truncated, omitted = build_enriched_prompt_diff(
            parsed,
            heuristics.findings,
            repo_root=repo_root if use_context else None,
            max_chars=config.max_diff_chars,
            context_lines=ctx_lines,
            signals=signals,
        )
        if prompt_truncated:
            parsed.truncated = True

        send_guides = guide_text
        if do_redact:
            redaction_res = redact_text(
                prompt_diff,
                custom_patterns=config.redact_patterns,
                redact_emails=config.redact_emails,
            )
            send_diff = redaction_res.text
            if guide_text:
                guide_red = redact_text(
                    guide_text,
                    custom_patterns=config.redact_patterns,
                    redact_emails=config.redact_emails,
                )
                send_guides = guide_red.text
                if guide_red.count:
                    redaction_res.count += guide_red.count
                    for cat, cnt in guide_red.categories.items():
                        redaction_res.categories[cat] = redaction_res.categories.get(cat, 0) + cnt
        else:
            send_diff = prompt_diff

        if args.show_payload:
            est_tok = estimate_tokens(send_diff + send_guides)
            est_cost = estimate_cost_usd(config.provider, est_tok)
            sys_preview = (
                f"Review this git diff as a senior engineer (lang={config.lang}, "
                f"no_nits={eff_no_nits}, min_confidence={eff_min_conf})."
            )
            print(
                render_payload_preview(
                    send_diff,
                    redaction_res,
                    provider_name=config.provider,
                    model=config.model,
                    est_tokens=est_tok,
                    est_cost_usd=est_cost,
                    guide_files=guide_files,
                    guide_text=send_guides,
                    system_prompt=sys_preview,
                    omitted_files=omitted,
                    no_color=no_color,
                )
            )
            return 0

        client = LLMClient(config)
        llm_review = client.review_diff(
            send_diff,
            heuristics.findings,
            lang=config.lang,
            project_context=send_guides,
            no_nits=eff_no_nits,
            min_confidence=eff_min_conf,
        )

    overall_risk = compute_overall_risk(heuristics, llm_review)
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    mode = "offline" if args.offline else "llm"
    model_used = "" if args.offline else (llm_review.model if llm_review else config.model)

    record_id: int | None = None
    if not args.no_save:
        store = HistoryStore(config.db_path)
        summary_text = (
            llm_review.summary
            if llm_review is not None
            else f"Offline static scan: {len(heuristics.findings)} finding(s)"
        )
        record_id = store.save_review(
            created_at=created_at,
            repo_path=str(repo_root),
            branch=branch,
            diff_target=diff_target,
            mode=mode,
            model=model_used,
            risk_level=overall_risk,
            files_changed=parsed.file_count,
            additions=parsed.total_additions,
            deletions=parsed.total_deletions,
            summary=summary_text,
            findings=heuristics.findings,
            llm_comments=llm_review.comments if llm_review else [],
        )

    bundle = ReviewBundle(
        repo_path=str(repo_root),
        branch=branch,
        diff_target=diff_target,
        mode=mode,
        model=model_used,
        created_at=created_at,
        parsed_diff=parsed,
        heuristics=heuristics,
        llm_review=llm_review,
        risk_level=overall_risk,
        record_id=record_id,
        metrics=metrics,
        signals=signals,
        baselined_count=baselined_count,
        redaction=redaction_res,
    )

    rendered = render_report(bundle, fmt=args.fmt, no_color=no_color)
    if args.output:
        _write_text_output(args.output, rendered)
        print(f"Report written to {args.output}", file=sys.stderr)
    else:
        print(rendered)

    return 2 if _should_fail(overall_risk, eff_fail_on) else 0


def _cmd_commit(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = _prepare_config(cwd, provider=args.provider, model=args.model)

    repo_root = get_repo_root(cwd)
    staged_diff = get_git_diff(repo_root, staged=True)

    if args.apply:
        if not staged_diff.strip():
            print("error: --apply requires staged changes. Stage files with `git add` first.", file=sys.stderr)
            return 1
        raw_diff = staged_diff
    elif args.staged:
        raw_diff = staged_diff
    else:
        raw_diff = staged_diff if staged_diff.strip() else get_git_diff(repo_root, staged=False)

    if not raw_diff.strip():
        print("error: No changes found to generate a commit message.", file=sys.stderr)
        return 1

    parsed = parse_unified_diff(
        raw_diff,
        ignore_patterns=config.ignore_patterns,
    )

    if args.offline:
        message = offline_commit_message(parsed, compute_metrics(parsed))
    else:
        prompt_diff, _, _ = build_prompt_diff(parsed, max_chars=config.max_diff_chars)
        if not prompt_diff:
            prompt_diff = raw_diff[: config.max_diff_chars]
        if config.should_redact:
            prompt_diff = redact_text(
                prompt_diff,
                custom_patterns=config.redact_patterns,
                redact_emails=config.redact_emails,
            ).text
        client = LLMClient(config)
        message = client.generate_commit_message(prompt_diff, lang=config.lang)

    if args.apply:
        proc = subprocess.run(
            ["git", "commit", "-m", message],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
            raise GitError(f"git commit failed: {detail}")
        print(message)
        if proc.stdout.strip():
            print(proc.stdout.strip())
    else:
        print(message)

    return 0


def _cmd_pr(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = _prepare_config(cwd, provider=args.provider, model=args.model)

    repo_root = get_repo_root(cwd)
    rev_range = f"{args.base}...HEAD"
    try:
        raw_diff = get_git_diff(repo_root, rev_range=rev_range)
    except GitError:
        rev_range = f"{args.base}..HEAD"
        raw_diff = get_git_diff(repo_root, rev_range=rev_range)

    if not raw_diff.strip():
        print(f"error: No diff found between {args.base} and HEAD.", file=sys.stderr)
        return 1

    commits = get_commit_log(repo_root, rev_range=f"{args.base}..HEAD", limit=30)
    parsed = parse_unified_diff(
        raw_diff,
        ignore_patterns=config.ignore_patterns,
    )

    if args.offline:
        metrics = compute_metrics(parsed)
        heuristics = analyze_diff(parsed, config=config)
        description = offline_pr_description(
            parsed,
            metrics,
            heuristics,
            base_branch=args.base,
            commits=commits,
        )
    else:
        prompt_diff, _, _ = build_prompt_diff(parsed, max_chars=config.max_diff_chars)
        if not prompt_diff:
            prompt_diff = raw_diff[: config.max_diff_chars]
        send_commits = commits
        if config.should_redact:
            prompt_diff = redact_text(
                prompt_diff,
                custom_patterns=config.redact_patterns,
                redact_emails=config.redact_emails,
            ).text
            send_commits = [
                redact_text(c, custom_patterns=config.redact_patterns, redact_emails=config.redact_emails).text
                for c in commits
            ]
        client = LLMClient(config)
        description = client.generate_pr_description(
            prompt_diff,
            base_branch=args.base,
            commits=send_commits,
            lang=config.lang,
        )

    if args.output:
        _write_text_output(args.output, description)
        print(f"PR description written to {args.output}", file=sys.stderr)
    else:
        print(description)
    return 0


def _cmd_release(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = _prepare_config(cwd, provider=args.provider, model=args.model)
    repo_root = get_repo_root(cwd)

    summary = collect_release_summary(repo_root, from_ref=args.from_ref, to_ref=args.to_ref)
    notes = render_offline_release_notes(summary, version_label=args.version_label)

    if not args.offline:
        send_notes = notes
        if config.should_redact:
            send_notes = redact_text(
                notes,
                custom_patterns=config.redact_patterns,
                redact_emails=config.redact_emails,
            ).text
        client = LLMClient(config)
        notes = client.generate_release_notes(send_notes, version_label=args.version_label, lang=config.lang)

    if args.output:
        _write_text_output(args.output, notes)
        print(f"Release notes written to {args.output}", file=sys.stderr)
    else:
        print(notes)
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    from patchlens.webui import serve_ui

    cwd = Path.cwd()
    config = _prepare_config(cwd)
    repo_root = get_repo_root(cwd)
    return serve_ui(
        repo_root,
        config,
        host=args.host,
        port=args.port,
        staged=args.staged,
        rev_range=args.rev_range,
        profile_name=args.profile,
        open_browser=not args.no_open,
        allow_remote=args.allow_remote,
    )


def _cmd_triage(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = _prepare_config(cwd)
    profile = resolve_profile(args.profile or config.profile, config.custom_profiles)
    repo_root = get_repo_root(cwd)
    raw_diff = get_git_diff(repo_root, staged=args.staged, rev_range=args.rev_range)
    if not raw_diff.strip():
        print("No changes found to triage.")
        return 0
    parsed = parse_unified_diff(raw_diff, ignore_patterns=config.ignore_patterns)
    heuristics = analyze_diff(
        parsed,
        config=config,
        disabled_rules=profile.disabled_rules,
        severity_overrides=profile.severity_overrides,
        min_severity=profile.min_severity,  # type: ignore[arg-type]
    )
    if not args.no_baseline:
        bpath = resolve_baseline_path(repo_root, config.baseline_file)
        if bpath.is_file():
            filtered, _ = filter_baselined(heuristics.findings, load_baseline(bpath))
            heuristics.findings = filtered
            heuristics.risk_level = calculate_risk_level(filtered)
    run_triage(repo_root, parsed, heuristics, config)
    return 0


def _cmd_fix(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = _prepare_config(cwd)
    profile = resolve_profile(getattr(args, "profile", None) or config.profile, config.custom_profiles)
    repo_root = get_repo_root(cwd)
    raw_diff = get_git_diff(repo_root, staged=args.staged)
    if not raw_diff.strip():
        print("No changes found.")
        return 0
    parsed = parse_unified_diff(raw_diff, ignore_patterns=config.ignore_patterns)
    heuristics = analyze_diff(
        parsed,
        config=config,
        disabled_rules=profile.disabled_rules,
        severity_overrides=profile.severity_overrides,
        min_severity=profile.min_severity,  # type: ignore[arg-type]
    )
    bpath = resolve_baseline_path(repo_root, config.baseline_file)
    if bpath.is_file():
        filtered, _ = filter_baselined(heuristics.findings, load_baseline(bpath))
        heuristics.findings = filtered
    patches = plan_fixes(parsed, heuristics.findings, repo_root)
    if not patches:
        print("No safe auto-fixes available.")
        return 0
    print(render_fix_diff(patches))
    if args.apply:
        applied = apply_fixes(patches, repo_root)
        print(f"\nApplied {applied} fix(es).")
    else:
        print("\nDry run only. Re-run with --apply to write changes.")
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = _prepare_config(cwd)
    profile = resolve_profile(args.profile or config.profile, config.custom_profiles)
    repo_root = get_repo_root(cwd)
    return watch_repo(
        repo_root,
        config,
        interval=args.interval,
        staged=args.staged,
        min_severity=profile.min_severity,
        profile_name=profile.name,
    )


def _cmd_split(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = _prepare_config(cwd)
    repo_root = get_repo_root(cwd)
    raw_diff = get_git_diff(repo_root, staged=args.staged)
    if not raw_diff.strip():
        print("No changes to split.")
        return 0
    parsed = parse_unified_diff(raw_diff, ignore_patterns=config.ignore_patterns)
    groups = suggest_commit_splits(parsed)
    no_color = bool(args.global_no_color or args.no_color)
    print(render_split_plan(groups, no_color=no_color))
    return 0


def _cmd_baseline(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = _prepare_config(cwd)
    repo_root = get_repo_root(cwd)
    bpath = resolve_baseline_path(repo_root, config.baseline_file)

    if args.baseline_action == "status":
        entries = load_baseline(bpath)
        print(f"{bpath}: {len(entries)} baselined finding(s)")
        return 0

    profile = resolve_profile(getattr(args, "profile", None) or config.profile, config.custom_profiles)
    raw_diff = get_git_diff(repo_root, staged=args.staged, rev_range=args.rev_range)
    parsed = parse_unified_diff(raw_diff, ignore_patterns=config.ignore_patterns)
    heuristics = analyze_diff(
        parsed,
        config=config,
        disabled_rules=profile.disabled_rules,
        severity_overrides=profile.severity_overrides,
        min_severity=profile.min_severity,  # type: ignore[arg-type]
    )

    if args.baseline_action == "create":
        save_baseline(bpath, heuristics.findings, merge=False)
        print(f"Saved {len(heuristics.findings)} finding(s) to {bpath}")
        return 0

    if args.baseline_action == "prune":
        removed = prune_baseline(bpath, heuristics.findings)
        print(f"Pruned {removed} stale baseline entry(ies) from {bpath}")
        return 0

    return 1


def _cmd_history(args: argparse.Namespace) -> int:
    config = load_config(cwd=Path.cwd())
    store = HistoryStore(config.db_path)
    no_color = bool(args.global_no_color or args.no_color)

    if args.delete_id is not None:
        if not store.delete_review(args.delete_id):
            print(f"error: Review #{args.delete_id} not found.", file=sys.stderr)
            return 1
        print(f"Deleted review #{args.delete_id}")
        return 0

    if args.prune is not None:
        removed = store.prune_reviews(args.prune)
        print(f"Pruned {removed} review(s)")
        return 0

    if args.stats:
        print(render_history_stats(store.get_stats(), no_color=no_color))
        return 0

    if args.show_id is not None:
        record = store.get_review(args.show_id)
        if record is None:
            print(f"error: Review #{args.show_id} not found.", file=sys.stderr)
            return 1
        print(render_history_detail(record, no_color=no_color))
        return 0

    records = store.list_reviews(
        limit=args.limit,
        branch=args.branch,
        risk_level=args.risk,
    )
    print(render_history_list(records, no_color=no_color))
    return 0


def _cmd_rules(args: argparse.Namespace) -> int:
    config = _prepare_config(Path.cwd())
    profile = resolve_profile(config.profile, config.custom_profiles)
    disabled = list(config.disabled_rules) + [r for r in profile.disabled_rules if r not in config.disabled_rules]
    overrides = dict(config.severity_overrides)
    overrides.update(profile.severity_overrides)
    no_color = bool(args.global_no_color or args.no_color)

    if args.rule_id:
        meta = get_rule_meta(args.rule_id)
        if meta is None:
            custom_match = next((r for r in config.custom_rules if r.id == args.rule_id), None)
            if custom_match is not None:
                c_sev: Severity = custom_match.severity if custom_match.severity in {"low", "medium", "high"} else "medium"  # type: ignore[assignment]
                meta = RuleMeta(
                    id=custom_match.id,
                    category="custom",
                    default_severity=c_sev,
                    summary=custom_match.message,
                    example=custom_match.pattern,
                    languages=tuple(custom_match.languages),
                )
        if meta is None:
            print(f"error: Unknown rule '{args.rule_id}'.", file=sys.stderr)
            return 1
        if args.as_json:
            print(json.dumps(asdict(meta), indent=2))
        else:
            print(render_rule_detail(meta, no_color=no_color))
        return 0

    if args.as_json:
        payload = {
            "builtin": [asdict(r) for r in BUILTIN_RULES],
            "custom": [asdict(r) for r in config.custom_rules],
            "disabled": disabled,
            "severity_overrides": overrides,
        }
        print(json.dumps(payload, indent=2))
        return 0

    print(
        render_rules_list(
            BUILTIN_RULES,
            config.custom_rules,
            disabled,
            overrides,
            no_color=no_color,
        )
    )
    return 0


def _cmd_providers(args: argparse.Namespace) -> int:
    config = _prepare_config(Path.cwd())
    no_color = bool(args.global_no_color or args.no_color)
    ollama_url = config.base_url if config.provider == "ollama" else "http://127.0.0.1:11434"
    ollama_models = probe_ollama_models(ollama_url) if args.probe_ollama else []
    print(
        render_providers_list(
            list_providers(),
            config.provider,
            ollama_models,
            ollama_probed=bool(args.probe_ollama),
            ollama_url=ollama_url,
            no_color=no_color,
        )
    )
    return 0


def _cmd_hook(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    htype = args.hook_type
    if args.hook_action == "install":
        path = install_hook(cwd, hook_type=htype, fail_on=args.fail_on, force=args.force)
        print(f"Installed {htype} hook at {path} (--fail-on {args.fail_on})")
        return 0
    if args.hook_action == "uninstall":
        removed = uninstall_hook(cwd, hook_type=htype)
        print(f"Removed patchlens {htype} hook." if removed else f"No patchlens {htype} hook found.")
        return 0
    if args.hook_action == "status":
        st = hook_status(cwd, hook_type=htype)
        if st.installed:
            detail = f"installed (fail-on={st.fail_on})" if st.fail_on else "installed"
        elif st.exists:
            detail = f"not installed (existing custom {htype} hook present)"
        else:
            detail = "not installed"
        print(f"{st.hook_path}: {detail}")
        return 0
    return 1


def _cmd_doctor(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = load_config(cwd=cwd)
    no_color = bool(args.global_no_color or args.no_color)

    try:
        git_ver = get_git_version()
    except GitError as exc:
        git_ver = f"unavailable ({exc})"

    try:
        repo_root = get_repo_root(cwd)
        repo_root_str = str(repo_root)
        branch = get_current_branch(cwd)
        pc = hook_status(cwd, hook_type="pre-commit")
        pp = hook_status(cwd, hook_type="pre-push")
        pc_text = f"installed ({pc.fail_on})" if pc.installed else "off"
        pp_text = f"installed ({pp.fail_on})" if pp.installed else "off"
        hooks_text = f"pre-commit: {pc_text}, pre-push: {pp_text}"
        try:
            bpath = resolve_baseline_path(repo_root, config.baseline_file)
            baseline_text = f"{bpath.name} ({len(load_baseline(bpath))} entries)" if bpath.is_file() else "(none)"
        except ValueError as exc:
            baseline_text = f"invalid ({exc})"
        _, guides = discover_project_guides(repo_root, config.guide_files)
        guides_text = ", ".join(guides) if guides else "(none)"
    except GitError:
        repo_root_str = "(not inside a git repository)"
        branch = "-"
        hooks_text = "-"
        baseline_text = "-"
        guides_text = "-"

    store = HistoryStore(config.db_path)
    stats = store.get_stats()

    key_text = _mask_secret(config.api_key)
    if config.api_key_source:
        key_text = f"{key_text} (via {config.api_key_source})"

    info = {
        "patchlens": __version__,
        "python": platform.python_version(),
        "git": git_ver,
        "repo_root": repo_root_str,
        "branch": branch,
        "config_file": config.config_file or "(none, using defaults)",
        "ignore_file": config.ignore_file or "(none)",
        "guide_files": guides_text,
        "baseline": baseline_text,
        "provider": f"{config.provider} ({config.base_url})",
        "profile": config.profile,
        "model": config.model,
        "redaction": "enabled" if config.should_redact else "disabled",
        "api_key": key_text,
        "history_db": f"{store.db_path} ({stats.total_reviews} review(s))",
        "git_hooks": hooks_text,
    }
    print(render_doctor_report(info, no_color=no_color))
    return 0


def _cmd_setup(_args: argparse.Namespace) -> int:
    run_setup_wizard(Path.cwd())
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    dest = write_config_template(
        Path.cwd(),
        force=args.force,
        provider=args.provider,
        profile=args.profile,
    )
    print(f"Created {dest}")
    return 0


def _cmd_completions(args: argparse.Namespace) -> int:
    print(generate_completion(args.shell))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        if args.command is None:
            return _cmd_overview(Path.cwd())
        if args.command == "review":
            return _cmd_review(args)
        if args.command == "commit":
            return _cmd_commit(args)
        if args.command == "pr":
            return _cmd_pr(args)
        if args.command == "release":
            return _cmd_release(args)
        if args.command == "ui":
            return _cmd_ui(args)
        if args.command == "triage":
            return _cmd_triage(args)
        if args.command == "fix":
            return _cmd_fix(args)
        if args.command == "watch":
            return _cmd_watch(args)
        if args.command == "split":
            return _cmd_split(args)
        if args.command == "baseline":
            return _cmd_baseline(args)
        if args.command == "history":
            return _cmd_history(args)
        if args.command == "rules":
            return _cmd_rules(args)
        if args.command == "providers":
            return _cmd_providers(args)
        if args.command == "hook":
            return _cmd_hook(args)
        if args.command == "doctor":
            return _cmd_doctor(args)
        if args.command == "setup":
            return _cmd_setup(args)
        if args.command == "init":
            return _cmd_init(args)
        if args.command == "completions":
            return _cmd_completions(args)
        parser.print_help()
        return 1
    except (GitError, LLMError, ValueError, FileExistsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

"""Command-line interface for patchlens."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
from typing import Sequence

from patchlens import __version__
from patchlens.config import load_config, write_config_template
from patchlens.git_parser import (
    GitError,
    ParsedDiff,
    format_diff_for_prompt,
    get_commit_log,
    get_current_branch,
    get_git_diff,
    get_repo_root,
    parse_unified_diff,
)
from patchlens.heuristics import HeuristicReport, analyze_diff
from patchlens.llm_client import LLMClient, LLMError, LLMReviewResult
from patchlens.reporter import (
    ReviewBundle,
    compute_overall_risk,
    render_history_detail,
    render_history_list,
    render_report,
)
from patchlens.storage import HistoryStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="patchlens",
        description="Local-first git diff risk analyzer and Grok/OpenAI code review CLI.",
    )
    parser.add_argument("--version", action="version", version=f"patchlens {__version__}")
    parser.add_argument(
        "--no-color",
        dest="global_no_color",
        action="store_true",
        help="Disable ANSI color sequences in terminal output.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    review_p = subparsers.add_parser("review", help="Analyze a git diff locally and/or with an LLM.")
    target_group = review_p.add_mutually_exclusive_group()
    target_group.add_argument("--staged", action="store_true", help="Inspect staged changes (--cached).")
    target_group.add_argument("--range", dest="rev_range", help="Inspect a git revision range (e.g. main..HEAD).")
    review_p.add_argument("--offline", action="store_true", help="Run static heuristics only (no API calls).")
    review_p.add_argument(
        "--format",
        dest="fmt",
        choices=("text", "json", "markdown", "html"),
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
    review_p.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")
    review_p.add_argument("--model", help="Override configured model for this run.")
    review_p.add_argument("--no-save", action="store_true", help="Do not persist this review in SQLite history.")

    commit_p = subparsers.add_parser("commit", help="Generate a Conventional Commits message from the diff.")
    commit_p.add_argument("--staged", action="store_true", help="Use staged diff (default checks staged then working tree).")
    commit_p.add_argument("--apply", action="store_true", help="Commit staged changes immediately with the generated message.")
    commit_p.add_argument("--model", help="Override configured model for this run.")

    pr_p = subparsers.add_parser("pr", help="Generate a GitHub pull request description in Markdown.")
    pr_p.add_argument("--base", default="main", help="Base branch to compare against HEAD (default: main).")
    pr_p.add_argument("--output", help="Write the PR description to a file.")
    pr_p.add_argument("--model", help="Override configured model for this run.")

    history_p = subparsers.add_parser("history", help="List or inspect saved review history.")
    history_p.add_argument("--limit", type=int, default=20, help="Maximum number of entries to list (default: 20).")
    history_p.add_argument("--show", type=int, dest="show_id", help="Show full details for a saved review ID.")
    history_p.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")

    init_p = subparsers.add_parser("init", help="Create a starter .patchlens.json config file.")
    init_p.add_argument("--force", action="store_true", help="Overwrite an existing .patchlens.json.")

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


def _cmd_review(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = load_config(cwd=cwd)
    if args.model:
        config.model = args.model

    if not args.offline and not config.api_key:
        print(
            "error: No API key found. Set XAI_API_KEY (or GROK_API_KEY / OPENAI_API_KEY), "
            "or pass --offline to run static checks only.",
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
        max_chars=config.max_diff_chars,
    )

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
        )
        rendered = render_report(empty_bundle, fmt=args.fmt, no_color=bool(args.global_no_color or args.no_color))
        if args.output:
            _write_text_output(args.output, rendered)
            print(f"Report written to {args.output}", file=sys.stderr)
        else:
            print(rendered)
        return 0

    heuristics: HeuristicReport = analyze_diff(parsed)

    llm_review: LLMReviewResult | None = None
    if not args.offline and parsed.file_count > 0:
        prompt_diff, _ = format_diff_for_prompt(parsed, max_chars=config.max_diff_chars)
        client = LLMClient(config)
        llm_review = client.review_diff(prompt_diff, heuristics.findings, lang=config.lang)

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
            else f"Offline static scan: {heuristics.stats.get('total_findings', 0)} finding(s)"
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
    )

    rendered = render_report(bundle, fmt=args.fmt, no_color=bool(args.global_no_color or args.no_color))
    if args.output:
        _write_text_output(args.output, rendered)
        print(f"Report written to {args.output}", file=sys.stderr)
    else:
        print(rendered)

    return 2 if _should_fail(overall_risk, args.fail_on) else 0


def _cmd_commit(args: argparse.Namespace) -> int:
    cwd = Path.cwd()
    config = load_config(cwd=cwd)
    if args.model:
        config.model = args.model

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
        max_chars=config.max_diff_chars,
    )
    prompt_diff, _ = format_diff_for_prompt(parsed, max_chars=config.max_diff_chars)
    if not prompt_diff:
        prompt_diff = raw_diff[: config.max_diff_chars]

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
    config = load_config(cwd=cwd)
    if args.model:
        config.model = args.model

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

    commits = get_commit_log(repo_root, rev_range=rev_range, limit=30)
    parsed = parse_unified_diff(
        raw_diff,
        ignore_patterns=config.ignore_patterns,
        max_chars=config.max_diff_chars,
    )
    prompt_diff, _ = format_diff_for_prompt(parsed, max_chars=config.max_diff_chars)
    if not prompt_diff:
        prompt_diff = raw_diff[: config.max_diff_chars]

    client = LLMClient(config)
    description = client.generate_pr_description(
        prompt_diff,
        base_branch=args.base,
        commits=commits,
        lang=config.lang,
    )

    if args.output:
        _write_text_output(args.output, description)
        print(f"PR description written to {args.output}", file=sys.stderr)
    else:
        print(description)
    return 0


def _cmd_history(args: argparse.Namespace) -> int:
    config = load_config(cwd=Path.cwd())
    store = HistoryStore(config.db_path)

    no_color = bool(args.global_no_color or args.no_color)
    if args.show_id is not None:
        record = store.get_review(args.show_id)
        if record is None:
            print(f"error: Review #{args.show_id} not found.", file=sys.stderr)
            return 1
        print(render_history_detail(record, no_color=no_color))
        return 0

    records = store.list_reviews(limit=args.limit)
    print(render_history_list(records, no_color=no_color))
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    dest = write_config_template(Path.cwd(), force=args.force)
    print(f"Created {dest}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        if args.command == "review":
            return _cmd_review(args)
        if args.command == "commit":
            return _cmd_commit(args)
        if args.command == "pr":
            return _cmd_pr(args)
        if args.command == "history":
            return _cmd_history(args)
        if args.command == "init":
            return _cmd_init(args)
        parser.print_help()
        return 1
    except (GitError, LLMError, ValueError, FileExistsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

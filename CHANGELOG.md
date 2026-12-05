# Changelog

All notable changes to this project are documented in this file.

## [0.2.0] - 2026-12-06

### Added
- Split static checks into `patchlens/rules/` (`secrets`, `security`, `quality`, `size`, `custom`) while keeping `patchlens.heuristics` as a compatibility re-export.
- New rules: `high-entropy-secret` (Shannon entropy check on secret-like assignments), `unsafe-deserialization` (`pickle`/`marshal`/`yaml.load`), `sql-string-format`, `tls-verify-disabled`, `xss-sink`, `weak-hash`, `mutable-default-arg`, `broad-ignore`, and `missing-tests`.
- `.patchlensignore` discovery alongside `.patchlens.json`, plus `disabled_rules`, `severity_overrides`, and user-defined regex `custom_rules`.
- Inline suppressions via `# patchlens: ignore` and `# patchlens: ignore[rule-a, rule-b]`.
- `patchlens/metrics.py` for language churn breakdown, branch delta, and top changed-file hotspots.
- `patchlens/prompting.py` to prioritize risky/source files before `max_diff_chars` truncation and provide `--offline` fallbacks for `commit` and `pr`.
- SARIF 2.1.0 output (`--format sarif`) for GitHub Code Scanning integration.
- New CLI commands and flags: `rules`, `hook {install,uninstall,status}`, `doctor`, `review --min-severity`, `review --disable-rule`, and `history --branch/--risk/--stats/--delete/--prune`.

### Changed
- Improved `git_parser.py` path handling for octal-escaped non-ASCII filenames and file modes.
- Split monolithic test file into per-module test files under `tests/` with diff fixtures.

## [0.1.0] - 2026-12-06

### Added
- Initial release with zero runtime dependencies.
- Config loader (`.patchlens.json` + env vars), unified diff parser, offline heuristics, xAI Grok / OpenAI-compatible HTTP client with 429/5xx backoff, SQLite history store, and `text`/`json`/`markdown`/`html` reporters.

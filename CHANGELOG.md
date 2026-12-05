# Changelog

All notable changes to this project are documented in this file.

## [0.3.0] - 2026-12-06

### Added
- Provider presets (`xai`, `openai`, `ollama`, `lmstudio`, `openrouter`, `deepseek`, `groq`) in `patchlens/providers.py`, including local Ollama `/api/tags` probing (`patchlens providers --probe-ollama`), key-free localhost calls, and input token cost estimates.
- Review profiles (`balanced`, `no-nits`, `security`, `strict`, `quick`) plus custom profile inheritance in `.patchlens.json`, `--no-nits`, and `--min-confidence`.
- Pre-flight secret/PII redactor (`patchlens/redactor.py`) and `review --show-payload` / `--dry-run` preview.
- Structural AST signals (`patchlens/ast_signals.py`) detecting Python public signature changes, removed symbols, removed `test_*` functions, dependency manifest edits, and destructive SQL DDL (`DROP`/`TRUNCATE`).
- Repo-aware prompt enrichment (`patchlens/context_builder.py`) pulling enclosing Python signatures, surrounding context lines, and local project instruction files (`PATCHLENS.md`, `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `.github/copilot-instructions.md`).
- Baseline management (`patchlens baseline create/status/prune`), safe deterministic autofixer (`patchlens fix`), commit split advisor (`patchlens split`), changelog/release notes generator (`patchlens release`), continuous watcher (`patchlens watch`), interactive setup wizard (`patchlens setup`), and interactive finding triage (`patchlens triage`).
- Localhost browser diff & note review workbench (`patchlens ui`) backed by SQLite `review_notes` and `file_reviews` tables.
- Git `pre-push` hook support (`patchlens hook install --type pre-push`), GitHub Actions annotation format (`--format github`), shell completions (`patchlens completions {bash,zsh,powershell}`), and bare `patchlens` repository status summary.

### Changed
- Upgraded `doctor` output to show active provider, profile, redaction state, discovered guide files, baseline status, and both git hooks.

## [0.2.0] - 2026-12-06

### Added
- Modular `patchlens/rules/` package, inline `# patchlens: ignore` suppressions, `.patchlensignore`, custom regex rules, `patchlens/metrics.py`, `patchlens/prompting.py`, `patchlens/hooks.py`, SARIF 2.1.0 output, and `rules`/`hook`/`doctor` commands.

## [0.1.0] - 2026-12-06

### Added
- Initial release with zero runtime dependencies.

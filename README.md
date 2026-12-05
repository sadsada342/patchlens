# patchlens

`patchlens` is a local-first Git diff guardian, reviewer, and commit/release workbench built purely on the Python 3.10+ standard library.

It scans diffs offline for leaked credentials, unsafe code, and breaking API/schema changes; lets you inspect patches in a local browser UI (`patchlens ui`) or triage interactively (`patchlens triage`); and optionally routes redacted, context-enriched diffs to local Ollama/LM Studio models or xAI Grok / OpenAI-compatible APIs without nagging style nits.

## Why zero dependencies

A tool sitting inside `pre-commit` hooks, `pre-push` checks, and CI shouldn't break over virtualenv state or third-party transitive packages. Everything runs on Python's stdlib (`ast`, `http.server`, `sqlite3`, `subprocess`, `urllib.request`).

## Install

Requires Python 3.10+ and `git`.

```bash
git clone https://github.com/sadsada342/patchlens.git
cd patchlens
pip install -e .
```

Or run directly from a checkout without installing:

```bash
python -m patchlens --help
```

## Quick start

Run the 4-step setup wizard (writes `.patchlens.json` without storing keys):

```bash
patchlens setup
```

Check staged changes locally (exit code `2` on `HIGH` risk):

```bash
patchlens review --staged --offline --fail-on high
```

Preview the exact redacted payload and estimated token cost before sending anything to a remote API:

```bash
patchlens review --staged --show-payload
```

Run an online review with zero style nits using Grok or local Ollama:

```bash
export XAI_API_KEY="xai-..."
patchlens review --range main..HEAD --profile no-nits

# Or run 100% locally via Ollama (no API key needed)
patchlens review --staged --provider ollama
```

Open the local browser diff workbench (binds to `127.0.0.1` only):

```bash
patchlens ui
```

Interactively ignore, baseline, or fix findings from the terminal:

```bash
patchlens triage
```

## Key capabilities

- **Local-first safety**: `review --offline`, `fix`, `triage`, `baseline`, `split`, `watch`, `ui`, `commit --offline`, `pr --offline`, and `release --offline` all run without network access.
- **Pre-flight secret redaction**: automatically masks PEM private keys, API tokens, JWTs, DB connection passwords, and custom patterns before sending diffs to remote providers (`--show-payload` lets you verify first).
- **Zero-nit review profiles**: built-in `balanced`, `no-nits`, `security`, `strict`, and `quick` profiles plus `--min-confidence` and `--no-nits`.
- **Repo-aware context & AST signals**: flags Python public signature changes, removed symbols, removed tests, dependency manifest edits, and destructive SQL (`DROP`/`TRUNCATE`), and pulls `PATCHLENS.md` / `AGENTS.md` / `CLAUDE.md` / `.cursorrules` into LLM prompts.
- **Multi-provider presets**: `xai`, `openai`, `ollama`, `lmstudio`, `openrouter`, `deepseek`, `groq`.
- **Output formats**: ANSI `text`, `json`, `markdown`, standalone `html`, `sarif` (2.1.0), and `github` workflow annotations.

## Configuration

`patchlens` walks upward from the current directory looking for `.patchlens.json` and `.patchlensignore`, stopping at `.git`. Environment variables override file values.

| Environment variable | Overrides | Default |
| --- | --- | --- |
| `PATCHLENS_PROVIDER` | `provider` | `xai` |
| `PATCHLENS_PROFILE` | `profile` | `balanced` |
| `XAI_API_KEY`, `GROK_API_KEY`, `OPENAI_API_KEY` | `api_key` (or provider-specific env var) | `""` |
| `PATCHLENS_BASE_URL` | `base_url` | `https://api.x.ai/v1` |
| `PATCHLENS_MODEL` | `model` | `grok-3-mini` |
| `PATCHLENS_LANG` | `lang` | `en` |
| `PATCHLENS_DB` | `db_path` | `~/.patchlens/history.db` |

See [examples/patchlens.json](examples/patchlens.json) for custom rules, redaction patterns, severity overrides, and profiles.

## Command overview

```text
patchlens                          Show local repo status and quick commands
patchlens review   [options]       Scan diff statically and/or via LLM
patchlens ui       [options]       Launch localhost browser diff & note workbench
patchlens triage   [options]       Interactively ignore, baseline, or fix findings
patchlens fix      [--apply]       Preview or apply safe deterministic fixes
patchlens watch    [options]       Watch working tree / staged changes continuously
patchlens split    [--staged]      Suggest clean Conventional Commit splits
patchlens baseline {create|status|prune}
patchlens commit   [--staged] [--offline] [--apply]
patchlens pr       [--base main] [--offline] [--output FILE]
patchlens release  [--from TAG] [--version VER] [--offline]
patchlens history  [--branch B] [--risk R] [--stats] [--show ID] [--delete ID] [--prune N]
patchlens rules    [--show ID] [--json]
patchlens providers [--probe-ollama]
patchlens hook     {install|uninstall|status} [--type pre-commit|pre-push]
patchlens doctor
patchlens setup
patchlens init     [--provider P] [--profile P] [--force]
patchlens completions {bash|zsh|powershell}
```

## Architecture

```text
git diff ──▶ git_parser.py ──▶ metrics.py / ast_signals.py ──▶ rules/ ──▶ baseline.py
                  │                                                  │
                  ▼                                                  ▼
          context_builder.py ──▶ redactor.py ──▶ llm_client.py   reporter.py / webui.py
                                                       │             │
                                                       └────▶ storage.py (~/.patchlens/history.db)
```

Detailed guides:

- Providers, Ollama setup, and secret redaction: [docs/providers.md](docs/providers.md)
- Browser UI, interactive triage, baseline, autofix, and split advisor: [docs/webui-and-triage.md](docs/webui-and-triage.md)
- Static rules and inline suppressions: [docs/rules.md](docs/rules.md)
- Git hooks, exit codes, and GitHub SARIF/annotations: [docs/ci-integration.md](docs/ci-integration.md)
- Release history: [CHANGELOG.md](CHANGELOG.md)

## Limitations

Static checks inspect unified diff hunks, and AST structural diffing currently parses Python files only. Cross-file taint tracking and full-program type checking belong in dedicated SAST tools or language compilers; `patchlens` is built to catch common footguns quickly before commit or PR review.

## Tests

```bash
python -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).

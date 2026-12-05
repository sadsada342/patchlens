# patchlens

`patchlens` is a local-first Git diff risk analyzer and code review CLI written purely with the Python standard library. It catches common footguns offline before code leaves your machine, and optionally sends diffs to xAI Grok or any OpenAI-compatible `/chat/completions` endpoint for deeper review, commit messages, and PR summaries.

## Features

- Zero runtime dependencies (Python 3.10+ stdlib only)
- Unified diff parser with language detection, ignore globs (`*.lock`, `*.min.js`, `dist/*`), and character truncation
- Offline static checks for leaked keys/tokens, hardcoded passwords, `eval`/`exec`, `subprocess(..., shell=True)`, leftover `breakpoint()`/`pdb`/`debugger`, `console.log`, bare `except:`, `TODO`/`FIXME`, and oversized diffs
- xAI Grok and OpenAI-compatible `/chat/completions` client with exponential backoff on HTTP 429 and 5xx responses
- Output formats: ANSI terminal text (`--no-color`), JSON, Markdown, and standalone HTML
- Local review history stored in SQLite (`~/.patchlens/history.db`, overridable via `PATCHLENS_DB`)

## Installation

Requires Python 3.10 or newer and `git`.

```bash
git clone https://github.com/sadsada342/patchlens.git
cd patchlens
pip install -e .
```

You can also run it directly from the repository root without installing:

```bash
python -m patchlens --help
```

## Configuration

`patchlens` reads `.patchlens.json` from the current directory (walking up to the `.git` root) and lets environment variables override file settings.

Generate a starter config file:

```bash
patchlens init
```

### API Key and Endpoint

Default endpoint is `https://api.x.ai/v1` with model `grok-3-mini`.

```bash
# Linux / macOS
export XAI_API_KEY="xai-..."

# PowerShell
$env:XAI_API_KEY = "xai-..."
```

Supported environment variables (in priority order where applicable):

| Variable | Purpose | Default |
| --- | --- | --- |
| `XAI_API_KEY`, `GROK_API_KEY`, `OPENAI_API_KEY` | Bearer token for API requests | `""` |
| `PATCHLENS_BASE_URL` | OpenAI-compatible API base URL | `https://api.x.ai/v1` |
| `PATCHLENS_MODEL` | Model name | `grok-3-mini` |
| `PATCHLENS_LANG` | Response language for LLM output | `en` |
| `PATCHLENS_DB` | Path to SQLite history database | `~/.patchlens/history.db` |

## CLI Usage

Run offline static checks on staged changes (useful in pre-commit hooks or CI):

```bash
patchlens review --staged --offline --fail-on high
```

Review a branch range with Grok and write a standalone HTML report:

```bash
patchlens review --range main..HEAD --format html --output review.html
```

Review working tree changes as JSON without color or history persistence:

```bash
patchlens review --offline --format json --no-save
```

Generate a Conventional Commits message and commit staged changes:

```bash
patchlens commit --staged
patchlens commit --apply
```

Generate a Markdown pull request description against `main`:

```bash
patchlens pr --base main --output PR_BODY.md
```

Inspect past reviews stored in SQLite:

```bash
patchlens history --limit 10
patchlens history --show 1
```

## Architecture

```text
git diff ──▶ git_parser.py ──▶ heuristics.py ──┐
                  │                            ├──▶ reporter.py ──▶ text / json / md / html
                  └──▶ llm_client.py ──────────┤
                                               └──▶ storage.py (~/.patchlens/history.db)
```

- `patchlens/config.py`: `.patchlens.json` discovery, config loading, and `init` template writer
- `patchlens/git_parser.py`: `git` subprocess wrapper, unified diff parser, ignore rules, and prompt formatting
- `patchlens/heuristics.py`: offline static rule engine and overall risk calculation (`LOW` / `MEDIUM` / `HIGH`)
- `patchlens/llm_client.py`: `urllib.request` client for `/chat/completions` with retry/backoff
- `patchlens/storage.py`: SQLite review history persistence and lookup
- `patchlens/reporter.py`: terminal, JSON, Markdown, and HTML formatters
- `patchlens/cli.py`: `argparse` subcommands and exit-code handling

## Running Tests

```bash
python -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).

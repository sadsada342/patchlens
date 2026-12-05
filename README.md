# patchlens

`patchlens` is a local-first Git diff risk scanner and code review CLI built on the Python 3.10+ standard library.

It runs static checks locally before anything leaves your machine, computes diff churn and branch hotspots, and optionally sends prioritized hunks to xAI Grok or any OpenAI-compatible `/chat/completions` endpoint for deeper review, commit messages, and PR drafts.

## Why zero dependencies

A tool that sits in `pre-commit` hooks and CI pipelines shouldn't break because a transitive dependency updated or a virtualenv wasn't activated. `patchlens` uses `subprocess`, `urllib.request`, `sqlite3`, and `argparse` only.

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

Check staged changes locally (exit code `2` if risk is `HIGH`):

```bash
patchlens review --staged --offline --fail-on high
```

Install the local pre-commit hook:

```bash
patchlens hook install --fail-on high
```

Run an AI-assisted review against `main` using Grok:

```bash
export XAI_API_KEY="xai-..."
patchlens review --range main..HEAD --format markdown
```

## Configuration

`patchlens` walks upward from the working directory looking for `.patchlens.json` and `.patchlensignore`, stopping at the `.git` root. Environment variables always win over file values.

Create a starter config:

```bash
patchlens init
```

| Environment variable | Overrides | Default |
| --- | --- | --- |
| `XAI_API_KEY`, `GROK_API_KEY`, `OPENAI_API_KEY` | `api_key` (checked in this order) | `""` |
| `PATCHLENS_BASE_URL` | `base_url` | `https://api.x.ai/v1` |
| `PATCHLENS_MODEL` | `model` | `grok-3-mini` |
| `PATCHLENS_LANG` | `lang` | `en` |
| `PATCHLENS_DB` | `db_path` | `~/.patchlens/history.db` |

See [examples/patchlens.json](examples/patchlens.json) for custom regex rules, severity overrides, and disabled rules.

## Commands

```text
patchlens review [--staged | --range REV] [--offline] [--format text|json|markdown|html|sarif]
                 [--output FILE] [--fail-on medium|high] [--min-severity low|medium|high]
                 [--disable-rule RULE_ID] [--no-color] [--model MODEL] [--no-save]

patchlens commit [--staged] [--offline] [--apply] [--model MODEL]
patchlens pr     [--base main] [--offline] [--output FILE] [--model MODEL]
patchlens history [--limit N] [--branch NAME] [--risk low|medium|high] [--stats]
                  [--show ID] [--delete ID] [--prune KEEP]
patchlens rules  [--show RULE_ID] [--json]
patchlens hook   {install [--fail-on medium|high] [--force] | uninstall | status}
patchlens doctor
patchlens init   [--force]
```

## Inline suppressions

Skip a specific line when a match is intentional:

```python
legacy_token = load_fixture()  # patchlens: ignore[secret-key]
```

Or suppress all rules on that line with `# patchlens: ignore` (or `// patchlens: ignore` in JS/TS/Go/C-style files).

## Architecture

```text
git diff ──▶ git_parser.py ──▶ metrics.py ──┐
                  │                         ├──▶ rules/ ──▶ reporter.py (text/json/md/html/sarif)
                  └──▶ prompting.py ────────┼──▶ llm_client.py (/chat/completions)
                                            └──▶ storage.py (~/.patchlens/history.db)
```

More details:

- Built-in and custom rules: [docs/rules.md](docs/rules.md)
- CI exit codes and GitHub SARIF upload: [docs/ci-integration.md](docs/ci-integration.md)
- Release notes: [CHANGELOG.md](CHANGELOG.md)

## Limitations

Static checks operate on unified diff hunks, not a full-program AST or cross-file taint graph. That keeps runs fast on large repos, at the cost of missing vulnerabilities that require whole-file context or span unchanged lines. Use `--offline` as a fast sanity check, not a replacement for dedicated SAST or dependency scanners.

## Tests

```bash
python -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).

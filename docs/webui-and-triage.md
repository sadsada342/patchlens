# Local Workbench, Triage, Baseline, and Utilities

## Browser review UI

Start a local-only HTTP workbench on `127.0.0.1:8765`:

```bash
patchlens ui
patchlens ui --staged --port 9000 --no-open
```

The UI shows:
- Changed files sidebar with review checkboxes (persisted in SQLite)
- Structural AST/dependency/migration signals
- Line-numbered unified diff hunks with inline static findings
- Local file/line notes saved to `~/.patchlens/history.db`
- One-click rescan, severity filtering, light/dark theme toggle, and Markdown/SARIF export

## Interactive finding triage

Walk through findings from the terminal and handle each one directly:

```bash
patchlens triage --staged
```

Actions per finding:
- `[f]ix`: apply safe deterministic fix (shown only when available)
- `[i]gnore`: append `# patchlens: ignore[rule-id]` (or `// patchlens: ignore[rule-id]`) to that exact source line
- `[b]aseline`: store the finding fingerprint in `.patchlens-baseline.json`
- `[d]isable`: add the rule ID to `disabled_rules` in `.patchlens.json`
- `[s]kip` / `[q]uit`

## Safe auto-fixes

Preview deterministic patches before modifying files:

```bash
patchlens fix
patchlens fix --apply
```

Currently supported safe fixes:
- Removing standalone `breakpoint()`, `pdb.set_trace()`, `ipdb.set_trace()`, and `debugger;` lines
- Rewriting `yaml.load(x)` (without an explicit `Loader=`) to `yaml.safe_load(x)`
- Narrowing bare `except:` to `except Exception:`

## Baselines for legacy findings

Ignore pre-existing findings by snippet fingerprint (survives line shifts):

```bash
patchlens baseline create
patchlens baseline status
patchlens baseline prune
```

## Commit split advisor

When a working tree mixes unrelated changes (docs, CI, tests, multiple modules):

```bash
patchlens split
```

Outputs grouped `git add ... && git commit -m "..."` commands, pairing `test_*.py` / `*_test.*` files with their matching module.

## Watch mode & release notes

Monitor edits continuously while coding:

```bash
patchlens watch --interval 1.5
```

Draft changelog / release notes from tags and Conventional Commits:

```bash
patchlens release --offline --version v0.3.0
patchlens release --from v0.2.0 --version v0.3.0 --output RELEASE_NOTES.md
```

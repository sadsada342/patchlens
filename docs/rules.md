# Static Rules Reference

`patchlens` checks added lines (`+`) in unified diff hunks. All rules run locally with zero network calls.

Run `patchlens rules` to see active status and severity overrides for the current repository.

## Built-in rules

| ID | Category | Default | Description |
| --- | --- | --- | --- |
| `secret-key` | secrets | high | Private key blocks, provider tokens (`xai-`, `sk-`, `ghp_`, `AKIA`, etc.), JWTs, and key assignments |
| `high-entropy-secret` | secrets | medium | High-entropy literals assigned to secret-like variables |
| `hardcoded-password` | secrets | high | Non-placeholder password literal assignments |
| `dangerous-eval` | security | high | `eval()` or `exec()` calls |
| `subprocess-shell-true` | security | high | `subprocess.*(..., shell=True)` (single-line or multiline) and `os.system()` |
| `unsafe-deserialization` | security | high | `pickle`/`marshal` loads or `yaml.load()` without `SafeLoader` |
| `sql-string-format` | security | high | SQL strings built via f-strings, `%`, `.format()`, or `+` inside `.execute()` |
| `tls-verify-disabled` | security | high | `verify=False`, `ssl._create_unverified_context`, or `NODE_TLS_REJECT_UNAUTHORIZED=0` |
| `xss-sink` | security | medium | `innerHTML =`, `dangerouslySetInnerHTML`, or `document.write()` |
| `weak-hash` | security | medium | `hashlib.md5()` / `hashlib.sha1()` without `usedforsecurity=False` |
| `debug-breakpoint` | quality | medium | `breakpoint()`, `pdb.set_trace()`, `ipdb.set_trace()`, or JS `debugger;` |
| `console-log` | quality | low | `console.log()` calls |
| `bare-except` | quality | medium | Python `except:` without an exception class |
| `mutable-default-arg` | quality | medium | Python function defaults using `[]` or `{}` |
| `todo-fixme` | quality | low | Newly added `TODO`, `FIXME`, `HACK`, or `XXX` notes |
| `broad-ignore` | quality | low | Bare `# noqa`, `# type: ignore` without error code, or `// @ts-ignore` |
| `large-diff` | size | medium/high | Single file or total diff churn above configured thresholds |
| `missing-tests` | size | low | 100+ source lines added with zero test files modified |

## Risk scoring

Overall risk (`LOW`, `MEDIUM`, `HIGH`) combines findings from static rules and (when online) LLM review comments:

- `HIGH`: at least 1 `high` finding, or 3+ `medium` findings
- `MEDIUM`: at least 1 `medium` finding, or 5+ `low` findings
- `LOW`: everything else

## Inline suppressions

Suppress a finding on a single added line:

```python
raw = yaml.load(fixture, Loader=Loader)  # patchlens: ignore[unsafe-deserialization]
```

Multiple rule IDs can be comma-separated (`# patchlens: ignore[rule-a, rule-b]`), or omit the brackets (`# patchlens: ignore`) to silence all rules on that line. `// patchlens: ignore` works for C-style languages.

To insert inline comments or add findings to `.patchlens-baseline.json` interactively, run `patchlens triage`.

## Custom regex rules

Add project-specific rules in `.patchlens.json`:

```json
{
  "custom_rules": [
    {
      "id": "no-print-in-app",
      "pattern": "\\bprint\\s*\\(",
      "severity": "low",
      "message": "Use the module logger instead of print().",
      "suggestion": "Replace print() with logger.info().",
      "languages": ["python"],
      "paths": ["src/*"]
    }
  ]
}
```

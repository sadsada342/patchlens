# CI and Hook Integration

## Exit codes

`patchlens review` uses three exit codes so pipelines can distinguish tool errors from risk-gate failures:

| Exit code | Meaning |
| --- | --- |
| `0` | Review completed and risk is below `--fail-on` (or `--fail-on` was not set) |
| `1` | CLI usage error, git failure, missing API key in online mode, or API request error |
| `2` | Overall risk met or exceeded `--fail-on` (`medium` or `high`) |

## Local pre-commit hook

Install into `.git/hooks/pre-commit`:

```bash
patchlens hook install --fail-on high
```

If `.git/hooks/pre-commit` already exists, `patchlens` appends a fenced block (`# >>> patchlens pre-commit >>>` ... `# <<< patchlens pre-commit <<<`) and leaves your existing commands intact. Running `patchlens hook uninstall` removes only that block.

## GitHub Actions (SARIF)

Generate SARIF 2.1.0 output for a pull request diff and upload it to GitHub Code Scanning:

```yaml
- name: Run patchlens static scan
  run: |
    python -m patchlens review \
      --range origin/${{ github.base_ref }}..HEAD \
      --offline \
      --no-save \
      --format sarif \
      --output patchlens.sarif

- name: Upload SARIF
  uses: github/codeql-action/upload-sarif@v3
  with:
    sarif_file: patchlens.sarif
```

See [examples/github-actions-sarif.yml](../examples/github-actions-sarif.yml) for a full workflow file.

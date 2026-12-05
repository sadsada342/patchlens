# CI and Hook Integration

## Exit codes

`patchlens review` uses three exit codes so pipelines can distinguish tool errors from risk-gate failures:

| Exit code | Meaning |
| --- | --- |
| `0` | Review completed and risk is below `--fail-on` (or `--fail-on` was not set) |
| `1` | CLI usage error, git failure, missing API key in online mode, or API request error |
| `2` | Overall risk met or exceeded `--fail-on` (`medium` or `high`) |

## Local git hooks (`pre-commit` and `pre-push`)

Install into `.git/hooks/pre-commit` or `.git/hooks/pre-push`:

```bash
patchlens hook install --type pre-commit --fail-on high
patchlens hook install --type pre-push --fail-on medium
patchlens hook status --type pre-push
```

Existing custom hook files are preserved: `patchlens` appends a fenced block (`# >>> patchlens pre-commit >>>` ... `# <<< patchlens pre-commit <<<`) and `patchlens hook uninstall` removes only that block.

## GitHub Actions annotations (`--format github`)

Emit inline PR diff annotations without uploading a SARIF file:

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0

- name: Install patchlens
  run: pip install --no-deps git+https://github.com/sadsada342/patchlens.git

- name: Annotate PR diff with patchlens
  env:
    BASE_REF: ${{ github.base_ref }}
  run: |
    patchlens review \
      --range "origin/${BASE_REF}...HEAD" \
      --offline \
      --no-save \
      --format github \
      --fail-on high
```

## GitHub Actions (SARIF)

Generate SARIF 2.1.0 output for a pull request diff and upload it to GitHub Code Scanning:

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0

- name: Install patchlens
  run: pip install --no-deps git+https://github.com/sadsada342/patchlens.git

- name: Run patchlens static scan
  env:
    BASE_REF: ${{ github.base_ref }}
  run: |
    patchlens review \
      --range "origin/${BASE_REF}...HEAD" \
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

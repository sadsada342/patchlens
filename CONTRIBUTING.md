# Contributing

Thanks for taking the time to look at `patchlens`.

## Setup

Python 3.10+ and `git` are all you need. No external packages are required to run the code or tests.

```bash
git clone https://github.com/sadsada342/patchlens.git
cd patchlens
python -m unittest discover -s tests -v
```

## Rules for changes

- Keep `dependencies = []` in `pyproject.toml`. Standard library only.
- Test on Windows paths as well as POSIX paths where file paths or `subprocess` encodings are involved.
- If you add a static rule under `patchlens/rules/`, register its `RuleMeta` in the module's `RULES` tuple so `patchlens rules` and SARIF output pick it up automatically, and add both a positive match test and a false-positive guard test in `tests/test_rules.py`.
- Update `docs/rules.md` when adding or renaming rule IDs.

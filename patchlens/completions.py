from __future__ import annotations

from typing import Literal

ShellType = Literal["bash", "zsh", "powershell"]

_SUBCOMMAND_FLAGS: dict[str, str] = {
    "review": (
        "--staged --range --offline --format --output --fail-on --min-severity "
        "--min-confidence --no-nits --disable-rule --provider --profile --model "
        "--redact --no-redact --show-payload --dry-run --baseline --context --no-context "
        "--no-save --no-color"
    ),
    "commit": "--staged --apply --offline --provider --model",
    "pr": "--base --output --offline --provider --model",
    "release": "--from --to --version --offline --output --provider --model",
    "ui": "--staged --range --host --port --profile --no-open --allow-remote",
    "triage": "--staged --range --profile --no-baseline",
    "fix": "--staged --apply --profile",
    "watch": "--staged --interval --profile",
    "split": "--staged --no-color",
    "baseline": "create status prune --staged --range --profile",
    "history": "--limit --show --branch --risk --stats --delete --prune --no-color",
    "rules": "--show --json --no-color",
    "providers": "--probe-ollama --no-color",
    "hook": "install uninstall status --type --fail-on --force",
    "doctor": "--no-color",
    "setup": "--help",
    "init": "--force --provider --profile",
    "completions": "bash zsh powershell",
}


def generate_completion(shell: ShellType) -> str:
    cmds = " ".join(_SUBCOMMAND_FLAGS)

    if shell == "bash":
        cases = "\n".join(
            f'        {cmd})\n            COMPREPLY=( $(compgen -W "{flags}" -- "$cur") )\n            return 0\n            ;;'
            for cmd, flags in _SUBCOMMAND_FLAGS.items()
        )
        return f"""_patchlens_complete() {{
    local cur
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    if [[ ${{COMP_CWORD}} -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "{cmds}" -- "$cur") )
        return 0
    fi
    case "${{COMP_WORDS[1]}}" in
{cases}
    esac
}}
complete -F _patchlens_complete patchlens
"""

    if shell == "zsh":
        cases = "\n".join(
            f"        {cmd})\n            _values 'flags' -- {flags}\n            ;;"
            for cmd, flags in _SUBCOMMAND_FLAGS.items()
        )
        return f"""#compdef patchlens

_patchlens() {{
    local -a subcmds
    subcmds=({cmds})
    if (( CURRENT == 2 )); then
        _describe 'command' subcmds
        return
    fi
    case "$words[2]" in
{cases}
    esac
}}
compdef _patchlens patchlens
"""

    if shell == "powershell":
        quoted = ", ".join(f"'{c}'" for c in _SUBCOMMAND_FLAGS)
        return f"""Register-ArgumentCompleter -Native -CommandName patchlens -ScriptBlock {{
    param($wordToComplete, $commandAst, $cursorPosition)
    $subcmds = @({quoted})
    $tokens = $commandAst.ToString().Split(' ', [System.StringSplitOptions]::RemoveEmptyEntries)
    if ($tokens.Count -le 2) {{
        $subcmds | Where-Object {{ $_ -like "$wordToComplete*" }} | ForEach-Object {{
            [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_)
        }}
    }}
}}
"""

    raise ValueError(f"unsupported shell '{shell}' (expected bash, zsh, or powershell)")

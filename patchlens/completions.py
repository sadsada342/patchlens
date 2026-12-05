from __future__ import annotations

from typing import Literal

ShellType = Literal["bash", "zsh", "powershell"]

_SUBCOMMANDS = (
    "review",
    "commit",
    "pr",
    "release",
    "ui",
    "triage",
    "fix",
    "watch",
    "split",
    "baseline",
    "history",
    "rules",
    "providers",
    "hook",
    "doctor",
    "setup",
    "init",
    "completions",
)

_REVIEW_FLAGS = (
    "--staged --range --offline --format --output --fail-on --min-severity "
    "--min-confidence --no-nits --disable-rule --provider --profile --model "
    "--redact --no-redact --show-payload --dry-run --baseline --context --no-context "
    "--no-save --no-color"
)


def generate_completion(shell: ShellType) -> str:
    cmds = " ".join(_SUBCOMMANDS)
    if shell == "bash":
        return f"""_patchlens_complete() {{
    local cur prev
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    if [[ ${{COMP_CWORD}} -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "{cmds}" -- "$cur") )
        return 0
    fi
    case "${{COMP_WORDS[1]}}" in
        review)
            COMPREPLY=( $(compgen -W "{_REVIEW_FLAGS}" -- "$cur") )
            return 0
            ;;
        hook)
            COMPREPLY=( $(compgen -W "install uninstall status --type --fail-on --force" -- "$cur") )
            return 0
            ;;
        baseline)
            COMPREPLY=( $(compgen -W "create status prune --staged --range" -- "$cur") )
            return 0
            ;;
        completions)
            COMPREPLY=( $(compgen -W "bash zsh powershell" -- "$cur") )
            return 0
            ;;
    esac
}}
complete -F _patchlens_complete patchlens
"""

    if shell == "zsh":
        return f"""#compdef patchlens

_patchlens() {{
    local -a subcmds
    subcmds=({cmds})
    if (( CURRENT == 2 )); then
        _describe 'command' subcmds
        return
    fi
    case "$words[2]" in
        review)
            _values 'flags' {_REVIEW_FLAGS}
            ;;
        hook)
            _values 'action' install uninstall status --type --fail-on --force
            ;;
        baseline)
            _values 'action' create status prune --staged --range
            ;;
        completions)
            _values 'shell' bash zsh powershell
            ;;
    esac
}}
compdef _patchlens patchlens
"""

    if shell == "powershell":
        quoted = ", ".join(f"'{c}'" for c in _SUBCOMMANDS)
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

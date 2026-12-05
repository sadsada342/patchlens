# Providers, Local Models, and Redaction

## Built-in provider presets

Run `patchlens providers` to list endpoints and default models:

| Provider | Endpoint | Default model | Key env var |
| --- | --- | --- | --- |
| `xai` | `https://api.x.ai/v1` | `grok-3-mini` | `XAI_API_KEY` or `GROK_API_KEY` |
| `openai` | `https://api.openai.com/v1` | `gpt-4o-mini` | `OPENAI_API_KEY` |
| `ollama` | `http://127.0.0.1:11434/v1` | `qwen2.5-coder:7b` | (none required) |
| `lmstudio` | `http://127.0.0.1:1234/v1` | `local-model` | (none required) |
| `openrouter` | `https://openrouter.ai/api/v1` | `x-ai/grok-3-mini` | `OPENROUTER_API_KEY` |
| `deepseek` | `https://api.deepseek.com/v1` | `deepseek-chat` | `DEEPSEEK_API_KEY` |
| `groq` | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` | `GROQ_API_KEY` |

Switch per run or initialize `.patchlens.json` for a specific preset:

```bash
patchlens review --staged --provider ollama --model qwen2.5-coder:14b
patchlens init --provider ollama --profile no-nits
```

Check locally running Ollama models:

```bash
patchlens providers --probe-ollama
```

## Pre-flight secret redaction

When sending diffs to a non-localhost endpoint, `patchlens` masks sensitive values automatically before building the HTTP payload:

- PEM private key blocks (`[REDACTED:PRIVATE_KEY#1]`)
- Known provider API tokens (`xai-`, `sk-`, `ghp_`, `AKIA`, `AIza`, `xoxb-`, etc.)
- JWTs (`[REDACTED:JWT#1]`)
- Database connection string passwords (`postgres://user:[REDACTED:DB_PASS#1]@host/db`)
- Hardcoded password/secret literal assignments (obvious placeholders like `changeme` are left intact)
- Custom regex rules configured in `redact_patterns` (and optional emails via `redact_emails: true`)

Inspect what will be sent without making an API call:

```bash
patchlens review --staged --show-payload
```

To force redaction on localhost too, pass `--redact` (or set `"redact_secrets": true` in `.patchlens.json`).

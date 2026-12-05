# patchlens

English | [繁體中文說明](#繁體中文說明)

`patchlens` is a local-first Git diff guardian, reviewer, and commit/release workbench built purely on the Python 3.10+ standard library.

It scans diffs offline for leaked credentials, unsafe code, and breaking API/schema changes; lets you inspect patches in a local browser UI (`patchlens ui`) or triage interactively (`patchlens triage`); and optionally routes redacted, context-enriched diffs to local Ollama/LM Studio models or xAI Grok / OpenAI-compatible APIs without nagging style nits.

## Why zero dependencies

A tool sitting inside `pre-commit` hooks, `pre-push` checks, and CI shouldn't break over virtualenv state or third-party transitive packages. Everything runs on Python's stdlib (`ast`, `http.server`, `sqlite3`, `subprocess`, `urllib.request`).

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

Run the 4-step setup wizard (writes `.patchlens.json` without storing keys):

```bash
patchlens setup
```

Check staged changes locally (exit code `2` on `HIGH` risk):

```bash
patchlens review --staged --offline --fail-on high
```

Preview the exact redacted payload and estimated token cost before sending anything to a remote API:

```bash
patchlens review --staged --show-payload
```

Run an online review with zero style nits using Grok or local Ollama:

```bash
export XAI_API_KEY="xai-..."
patchlens review --range main..HEAD --profile no-nits

# Or run 100% locally via Ollama (no API key needed)
patchlens review --staged --provider ollama
```

Open the local browser diff workbench (binds to `127.0.0.1` only):

```bash
patchlens ui
```

Interactively ignore, baseline, or fix findings from the terminal:

```bash
patchlens triage
```

## Key capabilities

- **Local-first safety**: `review --offline`, `fix`, `triage`, `baseline`, `split`, `watch`, `ui`, `commit --offline`, `pr --offline`, and `release --offline` all run without network access.
- **Pre-flight secret redaction**: automatically masks PEM private keys, API tokens, JWTs, DB connection passwords, and custom patterns before sending diffs to remote providers (`--show-payload` lets you verify first).
- **Zero-nit review profiles**: built-in `balanced`, `no-nits`, `security`, `strict`, and `quick` profiles plus `--min-confidence` and `--no-nits`.
- **Repo-aware context & AST signals**: flags Python public signature changes, removed symbols, removed tests, dependency manifest edits, and destructive SQL (`DROP`/`TRUNCATE`), and pulls `PATCHLENS.md` / `AGENTS.md` / `CLAUDE.md` / `.cursorrules` into LLM prompts.
- **Multi-provider presets**: `xai`, `openai`, `ollama`, `lmstudio`, `openrouter`, `deepseek`, `groq`.
- **Output formats**: ANSI `text`, `json`, `markdown`, standalone `html`, `sarif` (2.1.0), and `github` workflow annotations.

## Configuration

`patchlens` walks upward from the current directory looking for `.patchlens.json` and `.patchlensignore`, stopping at `.git`. Environment variables override file values.

| Environment variable | Overrides | Default |
| --- | --- | --- |
| `PATCHLENS_PROVIDER` | `provider` | `xai` |
| `PATCHLENS_PROFILE` | `profile` | `balanced` |
| `XAI_API_KEY`, `GROK_API_KEY`, `OPENAI_API_KEY` | `api_key` (or provider-specific env var) | `""` |
| `PATCHLENS_BASE_URL` | `base_url` | `https://api.x.ai/v1` |
| `PATCHLENS_MODEL` | `model` | `grok-3-mini` |
| `PATCHLENS_LANG` | `lang` | `en` |
| `PATCHLENS_DB` | `db_path` | `~/.patchlens/history.db` |

See [examples/patchlens.json](examples/patchlens.json) for custom rules, redaction patterns, severity overrides, and profiles.

## Command overview

```text
patchlens                          Show local repo status and quick commands
patchlens review   [options]       Scan diff statically and/or via LLM
patchlens ui       [options]       Launch localhost browser diff & note workbench
patchlens triage   [options]       Interactively ignore, baseline, or fix findings
patchlens fix      [--apply]       Preview or apply safe deterministic fixes
patchlens watch    [options]       Watch working tree / staged changes continuously
patchlens split    [--staged]      Suggest clean Conventional Commit splits
patchlens baseline {create|status|prune}
patchlens commit   [--staged] [--offline] [--apply]
patchlens pr       [--base main] [--offline] [--output FILE]
patchlens release  [--from TAG] [--version VER] [--offline]
patchlens history  [--branch B] [--risk R] [--stats] [--show ID] [--delete ID] [--prune N]
patchlens rules    [--show ID] [--json]
patchlens providers [--probe-ollama]
patchlens hook     {install|uninstall|status} [--type pre-commit|pre-push]
patchlens doctor
patchlens setup
patchlens init     [--provider P] [--profile P] [--force]
patchlens completions {bash|zsh|powershell}
```

## Architecture

```text
git diff ──▶ git_parser.py ──▶ metrics.py / ast_signals.py ──▶ rules/ ──▶ baseline.py
                  │                                                  │
                  ▼                                                  ▼
          context_builder.py ──▶ redactor.py ──▶ llm_client.py   reporter.py / webui.py
                                                       │             │
                                                       └────▶ storage.py (~/.patchlens/history.db)
```

Detailed guides:

- Providers, Ollama setup, and secret redaction: [docs/providers.md](docs/providers.md)
- Browser UI, interactive triage, baseline, autofix, and split advisor: [docs/webui-and-triage.md](docs/webui-and-triage.md)
- Static rules and inline suppressions: [docs/rules.md](docs/rules.md)
- Git hooks, exit codes, and GitHub SARIF/annotations: [docs/ci-integration.md](docs/ci-integration.md)
- Release history: [CHANGELOG.md](CHANGELOG.md)

## Limitations

Static checks inspect unified diff hunks, and AST structural diffing currently parses Python files only. Cross-file taint tracking and full-program type checking belong in dedicated SAST tools or language compilers; `patchlens` is built to catch common footguns quickly before commit or PR review.

## Tests

```bash
python -m unittest discover -s tests -v
```

## 繁體中文說明

### 這個工具是幹嘛的？

`patchlens` 是一個以本機優先（local-first）的 Git Diff 檢查、程式碼審查與提交輔助 CLI 工具，**完全使用 Python 3.10+ 標準函式庫實作，零第三方執行依賴**，不會因為虛擬環境或套件衝突而搞壞 Git Hook 或 CI 流程。

它主要幫你解決三件事，全部都圍繞著「把程式碼 commit、推上遠端或送出 PR 前做好把關」：

1. **離線安全網（免 API Key、不連網也能跑）**
   - 在變更離開電腦前，自動掃描 `git diff` 裡的疑似 API Key、私鑰、硬編碼密碼、`eval()`、`subprocess(..., shell=True)`、SQL 字串拼接、未移除的 `breakpoint()` / `console.log()` 等風險。
   - 透過 Python AST 與結構檢查，額外提醒公開函式簽章變動、被刪掉的符號或 `test_*` 測試、相依套件清單異動，以及破壞性 SQL（`DROP` / `TRUNCATE`）。
2. **本機審查工作台與整理工具**
   - `patchlens ui`：開啟只綁定 `127.0.0.1` 的本機瀏覽器畫面，用好讀的介面檢視每個檔案與行號、勾選已看過的檔案，並留下存在本機 `~/.patchlens/history.db` 的筆記。
   - `patchlens triage` / `patchlens fix`：在終端機逐條處理掃描結果（套用安全自動修復、加上行內 `# patchlens: ignore` 忽略註解，或記進 `.patchlens-baseline.json` 忽略歷史舊債）。
   - `patchlens split`：工作目錄混了多個功能的修改時，自動幫你配對程式本體與測試檔、分開文件/CI 設定，列出可直接執行的 `git add` / `git commit` 拆分步驟。
3. **可選的 AI 深度審查（先遮罩機密、少廢話）**
   - 送給遠端模型前會自動遮罩私鑰、Token、JWT 與資料庫連線密碼；可用 `--show-payload` 先看過實際送出的內容與預估費用再決定。
   - 支援本機 Ollama / LM Studio（完全免金鑰）以及 xAI Grok、OpenAI、OpenRouter、DeepSeek、Groq，並內建 `--profile no-nits` 過濾掉瑣碎的排版挑剔。

### 新手怎麼開始用？

**前置需求**：電腦已安裝 **Python 3.10+** 與 **Git**，且你位在一個 Git 專案目錄內。

#### 步驟 1：取得或安裝

```bash
git clone https://github.com/sadsada342/patchlens.git
cd patchlens
pip install -e .
```

如果不想全域或編輯模式安裝，也可以在這個專案資料夾內直接用 `python -m patchlens` 執行（例如 `python -m patchlens --help`）。

#### 步驟 2：跑一次互動式設定精靈

切換到你要使用的 Git 專案目錄後，執行：

```bash
patchlens setup
```

精靈會用四個問題帶你選擇預設模型來源（例如離線或 `xai` / `ollama`）、審查風格（建議新手選 `no-nits` 或 `balanced`）、是否安裝 `pre-commit` hook，然後產生 `.patchlens.json`（不會把任何 API Key 寫進設定檔）。

#### 步驟 3：對準備 commit 的修改做第一次離線檢查

先把改好的檔案加入 Git 暫存區（staging area）：

```bash
git add .
patchlens review --staged --offline
```

這一步完全不連網也不會花費任何 API 額度，幾秒內就會列出風險等級（`LOW` / `MEDIUM` / `HIGH`）、檔案行號與修改建議。如果希望發現高風險項目時回傳非零結束碼（例如配合 CI 或 Git Hook 卡關），可加上 `--fail-on high`。

#### 步驟 4：用瀏覽器檢視 diff 或互動式處理問題

- 想在網頁畫面慢慢看 diff、做筆記或標記已看過的檔案：

```bash
patchlens ui --staged
```

- 想在終端機逐一決定每條警告要修復、忽略還是放進基準線（baseline）：

```bash
patchlens triage --staged
```

- 想先預覽確定安全的自動修正（例如拿掉忘記刪的 `breakpoint()` 或把裸 `except:` 改嚴謹），確認無誤再寫回檔案：

```bash
patchlens fix
patchlens fix --apply
```

#### 步驟 5：（選用）開啟 AI 審查

先預覽遮罩機密後的送出內容與預估花費，確認裡面沒有敏感資訊：

```bash
patchlens review --staged --show-payload
```

確認後，你可以選擇兩種方式：

- **純本機模型（不用申請 Key）**：先確定 Ollama 有啟動，再指定 `--provider ollama`：

```bash
patchlens providers --probe-ollama
patchlens review --staged --provider ollama
```

- **xAI Grok 或其他相容 API**：把金鑰放在環境變數，搭配去雜訊模式執行：

```bash
# macOS / Linux
export XAI_API_KEY="xai-..."

# Windows PowerShell
$env:XAI_API_KEY="xai-..."

patchlens review --staged --profile no-nits
```

### 日常開發常用指令

```bash
patchlens                                       # 查看目前 repo 狀態與常用指令提示
patchlens split                                 # 修改太雜時，取得拆分 commit 建議
patchlens commit --staged --offline             # 離線草擬 Conventional Commit 訊息
patchlens pr --base main --offline              # 離線整理 PR 說明草稿
patchlens hook install --type pre-commit --fail-on high   # commit 前自動阻擋高風險變更
patchlens doctor                                # 檢查目前環境、設定檔、hook 與資料庫狀態
```

## License

MIT. See [LICENSE](LICENSE).

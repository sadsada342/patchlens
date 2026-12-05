# patchlens

English | [繁體中文說明](#繁體中文說明)

A local-first CLI that checks your git diffs before you commit or open a PR. Everything runs on Python 3.10+ stdlib with zero third-party packages.

I wanted a fast sanity check that runs offline, catches dumb mistakes (leaked keys, leftover `breakpoint()`, risky `eval`/`shell=True`, accidentally broken function signatures), and gives me a clean local browser view when a diff gets big. If you want an AI second opinion, it masks secrets first, packs in your repo's own rules/context, and sends the diff to Ollama, LM Studio, Grok, or any OpenAI-compatible endpoint — without lecturing you about blank lines.

## Why no third-party packages?

Stuff that runs inside `pre-commit`, `pre-push`, and CI shouldn't break just because someone switched virtualenvs or a transitive dependency bumped a version. `patchlens` sticks strictly to Python's built-in library (`ast`, `http.server`, `sqlite3`, `subprocess`, `urllib.request`).

## Install

You'll need Python 3.10+ and `git`.

```bash
git clone https://github.com/sadsada342/patchlens.git
cd patchlens
pip install -e .
```

Don't feel like installing it? Just run it straight from the repo:

```bash
python -m patchlens --help
```

## Getting started

Run the quick 4-question setup wizard in your project (writes `.patchlens.json` and never saves API keys to disk):

```bash
patchlens setup
```

Check what you've staged completely offline (returns exit code `2` if anything hits `HIGH` risk):

```bash
patchlens review --staged --offline --fail-on high
```

Before sending anything to a cloud model, inspect the exact redacted payload and estimated cost:

```bash
patchlens review --staged --show-payload
```

Happy with what's going out? Run an AI review with style nitpicks turned off, or keep everything local with Ollama:

```bash
export XAI_API_KEY="xai-..."
patchlens review --range main..HEAD --profile no-nits

# Or run 100% locally via Ollama (no API key needed)
patchlens review --staged --provider ollama
```

Prefer reading diffs in a browser instead of a terminal? Spin up the local workbench (binds to `127.0.0.1` only):

```bash
patchlens ui
```

Or walk through findings one by one in your terminal to fix, ignore, or baseline them:

```bash
patchlens triage
```

## What it actually does

- **Works fine with Wi-Fi off**: `review --offline`, `fix`, `triage`, `baseline`, `split`, `watch`, `ui`, `commit --offline`, `pr --offline`, and `release --offline` don't touch the network at all.
- **Scrubs secrets before anything leaves your machine**: PEM private keys, common API tokens, JWTs, DB passwords in URLs, and your own custom regexes get masked before calling remote APIs. Run `--show-payload` anytime you want to double-check.
- **No-nitpick review profiles**: Pick from `balanced`, `no-nits`, `security`, `strict`, or `quick`, and dial in `--min-confidence` / `--no-nits` so reviewers stick to real bugs.
- **Understands a bit of your repo**: Spots Python public signature changes, deleted symbols or `test_*` functions, dependency file edits, and destructive SQL (`DROP`/`TRUNCATE`). If your repo has `PATCHLENS.md`, `AGENTS.md`, `CLAUDE.md`, or `.cursorrules`, it feeds those into the review prompt automatically.
- **Bring your own model**: Built-in presets for `xai`, `openai`, `ollama`, `lmstudio`, `openrouter`, `deepseek`, and `groq`.
- **Outputs for humans and CI**: Colored terminal `text`, `json`, `markdown`, standalone `html`, `sarif` (2.1.0), and `github` inline PR annotations.

## Config

`patchlens` walks upward from your current directory to find `.patchlens.json` and `.patchlensignore` (stopping at `.git`). Anything set in environment variables wins over the config file.

| Environment variable | Overrides | Default |
| --- | --- | --- |
| `PATCHLENS_PROVIDER` | `provider` | `xai` |
| `PATCHLENS_PROFILE` | `profile` | `balanced` |
| `XAI_API_KEY`, `GROK_API_KEY`, `OPENAI_API_KEY` | `api_key` (or provider-specific env var) | `""` |
| `PATCHLENS_BASE_URL` | `base_url` | `https://api.x.ai/v1` |
| `PATCHLENS_MODEL` | `model` | `grok-3-mini` |
| `PATCHLENS_LANG` | `lang` | `en` |
| `PATCHLENS_DB` | `db_path` | `~/.patchlens/history.db` |

Check [examples/patchlens.json](examples/patchlens.json) if you want custom regex rules, extra redaction patterns, severity tweaks, or your own profiles.

## Commands

```text
patchlens                          Quick repo status and common commands
patchlens review   [options]       Run static checks and/or LLM review on a diff
patchlens ui       [options]       Open the localhost browser diff & note workbench
patchlens triage   [options]       Walk through findings to fix, ignore, or baseline them
patchlens fix      [--apply]       Preview or apply safe auto-fixes
patchlens watch    [options]       Re-scan automatically as you edit files
patchlens split    [--staged]      Group messy changes into clean commit suggestions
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

## How it's wired up

```text
git diff ──▶ git_parser.py ──▶ metrics.py / ast_signals.py ──▶ rules/ ──▶ baseline.py
                  │                                                  │
                  ▼                                                  ▼
          context_builder.py ──▶ redactor.py ──▶ llm_client.py   reporter.py / webui.py
                                                       │             │
                                                       └────▶ storage.py (~/.patchlens/history.db)
```

More docs if you want the details:

- Providers, Ollama, and secret redaction: [docs/providers.md](docs/providers.md)
- Browser UI, triage, baselines, auto-fix, and commit splitting: [docs/webui-and-triage.md](docs/webui-and-triage.md)
- Static rules and inline `# patchlens: ignore`: [docs/rules.md](docs/rules.md)
- Git hooks, exit codes, and GitHub SARIF/annotations: [docs/ci-integration.md](docs/ci-integration.md)
- What changed in each version: [CHANGELOG.md](CHANGELOG.md)

## What it doesn't do

Static checks only look at changed diff hunks, and AST structural diffing only handles Python right now. It's not trying to replace a full SAST scanner or a compiler's type checker — it's just here to catch everyday footguns fast before you hit push.

## Tests

```bash
python -m unittest discover -s tests -v
```

## 繁體中文說明

### 這工具在幹嘛的？

簡單講，就是一個在 `git commit` 或開 PR 之前，先幫你檢查 `git diff` 的命令列小工具。整個專案只用 Python 3.10+ 內建函式庫寫成，完全不用裝第三方套件，塞進 git hook 或 CI 跑起來很穩，不怕哪天虛擬環境或相依套件一升就炸掉。

寫 code 平常最容易踩的雷其實都差不多：忘記把 API key 或 `breakpoint()` 刪掉、改到公開函式參數卻沒注意、或是丟給 AI review 結果它整篇都在念縮排跟命名，順便還擔心把公司的密鑰直接傳出去。`patchlens` 主要就是幫你省下這些麻煩：

- **不連網就能先掃一輪**：免 API key、完全在本機跑，幫你抓疑似外洩的 key/密碼、`eval()`、`subprocess(..., shell=True)`、SQL 字串亂拼、忘記拿掉的 `breakpoint()` / `console.log()`。Python 檔案還會順便比對 AST，提醒你有沒有動到公開函式的參數、誤刪 `test_*` 測試、改到套件清單，或寫到 `DROP` / `TRUNCATE` 這類危險 SQL。
- **在自己電腦上慢慢看、順手清掉問題**：
  - `patchlens ui` 會在本機開一個網頁畫面（只聽 `127.0.0.1`），把 diff 排得清清楚楚，讓你勾選看過的檔案、順手記幾筆筆記（全部存在本機 `~/.patchlens/history.db`）。
  - 掃出一堆東西懶得一個個開檔改？跑 `patchlens triage` 就能在終端機逐條決定要直接修、加 `# patchlens: ignore` 忽略，還是丟進 `.patchlens-baseline.json` 先壓著歷史舊債。確定安全的小問題也能用 `patchlens fix --apply` 直接幫你清掉。
  - 一次改太多東西混在一起的時候，跑 `patchlens split` 會幫你把程式和對應的測試配對好、把文件和 CI 設定拆開，直接吐出分組的 `git add` 跟 `git commit` 指令。
- **想請 AI 幫忙看也沒問題，而且比較放心**：
  - 真的要送給遠端模型前，會先把私鑰、Token、JWT、資料庫連線密碼通通打碼；不放心的話先跑 `--show-payload`，實際要送出什麼內容、大概花多少錢都能先親眼確認。
  - 支援本機 Ollama / LM Studio（不用辦 key、直接免費跑），也支援 xAI Grok、OpenAI、OpenRouter、DeepSeek、Groq；開個 `--profile no-nits` 就會專心抓真 bug，不會一直碎念排版小事。

### 新手怎麼開始用？

只要電腦裝了 **Python 3.10 以上** 跟 **Git** 就能直接開始。

#### 1. 下載來裝（不裝也能直接跑）

```bash
git clone https://github.com/sadsada342/patchlens.git
cd patchlens
pip install -e .
```

如果只是想先試玩、懶得 `pip install`，在專案資料夾裡直接改用 `python -m patchlens` 就好（像 `python -m patchlens --help`）。

#### 2. 切到你的專案，跑一次設定精靈

```bash
patchlens setup
```

它只會問你四個簡單問題（平常想離線用還是接哪家模型、審查要多嚴格、要不要順便裝 `pre-commit` hook），問完會在專案根目錄產生 `.patchlens.json`。放心，它絕對不會把 API key 寫進設定檔裡。

#### 3. 改完程式先跑一次離線掃描

平常怎麼 `git add` 就怎麼 `git add`，接著打：

```bash
git add .
patchlens review --staged --offline
```

這一步完全不連網、不花錢，幾秒就會告訴你目前風險高不高（`LOW` / `MEDIUM` / `HIGH`）以及問題出在哪一行。如果你想讓它在抓到高風險時直接回傳錯誤（方便拿去卡 CI 或 git hook），補上 `--fail-on high` 就行。

#### 4. 看 diff 或把問題順手處理掉

- 不想在終端機看黑白字，想開瀏覽器慢慢看、順便留筆記：

```bash
patchlens ui --staged
```

- 想在終端機一條一條處理掃出來的東西（直接修、加註解忽略，或丟進 baseline）：

```bash
patchlens triage --staged
```

- 懶得自己手動拿掉 `breakpoint()` 或把裸 `except:` 改成 `except Exception:`，可以先預覽它打算改什麼，看沒問題再套用：

```bash
patchlens fix
patchlens fix --apply
```

#### 5. 想加開 AI 幫忙 review 的話

建議先看一次打碼後的實際內容跟預估費用，確認沒有敏感東西會跑出去：

```bash
patchlens review --staged --show-payload
```

沒問題的話看你要用哪種：

- **用本機 Ollama（免費、免 key）**：先確認本機 Ollama 有開，就能直接跑：

```bash
patchlens providers --probe-ollama
patchlens review --staged --provider ollama
```

- **用 xAI Grok（或其他相容 API）**：把 key 設在環境變數裡，搭配 `--profile no-nits` 跑就行：

```bash
# macOS / Linux
export XAI_API_KEY="xai-..."

# Windows PowerShell
$env:XAI_API_KEY="xai-..."

patchlens review --staged --profile no-nits
```

### 平常最常隨手打的幾條指令

```bash
patchlens                                       # 忘了怎麼用，或想看一下目前改了幾個檔，直接打這個
patchlens split                                 # 一次改太雜時，叫它幫你規劃怎麼拆 commit
patchlens commit --staged --offline             # 懶得想 commit message，離線先幫你生一版
patchlens pr --base main --offline              # 開 PR 前離線把變更重點整理成草稿
patchlens hook install --type pre-commit --fail-on high   # 裝個 pre-commit hook，以後忘了掃也能擋住高風險變更
patchlens doctor                                # 覺得怪怪的時候跑一下，把環境、設定檔跟 hook 狀態一次列出來
```

## License

MIT. See [LICENSE](LICENSE).

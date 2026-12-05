from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse
import webbrowser

from patchlens import __version__
from patchlens.ast_signals import analyze_structural_signals
from patchlens.baseline import filter_baselined, load_baseline, resolve_baseline_path
from patchlens.config import Config
from patchlens.git_parser import get_current_branch, get_git_diff, parse_unified_diff
from patchlens.heuristics import analyze_diff, calculate_risk_level
from patchlens.metrics import compute_metrics
from patchlens.profiles import resolve_profile
from patchlens.reporter import ReviewBundle, compute_overall_risk, render_report
from patchlens.storage import HistoryStore

MAX_BODY_BYTES = 1_048_576
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>patchlens local review</title>
<style>
  :root {
    --bg: #0d1117;
    --panel: #161b22;
    --border: #2a3340;
    --text: #e6edf3;
    --muted: #8b949e;
    --high: #f85149;
    --medium: #d29922;
    --low: #3fb950;
    --accent: #58a6ff;
    --add-bg: rgba(63, 185, 80, 0.14);
    --del-bg: rgba(248, 81, 73, 0.14);
  }
  [data-theme="light"] {
    --bg: #f6f8fa;
    --panel: #ffffff;
    --border: #d0d7de;
    --text: #1f2328;
    --muted: #656d76;
    --high: #cf222e;
    --medium: #9a6700;
    --low: #1a7f37;
    --accent: #0969da;
    --add-bg: rgba(26, 127, 55, 0.1);
    --del-bg: rgba(207, 34, 46, 0.1);
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    line-height: 1.45;
  }
  .topbar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
    padding: 12px 18px;
    border-bottom: 1px solid var(--border);
    background: var(--panel);
    position: sticky;
    top: 0;
    z-index: 10;
  }
  .brand { font-weight: 700; font-size: 1rem; }
  .controls { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  button, select {
    background: var(--bg);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 0.85rem;
    cursor: pointer;
  }
  button:hover { border-color: var(--accent); }
  .layout {
    display: grid;
    grid-template-columns: 270px 1fr;
    min-height: calc(100vh - 54px);
  }
  @media (max-width: 820px) {
    .layout { grid-template-columns: 1fr; }
  }
  .sidebar {
    border-right: 1px solid var(--border);
    padding: 14px;
    background: var(--panel);
  }
  .main { padding: 16px 20px; overflow-x: auto; }
  .badge {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 0.74rem;
    font-weight: 700;
  }
  .badge.HIGH, .badge.high { color: var(--high); border: 1px solid var(--high); }
  .badge.MEDIUM, .badge.medium { color: var(--medium); border: 1px solid var(--medium); }
  .badge.LOW, .badge.low { color: var(--low); border: 1px solid var(--low); }
  .file-item {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 8px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 0.86rem;
    margin-bottom: 4px;
  }
  .file-item.active { background: rgba(88, 166, 255, 0.14); }
  .file-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px 14px;
    margin-bottom: 14px;
  }
  .diff-table {
    width: 100%;
    border-collapse: collapse;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.83rem;
  }
  .diff-table td { padding: 2px 6px; vertical-align: top; white-space: pre-wrap; word-break: break-word; }
  .ln { width: 48px; color: var(--muted); text-align: right; user-select: none; }
  .line-add { background: var(--add-bg); }
  .line-del { background: var(--del-bg); }
  .inline-finding {
    background: rgba(210, 153, 34, 0.14);
    border-left: 3px solid var(--medium);
    padding: 6px 10px;
    margin-bottom: 6px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  .inline-finding.high { border-left-color: var(--high); background: rgba(248, 81, 73, 0.14); }
  .inline-finding.low { border-left-color: var(--low); background: rgba(63, 185, 80, 0.10); }
  .note-form { display: flex; gap: 8px; margin-top: 8px; flex-wrap: wrap; }
  .note-form input {
    background: var(--bg);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 8px;
  }
  .note-body-input { flex: 1; min-width: 200px; }
  .muted { color: var(--muted); font-size: 0.85rem; }
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand">patchlens <span id="riskBadge" class="badge LOW">LOW</span> <span id="metaLine" class="muted"></span></div>
    <div class="controls">
      <select id="sevFilter">
        <option value="all">All severities</option>
        <option value="high">High only</option>
        <option value="medium">Medium+</option>
      </select>
      <button id="rescanBtn" type="button">Rescan diff</button>
      <button id="exportMdBtn" type="button">Export MD</button>
      <button id="exportSarifBtn" type="button">Export SARIF</button>
      <button id="themeBtn" type="button">Theme</button>
    </div>
  </div>
  <div class="layout">
    <aside class="sidebar">
      <div class="muted" style="margin-bottom:8px;">Changed files</div>
      <div id="fileList"></div>
      <hr style="border-color:var(--border);margin:14px 0;">
      <div class="muted" style="margin-bottom:6px;">Structural signals</div>
      <div id="signalsList" class="muted"></div>
    </aside>
    <main class="main">
      <div id="diffWideView"></div>
      <div id="fileView"></div>
      <section class="card">
        <strong>Local review notes</strong>
        <div id="notesList" style="margin-top:8px;"></div>
        <form id="noteForm" class="note-form">
          <input id="noteLine" type="number" min="1" placeholder="Line (optional)" style="width:120px;">
          <input id="noteBody" class="note-body-input" type="text" placeholder="Add a note for the selected file..." required>
          <button type="submit">Save note</button>
        </form>
      </section>
    </main>
  </div>
<script>
const SESSION_TOKEN = __PATCHLENS_TOKEN__;
const state = { data: null, selectedPath: null, sevFilter: "all" };

function authHeaders(extra) {
  return Object.assign({ "X-Patchlens-Token": SESSION_TOKEN }, extra || {});
}

function sevRank(s) { return s === "high" ? 3 : (s === "medium" ? 2 : 1); }

function matchesFilter(s) {
  if (state.sevFilter === "high") return s === "high";
  if (state.sevFilter === "medium") return sevRank(s) >= 2;
  return true;
}

async function fetchReview() {
  const res = await fetch("/api/review", { headers: authHeaders() });
  state.data = await res.json();
  if (!state.selectedPath && state.data.files.length > 0) {
    state.selectedPath = state.data.files[0].path;
  }
  render();
}

async function rescan() {
  const res = await fetch("/api/rescan", { method: "POST", headers: authHeaders() });
  state.data = await res.json();
  if (state.selectedPath && !state.data.files.some(f => f.path === state.selectedPath)) {
    state.selectedPath = state.data.files.length ? state.data.files[0].path : null;
  }
  render();
}

async function toggleReviewed(path, reviewed) {
  await fetch("/api/file-status", {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ file_path: path, reviewed })
  });
  await fetchReview();
}

async function deleteNote(id) {
  await fetch("/api/notes/" + id, { method: "DELETE", headers: authHeaders() });
  await fetchReview();
}

function downloadFormat(fmt) {
  window.open(
    "/api/export?format=" + encodeURIComponent(fmt) + "&token=" + encodeURIComponent(SESSION_TOKEN),
    "_blank"
  );
}

function el(tag, attrs, text) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "className") node.className = v;
      else node.setAttribute(k, v);
    }
  }
  if (text !== undefined) node.textContent = text;
  return node;
}

function formatFindingBanner(x) {
  return el(
    "div",
    { className: "inline-finding " + x.severity },
    `[${x.severity.toUpperCase()}] (${x.rule_id}) ${x.message}` + (x.suggestion ? ` | Fix: ${x.suggestion}` : "")
  );
}

function render() {
  const d = state.data;
  if (!d) return;

  const badge = document.getElementById("riskBadge");
  badge.textContent = d.risk_level;
  badge.className = "badge " + d.risk_level;
  document.getElementById("metaLine").textContent =
    `${d.branch} | ${d.diff_target} | ${d.files.length} file(s) (+${d.stats.additions}/-${d.stats.deletions})`;

  const fileList = document.getElementById("fileList");
  fileList.innerHTML = "";
  const reviewedSet = new Set(d.reviewed_files || []);

  d.files.forEach(f => {
    const item = el("div", { className: "file-item" + (f.path === state.selectedPath ? " active" : "") });
    const chk = el("input", { type: "checkbox" });
    chk.checked = reviewedSet.has(f.path);
    chk.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleReviewed(f.path, chk.checked);
    });
    const name = el("span", { className: "file-name", title: f.path }, f.path);
    const fCount = d.findings.filter(x => x.file_path === f.path && matchesFilter(x.severity)).length;
    const countSpan = el("span", { className: "muted" }, fCount ? `${fCount}!` : `+${f.additions}`);
    item.append(chk, name, countSpan);
    item.addEventListener("click", () => { state.selectedPath = f.path; render(); });
    fileList.appendChild(item);
  });

  const sigList = document.getElementById("signalsList");
  sigList.innerHTML = "";
  if (!d.signals.length) {
    sigList.textContent = "None.";
  } else {
    d.signals.forEach(s => {
      sigList.appendChild(el("div", { style: "margin-bottom:6px;" }, `[${s.severity}] ${s.file_path}: ${s.message}`));
    });
  }

  const diffWideView = document.getElementById("diffWideView");
  diffWideView.innerHTML = "";
  const globalFindings = d.findings.filter(
    x => (x.file_path === "(diff)" || !x.file_path) && matchesFilter(x.severity)
  );
  if (globalFindings.length) {
    const gCard = el("section", { className: "card" });
    gCard.appendChild(el("div", { style: "font-weight:600;margin-bottom:8px;" }, "Diff-wide findings"));
    globalFindings.forEach(x => gCard.appendChild(formatFindingBanner(x)));
    diffWideView.appendChild(gCard);
  }

  const fileView = document.getElementById("fileView");
  fileView.innerHTML = "";
  const file = d.files.find(f => f.path === state.selectedPath);
  if (!file) {
    fileView.appendChild(el("div", { className: "card muted" }, "No changed files in this diff."));
  } else {
    const findingsForFile = d.findings.filter(x => x.file_path === file.path && matchesFilter(x.severity));
    const card = el("section", { className: "card" });
    card.appendChild(el("div", { style: "font-weight:600;margin-bottom:8px;" }, `${file.path} (${file.status}, ${file.language})`));

    findingsForFile.filter(x => !x.line).forEach(x => card.appendChild(formatFindingBanner(x)));

    if (file.is_binary) {
      card.appendChild(el("div", { className: "muted" }, "[binary file]"));
    } else {
      const table = el("table", { className: "diff-table" });
      file.hunks.forEach(h => {
        const hdrTr = el("tr");
        const hdrTd = el("td", { colspan: "4", className: "muted" }, `@@ -${h.old_start},${h.old_count} +${h.new_start},${h.new_count} @@ ${h.header}`);
        hdrTr.appendChild(hdrTd);
        table.appendChild(hdrTr);

        h.lines.forEach(ln => {
          const tr = el("tr", { className: ln.kind === "add" ? "line-add" : (ln.kind === "del" ? "line-del" : "") });
          tr.appendChild(el("td", { className: "ln" }, ln.old_lineno ?? ""));
          tr.appendChild(el("td", { className: "ln" }, ln.new_lineno ?? ""));
          const prefix = ln.kind === "add" ? "+" : (ln.kind === "del" ? "-" : " ");
          tr.appendChild(el("td", { style: "width:18px;user-select:none;" }, prefix));
          tr.appendChild(el("td", null, ln.content));
          table.appendChild(tr);

          if (ln.kind === "add" && ln.new_lineno) {
            findingsForFile.filter(x => x.line === ln.new_lineno).forEach(x => {
              const fTr = el("tr");
              const fTd = el("td", { colspan: "4", className: "inline-finding " + x.severity });
              fTd.textContent = `[${x.severity.toUpperCase()}] (${x.rule_id}) ${x.message}` + (x.suggestion ? ` | Fix: ${x.suggestion}` : "");
              fTr.appendChild(fTd);
              table.appendChild(fTr);
            });
          }
        });
      });
      card.appendChild(table);
    }
    fileView.appendChild(card);
  }

  const notesList = document.getElementById("notesList");
  notesList.innerHTML = "";
  const notes = (d.notes || []).filter(n => !state.selectedPath || n.file_path === state.selectedPath);
  if (!notes.length) {
    notesList.appendChild(el("div", { className: "muted" }, "No local notes yet."));
  } else {
    notes.forEach(n => {
      const row = el("div", { style: "display:flex;justify-content:space-between;gap:8px;padding:6px 0;border-bottom:1px solid var(--border);" });
      const loc = n.line ? `${n.file_path}:${n.line}` : n.file_path;
      row.appendChild(el("span", null, `${loc} - ${n.body}`));
      const delBtn = el("button", { type: "button" }, "Delete");
      delBtn.addEventListener("click", () => deleteNote(n.id));
      row.appendChild(delBtn);
      notesList.appendChild(row);
    });
  }
}

document.getElementById("sevFilter").addEventListener("change", (e) => {
  state.sevFilter = e.target.value;
  render();
});
document.getElementById("rescanBtn").addEventListener("click", rescan);
document.getElementById("exportMdBtn").addEventListener("click", () => downloadFormat("markdown"));
document.getElementById("exportSarifBtn").addEventListener("click", () => downloadFormat("sarif"));
document.getElementById("themeBtn").addEventListener("click", () => {
  const cur = document.documentElement.getAttribute("data-theme");
  document.documentElement.setAttribute("data-theme", cur === "light" ? "dark" : "light");
});
document.getElementById("noteForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.selectedPath) return;
  const lineRaw = document.getElementById("noteLine").value.trim();
  const body = document.getElementById("noteBody").value.trim();
  if (!body) return;
  await fetch("/api/notes", {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({
      file_path: state.selectedPath,
      line: lineRaw ? parseInt(lineRaw, 10) : null,
      body
    })
  });
  document.getElementById("noteBody").value = "";
  document.getElementById("noteLine").value = "";
  await fetchReview();
});

fetchReview();
</script>
</body>
</html>
"""


class _PayloadTooLarge(ValueError):
    pass


class _WorkbenchState:
    def __init__(
        self,
        *,
        repo_root: Path,
        config: Config,
        staged: bool = False,
        rev_range: str | None = None,
        profile_name: str | None = None,
        bind_host: str = "127.0.0.1",
    ) -> None:
        self.repo_root = repo_root
        self.config = config
        self.staged = staged
        self.rev_range = rev_range
        self.profile_name = profile_name or config.profile
        self.bind_host = bind_host
        self.store = HistoryStore(config.db_path)
        self.diff_target = "staged" if staged else (rev_range or "working-tree")
        self.session_token = secrets.token_urlsafe(24)

    def compute_bundle(self) -> tuple[ReviewBundle, dict[str, Any]]:
        branch = get_current_branch(self.repo_root)
        raw_diff = get_git_diff(self.repo_root, staged=self.staged, rev_range=self.rev_range)
        parsed = parse_unified_diff(raw_diff, ignore_patterns=self.config.ignore_patterns)
        metrics = compute_metrics(parsed)
        prof = resolve_profile(self.profile_name, self.config.custom_profiles)
        heuristics = analyze_diff(
            parsed,
            config=self.config,
            disabled_rules=prof.disabled_rules,
            severity_overrides=prof.severity_overrides,
            min_severity=prof.min_severity,  # type: ignore[arg-type]
        )

        try:
            bpath = resolve_baseline_path(self.repo_root, self.config.baseline_file)
            if bpath.is_file():
                entries = load_baseline(bpath)
                filtered, _ = filter_baselined(heuristics.findings, entries)
                heuristics.findings = filtered
                heuristics.risk_level = calculate_risk_level(filtered)
        except ValueError:
            pass

        signals = analyze_structural_signals(
            parsed,
            repo_root=self.repo_root,
            staged=self.staged,
            rev_range=self.rev_range,
        )
        risk = compute_overall_risk(heuristics, None)
        bundle = ReviewBundle(
            repo_path=str(self.repo_root),
            branch=branch,
            diff_target=self.diff_target,
            mode="offline-ui",
            model="",
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            parsed_diff=parsed,
            heuristics=heuristics,
            llm_review=None,
            risk_level=risk,
            metrics=metrics,
            signals=signals,
        )
        payload = {
            "version": __version__,
            "repo_path": str(self.repo_root),
            "branch": branch,
            "diff_target": self.diff_target,
            "risk_level": risk,
            "stats": {
                "files_changed": parsed.file_count,
                "additions": parsed.total_additions,
                "deletions": parsed.total_deletions,
            },
            "files": [
                {
                    "path": f.path,
                    "status": f.status,
                    "language": f.language,
                    "is_binary": f.is_binary,
                    "additions": f.additions,
                    "deletions": f.deletions,
                    "hunks": [asdict(h) for h in f.hunks],
                }
                for f in parsed.files
            ],
            "findings": [asdict(f) for f in heuristics.findings],
            "signals": [asdict(s) for s in signals],
            "notes": self.store.list_notes(repo_path=str(self.repo_root), diff_target=self.diff_target),
            "reviewed_files": sorted(
                self.store.get_reviewed_files(repo_path=str(self.repo_root), diff_target=self.diff_target)
            ),
        }
        return bundle, payload


def _make_handler(state: _WorkbenchState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _allowed_hosts(self) -> set[str]:
            port = int(self.server.server_address[1])
            norm_bind = state.bind_host.strip().lower()
            hosts = {"127.0.0.1", "localhost", "[::1]", "::1"} if norm_bind in _LOOPBACK_HOSTS else {norm_bind}
            allowed = {f"{h}:{port}" for h in hosts}
            if port == 80:
                allowed.update(hosts)
            return allowed

        def _check_host_and_origin(self) -> bool:
            allowed = self._allowed_hosts()
            host_hdr = (self.headers.get("Host") or "").strip().lower()
            if not host_hdr or host_hdr not in allowed:
                self._send_json({"error": "forbidden host"}, status=HTTPStatus.FORBIDDEN)
                return False

            origin_hdr = (self.headers.get("Origin") or "").strip()
            if origin_hdr:
                parsed_origin = urlparse(origin_hdr)
                if parsed_origin.scheme != "http" or parsed_origin.netloc.lower() not in allowed:
                    self._send_json({"error": "forbidden origin"}, status=HTTPStatus.FORBIDDEN)
                    return False
            return True

        def _check_token(self, *, allow_query: bool = False, query_params: dict[str, list[str]] | None = None) -> bool:
            token = (self.headers.get("X-Patchlens-Token") or "").strip()
            if not token and allow_query and query_params:
                token = (query_params.get("token") or [""])[0].strip()
            if not token or not hmac.compare_digest(token, state.session_token):
                self._send_json({"error": "missing or invalid session token"}, status=HTTPStatus.FORBIDDEN)
                return False
            return True

        def _add_security_headers(self, *, html_page: bool = False) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            if html_page:
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                    "connect-src 'self'; img-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                )

        def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._add_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _send_text(
            self,
            text: str,
            content_type: str,
            status: int = HTTPStatus.OK,
            *,
            html_page: bool = False,
        ) -> None:
            raw = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self._add_security_headers(html_page=html_page)
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            raw_len = (self.headers.get("Content-Length") or "").strip()
            if not raw_len:
                length = 0
            elif not raw_len.isdigit():
                raise ValueError("invalid Content-Length")
            else:
                length = int(raw_len)
            if length > MAX_BODY_BYTES:
                raise _PayloadTooLarge(f"request body exceeds {MAX_BODY_BYTES} bytes")
            raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("expected JSON object")
            return data

        def do_GET(self) -> None:
            if not self._check_host_and_origin():
                return

            parsed_url = urlparse(self.path)
            path = parsed_url.path

            if path == "/":
                rendered_html = _INDEX_HTML.replace("__PATCHLENS_TOKEN__", json.dumps(state.session_token))
                self._send_text(rendered_html, "text/html; charset=utf-8", html_page=True)
                return

            if path == "/api/export":
                qs = parse_qs(parsed_url.query)
                if not self._check_token(allow_query=True, query_params=qs):
                    return
                fmt = (qs.get("format") or ["markdown"])[0]
                if fmt not in {"markdown", "sarif", "json"}:
                    self._send_json({"error": "unsupported format"}, status=HTTPStatus.BAD_REQUEST)
                    return
                bundle, _ = state.compute_bundle()
                rendered = render_report(bundle, fmt=fmt)  # type: ignore[arg-type]
                ctype = "text/markdown; charset=utf-8" if fmt == "markdown" else "application/json; charset=utf-8"
                self._send_text(rendered, ctype)
                return

            if path.startswith("/api/") and not self._check_token():
                return

            if path == "/api/review":
                _, payload = state.compute_bundle()
                self._send_json(payload)
                return

            if path == "/api/notes":
                notes = state.store.list_notes(repo_path=str(state.repo_root), diff_target=state.diff_target)
                self._send_json({"notes": notes})
                return

            if path == "/api/history":
                records = state.store.list_reviews(limit=20, repo_path=str(state.repo_root))
                self._send_json({"reviews": [asdict(r) for r in records]})
                return

            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if not self._check_host_and_origin():
                return
            if not self._check_token():
                return

            path = urlparse(self.path).path
            if path == "/api/rescan":
                _, payload = state.compute_bundle()
                self._send_json(payload)
                return

            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if path in {"/api/notes", "/api/file-status"} and ctype != "application/json":
                self._send_json({"error": "Content-Type must be application/json"}, status=HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                return

            if path == "/api/notes":
                try:
                    data = self._read_json_body()
                    file_path = str(data.get("file_path") or "").strip()
                    body = str(data.get("body") or "").strip()
                    line = data.get("line")
                    if not file_path or not body:
                        raise ValueError("file_path and body are required")
                    note_id = state.store.add_note(
                        repo_path=str(state.repo_root),
                        diff_target=state.diff_target,
                        file_path=file_path,
                        line=int(line) if line is not None else None,
                        body=body,
                    )
                    self._send_json({"id": note_id}, status=HTTPStatus.CREATED)
                except _PayloadTooLarge as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/file-status":
                try:
                    data = self._read_json_body()
                    file_path = str(data.get("file_path") or "").strip()
                    reviewed = bool(data.get("reviewed", True))
                    if not file_path:
                        raise ValueError("file_path is required")
                    state.store.set_file_reviewed(
                        repo_path=str(state.repo_root),
                        diff_target=state.diff_target,
                        file_path=file_path,
                        reviewed=reviewed,
                    )
                    self._send_json({"ok": True})
                except _PayloadTooLarge as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

        def do_DELETE(self) -> None:
            if not self._check_host_and_origin():
                return
            if not self._check_token():
                return

            path = urlparse(self.path).path
            if path.startswith("/api/notes/"):
                tail = path[len("/api/notes/") :]
                if not tail.isdigit():
                    self._send_json({"error": "invalid note id"}, status=HTTPStatus.BAD_REQUEST)
                    return
                deleted = state.store.delete_note(
                    int(tail),
                    repo_path=str(state.repo_root),
                    diff_target=state.diff_target,
                )
                status = HTTPStatus.OK if deleted else HTTPStatus.NOT_FOUND
                self._send_json({"deleted": deleted}, status=status)
                return
            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

    return Handler


def create_ui_server(
    repo_root: Path,
    config: Config,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    staged: bool = False,
    rev_range: str | None = None,
    profile_name: str | None = None,
    allow_remote: bool = False,
) -> ThreadingHTTPServer:
    norm_host = host.strip().lower()
    if not allow_remote and norm_host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"refusing non-loopback UI bind host '{host}' without allow_remote=True (--allow-remote)"
        )
    state = _WorkbenchState(
        repo_root=repo_root,
        config=config,
        staged=staged,
        rev_range=rev_range,
        profile_name=profile_name,
        bind_host=host,
    )
    handler = _make_handler(state)
    server = ThreadingHTTPServer((host, port), handler)
    server.session_token = state.session_token  # type: ignore[attr-defined]
    return server


def serve_ui(
    repo_root: Path,
    config: Config,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    staged: bool = False,
    rev_range: str | None = None,
    profile_name: str | None = None,
    open_browser: bool = True,
    allow_remote: bool = False,
    output_fn: Callable[[str], None] = print,
) -> int:
    server = create_ui_server(
        repo_root,
        config,
        host=host,
        port=port,
        staged=staged,
        rev_range=rev_range,
        profile_name=profile_name,
        allow_remote=allow_remote,
    )
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    output_fn(f"patchlens UI running at {url} (Ctrl+C to stop)")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        output_fn("Stopped UI server.")
    finally:
        server.server_close()
    return 0

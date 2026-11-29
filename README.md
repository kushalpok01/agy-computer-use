# agy-computer-use

A safety-hardened local **stdio MCP server** bringing Claude-style desktop Computer Use (`screenshot -> act -> re-capture -> verify`) to **Google Antigravity (`agy`)**.

Built and live-tested on **Windows 11** (`125%` DPI scaling, `normalized_1000` coordinate grid) with cross-platform coordinate/capture abstractions.

---

## Key Safety Controls

- **Dry-run by default:** Ships with `input.dry_run = true` and `--dry-run` enabled in `.agents/mcp_config.json`; live OS input requires deliberate opt-in.
- **Per-app session-only approvals:** Every target app starts `unapproved` and requires explicit user consent via a native Win32 Yes/No dialog (`MB_DEFBUTTON2`, defaulting to **No**). Approvals live only in memory for the current session; denying an app blocks re-prompting for the rest of the session (`session_denied`), and prompts are throttled (`6`/min).
- **Category tier caps:**
  - `general` (e.g., Notepad, Calculator, Paint): up to `full`
  - `terminal` & `ide`: hard-capped at `click_only` (no typing)
  - `browser` & `finance`: hard-capped at `view_only`
  - `always_excluded` (`Antigravity.exe`, `agy.exe`, and host ancestor chain stopping before `explorer.exe`): never visible or actionable
- **Z-order window isolation:** Unapproved and excluded windows are blacked out (`#141414`) in screenshots before the model ever sees them.
- **Global kill switch (`<5 ms`):** Pressing **`Esc`** or **`Ctrl+Shift+Q`** trips an in-memory `AbortState`, immediately releases held mouse buttons/modifiers, and causes all subsequent tool calls to return `aborted_by_user` until the server is restarted (no reset tool is exposed to the model).
- **Single-session lock:** Exclusive PID/heartbeat lock prevents two server instances from contending for the desktop.
- **Prompt-injection hygiene:** Every screenshot and window title list is tagged `data_classification: "untrusted_screen_content"`, reinforced by `rules/computer-use-rules.md`.
- **Redacting JSONL audit log:** Every tool call is logged to `logs/audit.jsonl` with base64 images stripped and password fields/secret tokens automatically redacted (`[REDACTED: len=...]`).

---

## MCP Tools (14)

| Tool | Purpose |
| :--- | :--- |
| `screenshot` *(eager)* | Capture an isolated desktop screenshot (`0-1000` normalized coordinates, origin top-left). |
| `zoom` | High-resolution (`1.0` scale) crop of `(x1, y1, x2, y2)` for reading small text/UI. |
| `list_apps` | List visible desktop apps, their approval tier, category cap, and `session_denied` state. |
| `request_app_access` | Request session-only `view_only`, `click_only`, or `full` access via native dialog. |
| `click` / `double_click` / `right_click` | Mouse clicks at `(x, y)`. |
| `mouse_move` / `drag` / `scroll` | Pointer movement, interpolated drag `(x1, y1) -> (x2, y2)`, and scroll wheel. |
| `type_text` | Chunked UTF-16LE Unicode text input into the focused approved window. |
| `key` | Keyboard key or shortcut combo (e.g., `ctrl+a`, `ctrl+c`, `enter`). |
| `wait` | Abort-aware pause (capped at 10s) followed by a fresh screenshot. |
| `cursor_position` | Return current cursor coordinates in model space plus a fresh screenshot. |

---

## Quickstart (Windows 11)

### 1. Install
```powershell
uv venv .venv --python 3.13
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
```

### 2. Run Tests
```powershell
.venv\Scripts\python.exe -m pytest -v tests
```

### 3. Register with Antigravity
- **Workspace-scoped (included):** `.agents/mcp_config.json` and `.agents/rules/computer-use-rules.md` register the server in safe `--dry-run` mode for this workspace.
- **Global (optional, any workspace):** Copy the `"agy-computer-use"` block into `~/.gemini/config/mcp_config.json` and `rules/computer-use-rules.md` into `~/.gemini/rules/`, keeping it registered in **only one** location so two instances do not race on the session lock.

### 4. Enable Live Mode (Opt-In)
1. In `agy_computer_use/config.toml`, set `dry_run = false` under `[input]` (keep `allow_unapproved = false`).
2. In `.agents/mcp_config.json`, remove `"--dry-run"` from `"args"`.
3. Reload the Antigravity window and verify `dry_run=False` and `exclusion_warnings=[]` in `logs/server_startup.log`.

---

## Documentation

- [docs/AGY_SETUP.md](docs/AGY_SETUP.md) — Full setup, configuration reference, discovery, and recovery guide
- [docs/ASSUMPTIONS.md](docs/ASSUMPTIONS.md) — Verified platform, DPI, UIPI, and coordinate findings
- [docs/E2E_REPORT.md](docs/E2E_REPORT.md) — Live Phase 5 end-to-end test results & audit findings
- [rules/computer-use-rules.md](rules/computer-use-rules.md) — Always-on safety rules for Antigravity

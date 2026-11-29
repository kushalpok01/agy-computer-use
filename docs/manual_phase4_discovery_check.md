# Manual Phase 4 Discovery & Dry-Run Verification Checklist (Windows 11)

Follow these steps in a normal Windows 11 desktop session (outside any sandboxed `run_command`) to verify Antigravity (`agy`) discovers the workspace MCP server, loads the safety rules, and captures a clean dry-run startup diagnostic snapshot.

## 1. Launch `agy` in `d:\t`

1. Open a normal Windows Terminal / PowerShell window in `d:\t`.
2. Launch `agy` (or open `d:\t` in the Antigravity App / IDE).
   - **Note on CLI subcommands**: Per `https://antigravity.google/docs/cli/reference.md`, `agy` does not document a standalone non-interactive `agy mcp list` subcommand; inspect MCP status interactively inside the `agy` TUI using `/mcp` (or via **Customizations > Installed > MCP Servers** in the Antigravity App / **... > MCP Servers** in the IDE).

## 2. Verify MCP Server & Rules Discovery

1. Inside the `agy` TUI, run:
   ```text
   /mcp
   ```
   to open the **Interactive MCP Manager Overlay**.
2. Confirm:
   - `agy-computer-use` is listed and active (`--dry-run` mode, all 14 tools discovered, `screenshot` marked eager, remaining 13 tools lazy-loaded without `background: "always"`).
   - `agy-computer-use-live` is listed as **disabled**.
3. Confirm workspace rules at `d:\t\.agents\rules\computer-use-rules.md` (`trigger: always_on`) are loaded.

## 3. Run a Dry-Run `screenshot` Smoke Check

1. Ask `agy` to call **only** the `screenshot` tool (do **not** run any acting tools yet).
2. Verify the tool output:
   - Screenshot metadata reports `coordinate_mode: "normalized_1000"`, `width`, `height` (long edge `<= 1280`), and `scale`.
   - `data_classification` is `"untrusted_screen_content"`.
   - Unapproved windows and host/agent windows (`antigravity.exe`, `agy.exe`, and the host terminal/IDE ancestor) are masked out of the captured image.

## 4. Inspect `d:\t\logs\server_startup.log`

Open `d:\t\logs\server_startup.log` and confirm the latest startup JSON record shows:
- `desktop_name == "Default"`
- `is_interactive_default_desktop == true`
- `awareness_enabled == true`
- `exclusion_warnings == []` (confirming `explorer.exe` and Windows shell processes are **not** in `excluded_ancestor_processes`)
- `lock_status == "acquired"`
- `config_summary.dry_run == true`
- `config_summary.allow_unapproved == false`

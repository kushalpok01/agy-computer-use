"""Configure agy-computer-use paths on any device (workspace or global Antigravity plugin).

Usage:
    # Workspace-scoped safe dry-run (default):
    .venv\\Scripts\\python.exe scripts\\setup_device.py

    # Workspace-scoped live mode (still enforces per-app native approval dialogs):
    .venv\\Scripts\\python.exe scripts\\setup_device.py --live

    # Global Antigravity plugin (~/.gemini/config/plugins/agy-computer-use/), toggleable in UI:
    .venv\\Scripts\\python.exe scripts\\setup_device.py --plugin --live
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any


PLUGIN_NAME = "agy-computer-use"
REPO_URL = "https://github.com/kushalpok01/agy-computer-use"


def _default_venv_python(repo_root: Path) -> Path:
    if sys.platform == "win32":
        return repo_root / ".venv" / "Scripts" / "python.exe"
    return repo_root / ".venv" / "bin" / "python"


def _find_native_executable(repo_root: Path) -> Path | None:
    if sys.platform != "win32":
        return None
    for candidate in (
        repo_root / "bin" / "agy-computer-use.exe",
        repo_root / "native" / "build" / "agy-computer-use.exe",
    ):
        if candidate.is_file():
            return candidate.resolve()
    return None


def _strip_yaml_frontmatter(markdown_text: str) -> str:
    """Remove leading YAML frontmatter block for plugin rules/AGENTS.md."""
    return re.sub(r"\A---\r?\n.*?\r?\n---\r?\n+", "", markdown_text, count=1, flags=re.DOTALL)


def _update_config_toml_dry_run(config_path: Path, *, live: bool) -> None:
    """Update only `[input] dry_run` in config.toml while keeping allow_unapproved=false."""
    text = config_path.read_text(encoding="utf-8")
    target_val = "false" if live else "true"
    new_text, count = re.subn(
        r"(?m)^(\s*dry_run\s*=\s*)(true|false)\s*$",
        rf"\g<1>{target_val}",
        text,
        count=1,
    )
    if count != 1:
        raise ValueError(f"Could not find 'dry_run = ...' in {config_path}")
    config_path.write_text(new_text, encoding="utf-8")


EAGER_TOOL_NAMES: tuple[str, ...] = (
    "screenshot",
    "batch",
    "draw_strokes",
    "click",
    "double_click",
    "right_click",
    "mouse_move",
    "drag",
    "scroll",
    "type_text",
    "key",
    "wait",
    "cursor_position",
    "zoom",
    "list_apps",
    "request_app_access",
    "launch_app",
)


def _build_mcp_config(
    *,
    command_path: Path,
    use_native: bool,
    repo_root: Path,
    config_path: Path,
    live: bool,
) -> dict[str, Any]:
    if use_native:
        args: list[str] = [] if live else ["--dry-run"]
    else:
        args = ["-m", "agy_computer_use.server"]
        if not live:
            args.append("--dry-run")

    return {
        "mcpServers": {
            "agy-computer-use": {
                "command": str(command_path),
                "args": args,
                "cwd": str(repo_root),
                "env": {
                    "AGY_CU_CONFIG": str(config_path),
                },
                "timeoutSeconds": 180,
                "tools": {name: {"eager": True} for name in EAGER_TOOL_NAMES},
            }
        }
    }


def _build_plugin_manifest() -> dict[str, Any]:
    return {
        "name": PLUGIN_NAME,
        "displayName": "AGY Computer Use",
        "version": "0.1.0",
        "description": (
            "Safety-hardened local desktop Computer Use MCP server with per-app "
            "session approvals, Z-order window masking, and a global kill switch."
        ),
        "repository": REPO_URL,
        "suggestedPrompts": [
            "Take a screenshot and list the currently visible desktop apps",
            "In Calculator, compute 123 + 456 and zoom in to verify the result",
            "Check the current screen state before taking any desktop action",
        ],
    }


def configure_device(
    *,
    repo_root: Path,
    python_path: Path | None = None,
    use_plugin: bool = False,
    live: bool = False,
    use_python: bool = False,
    home_dir: Path | None = None,
) -> dict[str, str]:
    """Write portable MCP and rules configuration for the current machine."""
    root = repo_root.resolve()
    native_exe = None if (use_python or python_path is not None) else _find_native_executable(root)
    if native_exe is not None:
        command_path = native_exe
        using_native = True
    else:
        py_exe = python_path.resolve() if python_path is not None else _default_venv_python(root)
        if not py_exe.is_file():
            raise FileNotFoundError(
                f"Neither native binary (bin/agy-computer-use.exe) nor virtual environment Python "
                f"found at {py_exe}. Build native binary with scripts/build_native.ps1 or create "
                "venv with: uv venv .venv && uv pip install --python <venv-python> -e \".[dev]\""
            )
        command_path = py_exe
        using_native = False

    config_path = root / "agy_computer_use" / "config.toml"
    if not config_path.is_file():
        raise FileNotFoundError(f"Missing config file: {config_path}")

    rules_src = root / "rules" / "computer-use-rules.md"
    if not rules_src.is_file():
        raise FileNotFoundError(f"Missing rules file: {rules_src}")

    _update_config_toml_dry_run(config_path, live=live)
    mcp_payload = _build_mcp_config(
        command_path=command_path,
        use_native=using_native,
        repo_root=root,
        config_path=config_path,
        live=live,
    )

    if use_plugin:
        home = (home_dir if home_dir is not None else Path.home()).resolve()
        plugin_dir = home / ".gemini" / "config" / "plugins" / PLUGIN_NAME
        (plugin_dir / "rules").mkdir(parents=True, exist_ok=True)

        manifest_path = plugin_dir / "plugin.json"
        mcp_path = plugin_dir / "mcp_config.json"
        agents_md_path = plugin_dir / "rules" / "AGENTS.md"

        manifest_path.write_text(
            json.dumps(_build_plugin_manifest(), indent=2) + "\n",
            encoding="utf-8",
        )
        mcp_path.write_text(
            json.dumps(mcp_payload, indent=2) + "\n",
            encoding="utf-8",
        )
        plain_rules = _strip_yaml_frontmatter(rules_src.read_text(encoding="utf-8"))
        agents_md_path.write_text(plain_rules, encoding="utf-8")

        # Remove workspace mcp_config.json if present to prevent duplicate-instance lock races.
        workspace_mcp = root / ".agents" / "mcp_config.json"
        removed_workspace_mcp = False
        if workspace_mcp.is_file():
            workspace_mcp.unlink()
            removed_workspace_mcp = True

        return {
            "mode": "plugin",
            "runtime": "native" if using_native else "python",
            "command": str(command_path),
            "live": str(live).lower(),
            "plugin_dir": str(plugin_dir),
            "mcp_config": str(mcp_path),
            "rules": str(agents_md_path),
            "removed_workspace_mcp": str(removed_workspace_mcp).lower(),
        }

    workspace_mcp = root / ".agents" / "mcp_config.json"
    workspace_rule = root / ".agents" / "rules" / "computer-use-rules.md"
    workspace_mcp.parent.mkdir(parents=True, exist_ok=True)
    workspace_rule.parent.mkdir(parents=True, exist_ok=True)

    workspace_mcp.write_text(
        json.dumps(mcp_payload, indent=2) + "\n",
        encoding="utf-8",
    )
    workspace_rule.write_text(rules_src.read_text(encoding="utf-8"), encoding="utf-8")

    return {
        "mode": "workspace",
        "runtime": "native" if using_native else "python",
        "command": str(command_path),
        "live": str(live).lower(),
        "mcp_config": str(workspace_mcp),
        "rules": str(workspace_rule),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="setup_device",
        description="Configure agy-computer-use paths for this device (workspace or global plugin).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Path to the cloned agy-computer-use repository.",
    )
    parser.add_argument(
        "--python",
        type=Path,
        default=None,
        help="Optional explicit path to the project venv Python executable.",
    )
    parser.add_argument(
        "--use-python",
        action="store_true",
        help="Use the Python MCP server (.venv) instead of the native bin/agy-computer-use.exe binary.",
    )
    parser.add_argument(
        "--plugin",
        action="store_true",
        help="Install as a global Antigravity plugin under ~/.gemini/config/plugins/agy-computer-use/.",
    )
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Optional home directory override (used with --plugin).",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--live",
        action="store_true",
        help="Enable live OS input (dry_run=false, keeps allow_unapproved=false).",
    )
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Force safe dry-run mode (default).",
    )

    args = parser.parse_args(argv)
    result = configure_device(
        repo_root=args.repo_root,
        python_path=args.python,
        use_plugin=args.plugin,
        live=bool(args.live),
        use_python=bool(args.use_python),
        home_dir=args.home,
    )
    print(json.dumps(result, indent=2))
    print("\nReload Antigravity to pick up the updated MCP configuration.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

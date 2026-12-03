"""Real stdio MCP client discovery and workspace configuration validation tests."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agy_computer_use.server import TOOL_NAMES

REPO_ROOT = Path(__file__).resolve().parent.parent
VENV_PYTHON = REPO_ROOT / ".venv" / "Scripts" / "python.exe"


def _parse_startup_log_json(log_text: str) -> dict[str, Any]:
    start = log_text.find("{")
    end = log_text.rfind("}")
    assert start != -1 and end > start, f"No JSON payload found in startup log:\n{log_text}"
    return json.loads(log_text[start : end + 1])


def test_real_stdio_server_discovery_and_startup_log(tmp_path: Path) -> None:
    lock_file = str(tmp_path / "session.lock").replace("\\", "\\\\")
    audit_log = str(tmp_path / "logs" / "audit.jsonl").replace("\\", "\\\\")
    startup_log = str(tmp_path / "logs" / "server_startup.log").replace("\\", "\\\\")

    cfg_path = tmp_path / "test_config.toml"
    cfg_path.write_text(
        "\n".join(
            [
                "[capture]",
                'coordinate_mode = "normalized_1000"',
                'always_exclude_processes = ["antigravity.exe", "agy.exe"]',
                "",
                "[safety]",
                f'lock_file = "{lock_file}"',
                f'audit_log_path = "{audit_log}"',
                f'startup_log_path = "{startup_log}"',
                "",
                "[input]",
                "dry_run = false",
                "allow_unapproved = false",
            ]
        ),
        encoding="utf-8",
    )

    server_params = StdioServerParameters(
        command=str(VENV_PYTHON),
        args=["-m", "agy_computer_use.server", "--dry-run", "--config", str(cfg_path)],
        cwd=str(tmp_path),
    )

    async def _discover() -> list[Any]:
        async with stdio_client(server_params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init_res = await session.initialize()
                assert init_res.server_info.name == "agy-computer-use"
                tools_res = await session.list_tools()
                return list(tools_res.tools)

    tools = asyncio.run(_discover())
    names = [t.name for t in tools]
    assert set(names) == set(TOOL_NAMES)
    assert len(names) == 15
    assert not any("reset" in n.lower() for n in names)
    assert not any("startup" in n.lower() or "diagnostic" in n.lower() for n in names)

    for tool in tools:
        desc = (tool.description or "").lower()
        assert "0-1000" in desc, f"{tool.name} description missing 0-1000"
        assert "top-left" in desc, f"{tool.name} description missing top-left"
        assert "untrusted data" in desc, f"{tool.name} description missing untrusted data notice"

    startup_file = tmp_path / "logs" / "server_startup.log"
    assert startup_file.is_file()
    diag = _parse_startup_log_json(startup_file.read_text(encoding="utf-8"))

    for required_key in (
        "timestamp",
        "python_executable",
        "python_version",
        "cwd",
        "pid",
        "parent_chain",
        "desktop_name",
        "is_interactive_default_desktop",
        "process_elevated",
        "awareness_enabled",
        "primary_monitor_geometry",
        "excluded_ancestor_processes",
        "always_exclude_processes",
        "excluded_visible_windows",
        "exclusion_warnings",
        "lock_path",
        "lock_status",
        "config_summary",
    ):
        assert required_key in diag

    excluded_keys = {entry["key"] for entry in diag["excluded_ancestor_processes"]}
    assert "explorer" not in excluded_keys
    assert diag["exclusion_warnings"] == []
    assert diag["lock_status"] == "acquired"
    assert diag["config_summary"]["dry_run"] is True
    assert diag["config_summary"]["allow_unapproved"] is False


def test_workspace_mcp_config_and_rules_valid() -> None:
    mcp_cfg_path = REPO_ROOT / ".agents" / "mcp_config.json"
    if mcp_cfg_path.is_file():
        mcp_cfg = json.loads(mcp_cfg_path.read_text(encoding="utf-8"))

        servers = mcp_cfg["mcpServers"]
        entry = servers["agy-computer-use"]
        native_exe = REPO_ROOT / "bin" / "agy-computer-use.exe"
        cmd_path = Path(entry["command"])
        assert cmd_path in (VENV_PYTHON, native_exe)
        assert entry["tools"]["screenshot"]["eager"] is True
        for tool_name in TOOL_NAMES:
            tool_cfg = entry["tools"][tool_name]
            assert tool_cfg["eager"] is True
            assert tool_cfg.get("background") != "always"

        # Single entry avoids Antigravity's workspace loader spawning "disabled": true
        # entries and racing on SessionLock.
        assert list(servers.keys()) == ["agy-computer-use"]

    agents_rule = REPO_ROOT / ".agents" / "rules" / "computer-use-rules.md"
    repo_rule = REPO_ROOT / "rules" / "computer-use-rules.md"
    assert agents_rule.is_file()
    assert repo_rule.is_file()

    content = agents_rule.read_text(encoding="utf-8")
    assert content == repo_rule.read_text(encoding="utf-8")

    fm_match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", content, re.DOTALL)
    assert fm_match is not None, "Missing YAML frontmatter in computer-use-rules.md"
    frontmatter = fm_match.group(1)
    assert re.search(r"^trigger:\s*always_on\s*$", frontmatter, re.MULTILINE)
    desc_match = re.search(r'^description:\s*"?(.+?)"?\s*$', frontmatter, re.MULTILINE)
    assert desc_match is not None and desc_match.group(1).strip()

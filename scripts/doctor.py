#!/usr/bin/env python3
"""Check that the workbench can work here, and say what to fix. Prints no secrets.

    ha-wb doctor

Exit code 1 if something essential fails (config, ha-mcp unreachable, required tools missing).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

REQUIRED = {"ha_search", "ha_get_state", "ha_get_history", "ha_config_get_automation", "ha_config_get_script",
            "ha_config_get_dashboard", "ha_config_list_helpers", "ha_get_integration", "ha_get_entity",
            "ha_get_device", "ha_list_floors_areas", "ha_get_overview", "ha_call_service"}
OPTIONAL = {"ha_list_files": "mirror kind yaml", "ha_read_file": "mirror kind yaml"}
PLUGIN = "ha-agent-workbench"

failed = False


def line(status: str, what: str, hint: str = "") -> None:
    global failed
    failed |= status == "FAIL"
    print(f"{status:5} {what}" + (f"\n      → {hint}" if hint else ""))


def main() -> int:
    v = sys.version_info
    line("ok" if v >= (3, 11) else "FAIL", f"python3 {v.major}.{v.minor}",
         "" if v >= (3, 11) else "install Python 3.11+ and put it first on PATH; hooks are inactive meanwhile")
    line("ok" if shutil.which("uv") else "warn", "uv " + ("found" if shutil.which("uv") else "missing"),
         "" if shutil.which("uv") else "needed for `ha-wb mirror` and `ha-wb screenshot`: https://docs.astral.sh/uv/")
    line("ok" if shutil.which("git") else "warn", "git " + ("found" if shutil.which("git") else "missing"),
         "" if shutil.which("git") else "the mirror is meant to be versioned with git")

    import wbconfig
    try:
        cfg = wbconfig.load(required=False)
    except SystemExit as e:  # a config that exists but is broken
        line("FAIL", "config", str(e))
        return 1
    if cfg:
        line("ok", f"config {cfg.root / wbconfig.CONFIG_NAME}")
    else:  # not set up yet: still check the connection, the first thing a new user needs
        line("FAIL", "config", f"No {wbconfig.CONFIG_NAME} found in this directory or above. "
             "Run `ha-wb init` or the ha-setup skill.")
    server_name = cfg.server_name if cfg else wbconfig.Config.server_name

    from haclient import Client, ToolError, resolve_server
    try:
        server = resolve_server(server_name)
        line("ok", f"MCP server '{server_name}' found, {server.transport}"
             + (" (URL not shown)" if server.url else f" ({server.command[0]})"))
    except SystemExit as e:
        line("FAIL", "MCP server", str(e))
        return 1
    try:
        c = Client(server, timeout=20 if server.url else 60)
        names = {t["name"] for t in c.list_tools()}
        line("ok", f"ha-mcp reachable, version {c.server_info.get('version', '?')}, {len(names)} tools")
    except SystemExit as e:
        line("FAIL", "ha-mcp", str(e))
        return 1
    except ToolError as e:
        line("FAIL", "ha-mcp", str(e)[:200])
        return 1
    missing = sorted(REQUIRED - names)
    line("ok" if not missing else "FAIL", "required ha-mcp tools" + (f" missing: {', '.join(missing)}" if missing else ""),
         "ha-mcp too old, or tool search mode hides tools: use the normal server URL" if missing else "")
    for tool, why in OPTIONAL.items():
        if tool not in names:
            line("warn", f"{tool} not available", f"enable ha-mcp's file tools for {why}")

    if not cfg:
        print("\nSome essential checks failed.")
        return 1
    if shutil.which("git"):
        in_git = subprocess.run(["git", "-C", str(cfg.root), "rev-parse", "--is-inside-work-tree"],
                                capture_output=True, stdin=subprocess.DEVNULL).returncode == 0
        line("ok" if in_git else "warn", "git repository" + ("" if in_git else " missing"),
             "" if in_git else "run `git init` here: history and diffs of the mirror are the point")
    for folder, cmd in ((cfg.inventory_path, "inventory"), (cfg.mirror_path, "mirror")):
        meta = folder / "_meta.md"
        if not meta.exists():
            line("warn", f"{folder.name}/ not created yet", f"run `ha-wb {cmd}`")
        else:
            stamp = re.search(r"\d{4}-\d{2}-\d{2}T[\d:]+", meta.read_text())
            line("ok", f"{folder.name}/ as of {stamp.group(0) if stamp else '?'}")
    tsv = cfg.inventory_path / "entities.tsv"
    if tsv.exists() and "device_class" not in tsv.read_text().split("\n", 1)[0]:
        line("warn", "inventory has no device_class column", "run `ha-wb inventory` so garage doors and gates are guarded")

    claude = Path.home() / ".claude" / "settings.json"
    try:
        enabled = [k for k, on in json.loads(claude.read_text()).get("enabledPlugins", {}).items() if k.startswith(PLUGIN + "@") and on]
    except (OSError, ValueError):
        enabled = []
    codex = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    try:
        plugins = tomllib.loads(codex.read_text()).get("plugins", {})
        codex_on = any(k.startswith(PLUGIN + "@") and v.get("enabled") for k, v in plugins.items())
    except (OSError, ValueError):
        codex_on = False
    line("ok" if enabled or codex_on else "warn",
         "plugin enabled in " + (", ".join(x for x, on in (("Claude Code", enabled), ("Codex", codex_on)) if on) or "neither tool"),
         "" if enabled or codex_on else "the guard hooks only run where the plugin is installed and enabled")
    if codex_on:
        line("info", "Codex runs plugin hooks only after you trust them in /hooks (again after each update)")

    service = cfg.token_keychain_service
    has_token = bool(os.environ.get("HA_TOKEN") or os.environ.get("HA_TOKEN_FILE") or os.environ.get("HA_TOKEN_OP"))
    if not has_token and shutil.which("security"):
        try:
            has_token = subprocess.run(["security", "find-generic-password", "-s", service], capture_output=True,
                                       stdin=subprocess.DEVNULL, timeout=5).returncode == 0
        except subprocess.TimeoutExpired:  # locked keychain waiting for a password, e.g. on CI
            has_token = False
    line("ok" if has_token else "warn", "screenshot token " + ("found" if has_token else "missing"),
         "" if has_token else f"create keychain item '{service}' or set HA_TOKEN (only needed for screenshots)")
    print("\nAll essential checks passed." if not failed else "\nSome essential checks failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

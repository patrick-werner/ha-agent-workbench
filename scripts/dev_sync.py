#!/usr/bin/env python3
"""Refresh Codex's copy of this plugin after editing a local checkout.

    ha-wb dev-sync

Claude Code reads a plugin from a local marketplace folder directly (new sessions, or /reload-plugins).
Codex installs a copy into ~/.codex/plugins/cache/ and keeps using it until the plugin is reinstalled.
This reinstalls every Codex plugin entry that comes from a local marketplace pointing at this checkout.
Hooks changed? Trust them again in Codex's /hooks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "ha-agent-workbench"


def main() -> int:
    if not shutil.which("codex"):
        print("codex not found; nothing to do. (Claude Code: start a new session or run /reload-plugins.)")
        return 0
    cfg_file = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    try:
        cfg = tomllib.loads(cfg_file.read_text())
    except OSError:
        print(f"{cfg_file} not found; install the plugin in Codex first.")
        return 1
    local = [name for name, m in cfg.get("marketplaces", {}).items()
             if m.get("source_type") == "local" and Path(m.get("source", "")).expanduser().resolve() == ROOT]
    if not local:
        print(f"No Codex marketplace points at {ROOT}. Add it with:\n"
              f"  codex plugin marketplace add {ROOT}\n  codex plugin add {NAME}@<marketplace>")
        return 1
    done = 0
    for mkt in local:
        ident = f"{NAME}@{mkt}"
        if not cfg.get("plugins", {}).get(ident, {}).get("enabled"):
            continue
        subprocess.run(["codex", "plugin", "remove", ident], capture_output=True, text=True)
        r = subprocess.run(["codex", "plugin", "add", ident], capture_output=True, text=True)
        print(f"{ident}: " + ("reinstalled from " + str(ROOT) if r.returncode == 0 else f"failed: {r.stderr.strip()[:200]}"))
        done += r.returncode == 0
    if not done:
        print(f"{NAME} is not enabled from a local marketplace in Codex.")
        return 1
    print("Codex: if hooks changed, trust them again in /hooks. Claude Code: /reload-plugins or a new session.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

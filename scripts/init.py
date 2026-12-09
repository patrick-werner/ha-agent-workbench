#!/usr/bin/env python3
"""Set up the current folder as an ha-agent-workbench project. Existing files are never overwritten.

    ha-wb init [--no-agents-md]

Creates .ha-workbench.toml, changelog.md, backlog.md, docs/gotchas/README.md and, unless it
exists, AGENTS.md (Codex reads AGENTS.md; for Claude Code put `@AGENTS.md` into CLAUDE.md).
Afterwards run `ha-wb inventory` and `ha-wb mirror`.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
FILES = [("ha-workbench.toml", ".ha-workbench.toml"), ("changelog.md", "changelog.md"),
         ("backlog.md", "backlog.md"), ("gotchas/README.md", "docs/gotchas/README.md")]


def main() -> None:
    ap = argparse.ArgumentParser(prog="ha-wb init")
    ap.add_argument("--no-agents-md", action="store_true", help="do not create AGENTS.md")
    a = ap.parse_args()
    root = Path.cwd()
    files = FILES + ([] if a.no_agents_md else [("AGENTS.md", "AGENTS.md")])
    for src, dst in files:
        target = root / dst
        if target.exists():
            print(f"kept     {dst}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(TEMPLATES / src, target)
        print(f"created  {dst}")
    claude = root / "CLAUDE.md"
    if not a.no_agents_md and (not claude.exists() or "@AGENTS.md" not in claude.read_text()):
        print("hint     for Claude Code, add the line `@AGENTS.md` to CLAUDE.md")
    in_git = bool(shutil.which("git")) and subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=root,
                                                          capture_output=True, stdin=subprocess.DEVNULL).returncode == 0
    print("next     " + ("" if in_git else "git init && ") + "ha-wb inventory && ha-wb mirror")


if __name__ == "__main__":
    main()

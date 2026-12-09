#!/usr/bin/env python3
"""What changed in Home Assistant, read from the mirror's git history: one line per commit with its message
(with auto_commit the changelog entry, i.e. the reason) and the objects it touched, then what was pulled but
not committed yet.

    ha-wb changes                      the last 7 days
    ha-wb changes --since 2026-01-10   also 3d, 2w, 12h or anything git understands ("last friday")
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import wbconfig  # noqa: E402

STATUS = {"A": "new", "M": "changed", "D": "removed", "R": "renamed", "?": "new"}
SINGULAR = {"automations": "automation", "scripts": "script", "scenes": "scene"}
# Kinds mirrored as a single file: kind -> (file stem, name in the summary)
OBJECTS = {"energy": ("prefs", "energy preferences"), "resources": ("resources", "dashboard resources"),
           "zones": ("zones", "zones")}
MAX_COMMITS = 50


def since_arg(s: str) -> str:
    m = re.fullmatch(r"(\d+)\s*([hdw])", s.strip())
    return f"{m.group(1)} {dict(h='hours', d='days', w='weeks')[m.group(2)]} ago" if m else s


def object_name(rel: str) -> str | None:
    """automations/porch.yaml -> automation.porch; dashboards/x.yaml -> dashboard x; others as path."""
    if rel.endswith("_meta.md"):
        return None
    kind, _, rest = rel.partition("/")
    stem = rest.removesuffix(".yaml")
    if kind in SINGULAR and "/" not in stem:
        return f"{SINGULAR[kind]}.{stem}"
    if kind == "dashboards":
        return f"dashboard {stem}"
    if kind == "helpers":
        return f"helpers {stem}"
    if kind in OBJECTS and stem == OBJECTS[kind][0]:
        return OBJECTS[kind][1]
    return rel


def summarize(entries: list[tuple[str, str]]) -> str:
    """[(status letter, path in mirror)] -> 'changed automation.a, automation.b; new script.c'."""
    groups: dict[str, list[str]] = {}
    for st, rel in entries:
        name = object_name(rel)
        if name:
            groups.setdefault(STATUS.get(st[:1], "changed"), []).append(name)
    return "; ".join(f"{k} {', '.join(sorted(set(v)))}" for k, v in groups.items())


def main() -> int:
    ap = argparse.ArgumentParser(prog="ha-wb changes", description="What changed in HA, from the mirror's history")
    ap.add_argument("--since", default="7d", help="7d, 12h, 2w, a date, or anything git accepts (default 7d)")
    a = ap.parse_args()
    cfg = wbconfig.load()
    root, mirror = cfg.root, cfg.mirror_path
    git = lambda *args: subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)  # noqa: E731
    if git("rev-parse", "--is-inside-work-tree").returncode != 0:
        sys.exit("ha-wb changes reads the mirror's git history: run `git init` and commit after mirror pulls.")
    prefix = str(mirror.relative_to(root)) + "/"
    r = git("log", f"--since={since_arg(a.since)}", "--format=%x1e%h%x09%ad%x09%s",
            "--date=format-local:%Y-%m-%d %H:%M", "--name-status", "--", prefix)
    lines = []
    for rec in [x for x in r.stdout.split("\x1e") if x.strip()]:
        head, *files = rec.strip().splitlines()
        h, date, subject = (head.split("\t", 2) + ["", ""])[:3]
        entries = [(f.split("\t")[0], f.split("\t")[-1].removeprefix(prefix)) for f in files if "\t" in f]
        objects = summarize(entries)
        if objects:
            lines.append(f"{date}  {subject}  ({h})\n    {objects}")
    shown = lines[:MAX_COMMITS]
    print("\n".join(reversed(shown)) if shown else f"No committed changes in the mirror since {a.since}.")
    if len(lines) > MAX_COMMITS:
        print(f"(and {len(lines) - MAX_COMMITS} older commits; use a shorter --since)")
    st = git("status", "--porcelain", "--untracked-files=all", "--", prefix).stdout.splitlines()
    pending = summarize([(z[:2].strip() or "M", z[3:].split(" -> ")[-1].removeprefix(prefix)) for z in st])
    if pending:
        print(f"Not committed yet: {pending}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

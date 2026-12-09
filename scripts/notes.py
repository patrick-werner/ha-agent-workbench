#!/usr/bin/env python3
"""Keep the change journal and the backlog without reading them first.

    ha-wb note log "Text"                    entry under today's heading in the changelog (created if needed)
    ha-wb note todo "Section" "Text"         open item at the end of a backlog section
    ha-wb note done "Start of item" ["Text"] tick an open item; Text replaces it, the date is appended

A section matches its full heading, the heading without a trailing "(...)", or else its start.
The start of an item matches the text after "- [ ] ", bold asterisks ignored.
If either matches not exactly once, nothing is changed.
`done` also deletes ticked items older than done_retention_days; the changelog keeps their history.
File names come from .ha-workbench.toml (changelog, backlog).
With auto_commit = true, `log` commits the changelog together with the mirror and inventory, the entry as
message, so the mirror's git history (and `ha-wb restore --list`) reads as a list of reasons.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import wbconfig  # noqa: E402



def item(text: str, mark: str = "") -> list[str]:
    text = text.strip()
    if text.startswith("- "):
        text = text[2:]
    return f"- {mark}{text}".splitlines()


def write(path: Path, lines: list[str]) -> None:
    path.write_text(re.sub(r"\n{3,}", "\n\n", "\n".join(lines).rstrip("\n") + "\n"))


def read(path: Path, title: str) -> list[str]:
    if not path.exists():
        path.write_text(f"# {title}\n")
    return path.read_text().splitlines()


def log(path: Path, text: str, today: str) -> None:
    lines = read(path, "Changelog")
    head = f"## {today}"
    entry = item(text)
    if head in lines:
        i = lines.index(head) + 1
        while i < len(lines) and not lines[i].strip():
            i += 1
        lines[i:i] = entry + ([""] if i == len(lines) or lines[i].startswith("## ") else [])
    else:
        i = next((n for n, z in enumerate(lines) if z.startswith("## ")), len(lines))
        lines[i:i] = ([""] if i and lines[i - 1].strip() else []) + [head, "", *entry, ""]
    write(path, lines)
    print(f"{path.name}, {head}: {entry[0][:100]}")


def section(lines: list[str], name: str) -> tuple[int, int]:
    heads = [(n, z[3:].strip()) for n, z in enumerate(lines) if z.startswith("## ")]
    bare = lambda t: re.sub(r"\s*\([^)]*\)$", "", t)  # noqa: E731
    hits = [n for n, t in heads if name in (t, bare(t))] or [n for n, t in heads if t.lower().startswith(name.lower())]
    if len(hits) != 1:
        sys.exit(f"Aborted: section '{name}' matches {len(hits)} times. Sections: " + "; ".join(t for _, t in heads))
    start = hits[0]
    return start, next((n for n, _ in heads if n > start), len(lines))


def todo(path: Path, name: str, text: str) -> None:
    lines = read(path, "Backlog")
    start, end = section(lines, name)
    i = end
    while i > start + 1 and not lines[i - 1].strip():
        i -= 1
    entry = item(text, "[ ] ")
    lines[i:i] = ([""] if i == start + 1 else []) + entry
    write(path, lines)
    print(f"{path.name}, {lines[start]}: {entry[0][:100]}")


def done(path: Path, start: str, text: str | None, today: str, keep_days: int, marker: str = "done") -> None:
    lines = read(path, "Backlog")
    start = start.removeprefix("- [ ] ").lstrip("*")
    hits = [n for n, z in enumerate(lines) if z.startswith("- [ ] ") and z[6:].lstrip("*").startswith(start)]
    if len(hits) != 1:
        sys.exit(f"Aborted: '{start}' matches {len(hits)} open items." + "".join(f"\n  {lines[n][:100]}" for n in hits))
    n = hits[0]
    new = item(text, "[x] ") if text else [lines[n].replace("- [ ] ", "- [x] ", 1)]
    if len(new) != 1:
        sys.exit("Aborted: a backlog item is a single line.")
    lines[n] = f"{new[0]} ({marker} {today})"
    print(f"{path.name}: {lines[n][:100]}")
    limit = (dt.date.fromisoformat(today) - dt.timedelta(days=keep_days)).isoformat()
    ticked = re.compile(r"^- \[x\] .*\(" + re.escape(marker) + r" (\d{4}-\d{2}-\d{2})\)$")
    old = [z for z in lines if (m := ticked.match(z)) and m.group(1) <= limit]
    for z in old:
        print(f"  removed, older than {keep_days} days: {z[:90]}")
    write(path, [z for z in lines if z not in old])


def commit(cfg, text: str) -> None:
    """Commit changelog, mirror and inventory, nothing else; staged work on other files stays staged."""
    git = lambda *args: subprocess.run(["git", "-C", str(cfg.root), *args], capture_output=True, text=True)  # noqa: E731
    if git("rev-parse", "--is-inside-work-tree").returncode != 0:
        print("auto_commit: not a git repository, nothing committed")
        return
    paths = [str(p.relative_to(cfg.root)) for p in (cfg.changelog_path, cfg.mirror_path, cfg.inventory_path) if p.exists()]
    git("add", "-A", "--", *paths)
    if git("diff", "--cached", "--quiet", "--", *paths).returncode == 0:
        return
    first = text.strip().splitlines()[0] if text.strip() else "Changelog"
    r = git("commit", "-q", "-m", first[:200], "--", *paths)
    if r.returncode != 0:
        print(f"auto_commit failed: {(r.stderr or r.stdout).strip()[:300]}")
        return
    print(f"committed {git('rev-parse', '--short', 'HEAD').stdout.strip()}: {', '.join(paths)}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Changelog and backlog")
    ap.add_argument("--date", default=dt.date.today().isoformat(), help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("log", help="changelog entry under today's heading")
    p.add_argument("text")
    p = sub.add_parser("todo", help="new open backlog item")
    p.add_argument("section")
    p.add_argument("text")
    p = sub.add_parser("done", help="tick an open backlog item")
    p.add_argument("start")
    p.add_argument("text", nargs="?")
    a = ap.parse_args()
    cfg = wbconfig.load()
    if a.cmd == "log":
        log(cfg.changelog_path, a.text, a.date)
        if cfg.auto_commit:
            commit(cfg, a.text)
    elif a.cmd == "todo":
        todo(cfg.backlog_path, a.section, a.text)
    else:
        done(cfg.backlog_path, a.start, a.text, a.date, cfg.done_retention_days, cfg.done_marker)


if __name__ == "__main__":
    main()

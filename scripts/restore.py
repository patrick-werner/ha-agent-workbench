# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6"]
# ///
"""Undo through the mirror: find an earlier version of an automation, script, scene or dashboard in git and
print how to write it back. Never writes to Home Assistant itself; the agent makes the call, so the guard
hooks and the changelog reminder apply as for any other change.

    ha-wb restore automation.porch_light --list        versions in the mirror's git history
    ha-wb restore automation.porch_light               the version before the current one
    ha-wb restore automation.porch_light --at 2026-01-10       as it was at that time (or --at <commit>)
    ha-wb restore dashboard-home [--at ...]            a dashboard by its URL path

Automations, scripts and scenes come with the ha-mcp call and their config. A dashboard is too large for
that: its old config goes to a file, written back with `ha-wb dashboard push` (lock, diff, mirror).
Also restores objects that were deleted in HA, from their last mirrored version.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import wbconfig  # noqa: E402

KINDS = {"automation": "automations", "script": "scripts", "scene": "scenes", "dashboard": "dashboards"}
MAX_DIFF = 80


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def header(body: str) -> dict[str, str]:
    """`# key: value` lines the mirror writes above the YAML."""
    return {k: v.strip().strip("'\"") for k, v in re.findall(r"^# (\w+): (.+)$", body, flags=re.M)}


def versions(root: Path, rel: str) -> list[tuple[str, str, str]]:
    r = git(root, "log", "--format=%h%x09%ad%x09%s", "--date=format-local:%Y-%m-%d %H:%M", "--", rel)
    return [tuple(z.split("\t", 2)) for z in r.stdout.splitlines() if z.count("\t") == 2]  # type: ignore[misc]


def at_commit(root: Path, rev: str, rel: str) -> str | None:
    r = git(root, "show", f"{rev}:{rel}")
    return r.stdout if r.returncode == 0 else None


def write_call(kind: str, obj: str, old_head: dict, cur_head: dict, config: dict) -> str:
    """The ha-mcp call that writes the config back. Tool names and parameters live in scripts/ only."""
    name = obj.split(".", 1)[1]
    if kind == "automation":
        # An existing automation by its entity_id, a deleted one under its old config id.
        ident = f'entity_id="{obj}"' if cur_head else f'entity_id="{old_head.get("id") or config.get("id") or name}"'
        hash_ = f', config_hash="{cur_head["config_hash"]}"' if cur_head.get("config_hash") else ""
        return f"ha_config_set_automation({ident}{hash_}, config=<config below>)"
    hash_ = f', config_hash="{cur_head["config_hash"]}"' if cur_head.get("config_hash") else ""
    return f'ha_config_set_{kind}({kind}_id="{name}"{hash_}, config=<config below>)'


def restore_dashboard(url_path: str, old: str, current: str | None, config: dict, found, rev: str) -> int:
    meta = next((f"{d}  {s}" for h, d, s in found if rev and h.startswith(rev[:7])), rev)
    out = Path.home() / ".cache" / "ha-workbench" / "restore" / f"{url_path}.{rev[:7]}.yaml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True, width=120))
    print(f"dashboard {url_path}: version {meta} ({rev})")
    if current is None:
        print("The dashboard no longer exists in HA; pushing recreates it.")
    else:
        strip = lambda t: [z for z in t.splitlines() if not z.startswith("# ")]  # noqa: E731
        diff = list(difflib.unified_diff(strip(current), strip(old), "current", "restored", lineterm="", n=1))[2:]
        print(f"Changes from the current mirror ({sum(z[:1] in '+-' for z in diff)} lines):")
        print("\n".join(diff[:MAX_DIFF]) + (f"\n... {len(diff) - MAX_DIFF} more lines" if len(diff) > MAX_DIFF else ""))
    print(f"\nOld config saved to {out}")
    print(f"Check it: ha-wb dashboard push {url_path} {out} --dry")
    print(f"Write it back: ha-wb dashboard push {url_path} {out}")
    print(f"Then `ha-wb note log \"Restored dashboard {url_path} to {meta.split('  ')[0]}: <why>\"`.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="ha-wb restore", description="Earlier version of an automation, script, scene or dashboard")
    ap.add_argument("object", help="automation.<id>, script.<id>, scene.<id>, or a dashboard's URL path")
    ap.add_argument("--list", action="store_true", help="list the mirrored versions")
    ap.add_argument("--at", help="a commit, or a time like 2026-01-10 or '2026-01-10 18:00' (version valid then)")
    a = ap.parse_args()

    cfg = wbconfig.load()
    obj = a.object.lower()
    if "." not in obj:  # a dashboard by its URL path, e.g. dashboard-home
        kind, name = "dashboard", obj.removeprefix("dashboards/").removesuffix(".yaml")
        obj = name
    else:
        kind, _, name = obj.partition(".")
    if kind not in KINDS or not name or kind == "dashboard" and "." in a.object:
        sys.exit("Only automation.<id>, script.<id>, scene.<id> and dashboards (by URL path) can be restored.")
    if git(cfg.root, "rev-parse", "--is-inside-work-tree").returncode != 0:
        sys.exit("Restoring needs the mirror's git history: run `git init` and commit after each mirror pull.")
    path = cfg.mirror_path / KINDS[kind] / f"{name}.yaml"
    rel = str(path.relative_to(cfg.root))
    current = path.read_text() if path.exists() else None
    found = versions(cfg.root, rel)
    if not found:
        sys.exit(f"{rel} has no history in git yet. Commit the mirror after pulls to be able to restore.")

    if a.list:
        if current is not None and current != at_commit(cfg.root, "HEAD", rel):
            print("(working copy)      differs from the last commit")
        if current is None:
            print("(working copy)      deleted: no longer in HA")
        for h, date, subject in found:
            print(f"{h}  {date}  {subject}")
        return 0

    if a.at and re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?", a.at):
        r = git(cfg.root, "log", "-1", "--format=%h", f"--before={a.at}", "--", rel)
        candidates = [r.stdout.strip()] if r.stdout.strip() else []
    elif a.at:
        candidates = [a.at]
    else:
        candidates = [h for h, _, _ in found]
    # Compare configs, not file text: a pull that only rewrote the header comments is not a version.
    cur_config = yaml.safe_load(current) if current is not None else None
    old, rev = None, None
    for c in candidates:
        body = at_commit(cfg.root, c, rel)
        if body is not None and (current is None or yaml.safe_load(body) != cur_config):
            old, rev = body, c
            break
        if a.at:
            sys.exit(f"{obj} at {a.at} is the same as the current version." if body is not None
                     else f"No version of {obj} at {a.at}.")
    if old is None:
        sys.exit(f"No earlier version of {obj} found: the mirror holds only the current one.")

    old_head, cur_head = header(old), header(current or "")
    config = yaml.safe_load(old)
    if kind == "dashboard":
        return restore_dashboard(obj, old, current, config, found, rev)
    meta = next((f"{d}  {s}" for h, d, s in found if rev and h.startswith(rev[:7])), rev)
    print(f"{obj}: version {meta} ({rev})")
    if current is None:
        print("The object no longer exists in HA; this recreates it.")
    else:
        strip = lambda t: [z for z in t.splitlines() if not z.startswith("# ")]  # noqa: E731
        diff = list(difflib.unified_diff(strip(current), strip(old), "current", "restored", lineterm="", n=1))[2:]
        print("Changes from the current mirror:")
        print("\n".join(diff[:MAX_DIFF]) + (f"\n... {len(diff) - MAX_DIFF} more lines" if len(diff) > MAX_DIFF else ""))
    print(f"\nWrite it back with {write_call(kind, obj, old_head, cur_head, config)}.")
    print("Pull the mirror first if it may be stale (a rejected config_hash means HA changed since the last pull).")
    print(f"Then `ha-wb mirror {obj}` and `ha-wb note log \"Restored {obj} to {meta.split('  ')[0]}: <why>\"`.")
    print("\nconfig:")
    print(json.dumps(config, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

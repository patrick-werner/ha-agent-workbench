#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6"]
# ///
"""Write a dashboard to Home Assistant safely: one path for generator scripts, edited files and undo.

    ha-wb dashboard push dashboard-home home.yaml --dry      diff against the mirror, write nothing
    ha-wb dashboard push dashboard-home home.yaml            write it, then update the mirror
    ha-wb dashboard push dashboard-home home.yaml --screenshot [--view V]   before and after in one PNG

Steps:
  lock      if the dashboard changed in HA since the last mirror pull (config_hash differs), stop instead of
            overwriting that change; --force writes anyway
  diff      what changes against the mirror; nothing to change means nothing is written
  --dry     write nothing; with --check-templates also evaluate every Jinja template of the config in HA
  write     ha_config_set_dashboard with the config_hash; a new dashboard gets --title and --icon
  mirror    pull this dashboard into the mirror again

Generator scripts call haclient.publish_dashboard(url_path, config, ...), which runs this command.
"""

from __future__ import annotations

import argparse
import difflib
import json
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import wbconfig  # noqa: E402
from haclient import Client, ToolError  # noqa: E402
from mirror import Dumper, not_found, pull_dashboard  # noqa: E402

SCRIPTS = Path(__file__).parent
MAX_DIFF = 400


def dump(config) -> list[str]:
    return yaml.dump(config, Dumper=Dumper, allow_unicode=True, sort_keys=False, width=120).splitlines()


def mirror_file(cfg: wbconfig.Config, url_path: str) -> Path:
    return cfg.mirror_path / "dashboards" / f"{url_path}.yaml"


def mirror_hash(path: Path) -> str | None:
    if not path.exists():
        return None
    for line in path.read_text().splitlines()[:6]:
        if line.startswith("# config_hash:"):
            return line.split(":", 1)[1].strip()
    return None


def templates_in(node, out: list[str]) -> list[str]:
    if isinstance(node, dict):
        for v in node.values():
            templates_in(v, out)
    elif isinstance(node, list):
        for v in node:
            templates_in(v, out)
    elif isinstance(node, str) and ("{{" in node or "{%" in node) and node not in out:
        out.append(node)
    return out


def check_templates(c: Client, templates: list[str]) -> int:
    bad = 0
    for t in templates:
        try:
            r = c.call("ha_eval_template", template=t, strict=True)
        except ToolError as e:
            r = {"success": False, "error": str(e)}
        r = r.get("data", r) if isinstance(r, dict) else {}
        ok = bool(r.get("success"))
        bad += not ok
        shown = " ".join(t.split())
        print(f"  template {'ok ' if ok else 'ERR'}  {shown[:90]}" + ("" if ok else f"  -> {str(r.get('error'))[:160]}"))
    return bad


def screenshot(url_path: str, view: str | None, label: str) -> Path | None:
    """Screenshot through `ha-wb screenshot`, renamed to <name>.<label>.png in its output folder."""
    cmd = ["uv", "run", "--quiet", "--script", str(SCRIPTS / "screenshot.py"), url_path] + (["--view", view] if view else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    lines = r.stdout.strip().splitlines()
    if r.returncode != 0 or not lines or not Path(lines[-1]).exists():
        print(f"  note: no screenshot ({(r.stderr.strip() or r.stdout.strip())[-200:]})")
        return None
    shot = Path(lines[-1])
    return shot.replace(shot.with_name(f"{shot.stem}.{label}.png"))


def push(url_path: str, config: dict, *, title: str | None = None, icon: str | None = None,
         templates: list[str] | None = None, dry: bool = False, force: bool = False, shots: bool = False,
         view: str | None = None, check_all: bool = False) -> int:
    if not isinstance(config, dict) or not config:
        sys.exit("The config is empty or not a mapping (it needs at least `views:`).")
    cfg = wbconfig.load()
    c = Client()
    try:
        current = c.call("ha_config_get_dashboard", url_path=url_path)
        current = current.get("data", current)
    except ToolError as e:
        if not not_found(e):
            raise
        current = None
    ha_hash = current.get("config_hash") if current else None
    mfile = mirror_file(cfg, url_path)
    m_hash = mirror_hash(mfile)

    # lock: a change made in HA since the last mirror pull must not be overwritten unseen
    if current is not None and not force:
        if m_hash is None:
            print(f"Stopped: {url_path} exists in HA but not in the mirror. Run `ha-wb mirror dashboards` first, "
                  "or use --force.")
            return 1
        if ha_hash and ha_hash != m_hash:
            print(f"Stopped: {url_path} was changed in HA since the last mirror pull. Run `ha-wb mirror dashboards`, "
                  "look at the diff, take the change over, then push again (or --force to overwrite it).")
            return 1

    base = (yaml.safe_load(mfile.read_text()) if mfile.exists() else None) or \
        ((current or {}).get("config") if current else None) or {}
    if base == config:
        print(f"No change: {url_path} in HA already has this config.")
        return 0
    diff = list(difflib.unified_diff(dump(base) if base else [], dump(config), "mirror" if mfile.exists() else "HA",
                                     "new", n=2, lineterm=""))
    added = sum(1 for z in diff if z.startswith("+") and not z.startswith("+++"))
    removed = sum(1 for z in diff if z.startswith("-") and not z.startswith("---"))
    summary = f"{url_path}: +{added} -{removed} lines" + ("" if current else " (new dashboard)")

    if dry:
        print(summary)
        print("\n".join(diff[:MAX_DIFF]))
        if len(diff) > MAX_DIFF:
            print(f"... {len(diff) - MAX_DIFF} more diff lines")
        todo = list(templates or []) + (templates_in(config, []) if check_all else [])
        bad = check_templates(c, list(dict.fromkeys(todo))) if todo else 0
        print(f"Dry run: nothing written.{f' {bad} template(s) failed.' if bad else ''}")
        return 1 if bad else 0

    before = screenshot(url_path, view, "before") if shots and current else None
    kw: dict = {"url_path": url_path, "config": config}
    if ha_hash:
        kw["config_hash"] = ha_hash
    elif url_path not in ("default", "lovelace"):  # the default dashboard has no metadata
        kw.update(title=title or url_path.replace("dashboard-", "").replace("-", " ").title(), icon=icon,
                  show_in_sidebar=True, require_admin=False)
        kw = {k: v for k, v in kw.items() if v is not None}
    try:
        r = c.write("ha_config_set_dashboard", **kw)
    except ToolError as e:
        print(f"Write failed: {str(e)[:300]}")
        return 2
    files = pull_dashboard(c, url_path)
    for rel, content in files.items():
        path = cfg.mirror_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    new_hash = r.get("config_hash") if isinstance(r, dict) else None
    print(f"Wrote {summary}" + (f", config_hash {new_hash}" if new_hash else "") + "; mirror updated.")
    if shots:
        after = screenshot(url_path, view, "after")
        if before and after:
            out = before.with_name(before.name.replace(".before.png", ".before-after.png"))
            r2 = subprocess.run(["uv", "run", "--quiet", "--script", str(SCRIPTS / "screenshot.py"), "--compose",
                                 str(before), str(after), "--labels", "before,after", "--out", str(out)],
                                capture_output=True, text=True)
            print(r2.stdout.strip() if r2.returncode == 0 else f"  note: could not combine ({r2.stderr.strip()[-200:]})")
        elif after:
            print(after)
    return 0


def load_file(path: str):
    text = Path(path).read_text() if path != "-" else sys.stdin.read()
    return json.loads(text) if path.endswith(".json") else yaml.safe_load(text)


def main() -> int:
    ap = argparse.ArgumentParser(prog="ha-wb dashboard", description="Write a dashboard to HA safely")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("push", help="write a dashboard config from a file, after a lock check and a diff")
    p.add_argument("url_path", help="e.g. dashboard-home")
    p.add_argument("file", nargs="?", help="config as YAML or JSON (- for stdin)")
    p.add_argument("--dry", action="store_true", help="show the diff, write nothing")
    p.add_argument("--force", action="store_true", help="write even if the dashboard changed in HA since the mirror")
    p.add_argument("--check-templates", action="store_true", help="with --dry: evaluate every Jinja template in HA")
    p.add_argument("--screenshot", action="store_true", help="screenshots before and after, side by side")
    p.add_argument("--view", help="view for --screenshot (default the first)")
    p.add_argument("--title", help="title of a new dashboard")
    p.add_argument("--icon", help="icon of a new dashboard, e.g. mdi:home")
    p.add_argument("--spec", help=argparse.SUPPRESS)  # JSON from publish_dashboard: config, title, icon, templates
    a = ap.parse_args()
    if a.spec:
        spec = json.loads(Path(a.spec).read_text())
        config, title, icon, templates = spec["config"], spec.get("title"), spec.get("icon"), spec.get("templates")
    elif a.file:
        config, title, icon, templates = load_file(a.file), a.title, a.icon, None
    else:
        ap.error("give a file with the config")
    return push(a.url_path, config, title=a.title or title, icon=a.icon or icon, templates=templates, dry=a.dry,
                force=a.force, shots=a.screenshot, view=a.view, check_all=a.check_templates)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ToolError as e:
        print(f"dashboard push failed: {str(e)[:300]}", file=sys.stderr)
        sys.exit(2)

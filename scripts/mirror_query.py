# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6"]
# ///
"""Questions answered from the mirror alone, without calling Home Assistant (no tokens, no MCP).

    ha-wb who cover.living_room           who triggers on, reads, sets, runs or shows this entity
    ha-wb who 'cover.*' --conflicts       entities set by more than one automation
    ha-wb timeline                        time and sun triggers of all automations, in order of the day

Entity ids are recognised against the inventory, so service names like light.turn_on are not taken for
entities. Roles: trigger (in a trigger), reads (conditions, templates), sets (target of a service call,
or a scene's entity), runs (a script or scene it starts), shows (on a dashboard), input (blueprint input).
"""

from __future__ import annotations

import argparse
import csv
import fnmatch
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import wbconfig  # noqa: E402

ID = re.compile(r"\b[a-z_]+\.[a-z0-9_]+\b")
READ_KEYS = {"conditions", "condition", "if", "while", "until", "wait_template", "value_template", "variables",
             "wait_for_trigger", "availability", "state", "template"}
ROLE_ORDER = ["trigger", "reads", "input", "sets", "runs", "shows"]


def load(path: Path):
    try:
        return yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError):
        return None


def mentions(value, known: set[str]) -> set[str]:
    found: set[str] = set()
    if isinstance(value, str):
        found |= {m for m in ID.findall(value.lower()) if m in known}
    elif isinstance(value, dict):
        for k, v in value.items():
            found |= mentions(k, known) | mentions(v, known)
    elif isinstance(value, list):
        for v in value:
            found |= mentions(v, known)
    return found


def walk_actions(node, known: set[str], uses: dict[str, set[str]]) -> None:
    """Service calls set their targets and run scripts or scenes; everything in conditions is read."""
    if isinstance(node, list):
        for n in node:
            walk_actions(n, known, uses)
        return
    if not isinstance(node, dict):
        return
    svc = node.get("action") or node.get("service")
    if isinstance(svc, str) and "." in svc:
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        targets = mentions({"t": node.get("target"), "e": node.get("entity_id"), "d": data.get("entity_id")}, known)
        domain = svc.split(".", 1)[0].lower()
        if domain == "script" and svc.lower() not in ("script.turn_on", "script.turn_off", "script.toggle", "script.reload"):
            uses.setdefault("runs", set()).add(svc.lower())
        if domain in ("script", "scene") and svc.lower().endswith((".turn_on", ".toggle")):
            uses.setdefault("runs", set()).update(targets)
        else:
            uses.setdefault("sets", set()).update(targets)
        uses.setdefault("reads", set()).update(mentions({k: v for k, v in data.items() if k != "entity_id"}, known))
        return
    for k, v in node.items():
        if k in READ_KEYS:
            uses.setdefault("reads", set()).update(mentions(v, known))
        else:
            walk_actions(v, known, uses)


def automation_uses(cfg: dict, known: set[str]) -> dict[str, set[str]]:
    uses: dict[str, set[str]] = {}
    if isinstance(cfg.get("use_blueprint"), dict):
        uses["input"] = mentions(cfg["use_blueprint"].get("input"), known)
        return uses
    uses["trigger"] = mentions(cfg.get("triggers", cfg.get("trigger")), known)
    uses["reads"] = mentions({"c": cfg.get("conditions", cfg.get("condition")), "v": cfg.get("variables")}, known)
    walk_actions(cfg.get("actions", cfg.get("action")), known, uses)
    return uses


def index(cfg: wbconfig.Config) -> tuple[dict[str, dict[str, set[str]]], set[str]]:
    """{object: {role: entities}} over the whole mirror, and the known entity ids."""
    known: set[str] = set()
    tsv = cfg.inventory_path / "entities.tsv"
    if tsv.exists():
        with tsv.open(newline="") as f:
            known = {r["entity_id"].lower() for r in csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE)}
    m = cfg.mirror_path
    for kind in ("automations", "scripts", "scenes"):
        known |= {f"{kind[:-1]}.{p.stem}" for p in (m / kind).glob("*.yaml")}
    if not known:
        sys.exit("No inventory: run `ha-wb inventory` so entity ids can be told from service names.")
    objects: dict[str, dict[str, set[str]]] = {}
    for p in sorted((m / "automations").glob("*.yaml")):
        c = load(p)
        if isinstance(c, dict):
            objects[f"automation.{p.stem}"] = automation_uses(c, known)
    for p in sorted((m / "scripts").glob("*.yaml")):
        c = load(p)
        if isinstance(c, dict):
            uses: dict[str, set[str]] = {}
            if isinstance(c.get("use_blueprint"), dict):
                uses["input"] = mentions(c["use_blueprint"].get("input"), known)
            walk_actions(c.get("sequence"), known, uses)
            objects[f"script.{p.stem}"] = uses
    for p in sorted((m / "scenes").glob("*.yaml")):
        c = load(p)
        if isinstance(c, dict):
            objects[f"scene.{p.stem}"] = {"sets": mentions(list((c.get("entities") or {}).keys()), known)}
    for p in sorted((m / "dashboards").glob("*.yaml")):
        objects[f"dashboard {p.stem}"] = {"shows": mentions(load(p), known)}
    for p in sorted((m / "helpers").glob("*.yaml")):
        items = load(p)
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict):
                own = (it.get("entity_id") or it.get("title") or it.get("name") or it.get("id") or "?")
                objects[f"helper {p.stem}: {own}"] = {"reads": mentions(it, known) - {str(own).lower()}}
    for p in sorted((m / "yaml").rglob("*.yaml")) if (m / "yaml").exists() else []:
        if "blueprints" not in p.parts:
            objects[f"file {p.relative_to(m)}"] = {"reads": mentions(load(p), known)}
    return objects, known


def who(cfg: wbconfig.Config, patterns: list[str], conflicts: bool) -> None:
    objects, known = index(cfg)
    pats = [p.lower() for p in patterns]
    match = lambda e: any(fnmatch.fnmatch(e, p) for p in pats)  # noqa: E731
    by_entity: dict[str, dict[str, list[str]]] = {}
    for obj, uses in objects.items():
        for role, ents in uses.items():
            for e in ents:
                if e != obj and match(e):
                    by_entity.setdefault(e, {}).setdefault(role, []).append(obj)
    if conflicts:
        hits = {e: sorted(o for o in r.get("sets", []) if o.startswith("automation."))
                for e, r in by_entity.items()}
        hits = {e: o for e, o in hits.items() if len(o) > 1}
        for e, objs in sorted(hits.items()):
            print(f"{e}: set by {len(objs)} automations: {', '.join(objs)}")
        if not hits:
            print("No entity matching these patterns is set by more than one automation.")
        return
    if not by_entity:
        print("Not used anywhere in the mirror." + ("" if any(match(e) for e in known) else " (Unknown entity id.)"))
        return
    for e, roles in sorted(by_entity.items()):
        print(e)
        for role in ROLE_ORDER:
            if role in roles:
                print(f"  {role:8} {', '.join(sorted(set(roles[role])))}")
        setters = sorted({o for o in roles.get("sets", []) if o.startswith("automation.")})
        if len(setters) > 1:
            print(f"  note     set by {len(setters)} automations: check that they do not work against each other")


def clock(v: str) -> str:
    return v[:5] if re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", v) else v


def timeline(cfg: wbconfig.Config) -> None:
    fixed, sun, other = [], [], []
    for p in sorted((cfg.mirror_path / "automations").glob("*.yaml")):
        c = load(p)
        if not isinstance(c, dict):
            continue
        obj = f"automation.{p.stem}"
        alias = c.get("alias") or ""
        note = ""
        for cond in c.get("conditions", c.get("condition")) or []:
            if isinstance(cond, dict) and cond.get("condition") == "time":
                parts = []
                if cond.get("weekday"):
                    wd = cond["weekday"]
                    parts.append(",".join(wd) if isinstance(wd, list) else str(wd))
                if cond.get("after") or cond.get("before"):
                    parts.append(f"{clock(str(cond.get('after', '')))}-{clock(str(cond.get('before', '')))}")
                note = f"  [only {' '.join(parts)}]" if parts else ""
        if isinstance(c.get("use_blueprint"), dict):
            times = sorted({clock(v) for v in (c["use_blueprint"].get("input") or {}).values()
                            if isinstance(v, str) and re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", v)})
            for t in times:
                fixed.append((t, f"{t}  {obj}  {alias}  (blueprint input)"))
            continue
        trig = c.get("triggers", c.get("trigger")) or []
        for t in trig if isinstance(trig, list) else [trig]:
            if not isinstance(t, dict):
                continue
            kind = t.get("trigger") or t.get("platform")
            if kind == "time":
                ats = t.get("at") if isinstance(t.get("at"), list) else [t.get("at")]
                for at in ats:
                    if isinstance(at, str) and re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", at):
                        fixed.append((at.zfill(8), f"{clock(at)}  {obj}  {alias}{note}"))
                    elif at:
                        other.append(f"time from {at if isinstance(at, str) else at.get('entity_id', at)}  {obj}  {alias}{note}")
            elif kind == "sun":
                off = str(t.get("offset") or "")
                sun.append((0 if t.get("event") == "sunrise" else 1, off,
                            f"{t.get('event')}{(' ' + off) if off else ''}  {obj}  {alias}{note}"))
            elif kind == "time_pattern":
                spec = " ".join(f"{k}={t[k]}" for k in ("hours", "minutes", "seconds") if k in t)
                other.append(f"every {spec}  {obj}  {alias}{note}")
            elif kind == "calendar":
                other.append(f"calendar {t.get('entity_id')} {t.get('event', '')}  {obj}  {alias}{note}")
    if fixed:
        print("Fixed times")
        print("\n".join(f"  {line}" for _, line in sorted(fixed)))
    if sun:
        print("Sun")
        print("\n".join(f"  {line}" for *_, line in sorted(sun)))
    if other:
        print("Other")
        print("\n".join(f"  {line}" for line in other))
    if not (fixed or sun or other):
        print("No automation in the mirror has a time or sun trigger.")


def main() -> None:
    ap = argparse.ArgumentParser(prog="ha-wb", description="Questions answered from the mirror")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("who", help="who triggers on, reads, sets, runs or shows an entity")
    w.add_argument("entity", nargs="+", help="entity ids or glob patterns, e.g. 'cover.*'")
    w.add_argument("--conflicts", action="store_true", help="only entities set by more than one automation")
    sub.add_parser("timeline", help="time and sun triggers in order of the day")
    a = ap.parse_args()
    cfg = wbconfig.load()
    if a.cmd == "who":
        who(cfg, a.entity, a.conflicts)
    else:
        timeline(cfg)


if __name__ == "__main__":
    main()

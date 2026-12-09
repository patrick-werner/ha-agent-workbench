# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6"]
# ///
"""Questions answered from the mirror alone, without calling Home Assistant (no tokens, no MCP).

    ha-wb who cover.living_room           who triggers on, reads, sets, runs or shows this entity
    ha-wb who 'cover.*' --conflicts       entities set by more than one automation
    ha-wb timeline                        time and sun triggers of all automations, in order of the day
    ha-wb refs                            references to entities that do not exist (renamed, deleted) or are
                                          disabled; exit 1 if any is missing
    ha-wb outline dashboard-home          views, sections and cards one line each: path, type, title, entities
    ha-wb outline dashboard-home --part views.0.sections.1.cards.2    only that part, as YAML

Entity ids are recognised against the inventory, so service names like light.turn_on are not taken for
entities. refs looks only where an entity id must be (entity_id, entity, entities, target, scene entities,
energy statistics, blueprint inputs, and states('...'), is_state('...'), states.x.y in templates), so text
that merely looks like an id is not reported. Roles: trigger (in a trigger), reads (conditions, templates), sets (target of a service call,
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


class Loader(yaml.SafeLoader):
    """Reads HA's YAML tags (!include, !secret, !input, ...) as None instead of failing on them."""


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def load(path: Path):
    try:
        return yaml.load(path.read_text(), Loader=Loader)  # noqa: S506 - a SafeLoader subclass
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


FULL_ID = re.compile(r"[a-z_]+\.[a-z0-9_]+")
ENTITY_KEYS = {"entity_id", "entity_ids", "entity", "entities", "camera_image", "source"}
TEMPLATE_REFS = [re.compile(r"""\b(?:states|is_state|state_attr|is_state_attr|has_value|state_translated|expand)"""
                            r"""\(\s*['"]([a-z_]+\.[a-z0-9_]+)['"]"""),
                 re.compile(r"\bstates\.([a-z_]+\.[a-z0-9_]+)\b")]
# In template and JavaScript code, an id in quotes counts too ({% set e = 'sensor.x' %}, const ids = ['sensor.x']),
# unless it is a service name.
QUOTED_ID = re.compile(r"""['"]([a-z_]+\.[a-z0-9_]+)['"]""")
CODE_MARKS = ("{{", "{%", "[[[", "=>", "hass.states", "const ", "let ")
SERVICE_VERBS = {"turn_on", "turn_off", "toggle", "reload", "press", "set_value", "select_option", "select_next",
                 "select_previous", "increment", "decrement", "reset", "open", "close", "lock", "unlock", "trigger",
                 "start", "stop", "pause", "set_temperature", "set_hvac_mode", "set_preset_mode", "set_fan_mode",
                 "open_cover", "close_cover", "stop_cover", "set_cover_position", "set_cover_tilt_position",
                 "open_cover_tilt", "close_cover_tilt", "set_percentage", "set_datetime", "set_options",
                 "send_command", "install", "skip", "play_media", "media_play", "media_pause", "media_stop",
                 "volume_set", "volume_mute", "return_to_base", "locate", "clean_spot", "start_mowing", "dock",
                 "send_message", "create", "dismiss", "set_level", "add_item", "update_item", "remove_item",
                 "get_items", "get_forecasts", "get_events", "snapshot", "apply", "turn_on_off"}
# Entity domains of Home Assistant; anything else in an entity position is no entity (a service, a file name).
ENTITY_DOMAINS = {
    "ai_task", "air_quality", "alarm_control_panel", "assist_satellite", "automation", "binary_sensor", "button",
    "calendar", "camera", "climate", "conversation", "counter", "cover", "date", "datetime", "device_tracker",
    "event", "fan", "geo_location", "group", "humidifier", "image", "image_processing", "input_boolean",
    "input_button", "input_datetime", "input_number", "input_select", "input_text", "lawn_mower", "light", "lock",
    "media_player", "notify", "number", "person", "plant", "remote", "scene", "schedule", "script", "select",
    "sensor", "siren", "stt", "sun", "switch", "text", "time", "timer", "todo", "tts", "update", "vacuum", "valve",
    "wake_word", "water_heater", "weather", "zone"}


def ids_in(value) -> set[str]:
    """Entity ids in a value that must hold entity ids: a string (also "a, b"), a list, or a dict keyed by them."""
    if isinstance(value, str):
        if "{{" in value or "{%" in value:
            return set()  # a template picks the entity at run time
        return {p.strip().lower() for p in value.split(",") if FULL_ID.fullmatch(p.strip().lower())}
    if isinstance(value, list):
        return set().union(*(ids_in(v) for v in value if isinstance(v, str))) if value else set()
    if isinstance(value, dict):  # scene entities: {light.kitchen: {state: on}}
        return {k.lower() for k in value if isinstance(k, str) and FULL_ID.fullmatch(k.lower())}
    return set()


def refs_in(node) -> set[str]:
    """Every entity id the node refers to, found only where the structure says an entity id goes."""
    found: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            key = str(k)
            if key in ENTITY_KEYS or key.startswith(("stat_", "entity_energy")):
                found |= ids_in(v)
            if key == "use_blueprint" and isinstance(v, dict):
                found |= blueprint_ids(v.get("input"))
            found |= refs_in(v)
    elif isinstance(node, list):
        for v in node:
            found |= refs_in(v)
    elif isinstance(node, str):
        for rx in TEMPLATE_REFS:
            found |= {m.lower() for m in rx.findall(node)}
        if any(mark in node for mark in CODE_MARKS):
            found |= {m.lower() for m in QUOTED_ID.findall(node) if m.split(".", 1)[1] not in SERVICE_VERBS}
    return found


def blueprint_ids(inputs) -> set[str]:
    """Blueprint inputs have free names: take every value that is exactly an entity id."""
    if isinstance(inputs, dict):
        return set().union(*(blueprint_ids(v) for v in inputs.values())) if inputs else set()
    if isinstance(inputs, list):
        return set().union(*(blueprint_ids(v) for v in inputs)) if inputs else set()
    return ids_in(inputs) if isinstance(inputs, str) else set()


def mirror_objects(cfg: wbconfig.Config):
    """(name, content) of every object in the mirror that can refer to entities."""
    m = cfg.mirror_path
    single = {"automations": "automation.", "scripts": "script.", "scenes": "scene."}
    for kind, prefix in single.items():
        for p in sorted((m / kind).glob("*.yaml")):
            yield f"{prefix}{p.stem}", load(p)
    for p in sorted((m / "dashboards").glob("*.yaml")):
        yield f"dashboard {p.stem}", load(p)
    for p in sorted((m / "helpers").glob("*.yaml")):
        yield f"helpers {p.stem}", load(p)
    if (m / "energy" / "prefs.yaml").exists():
        yield "energy preferences", load(m / "energy" / "prefs.yaml")
    for p in sorted((m / "yaml").rglob("*.yaml")) if (m / "yaml").exists() else []:
        if "blueprints" not in p.parts:  # blueprints name their entities through !input
            yield f"file {p.relative_to(m).as_posix()}", load(p)


def refs(cfg: wbconfig.Config) -> int:
    tsv = cfg.inventory_path / "entities.tsv"
    if not tsv.exists():
        sys.exit("No inventory: run `ha-wb inventory` first.")
    with tsv.open(newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))
    known = {r["entity_id"].lower() for r in rows}
    disabled = {r["entity_id"].lower() for r in rows if "disabled" in (r.get("flags") or "").split(",")}
    m = cfg.mirror_path
    for kind in ("automations", "scripts", "scenes"):
        known |= {f"{kind[:-1]}.{p.stem}" for p in (m / kind).glob("*.yaml")}
    domains = ENTITY_DOMAINS | {e.split(".", 1)[0] for e in known}
    missing: dict[str, set[str]] = {}
    off: dict[str, set[str]] = {}
    for name, content in mirror_objects(cfg):
        for e in refs_in(content):
            if e.split(".", 1)[0] not in domains or e == name:
                continue  # not an entity domain: a service, attribute path or file name
            if e not in known:
                missing.setdefault(e, set()).add(name)
            elif e in disabled:
                off.setdefault(e, set()).add(name)
    for title, hits in (("Missing (not in the inventory)", missing), ("Disabled", off)):
        if hits:
            print(title)
            for e, objs in sorted(hits.items()):
                print(f"  {e}  <- {', '.join(sorted(objs))}")
    if missing or off:
        meta = cfg.inventory_path / "_meta.md"
        stamp = next((z.split(":", 1)[1].strip() for z in meta.read_text().splitlines() if z.startswith("- As of:")),
                     "") if meta.exists() else ""
        print(f"{len(missing)} missing, {len(off)} disabled. Inventory as of {stamp or '?'}: "
              "after adding entities, run `ha-wb inventory` first.")
    else:
        print("Every entity the mirror refers to exists and is enabled.")
    return 1 if missing else 0


def card_line(card) -> str:
    """type, title and entities of one card, without the cards nested in it."""
    if not isinstance(card, dict):
        return short(card)
    kind = str(card.get("type") or "?").removeprefix("custom:")
    if card.get("card_type"):  # Bubble Card
        kind += f" {card['card_type']}"
    label = next((card[k] for k in ("heading", "title", "name", "primary", "label", "hash") if isinstance(card.get(k), str)), "")
    own = {k: v for k, v in card.items() if k not in ("cards", "card")}
    ents = sorted(refs_in(own))
    if "{{" in label or "{%" in label:
        label = "(template)"
    parts = [kind] + ([f'"{short(label, 40)}"'] if label else [])
    if ents:
        parts.append(", ".join(ents[:3]) + (f" +{len(ents) - 3}" if len(ents) > 3 else ""))
    return "  ".join(parts)


def short(v, n: int = 40) -> str:
    s = " ".join(str(v).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def outline_cards(cards, path: str, out: list[tuple[str, str]]) -> None:
    for i, card in enumerate(cards if isinstance(cards, list) else []):
        p = f"{path}.{i}"
        out.append((p, card_line(card)))
        if isinstance(card, dict):
            outline_cards(card.get("cards"), f"{p}.cards", out)
            if isinstance(card.get("card"), dict):
                out.append((f"{p}.card", card_line(card["card"])))
                outline_cards(card["card"].get("cards"), f"{p}.card.cards", out)


def dashboard_file(cfg: wbconfig.Config, name: str) -> Path:
    d = cfg.mirror_path / "dashboards"
    path = d / f"{name.removesuffix('.yaml')}.yaml"
    if not path.exists():
        have = ", ".join(sorted(p.stem for p in d.glob("*.yaml"))) or "none, run `ha-wb mirror dashboards`"
        sys.exit(f"No dashboard '{name}' in the mirror. Dashboards: {have}")
    return path


def outline(cfg: wbconfig.Config, name: str, view: str | None, part: str | None) -> None:
    dash = load(dashboard_file(cfg, name)) or {}
    if part:
        node = dash
        for tok in part.split("."):
            if isinstance(node, list) and tok.isdigit() and int(tok) < len(node):
                node = node[int(tok)]
            elif isinstance(node, dict) and tok in node:
                node = node[tok]
            else:
                sys.exit(f"No part '{part}' in {name} (stopped at '{tok}'). Paths come from `ha-wb outline {name}`.")
        print(yaml.safe_dump(node, sort_keys=False, allow_unicode=True, width=120).rstrip())
        return
    if dash.get("strategy"):
        print(f"strategy {short(dash['strategy'].get('type') if isinstance(dash['strategy'], dict) else dash['strategy'])}"
              " (generated by Home Assistant, no stored cards)")
        return
    out: list[tuple[str, str]] = []
    for i, v in enumerate(dash.get("views") or []):
        if not isinstance(v, dict):
            continue
        if view is not None and view not in (str(i), str(v.get("path")), str(v.get("title"))):
            continue
        p = f"views.{i}"
        layout = v.get("type") or ("sections" if "sections" in v else "masonry")
        out.append((p, f'view "{v.get("title", "")}"' + (f" /{v['path']}" if v.get("path") else "") + f"  {layout}"))
        if isinstance(v.get("badges"), list) and v["badges"]:
            out.append((f"{p}.badges", f"{len(v['badges'])} badges  " + ", ".join(sorted(refs_in(v["badges"])))[:80]))
        header = v.get("header")
        if isinstance(header, dict) and isinstance(header.get("card"), dict):
            out.append((f"{p}.header.card", card_line(header["card"])))
        for j, s in enumerate(v.get("sections") or []):
            sp = f"{p}.sections.{j}"
            title = next((c.get("heading") for c in (s.get("cards") or []) if isinstance(c, dict) and c.get("type") == "heading"), "")
            out.append((sp, "section" + (f' "{short(title, 40)}"' if title else "")))
            outline_cards(s.get("cards"), f"{sp}.cards", out)
        outline_cards(v.get("cards"), f"{p}.cards", out)
    if not out:
        sys.exit(f"No view '{view}' in {name}." if view else f"{name} has no views.")
    width = max(len(p) for p, _ in out) + 2
    print("\n".join(f"{p:<{width}}{line}" for p, line in out))
    print(f"\nOne part as YAML: ha-wb outline {name} --part <path>")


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
    sub.add_parser("refs", help="references to entities that do not exist or are disabled")
    o = sub.add_parser("outline", help="structure of a dashboard, one line per view, section and card")
    o.add_argument("dashboard", help="url path, e.g. dashboard-home (file name in the mirror's dashboards folder)")
    o.add_argument("--view", help="only this view: index, path or title")
    o.add_argument("--part", help="print only this part as YAML, e.g. views.0.sections.1.cards.2")
    a = ap.parse_args()
    cfg = wbconfig.load()
    if a.cmd == "who":
        who(cfg, a.entity, a.conflicts)
    elif a.cmd == "refs":
        sys.exit(refs(cfg))
    elif a.cmd == "outline":
        outline(cfg, a.dashboard, a.view, a.part)
    else:
        timeline(cfg)


if __name__ == "__main__":
    main()

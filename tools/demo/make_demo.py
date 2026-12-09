#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright>=1.47", "pillow>=10", "pyyaml>=6"]
# ///
"""Render assets/session.png and assets/demo.gif from a real run of ha-wb against the fake ha-mcp server.

Every line shown is real output of the plugin's commands and hooks; only the home is made up (demo data
below, no real home). Builds a workbench folder with a git history in a temp dir, runs the commands, and
renders the transcript as a terminal in headless Chrome.

    uv run tools/demo/make_demo.py            writes assets/session.png and assets/demo.gif
    uv run tools/demo/make_demo.py --text     prints the transcript only
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WB = str(ROOT / "bin" / "ha-wb")
DAY = dt.date(2026, 12, 8)  # "yesterday" in the story
WIDTH = 1240  # still image (2x)
GIF_WIDTH = 900  # GitHub shows the README about 830 px wide
MIN_H = int(os.environ.get("DEMO_MIN_H", "0"))  # 0: as tall as the longest scene


def at(day_offset: int, h: int, m: int = 0) -> dt.datetime:
    return dt.datetime.combine(DAY + dt.timedelta(days=day_offset), dt.time(h, m)).astimezone()


# ---------- the demo home ----------

ENTITIES = [
    ("cover.living_room", "Living room blinds", "living_room"), ("sun.sun", "Sun", None),
    ("sensor.outdoor_temperature", "Outdoor temperature", None), ("input_boolean.vacation", "Vacation", None),
    ("sensor.solar_east_power", "Solar east", "roof"), ("sensor.solar_west_power", "Solar west", "roof"),
    ("sensor.old_power_1", "Old plug 1", None), ("sensor.old_power_2", "Old plug 2", None),
    ("light.hall", "Hall", "hall"), ("binary_sensor.living_room_window", "Living room window", "living_room"),
]
# Entities on devices, for `ha-wb health`: (entity, name, area, device id, platform, diagnostic)
DEVICE_ENTITIES = [
    ("switch.garden_valve", "Garden valve", "garden", "dev_valve", "mqtt", False),
    ("sensor.garden_valve_battery", "Garden valve battery", "garden", "dev_valve", "mqtt", True),
    ("sensor.inverter_east_power", "Inverter east string", "roof", "dev_inverter", "solar_inverter", False),
    ("sensor.inverter_west_power", "Inverter west string", "roof", "dev_inverter", "solar_inverter", False),
    ("sensor.inverter_energy_today", "Inverter energy today", "roof", "dev_inverter", "solar_inverter", False),
    ("binary_sensor.hall_motion", "Hall motion", "hall", "dev_motion", "zigbee", False),
    ("sensor.hall_motion_battery", "Hall motion battery", "hall", "dev_motion", "zigbee", True),
]
DEVICES = [{"device_id": "dev_valve", "name": "Garden valve", "area_id": "garden"},
           {"device_id": "dev_inverter", "name": "Solar inverter", "area_id": "roof"},
           {"device_id": "dev_motion", "name": "Hall motion sensor", "area_id": "hall"}]

SUN_V1 = {"id": "1701", "alias": "Living room: sun protection",
          "triggers": [{"trigger": "numeric_state", "entity_id": "sun.sun", "attribute": "elevation", "above": 20}],
          "conditions": [{"condition": "state", "entity_id": "input_boolean.vacation", "state": "off"}],
          "actions": [{"action": "cover.close_cover", "target": {"entity_id": "cover.living_room"}}], "mode": "single"}
SUN_V2 = json.loads(json.dumps(SUN_V1))
SUN_V2["conditions"].append({"condition": "numeric_state", "entity_id": "sensor.outdoor_temperature", "above": 25})
EVENING = {"id": "1702", "alias": "Living room: blinds at sunset",
           "triggers": [{"trigger": "sun", "event": "sunset", "offset": "-00:15:00"}],
           "conditions": [{"condition": "state", "entity_id": "binary_sensor.living_room_window", "state": "off"}],
           "actions": [{"action": "cover.close_cover", "target": {"entity_id": "cover.living_room"}}], "mode": "single"}
ENERGY = {"views": [{"title": "Energy", "sections": [{"cards": [
    {"type": "tile", "entity": "sensor.solar_east_power"}, {"type": "tile", "entity": "sensor.solar_west_power"},
    {"type": "history-graph", "entities": ["sensor.solar_east_power", "sensor.solar_west_power"]}]}]}]}


def demo_data() -> dict:
    ms = lambda t: int(t.timestamp() * 1000)  # noqa: E731
    stats = {"sensor.solar_east_power": [], "sensor.solar_west_power": []}
    east = {10: 1310, 11: 1420, 12: 1290, 13: 960}
    west = {10: 520, 11: 780, 12: 1180, 13: 1350}
    for d, (fe, fw) in enumerate(((0.92, 0.95), (1.0, 0.61))):  # yesterday: west drops away
        for h in east:
            stats["sensor.solar_east_power"].append({"start": ms(at(d - 1, h)), "mean": round(east[h] * fe, 1)})
            stats["sensor.solar_west_power"].append({"start": ms(at(d - 1, h)), "mean": round(west[h] * fw, 1)})
    sun_ctx = {"context_event_type": "automation_triggered", "context_entity_id": "automation.sun_protection",
               "context_name": "Living room: sun protection", "context_message": "triggered by numeric state of sun.sun"}
    logbook = [
        {"entity_id": "cover.living_room", "state": "closed", "when": at(0, 11, 42).timestamp(), **sun_ctx},
        {"entity_id": "cover.living_room", "state": "open", "when": at(0, 14, 5).timestamp(), "context_user_id": "3f9a1c2e77d04b"},
        {"entity_id": "cover.living_room", "state": "closed", "when": at(0, 14, 7).timestamp(), **sun_ctx},
        {"entity_id": "cover.living_room", "state": "open", "when": at(0, 15, 30).timestamp()},
    ]
    now = dt.datetime.now(dt.timezone.utc)

    def state(eid: str, value: str, hours_ago: float, **attrs) -> dict:
        return {"entity_id": eid, "state": value, "attributes": attrs,
                "last_changed": (now - dt.timedelta(hours=hours_ago)).isoformat()}
    all_states = [state("sun.sun", "above_horizon", 80)]  # HA started 80 h ago
    all_states += [state(e, "on" if e.startswith(("light.", "input_boolean.")) else "closed" if e.startswith("cover.")
                         else "off" if e.startswith("binary_sensor.") else "21.5", 3) for e, _, _ in ENTITIES[2:]]
    all_states += [state("switch.garden_valve", "unavailable", 28), state("sensor.garden_valve_battery", "unavailable", 28),
                   state("sensor.inverter_east_power", "1240", 0.2), state("sensor.inverter_west_power", "unavailable", 19),
                   state("sensor.inverter_energy_today", "6.8", 0.2), state("binary_sensor.hall_motion", "off", 1),
                   state("sensor.hall_motion_battery", "8", 5, device_class="battery"),
                   state("automation.sun_protection", "on", 30), state("automation.blinds_evening", "on", 30),
                   state("automation.garden_watering", "off", 74, friendly_name="Garden: watering")]
    return {
        "automations": {"sun_protection": SUN_V1},
        "scripts": {}, "dashboards": {}, "helpers": {},
        "entities": [{"entity_id": e, "friendly_name": n, "area_id": a} for e, n, a in ENTITIES]
                    + [{"entity_id": e, "friendly_name": n, "area_id": a, "device_id": dev, "platform": plat}
                       for e, n, a, dev, plat, _ in DEVICE_ENTITIES],
        "devices": DEVICES,
        "registry": [{"entity_id": e, "entity_category": "diagnostic"} for e, *_, diag in DEVICE_ENTITIES if diag],
        "all_states": all_states,
        "areas": [{"area_id": a, "name": a.replace("_", " ").title()} for a in ("living_room", "roof", "hall", "garden")],
        "states": {"sensor.backup_last_successful_automatic_backup": {"state": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=6)).isoformat()}},
        "statistics": stats, "logbook": logbook,
    }


# ---------- running the real commands ----------

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Demo:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.home = tmp / "my-home"
        self.home.mkdir()
        self.data = tmp / "data.json"
        self.data.write_text(json.dumps(demo_data()))
        port = free_port()
        self.srv = subprocess.Popen([sys.executable, str(ROOT / "tests" / "fake_mcp.py"), str(port), str(self.data)])
        for _ in range(200):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
                break
            except OSError:
                time.sleep(0.05)
        self.env = {**os.environ, "HA_MCP_URL": f"http://127.0.0.1:{port}/mcp", "CLAUDE_PLUGIN_ROOT": str(ROOT),
                    "CLAUDE_PLUGIN_DATA": str(tmp / "plugin-data"), "GIT_AUTHOR_NAME": "demo",
                    "GIT_AUTHOR_EMAIL": "demo@example.com", "GIT_COMMITTER_NAME": "demo",
                    "GIT_COMMITTER_EMAIL": "demo@example.com", "GIT_CEILING_DIRECTORIES": str(tmp)}

    def sh(self, *cmd: str, env: dict | None = None) -> str:
        r = subprocess.run(cmd, cwd=self.home, capture_output=True, text=True, env={**self.env, **(env or {})})
        if r.returncode not in (0, 1):
            raise SystemExit(f"{' '.join(cmd)} failed: {r.stderr}")
        return r.stdout.rstrip("\n")

    def wb(self, *args: str) -> str:
        return self.sh(WB, *args)

    def update(self, **changes) -> None:
        d = json.loads(self.data.read_text())
        d.update(changes)
        self.data.write_text(json.dumps(d))

    def commit(self, msg: str, when: dt.datetime) -> None:
        stamp = when.isoformat()
        self.sh("git", "add", "-A")
        self.sh("git", "commit", "-qm", msg, env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})

    def hook(self, event: str, **payload) -> dict:
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "guard.py"), event], cwd=self.home, text=True,
                           capture_output=True, env=self.env,
                           input=json.dumps({"session_id": "demo", "cwd": str(self.home), **payload}))
        return json.loads(r.stdout)["hookSpecificOutput"]

    def close(self) -> None:
        self.srv.terminate()


def transcript(d: Demo) -> list[dict]:
    """Build the history, then run the commands of the story. Returns scenes: the user's question (or an
    event), the agent's command or call, its output or the hook's answer."""
    (d.home / ".ha-workbench.toml").write_text(
        'mirror_kinds = ["automations", "scripts", "scenes", "dashboards", "helpers"]\n')
    d.sh("git", "init", "-q")
    d.wb("init")
    d.wb("inventory")
    d.wb("mirror")
    d.commit("Sun protection for the living room", at(-7, 18, 20))
    d.update(dashboards={"dashboard-energy": ENERGY})
    d.wb("mirror")
    d.commit("Energy dashboard: both solar strings and today's yield", at(-3, 20, 5))
    d.update(automations={"sun_protection": SUN_V2, "blinds_evening": EVENING})
    d.wb("mirror")
    d.commit("Sun protection only above 25 °C outside; blinds down at sunset", at(0, 9, 10))
    ui = json.loads(json.dumps(EVENING))
    ui["triggers"][0]["offset"] = "-00:45:00"  # edited in the HA UI, not pulled yet
    d.update(automations={"sun_protection": SUN_V2, "blinds_evening": ui})

    scenes = []
    s = d.hook("session", hook_event_name="SessionStart", source="startup")
    scenes.append({"event": "new session: the hook tells the agent what was edited in the HA UI",
                   "hook": ("SessionStart", "note", s["additionalContext"])})
    scenes.append({"ask": "Is anything broken?", "cmd": "ha-wb health", "out": d.wb("health")})
    scenes.append({"ask": "What changed in Home Assistant this week, and why?",
                   "cmd": "ha-wb changes --since 10d", "out": d.wb("changes", "--since", "10d")})
    scenes.append({"ask": "Why did the living room blinds close again at 14:07?",
                   "cmd": "ha-wb why cover.living_room --start 2d", "out": d.wb("why", "cover.living_room", "--start", "2d")})
    scenes.append({"ask": "Does anything else move those blinds?",
                   "cmd": "ha-wb who cover.living_room", "out": d.wb("who", "cover.living_room")})
    scenes.append({"ask": "Compare the two solar strings around noon for the last days.",
                   "cmd": "ha-wb stats sensor.solar_east_power sensor.solar_west_power --period hour --start 3d --hours 10-13",
                   "out": d.wb("stats", "sensor.solar_east_power", "sensor.solar_west_power", "--period", "hour",
                               "--start", "3d", "--hours", "10-13")})
    out = d.wb("restore", "automation.sun_protection")
    head, _, config = out.partition("\nconfig:\n")
    scenes.append({"ask": "Yesterday's change to the sun protection was a mistake. Undo it.",
                   "cmd": "ha-wb restore automation.sun_protection",
                   "out": head + "\nconfig:\n" + (config[:110] + " …" if len(config) > 110 else config)})
    h = d.hook("pre", tool_name="mcp__home-assistant__ha_remove_entity",
               tool_input={"entity_id": ["sensor.old_power_1", "sensor.old_power_2"]})
    scenes.append({"ask": "Remove the two old power sensors.",
                   "call": "ha_remove_entity(entity_id=[\"sensor.old_power_1\", \"sensor.old_power_2\"])",
                   "hook": ("PreToolUse ha_remove_entity", "ask", h["permissionDecisionReason"])})
    return scenes


# ---------- rendering ----------

CSS = """
body { margin: 0; background: transparent; }
.win { width: %(w)spx; background: #1f2227; border-radius: %(r)spx; overflow: hidden;
       font: %(fs)spx/1.45 'SF Mono', Menlo, Consolas, monospace; color: #d7dae0; }
.bar { background: #2c3038; padding: 12px 18px; color: #9aa3b2; display: flex; gap: 8px; align-items: center; }
.dot { width: 13px; height: 13px; border-radius: 50%%; display: inline-block; }
.body { padding: 18px 22px 22px; min-height: %(h)spx; }
.ask { background: #2c3240; border-radius: 6px; padding: 7px 12px; margin: 16px 0 8px; color: #fff;
       font: 500 16px/1.4 -apple-system, 'Segoe UI', sans-serif; }
.ask:first-child, .event:first-child { margin-top: 0; }
.ask .you { color: #e5b55a; font-weight: 600; margin-right: 8px; }
.event { color: #8b93a1; font: italic 14px -apple-system, 'Segoe UI', sans-serif; margin: 16px 0 6px; }
.call { color: #9aa3b2; white-space: pre-wrap; }
.cmd { color: #e6e6e6; white-space: pre-wrap; } .cmd b { color: #6fd3a8; font-weight: normal; }
.out { white-space: pre-wrap; color: #c3c8d1; margin: 2px 0 8px; }
.out .add { color: #8fd18f; } .out .del { color: #f08c8c; }
.hook { border-left: 4px solid #e5b55a; background: #33302a; padding: 8px 12px; margin: 4px 0 8px;
        white-space: pre-wrap; border-radius: 4px; }
.hook.h-note { border-color: #7fb3ff; background: #262d38; }
.hook .t { color: #e5b55a; font-weight: bold; } .hook.h-note .t { color: #7fb3ff; }
.cursor { background: #d7dae0; color: #1f2227; }
"""


def esc_out(text: str) -> str:
    lines = []
    for z in text.splitlines():
        e = html.escape(z)
        if z.startswith("+") and not z.startswith("+++"):
            e = f'<span class="add">{e}</span>'
        elif z.startswith("-") and not z.startswith("---"):
            e = f'<span class="del">{e}</span>'
        lines.append(e)
    return "\n".join(lines)


def scene_html(sc: dict, typed: int | None = None, show_cmd: bool = True, show_out: bool = True) -> str:
    """The user's question (typed up to `typed` characters), the agent's call, its output or the hook's answer."""
    if "ask" in sc:
        q = sc["ask"] if typed is None else sc["ask"][:typed]
        cur = '<span class="cursor"> </span>' if typed is not None else ""
        parts = [f'<div class="ask"><span class="you">you ›</span>{html.escape(q)}{cur}</div>']
    else:
        parts = [f'<div class="event">{html.escape(sc["event"])}</div>']
    if not show_cmd:
        return "".join(parts)
    if "cmd" in sc:
        parts.append(f'<div class="cmd"><b>$</b> {html.escape(sc["cmd"])}</div>')
        if show_out:
            parts.append(f'<div class="out">{esc_out(sc["out"])}</div>')
    elif "call" in sc:
        parts.append(f'<div class="call">→ {html.escape(sc["call"])}</div>')
    if "hook" in sc and show_out:
        name, kind, text = sc["hook"]
        label = "ASK" if kind == "ask" else "context for the agent"
        parts.append(f'<div class="hook h-{kind}"><span class="t">hook · {html.escape(name)} → {label}</span>\n'
                     f'{html.escape(text)}</div>')
    return "".join(parts)


def page(body: str, width: int, min_h: int, radius: int = 14, bg: str = "transparent") -> str:
    """bg: the page behind the window; the GIF uses the window colour, so a rounding row below it is not white."""
    dots = "".join(f'<span class="dot" style="background:{c}"></span>' for c in ("#ee6a5f", "#f5be4f", "#62c554"))
    css = CSS % {'w': width, 'h': min_h, 'fs': 15.5 if width > 1000 else 16, 'r': radius}
    return (f"<html><head><style>{css} html, body {{ background: {bg}; }}</style></head><body><div class='win'>"
            f"<div class='bar'>{dots}<span style='margin-left:10px'>ha-agent-workbench · example session "
            f"(demo data)</span></div><div class='body'>{body}</div></div></body></html>")


def render(scenes: list[dict], out_png: Path, out_gif: Path) -> None:
    from PIL import Image
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = p.chromium.launch(headless=True)
        # Undo shown as its diff plus one line: the full write-back text makes it the tallest scene by far.
        scenes = [dict(sc, out=sc["out"].split("\n\nWrite it back")[0]
                       + "\n\nWrite it back with ha_config_set_automation(…), then mirror and log.")
                  if sc.get("cmd", "").startswith("ha-wb restore") else sc for sc in scenes]
        # Still image: the troubleshooting and undo story on one screen.
        still = [sc for sc in scenes if sc.get("cmd", "").split(" ")[1:2] in (["why"], ["who"], ["stats"], ["restore"])]
        pg = browser.new_page(viewport={"width": WIDTH, "height": 600}, device_scale_factor=2)
        pg.set_content(page("".join(scene_html(s) for s in still), WIDTH, 0))
        pg.locator(".win").screenshot(path=str(out_png), omit_background=True)

        # GIF: one scene per screen: the question typed, the agent's call, then its output. Square corners and
        # no shadow (GIF has no soft transparency), rendered at 2x for sharp text.
        pg = browser.new_page(viewport={"width": GIF_WIDTH, "height": 600}, device_scale_factor=2)
        frames: list[tuple[bytes, int]] = []

        def shot(body: str, ms: int) -> None:
            pg.set_content(page(body, GIF_WIDTH, MIN_H, radius=0, bg="#1f2227"))
            frames.append((pg.locator(".win").screenshot(), ms))

        for sc in scenes:
            if "ask" in sc:
                n = len(sc["ask"])
                for k in (n // 3, 2 * n // 3, n):
                    shot(scene_html(sc, typed=k, show_cmd=False), 150 if k < n else 700)
                shot(scene_html(sc, show_out=False), 700)
            shot(scene_html(sc), 4500 if len(sc.get("out", "")) > 300 or "hook" in sc else 3500)
        browser.close()
    imgs = [Image.open(io.BytesIO(b)).convert("RGB") for b, _ in frames]
    w, h = max(i.width for i in imgs), max(i.height for i in imgs)
    canvas = []
    for i in imgs:
        c = Image.new("RGB", (w, h), (31, 34, 39))
        c.paste(i, (0, 0))
        canvas.append(c.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE))
    canvas[0].save(out_gif, save_all=True, append_images=canvas[1:], duration=[ms for _, ms in frames],
                   loop=0, optimize=True, disposal=1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", action="store_true", help="print the transcript only")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as t:
        d = Demo(Path(t))
        try:
            scenes = transcript(d)
        finally:
            d.close()
    if a.text:
        for sc in scenes:
            print(f"### {sc.get('ask') or sc['event']}")
            print(f"$ {sc['cmd']}\n{sc['out']}\n" if "cmd" in sc else f"[hook {sc['hook'][0]}] {sc['hook'][2]}\n")
        return
    render(scenes, ROOT / "assets" / "session.png", ROOT / "assets" / "demo.gif")
    print(f"{ROOT / 'assets' / 'session.png'}\n{ROOT / 'assets' / 'demo.gif'}")


if __name__ == "__main__":
    main()

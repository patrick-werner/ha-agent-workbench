"""Mirror, inventory, notes and doctor against a fake ha-mcp server. Needs PyYAML for the mirror."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
yaml = pytest.importorskip("yaml")

DATA = {
    "automations": {"porch_light": {"alias": "Porch light", "triggers": [], "actions": []},
                    "morning": {"alias": "Morning", "triggers": [], "actions": []}},
    "scripts": {"good_night": {"alias": "Good night", "sequence": []}},
    "dashboards": {"dashboard-home": {"views": [{"title": "Home"}]}},
    "helpers": {"input_boolean": [{"id": "guests", "name": "Guests", "entity_id": "input_boolean.guests"}]},
    "areas": [{"area_id": "kitchen", "name": "Kitchen"}],
    "entities": [{"entity_id": "light.kitchen_counter", "friendly_name": "Kitchen counter", "area_id": "kitchen"},
                 {"entity_id": "cover.garage_door", "friendly_name": "Garage door", "device_class": "garage"},
                 {"entity_id": "sun.sun", "friendly_name": "Sun"}],
    "registry": [{"entity_id": "switch.old_plug", "name": "Old plug", "disabled_by": "user"}],
    "states": {"sun.sun": {"state": "above_horizon"}},
    "energy": {"energy_sources": [{"type": "grid", "stat_energy_from": "sensor.grid_import"}],
               "device_consumption": [{"stat_consumption": "sensor.fridge_energy", "name": "Fridge"}]},
    "resources": [{"id": "r2", "url": "/hacsfiles/button-card/button-card.js", "type": "module"},
                  {"id": "r1", "url": "data:text/css,inline", "type": "css", "_content": ".card { color: red; }"}],
    "zones": [{"name": "Home", "latitude": 50.0, "longitude": 10.0, "radius": 100, "id": "home",
               "entity_id": "zone.home", "editable": False, "source": "yaml", "persons": ["person.alex"],
               "device_trackers": ["device_tracker.phone"]}],
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def ha(tmp_path):
    data = tmp_path / "data.json"
    data.write_text(json.dumps(DATA))
    port = free_port()
    srv = subprocess.Popen([sys.executable, str(ROOT / "tests" / "fake_mcp.py"), str(port), str(data)])
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
            break
        except OSError:
            time.sleep(0.05)
    else:
        srv.terminate()
        pytest.fail("fake ha-mcp server did not start")
    yield data, f"http://127.0.0.1:{port}/mcp"
    srv.terminate()


@pytest.fixture()
def project(tmp_path):
    p = tmp_path / "home"
    p.mkdir()
    (p / ".ha-workbench.toml").write_text('mirror_kinds = ["automations", "scripts", "scenes", "dashboards", "helpers"]\n'
                                          'timezone = "UTC"\n')
    return p


def wb(project, url, script, *args):
    env = {**os.environ, "HA_MCP_URL": url, "HA_TOKEN": "test-token", "HOME": str(project.parent)}
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=project, env=env,
                          capture_output=True, text=True, timeout=60)


def update(data: Path, **changes):
    d = json.loads(data.read_text())
    d.update(changes)
    data.write_text(json.dumps(d))


# ---------- mirror ----------

def test_full_mirror_writes_every_kind(ha, project):
    data, url = ha
    r = wb(project, url, "mirror.py")
    assert r.returncode == 0, r.stderr
    ha_dir = project / "ha"
    assert (ha_dir / "automations" / "porch_light.yaml").exists()
    assert (ha_dir / "scripts" / "good_night.yaml").exists()
    assert (ha_dir / "dashboards" / "dashboard-home.yaml").exists()
    assert (ha_dir / "helpers" / "input_boolean.yaml").exists()
    body = yaml.safe_load((ha_dir / "automations" / "porch_light.yaml").read_text())
    assert body["alias"] == "Porch light"
    assert (ha_dir / "_meta.md").exists()


def test_mirror_energy_resources_and_zones(ha, project):
    data, url = ha
    r = wb(project, url, "mirror.py", "energy", "resources", "zones")
    assert r.returncode == 0, r.stderr
    ha_dir = project / "ha"
    energy = yaml.safe_load((ha_dir / "energy" / "prefs.yaml").read_text())
    assert energy["device_consumption"] == [{"stat_consumption": "sensor.fridge_energy", "name": "Fridge"}]
    resources = yaml.safe_load((ha_dir / "resources" / "resources.yaml").read_text())
    assert [x["id"] for x in resources] == ["r2", "r1"]  # by url
    assert resources[1]["content"] == ".card { color: red; }"
    zones = yaml.safe_load((ha_dir / "zones" / "zones.yaml").read_text())
    assert zones[0]["entity_id"] == "zone.home" and zones[0]["radius"] == 100
    assert "persons" not in zones[0] and "device_trackers" not in zones[0]
    # who is in a zone is state, not configuration: no drift
    d = json.loads(data.read_text())
    d["zones"][0]["persons"] = []
    d["energy"]["device_consumption"].append({"stat_consumption": "sensor.washer_energy", "name": "Washer"})
    data.write_text(json.dumps(d))
    r = wb(project, url, "mirror.py", "--check", "energy", "resources", "zones")
    assert r.returncode == 1
    assert "changed  energy/prefs.yaml" in r.stdout and "zones" not in r.stdout


def test_default_kinds_leave_out_zones_and_skip_missing_tools(ha, project):
    data, url = ha
    (project / ".ha-workbench.toml").write_text('timezone = "UTC"\n')
    update(data, hide=["ha_list_files", "ha_read_file", "ha_config_list_dashboard_resources"], energy={})
    r = wb(project, url, "mirror.py")
    assert r.returncode == 0, r.stderr
    assert "no dashboard resource tool, resources is not mirrored" in r.stdout
    assert "file tools are disabled, yaml is not mirrored" in r.stdout
    ha_dir = project / "ha"
    assert (ha_dir / "automations" / "porch_light.yaml").exists()
    assert not (ha_dir / "zones").exists()
    assert not (ha_dir / "energy").exists()  # energy dashboard never set up: no file
    assert (ha_dir / "_meta.md").exists()


def test_changes_names_single_file_kinds():
    sys.path.insert(0, str(SCRIPTS))
    import changes
    assert changes.object_name("energy/prefs.yaml") == "energy preferences"
    assert changes.object_name("resources/resources.yaml") == "dashboard resources"
    assert changes.object_name("zones/zones.yaml") == "zones"
    assert changes.object_name("yaml/configuration.yaml") == "yaml/configuration.yaml"


def test_check_reports_drift_without_writing(ha, project):
    data, url = ha
    wb(project, url, "mirror.py")
    assert wb(project, url, "mirror.py", "--check").returncode == 0
    autos = json.loads(data.read_text())["automations"]
    autos["porch_light"]["alias"] = "Porch light (changed in UI)"
    update(data, automations=autos)
    r = wb(project, url, "mirror.py", "--check")
    assert r.returncode == 1 and "porch_light" in r.stdout
    assert "changed in UI" not in (project / "ha" / "automations" / "porch_light.yaml").read_text()


def test_check_creates_no_folders(ha, project):
    _, url = ha
    wb(project, url, "mirror.py", "--check")
    assert not (project / "ha").exists()


def test_deleted_object_is_removed(ha, project):
    data, url = ha
    wb(project, url, "mirror.py")
    autos = json.loads(data.read_text())["automations"]
    del autos["morning"]
    update(data, automations=autos)
    wb(project, url, "mirror.py", "automations")
    assert not (project / "ha" / "automations" / "morning.yaml").exists()
    assert (project / "ha" / "automations" / "porch_light.yaml").exists()


def test_single_target_not_found_removes_file(ha, project):
    data, url = ha
    wb(project, url, "mirror.py")
    autos = json.loads(data.read_text())["automations"]
    del autos["morning"]
    update(data, automations=autos)
    r = wb(project, url, "mirror.py", "automation.morning")
    assert r.returncode == 0
    assert not (project / "ha" / "automations" / "morning.yaml").exists()


def test_transient_error_keeps_file(ha, project):
    data, url = ha
    wb(project, url, "mirror.py")
    update(data, fail={"ha_config_get_automation": "Connection to Home Assistant lost"})
    r = wb(project, url, "mirror.py", "automation.morning")
    assert r.returncode != 0
    assert (project / "ha" / "automations" / "morning.yaml").exists()


def test_empty_answer_does_not_wipe_a_kind(ha, project):
    data, url = ha
    wb(project, url, "mirror.py")
    update(data, empty=["automation"])
    r = wb(project, url, "mirror.py", "automations")
    assert "kept them" in r.stdout
    assert (project / "ha" / "automations" / "porch_light.yaml").exists()
    wb(project, url, "mirror.py", "automations", "--force")
    assert not (project / "ha" / "automations" / "porch_light.yaml").exists()


def test_unreachable_server_is_a_clear_error(project):
    r = wb(project, "http://127.0.0.1:9/mcp", "mirror.py")
    assert r.returncode != 0 and "Cannot reach the ha-mcp server" in (r.stdout + r.stderr)


# ---------- inventory ----------

def test_inventory_includes_device_class_and_disabled(ha, project):
    _, url = ha
    r = wb(project, url, "inventory.py")
    assert r.returncode == 0, r.stderr
    rows = (project / "inventory" / "entities.tsv").read_text().splitlines()
    assert rows[0].split("\t")[-1] == "device_class"
    garage = next(r for r in rows if r.startswith("cover.garage_door"))
    assert garage.endswith("\tgarage")
    assert any(r.startswith("switch.old_plug") and "disabled" in r for r in rows)
    assert (project / "inventory" / "entities" / "kitchen.md").exists()
    assert (project / "inventory" / "entities" / "_no_area.md").exists()


def test_inventory_reads_ha_mcp_9_4_formats(ha, project):
    data, url = ha
    update(data, entities=DATA["entities"] + [{"entity_id": "sensor.porch_motion", "device_id": "dev_new"},
                                              {"entity_id": "sensor.attic_temp", "device_id": "dev_old", "hidden_by": "user"}],
           devices=[{"id": "dev_new", "name": "Motion sensor", "name_by_user": "Porch sensor", "area_id": "kitchen",
                     "integration_type": "zha"},
                    {"device_id": "dev_old", "name": "Attic sensor", "integration_sources": ["mqtt"]}])
    r = wb(project, url, "inventory.py")
    assert r.returncode == 0, r.stderr
    rows = (project / "inventory" / "entities.tsv").read_text().splitlines()
    assert "\tPorch sensor\t" in next(r for r in rows if r.startswith("sensor.porch_motion"))
    attic = next(r for r in rows if r.startswith("sensor.attic_temp"))
    assert "\tAttic sensor\t" in attic and "\thidden\t" in attic  # ha-mcp 9.4 sends hidden_by, not hidden
    devices = (project / "inventory" / "devices.md").read_text()
    assert "dev_new" in devices and "dev_old" in devices and "2 devices." in devices


def test_inventory_area_from_registry_entry_with_ha_mcp_10(ha, project):
    data, url = ha
    update(data, entities=DATA["entities"] + [{"entity_id": "sensor.oven_power", "effective_area_id": "kitchen"}])
    r = wb(project, url, "inventory.py")
    assert r.returncode == 0, r.stderr
    assert "sensor.oven_power" in (project / "inventory" / "entities" / "kitchen.md").read_text()


def test_helper_mirror_is_the_same_with_ha_mcp_10(ha, project):
    """ha-mcp 10 nests the registry entry; timestamps and ids in it must not reach mirror or inventory."""
    data, url = ha
    flat = {"id": "guests", "name": "Guests", "icon": "mdi:account", "entity_id": "input_boolean.guests", "original_name": "Guests"}
    path = project / "ha" / "helpers" / "input_boolean.yaml"
    update(data, helpers={"input_boolean": [flat]})
    assert wb(project, url, "mirror.py", "helpers").returncode == 0
    old = path.read_text()
    nested = {k: flat[k] for k in ("id", "name", "icon")} | {
        "entity": {"entity_id": "input_boolean.guests", "original_name": "Guests", "icon": None, "id": "abc", "modified_at": 1.5}}
    update(data, helpers={"input_boolean": [nested]})
    assert wb(project, url, "mirror.py", "helpers").returncode == 0
    assert path.read_text() == old and "input_boolean.guests" in old
    assert wb(project, url, "inventory.py").returncode == 0
    inv = (project / "inventory" / "helpers.md").read_text()
    assert "input_boolean.guests" in inv and "modified_at" not in inv


def test_read_commands_work_in_strict_best_practice_mode(ha, project):
    data, url = ha
    update(data, strict=True, all_states=[st("light.porch", "unavailable", 48)])
    r = wb(project, url, "inventory.py")
    assert r.returncode == 0, r.stderr
    assert "switch.old_plug" in (project / "inventory" / "entities.tsv").read_text()
    r = wb(project, url, "haclient.py", "health")
    assert r.returncode == 0 and "light.porch" in r.stdout, r.stdout + r.stderr


def test_write_drops_only_the_parameters_a_tool_lacks(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import haclient

    def client(accepts, key_ok="key"):
        c, calls, keys = haclient.Client.__new__(haclient.Client), [], iter(["old", "key"])
        state = {"key": "key" if key_ok == "key" else next(keys)}

        def best_practice_key(refresh=False):
            if refresh:
                state["key"] = "key"
            return state["key"]

        def call(tool, **args):
            calls.append(args)
            extra = [k for k in ("MandatoryBPS", "BestPracticeKey") if k in args and k not in accepts]
            if extra:
                raise haclient.ToolError(f"`{extra[0]}`: unknown parameter. Valid parameters: data, {', '.join(accepts)}.")
            if "BestPracticeKey" in accepts and args.get("BestPracticeKey") != "key":
                raise haclient.ToolError("BPS_ACKNOWLEDGMENT_REQUIRED: pass BestPracticeKey")
            return {"data": {"ok": True}}
        c.call, c.best_practice_key = call, best_practice_key
        return c, calls

    c, calls = client(["BestPracticeKey"])  # like ha_call_service
    assert c.write("t", data=1) == {"ok": True} and calls[-1] == {"data": 1, "BestPracticeKey": "key"}
    c, calls = client([])  # like ha_set_entity
    assert c.write("t", data=1) == {"ok": True} and calls[-1] == {"data": 1}
    c, calls = client(["MandatoryBPS", "BestPracticeKey"], key_ok="stale")  # the key changed within the hour
    assert c.write("t", data=1) == {"ok": True} and len(calls) == 2


def test_no_area_name_option(ha, project):
    _, url = ha
    (project / ".ha-workbench.toml").write_text('no_area_name = "_ohne_area"\n')
    wb(project, url, "inventory.py")
    assert (project / "inventory" / "entities" / "_ohne_area.md").exists()


# ---------- state ----------

def test_state_one_line_each(ha, project):
    _, url = ha
    r = wb(project, url, "haclient.py", "state", "sun.sun", "light.nowhere")
    assert r.stdout.splitlines() == ["sun.sun: above_horizon", "light.nowhere: (missing)"]


# ---------- stats and history ----------

def local(h: int, m: int = 0, s: int = 0) -> dt.datetime:
    return dt.datetime(2026, 1, 10, h, m, s).astimezone()


def test_stats_table_for_several_entities_and_hours(ha, project):
    data, url = ha
    ms = lambda h: int(local(h).timestamp() * 1000)  # noqa: E731
    update(data, statistics={"sensor.a": [{"start": ms(h), "mean": h + 0.5} for h in (9, 10, 11)],
                             "sensor.b": [{"start": ms(10), "mean": 2.0}]})
    r = wb(project, url, "haclient.py", "stats", "sensor.a", "--period", "hour", "--hours", "10-11")
    assert r.stdout.splitlines() == ["2026-01-10 10:00  10.5", "2026-01-10 11:00  11.5"]
    r = wb(project, url, "haclient.py", "stats", "sensor.a", "sensor.b", "--period", "hour")
    assert r.stdout.splitlines() == ["time  sensor.a  sensor.b", "2026-01-10 09:00  9.5  -",
                                     "2026-01-10 10:00  10.5  2.0", "2026-01-10 11:00  11.5  -"]
    assert wb(project, url, "haclient.py", "stats", "sensor.a", "--hours", "9-25").returncode != 0


def test_history_lines_paging_and_limit(ha, project):
    data, url = ha
    rows = [{"state": "off" if i % 2 else "on", "last_changed": (local(8) + dt.timedelta(minutes=i)).isoformat()}
            for i in range(1200)]
    rows.insert(1, {"state": "on", "last_changed": local(8, 0, 30).isoformat()})  # repeated state, dropped
    update(data, history={"switch.pump": rows, "sensor.mode": [{"state": "eco", "last_changed": local(8, 1, 5).isoformat()}]})
    r = wb(project, url, "haclient.py", "history", "switch.pump", "--max", "1200")
    lines = r.stdout.splitlines()
    assert len(lines) == 1200 and lines[0] == "2026-01-10 08:00:00  on" and lines[1] == "2026-01-10 08:01:00  off"
    r = wb(project, url, "haclient.py", "history", "switch.pump", "sensor.mode", "--max", "3")
    assert r.stdout.splitlines()[0].startswith("(1198 older changes left out")
    r = wb(project, url, "haclient.py", "history", "sensor.mode", "switch.pump", "--max", "1500")
    assert "2026-01-10 08:01:00  switch.pump  off\n2026-01-10 08:01:05  sensor.mode  eco" in r.stdout


def test_history_summary(ha, project):
    data, url = ha
    update(data, summaries={"climate.hall": {"changes": 3, "states": {
        "heat": {"periods": 2, "duration_s": 5400}, "off": {"periods": 1, "duration_s": 45}}}})
    r = wb(project, url, "haclient.py", "history", "climate.hall", "--summary")
    assert r.stdout.strip() == "climate.hall: 3 changes; heat 1h30m (2x), off 45s (1x)"


# ---------- notes ----------

def test_notes_log_todo_done(project):
    (project / ".ha-workbench.toml").write_text('done_marker = "erledigt"\n')
    run = lambda *a: subprocess.run([sys.executable, str(SCRIPTS / "notes.py"), *a], cwd=project,  # noqa: E731
                                    capture_output=True, text=True)
    (project / "backlog.md").write_text("# Backlog\n\n## Open\n\n- [x] Old thing (erledigt 2020-01-01)\n")
    assert run("--date", "2026-01-10", "log", "Changed porch light").returncode == 0
    assert run("todo", "Open", "Try the mirror").returncode == 0
    assert run("--date", "2026-01-10", "done", "Try the").returncode == 0
    backlog = (project / "backlog.md").read_text()
    assert "- [x] Try the mirror (erledigt 2026-01-10)" in backlog
    assert "Old thing" not in backlog
    assert "## 2026-01-10\n\n- Changed porch light" in (project / "changelog.md").read_text()
    assert run("done", "nothing like this").returncode != 0


def test_first_log_entry_is_separated_from_the_intro(project):
    (project / "changelog.md").write_text("# Changelog\n\nEvery change, newest first.\n")
    subprocess.run([sys.executable, str(SCRIPTS / "notes.py"), "--date", "2026-01-10", "log", "First"],
                   cwd=project, capture_output=True, text=True, check=True)
    assert "newest first.\n\n## 2026-01-10\n\n- First" in (project / "changelog.md").read_text()


# ---------- init ----------

def test_init_suggests_git_init_outside_a_repo(project):
    (project / ".ha-workbench.toml").unlink()
    r = subprocess.run([sys.executable, str(SCRIPTS / "init.py")], cwd=project, capture_output=True, text=True,
                       env={**os.environ, "GIT_CEILING_DIRECTORIES": str(project.parent)})
    assert (project / ".ha-workbench.toml").exists()
    assert "next     git init && ha-wb inventory" in r.stdout


# ---------- doctor ----------

def test_doctor_reports_ok_and_problems(ha, project):
    _, url = ha
    r = wb(project, url, "doctor.py")
    assert "ha-mcp reachable" in r.stdout
    assert "git repository missing" in r.stdout
    r = wb(project, "http://127.0.0.1:9/mcp", "doctor.py")
    assert r.returncode == 1 and "FAIL" in r.stdout


def test_doctor_checks_connection_before_init(ha, project):
    _, url = ha
    (project / ".ha-workbench.toml").unlink()
    r = wb(project, url, "doctor.py")
    assert r.returncode == 1
    assert "FAIL  config" in r.stdout and "ha-mcp reachable" in r.stdout


# ---------- stdio transport ----------

FAKE = str(ROOT / "tests" / "fake_mcp.py")


@pytest.fixture()
def stdio_data(tmp_path):
    data = tmp_path / "data.json"
    data.write_text(json.dumps(DATA))
    return data


def wb_stdio(project, script, *args, **env):
    """Run a script with no HA_MCP_URL, so it finds the server in the agent's config under HOME."""
    base = {k: v for k, v in os.environ.items() if k not in ("HA_MCP_URL", "HA_MCP_COMMAND", "CODEX_HOME")}
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=project,
                          env={**base, "HOME": str(project.parent), **env}, capture_output=True, text=True, timeout=60)


def test_stdio_server_from_claude_config(stdio_data, project):
    entry = {"type": "stdio", "command": sys.executable, "args": [FAKE, "--stdio", "${FAKE_DATA}"],
             "env": {"HOMEASSISTANT_URL": "http://homeassistant.local:8123"}}
    (project.parent / ".claude.json").write_text(json.dumps(
        {"projects": {str(project.resolve()): {"mcpServers": {"home-assistant": entry}}}}))
    r = wb_stdio(project, "haclient.py", "state", "sun.sun", FAKE_DATA=str(stdio_data))
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "sun.sun: above_horizon"
    r = wb_stdio(project, "mirror.py", FAKE_DATA=str(stdio_data))
    assert r.returncode == 0, r.stderr
    assert (project / "ha" / "automations" / "porch_light.yaml").exists()
    r = wb_stdio(project, "doctor.py", FAKE_DATA=str(stdio_data))
    assert "server 'home-assistant' found, stdio" in r.stdout and "ha-mcp reachable, version 9.9" in r.stdout


def test_stdio_server_from_project_mcp_json_and_codex(stdio_data, project):
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"home-assistant": {
        "command": sys.executable, "args": [FAKE, "--stdio", "${FAKE_DATA:-missing.json}"]}}}))
    r = wb_stdio(project, "haclient.py", "tools", FAKE_DATA=str(stdio_data))
    assert r.returncode == 0, r.stderr
    assert "ha_get_state" in r.stdout.split()
    (project / ".mcp.json").unlink()
    codex = project.parent / ".codex"
    codex.mkdir()
    (codex / "config.toml").write_text(f'[mcp_servers.home-assistant]\ncommand = {json.dumps(sys.executable)}\n'
                                       f'args = [{json.dumps(FAKE)}, "--stdio", {json.dumps(str(stdio_data))}]\n')
    r = wb_stdio(project, "haclient.py", "state", "sun.sun")
    assert r.stdout.strip() == "sun.sun: above_horizon", r.stderr


def test_stdio_override_and_server_that_exits(stdio_data, project):
    cmd = f"{sys.executable} {FAKE} --stdio {stdio_data}"
    r = wb_stdio(project, "haclient.py", "state", "sun.sun", HA_MCP_COMMAND=cmd)
    assert r.stdout.strip() == "sun.sun: above_horizon", r.stderr
    r = wb_stdio(project, "haclient.py", "state", "sun.sun", HA_MCP_COMMAND=cmd, FAKE_MCP_EXIT="HOMEASSISTANT_TOKEN not set")
    assert r.returncode == 1
    assert "Cannot reach the ha-mcp server (stdio)" in r.stderr and "HOMEASSISTANT_TOKEN not set" in r.stderr
    r = wb_stdio(project, "haclient.py", "state", "sun.sun", HA_MCP_COMMAND="no-such-command-xyz")
    assert r.returncode == 1 and "cannot start no-such-command-xyz" in r.stderr
    r = wb_stdio(project, "haclient.py", "state", "sun.sun")
    assert r.returncode == 1 and "No MCP server 'home-assistant' found" in r.stderr


# ---------- session start hook ----------

def session_hook(project, url):
    payload = {"session_id": "s1", "cwd": str(project), "hook_event_name": "SessionStart", "source": "startup"}
    env = {**os.environ, "HA_MCP_URL": url, "HOME": str(project.parent), "CLAUDE_PLUGIN_ROOT": str(ROOT),
           "CLAUDE_PLUGIN_DATA": str(project.parent / "data")}
    r = subprocess.run([sys.executable, str(SCRIPTS / "guard.py"), "session"], input=json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else None


def test_session_start_reports_changes_made_outside(ha, project):
    data, url = ha
    assert session_hook(project, url) is None  # no mirror yet: nothing to compare
    wb(project, url, "mirror.py")
    assert session_hook(project, url) is None  # in sync: silent
    autos = json.loads(data.read_text())["automations"]
    autos["porch_light"]["alias"] = "Porch light (changed in UI)"
    update(data, automations=autos)
    msg = session_hook(project, url)
    assert "changed automations/porch_light.yaml" in msg and "`ha-wb mirror`" in msg
    assert session_hook(project, "http://127.0.0.1:9/mcp") is None  # HA unreachable: silent
    cfg = project / ".ha-workbench.toml"
    cfg.write_text(cfg.read_text() + "session_check = false\n")
    assert session_hook(project, url) is None


# ---------- restore (undo through the mirror) ----------

def commit_mirror(project, body, when):
    p = project / "ha" / "automations" / "porch_light.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    if body is None:
        p.unlink()
    else:
        p.write_text(body)
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    subprocess.run(["git", "add", "-A", "ha"], cwd=project, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", f"mirror {when}"],
                   cwd=project, check=True, capture_output=True, env=env)


def porch(alias, at, hash_):
    return (f"# generated by ha-agent-workbench mirror, do not edit by hand\n# entity_id: automation.porch_light\n"
            f"# id: 17\n# config_hash: {hash_}\nid: '17'\nalias: {alias}\ntriggers:\n- trigger: time\n  at: '{at}'\n")


def restore(project, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / "restore.py"), *args], cwd=project,
                          capture_output=True, text=True, env={**os.environ, "GIT_CEILING_DIRECTORIES": str(project.parent)})


def test_restore_previous_version_and_by_time(project):
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    commit_mirror(project, porch("Porch light", "07:00:00", "aaa"), "2026-01-08T10:00:00")
    commit_mirror(project, porch("Porch light", "08:00:00", "bbb"), "2026-01-09T10:00:00")
    commit_mirror(project, porch("Porch", "03:00:00", "ccc"), "2026-01-10T10:00:00")
    commit_mirror(project, porch("Porch", "03:00:00", "ccc").replace("do not edit", "never edit"), "2026-01-10T11:00:00")
    r = restore(project, "automation.porch_light")  # skips the commit that only changed the header
    assert r.returncode == 0, r.stderr
    assert "-  at: '03:00:00'" in r.stdout and "+  at: '08:00:00'" in r.stdout
    assert 'ha_config_set_automation(entity_id="automation.porch_light", config_hash="ccc"' in r.stdout
    config = json.loads(r.stdout.split("config:\n", 1)[1])
    assert config == {"id": "17", "alias": "Porch light", "triggers": [{"trigger": "time", "at": "08:00:00"}]}
    r = restore(project, "automation.porch_light", "--at", "2026-01-08 12:00")
    assert "07:00:00" in r.stdout.split("config:\n", 1)[1]
    assert len(restore(project, "automation.porch_light", "--list").stdout.splitlines()) == 4
    assert "same as the current" in restore(project, "automation.porch_light", "--at", "2026-01-10 10:30").stderr


def test_restore_uncommitted_pull_and_deleted_object(project):
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    commit_mirror(project, porch("Porch light", "07:00:00", "aaa"), "2026-01-08T10:00:00")
    (project / "ha" / "automations" / "porch_light.yaml").write_text(porch("Porch light", "05:00:00", "bbb"))
    r = restore(project, "automation.porch_light")  # pulled but not committed yet: back to the last commit
    assert "+  at: '07:00:00'" in r.stdout
    commit_mirror(project, None, "2026-01-09T10:00:00")
    r = restore(project, "automation.porch_light")
    assert "no longer exists in HA" in r.stdout and 'ha_config_set_automation(entity_id="17", config=' in r.stdout


def test_restore_refuses_without_history(project):
    assert "git" in restore(project, "automation.porch_light").stderr
    assert restore(project, "light.kitchen").returncode != 0



# ---------- auto commit ----------

def test_log_commits_changelog_mirror_and_inventory_only(project):
    (project / ".ha-workbench.toml").write_text("auto_commit = true\n")
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    git = lambda *a: subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *a],  # noqa: E731
                                    cwd=project, capture_output=True, text=True)
    (project / "notes.md").write_text("mine\n")
    git("add", "notes.md")  # staged work of the user stays staged and out of the commit
    (project / "ha" / "automations").mkdir(parents=True)
    (project / "ha" / "automations" / "porch.yaml").write_text("alias: Porch\n")
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    r = subprocess.run([sys.executable, str(SCRIPTS / "notes.py"), "log", "Porch light later in winter"], cwd=project,
                       capture_output=True, text=True, env=env)
    assert "committed" in r.stdout, r.stdout + r.stderr
    assert git("log", "-1", "--format=%s").stdout.strip() == "Porch light later in winter"
    files = git("show", "--name-only", "--format=", "HEAD").stdout.split()
    assert sorted(files) == ["changelog.md", "ha/automations/porch.yaml"]
    assert "notes.md" in git("diff", "--cached", "--name-only").stdout


def test_log_without_auto_commit_commits_nothing(project):
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run([sys.executable, str(SCRIPTS / "notes.py"), "log", "x"], cwd=project, check=True, capture_output=True)
    assert subprocess.run(["git", "log"], cwd=project, capture_output=True).returncode != 0  # no commits yet



# ---------- changes ----------

def test_changes_lists_commits_with_objects_and_pending(project):
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    commit_mirror(project, porch("Porch light", "07:00:00", "aaa"), "2026-01-08T10:00:00")
    (project / "ha" / "scripts").mkdir()
    (project / "ha" / "scripts" / "good_night.yaml").write_text("sequence: []\n")
    (project / "ha" / "_meta.md").write_text("pulled\n")
    commit_mirror(project, porch("Porch light", "08:00:00", "bbb"), "2026-01-09T10:00:00")
    (project / "ha" / "automations" / "morning.yaml").write_text("alias: Morning\n")
    r = subprocess.run([sys.executable, str(SCRIPTS / "changes.py"), "--since", "2026-01-01"], cwd=project,
                       capture_output=True, text=True, env={**os.environ, "GIT_CEILING_DIRECTORIES": str(project.parent)})
    out = r.stdout.splitlines()
    assert out[0].startswith("2026-01-08 10:00  mirror 2026-01-08T10:00:00") and out[1].strip() == "new automation.porch_light"
    assert out[3].strip() == "changed automation.porch_light; new script.good_night"
    assert out[4] == "Not committed yet: new automation.morning"
    assert "_meta" not in r.stdout



# ---------- why, csv ----------

def test_why_names_the_cause(ha, project):
    data, url = ha
    t = local(8).timestamp()
    update(data, logbook=[
        {"entity_id": "cover.blind", "state": "closed", "when": t, "context_event_type": "automation_triggered",
         "context_entity_id": "automation.sun_protection", "context_name": "Sun protection",
         "context_message": "triggered by numeric state of sun.sun"},
        {"entity_id": "cover.blind", "state": "open", "when": t + 60, "context_user_id": "abcdef1234567890"},
        {"entity_id": "cover.blind", "state": "closed", "when": t + 120},
        {"entity_id": "light.group", "state": "on", "when": t + 180, "context_entity_id": "light.member", "context_state": "on"},
        {"entity_id": "light.other", "state": "on", "when": t + 240}])
    r = wb(project, url, "haclient.py", "why", "cover.blind", "--start", "2026-01-01")
    assert r.stdout.splitlines() == [
        "2026-01-10 08:00:00  closed  <- automation.sun_protection (Sun protection), triggered by numeric state of sun.sun",
        "2026-01-10 08:01:00  open  <- user abcdef12 (UI or app)",
        "2026-01-10 08:02:00  closed  <- no HA context: the device, its integration or a remote"]
    r = wb(project, url, "haclient.py", "why", "light.group", "--start", "2026-01-01")
    assert r.stdout.strip() == "2026-01-10 08:03:00  on  <- light.member became on"
    assert "not in the logbook" in wb(project, url, "haclient.py", "why", "sensor.power", "--start", "2026-01-01").stdout


DOOR_ALERT = {
    "alias": "Door alert", "triggers": [{"trigger": "state", "entity_id": "binary_sensor.door", "id": "open"}],
    "conditions": [{"condition": "state", "entity_id": "input_boolean.guests", "state": "off"}],
    "actions": [{"choose": [{"conditions": [{"condition": "trigger", "id": "open"}],
                             "sequence": [{"delay": {"seconds": 30}},
                                          {"action": "notify.mobile_app_phone", "data": {"message": "Door open"}}]}]},
                {"action": "light.turn_on", "target": {"entity_id": "light.kitchen_counter"}}]}


def run(run_id, start, end, execution, **detail):
    trig = {"description": "state of binary_sensor.door", "from_state": "off", "to_state": "on"}
    return {"run_id": run_id, "timestamp": {"start": start, "finish": end}, "state": "stopped", "execution": execution,
            "detail": {"trigger": trig, **detail}}


CHOOSE = [{"path": "action/0", "result": {"choice": 0}}, {"path": "action/0/choose/0", "result": {"result": True}},
          {"path": "action/0/choose/0/conditions/0", "result": {"result": True}},
          {"path": "action/0/choose/0/sequence/0", "result": {"delay": 30.0, "done": True}}]


def test_trace_one_line_per_run_and_one_run_in_detail(ha, project, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    data, url = ha
    autos = json.loads(data.read_text())["automations"]
    autos["door_alert"] = DOOR_ALERT
    scripts = {"close_garage": {"sequence": [{"action": "cover.close_cover", "target": {"entity_id": "cover.garage_door"}}]}}
    update(data, automations=autos, scripts=scripts, traces={
        "automation.door_alert": [  # newest first, as ha-mcp lists them
            run("r3", "2026-01-10T08:00:00+00:00", "2026-01-10T08:00:30+00:00", "error",
                action_trace=CHOOSE + [{"path": "action/0/choose/0/sequence/1",
                                        "error": "Action notify.mobile_app_phone not found"}]),
            run("r2", "2026-01-10T07:00:00+00:00", "2026-01-10T07:00:00.1+00:00", "failed_conditions",
                condition_results=[{"path": "condition/0", "result": False},
                                   {"path": "condition/0/entity_id/0", "result": False}]),
            run("r1", "2026-01-10T06:00:00+00:00", "2026-01-10T06:00:31+00:00", "finished",
                condition_results=[{"path": "condition/0", "result": True}],
                action_trace=CHOOSE + [{"path": "action/0/choose/0/sequence/1", "result": {}},
                                       {"path": "action/1", "result": {}}])],
        "script.close_garage": [run("s1", "2026-01-10T09:00:00+00:00", "2026-01-10T09:00:00+00:00", "finished",
                                    action_trace=[{"path": "sequence/0", "result": {}}])]})
    r = wb(project, url, "haclient.py", "trace", "automation.door_alert")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "2026-01-10 06:00:00  state of binary_sensor.door  ->  ran delay 30s; notify.mobile_app_phone; "
        "light.turn_on light.kitchen_counter (31s)",
        "2026-01-10 07:00:00  state of binary_sensor.door  ->  stopped at condition 1: state input_boolean.guests = off",
        "2026-01-10 08:00:00  state of binary_sensor.door  ->  error: ran delay 30s; notify.mobile_app_phone  "
        "ERROR Action notify.mobile_app_phone not found (30s)"]
    r = wb(project, url, "haclient.py", "trace", "door_alert", "--max", "1")
    assert r.stdout.splitlines()[0] == "(2 older runs left out: --max)" and "08:00:00" in r.stdout
    r = wb(project, url, "haclient.py", "trace", "automation.door_alert", "--run", "r1")
    assert "run r1  2026-01-10 06:00:00 (31s)  finished" in r.stdout
    assert "trigger  state of binary_sensor.door  (off -> on)" in r.stdout
    assert "condition/0" in r.stdout and "state input_boolean.guests = off  -> True" in r.stdout
    assert "choose  -> {\"choice\": \"option 1\"}" in r.stdout and "condition trigger id open" in r.stdout
    r = wb(project, url, "haclient.py", "trace", "script.close_garage")
    assert r.stdout.strip() == "2026-01-10 09:00:00  state of binary_sensor.door  ->  ran cover.close_cover cover.garage_door"
    r = wb(project, url, "haclient.py", "trace", "automation.morning")
    assert "no stored runs of automation.morning" in r.stdout


def log_entry(name, level, msg, src, count, first, last, exception=""):
    return {"name": name, "message": [msg] if isinstance(msg, str) else msg, "level": level, "source": [src, "1"],
            "timestamp": last, "first_occurred": first, "count": count, "exception": exception}


def test_logs_grouped_by_integration(ha, project, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    data, url = ha
    t = dt.datetime(2026, 1, 10, 8, 0, tzinfo=dt.timezone.utc).timestamp()
    update(data, system_log=[
        log_entry("homeassistant", "ERROR", "Error doing job: Exception in callback", "custom_components/acme/discovery.py",
                  120, t - 7200, t, "Traceback (most recent call last):\n  File x\nUnicodeDecodeError: bad byte"),
        log_entry("homeassistant.helpers.frame", "WARNING", "Detected that custom integration 'acme' calls a deprecated API",
                  "helpers/frame.py", 1, t - 7200, t - 7200),
        log_entry("homeassistant.components.mqtt.light.schema_json", "WARNING",
                  "Invalid color mode 'hs' received for entity light.kitchen_counter", "components/mqtt/light/schema_json.py",
                  40, t - 3600, t - 60),
        log_entry("homeassistant.components.select", "WARNING",
                  "Updating heatpump select took longer than the scheduled update interval 0:00:30",
                  "helpers/entity_platform.py", 4, t - 3600, t - 3600),
        log_entry("homeassistant.components.heatpump.coordinator", "ERROR", "Error fetching heatpump data: timeout",
                  "components/heatpump/coordinator.py", 3, t - 3600, t - 1800),
        log_entry("homeassistant.components.homekit", "WARNING", ["Cannot add sensor.a", "Cannot add sensor.b"],
                  "components/homekit/__init__.py", 2, t - 7200, t - 7200)])
    r = wb(project, url, "haclient.py", "logs")
    assert r.returncode == 0, r.stderr
    heads = [z for z in r.stdout.splitlines() if not z.startswith(" ")]
    assert heads == ["acme (custom)  1 error, 1 warning, 121x", "heatpump  1 error, 1 warning, 7x",
                     "mqtt  1 warning, 40x", "homekit  1 warning, 2x",
                     "(system log: the last distinct errors and warnings since HA started)"]
    out = " ".join(r.stdout.split())
    assert "ERROR 120x last 2026-01-10 08:00, first 2026-01-10 06:00 Error doing job: Exception in callback | UnicodeDecodeError: bad byte" in out
    assert "Cannot add sensor.a / Cannot add sensor.b" in out
    r = wb(project, url, "haclient.py", "logs", "--errors")
    assert "WARNING" not in r.stdout and "mqtt" not in r.stdout and "heatpump  1 error, 3x" in r.stdout
    r = wb(project, url, "haclient.py", "logs", "--since", "2026-01-10T07:30:00+00:00")
    assert [z for z in r.stdout.splitlines() if not z.startswith(" ")][:3] == [
        "acme (custom)  1 error, 120x", "heatpump  1 error, 3x", "mqtt  1 warning, 40x"]
    update(data, system_log=[])
    assert "no errors or warnings" in wb(project, url, "haclient.py", "logs").stdout


def test_relative_times_match_history_and_stats():
    """Regression: `why --start 40m` crashed, only `40min` was accepted, while history and stats take `40m`."""
    sys.path.insert(0, str(SCRIPTS))
    import haclient
    now = dt.datetime(2026, 1, 10, 8, 0, tzinfo=dt.timezone.utc)
    assert haclient.since("40m", now) == haclient.since("40min", now) == now - dt.timedelta(minutes=40)
    assert haclient.since("6H", now) == now - dt.timedelta(hours=6)
    assert haclient.since("1w", now) == now - dt.timedelta(weeks=1)
    with pytest.raises(SystemExit, match="Cannot read time"):
        haclient.since("yesterday", now)


def test_history_and_stats_send_minutes_not_months(monkeypatch):
    """Regression: ha-mcp reads `20m` as 20 months, so `history --start 20m` paged through the whole recorder."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import haclient
    c, sent = haclient.Client.__new__(haclient.Client), []
    c.call = lambda tool, **kw: sent.append(kw) or {"entities": []}
    c.history(["sensor.a"], start="20m", end="5m")
    c.history(["sensor.a"], start="20m", summary=True)
    c.stats("sensor.a", start="20m", period="5minute")
    now = dt.datetime.now(dt.timezone.utc)
    for kw in sent:
        assert dt.timedelta(minutes=19) < now - dt.datetime.fromisoformat(kw["start_time"]) < dt.timedelta(minutes=21)
    assert now - dt.datetime.fromisoformat(sent[0]["end_time"]) < dt.timedelta(minutes=6)
    assert haclient.absolute("2026-01-10T08:00") == "2026-01-10T08:00"


def test_stats_and_history_to_csv(ha, project):
    data, url = ha
    ms = int(local(10).timestamp() * 1000)
    update(data, statistics={"sensor.a": [{"start": ms, "mean": 1.5}], "sensor.b": [{"start": ms, "mean": 2.0}]},
           history={"switch.pump": [{"state": "on", "last_changed": local(8).isoformat()}]})
    out = project / "s.csv"
    r = wb(project, url, "haclient.py", "stats", "sensor.a", "sensor.b", "--period", "hour", "--csv", str(out))
    assert r.stdout.strip() == f"{out}: 1 rows"
    assert out.read_text().splitlines() == ["time,sensor.a,sensor.b", f"{local(10).replace(tzinfo=None).isoformat()},1.5,2.0"]
    r = wb(project, url, "haclient.py", "history", "switch.pump", "--csv", str(out))
    assert out.read_text().splitlines()[1].endswith(",switch.pump,on")


# ---------- who, timeline (mirror only) ----------

def query_project(project):
    (project / "inventory").mkdir()
    (project / "inventory" / "entities.tsv").write_text(
        "entity_id\tname\n" + "".join(f"{e}\tx\n" for e in (
            "cover.blind", "sun.sun", "input_boolean.holiday", "binary_sensor.rain", "light.hall", "sensor.power")))
    m = project / "ha"
    for d in ("automations", "scripts", "scenes", "dashboards"):
        (m / d).mkdir(parents=True)
    (m / "automations" / "sun.yaml").write_text(yaml.safe_dump({
        "alias": "Sun protection", "triggers": [{"trigger": "numeric_state", "entity_id": "sun.sun", "attribute": "elevation", "above": 20},
                                                {"trigger": "time", "at": "07:30:00"}],
        "conditions": [{"condition": "state", "entity_id": "input_boolean.holiday", "state": "off"},
                       {"condition": "time", "weekday": ["mon", "tue"]}],
        "actions": [{"action": "cover.close_cover", "target": {"entity_id": "cover.blind"}},
                    {"action": "script.evening"}]}))
    (m / "automations" / "rain.yaml").write_text(yaml.safe_dump({
        "alias": "Rain", "triggers": [{"trigger": "state", "entity_id": "binary_sensor.rain", "to": "on"},
                                      {"trigger": "sun", "event": "sunset", "offset": "-00:30:00"}],
        "actions": [{"choose": [{"conditions": [{"condition": "template", "value_template": "{{ is_state('light.hall', 'on') }}"}],
                                 "sequence": [{"action": "cover.open_cover", "target": {"entity_id": "cover.blind"}}]}]}]}))
    (m / "scripts" / "evening.yaml").write_text(yaml.safe_dump({"sequence": [{"action": "light.turn_on", "entity_id": "light.hall"}]}))
    (m / "scenes" / "movie.yaml").write_text(yaml.safe_dump({"entities": {"cover.blind": {"state": "closed"}}}))
    (m / "dashboards" / "home.yaml").write_text(yaml.safe_dump({"views": [{"cards": [{"entity": "cover.blind"}]}]}))


def mq(project, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / "mirror_query.py"), *args], cwd=project, capture_output=True, text=True)


def test_who_lists_roles_and_conflicts(project):
    query_project(project)
    r = mq(project, "who", "cover.blind")
    assert r.stdout.splitlines() == [
        "cover.blind",
        "  sets     automation.rain, automation.sun, scene.movie",
        "  shows    dashboard home",
        "  note     set by 2 automations: check that they do not work against each other"]
    r = mq(project, "who", "light.hall", "input_boolean.holiday", "script.evening")
    assert "light.hall\n  reads    automation.rain\n  sets     script.evening" in r.stdout
    assert "input_boolean.holiday\n  reads    automation.sun" in r.stdout
    assert "script.evening\n  runs     automation.sun" in r.stdout
    assert "light.turn_on" not in r.stdout  # a service, not an entity
    assert mq(project, "who", "cover.*", "--conflicts").stdout.strip() == \
        "cover.blind: set by 2 automations: automation.rain, automation.sun"
    assert "Not used anywhere" in mq(project, "who", "sensor.power").stdout


def test_timeline_orders_times_and_sun(project):
    query_project(project)
    assert mq(project, "timeline").stdout.splitlines() == [
        "Fixed times", "  07:30  automation.sun  Sun protection  [only mon,tue]",
        "Sun", "  sunset -00:30:00  automation.rain  Rain"]


def test_refs_finds_missing_and_disabled_entities_only_where_ids_belong(project):
    query_project(project)
    r = mq(project, "refs")
    assert r.returncode == 0 and "Every entity the mirror refers to exists" in r.stdout
    inv = project / "inventory" / "entities.tsv"
    inv.write_text(inv.read_text().replace("entity_id\tname\n", "entity_id\tname\tflags\n").replace("\tx\n", "\tx\t\n")
                   + "switch.old_plug\tx\tdisabled,config\n")
    m = project / "ha"
    (m / "automations" / "unlatch.yaml").write_text(yaml.safe_dump({
        "alias": "Unlatch", "description": "Was sensor.prose_only before the rename",
        "triggers": [{"trigger": "state", "entity_id": ["input_button.latch"]},
                     {"trigger": "template", "value_template": "{{ states('sensor.gone') | float > 3 }}"}],
        "conditions": [{"condition": "template", "value_template": "{{ trigger.to_state.state != 'x' }}"}],
        "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}},
                    {"action": "switch.turn_off", "entity_id": "switch.old_plug"},
                    {"action": "{{ 'light.turn_on' if is_state('light.hall', 'off') else 'light.turn_off' }}",
                     "target": {"entity_id": "{{ trigger.entity_id }}"}}]}))
    (m / "scenes" / "night.yaml").write_text(yaml.safe_dump({"entities": {"light.renamed": {"state": "off"}}}))
    (m / "dashboards" / "power.yaml").write_text(yaml.safe_dump({"views": [{"cards": [
        {"type": "entities", "entities": ["sensor.power", {"entity": "sensor.old_power"}]},
        {"type": "custom:apexcharts-card", "series": [{"entity": "sensor.power",
                                                       "data_generator": "const ids = ['sensor.js_gone']; return [];"}]},
        {"type": "markdown", "content": "{% set e = 'sensor.macro_gone' %}{{ states(e) }}"},
        {"type": "picture", "image": "/local/plan.png"}]}]}))
    (m / "helpers").mkdir()
    (m / "helpers" / "utility_meter.yaml").write_text(yaml.safe_dump([{"title": "Daily", "options": {"source": "sensor.meter_gone"}}]))
    (m / "energy").mkdir()
    (m / "energy" / "prefs.yaml").write_text(yaml.safe_dump({"energy_sources": [
        {"type": "grid", "stat_energy_from": "sensor.grid_gone", "stat_cost": None}]}))
    (m / "yaml").mkdir()
    (m / "yaml" / "configuration.yaml").write_text(
        "homeassistant:\n  packages: !include_dir_named packages\nhttp:\n  api_password: !secret pw\n"
        "template:\n- sensor:\n  - name: Dew\n    default_entity_id: sensor.dew\n"
        "    state: \"{{ states.sensor.yaml_gone.state }}\"\n")
    (m / "automations" / "bp.yaml").write_text(yaml.safe_dump({
        "alias": "From blueprint", "use_blueprint": {"path": "motion_light.yaml",
                                                     "input": {"motion": "binary_sensor.bp_gone", "delay": 120}}}))
    r = mq(project, "refs")
    assert r.returncode == 1, r.stderr
    out = r.stdout
    for line in ["  input_button.latch  <- automation.unlatch", "  sensor.gone  <- automation.unlatch",
                 "  light.renamed  <- scene.night", "  sensor.old_power  <- dashboard power",
                 "  sensor.js_gone  <- dashboard power", "  sensor.macro_gone  <- dashboard power",
                 "  sensor.meter_gone  <- helpers utility_meter", "  sensor.grid_gone  <- energy preferences",
                 "  sensor.yaml_gone  <- file yaml/configuration.yaml", "  binary_sensor.bp_gone  <- automation.bp",
                 "Disabled\n  switch.old_plug  <- automation.unlatch"]:
        assert line in out, line
    # prose, services, attribute paths, templates choosing the entity, file names, own definitions: not references
    for word in ("prose_only", "turn_on", "turn_off", "trigger.", "plan.png", "sensor.dew", "light.hall", "sensor.power"):
        assert word not in out, word
    assert "10 missing, 1 disabled" in out


def test_outline_lists_cards_with_paths_and_prints_one_part(project):
    query_project(project)
    d = project / "ha" / "dashboards"
    (d / "dashboard-home.yaml").write_text(yaml.safe_dump({"views": [
        {"title": "Home", "path": "home", "type": "sections",
         "badges": [{"type": "entity", "entity": "sun.sun"}],
         "sections": [{"cards": [
             {"type": "heading", "heading": "Living room"},
             {"type": "tile", "entity": "cover.blind", "name": "Blind"},
             {"type": "custom:bubble-card", "card_type": "pop-up", "hash": "#living",
              "cards": [{"type": "custom:bubble-card", "card_type": "button", "entity": "light.hall",
                         "name": "{{ states('sensor.power') }} W"}]},
             {"type": "conditional", "conditions": [{"condition": "state", "entity": "binary_sensor.rain", "state": "on"}],
              "card": {"type": "vertical-stack", "cards": [{"type": "markdown", "content": "It rains"}]}}]}]},
        {"title": "Charts", "path": "charts",
         "cards": [{"type": "custom:apexcharts-card", "header": {"title": "Power"},
                    "series": [{"entity": "sensor.power", "type": "line"}]}]}]}))
    (d / "map.yaml").write_text(yaml.safe_dump({"strategy": {"type": "map"}}))
    r = mq(project, "outline", "dashboard-home")
    assert r.returncode == 0, r.stderr
    lines = [" ".join(z.split()) for z in r.stdout.splitlines()]
    assert lines[:10] == [
        "views.0 view \"Home\" /home sections",
        "views.0.badges 1 badges sun.sun",
        "views.0.sections.0 section \"Living room\"",
        "views.0.sections.0.cards.0 heading \"Living room\"",
        "views.0.sections.0.cards.1 tile \"Blind\" cover.blind",
        "views.0.sections.0.cards.2 bubble-card pop-up \"#living\"",
        "views.0.sections.0.cards.2.cards.0 bubble-card button \"(template)\" light.hall, sensor.power",
        "views.0.sections.0.cards.3 conditional binary_sensor.rain",
        "views.0.sections.0.cards.3.card vertical-stack",
        "views.0.sections.0.cards.3.card.cards.0 markdown"]
    assert "views.1.cards.0 apexcharts-card sensor.power" in lines  # series types are no cards
    assert len([z for z in lines if z.startswith("views.1")]) == 2
    r = mq(project, "outline", "dashboard-home", "--view", "charts")
    assert "views.0" not in r.stdout and "views.1.cards.0" in r.stdout
    r = mq(project, "outline", "dashboard-home", "--part", "views.0.sections.0.cards.1")
    assert yaml.safe_load(r.stdout) == {"type": "tile", "entity": "cover.blind", "name": "Blind"}
    assert "No part 'views.0.sections.5'" in mq(project, "outline", "dashboard-home", "--part", "views.0.sections.5").stderr
    assert "strategy map" in mq(project, "outline", "map").stdout
    assert "Dashboards: dashboard-home, home, map" in mq(project, "outline", "nope").stderr


# ---------- dashboard push ----------

def test_dashboard_push_locks_diffs_writes_and_mirrors(ha, project):
    data, url = ha
    assert wb(project, url, "mirror.py", "dashboards").returncode == 0
    new = {"views": [{"title": "Home", "cards": [{"type": "tile", "entity": "light.kitchen_counter"}]}]}
    f = project / "home.yaml"
    f.write_text(yaml.safe_dump(new))
    r = wb(project, url, "dashboard.py", "push", "dashboard-home", str(f), "--dry")
    assert r.returncode == 0, r.stderr
    assert "dashboard-home: +4 -1 lines" in r.stdout and "+  - entity: light.kitchen_counter" in r.stdout
    assert "Dry run: nothing written." in r.stdout
    assert json.loads(data.read_text())["dashboards"]["dashboard-home"] == DATA["dashboards"]["dashboard-home"]

    r = wb(project, url, "dashboard.py", "push", "dashboard-home", str(f))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Wrote dashboard-home: +4 -1 lines" in r.stdout and "mirror updated" in r.stdout
    assert json.loads(data.read_text())["dashboards"]["dashboard-home"] == new
    assert yaml.safe_load((project / "ha" / "dashboards" / "dashboard-home.yaml").read_text()) == new
    assert "No change" in wb(project, url, "dashboard.py", "push", "dashboard-home", str(f)).stdout

    # a change made in the HA UI since the last mirror pull is not overwritten unseen
    d = json.loads(data.read_text())
    d["dashboards"]["dashboard-home"]["views"][0]["title"] = "Home (edited in UI)"
    data.write_text(json.dumps(d))
    f.write_text(yaml.safe_dump({"views": [{"title": "Home 2"}]}))
    r = wb(project, url, "dashboard.py", "push", "dashboard-home", str(f))
    assert r.returncode == 1 and "was changed in HA since the last mirror pull" in r.stdout
    assert json.loads(data.read_text())["dashboards"]["dashboard-home"]["views"][0]["title"] == "Home (edited in UI)"
    r = wb(project, url, "dashboard.py", "push", "dashboard-home", str(f), "--force")
    assert r.returncode == 0 and json.loads(data.read_text())["dashboards"]["dashboard-home"] == {"views": [{"title": "Home 2"}]}


def test_dashboard_push_new_dashboard_and_templates(ha, project):
    data, url = ha
    f = project / "garden.json"
    f.write_text(json.dumps({"views": [{"cards": [{"type": "markdown", "content": "{{ states('sun.sun') }}"},
                                                  {"type": "markdown", "content": "{{ broken"}]}]}))
    r = wb(project, url, "dashboard.py", "push", "dashboard-garden", str(f), "--dry", "--check-templates")
    assert r.returncode == 1
    assert "(new dashboard)" in r.stdout and "template ok" in r.stdout and "template ERR  {{ broken" in r.stdout
    r = wb(project, url, "dashboard.py", "push", "dashboard-garden", str(f), "--icon", "mdi:flower")
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(data.read_text())["dashboard_meta"]["dashboard-garden"] == {"title": "Garden", "icon": "mdi:flower"}
    assert (project / "ha" / "dashboards" / "dashboard-garden.yaml").exists()
    # an existing dashboard that is not in the mirror yet: pull first
    d = json.loads(data.read_text())
    d["dashboards"]["dashboard-other"] = {"views": []}
    data.write_text(json.dumps(d))
    r = wb(project, url, "dashboard.py", "push", "dashboard-other", str(f))
    assert r.returncode == 1 and "not in the mirror" in r.stdout


def test_publish_dashboard_from_a_generator_script(ha, project):
    data, url = ha
    wb(project, url, "mirror.py", "dashboards")
    gen = project / "gen.py"
    gen.write_text(f"""import sys
sys.path.insert(0, {str(SCRIPTS)!r})
from haclient import publish_dashboard
config = {{"views": [{{"title": "Generated", "cards": [{{"type": "markdown", "content": "{{{{ states('sun.sun') }}}}"}}]}}]}}
sys.exit(publish_dashboard("dashboard-home", config, templates=["{{{{ states('sun.sun') }}}}"]))
""")
    env = {**os.environ, "HA_MCP_URL": url, "HOME": str(project.parent)}
    run_gen = lambda *a: subprocess.run([sys.executable, str(gen), *a], cwd=project, env=env,  # noqa: E731
                                        capture_output=True, text=True, timeout=60)
    r = run_gen("--dry", "--json", str(project / "out.json"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "template ok" in r.stdout and "Dry run" in r.stdout
    assert json.loads((project / "out.json").read_text())["views"][0]["title"] == "Generated"
    r = run_gen()
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(data.read_text())["dashboards"]["dashboard-home"]["views"][0]["title"] == "Generated"


def test_resolve_url_stays_for_project_scripts(stdio_data, project):
    """Project scripts import resolve_url (a removal in 0.4.0 broke dashboard generators)."""
    code = "import sys; sys.path.insert(0, sys.argv[1]); from haclient import resolve_url; print(resolve_url())"
    env = {**os.environ, "HA_MCP_URL": "http://homeassistant.local:9584/mcp", "HOME": str(project.parent)}
    r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS)], cwd=project, env=env, capture_output=True, text=True)
    assert r.stdout.strip() == "http://homeassistant.local:9584/mcp", r.stderr
    env = {k: v for k, v in env.items() if k != "HA_MCP_URL"} | {"HA_MCP_COMMAND": "uvx ha-mcp"}
    r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS)], cwd=project, env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "runs over stdio" in r.stderr


# ---------- health ----------

def st(eid, state, hours_ago, **attrs):
    t = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours_ago)
    return {"entity_id": eid, "state": state, "attributes": attrs, "last_changed": t.isoformat()}


def test_health_groups_by_device_and_skips_normal_states(ha, project):
    data, url = ha
    (project / "inventory").mkdir()
    rows = [("switch.valve_a", "Garden valve", "mqtt", "garden", ""), ("sensor.valve_a_flow", "Garden valve", "mqtt", "garden", ""),
            ("sensor.hp_power", "Heat pump", "heatpump", "basement", ""), ("sensor.hp_flow", "Heat pump", "heatpump", "basement", ""),
            ("sensor.hp_error", "Heat pump", "heatpump", "basement", ""), ("sensor.hp_cost", "Heat pump", "heatpump", "basement", ""),
            ("sensor.phone_pace", "Phone", "mobile_app", "", ""), ("sensor.phone_steps", "Phone", "mobile_app", "", ""),
            ("button.restart_router", "Router", "router", "", "config"),
            ("sensor.door_battery", "Door", "zigbee", "hall", "diagnostic"),
            ("binary_sensor.smoke_battery_low", "Smoke", "zigbee", "hall", "diagnostic"),
            ("sensor.home_battery_soc", "Home battery", "inverter", "basement", "")]
    (project / "inventory" / "entities.tsv").write_text(
        "entity_id\tname\tdomain\tarea_id\tplatform\tdevice\tunique_id\tflags\tdevice_class\n"
        + "".join(f"{e}\tx\t{e.split('.')[0]}\t{area}\t{plat}\t{dev}\t{e}\t{flags}\t\n" for e, dev, plat, area, flags in rows))
    update(data, all_states=[
        st("sun.sun", "above_horizon", 30),  # oldest state: HA started 30 h ago
        st("switch.valve_a", "unavailable", 10), st("sensor.valve_a_flow", "unavailable", 10),
        st("sensor.hp_power", "1200", 1), st("sensor.hp_flow", "unavailable", 8), st("sensor.hp_error", "unknown", 8),
        st("sensor.hp_cost", "3.1", 2),
        st("sensor.phone_pace", "unknown", 20), st("sensor.phone_steps", "4000", 1),
        st("button.restart_router", "unknown", 30),
        st("sensor.loose_power", "unavailable", 30), st("sensor.loose_recent", "unavailable", 1),
        st("sensor.door_battery", "12", 3, device_class="battery"),
        st("binary_sensor.smoke_battery_low", "on", 3, device_class="battery"),
        st("sensor.home_battery_soc", "5", 3, device_class="battery"),
        st("automation.porch_light", "off", 4, friendly_name="Porch light"),
        st("automation.broken", "unavailable", 30)])
    r = wb(project, url, "haclient.py", "health")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "Devices offline (every entity down):",
        "  Garden valve (mqtt, garden): 2 entities, 10h00m",
        "Devices partly unavailable (6 h or longer, largest share first):",
        "  Heat pump (heatpump, basement): 1 of 4 unavailable, sensor.hp_flow",
        "Entities without a device, down 6 h or longer:",
        "  automation.broken  unavailable, since HA started (1d06h ago)",
        "  sensor.loose_power  unavailable, since HA started (1d06h ago)",
        "Batteries below 20 %:",
        "  binary_sensor.smoke_battery_low  low",
        "  sensor.door_battery  12 %",
        "Automations not running:",
        "  automation.broken  unavailable: its config is broken, see ha-wb logs",
        "  automation.porch_light  turned off, 4h00m  (Porch light)"]
    r = wb(project, url, "haclient.py", "health", "--hours", "12", "--battery", "10")
    assert "Garden valve" not in r.stdout and "Heat pump" not in r.stdout and "door_battery" not in r.stdout
    assert "smoke_battery_low" in r.stdout and "sensor.loose_power" in r.stdout
    assert "button.restart_router" in wb(project, url, "haclient.py", "health", "--unknown").stdout
    update(data, all_states=[st("sun.sun", "above_horizon", 30), st("sensor.door_battery", "80", 3, device_class="battery")])
    assert "Nothing down for 6 h or longer" in wb(project, url, "haclient.py", "health").stdout


def test_stats_compare_before_and_after_a_date(ha, project, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    data, url = ha
    cut = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=2)).replace(minute=0, second=0, microsecond=0)
    hours = [cut + dt.timedelta(hours=h) for h in range(-30, 30)]  # 30 h either side, only 24 count with --days 1
    ms = lambda t: int(t.timestamp() * 1000)  # noqa: E731
    update(data, statistics={
        "sensor.room_temp": [{"start": ms(t), "mean": 20.0 if t < cut else 22.0, "min": 18.0 if t < cut else 21.0,
                              "max": 23.0 if t < cut else 24.0} for t in hours],
        "sensor.energy": [{"start": ms(t), "change": 0.5 if t < cut else 0.25} for t in hours]})
    r = wb(project, url, "haclient.py", "stats", "sensor.room_temp", "sensor.energy", "sensor.none",
           "--compare", cut.isoformat(), "--days", "1")
    assert r.returncode == 0, r.stderr
    lines = [" ".join(z.split()) for z in r.stdout.splitlines()]
    assert lines[0].endswith("(1 days each, hour values)")
    assert lines[1:] == [
        "sensor.room_temp mean 20 22 +2 (+10 %)", "min 18 21 +3 (+17 %)", "max 23 24 +1 (+4 %)", "values 24 24",
        "sensor.energy change 12 6 -6 (-50 %)", "values 24 24",
        "sensor.none (no long-term statistics: only entities with a state_class have them)"]
    r = wb(project, url, "haclient.py", "stats", "sensor.room_temp", "--compare", cut.isoformat(), "--days", "1",
           "--hours", f"{cut.hour}")
    assert "only hours" in r.stdout and " ".join(r.stdout.split()).count("values 1 1") == 1
    r = wb(project, url, "haclient.py", "stats", "sensor.room_temp", "--compare", "10m")
    assert r.returncode == 1 and "at least an hour in the past" in r.stderr


def test_restore_dashboard_through_push(ha, project):
    data, url = ha
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(project.parent), "HOME": str(project.parent)}
    git = lambda *a: subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *a],  # noqa: E731
                                    cwd=project, check=True, capture_output=True)
    git("init", "-q")
    assert wb(project, url, "mirror.py", "dashboards").returncode == 0
    git("add", "-A")
    git("commit", "-qm", "first")
    d = json.loads(data.read_text())
    d["dashboards"]["dashboard-home"] = {"views": [{"title": "Home, rebuilt", "cards": [{"type": "tile", "entity": "sun.sun"}]}]}
    data.write_text(json.dumps(d))
    wb(project, url, "mirror.py", "dashboards")
    git("add", "-A")
    git("commit", "-qm", "second")
    r = subprocess.run([sys.executable, str(SCRIPTS / "restore.py"), "dashboard-home"], cwd=project, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "dashboard dashboard-home: version" in r.stdout and "+- title: Home" in r.stdout
    assert "config:" not in r.stdout  # a dashboard's config goes to a file, not into the output
    saved = Path(re.search(r"Old config saved to (\S+)", r.stdout).group(1))
    assert saved.is_relative_to(project.parent) and yaml.safe_load(saved.read_text()) == DATA["dashboards"]["dashboard-home"]
    assert f"ha-wb dashboard push dashboard-home {saved} --dry" in r.stdout
    r = wb(project, url, "dashboard.py", "push", "dashboard-home", str(saved))
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(data.read_text())["dashboards"]["dashboard-home"] == DATA["dashboards"]["dashboard-home"]
    r = subprocess.run([sys.executable, str(SCRIPTS / "restore.py"), "dashboard-nope"], cwd=project, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 1 and "no history" in r.stderr

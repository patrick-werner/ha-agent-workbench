"""Mirror, inventory, notes and doctor against a fake ha-mcp server. Needs PyYAML for the mirror."""

from __future__ import annotations

import json
import os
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

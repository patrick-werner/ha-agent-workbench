"""End-to-end tests for the guard hooks: JSON in on stdin, JSON out, as Claude Code and Codex call them."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / "scripts" / "guard.py"
sys.path.insert(0, str(ROOT / "scripts"))
import guard  # noqa: E402


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture()
def project(tmp_path: Path, monkeypatch) -> Path:
    proj = tmp_path / "home"
    proj.mkdir()
    (proj / ".ha-workbench.toml").write_text('generator_globs = ["tools/*.py"]\n')
    (proj / "changelog.md").write_text("# Changelog\n")
    (proj / "ha" / "automations").mkdir(parents=True)
    (proj / "ha" / "automations" / "a.yaml").write_text("alias: a\n")
    (proj / "inventory").mkdir()
    (proj / "inventory" / "entities.tsv").write_text(
        "entity_id\tname\tdomain\tarea_id\tplatform\tdevice\tunique_id\tflags\tdevice_class\n"
        "cover.garage\tGarage\tcover\tgarage\tx\t\t1\t\tgarage\n"
        "cover.blind\tBlind\tcover\tliving\tx\t\t2\t\tshutter\n")
    git(proj, "init", "-q")
    git(proj, "-c", "user.email=t@example.com", "-c", "user.name=t", "add", ".")
    git(proj, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "init")
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("HA_MCP_URL", "http://127.0.0.1:9/mcp")  # never reach a real Home Assistant
    return proj


def run(event: str, proj: Path, codex: bool = False, **payload) -> dict | None:
    payload = {"session_id": "s1", "cwd": str(proj), **payload}
    payload = {k: v for k, v in payload.items() if v is not None or k != "tool_name"} if payload.get("tool_name", 1) is None else payload
    if codex:
        payload["turn_id"] = "t1"
    r = subprocess.run([sys.executable, str(GUARD), event], input=json.dumps(payload), capture_output=True,
                       text=True, env=os.environ.copy())
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def decision(out: dict | None) -> str | None:
    return out and out.get("hookSpecificOutput", {}).get("permissionDecision")


# ---------- shell parsing ----------

@pytest.mark.parametrize("cmd, want", [
    ("cat > a.md <<'X'\ngrep -i <term> inventory/entities.tsv\nX", ["a.md"]),
    ('echo "x > inventory/y"', []),
    ("python3 x.py > out.txt 2>&1", ["out.txt"]),
    ("ls >> log.txt; rm -f ha/a.yaml", ["log.txt", "ha/a.yaml"]),
    ("cmd &> all.log", ["all.log"]),
    ("cp a.yaml ha/automations/", ["ha/automations"]),
    ("mv ha/x.yaml /tmp/", ["ha/x.yaml", "/tmp"]),
    ("cd ha && echo x > a.yaml", ["ha/a.yaml"]),
    ("cd sub; rm ../inventory/x", ["inventory/x"]),
    ("echo x >| ha/x", ["ha/x"]),
    ("# remove it\nrm ha/automations/a.yaml", ["ha/automations/a.yaml"]),
    ("echo a#b > ha/x", ["ha/x"]),
    ("cat > notes.md <<'END-NOTE'\nrm inventory/entities.tsv\nEND-NOTE", ["notes.md"]),
    ("cat <<\\EOF > notes.md\nrm ha/x\nEOF", ["notes.md"]),
])
def test_bash_targets(cmd, want):
    assert guard.bash_targets(cmd) == want


def test_invocations():
    assert guard.invocations("ha-wb mirror automation.x && ha-wb note log 'y'") == [
        ("mirror", ["automation.x"]), ("note", ["log", "y"])]
    assert guard.invocations("uv run tools/gen.py --dry") == [("tools/gen.py", ["--dry"])]
    assert guard.invocations('echo "ha-wb mirror"') == []
    assert guard.mirror_args("ha-wb mirror --check") is None


def test_patch_targets():
    patch = "*** Begin Patch\n*** Update File: ha/a.yaml\n@@\n-x\n+y\n*** Add File: notes.md\n+z\n*** End Patch"
    assert guard.patch_targets(patch) == ["ha/a.yaml", "notes.md"]


# ---------- pre ----------

def test_no_config_no_action(tmp_path):
    assert run("pre", tmp_path, tool_name="Write", tool_input={"file_path": str(tmp_path / "ha" / "x")}) is None


def test_generated_folders_read_only(project):
    out = run("pre", project, tool_name="Write", tool_input={"file_path": str(project / "ha" / "x.yaml")})
    assert decision(out) == "deny"
    out = run("pre", project, codex=True, tool_name="apply_patch",
              tool_input={"command": "*** Begin Patch\n*** Update File: inventory/entities.tsv\n*** End Patch"})
    assert decision(out) == "deny"
    assert run("pre", project, tool_name="Write", tool_input={"file_path": str(project / "notes.md")}) is None
    assert decision(run("pre", project, tool_name="Bash", tool_input={"command": "rm ha/automations/a.yaml"})) == "deny"


def test_lock_asks_in_claude_and_denies_in_codex(project):
    call = {"tool_name": "mcp__home-assistant__ha_call_service",
            "tool_input": {"domain": "lock", "service": "unlock", "entity_id": "lock.front_door"}}
    assert decision(run("pre", project, **call)) == "ask"
    out = run("pre", project, codex=True, **call)
    assert decision(out) == "deny"
    assert "approve" in out["hookSpecificOutput"]["permissionDecisionReason"]


def approve(project, *keys):
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PLUGIN_DATA", "PLUGIN_DATA")}
    subprocess.run([sys.executable, str(GUARD), "approve", *keys], cwd=project, check=True, capture_output=True, env=env)


def test_codex_approval_is_single_use_and_project_wide(project):
    """Approve runs in the agent's shell without the hook's plugin env vars, in a new session."""
    call = {"tool_name": "mcp__home-assistant__ha_call_service",
            "tool_input": {"domain": "lock", "service": "lock", "entity_id": "lock.front_door"}}
    approve(project, "domain:lock", "lock.front_door")
    assert run("pre", project, codex=True, session_id="fresh", **call) is None
    assert decision(run("pre", project, codex=True, session_id="fresh", **call)) == "deny"


def test_claude_ignores_approvals(project):
    call = {"tool_name": "mcp__home-assistant__ha_call_service",
            "tool_input": {"domain": "lock", "service": "lock", "entity_id": "lock.front_door"}}
    approve(project, "domain:lock", "lock.front_door")
    assert decision(run("pre", project, **call)) == "ask"


@pytest.mark.parametrize("tool, inp", [
    ("ha_call_service", {"domain": "LOCK", "service": "unlock", "entity_id": "LOCK.FRONT_DOOR"}),
    ("ha_config_set_script", {"script_id": "x", "run_sequence": [{"action": "lock.unlock", "target": {"entity_id": "lock.front"}}]}),
    ("ha_config_set_automation", {"config": {"actions": [{"action": "lock.unlock"}]}, "run_actions": True}),
    ("ha_call_write_tool", {"name": "ha_call_service", "arguments": {"domain": "lock", "service": "unlock"}}),
    ("ha_call_write_tool", {"name": "ha_call_service", "arguments": json.dumps({"domain": "siren", "service": "turn_on"})}),
    ("ha_call_service", {"domain": "cover", "service": "open_cover", "entity_id": "all"}),
    ("ha_call_service", {"domain": "cover", "service": "open_cover", "target": {"device_id": "abc"}}),
    ("ha_manage_custom_tool", {"action": "run", "code": "..."}),
])
def test_guard_cannot_be_sidestepped(project, tool, inp):
    assert decision(run("pre", project, tool_name=f"mcp__home-assistant__{tool}", tool_input=inp)) == "ask"


def test_defining_a_script_with_a_lock_is_not_guarded(project):
    inp = {"script_id": "x", "config": {"sequence": [{"action": "lock.unlock"}]}}
    assert run("pre", project, tool_name="mcp__home-assistant__ha_config_set_script", tool_input=inp) is None


def test_device_class_from_inventory(project):
    garage = {"tool_name": "mcp__plugin_x_home-assistant__ha_call_service",
              "tool_input": {"domain": "cover", "service": "open_cover", "entity_id": "cover.garage"}}
    blind = {"tool_name": "mcp__home-assistant__ha_call_service",
             "tool_input": {"domain": "cover", "service": "open_cover", "entity_id": "cover.blind"}}
    assert decision(run("pre", project, **garage)) == "ask"
    assert run("pre", project, **blind) is None


def test_backup_restore_needs_approval(project):
    out = run("pre", project, tool_name="mcp__home-assistant__ha_manage_backup", tool_input={"action": "restore", "backup_id": "b1"})
    assert decision(out) == "ask"
    assert run("pre", project, tool_name="mcp__home-assistant__ha_manage_backup", tool_input={"action": "create"}) is None


# ---------- post and stop ----------

def change_automation(project):
    run("post", project, tool_name="mcp__home-assistant__ha_config_set_automation",
        tool_input={"identifier": "automation.a"})


def test_change_needs_mirror_and_log(project):
    change_automation(project)
    out = run("stop", project)
    assert out["decision"] == "block"
    assert "mirror automation.a" in out["reason"] and "note log" in out["reason"]


def test_reminder_clears_after_mirror_and_log(project):
    change_automation(project)
    run("pre", project, tool_name="Bash", tool_input={"command": "ha-wb mirror automations"})
    run("post", project, tool_name="Bash", tool_input={"command": "ha-wb mirror automations"})
    (project / "changelog.md").write_text("# Changelog\n\n## 2026-01-01\n\n- changed a\n")
    run("post", project, tool_name="Bash", tool_input={"command": "ha-wb note log 'changed a'"})
    assert run("stop", project) is None


def test_mirror_after_log_does_not_re_arm(project):
    """Regression: change, log, then mirror used to ask for a changelog entry again."""
    change_automation(project)
    (project / "changelog.md").write_text("# Changelog\n\n- changed a\n")
    run("post", project, tool_name="Bash", tool_input={"command": "ha-wb note log 'changed a'"})
    run("pre", project, tool_name="Bash", tool_input={"command": "ha-wb mirror automations"})
    (project / "ha" / "automations" / "a.yaml").write_text("alias: a2\n")
    run("post", project, tool_name="Bash", tool_input={"command": "ha-wb mirror automations"})
    assert run("stop", project) is None


def test_mirror_log_and_commit_in_one_command_needs_nothing(project):
    """Regression: change, then `mirror && note log && git commit` in one command asked for an entry again,
    because by the post hook the entry was already committed and the drift looked unexplained."""
    change_automation(project)
    cmd = "ha-wb mirror automations && ha-wb note log 'changed a' && git add -A && git commit -m 'changed a'"
    run("pre", project, tool_name="Bash", tool_input={"command": cmd})
    (project / "ha" / "automations" / "a.yaml").write_text("alias: a2\n")
    (project / "changelog.md").write_text("# Changelog\n\n- changed a\n")
    git(project, "-c", "user.email=t@example.com", "-c", "user.name=t", "add", ".")
    git(project, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "changed a")
    run("post", project, tool_name="Bash", tool_input={"command": cmd})
    assert run("stop", project) is None


def test_ui_drift_without_log_asks_for_entry(project):
    run("pre", project, tool_name="Bash", tool_input={"command": "ha-wb mirror"})
    (project / "ha" / "automations" / "a.yaml").write_text("alias: changed in UI\n")
    run("post", project, tool_name="Bash", tool_input={"command": "ha-wb mirror"})
    out = run("stop", project)
    assert out and "note log" in out["reason"]


def test_generator_run_needs_log_but_dry_run_does_not(project):
    run("post", project, tool_name="Bash", tool_input={"command": "uv run tools/gen.py --dry"})
    assert run("stop", project) is None
    run("post", project, tool_name="Bash", tool_input={"command": "uv run tools/gen.py"})
    assert run("stop", project)["decision"] == "block"


def test_dashboard_push_needs_log_but_dry_run_does_not(project):
    for cmd in ("ha-wb dashboard push dashboard-home home.yaml --dry", "ha-wb dashboard push --help"):
        run("post", project, tool_name="Bash", tool_input={"command": cmd})
        assert run("stop", project) is None
    run("post", project, tool_name="Bash", tool_input={"command": "ha-wb dashboard push dashboard-home home.yaml"})
    out = run("stop", project)
    assert out["decision"] == "block" and "note log" in out["reason"]


def test_stop_hook_active_never_blocks_twice(project):
    change_automation(project)
    assert run("stop", project, stop_hook_active=True) is None


def test_reminds_once_per_set_of_open_items(project):
    change_automation(project)
    assert run("stop", project)["decision"] == "block"
    assert run("stop", project, stop_hook_active=True) is None
    assert run("stop", project) is None                      # next turn, nothing new
    change_automation(project)                               # a new change
    assert run("stop", project)["decision"] == "block"


def test_full_mirror_without_drift_needs_no_log(project):
    """Regression: _meta.md gets a new timestamp on every full pull."""
    run("pre", project, tool_name="Bash", tool_input={"command": "ha-wb mirror"})
    (project / "ha" / "_meta.md").write_text("- Last full pull: now\n")
    run("post", project, tool_name="Bash", tool_input={"command": "ha-wb mirror"})
    assert run("stop", project) is None


@pytest.mark.parametrize("tool, inp", [
    ("ha_manage_energy_prefs", {"action": "get"}),
    ("ha_manage_energy_prefs", {"mode": "get"}),
    ("ha_manage_energy_prefs", {"mode": "add_device", "stat_consumption": "sensor.fridge_energy", "dry_run": True}),
    ("ha_manage_blueprints", {"action": "list"}),
    ("ha_manage_updates", {"action": "list"}),
])
def test_read_only_manage_actions_need_nothing(project, tool, inp):
    run("post", project, tool_name=f"mcp__home-assistant__{tool}", tool_input=inp)
    assert run("stop", project) is None


def test_repo_without_commits_treats_mirror_drift_as_explained(tmp_path, monkeypatch):
    proj = tmp_path / "new"
    (proj / "ha").mkdir(parents=True)
    (proj / ".ha-workbench.toml").write_text("")
    git(proj, "init", "-q")
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    run("pre", proj, tool_name="Bash", tool_input={"command": "ha-wb mirror"})
    (proj / "ha" / "a.yaml").write_text("x\n")
    run("post", proj, tool_name="Bash", tool_input={"command": "ha-wb mirror"})
    assert run("stop", proj) is None


@pytest.mark.parametrize("kinds, tool, inp, want, not_want", [
    (None, "ha_manage_energy_prefs", {"mode": "add_device", "stat_consumption": "sensor.fridge_energy"},
     "mirror energy", "`ha-wb inventory`"),
    (None, "ha_config_set_dashboard_resource", {"url": "/local/card.js", "resource_type": "module"},
     "mirror resources", "mirror dashboards"),
    (None, "ha_set_zone", {"name": "Office"}, "`ha-wb inventory`", "mirror zones"),
    ('["automations", "zones"]', "ha_set_zone", {"name": "Office"}, "mirror zones", None),
    ('["automations"]', "ha_manage_energy_prefs", {"mode": "set", "config": {}}, None, "mirror energy"),
])
def test_follow_up_for_energy_resources_and_zones(project, kinds, tool, inp, want, not_want):
    if kinds:
        cfg = project / ".ha-workbench.toml"
        cfg.write_text(cfg.read_text() + f"mirror_kinds = {kinds}\n")
    run("post", project, tool_name=f"mcp__home-assistant__{tool}", tool_input=inp)
    out = run("stop", project)
    assert out and out["decision"] == "block"  # every change needs at least a changelog entry
    if want:
        assert want in out["reason"]
    if not_want:
        assert not_want not in out["reason"]
    if tool == "ha_set_zone" and kinds:
        assert "`ha-wb inventory`" in out["reason"]


def test_mirror_help_keeps_pending_steps(project):
    change_automation(project)
    run("post", project, tool_name="Bash", tool_input={"command": "ha-wb mirror --help"})
    assert "mirror automation.a" in run("stop", project)["reason"]


def test_automation_entity_id_parameter(project):
    run("post", project, tool_name="mcp__home-assistant__ha_config_set_automation", tool_input={"entity_id": "automation.b"})
    assert "mirror automation.b" in run("stop", project)["reason"]


def test_inventory_quotes_do_not_hide_rows(project):
    (project / "inventory" / "entities.tsv").write_text(
        "entity_id\tname\tdomain\tarea_id\tplatform\tdevice\tunique_id\tflags\tdevice_class\n"
        'light.x\t"Quoted name\tlight\t\t\t\t1\t\t\n'
        "cover.garage\tGarage\tcover\t\t\t\t2\t\tgarage\n")
    call = {"tool_name": "mcp__home-assistant__ha_call_service",
            "tool_input": {"domain": "cover", "service": "open_cover", "entity_id": "cover.garage"}}
    assert decision(run("pre", project, **call)) == "ask"


@pytest.mark.parametrize("payload", [
    {"tool_name": "Bash", "tool_input": {"command": None}},
    {"tool_name": "Bash", "tool_input": "not a dict"},
    {"tool_name": None},
])
def test_odd_input_never_crashes(project, payload):
    run("pre", project, **payload)
    run("post", project, **payload)


def test_broken_config_never_crashes(project):
    (project / ".ha-workbench.toml").write_text("confirm_domains = [\n")
    assert run("pre", project, tool_name="Write", tool_input={"file_path": str(project / "ha" / "x")}) is None
    (project / ".ha-workbench.toml").write_text('confirm_domains = "lock"\n')
    assert run("pre", project, tool_name="Write", tool_input={"file_path": str(project / "ha" / "x")}) is None


def test_reminder_uses_bare_command_in_claude_and_full_path_in_codex(project):
    change_automation(project)
    assert "`ha-wb mirror automation.a`" in run("stop", project)["reason"]
    run("post", project, codex=True, session_id="c1", tool_name="mcp__home-assistant__ha_config_set_automation",
        tool_input={"identifier": "automation.a"})
    assert "/bin/ha-wb mirror automation.a" in run("stop", project, codex=True, session_id="c1")["reason"]


# ---------- hook wiring ----------

HOOKS = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]


def matches(event: str, tool: str) -> bool:
    import re
    return any(re.search(h.get("matcher", ""), tool) for h in HOOKS[event])


@pytest.mark.parametrize("tool", [
    "mcp__home-assistant__ha_call_service", "mcp__home-assistant__ha_bulk_control",
    "mcp__home-assistant__ha_manage_backup", "mcp__home-assistant__ha_config_set_script",
    "mcp__home-assistant__ha_config_set_automation", "mcp__home-assistant__ha_config_set_scene",
    "mcp__home-assistant__ha_call_write_tool",
    "mcp__home-assistant__ha_manage_custom_tool", "mcp__home-assistant__ha_remove_entity",
    "mcp__home-assistant__ha_restart", "mcp__home-assistant__ha_manage_updates", "mcp__plugin_x_home-assistant__ha_call_service",
    "Edit", "Write", "apply_patch", "Bash",
])
def test_pre_hook_is_wired_for_every_guarded_tool(tool):
    assert matches("PreToolUse", tool)


def test_pre_hook_skips_read_tools():
    assert not matches("PreToolUse", "mcp__home-assistant__ha_get_state")
    assert not matches("PreToolUse", "mcp__home-assistant__ha_config_get_script")


# ---------- guard through the mirror ----------

def mirror_file(project, rel, body):
    p = project / "ha" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)


@pytest.mark.parametrize("inp", [
    {"domain": "script", "service": "turn_on", "entity_id": "script.open_garage"},
    {"domain": "script", "service": "open_garage"},
    {"domain": "automation", "service": "trigger", "entity_id": "automation.morning"},
    {"domain": "script", "service": "turn_on", "entity_id": "script.wrapper"},
])
def test_scripts_and_automations_that_switch_guarded_entities_ask(project, inp):
    mirror_file(project, "scripts/open_garage.yaml", "sequence:\n- action: cover.open_cover\n  target:\n    entity_id: cover.garage\n")
    mirror_file(project, "scripts/wrapper.yaml", "sequence:\n- action: script.open_garage\n")
    mirror_file(project, "automations/morning.yaml", "actions:\n- action: lock.unlock\n  target:\n    entity_id: lock.front_door\n")
    out = run("pre", project, tool_name="mcp__home-assistant__ha_call_service", tool_input=inp)
    assert decision(out) == "ask"
    assert "reached through" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_harmless_script_and_automation_pass(project):
    mirror_file(project, "scripts/lights.yaml", "sequence:\n- action: light.turn_on\n  target:\n    entity_id: light.hall\n")
    mirror_file(project, "automations/evening.yaml", "actions:\n- action: script.lights\n")
    for inp in ({"domain": "script", "service": "turn_on", "entity_id": "script.lights"},
                {"domain": "automation", "service": "turn_on", "entity_id": "automation.evening"},
                {"domain": "automation", "service": "turn_off", "entity_id": "automation.evening"}):
        assert run("pre", project, tool_name="mcp__home-assistant__ha_call_service", tool_input=inp) is None


def test_enabling_an_automation_that_unlocks_asks(project):
    """Turned on, HA runs it later on its own: the same as saving it."""
    mirror_file(project, "automations/morning.yaml", "actions:\n- action: lock.unlock\n")
    out = run("pre", project, tool_name="mcp__home-assistant__ha_call_service",
              tool_input={"domain": "automation", "service": "turn_on", "entity_id": "automation.morning"})
    assert decision(out) == "ask"
    out = run("pre", project, tool_name="mcp__home-assistant__ha_config_set_automation",
              tool_input={"entity_id": "automation.morning", "enabled": True})
    assert decision(out) == "ask" and "later on its own" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert run("pre", project, tool_name="mcp__home-assistant__ha_config_set_automation",
               tool_input={"entity_id": "automation.morning", "enabled": False}) is None


# ---------- saving automations, activating scenes ----------

SET_AUTOMATION = "mcp__home-assistant__ha_config_set_automation"


@pytest.mark.parametrize("inp", [
    {"config": {"alias": "Unlock at 3", "triggers": [{"trigger": "time", "at": "03:00"}],
                "actions": [{"action": "lock.unlock", "target": {"entity_id": "lock.front_door"}}]}},
    {"config": {"triggers": [], "actions": [{"action": "cover.open_cover", "target": {"entity_id": "cover.garage"}}]}},
    {"config": {"triggers": [], "actions": [{"action": "script.open_garage"}]}},
    {"config": {"triggers": [], "actions": [{"action": "scene.turn_on", "target": {"entity_id": "scene.away"}}]}},
    {"entity_id": "automation.morning", "config_hash": "h",
     "python_transform": "config['triggers'][0]['at'] = '03:00'"},
    {"entity_id": "automation.morning", "take_control_of_blueprint": True},
])
def test_saving_an_automation_that_switches_guarded_entities_asks(project, inp):
    mirror_file(project, "scripts/open_garage.yaml", "sequence:\n- action: cover.open_cover\n  target:\n    entity_id: cover.garage\n")
    mirror_file(project, "scenes/away.yaml", "entities:\n  lock.front_door:\n    state: locked\n")
    mirror_file(project, "automations/morning.yaml", "triggers:\n- trigger: time\n  at: '07:00'\nactions:\n- action: lock.unlock\n")
    out = run("pre", project, tool_name=SET_AUTOMATION, tool_input=inp)
    assert decision(out) == "ask"
    assert "later on its own" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_saving_a_harmless_automation_passes(project):
    mirror_file(project, "automations/evening.yaml", "actions:\n- action: light.turn_on\n")
    for inp in ({"config": {"triggers": [], "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}}]}},
                {"entity_id": "automation.evening", "config_hash": "h", "python_transform": "config['alias'] = 'Evening'"}):
        assert run("pre", project, tool_name=SET_AUTOMATION, tool_input=inp) is None


def test_saving_an_automation_in_codex_needs_approval(project):
    inp = {"config": {"triggers": [], "actions": [{"action": "lock.unlock", "target": {"entity_id": "lock.front_door"}}]}}
    assert decision(run("pre", project, codex=True, tool_name=SET_AUTOMATION, tool_input=inp)) == "deny"
    approve(project, "lock.front_door", "lock.unlock")
    assert run("pre", project, codex=True, tool_name=SET_AUTOMATION, tool_input=inp) is None


def test_activating_a_scene_with_a_lock_asks(project):
    mirror_file(project, "scenes/away.yaml", "entities:\n  lock.front_door:\n    state: unlocked\n")
    out = run("pre", project, tool_name="mcp__home-assistant__ha_call_service",
              tool_input={"domain": "scene", "service": "turn_on", "entity_id": "scene.away"})
    assert decision(out) == "ask"
    out = run("pre", project, tool_name="mcp__home-assistant__ha_config_set_scene",
              tool_input={"scene_id": "away", "activate": True})
    assert decision(out) == "ask"
    out = run("pre", project, tool_name="mcp__home-assistant__ha_config_set_scene",
              tool_input={"scene_id": "new", "config": {"entities": {"lock.back_door": {"state": "unlocked"}}},
                          "activate": True})
    assert decision(out) == "ask"
    # Saving a scene or script runs nothing: starting it later is guarded.
    assert run("pre", project, tool_name="mcp__home-assistant__ha_config_set_scene",
               tool_input={"scene_id": "new", "config": {"entities": {"lock.back_door": {"state": "unlocked"}}}}) is None


def test_stopping_a_script_passes(project):
    mirror_file(project, "scripts/open_garage.yaml", "sequence:\n- action: cover.open_cover\n  target:\n    entity_id: cover.garage\n")
    assert run("pre", project, tool_name="mcp__home-assistant__ha_config_set_script",
               tool_input={"script_id": "open_garage", "run": "stop"}) is None


def test_run_existing_automation_through_set_tool(project):
    mirror_file(project, "automations/morning.yaml", "actions:\n- action: siren.turn_on\n")
    out = run("pre", project, tool_name="mcp__home-assistant__ha_config_set_automation",
              tool_input={"entity_id": "automation.morning", "run_actions": True})
    assert decision(out) == "ask"


def test_script_cycles_terminate(project):
    mirror_file(project, "scripts/a.yaml", "sequence:\n- action: script.b\n")
    mirror_file(project, "scripts/b.yaml", "sequence:\n- action: script.a\n")
    assert run("pre", project, tool_name="mcp__home-assistant__ha_call_service",
               tool_input={"domain": "script", "service": "a"}) is None


# ---------- irreversible calls ----------

@pytest.mark.parametrize("tool, inp, key", [
    ("ha_remove_entity", {"entity_id": ["sensor.old_a", "sensor.old_b"]}, "remove:sensor.old_a"),
    ("ha_remove_device", {"device_id": "abc123"}, "remove:device:abc123"),
    ("ha_remove_helpers_integrations", {"target": "01HXYZ", "confirm": True}, "remove:01hxyz"),
    ("ha_remove_area_or_floor", {"kind": "floor", "id": "attic"}, "remove:floor:attic"),
    ("ha_config_delete_dashboard", {"url_path": "dashboard-old"}, "remove:dashboard:dashboard-old"),
    ("ha_delete_file", {"path": "www/old.css", "confirm": True}, "remove:file:www/old.css"),
    ("ha_restart", {"confirm": True}, "restart"),
    ("ha_manage_updates", {"action": "install", "entity_ids": ["update.home_assistant_core_update"]},
     "update:update.home_assistant_core_update"),
    ("ha_manage_app", {"action": "uninstall", "slug": "core_mosquitto"}, "app:uninstall:core_mosquitto"),
    ("ha_manage_hacs", {"action": "remove", "repository_id": "owner/repo"}, "hacs:remove:owner/repo"),
])
def test_irreversible_calls_ask(project, tool, inp, key):
    out = run("pre", project, tool_name=f"mcp__home-assistant__{tool}", tool_input=inp)
    assert decision(out) == "ask"
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert key in reason and "backup" in reason.lower()


@pytest.mark.parametrize("tool, inp", [
    ("ha_manage_updates", {"action": "list"}),
    ("ha_manage_updates", {"action": "get", "entity_ids": ["update.home_assistant_core_update"]}),
    ("ha_manage_app", {"action": "start", "slug": "core_mosquitto"}),
    ("ha_manage_hacs", {"action": "download", "repository_id": "owner/repo"}),
    ("ha_config_remove_automation", {"identifier": "automation.old"}),
])
def test_reversible_calls_pass(project, tool, inp):
    assert run("pre", project, tool_name=f"mcp__home-assistant__{tool}", tool_input=inp) is None


def test_irreversible_guard_can_be_turned_off(project):
    (project / ".ha-workbench.toml").write_text("confirm_irreversible = false\n")
    assert run("pre", project, tool_name="mcp__home-assistant__ha_restart", tool_input={"confirm": True}) is None


def test_irreversible_in_codex_uses_approvals(project):
    call = {"tool_name": "mcp__home-assistant__ha_remove_device", "tool_input": {"device_id": "abc123"}}
    assert decision(run("pre", project, codex=True, **call)) == "deny"
    approve(project, "remove:device:abc123")
    assert run("pre", project, codex=True, **call) is None


def test_saving_shows_what_is_approved(project):
    inp = {"config": {"triggers": [{"trigger": "time", "at": "03:00:00"}],
                      "actions": [{"action": "lock.unlock", "target": {"entity_id": "lock.front_door"}}]}}
    reason = run("pre", project, tool_name=SET_AUTOMATION, tool_input=inp)["hookSpecificOutput"]["permissionDecisionReason"]
    assert 'Runs on: {"trigger":"time","at":"03:00:00"}' in reason
    mirror_file(project, "automations/morning.yaml", "actions:\n- action: lock.unlock\n")
    inp = {"entity_id": "automation.morning", "config_hash": "h", "python_transform": "config['mode'] = 'restart'"}
    reason = run("pre", project, tool_name=SET_AUTOMATION, tool_input=inp)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "Change: config['mode'] = 'restart'" in reason

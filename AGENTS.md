# Working on ha-agent-workbench

A plugin for Claude Code and Codex: skills, guard hooks and a CLI for running Home Assistant through ha-mcp.

| Path | Content |
|---|---|
| `.claude-plugin/` | Claude manifest and the marketplace (Codex reads the marketplace too) |
| `.codex-plugin/plugin.json` | Codex manifest: same skills and hooks, plus `interface` |
| `skills/` | Agent Skills (SKILL.md), shared by both tools |
| `hooks/hooks.json` | hook wiring, shared; all logic in `scripts/guard.py` |
| `bin/ha-wb` | CLI entry point, dispatches to `scripts/` |
| `scripts/` | Python, standard library only except `mirror.py`, `restore.py` and `mirror_query.py` (PyYAML) and `screenshot.py` (Playwright), run via uv |
| `templates/` | files `ha-wb init` copies into a user's project, config and permission snippets |
| `tests/` | pytest: `test_guard.py` hooks end to end, `test_tools.py` mirror/inventory/notes/doctor against `fake_mcp.py` |
| `tools/privacy_check.py` | blocks secrets and personal data, pre-commit and CI |
| `tools/demo/make_demo.py` | renders `assets/demo.gif` and `assets/session.png` from a real run against the fake server; rerun after output changes |

Rules:

- English everywhere. No data from a real home: no IPs, entity ids, names, Wi-Fi names. Use
  `homeassistant.local` and neutral examples (`light.kitchen_counter`). Run `python3 tools/privacy_check.py`.
- Hooks must work in both tools. Claude Code can answer `ask`; Codex cannot (it fails open), so Codex gets
  `deny` with instructions. Detect Codex by `turn_id` in the hook input. Codex reports file edits as
  `apply_patch` with the patch text in `tool_input.command`.
- Hooks act only where `.ha-workbench.toml` exists, and must never crash: on bad input they stay silent.
- Every ha-mcp tool name and parameter is used in `scripts/` only; keep it that way so an ha-mcp change
  touches one place.
- Change hook behaviour only with a test in `tests/test_guard.py`; mirror, inventory and notes only with a test in
  `tests/test_tools.py`. Run `uv run --with pytest --with pyyaml pytest -q tests`.
- Bump `version` in both manifests for a release and add a line to CHANGELOG.md.

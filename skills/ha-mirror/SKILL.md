---
name: ha-mirror
description: Pull Home Assistant automations, scripts, scenes, dashboards, helpers and YAML files into the workbench mirror folder, or check it for drift. Use when asked to mirror, sync, refresh or check the mirror, or after changes made in the HA UI.
argument-hint: "[check | automations | scripts | scenes | dashboards | helpers | energy | resources | yaml | zones | bubble | automation.<id> ...]"
---

Arguments: $ARGUMENTS

`ha-wb` is in this plugin's `bin/` folder (on PATH in Claude Code; else two folders up from this file).

- `check`: run `ha-wb mirror --check` and report the drift; nothing is written.
- Otherwise run `ha-wb mirror $ARGUMENTS` (no arguments: every kind in `mirror_kinds`).

Drift that the changelog does not explain was made outside the agent, usually in the HA UI. Summarise it
from `git diff` of the mirror folder in a few lines and log it: `ha-wb note log "Changed in the HA UI: ..."`.

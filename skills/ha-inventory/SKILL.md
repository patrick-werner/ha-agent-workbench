---
name: ha-inventory
description: Regenerate the local Home Assistant inventory (entities, devices, areas, integrations, apps, helpers) and summarise what changed. Use when entities seem missing from the inventory, after adding devices or integrations, or when asked to refresh the inventory.
---

`ha-wb` is in this plugin's `bin/` folder (on PATH in Claude Code; else two folders up from this file).

1. Run `ha-wb inventory`.
2. If the project is a git repo, `git diff --stat` and `git diff` of `entities.tsv` in the inventory
   folder show entities that are new, removed or renamed.
3. If entities were removed or renamed, run `ha-wb refs`: it lists what in the mirror still points to them.
4. Summarise in a few lines.
5. Point out oddities (entities without area, names that break the project's conventions) as suggestions
   for the backlog; don't add them yourself.

# Home Assistant workbench

This folder mirrors a Home Assistant instance that is controlled through the ha-mcp server.
Home Assistant is the source of truth; nothing here is ever written to HA directly.

| Path | Content | Maintained by |
|---|---|---|
| `inventory/` | entities (`entities.tsv`), devices, areas, integrations, helpers | `ha-wb inventory`, generated |
| `ha/` | automations, scripts, scenes, dashboards, helpers, energy preferences, dashboard resources, YAML files | `ha-wb mirror`, generated |
| `changelog.md` | every change made to HA, with the reason | `ha-wb note log` |
| `backlog.md` | open tasks | `ha-wb note todo/done` |
| `docs/gotchas/` | quirks of this instance | by hand, right when found |

Work through the `ha-workbench` skill: read locally first, use MCP only for live state, history,
logs and changes, then mirror, log and note what you learned.

Locks, alarms, valves, sirens, garage doors and gates are switched only on the user's explicit request.

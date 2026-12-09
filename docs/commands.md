# Commands

`ha-wb help` prints the same list in the terminal. Commands marked *mirror* answer from the local files and make
no MCP call.

| Command | Does |
|---|---|
| `ha-wb state sensor.a sensor.b [--attrs a,b]` | current states, one line each |
| `ha-wb stats sensor.a [sensor.b …] [--type change] [--start 7d] [--period day] [--hours 10-14]` | long-term statistics, one line per period, a column per entity; `--csv file` writes them to a file |
| `ha-wb stats sensor.a … --compare 2026-11-27 [--days 14]` | the periods before and after a date side by side: mean, min, max (change for counters) and the difference |
| `ha-wb history sensor.a [sensor.b …] [--start 24h] [--summary] [--max 200]` | state changes, one line each; `--summary`: changes and time per state; `--csv file` |
| `ha-wb why cover.a [--start 24h]` | state changes with their cause from the logbook: automation and trigger, user, other entity, or none (the device itself) |
| `ha-wb trace automation.a [--max 10] [--run ID]` | last runs of an automation or script, one line each: trigger, the condition it stopped at, the actions that ran, errors; `--run` shows one run step by step |
| `ha-wb health [--hours 6] [--battery 20] [--all]` | what is broken right now: devices offline, devices partly unavailable, low device batteries, automations off or broken |
| `ha-wb logs [--since 24h] [--errors]` | HA's errors and warnings grouped by integration, with counts and the last and first time |
| `ha-wb who cover.a ['light.*' …] [--conflicts]` | *mirror*: who triggers on, reads, sets, runs or shows it; entities set by more than one automation |
| `ha-wb refs` | *mirror*: references to entities that no longer exist (renamed, deleted) or are disabled |
| `ha-wb timeline` | *mirror*: time and sun triggers of all automations in order of the day |
| `ha-wb outline dashboard-home [--view V] [--part P]` | *mirror*: views, sections and cards one line each with their path; `--part` prints one part as YAML |
| `ha-wb changes [--since 7d]` | what changed in HA, one line per mirror commit with the objects touched |
| `ha-wb mirror [--check] [kind \| automation.<id>]` | pull into the mirror, or report drift |
| `ha-wb inventory` | regenerate the inventory |
| `ha-wb dashboard push dashboard-home home.yaml [--dry] [--force] [--screenshot]` | write a dashboard: stops if it was changed in the HA UI since the last mirror pull, shows the diff, writes, pulls the mirror; generator scripts use `publish_dashboard()` |
| `ha-wb restore automation.<id> [--list] [--at 2026-01-10 \| <commit>]` | earlier version from the mirror's git history, with the diff and the call that writes it back; also `script.`, `scene.` and dashboards by URL path |
| `ha-wb screenshot <url_path> [--view v] [--mobile] [--dark] [--element sel] [--sizes phone,tablet,desktop]` | PNG of a dashboard; `--sizes` puts several widths side by side |
| `ha-wb note log "Text"` / `todo "Section" "Text"` / `done "Start"` | changelog and backlog; with `auto_commit` the entry commits changelog, mirror and inventory |
| `ha-wb approve <keys>` | allow one guarded call (Codex) |
| `ha-wb init` | set up the current folder |
| `ha-wb doctor` | check Python, uv, the ha-mcp connection, the setup and the plugin |

Skills: `ha-workbench` (the working method, loaded automatically), `ha-setup`, `ha-mirror`, `ha-inventory`.
Settings: [templates/ha-workbench.toml](../templates/ha-workbench.toml). Recommended Claude Code permissions:
[templates/claude-permissions.json](../templates/claude-permissions.json).

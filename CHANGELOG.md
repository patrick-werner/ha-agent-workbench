# Changelog

## 0.7.1 (2027-01-01)

- `ha-wb inventory` works with ha-mcp 9.4: devices come with `id` instead of `device_id`, `name` is the default
  name next to `name_by_user`, and entity registry entries carry `hidden_by` instead of `hidden`. Older servers still work.
- Works with ha-mcp 10: `ha-wb inventory` no longer asks the search for `area`, which the new server rejects, and
  takes the area from the registry entry or the device. Storage helpers, now nested with their whole registry entry,
  are mirrored in the same form as before, so the update causes no drift.
- `Client.write()` drops only the best-practice parameter a tool does not know. Before, `ha_call_service` lost its
  `BestPracticeKey` too and failed in strict mode.
- `why`, `health`, `inventory` and the Bubble Card mirror work in strict best-practice mode, which now covers reads
  through `ha_call_service` as well. Project scripts get the same with `Client().ws("get_states")["result"]`.
- `ha-wb history` and `stats` with `--start 20m` mean minutes. ha-mcp reads `20m` as 20 months, so the command
  paged through the whole recorder.
- Demo GIF: opens with `ha-wb health` ("Is anything broken?"); no white line under shorter scenes.

## 0.7.0 (2026-12-09)

- `ha-wb restore <dashboard url_path> [--list] [--at ...]`: earlier versions of a dashboard from the mirror's git
  history. The diff is shown; the old config goes to a file (`~/.cache/ha-workbench/restore/`), written back with
  `ha-wb dashboard push` (lock, diff, mirror) instead of through the chat.
- `ha-wb stats <entity>... --compare <date> [--days N] [--hours 10-14]`: the periods before and after a date side
  by side, equally long (by default the time since the date in whole days, at most 30): mean, min and max of
  measurements, the sum of changes for counters, with the difference. Hour values up to 3 days, else day values.

## 0.6.0 (2026-12-09)

- `ha-wb health [--hours 6] [--battery 20]`: what is broken right now, from all states in one call. Devices whose
  every entity is down, devices partly unavailable (largest share first, the first 8, `--all` for every one),
  entities without a device, device batteries below the threshold (diagnostic battery entities, so a home
  battery's charge does not count), automations turned off or unavailable. "unknown" counts only where it is not
  normal (not for buttons, events, notify ...); times since the last HA start say so. Thresholds `health_hours`
  and `health_battery` in `.ha-workbench.toml`.
- `ha-wb dashboard push <url_path> <file> [--dry] [--force] [--screenshot]`: one safe way to write a dashboard.
  It stops if the dashboard was changed in the HA UI since the last mirror pull, shows the diff against the
  mirror (`--dry` writes nothing, `--check-templates` evaluates the templates), writes with the config hash and
  pulls that dashboard into the mirror. `--screenshot` puts before and after side by side. Generator scripts call
  `publish_dashboard()` from the client, which takes `--dry`, `--force`, `--screenshot` and `--json`. The guard
  asks for a changelog entry after a real push.
- `ha-wb screenshot --compose a.png b.png --labels before,after --out x.png` puts existing PNGs side by side.
- `resolve_url` is back in the client: 0.4.0 removed it and so broke project scripts that import it.

## 0.5.0 (2026-12-09)

- `ha-wb logs [--since 24h] [--errors]`: HA's errors and warnings (system log) grouped by integration, with
  counts and the last and first time, one line per distinct message plus the last line of its traceback.
  Entries logged by a platform or helper go to the integration their message names; custom integrations are marked.
- `ha-wb outline <dashboard> [--view V] [--part P]`: views, sections and cards one line each with their path,
  type, title and entities, from the mirror; `--part views.0.sections.1.cards.2` prints only that part as YAML.
  An agent reads a large dashboard's structure (about a sixth of its size) and then only the card it needs.
- `ha-wb trace <automation|script> [--max 10] [--run ID]`: the stored runs, one line each, with the trigger and
  the condition it stopped at, the actions that ran (choose branches resolved against the config), or the error.
  `--run` shows one run step by step. Replaces the large trace answers of `ha_get_automation_traces` in the chat.
- `ha-wb refs`: references to entities that no longer exist (renamed, deleted) or are disabled, from the mirror
  and inventory without MCP. Looks only where an entity id belongs (entity keys, targets, scene entities,
  energy statistics, blueprint inputs, `states('...')` and quoted ids in templates and card JavaScript), so prose
  and service names are not reported. Exit code 1 if an entity is missing.
- `ha-wb who` also reads YAML files with tags like `!include` and `!secret` (they were skipped).
- Mirror: new kinds `energy` (Energy dashboard preferences), `resources` (dashboard resources, with the content of
  inline ones) and `zones` (coordinates and radius, not who is in a zone). `energy` and `resources` are in the
  default `mirror_kinds`; `zones` is opt-in because the home zone holds the home's location. A kind whose ha-mcp
  tool is missing is skipped with a note. `ha-wb changes` names them.
- Guard: changing energy preferences, dashboard resources or zones asks for `ha-wb mirror energy`, `resources` or
  `zones` (only for mirrored kinds; zones also for the inventory). Before, resources asked for the dashboards and
  energy for nothing. `mode: get` and `dry_run` calls count as read-only.
- `ha-wb screenshot --help` lists every token source (variable, file, macOS keychain, 1Password) and the Chromium
  fallback without Chrome; the README keeps only the common setup.

## 0.4.0 (2026-12-09)

- `ha-wb` works with ha-mcp over stdio (`uvx ha-mcp`): it starts the server with the command, arguments and
  environment from Claude Code's or Codex's config, including a project `.mcp.json` with `${VAR}` expansion.
  `HA_MCP_COMMAND` overrides the config like `HA_MCP_URL`. `ha-wb doctor` shows the transport.
  README: when to use stdio and what it costs (slower per command, file and YAML tools may be missing).

## 0.3.1 (2026-12-09)

- `ha-wb why --start` takes `30m` like `history` and `stats` (only `30min` worked), and an unreadable time gives a hint instead of a traceback.
- Stop hook: mirroring, logging and committing in one command no longer asks for a changelog entry again.
- README: animated demo and still image rendered from a real run of the commands and hooks against a demo home
  (`tools/demo/make_demo.py`), about dashboards, automations and troubleshooting instead of locks.
- Test server returns content-based config hashes.

## 0.3.0 (2026-12-09)

- `ha-wb why <entity>`: state changes with their cause from HA's logbook (automation and trigger, user, other
  entity, or none: the device itself).
- `ha-wb who <entity|pattern> [--conflicts]`: who triggers on, reads, sets, runs or shows an entity, and entities
  set by more than one automation; read from the mirror, no MCP call.
- `ha-wb timeline`: time and sun triggers of all automations in order of the day, from the mirror.
- `ha-wb screenshot --sizes phone,tablet,desktop`: several widths side by side in one PNG.
- `--csv <file>` for `ha-wb stats` and `ha-wb history`.
- `ha-wb changes [--since 7d]`: what changed in HA, one line per mirror commit with the objects it touched,
  plus pulls not committed yet.
- `auto_commit = true`: `ha-wb note log` commits changelog, mirror and inventory (nothing else), the entry
  as message, so undo always has a history and `ha-wb changes` reads as a list of reasons.
- Guard for calls that are hard to undo: removing entities, devices, helpers and integrations, areas, floors,
  dashboards and files, installing updates, uninstalling apps, removing HACS repositories and restarting HA
  ask first and say when the last automatic backup ran (`confirm_irreversible`, on by default).
- The approval prompt for saving an automation shows its triggers or the change it makes.
- README leads with what the workbench is for: dashboards, automations and troubleshooting.
- Undo through the mirror: `ha-wb restore automation.<id>` (also scripts and scenes) finds an earlier version
  in the mirror's git history (`--list`, `--at <time|commit>`), shows the diff and prints the ha-mcp call that
  writes it back, including deleted objects. The plugin still never writes to HA itself.
- Guard: saving or enabling an automation that switches a guarded entity asks first, directly or through
  scripts and scenes it calls (via the mirror), also for `python_transform` and taking control of a blueprint.
  Activating a scene is guarded like starting a script; `ha_config_set_scene` is now covered. Stopping a
  script no longer asks.
- `ha-wb history`: state changes, one line each, for one or several entities; `--summary` gives the number
  of changes and the time per state. About 4 to 20 times fewer tokens than `ha_get_history`.
- `ha-wb stats` takes several entities and prints one table, a column each; `--hours 10-14` keeps only those
  hours of the day.
- Session start hook: reports objects that differ between HA and the mirror, e.g. edits in the HA UI since
  the last pull, so the agent (and the guard, which reads the mirror) does not work from a stale copy.
  Silent when in sync or when HA is unreachable; turn off with `session_check = false`.

## 0.2.1 (2026-12-09)

- README: how to connect ha-mcp (server name `home-assistant`, HTTP, keep the URL out of the project) and
  how to set up the token for dashboard screenshots.
- `ha-wb doctor` checks the ha-mcp connection even before `ha-wb init`, and warns when the folder is not a
  git repository.
- `ha-wb init` suggests `git init` outside a repository.
- Fixed: the first changelog entry was not separated from the intro by a blank line.
- `ha-wb dev-sync`: refresh Codex's copy of the plugin after editing a local checkout.

## 0.2.0 (2026-12-09)

- Renamed from ha-workbench to **ha-agent-workbench**; install as `ha-agent-workbench@ha-agent-workbench`.
  The command `ha-wb`, the project file `.ha-workbench.toml` and the skill names stay the same.
- Guard through the mirror: starting a script or triggering an automation asks for approval when the
  mirrored object, or a script it calls, switches a guarded entity.
- `ha-wb doctor`: checks Python, uv, git, config, the ha-mcp connection and tools, inventory and mirror,
  whether the plugin is enabled, and the screenshot token. Prints no secrets.
- Settings `done_marker` (word in ticked backlog items) and `no_area_name` (inventory id for entities
  without an area).
- Tests for mirror, inventory, notes and doctor against a fake ha-mcp server; CI on Linux and macOS with
  Python 3.11 to 3.13.
- SECURITY.md with private vulnerability reporting, CONTRIBUTING.md, issue templates.

## 0.1.0 (2026-12-09)

- First version, extracted from a private Home Assistant workbench: inventory, read-only mirror,
  change journal, guard hooks, `ha-wb` CLI, dashboard screenshots, skills for Claude Code and Codex.
- Guard hooks: approval also for valves, sirens and covers with device class garage, gate or door;
  Codex gets deny plus single-use `ha-wb approve`; `apply_patch` edits are checked.
- Fixed: a mirror pull right after the changelog entry asked for the entry again.
- Fixed: `>` inside heredocs or quoted text was taken for a redirection into a generated folder.
- Hardened after review: hooks never crash (old Python, broken config, odd input, no git); guard also covers
  upper case ids, scripts and automations run on save, the tool-search proxy, custom tools, `all`/area/device
  targets of covers; `cd`, comments, `mv` sources and more heredoc forms in shell commands; approvals live in
  the project and count in Codex only; reminders once per set of open items; read-only `ha_manage_*`
  actions and `_meta.md` timestamps no longer ask for a changelog entry; mirror never deletes on transient
  errors or empty answers; `ha-wb` works through a symlink; config values are type-checked; privacy check
  covers more patterns, file names, commit messages and the author address.
- README with example session, measured token savings, quick start and FAQ; icon and social preview.
- Fixed: the PreToolUse matcher did not call the guard for scripts/automations run on save, the tool-search proxy and custom tools; a test now checks the wiring.

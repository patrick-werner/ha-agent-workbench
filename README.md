<p align="center">
  <img src="assets/icon.png" alt="ha-agent-workbench icon" width="112">
</p>

<h1 align="center">ha-agent-workbench</h1>

<p align="center">
  <b>Build dashboards, write automations and track down faults in Home Assistant with Claude Code or Codex –<br>
  with a memory, a change history, undo and seatbelts.</b><br>
  A plugin for both agents, built on <a href="https://github.com/homeassistant-ai/ha-mcp">ha-mcp</a>.
</p>

<p align="center">
  <a href="https://github.com/patrick-werner/ha-agent-workbench/actions/workflows/ci.yml"><img src="https://github.com/patrick-werner/ha-agent-workbench/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/Claude%20Code-plugin-D97757" alt="Claude Code plugin">
  <img src="https://img.shields.io/badge/Codex-plugin-10A37F" alt="Codex plugin">
  <img src="https://img.shields.io/badge/Home%20Assistant-ha--mcp-41BDF5" alt="Home Assistant via ha-mcp">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
</p>

<p align="center">
  <img src="assets/demo.gif" alt="Example session with demo data: the user asks in plain words and the agent answers with ha-wb. At session start a hook reports an automation edited in the HA UI. Asked what changed this week, it runs ha-wb changes; asked why the blinds closed again at 14:07, ha-wb why names the sun protection automation; ha-wb who shows two automations setting the same blinds; ha-wb stats compares two solar strings at noon in one table; asked to undo yesterday's change, ha-wb restore shows the diff; asked to remove two old sensors, the guard asks first and names the last backup" width="900"><br>
  <sub>Real output of the plugin's commands and hooks against a demo home (<a href="tools/demo/make_demo.py">tools/demo</a>).</sub>
</p>

## Why

An agent with [ha-mcp](https://github.com/homeassistant-ai/ha-mcp) is good at the slow parts of Home
Assistant: building a dashboard, writing an automation, finding out why something misbehaved. What it lacks is
a memory, a history and limits. After a few sessions you wonder which automation it changed, why, and what
was touched in the UI meanwhile. ha-agent-workbench turns a folder into the agent's workbench.

### What it is good for

**📊 Dashboards.** The agent builds and reworks dashboards through ha-mcp, or through generator scripts you
keep in the folder. `ha-wb dashboard push` writes them safely: it shows the diff first and will not overwrite
a change you made in the HA UI meanwhile. Then the agent takes a screenshot (phone, tablet and desktop side by side in one image, dark mode,
a single card or pop-up) and looks at its own work before it calls it done. Every version lands in the mirror, so you see what changed between two
redesigns.

**⚙️ Automations.** It writes and changes automations, scripts, scenes and helpers, pulls the result into the
mirror and logs why. Edits made in the HA UI show up at the next session start. Before it touches an entity
it sees, from the mirror alone, which automations trigger on it, read it or set it, and when two of them fight
over the same cover; `ha-wb timeline` lists what runs when during the day, and `ha-wb refs` what still points
to a renamed or deleted entity. A change that turns out
wrong is undone from the mirror's history: *"Yesterday's change to the porch light was a mistake, undo it."*

**🔍 Troubleshooting.** *"Why did the blind close at 14:00?"*, *"Why did the inverter go off-grid at 10:03?"*,
*"Compare both solar strings at noon for the last two weeks"*, *"What changed in HA since Friday?"* The agent
finds entities in the inventory, reads each change with its cause (which automation, user or device), history
and statistics as compact tables or CSV files, and checks which automations in the mirror are involved, without
pouring thousands of tokens of JSON into the chat.

### What is in the box

| | |
|---|---|
| 🗂️ **Inventory** | Every entity, device, area and helper in plain files. The agent finds `light.kitchen_counter` with `grep`, not with a search call. |
| 🪞 **Mirror** | Automations, scripts, scenes, dashboards, helpers and YAML files pulled into git, read-only. You see every change, including the ones made in the HA UI: each session starts with a note of what changed there since the last pull. |
| 📓 **Change journal** | A changelog that says why each change was made, plus a backlog. With `auto_commit` every entry commits the mirror, so `ha-wb changes` reads as a list of reasons. |
| ↩️ **Undo** | `ha-wb restore automation.x` finds the previous version (or the one from last Tuesday) in the mirror's git history and hands the agent the call that writes it back. Deleted automations, scripts and scenes too; dashboards go back through `ha-wb dashboard push` with the diff first. |
| ⚡ **Compact CLI** | `ha-wb` returns states, state changes and statistics as one line each (several entities as one table), lists what changed since a date, and takes dashboard screenshots. |
| 🛡️ **Seatbelts** | The agent edits your configuration, so the risky moves need your OK: saving an automation that would unlock a door or open the garage later on its own, removing entities, devices or integrations, Core and OS updates, restarts, switching locks, alarms, valves, sirens and gates. Generated files stay read-only; the agent is reminded to mirror and log. |

Home Assistant stays the single source of truth: nothing in the folder is ever written back to HA.

```mermaid
flowchart TB
    A["Claude Code / Codex"]
    G{{"guard hooks: ask · deny · remind"}}
    M["ha-mcp"]
    HA[("Home Assistant")]
    W["workbench folder: inventory/ · ha/ · changelog.md"]
    G -.-> A
    A -- "changes, live data" --> M --> HA
    A -- "grep, read" --> W
    HA -. "ha-wb mirror / inventory (read-only)" .-> W
```

## Quick start

1. Connect [ha-mcp](https://github.com/homeassistant-ai/ha-mcp) to Claude Code or Codex, over HTTP or stdio,
   under the name `home-assistant` (see [Connect ha-mcp](#connect-ha-mcp)).
2. Install the plugin:

   ```text
   # Claude Code
   /plugin marketplace add patrick-werner/ha-agent-workbench
   /plugin install ha-agent-workbench@ha-agent-workbench

   # Codex
   codex plugin marketplace add patrick-werner/ha-agent-workbench
   codex plugin add ha-agent-workbench@ha-agent-workbench
   ```

3. In an empty folder (or your existing HA notes repo) run the setup skill: `/ha-agent-workbench:ha-setup` in
   Claude Code, `$ha-setup` in Codex. It checks the prerequisites, creates the config, changelog and
   AGENTS.md, and pulls the inventory and the mirror. `ha-wb doctor` tells you what is missing.

Codex users: open `/hooks` once and trust the plugin's hooks; see [Codex notes](#codex-notes).

### Connect ha-mcp

1. Install ha-mcp in Home Assistant, as integration or app (add-on); its
   [README](https://github.com/homeassistant-ai/ha-mcp) has the options. It shows you the server URL, for
   example `http://homeassistant.local:9584/private_<secret>`.
2. Register it under the name `home-assistant`. The URL contains a secret, so keep it in your user config, never
   in a project `.mcp.json` that may end up in git:

   ```text
   # Claude Code (stored in ~/.claude.json)
   claude mcp add --transport http --scope user home-assistant "http://homeassistant.local:9584/private_<secret>"

   # Codex (stored in ~/.codex/config.toml)
   codex mcp add home-assistant --url "http://homeassistant.local:9584/private_<secret>"
   ```

3. Restart the agent and check that the `ha_*` tools show up (`/mcp` in Claude Code). After the plugin is
   installed, `ha-wb doctor` tests the connection.

`ha-wb` reads the same URL from those files, so it never lands in your folder. Under another server name, set
`server_name` in `.ha-workbench.toml`, or export `HA_MCP_URL`.

HTTP is recommended. A stdio setup, where the agent starts ha-mcp itself, works too, for an installation without
apps (add-ons) or if you prefer not to run ha-mcp in Home Assistant. `ha-wb` then starts it the same way, with
the command, arguments and environment from the agent's config (also a project `.mcp.json`, with `${VAR}`
expanded):

```text
claude mcp add --scope user home-assistant -e HOMEASSISTANT_URL=http://homeassistant.local:8123 \
  -e HOMEASSISTANT_TOKEN=<token> -- uvx ha-mcp
codex mcp add home-assistant --env HOMEASSISTANT_URL=http://homeassistant.local:8123 \
  --env HOMEASSISTANT_TOKEN=<token> -- uvx ha-mcp
```

What stdio costs:

- Each `ha-wb` command and each hook that asks HA starts its own ha-mcp: about 2-3 seconds more per command
  (a state query takes under 0.2 seconds over HTTP).
- Depending on the ha-mcp version, the file and YAML tools (`ha_read_file`, `ha_config_set_yaml`, ...) are
  missing over stdio. Then YAML files are not mirrored and cannot be changed; `ha-wb doctor` warns about it.
- The token sits in plain text in the agent's config, like the secret URL does for HTTP.

`HA_MCP_COMMAND="uvx ha-mcp"` overrides the config like `HA_MCP_URL` does.

### Dashboard screenshots (optional)

`ha-wb screenshot` opens a dashboard in headless Chrome and signs in with a long-lived access token (Home
Assistant: your profile, tab *Security*). Keep the token outside the folder: `export HA_TOKEN=...`, or on macOS
`security add-generic-password -s ha-workbench-token -a "$USER" -w`. Set `ha_url` in `.ha-workbench.toml` if
Home Assistant is not at `http://homeassistant.local:8123`. `ha-wb screenshot --help` lists the other token
sources (a file, 1Password) and the browser without Chrome; `ha-wb doctor` shows whether the token is found.

## What you can ask

- *"Build a dashboard for the heat pump: flow temperatures, power and COP of the last week, and check it on a
  phone."* – writes it through ha-mcp or your generator script, takes screenshots, fixes what looks off.
- *"Close the blinds when the sun is on the big window, but not in winter."* – writes the automation, pulls it
  into the mirror, logs the reason.
- *"Why did the blind close at two in the afternoon?"* – `ha-wb why cover.x`: every change with its cause, the
  automation and its trigger, a user, or the remote; then `ha-wb who cover.x` for every automation that sets it.
- *"Is anything broken?"* – `ha-wb health`: devices offline, low batteries, automations that are off, in a few
  lines; then `ha-wb logs` for the errors behind them.
- *"Why didn't the awning retract when it started to rain?"* – `ha-wb trace automation.x`: one line per run, with
  the condition it stopped at or the actions that ran.
- *"Why did the heat pump run all night?"* – finds the entities in the inventory, reads their history as one line
  per change, checks which automations in the mirror touch them.
- *"Compare the two solar strings between 10 and 14 o'clock for the last two weeks."* – one table from
  `ha-wb stats`, not fourteen JSON answers.
- *"What changed in Home Assistant since Friday, and why?"* – `ha-wb changes`, including edits made in the UI.
- *"That blinds change was a mistake, undo it."* – finds the previous version, shows the diff, writes it back
  and logs why.
- *"Remove the old Zigbee sensors."* – asks you first and says when the last backup ran.

## Fewer tokens

Measured on a real instance with 1,676 entities, one sample each (tokens ≈ bytes / 4):

| Task | ha-agent-workbench | Direct MCP call | Saving |
|---|---|---|---|
| Find an entity | `grep` the inventory: ~120 | `ha_search`: ~370–490 | 3–4× |
| Read 3 states | `ha-wb state`: ~20 | `ha_get_state`: ~4,000 (default), ~130 (`fields=["state"]`) | 6–200× |
| 7 days of statistics | `ha-wb stats`: ~36 | `ha_get_history`: ~400 | 11× |
| 24 h of state changes (25 changes) | `ha-wb history`: ~310, with `--summary`: ~60 | `ha_get_history`: ~1,190 | 4–20× |
| Read an automation | mirror file: ~370 | `ha_config_get_automation`: ~730 | 2× |

Pulling the whole inventory or mirror costs nothing in the chat: `ha-wb` does it outside the context.

## What you get in the folder

```text
my-home/
├── .ha-workbench.toml      settings (all optional)
├── AGENTS.md               instructions for the agent (Claude Code: @AGENTS.md in CLAUDE.md)
├── changelog.md            every change to HA, with the reason
├── backlog.md              open tasks
├── docs/gotchas/           quirks of your instance, written down when found
├── inventory/              entities.tsv, devices, areas, integrations, helpers   (generated)
└── ha/                     automations, scripts, scenes, dashboards, helpers, energy, resources, yaml (generated)
```

Keep this repository **private**: it describes your home.

## Safety

| ha-agent-workbench never… | ha-agent-workbench enforces… |
|---|---|
| writes to Home Assistant itself (only the agent does, through ha-mcp) | approval before locks, alarm panels, valves, sirens, garage doors and gates are switched, now or later by a saved automation |
| stores the MCP URL or any token in your folder | approval before a backup is restored or deleted |
| commits anything but changelog, mirror and inventory (and only with `auto_commit`) | approval before removing entities, devices, integrations, areas, dashboards or files, before Core, OS and app updates, app or HACS removal and restarts, with the age of the last backup |
| sends data anywhere but your own ha-mcp server | read-only `inventory/` and `ha/` (Edit, Write, `apply_patch`, shell writes) |
| breaks a tool call because of its own error | a reminder to mirror and log after changes |
| pulls the mirror on its own | at session start, a note of what changed in HA since the last pull |

<details>
<summary>What exactly is guarded, and the limits</summary>

Guarded are service calls in the domains `lock`, `alarm_control_panel`, `valve`, `siren`; covers with device
class `garage`, `gate` or `door` (from the inventory), also when a cover call targets `all`, an area, device,
floor or label; your own glob patterns; scripts, automations and scenes that are run right away (`run`,
`run_sequence`, `run_actions`, `activate`); calls through ha-mcp's tool-search proxy; ha-mcp custom tools
(code mode).

**Automations that act later:** saving an automation (full config, `python_transform`, taking control of a
blueprint) or switching one on asks when it would switch a guarded entity, because HA then runs it on its own,
at 3 a.m. if the trigger says so. Saving a script or scene does not ask: they only run when started, and
starting them is guarded.

**Hard to undo:** removing entities, devices, helpers and integrations, areas and floors, dashboards and
files; installing updates; uninstalling apps; removing HACS repositories; restarting HA. The prompt says when
the last automatic backup ran. Removing an automation, script or scene does not ask: `ha-wb restore` brings it
back. Turn it off with `confirm_irreversible = false`.

When the agent saves an automation, the prompt shows what you approve: its triggers, or the change it makes.

**Through the mirror:** when the agent starts a script or scene, triggers or saves an automation, the guard
reads the objects involved in the local mirror, follows the scripts and scenes they call, and asks if any of
them switches a guarded entity. No other tool can do this, because no other tool has the mirror.

Limits: automations that already exist keep running as they are; the guard reads the mirror as it is, so
pull it after changes (each session start reports when HA and the mirror differ); a script that only
*checks* a lock's state still counts as touching the lock.
</details>

## Commands

| Command | Does |
|---|---|
| `ha-wb state sensor.a sensor.b [--attrs a,b]` | current states, one line each |
| `ha-wb stats sensor.a [sensor.b …] [--type change] [--start 7d] [--period day] [--hours 10-14]` | long-term statistics, one line per period, a column per entity; `--csv file` writes them to a file; `--compare 2026-11-27 [--days 14]` puts the periods before and after a date side by side (mean, min, max; change for counters) |
| `ha-wb history sensor.a [sensor.b …] [--start 24h] [--summary] [--max 200]` | state changes, one line each; `--summary`: changes and time per state; `--csv file` |
| `ha-wb mirror [--check] [kind \| automation.<id>]` | pull into the mirror, or report drift |
| `ha-wb inventory` | regenerate the inventory |
| `ha-wb trace automation.a [--max 10] [--run ID]` | last runs of an automation or script, one line each: trigger, the condition it stopped at, the actions that ran, errors; `--run` shows one run step by step |
| `ha-wb health [--hours 6] [--battery 20] [--all]` | what is broken right now: devices offline, devices partly unavailable, low device batteries, automations off or broken; grouped by device from the inventory |
| `ha-wb logs [--since 24h] [--errors]` | HA's errors and warnings grouped by integration, with counts and the last and first time, one line per distinct message |
| `ha-wb why cover.a [--start 24h]` | state changes with their cause from the logbook: automation and trigger, user, other entity, or none (the device itself) |
| `ha-wb who cover.a ['light.*' …] [--conflicts]` | who triggers on, reads, sets, runs or shows it; entities set by more than one automation. From the mirror, no MCP call |
| `ha-wb timeline` | time and sun triggers of all automations in order of the day. From the mirror |
| `ha-wb outline dashboard-home [--view V] [--part P]` | views, sections and cards one line each with path, type, title and entities; `--part` prints one part as YAML. From the mirror |
| `ha-wb refs` | references to entities that no longer exist (renamed, deleted) or are disabled, in automations, scripts, scenes, dashboards, helpers, energy preferences and YAML files. From the mirror and inventory |
| `ha-wb changes [--since 7d]` | what changed in HA, one line per commit of the mirror with the objects touched |
| `ha-wb dashboard push dashboard-home home.yaml [--dry] [--force] [--screenshot]` | write a dashboard: stops if it was changed in the HA UI since the last mirror pull, shows the diff against the mirror, writes, pulls the mirror; `--screenshot` before and after side by side. Generator scripts use `publish_dashboard()` |
| `ha-wb restore automation.<id> [--list] [--at 2026-01-10 \| <commit>]` | earlier version from the mirror's git history, with diff and the call that writes it back; also `script.` and `scene.`, and a dashboard by its URL path (`ha-wb restore dashboard-home`): its old config goes to a file for `ha-wb dashboard push` |
| `ha-wb note log "Text"` / `todo "Section" "Text"` / `done "Start"` | changelog and backlog; with `auto_commit` the entry commits changelog, mirror and inventory |
| `ha-wb screenshot <url_path> [--view v] [--mobile] [--dark] [--element sel] [--sizes phone,tablet,desktop]` | PNG of a dashboard; `--sizes` puts several widths side by side in one image |
| `ha-wb approve <keys>` | allow one guarded call (Codex) |
| `ha-wb init` | set up the current folder |
| `ha-wb doctor` | check Python, uv, the ha-mcp connection, the setup and the plugin |

Skills: `ha-workbench` (the working method, loaded automatically), `ha-setup`, `ha-mirror`, `ha-inventory`.
Settings: [templates/ha-workbench.toml](templates/ha-workbench.toml). Recommended Claude Code permissions:
[templates/claude-permissions.json](templates/claude-permissions.json).

## Requirements

- [ha-mcp](https://github.com/homeassistant-ai/ha-mcp) connected over HTTP or stdio (`ha-wb` uses the same
  URL, or starts the same command). The official HA MCP server is not supported.
- Python 3.11+ as `python3` (macOS ships 3.9; with it the hooks switch themselves off).
- [uv](https://docs.astral.sh/uv/) for `ha-wb mirror`, `ha-wb restore`, `ha-wb dashboard` and `ha-wb screenshot`; for screenshots Google Chrome
  or Playwright's Chromium.
- macOS or Linux. The keychain lookup for the screenshot token is macOS only; elsewhere set `HA_TOKEN`.

## Codex notes

- Codex runs plugin hooks only after you trust them in `/hooks`, and again after each plugin update.
- A Codex hook cannot show an approval prompt, so for guarded calls the hook denies and the agent asks you.
  After your yes it runs `ha-wb approve <keys>` (single use, 10 minutes) and retries. Because the agent
  could approve itself, also let Codex prompt on its own: add
  [templates/codex-config.toml](templates/codex-config.toml) to `~/.codex/config.toml`.
- `ha-wb` is not on Codex's PATH; the skills tell the agent where it is.

## Compared with other projects

| Project | Focus | Difference |
|---|---|---|
| [calexandre/homeassistant-assistant](https://github.com/calexandre/homeassistant-assistant) | skills and an SSH safety hook on top of ha-mcp | YAML snapshots over SSH; no mirror of UI-managed objects, no journal |
| [mleibetseder/home-assistant-agent-plugin](https://github.com/mleibetseder/home-assistant-agent-plugin) | agent and skills for Claude Code, opencode and Codex | safety rules as instructions, not enforced by hooks |
| [komal-SkyNET/claude-skill-homeassistant](https://github.com/komal-SkyNET/claude-skill-homeassistant) | git repo of `/config`, deploy via scp | git is the source and pushes YAML to HA; the reverse of this plugin |
| [thiagoholder/home-assistant-skills](https://github.com/thiagoholder/home-assistant-skills) | knowledge skills wired to ha-mcp | no local state |

Choose ha-agent-workbench if you manage HA mostly through the UI and an agent and want history and guard rails.
Choose a git-first setup if YAML files are your source of truth: here HA stays the source, and an undo is a
new change made through ha-mcp (`ha-wb restore`), guarded and logged like any other.

## FAQ

**Does it change my Home Assistant?** Only through the agent and ha-mcp, like before. The plugin itself
only reads.

**Do I need git?** No, but the mirror is far more useful with it: history and diffs are the point.

**Why ha-mcp and not the official MCP server?** The CLI and hooks use ha-mcp's tool names and its config,
dashboard and file tools, which the official server does not offer.

**Is it stable?** Early (0.x), extracted from a setup that runs one home every day. The hooks are covered
by tests; issues and pull requests are welcome.

## Development

```sh
uv run --with pytest pytest -q tests
claude plugin validate .
claude --plugin-dir .          # try it in a session
```

To use your checkout in daily work, install it from the local folder:
`/plugin marketplace add ~/path/to/ha-agent-workbench` in Claude Code (edits apply in new sessions or after
`/reload-plugins`), `codex plugin marketplace add ~/path/to/ha-agent-workbench` in Codex. Codex works on a
copy; refresh it after edits with `ha-wb dev-sync`.

See [AGENTS.md](AGENTS.md) for conventions. MIT licensed.

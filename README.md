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
  <img src="assets/demo.gif" alt="Example session with demo data: the user asks in plain words and the agent answers with ha-wb. At session start a hook reports an automation edited in the HA UI. Asked whether anything is broken, ha-wb health lists an offline garden valve, a solar string that is down, a low battery and an automation turned off. Asked what changed this week, it runs ha-wb changes; asked why the blinds closed again at 14:07, ha-wb why names the sun protection automation; ha-wb who shows two automations setting the same blinds; ha-wb stats compares two solar strings at noon in one table; asked to undo yesterday's change, ha-wb restore shows the diff; asked to remove two old sensors, the guard asks first and names the last backup" width="900"><br>
  <sub>Real output of the plugin's commands and hooks against a demo home (<a href="tools/demo/make_demo.py">tools/demo</a>).</sub>
</p>

## Why

An agent with [ha-mcp](https://github.com/homeassistant-ai/ha-mcp) is good at the slow parts of Home Assistant:
building a dashboard, writing an automation, finding out why something misbehaved. What it lacks is a memory, a
history and limits. ha-agent-workbench turns a folder into the agent's workbench.

## What you can ask

**📊 Dashboards**
- *"Build a dashboard for the heat pump and check it on a phone."* → built, screenshotted at phone width, fixed
- *"Change the energy view, but show me first."* → the diff first; a change made in the HA UI is not overwritten unseen
- *"Undo yesterday's dashboard change."* → the previous version from the history, diff first

**⚙️ Automations**
- *"Close the blinds when the sun is on the big window, but not in winter."* → written, mirrored, logged with the reason
- *"Does anything else move those blinds?"* → every automation that sets them, two that fight flagged
- *"I renamed some sensors. What broke?"* → every automation and card still pointing to the old names

**🔍 Troubleshooting**
- *"Is anything broken?"* → offline devices, low batteries, stopped automations in a few lines
- *"Why did the blind close at 14:00?"* → each change with the automation, user or device behind it
- *"Why didn't the awning retract when it rained?"* → each run, and the condition it stopped at
- *"Did the new insulation help?"* → before and after a date, side by side
- *"What changed in HA since Friday, and why?"* → one line per change, including edits made in the UI

## What is in the box

| | |
|---|---|
| 🗂️ **Inventory** | Every entity, device, area and helper in plain files, found with `grep` instead of a search call. |
| 🪞 **Mirror** | Automations, scripts, scenes, dashboards and more in git, read-only, including what was changed in the UI. |
| 📓 **Change journal** | A changelog with the reason for each change, plus a backlog. |
| ↩️ **Undo** | Earlier versions of automations, scripts, scenes and dashboards, with the diff and the way back. |
| ⚡ **Compact CLI** | `ha-wb` answers in lines and tables where MCP answers in pages of JSON. |
| 🛡️ **Seatbelts** | Hooks that ask before locks, doors, removals, updates and restarts. |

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

1. Connect [ha-mcp](https://github.com/homeassistant-ai/ha-mcp) to Claude Code or Codex under the name
   `home-assistant` (see [Connect ha-mcp](#connect-ha-mcp)).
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
   Claude Code, `$ha-setup` in Codex. It creates the config, changelog and AGENTS.md and pulls the inventory and
   the mirror. `ha-wb doctor` tells you what is missing.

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

3. Restart the agent and check that the `ha_*` tools show up (`/mcp` in Claude Code).

`ha-wb` reads the same URL from those files, so it never lands in your folder. Under another server name, set
`server_name` in `.ha-workbench.toml`, or export `HA_MCP_URL`.

<details>
<summary>ha-mcp over stdio (<code>uvx ha-mcp</code>) instead of HTTP</summary>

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
</details>

<details>
<summary>Dashboard screenshots (optional)</summary>

`ha-wb screenshot` opens a dashboard in headless Chrome and signs in with a long-lived access token (Home
Assistant: your profile, tab *Security*). Keep the token outside the folder: `export HA_TOKEN=...`, or on macOS
`security add-generic-password -s ha-workbench-token -a "$USER" -w`. Set `ha_url` in `.ha-workbench.toml` if
Home Assistant is not at `http://homeassistant.local:8123`. `ha-wb screenshot --help` lists the other token
sources (a file, 1Password) and the browser without Chrome; `ha-wb doctor` shows whether the token is found.
</details>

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

Details and limits: [docs/safety.md](docs/safety.md).

## Commands

The ones you will see most:

| Command | Does |
|---|---|
| `ha-wb health` | what is broken right now |
| `ha-wb why cover.a` | each state change with its cause |
| `ha-wb trace automation.a` | the last runs, one line each |
| `ha-wb stats sensor.a sensor.b [--compare 2026-11-27]` | long-term statistics as one table, or before and after a date |
| `ha-wb who cover.a` / `ha-wb refs` | who uses an entity / what points to entities that are gone |
| `ha-wb changes` | what changed in HA, with the reasons |
| `ha-wb dashboard push dashboard-home home.yaml --dry` | the diff before a dashboard is written |
| `ha-wb restore automation.a` | an earlier version, and how to write it back |

All commands: [docs/commands.md](docs/commands.md), or `ha-wb help`.

## Requirements

- [ha-mcp](https://github.com/homeassistant-ai/ha-mcp) connected over HTTP or stdio. The official HA MCP server is
  not supported.
- Python 3.11+ as `python3` (macOS ships 3.9; with it the hooks switch themselves off).
- [uv](https://docs.astral.sh/uv/) for `ha-wb mirror`, `restore`, `dashboard` and `screenshot`; for screenshots
  Google Chrome or Playwright's Chromium.
- macOS or Linux.

## Codex notes

- Codex runs plugin hooks only after you trust them in `/hooks`, and again after each plugin update.
- A Codex hook cannot show an approval prompt: the hook denies, the agent asks you and, after your yes, runs
  `ha-wb approve` and retries. Add [templates/codex-config.toml](templates/codex-config.toml) to
  `~/.codex/config.toml` so Codex also prompts on its own ([details](docs/safety.md)).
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

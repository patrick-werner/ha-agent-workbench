# ha-workbench

A workbench for running Home Assistant through the [ha-mcp](https://github.com/homeassistant-ai/ha-mcp)
server with Claude Code or Codex. One plugin for both.

Home Assistant stays the source of truth. Your project folder becomes its knowledge store:

- **Inventory**: every entity, device, area, integration and helper in plain files. The agent finds
  `light.kitchen_counter` with `grep` instead of a search call.
- **Mirror**: automations, scripts, scenes, dashboards, helpers and YAML files pulled into git, read-only.
  You see what changed, including changes someone made in the HA UI.
- **Change journal**: a changelog with the reason for every change, and a backlog.
- **Guard hooks**: generated folders stay read-only; locks, alarm panels, valves, sirens, garage doors,
  gates and backup restore/delete need your explicit approval; the agent is reminded to mirror and log.
- **Compact CLI** (`ha-wb`): states and statistics as one line each, dashboard screenshots for visual checks.

It complements ha-mcp and its best-practice skill; it does not replace them. Status: early (0.x).

## How it compares

| Project | Focus | Difference |
|---|---|---|
| [calexandre/homeassistant-assistant](https://github.com/calexandre/homeassistant-assistant) | skills and an SSH safety hook on top of ha-mcp, Claude Code and Copilot | YAML snapshots over SSH; no mirror of UI-managed objects, no journal |
| [mleibetseder/home-assistant-agent-plugin](https://github.com/mleibetseder/home-assistant-agent-plugin) | agent and skills for Claude Code, opencode and Codex, strict safety rules | rules as instructions, not enforced by hooks; REST/WebSocket |
| [komal-SkyNET/claude-skill-homeassistant](https://github.com/komal-SkyNET/claude-skill-homeassistant) | git repo of `/config`, deploy via scp | git is the source and pushes YAML to HA; the reverse of this plugin |
| [thiagoholder/home-assistant-skills](https://github.com/thiagoholder/home-assistant-skills) | knowledge skills wired to ha-mcp | no local state |

Choose ha-workbench if you manage HA mostly through the UI and an agent, and want history and guard rails.
Choose a git-first setup if YAML files are your source of truth and you want review and rollback through git:
the mirror here is read-only, so `git revert` does not undo a change in HA.

## Requirements

- [ha-mcp](https://github.com/homeassistant-ai/ha-mcp) connected in Claude Code or Codex **over HTTP**
  (`ha-wb` talks to the same URL; a stdio setup such as `uvx ha-mcp` has none). The tools rely on ha-mcp's
  tool names; the official HA MCP server is not supported.
- Python 3.11+ as `python3` on PATH. With an older `python3` (macOS ships 3.9) the hooks switch themselves off. [uv](https://docs.astral.sh/uv/) for `ha-wb mirror` (PyYAML) and `ha-wb screenshot` (Playwright).
- Google Chrome for screenshots (or `uv run --with playwright playwright install chromium`).
- macOS or Linux. Keychain lookup for the screenshot token is macOS only; elsewhere use `HA_TOKEN`.

## Install

**Claude Code**

```
/plugin marketplace add patrick-werner/ha-workbench
/plugin install ha-workbench@ha-workbench
```

**Codex**

```
codex plugin marketplace add patrick-werner/ha-workbench
codex plugin add ha-workbench@ha-workbench
```

Then in Codex open `/hooks` and trust the plugin's hooks: Codex skips untrusted plugin hooks, and asks
again after every plugin update. Add [templates/codex-config.toml](templates/codex-config.toml) to
`~/.codex/config.toml` so Codex itself prompts before service calls.

## Set up a project

In an empty folder or your existing HA notes repo, ask the agent to run the **ha-setup** skill
(`/ha-workbench:ha-setup` in Claude Code, `$ha-setup` in Codex), or do it yourself:

```sh
ha-wb init            # .ha-workbench.toml, changelog.md, backlog.md, docs/gotchas/, AGENTS.md
ha-wb inventory       # inventory/
ha-wb mirror          # ha/
git init && git add -A && git commit -m "Initial mirror"
```

`ha-wb` is on PATH inside Claude Code sessions; elsewhere it is `<plugin folder>/bin/ha-wb`.
All settings are optional and documented in [templates/ha-workbench.toml](templates/ha-workbench.toml).
The hooks are active only in folders that contain `.ha-workbench.toml`.

Recommended permissions for Claude Code (read-only ha-mcp tools allowed, destructive ones ask):
[templates/claude-permissions.json](templates/claude-permissions.json), merged into `.claude/settings.json`.

## Commands

| Command | Does |
|---|---|
| `ha-wb state sensor.a sensor.b [--attrs a,b]` | current states, one line each |
| `ha-wb stats sensor.a [--type change] [--start 7d] [--period day]` | long-term statistics, one line per period |
| `ha-wb mirror [--check] [kind \| automation.<id>]` | pull into the mirror, or report drift |
| `ha-wb inventory` | regenerate the inventory |
| `ha-wb note log "Text"` / `todo "Section" "Text"` / `done "Start"` | changelog and backlog |
| `ha-wb screenshot <url_path> [--view v] [--mobile] [--dark] [--element sel]` | PNG of a dashboard |
| `ha-wb approve <keys>` | allow one guarded call (Codex) |
| `ha-wb init` | set up the current folder |

Skills: `ha-workbench` (the working method, loaded automatically), `ha-mirror`, `ha-inventory`, `ha-setup`.

## Hooks in detail

| Event | What happens |
|---|---|
| PreToolUse | Edits in the mirror or inventory folder are denied (Edit/Write, Codex `apply_patch`, shell redirections, `rm`, `sed -i`, `cp`/`mv`). Service calls on guarded entities and backup restore/delete need approval. |
| PostToolUse | Remembers that a change through ha-mcp still needs a mirror pull, an inventory refresh or a changelog entry. Mirror drift that no uncommitted changelog entry explains counts as a UI change. |
| Stop | Reminds once of whatever is still open. |

Guarded: service calls in the domains `lock`, `alarm_control_panel`, `valve`, `siren`; covers with device
class `garage`, `gate` or `door` (from the inventory), also when a cover call targets `all`, an area, device,
floor or label; your own glob patterns; scripts and automations that are run right away (`run`,
`run_sequence`, `run_actions`); calls through ha-mcp's tool-search proxy; ha-mcp custom tools (code mode).
Limits: a script or automation that HA runs later is not checked when it is defined, and the guard sees
only what the tool input names, so an entity reached indirectly (a script calling a script) passes.

**Claude Code** shows its normal approval prompt. **Codex** cannot prompt from a hook (an "ask" would let
the call run), so the hook denies the call and tells the agent to ask you; after your yes it runs
`ha-wb approve <keys>` in the project folder (single use, 10 minutes, stored in `.git/`) and retries.
Approvals count in Codex only. The agent could in principle approve itself, which is why the Codex
`approval_mode = "prompt"` setting above is the real safeguard there.

The Stop reminder comes once per set of open items: say "skip" and it stays quiet until something new is
open. A hook never breaks a tool call because of its own error; it reports to stderr and lets the call through.

## Privacy and secrets

- The ha-mcp URL contains a secret. `ha-wb` reads it from `HA_MCP_URL`, `~/.claude.json` or
  `~/.codex/config.toml` and never writes it anywhere.
- The screenshot token comes from `HA_TOKEN`, `HA_TOKEN_FILE`, the macOS keychain or `HA_TOKEN_OP`.
- Your mirror and inventory describe your home. Keep that repository private.
- This repository runs [tools/privacy_check.py](tools/privacy_check.py) before every commit
  (`git config core.hooksPath .githooks`) and in CI.

## Development

```sh
uv run --with pytest pytest -q tests
claude plugin validate .
claude --plugin-dir .          # try it in a session
```

See [AGENTS.md](AGENTS.md) for conventions.

## License

MIT

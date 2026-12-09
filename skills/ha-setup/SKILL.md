---
name: ha-setup
description: Set up a folder as a Home Assistant workbench for ha-mcp - config file, changelog, backlog, gotchas, AGENTS.md, first inventory and mirror - and check the prerequisites. Use when the user wants to start managing their Home Assistant with this plugin in a new or existing folder.
disable-model-invocation: true
---

`ha-wb` is in this plugin's `bin/` folder (on PATH in Claude Code; else two folders up from this file).

1. Prerequisites; report what is missing (after step 2, `ha-wb doctor` checks all of this at once):
   - ha-mcp is connected: its tools (`ha_get_state`, ...) are available. If not, point to
     https://github.com/homeassistant-ai/ha-mcp and stop.
   - `python3` 3.11 or newer on PATH (the hooks switch off with older versions); ha-mcp configured over
     HTTP or stdio (`ha-wb` uses the same URL or command); `uv` for `ha-wb mirror` and `ha-wb screenshot`; Google Chrome for screenshots.
   - `ha-wb tools` lists the server's tools. If it cannot find the server, it is configured under
     another name: set `server_name` in `.ha-workbench.toml`, or export `HA_MCP_URL` (or `HA_MCP_COMMAND`).
2. In the project folder run `ha-wb init`. It creates `.ha-workbench.toml`, `changelog.md`, `backlog.md`,
   `docs/gotchas/README.md` and `AGENTS.md`, keeping existing files. For Claude Code suggest the line
   `@AGENTS.md` in CLAUDE.md.
3. Ask which optional settings matter (time zone, mirror kinds, extra confirm entities, dashboard
   generator scripts) and set them in `.ha-workbench.toml`.
4. `git init` if it is not a repo yet, then run `ha-wb inventory` and `ha-wb mirror` and summarise the counts.
5. Codex only: plugin hooks run only after the user trusts them in `/hooks`, and again after each plugin
   update. Recommend `approval_mode = "prompt"` for `ha_call_service` and `ha_bulk_control` in Codex's
   MCP config (see the plugin README).
6. Suggest the permission rules from the plugin README (read-only ha-mcp tools allowed, destructive ones ask).

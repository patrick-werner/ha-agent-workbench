# What exactly is guarded, and the limits

The guard hooks are a safety net for an AI agent, not an access control system: they see only what a tool call
names, and the agent runs with your permissions.

**Switching now.** Guarded are service calls in the domains `lock`, `alarm_control_panel`, `valve`, `siren`;
covers with device class `garage`, `gate` or `door` (from the inventory), also when a cover call targets `all`,
an area, device, floor or label; your own glob patterns; scripts, automations and scenes that are run right away
(`run`, `run_sequence`, `run_actions`, `activate`); calls through ha-mcp's tool-search proxy; ha-mcp custom
tools (code mode).

**Automations that act later.** Saving an automation (full config, `python_transform`, taking control of a
blueprint) or switching one on asks when it would switch a guarded entity, because HA then runs it on its own,
at 3 a.m. if the trigger says so. Saving a script or scene does not ask: they only run when started, and
starting them is guarded. When the agent saves an automation, the prompt shows what you approve: its triggers,
or the change it makes.

**Through the mirror.** When the agent starts a script or scene, triggers or saves an automation, the guard
reads the objects involved in the local mirror, follows the scripts and scenes they call, and asks if any of
them switches a guarded entity. No other tool can do this, because no other tool has the mirror.

**Hard to undo.** Removing entities, devices, helpers and integrations, areas and floors, dashboards and files;
installing updates; uninstalling apps; removing HACS repositories; restarting HA. The prompt says when the last
automatic backup ran. Removing an automation, script or scene does not ask: `ha-wb restore` brings it back.
Turn it off with `confirm_irreversible = false`.

**Limits.** Automations that already exist keep running as they are. The guard reads the mirror as it is, so
pull it after changes (each session start reports when HA and the mirror differ). A script that only *checks*
a lock's state still counts as touching the lock.

**Codex.** A Codex hook cannot show an approval prompt, so for guarded calls the hook denies and the agent asks
you. After your yes it runs `ha-wb approve <keys>` (single use, 10 minutes) and retries. Because the agent could
approve itself, also let Codex prompt on its own: add [templates/codex-config.toml](../templates/codex-config.toml)
to `~/.codex/config.toml`.

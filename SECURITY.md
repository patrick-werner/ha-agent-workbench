# Security policy

ha-agent-workbench guards locks, alarm panels, valves, sirens, garage doors, gates and backups. A way around
those guards, a leak of the ha-mcp URL or a token, or a hook that lets a guarded call through is a
security issue.

## Reporting

Please do **not** open a public issue. Use GitHub's private vulnerability reporting:
**Security → Report a vulnerability** on this repository. Include the agent (Claude Code or Codex) and
its version, the ha-mcp version, and the exact tool call or command that gets through.

You can expect a first answer within a week. Fixed versions are announced in the release notes.

## Scope and known limits

The guards are a safety net for an AI agent, not an access control system: they see only what a tool
call names, and the agent runs with your permissions. Known limits are listed in the README under
"What exactly is guarded, and the limits". Reports that extend those limits are welcome too.

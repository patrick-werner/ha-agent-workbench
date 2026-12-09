# Changelog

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

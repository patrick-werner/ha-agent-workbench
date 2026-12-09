# Contributing

Thanks for helping. Issues and pull requests are welcome.

## Before you start

- Read [AGENTS.md](AGENTS.md): layout, rules and how hooks must behave in both Claude Code and Codex.
- Enable the privacy hooks once: `git config core.hooksPath .githooks`. They block secrets and data from
  a real home (IP addresses, tokens, e-mail addresses, MACs, Zigbee ids). Put your own personal terms
  (names, Wi-Fi names, your entity ids) into `.privacy-denylist`; that file is git-ignored.
- Use neutral examples: `light.kitchen_counter`, `lock.front_door`, `homeassistant.local`.

## Checks

```sh
uv run --with pytest --with pyyaml pytest -q tests
python3 tools/privacy_check.py
claude plugin validate .
```

Hook changes need a test in `tests/test_guard.py`; changes to mirror, inventory or notes a test in
`tests/test_tools.py` (it runs against `tests/fake_mcp.py`).

## Pull requests

One topic per pull request. Describe what changes for users and add a line to CHANGELOG.md.
If ha-mcp changed a tool name or parameter, mention its version.

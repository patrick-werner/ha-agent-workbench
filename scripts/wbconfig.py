"""Project configuration for ha-agent-workbench.

A project opts in by having a `.ha-workbench.toml` file in its root. Every script and hook
looks for that file from the current directory upwards; without it, hooks do nothing.

All keys are optional, see templates/ha-workbench.toml for the documented defaults.
Needs Python 3.11+ (tomllib).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from pathlib import Path

CONFIG_NAME = ".ha-workbench.toml"
PATH_KEYS = ("mirror_dir", "inventory_dir", "changelog", "backlog")


@dataclass
class Config:
    root: Path
    server_name: str = "home-assistant"
    timezone: str | None = None
    mirror_dir: str = "ha"
    inventory_dir: str = "inventory"
    changelog: str = "changelog.md"
    backlog: str = "backlog.md"
    done_retention_days: int = 7
    done_marker: str = "done"
    no_area_name: str = "_no_area"
    mirror_kinds: list[str] = field(default_factory=lambda: ["automations", "scripts", "scenes", "dashboards", "helpers",
                                                             "energy", "resources", "yaml"])
    extra_dashboards: list[str] = field(default_factory=lambda: ["default"])
    yaml_dirs: list[str] = field(default_factory=lambda: ["packages/", "custom_templates/", "themes/", "dashboards/", "blueprints/"])
    yaml_skip_prefixes: list[str] = field(default_factory=lambda: [
        "blueprints/automation/homeassistant/", "blueprints/script/homeassistant/", "blueprints/template/homeassistant/"])
    # Guard hooks
    protect_generated: bool = True
    journal_required: bool = True
    session_check: bool = True
    auto_commit: bool = False
    confirm_irreversible: bool = True
    confirm_domains: list[str] = field(default_factory=lambda: ["lock", "alarm_control_panel", "valve", "siren"])
    confirm_device_classes: dict[str, list[str]] = field(default_factory=lambda: {"cover": ["garage", "gate", "door"]})
    confirm_entities: list[str] = field(default_factory=list)
    confirm_backup_actions: list[str] = field(default_factory=lambda: ["restore", "delete"])
    generator_globs: list[str] = field(default_factory=list)
    ha_url: str | None = None
    screenshot_dir: str | None = None
    token_keychain_service: str = "ha-workbench-token"
    # ha-wb health
    health_hours: float = 6
    health_battery: int = 20

    @property
    def mirror_path(self) -> Path:
        return self.root / self.mirror_dir

    @property
    def inventory_path(self) -> Path:
        return self.root / self.inventory_dir

    @property
    def changelog_path(self) -> Path:
        return self.root / self.changelog

    @property
    def backlog_path(self) -> Path:
        return self.root / self.backlog


def find_root(start: str | os.PathLike | None = None) -> Path | None:
    """Directory holding .ha-workbench.toml, searched from start (default: cwd) upwards."""
    p = Path(start or os.getcwd()).resolve()
    for d in (p, *p.parents):
        if (d / CONFIG_NAME).is_file():
            return d
    return None


def _check(name: str, value, default) -> str | None:
    """Error text if value does not fit the type of the default, else None."""
    if default is None or isinstance(default, str):
        ok = value is None or isinstance(value, str) if default is None else isinstance(value, str)
    elif isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, int):
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif isinstance(default, list):
        ok = isinstance(value, list) and all(isinstance(x, str) for x in value)
    elif isinstance(default, dict):
        ok = isinstance(value, dict) and all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in value.values())
    else:
        ok = True
    if not ok:
        return f"{name} must be {type(default).__name__ if default is not None else 'a string'}, got {value!r}"
    if name in PATH_KEYS and (not value or Path(value).is_absolute() or ".." in Path(value).parts):
        return f"{name} must be a non-empty path inside the project, got {value!r}"
    return None


def load(start: str | os.PathLike | None = None, required: bool = True) -> Config | None:
    import tomllib  # Python 3.11+; imported here so callers can check the version first

    root = find_root(start)
    if root is None:
        if required:
            raise SystemExit(f"No {CONFIG_NAME} found in this directory or above. "
                             "Run `ha-wb init` or the ha-setup skill.")
        return None
    try:
        data = tomllib.loads((root / CONFIG_NAME).read_text())
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"{root / CONFIG_NAME}: {e}") from None
    defaults = {f.name: (f.default_factory() if callable(f.default_factory) else f.default)  # type: ignore[misc]
                for f in fields(Config) if f.name != "root"}
    unknown = sorted(set(data) - set(defaults))
    if unknown:
        raise SystemExit(f"{CONFIG_NAME}: unknown keys {', '.join(unknown)}")
    errors = [e for k, v in data.items() if (e := _check(k, v, defaults[k]))]
    if errors:
        raise SystemExit(f"{CONFIG_NAME}: " + "; ".join(errors))
    return Config(root=root, **data)

#!/usr/bin/env python3
"""Guard hooks for a project that controls Home Assistant through ha-mcp. Works in Claude Code and Codex.

    guard.py pre     PreToolUse   keeps the generated folders read-only; asks before locks, alarms, valves,
                                  sirens, garage doors and gates, and before restoring or deleting backups
    guard.py post    PostToolUse  remembers what a change in HA still needs: mirror, inventory, changelog
    guard.py stop    Stop         reminds of whatever is still missing, once per set of open items
    guard.py session SessionStart reports what changed in HA since the last mirror pull (`mirror --check`)
    guard.py approve KEY...       allow the next guarded call on these keys once (Codex, see below)

Hooks only act in projects with a .ha-workbench.toml (see wbconfig.py); everywhere else they do nothing.
A hook never fails the tool call because of its own error: problems go to stderr and the hook exits 0.

Claude Code shows its own approval prompt ("ask"). Codex cannot ask from a hook and would run the call,
so there the hook denies it and tells the agent to get the user's explicit approval first; after that the
agent runs `ha-wb approve <keys>` and retries. Approvals are single-use, expire after 10 minutes, are kept
in the project (inside .git when it exists) and are honoured in Codex only.

Session state (pending steps) lives in $CLAUDE_PLUGIN_DATA or $PLUGIN_DATA, else the temp folder.
Standard library only, Python 3.11+.
"""

from __future__ import annotations

import csv
import datetime
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
APPROVAL_TTL = 600
STATE_MAX_AGE = 7 * 86400
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# Calls of these tools change nothing worth mirroring or logging.
NO_FOLLOW_UP = re.compile(r"ha_(manage_backup|manage_radio|set_todo_item|remove_todo_item|config_(set|remove)_calendar_event)$")
# Actions of ha_manage_* tools that only read.
READ_ACTIONS = {"get", "list", "view", "diff", "export", "search", "info", "status", "check", "validate",
                "get_engine_theme", "list_themes", "get_logs", "read", "show", "preview"}
# Parameters that make a set_script / set_automation call run actions right away.
RUN_KEYS = ("run", "run_sequence", "run_actions", "execute", "trigger", "activate")
MIRROR_META = "_meta.md"
BACKUP_SENSOR = "sensor.backup_last_successful_automatic_backup"


class Ctx:
    def __init__(self, payload: dict, cfg):
        self.p = payload
        self.cfg = cfg
        self.root: Path = cfg.root
        self.codex = "turn_id" in payload
        inp = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        self.cwd = str(inp.get("workdir") or payload.get("cwd") or cfg.root)
        self.cli = str(PLUGIN_ROOT / "bin" / "ha-wb") if self.codex else "ha-wb"


def text(v) -> str:
    return v if isinstance(v, str) else ""


def emit(**kw) -> None:
    print(json.dumps(kw, ensure_ascii=False))


def git(root: Path, *args: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None


# ---------- session state ----------

def state_dir() -> Path:
    base = os.environ.get("CLAUDE_PLUGIN_DATA") or os.environ.get("PLUGIN_DATA")
    d = Path(base) / "state" if base else Path(tempfile.gettempdir()) / "ha-agent-workbench"
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_file(payload: dict) -> Path:
    return state_dir() / f"{re.sub(r'[^A-Za-z0-9_-]', '', text(payload.get('session_id')) or 'none')}.json"


def load_state(payload: dict) -> dict:
    try:
        z = json.loads(state_file(payload).read_text())
        if not isinstance(z, dict):
            z = {}
    except (OSError, ValueError):
        z = {}
    z.setdefault("pending", {})
    z.setdefault("journal", False)
    return z


def save_state(payload: dict, z: dict) -> None:
    write_json(state_file(payload), z)


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, path)


def clean_old_states() -> None:
    limit = time.time() - STATE_MAX_AGE
    for p in state_dir().glob("*.json"):
        try:
            if p.stat().st_mtime < limit:
                p.unlink()
        except OSError:
            pass


def checksum(root: Path, *paths: Path, skip: tuple[str, ...] = ()) -> str:
    h = hashlib.sha1()
    for base in paths:
        files = sorted(p for p in base.rglob("*") if p.is_file()) if base.is_dir() else [base]
        for p in files:
            if p.name in skip:
                continue
            h.update(str(p.relative_to(root)).encode())
            try:
                h.update(p.read_bytes())
            except OSError:
                pass
    return h.hexdigest()


def mirror_sum(ctx: Ctx) -> str:
    return checksum(ctx.root, ctx.cfg.mirror_path, skip=(MIRROR_META,))


# ---------- approvals (Codex) ----------

def approvals_file(root: Path) -> Path:
    return (root / ".git" / "ha-workbench-approvals.json") if (root / ".git").is_dir() else (root / ".ha-workbench.approvals.json")


def load_approvals(root: Path) -> dict:
    try:
        a = json.loads(approvals_file(root).read_text())
        return {k: v for k, v in a.items() if isinstance(v, (int, float)) and v > time.time()} if isinstance(a, dict) else {}
    except (OSError, ValueError):
        return {}


# ---------- journal (changelog) ----------

def journal_due(ctx: Ctx, z: dict) -> None:
    z["changes"] = z.get("changes", 0) + 1
    z["journal"] = True
    z["journal_mark"] = checksum(ctx.root, ctx.cfg.changelog_path)


def journal_written(ctx: Ctx, z: dict) -> bool:
    """True once the changelog changed after the change in HA, by any route (note log, editor, script)."""
    mark = z.get("journal_mark")
    return bool(mark) and checksum(ctx.root, ctx.cfg.changelog_path) != mark


def journal_explains_drift(ctx: Ctx) -> bool:
    """True if an uncommitted changelog entry exists, or git cannot tell (no git, no commit yet)."""
    head = git(ctx.root, "rev-parse", "--verify", "-q", "HEAD")
    if head is None or head.returncode != 0:
        return True
    r = git(ctx.root, "diff", "--quiet", "HEAD", "--", ctx.cfg.changelog)
    return r is None or r.returncode != 0


# ---------- shell parsing ----------

HEREDOC = re.compile(r"<<-?\s*(?:'([^']+)'|\"([^\"]+)\"|\\?([^\s;|&<>'\"]+))")


def strip_heredocs(cmd: str) -> str:
    """Remove heredoc bodies; the line with << stays without the marker."""
    out, end = [], None
    for line in cmd.split("\n"):
        if end is not None:
            if line.strip() == end:
                end = None
            continue
        m = HEREDOC.search(line)
        if m:
            end = m.group(1) or m.group(2) or m.group(3)
            line = line[:m.start()] + line[m.end():]
        out.append(line)
    return "\n".join(out)


def strip_comment(line: str) -> str:
    """Cut a shell comment: # at the start of a word, outside quotes."""
    quote, prev = None, " "
    for i, ch in enumerate(line):
        if quote:
            if ch == quote and (quote == "'" or prev != "\\"):
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (prev.isspace() or prev in ";&|()"):
            return line[:i]
        prev = ch
    return line


def _lex(cmd: str) -> list[tuple[list[str], list[str]]]:
    """Simple commands of a shell line as (tokens, output redirection targets), in order.

    Quoted text, comments and heredoc bodies are never commands or redirections.
    """
    lines = [strip_comment(line) for line in strip_heredocs(cmd).split("\n")]
    src = " ; ".join(lines)
    try:
        lex = shlex.shlex(src, posix=True, punctuation_chars=";&|()<>")
        lex.whitespace_split = True
        lex.commenters = ""
        tokens = list(lex)
    except ValueError:
        tokens = src.split()
    cmds, cur, redirects, target_next = [], [], [], None
    for t in tokens:
        if target_next is not None:
            if target_next and not t.isdigit() and t != "-":
                redirects.append(t)
            target_next = None
        elif t and set(t) <= set(";&|()"):
            cmds.append((cur, redirects))
            cur, redirects = [], []
        elif t and set(t) <= set("<>&|"):
            if cur and cur[-1].isdigit():
                cur.pop()
            # Output redirections (>, >>, &>, >|) write to the next token; >&1 and < do not.
            target_next = ">" in t and not t.endswith("&")
        else:
            cur.append(t)
    cmds.append((cur, redirects))
    out = []
    for tok, red in cmds:
        while tok and re.match(r"^[A-Za-z_]\w*=", tok[0]):
            tok = tok[1:]
        if tok or red:
            out.append((tok, red))
    return out


def commands(cmd: str) -> list[list[str]]:
    return [tok for tok, _ in _lex(cmd) if tok]


def invocations(cmd: str) -> list[tuple[str, list[str]]]:
    """(tool, args) for every ha-agent-workbench command or Python script a command line really starts.

    `ha-wb mirror x` gives ("mirror", ["x"]); `uv run tools/gen.py --dry` gives ("tools/gen.py", ["--dry"]).
    """
    hits = []
    for tok in commands(cmd):
        prog = os.path.basename(tok[0])
        if prog == "ha-wb" and len(tok) > 1:
            hits.append((tok[1], tok[2:]))
            continue
        if prog == "uv" and len(tok) > 1 and tok[1] == "run":
            rest = tok[2:]
        elif re.fullmatch(r"python[0-9.]*", prog):
            rest = tok[1:]
        elif tok[0].endswith(".py"):
            rest = tok
        else:
            continue
        while rest and rest[0].startswith("-"):
            rest = rest[2:] if rest[0] in ("--with", "--python", "--project", "--directory") else rest[1:]
        if rest and rest[0].endswith(".py"):
            name = os.path.basename(rest[0]).removesuffix(".py")
            if name in ("mirror", "inventory", "notes") and Path(rest[0]).resolve().parent == PLUGIN_ROOT / "scripts":
                hits.append((name, rest[1:]))
            else:
                hits.append((rest[0], rest[1:]))
    return hits


def is_help(args: list[str]) -> bool:
    return any(a in ("-h", "--help") for a in args)


def mirror_args(cmd: str) -> list[str] | None:
    for tool, args in invocations(cmd):
        if tool == "mirror" and "--check" not in args and not is_help(args):
            return [a for a in args if not a.startswith("-")]
    return None


def bash_targets(cmd: str, cwd: str = ".") -> list[str]:
    """Paths a shell command writes to or removes, resolved against cwd and any `cd` in the line.

    Redirections, tee, sed -i, rm, touch, and both source and target of mv; target of cp, rsync, ln.
    """
    here = cwd
    targets = []

    def resolve(p: str) -> str:
        p = os.path.expandvars(os.path.expanduser(p))
        return os.path.normpath(p if os.path.isabs(p) else os.path.join(here, p))

    for tok, redirects in _lex(cmd):
        targets += [resolve(r) for r in redirects]
        if not tok:
            continue
        prog, args = os.path.basename(tok[0]), tok[1:]
        paths = [a for a in args if not a.startswith("-")]
        if prog == "cd":
            here = resolve(paths[0]) if paths else os.path.expanduser("~")
        elif prog in ("tee", "rm", "rmdir", "truncate", "touch", "unlink", "mv"):
            targets += [resolve(p) for p in paths]
        elif prog in ("sed", "perl") and any(a.startswith("-i") or a == "-pi" for a in args):
            targets += [resolve(p) for p in paths]
        elif prog in ("cp", "rsync", "install", "ln") and paths:
            targets.append(resolve(paths[-1]))
    return targets


def patch_targets(patch: str) -> list[str]:
    """Files touched by a Codex apply_patch."""
    return [m.group(1).strip() for m in re.finditer(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", patch, re.M)]


def generated_folder(ctx: Ctx, path: str) -> str | None:
    path = os.path.expandvars(os.path.expanduser(path.strip("'\"")))
    if not path or path.startswith(("&", "/dev/")):
        return None
    p = Path(path if os.path.isabs(path) else os.path.join(ctx.cwd, path)).resolve()
    for folder in (ctx.cfg.mirror_dir, ctx.cfg.inventory_dir):
        base = (ctx.root / folder).resolve()
        if p == base or base in p.parents:
            return folder
    return None


# ---------- guarded entities ----------

def mcp_tool(name: str) -> str | None:
    """Bare ha-mcp tool name of an MCP tool call (mcp__<server>__ha_x or mcp__plugin_<p>_<server>__ha_x)."""
    m = re.match(r"^mcp__.+__(ha_\w+)$", name)
    return m.group(1) if m else None


def unwrap(tool: str, inp: dict) -> tuple[str, dict]:
    """ha-mcp's tool-search mode wraps calls: ha_call_write_tool(name=..., arguments=...)."""
    if re.fullmatch(r"ha_call_\w*tool", tool) and isinstance(inp.get("name"), str):
        args = inp.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"raw": args}
        return inp["name"].removeprefix("mcp__home-assistant__"), args if isinstance(args, dict) else {}
    return tool, inp


def entity_ids(values) -> set[str]:
    return {e.lower() for e in re.findall(r"\b[A-Za-z_]+\.[A-Za-z0-9_]+\b", json.dumps(values))}


def device_classes(ctx: Ctx) -> dict[str, str]:
    tsv = ctx.cfg.inventory_path / "entities.tsv"
    try:
        with tsv.open(newline="") as f:
            return {r["entity_id"]: r.get("device_class") or "" for r in
                    csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE)}
    except (OSError, KeyError, csv.Error):
        return {}


def guarded(ctx: Ctx, inp: dict) -> list[str]:
    """Keys that need approval for a service call: entity ids, or domain:<d> for whole-domain targets."""
    cfg = ctx.cfg
    domains = {d.lower() for d in cfg.confirm_domains}
    hits: set[str] = set()
    classes = None
    for e in entity_ids(inp):
        dom = e.split(".")[0]
        if dom in domains or any(fnmatch.fnmatch(e, m.lower()) for m in cfg.confirm_entities):
            hits.add(e)
        elif dom in cfg.confirm_device_classes:
            classes = device_classes(ctx) if classes is None else classes
            if classes.get(e) in cfg.confirm_device_classes[dom]:
                hits.add(e)
    domain = text(inp.get("domain")).lower()
    if domain in domains:
        hits.add(f"domain:{domain}")
    elif domain in cfg.confirm_device_classes:
        # Targets the guard cannot resolve to entities: all, areas, devices, floors, labels.
        target = json.dumps({k: v for k, v in inp.items() if k in ("entity_id", "target", "data")}).lower()
        if '"all"' in target or re.search(r'"(area_id|device_id|floor_id|label_id)"', target):
            classes = device_classes(ctx) if classes is None else classes
            if any(c in cfg.confirm_device_classes[domain] for e, c in classes.items() if e.startswith(domain + ".")):
                hits.add(f"domain:{domain}")
    return sorted(hits)


RUNS_SCRIPT = {"turn_on", "toggle"}
# Triggering runs an automation now; turning it on lets HA run it later on its own.
RUNS_AUTOMATION = {"trigger", "turn_on", "toggle"}
RUNS_SCENE = {"turn_on"}
CALLED = ("script.", "scene.")  # objects an automation or script can start, followed through the mirror
SET_TOOL = re.compile(r"ha_config_set_(script|automation|scene)")
MAX_DEPTH = 5


def set_target(tool: str, inp: dict) -> str | None:
    """automation.x / script.x / scene.x a ha_config_set_* call is about."""
    kind = SET_TOOL.fullmatch(tool).group(1)
    ident = text(inp.get("entity_id")) or text(inp.get("identifier")) or text(inp.get(f"{kind}_id"))
    return (ident if ident.startswith(kind + ".") else f"{kind}.{ident}").lower() if ident else None


def started_objects(inp: dict, tool: str) -> set[str]:
    """Scripts, automations and scenes this call runs or switches on: script.x / automation.x / scene.x
    targets, `script.<name>` as a service, or run parameters of the ha_config_set_* tools."""
    refs = set()
    domain, service = text(inp.get("domain")).lower(), text(inp.get("service")).lower()
    ids = {e for e in entity_ids({k: v for k, v in inp.items() if k not in ("domain", "service")})
           if e.startswith(("script.", "automation.", "scene."))}
    if tool in ("ha_call_service", "ha_bulk_control"):
        if domain == "script" and service and service not in RUNS_SCRIPT | {"turn_off", "reload"}:
            refs.add(f"script.{service}")
        elif (domain == "script" and service in RUNS_SCRIPT or domain == "automation" and service in RUNS_AUTOMATION
              or domain == "scene" and service in RUNS_SCENE):
            refs |= {e for e in ids if e.startswith(domain + ".")}
        elif tool == "ha_bulk_control":
            refs |= {e for e in ids if e.startswith(CALLED)}
    else:  # ha_config_set_* with a run parameter
        target = set_target(tool, inp)
        if target:
            refs.add(target)
    return refs


def saved_automation_keys(ctx: Ctx, inp: dict) -> tuple[list[str], list[str], set[str]]:
    """Guarded keys of an automation being saved or switched on: HA runs it later on its own, without asking.

    A full config is checked as given; a transform, take-control or enable also checks the stored version in
    the mirror. Scripts and scenes it calls are followed through the mirror. Disabling alone needs nothing.
    """
    content = {k: inp[k] for k in ("config", "python_transform") if inp.get(k)}
    if not content and not inp.get("take_control_of_blueprint") and inp.get("enabled") is not True:
        return [], [], set()
    keys = guarded(ctx, content)
    refs = {e for e in entity_ids(content) if e.startswith(CALLED)}
    target = set_target("ha_config_set_automation", inp)
    if not inp.get("config") and target:
        refs.add(target)
    return keys, [k for k in guarded_via_mirror(ctx, refs) if k not in keys], refs


def guarded_via_mirror(ctx: Ctx, refs: set[str]) -> list[str]:
    """Guarded keys inside the mirrored scripts, automations and scenes a call starts, following the scripts
    and scenes they call."""
    hits: set[str] = set()
    seen: set[str] = set()
    todo = [(r, 0) for r in refs]
    while todo:
        ref, depth = todo.pop()
        if ref in seen or depth > MAX_DEPTH:
            continue
        seen.add(ref)
        kind, _, name = ref.partition(".")
        f = ctx.cfg.mirror_path / f"{kind}s" / f"{name}.yaml"
        try:
            body = f.read_text()
        except OSError:
            continue
        hits |= set(guarded(ctx, {"mirror": body}))
        todo += [(e, depth + 1) for e in entity_ids(body) if e.startswith(CALLED) and e != ref]
    return sorted(hits)


def describe_save(inp: dict) -> str:
    """What the user approves when an automation is saved: its triggers, or the change made to it."""
    short = lambda v, n=100: (s if len(s := json.dumps(v, ensure_ascii=False, separators=(",", ":"))) <= n  # noqa: E731
                              else s[:n - 3] + "...")
    cfg = inp.get("config")
    if isinstance(cfg, dict):
        if isinstance(cfg.get("use_blueprint"), dict):
            return f"From blueprint {cfg['use_blueprint'].get('path')}, inputs {short(cfg['use_blueprint'].get('input'), 300)}"
        trig = cfg.get("triggers", cfg.get("trigger")) or []
        trig = trig if isinstance(trig, list) else [trig]
        more = f" and {len(trig) - 3} more" if len(trig) > 3 else ""
        return ("Runs on: " + "; ".join(short(t) for t in trig[:3]) + more) if trig else "Has no triggers"
    if text(inp.get("python_transform")):
        return "Change: " + inp["python_transform"][:300]
    if inp.get("take_control_of_blueprint"):
        return "Takes control of its blueprint (same behaviour, now editable)"
    return "Switches it on" if inp.get("enabled") is True else ""


def irreversible(tool: str, inp: dict) -> tuple[list[str], str] | None:
    """Approval keys and a description for calls that are hard or impossible to undo."""
    ids = lambda v: [v] if isinstance(v, str) and v else [x for x in v or [] if isinstance(x, str)] if isinstance(v, list) else []  # noqa: E731
    action = text(inp.get("action")).lower()
    if tool == "ha_remove_entity":
        keys, what = [f"remove:{e}" for e in ids(inp.get("entity_id"))], "Removing entities from the registry"
    elif tool == "ha_remove_device":
        keys, what = [f"remove:device:{text(inp.get('device_id'))}"], "Removing a device and possibly its entities"
    elif tool == "ha_remove_helpers_integrations":
        keys, what = [f"remove:{text(inp.get('target'))}"], "Removing a helper or integration with all its entities"
    elif tool == "ha_remove_area_or_floor":
        keys, what = [f"remove:{text(inp.get('kind')) or 'area'}:{text(inp.get('id'))}"], "Removing an area or floor unassigns what is in it"
    elif tool == "ha_config_delete_dashboard":
        keys, what = [f"remove:dashboard:{text(inp.get('url_path'))}"], "Deleting a dashboard"
    elif tool == "ha_delete_file":
        keys, what = [f"remove:file:{text(inp.get('path'))}"], "Deleting a file in the HA config"
    elif tool == "ha_restart":
        keys, what = ["restart"], "Restarting Home Assistant stops all automations for minutes"
    elif tool == "ha_manage_updates" and action == "install":
        keys = [f"update:{x}" for x in ids(inp.get("entity_ids")) + ids(inp.get("categories"))] or ["update:all"]
        what = "Installing updates; Core and OS updates restart HA and are not simply rolled back"
    elif tool == "ha_manage_app" and action == "uninstall":
        keys, what = [f"app:uninstall:{text(inp.get('slug'))}"], "Uninstalling an app (add-on) deletes its data"
    elif tool == "ha_manage_hacs" and action == "remove":
        keys, what = [f"hacs:remove:{text(inp.get('repository_id'))}"], "Removing a HACS repository deletes its files"
    else:
        return None
    return [k.lower().replace(" ", "_") for k in keys], what


def last_backup(ctx: Ctx) -> str:
    """Age of the last automatic backup, from the backup integration's sensor; empty if not available."""
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        from haclient import Client, resolve_server
        server = resolve_server(ctx.cfg.server_name)
        with Client(server, timeout=5 if server.url else 10) as c:  # stdio: the server starts first
            line = c.state(BACKUP_SENSOR)
        stamp = datetime.datetime.fromisoformat(line.split(": ", 1)[1].strip())
        hours = (datetime.datetime.now(datetime.timezone.utc) - stamp).total_seconds() / 3600
        return (f"Last automatic backup {hours:.0f} hours ago." if hours < 48 else
                f"Last automatic backup {hours / 24:.0f} days ago.")
    except (Exception, SystemExit):  # no sensor, HA unreachable: say nothing about backups
        return "No backup time found."


def needs_approval(ctx: Ctx, keys: list[str], why: str, detail: str = "") -> None:
    """Claude Code: ask. Codex: allow if every key has a fresh approval (consumed), else deny with instructions."""
    if not ctx.codex:
        emit(hookSpecificOutput={"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                 "permissionDecisionReason": f"{why}: {', '.join(keys)}" + (f". {detail}" if detail else "")})
        return
    approvals = load_approvals(ctx.root)
    if all(k in approvals for k in keys):
        for k in keys:
            approvals.pop(k)
        write_json(approvals_file(ctx.root), approvals)
        return
    reason = (f"{why}: {', '.join(keys)}. " + (f"{detail}. " if detail else "") + "Stop and ask the user for explicit approval of exactly this action. "
              f"Only after they approve, run `{ctx.cli} approve {' '.join(keys)}` in the project folder and retry the same call")
    emit(hookSpecificOutput={"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason})


# ---------- pre ----------

def pre(ctx: Ctx) -> None:
    name = text(ctx.p.get("tool_name"))
    inp = ctx.p.get("tool_input") if isinstance(ctx.p.get("tool_input"), dict) else {}
    tool = mcp_tool(name)
    if tool:
        tool, inp = unwrap(tool, inp)
        runs = SET_TOOL.fullmatch(tool) and any(inp.get(k) for k in RUN_KEYS) and inp.get("run") != "stop"
        why = "Locks, alarms, valves, sirens, garage doors and gates only on explicit request"
        if tool in ("ha_call_service", "ha_bulk_control") or runs:
            keys = guarded(ctx, inp)
            refs = started_objects(inp, tool)
            indirect = [k for k in guarded_via_mirror(ctx, refs) if k not in keys]
            if indirect:
                why += f" (reached through {', '.join(sorted(refs))})"
            if keys or indirect:
                needs_approval(ctx, sorted(set(keys) | set(indirect)), why)
        elif tool == "ha_config_set_automation":
            keys, indirect, refs = saved_automation_keys(ctx, inp)
            if keys or indirect:
                why += ("; HA will run this automation later on its own (triggers, schedules), so save or "
                        "enable it only when the user asked for exactly this")
                if indirect:
                    why += f" (reached through {', '.join(sorted(refs))})"
                needs_approval(ctx, sorted(set(keys) | set(indirect)), why, describe_save(inp))
        elif ctx.cfg.confirm_irreversible and (hit := irreversible(tool, inp)):
            keys, what = hit
            needs_approval(ctx, keys, what, last_backup(ctx) + " Offer a backup (ha_manage_backup) and go ahead only "
                           "on the user's explicit request")
        elif tool == "ha_manage_backup":
            action = text(inp.get("action"))
            if action in ctx.cfg.confirm_backup_actions:
                ident = text(inp.get("backup_id")) or text(inp.get("backup_name"))
                needs_approval(ctx, [f"backup:{action}"], f"Backup {action} {ident} cannot be undone")
        elif tool == "ha_manage_custom_tool" and text(inp.get("action")).lower() not in READ_ACTIONS:
            needs_approval(ctx, ["custom_tool"], "Custom tool code can switch anything, including locks and alarms")
        return
    if name in EDIT_TOOLS:
        targets = [text(inp.get("file_path")) or text(inp.get("notebook_path"))]
    elif name == "apply_patch":
        targets = patch_targets(text(inp.get("command")) or text(inp.get("patch")))
    elif name == "Bash":
        cmd = text(inp.get("command"))
        targets = bash_targets(cmd, ctx.cwd)
        if mirror_args(cmd) is not None:
            z = load_state(ctx.p)
            z["mirror_before"] = mirror_sum(ctx)
            z["journal_before"] = checksum(ctx.root, ctx.cfg.changelog_path)
            save_state(ctx.p, z)
    else:
        return
    if not ctx.cfg.protect_generated:
        return
    for t in targets:
        folder = generated_folder(ctx, t)
        if folder:
            how = f"`{ctx.cli} mirror`" if folder == ctx.cfg.mirror_dir else f"`{ctx.cli} inventory`"
            reason = f"{folder}/ is generated and never edited by hand. Make the change in Home Assistant, then run {how}"
            emit(hookSpecificOutput={"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                     "permissionDecisionReason": reason})
            return


# ---------- post ----------

def follow_up(ctx: Ctx, tool: str, inp: dict) -> list[tuple[str, str]]:
    """[(key, command)] for the steps a change through this ha-mcp tool still needs."""
    cli = ctx.cli
    kinds = ctx.cfg.mirror_kinds
    if tool == "ha_manage_energy_prefs":
        return [("energy", f"{cli} mirror energy")] if "energy" in kinds else []
    if re.fullmatch(r"ha_config_(set|delete)_dashboard_resource", tool):
        return [("resources", f"{cli} mirror resources")] if "resources" in kinds else []
    if re.fullmatch(r"ha_(set|remove)_zone", tool):  # zones are entities too
        return [("zones", f"{cli} mirror zones")] * ("zones" in kinds) + [("inventory", f"{cli} inventory")]
    step = _follow_up(cli, tool, inp)
    return [step] if step else []


def _follow_up(cli: str, tool: str, inp: dict) -> tuple[str, str] | None:
    m = re.fullmatch(r"ha_config_(?:set|remove)_(automation|script|scene)", tool)
    if m:
        kind = m.group(1)
        ident = text(inp.get("entity_id")) or text(inp.get("identifier")) or text(inp.get(f"{kind}_id"))
        target = ident if ident.startswith(f"{kind}.") else (f"{kind}.{ident}" if ident and kind != "automation" else f"{kind}s")
        return target, f"{cli} mirror {target}"
    if re.fullmatch(r"ha_config_(set|remove)_helper|ha_remove_helpers_integrations", tool):
        return "helpers", f"{cli} mirror helpers"
    if re.fullmatch(r"ha_config_(set|delete)_dashboard\w*", tool):
        return "dashboards", f"{cli} mirror dashboards"
    if re.fullmatch(r"ha_config_set_yaml|ha_(write|delete)_file|ha_manage_(blueprints|theme)", tool):
        return "yaml", f"{cli} mirror yaml"
    if tool == "ha_call_service" and "bubble_card_tools/write" in text(inp.get("ws_command")):
        return "bubble", f"{cli} mirror bubble"
    if re.fullmatch(r"ha_(set|remove)_(entity|device|area_or_floor|zone|integration)|ha_config_(set|remove)_(label|category|group)", tool):
        return "inventory", f"{cli} inventory"
    return None


def changes_ha(tool: str, inp: dict) -> bool:
    if NO_FOLLOW_UP.search(tool):
        return False
    if tool.startswith("ha_manage_") and text(inp.get("action") or inp.get("mode")).lower() in READ_ACTIONS:
        return False
    if inp.get("dry_run") is True:
        return False
    return bool(re.match(r"ha_(config_(set|remove|delete)_|set_|remove_|write_file|delete_file|manage_)", tool))


def is_generator(ctx: Ctx, script: str) -> bool:
    p = Path(script if os.path.isabs(script) else os.path.join(ctx.cwd, script)).resolve()
    try:
        rel = p.relative_to(ctx.root.resolve()).as_posix()
    except ValueError:
        return False
    return any(fnmatch.fnmatch(rel, g) for g in ctx.cfg.generator_globs)


def post(ctx: Ctx) -> None:
    name = text(ctx.p.get("tool_name"))
    inp = ctx.p.get("tool_input") if isinstance(ctx.p.get("tool_input"), dict) else {}
    z = load_state(ctx.p)
    before = json.dumps(z, sort_keys=True)
    tool = mcp_tool(name)
    if tool:
        tool, inp = unwrap(tool, inp)
        if changes_ha(tool, inp):
            journal_due(ctx, z)
            for key, command in follow_up(ctx, tool, inp):
                z["pending"][key] = command
    elif name == "Bash":
        cmd = text(inp.get("command"))
        calls = invocations(cmd)
        args = mirror_args(cmd)
        if args is not None:
            for k in list(z["pending"]):
                if k != "inventory" and (not args or k in args or k.split(".")[0] + "s" in args):
                    del z["pending"][k]
            mark = z.pop("mirror_before", None)
            changed = mirror_sum(ctx) != mark if mark is not None else True
            journal_before = z.pop("journal_before", None)
            logged_now = journal_before is not None and checksum(ctx.root, ctx.cfg.changelog_path) != journal_before
            # An uncommitted changelog entry explains what the mirror just pulled (change, log, mirror), and so
            # does one written in the same command, even if that command committed it already.
            # Without one, new drift points to a change made in the HA UI.
            if changed and not logged_now and not journal_explains_drift(ctx):
                journal_due(ctx, z)
        if any(t == "inventory" and not is_help(a) for t, a in calls):
            z["pending"].pop("inventory", None)
        if any(is_generator(ctx, t) and "--dry" not in a and not is_help(a) for t, a in calls):
            journal_due(ctx, z)
        if any(t == "dashboard" and a[:1] == ["push"] and "--dry" not in a and not is_help(a) for t, a in calls):
            journal_due(ctx, z)  # ha-wb dashboard push wrote to HA (and pulled the mirror itself)
    if z["journal"] and journal_written(ctx, z):
        z["journal"] = False
    if not z["journal"]:
        z.pop("journal_mark", None)
    if json.dumps(z, sort_keys=True) != before:
        save_state(ctx.p, z)


# ---------- stop ----------

def stop(ctx: Ctx) -> None:
    z = load_state(ctx.p)
    missing = []
    if z["pending"]:
        missing.append("update the mirror or inventory: " + ", ".join(f"`{c}`" for c in dict.fromkeys(z["pending"].values())))
    if ctx.cfg.journal_required and z["journal"] and not journal_written(ctx, z):
        missing.append(f'changelog entry: `{ctx.cli} note log "Text"`')
    key = json.dumps([z.get("changes", 0), missing])
    if not missing:
        if z.pop("reminded", None) is not None:
            save_state(ctx.p, z)
        clean_old_states()
        return
    if ctx.p.get("stop_hook_active") or z.get("reminded") == key:
        # Reminded once for exactly these items: don't block again until something new is open.
        if z.get("reminded") != key:
            z["reminded"] = key
            save_state(ctx.p, z)
        return
    z["reminded"] = key
    save_state(ctx.p, z)
    emit(decision="block", reason="Home Assistant was changed in this session. Still open: " + "; ".join(missing)
         + ". If it is already done or deliberately skipped, say so briefly and finish.")


# ---------- session start ----------

SESSION_TIMEOUT = 20
DRIFT_LINE = re.compile(r"^\s+(new|changed|removed)\s+(\S.*)$")


def session(ctx: Ctx) -> None:
    """Report what differs between HA and the mirror, e.g. changes made in the HA UI since the last pull."""
    if not ctx.cfg.session_check or not (ctx.cfg.mirror_path / MIRROR_META).exists():
        return
    script = str(PLUGIN_ROOT / "scripts" / "mirror.py")
    import importlib.util
    if importlib.util.find_spec("yaml"):
        cmd = [sys.executable, script, "--check"]
    elif shutil.which("uv"):
        cmd = ["uv", "run", "--quiet", "--script", script, "--check"]
    else:
        return
    try:
        r = subprocess.run(cmd, cwd=ctx.root, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=SESSION_TIMEOUT)
    except subprocess.TimeoutExpired:
        return
    if r.returncode != 1:  # 0: in sync; anything else: HA unreachable or similar, not worth a message
        return
    drift = [f"{m.group(1)} {m.group(2).strip()}" for z in r.stdout.splitlines() if (m := DRIFT_LINE.match(z))]
    if not drift:
        return
    cli = "ha-wb" if os.environ.get("CLAUDE_PLUGIN_ROOT") and not ctx.codex else str(PLUGIN_ROOT / "bin" / "ha-wb")
    shown = "; ".join(drift[:15]) + (f"; and {len(drift) - 15} more" if len(drift) > 15 else "")
    emit(hookSpecificOutput={"hookEventName": "SessionStart", "additionalContext":
         f"ha-agent-workbench: Home Assistant differs from the mirror in {len(drift)} file(s), probably changed "
         f"outside this folder (e.g. in the HA UI) since the last pull: {shown}. The mirror and the guard, which "
         f"reads it, are out of date until `{cli} mirror` runs. Tell the user briefly at a fitting moment; pull "
         f"before relying on the mirror, and log the reason with `{cli} note log` if the user knows it."})


# ---------- approve (CLI) ----------

def approve(keys: list[str]) -> None:
    import wbconfig

    cfg = wbconfig.load()
    approvals = load_approvals(cfg.root)
    for k in keys:
        approvals[k.lower()] = time.time() + APPROVAL_TTL
    write_json(approvals_file(cfg.root), approvals)
    print(f"Approved once, valid {APPROVAL_TTL // 60} minutes: {', '.join(keys)}")


def main() -> None:
    if sys.version_info < (3, 11):
        print("ha-agent-workbench hooks need Python 3.11+ as python3; hooks are inactive.", file=sys.stderr)
        return
    sys.path.insert(0, str(Path(__file__).parent))
    import wbconfig

    if len(sys.argv) > 1 and sys.argv[1] == "approve":
        import argparse
        ap = argparse.ArgumentParser(prog="ha-wb approve", description="Allow one guarded call (Codex)")
        ap.add_argument("keys", nargs="+", help="keys from the hook message: entity ids, domain:<d>, backup:<action>")
        approve(ap.parse_args(sys.argv[2:]).keys)
        return
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return
        start = text(payload.get("cwd")) or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
        cfg = wbconfig.load(start, required=False)
        if cfg is None:
            return
        {"pre": pre, "post": post, "stop": stop, "session": session}[sys.argv[1]](Ctx(payload, cfg))
    except SystemExit as e:
        print(f"ha-agent-workbench: {e}", file=sys.stderr)
    except Exception as e:  # a hook must never break the agent's tool call
        print(f"ha-agent-workbench hook error: {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()

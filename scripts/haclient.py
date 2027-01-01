#!/usr/bin/env python3
"""Minimal MCP client for ha-mcp over Streamable HTTP or stdio, standard library only.

Library use:
    from haclient import Client
    c = Client()
    c.call("ha_get_state", entity_id=["sun.sun"])
    c.write("ha_config_set_helper", ...)   # handles ha-mcp's strict best-practice mode

Command line, one line per result, much shorter than a chat tool call:
    python3 haclient.py state sensor.a sensor.b [--attrs x,y]
    python3 haclient.py stats sensor.a [sensor.b ...] [--type mean] [--start 7d] [--period day] [--hours 10-14]
    python3 haclient.py stats sensor.a [sensor.b ...] --compare 2026-11-27 [--days 14] [--hours 10-14]
    python3 haclient.py history sensor.a [sensor.b ...] [--start 24h] [--end T] [--summary] [--max 200]
    python3 haclient.py why light.a [--start 24h] [--max 100]   changes with their cause (logbook)
    python3 haclient.py trace automation.a [--max 10] [--run ID]   last runs, one line each; one run in detail
    python3 haclient.py logs [--since 24h] [--errors]   errors and warnings grouped by integration, with counts
    python3 haclient.py health [--hours 6] [--battery 20] [--unknown]   what is broken right now
    python3 haclient.py tools                    list the server's tools

The server is configured where the agent has it, so its URL or token never lands in the project.
It is looked up in this order:
  1. environment variable HA_MCP_URL (HTTP) or HA_MCP_COMMAND (stdio, a command line such as "uvx ha-mcp")
  2. ~/.claude.json, mcpServers[<server_name>] of the project (or the nearest parent)
  3. .mcp.json in the project folder
  4. ~/.claude.json, user-level mcpServers[<server_name>], then that of any project
  5. ~/.codex/config.toml, [mcp_servers.<server_name>]
An entry with url is reached over HTTP, one with command is started over stdio with its args and env
(${VAR} and ${VAR:-default} are expanded as in Claude Code).
server_name comes from .ha-workbench.toml (default "home-assistant").
"""

from __future__ import annotations

import collections
import dataclasses
import datetime as dt
import json
import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
import weakref
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import wbconfig  # noqa: E402

PROTOCOL_VERSION = "2025-06-18"


@dataclasses.dataclass
class Server:
    """How to reach ha-mcp: a URL (HTTP) or a command to start (stdio)."""
    url: str | None = None
    command: list[str] = dataclasses.field(default_factory=list)
    env: dict[str, str] = dataclasses.field(default_factory=dict)
    cwd: str | None = None

    @property
    def transport(self) -> str:
        return "http" if self.url else "stdio"


def expand(value: str) -> str:
    """${VAR} and ${VAR:-default} from the environment, as Claude Code expands them in MCP configs."""
    return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", lambda m: os.environ.get(m[1], m[2] or ""), value)


def server_from(entry: dict) -> Server | None:
    """Server from an MCP config entry (Claude Code or Codex), None if it has neither url nor command."""
    if not isinstance(entry, dict):
        return None
    if entry.get("url"):
        return Server(url=expand(str(entry["url"])))
    if entry.get("command"):
        env = {str(k): expand(str(v)) for k, v in (entry.get("env") or {}).items()}
        cmd = [expand(str(entry["command"])), *(expand(str(a)) for a in entry.get("args") or [])]
        return Server(command=cmd, env=env, cwd=entry.get("cwd"))
    return None


def resolve_server(server_name: str | None = None) -> Server:
    """Where the ha-mcp server is, from the environment or the agent's MCP config."""
    if os.environ.get("HA_MCP_URL"):
        return Server(url=os.environ["HA_MCP_URL"])
    if os.environ.get("HA_MCP_COMMAND"):
        return Server(command=shlex.split(os.environ["HA_MCP_COMMAND"]))
    cfg = wbconfig.load(required=False)
    if server_name is None:
        server_name = cfg.server_name if cfg else "home-assistant"
    root = str(cfg.root) if cfg else os.getcwd()

    def first(*sources):
        for src in sources:
            found = server_from((src or {}).get(server_name))
            if found:
                return found
        return None

    claude = Path.home() / ".claude.json"
    data = json.loads(claude.read_text()) if claude.exists() else {}
    projects = data.get("projects", {})
    # Claude Code's order: local (this project or the nearest parent), project (.mcp.json), user; then any project.
    nearest = sorted((p for p in projects if root == p or root.startswith(p.rstrip("/") + "/")), key=len, reverse=True)
    mcp_json = Path(root) / ".mcp.json"
    found = first(*(projects[p].get("mcpServers") for p in nearest),
                  json.loads(mcp_json.read_text()).get("mcpServers") if mcp_json.exists() else None,
                  data.get("mcpServers"),
                  *(proj.get("mcpServers") for proj in projects.values()))
    if found:
        return found
    codex = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    if codex.exists():
        found = first(tomllib.loads(codex.read_text()).get("mcp_servers"))
        if found:
            return found
    raise SystemExit(f"No MCP server '{server_name}' found. Set HA_MCP_URL or HA_MCP_COMMAND, or configure ha-mcp "
                     "in Claude Code or Codex under that name (server_name in .ha-workbench.toml).")


def resolve_url(server_name: str | None = None) -> str:
    """URL of an HTTP ha-mcp server. Kept for project scripts that import it; new code uses resolve_server."""
    srv = resolve_server(server_name)
    if not srv.url:
        raise SystemExit(f"MCP server '{server_name or 'home-assistant'}' runs over stdio and has no URL; "
                         "use resolve_server() or Client().")
    return srv.url


class ToolError(RuntimeError):
    pass


class Http:
    """Streamable HTTP: one POST per message, the answer as JSON or an event stream."""

    def __init__(self, url: str, timeout: float):
        self.url, self.timeout = url, timeout
        self.session_id: str | None = None

    def send(self, payload: dict) -> list[dict]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": PROTOCOL_VERSION}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self.session_id = sid
            body = resp.read().decode()
            ctype = resp.headers.get("Content-Type", "")
        if not body.strip():
            return []
        if "text/event-stream" in ctype:
            msgs, buf = [], []
            for line in body.splitlines():
                if line.startswith("data:"):
                    buf.append(line[5:].lstrip())
                elif not line.strip() and buf:
                    msgs.append(json.loads("\n".join(buf)))
                    buf = []
            if buf:
                msgs.append(json.loads("\n".join(buf)))
            return msgs
        parsed = json.loads(body)
        return parsed if isinstance(parsed, list) else [parsed]

    def close(self) -> None:
        pass


def _stop(proc: subprocess.Popen) -> None:
    """End a stdio server as the MCP spec says: close its input, then terminate, then kill."""
    if proc.poll() is not None:
        return
    try:
        proc.stdin.close()
        proc.wait(2)
        return
    except (OSError, subprocess.TimeoutExpired):
        pass
    proc.terminate()
    try:
        proc.wait(2)
    except subprocess.TimeoutExpired:
        proc.kill()


class Stdio:
    """stdio: the server runs as a child process, one JSON-RPC message per line on stdin and stdout."""

    def __init__(self, server: Server, timeout: float):
        self.timeout = timeout
        try:
            self.proc = subprocess.Popen(server.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, env={**os.environ, **server.env}, cwd=server.cwd)
        except OSError as e:  # command not found, not executable
            raise ConnectionError(f"cannot start {server.command[0]}: {e.strerror or e}") from e
        self.lines: queue.Queue[bytes | None] = queue.Queue()
        self.stderr: collections.deque[str] = collections.deque(maxlen=5)
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        self._finalizer = weakref.finalize(self, _stop, self.proc)

    def _read_stdout(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _read_stderr(self) -> None:
        for line in self.proc.stderr:
            if line.strip():
                self.stderr.append(line.decode(errors="replace").rstrip())

    def _write(self, msg: dict) -> None:
        try:
            self.proc.stdin.write(json.dumps(msg).encode() + b"\n")
            self.proc.stdin.flush()
        except OSError as e:
            raise self._gone() from e

    def _gone(self) -> ConnectionError:
        try:
            self.proc.wait(1)
        except subprocess.TimeoutExpired:
            pass
        time.sleep(0.1)  # let the stderr reader catch up
        tail = " | ".join(self.stderr)
        return ConnectionError(f"the server exited (code {self.proc.returncode})" + (f": {tail}" if tail else ""))

    def send(self, payload: dict) -> list[dict]:
        self._write(payload)
        if "id" not in payload:
            return []
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise TimeoutError(f"no answer within {self.timeout:.0f} s") from None
            if line is None:
                raise self._gone()
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # stray output on stdout
            if not isinstance(msg, dict):
                continue
            if "method" in msg and "id" in msg:  # a request from the server: answer ping, decline the rest
                self._write({"jsonrpc": "2.0", "id": msg["id"], "result": {}} if msg["method"] == "ping" else
                            {"jsonrpc": "2.0", "id": msg["id"],
                             "error": {"code": -32601, "message": f"{msg['method']} not supported"}})
            elif msg.get("id") == payload["id"] and "method" not in msg:
                return [msg]

    def close(self) -> None:
        self._finalizer()


class Client:
    def __init__(self, url: str | Server | None = None, timeout: float = 120):
        server = url if isinstance(url, Server) else Server(url=url) if url else resolve_server()
        self.server = server
        self.timeout = timeout
        self._id = 0
        self._bp: tuple[str, str | None] | None = None
        try:
            self.transport = Http(server.url, timeout) if server.url else Stdio(server, timeout)
            init = self._rpc("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                            "clientInfo": {"name": "ha-agent-workbench", "version": "1"}})
        except OSError as e:  # URLError, TimeoutError, ConnectionError
            if hasattr(self, "transport"):
                self.transport.close()
            hint = "Is Home Assistant up?" if server.url else "Check its command and env in the MCP config."
            raise SystemExit(f"Cannot reach the ha-mcp server ({server.transport}): {getattr(e, 'reason', e)}. {hint}")
        self.server_info = init.get("serverInfo", {})
        self.transport.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def close(self) -> None:
        self.transport.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        rid = self._id
        for m in self.transport.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}):
            if m.get("id") == rid:
                if "error" in m:
                    raise ToolError(f"{method}: {m['error']}")
                return m.get("result", {})
        raise ToolError(f"{method}: no response with id {rid}")

    def list_tools(self) -> list[dict]:
        return self._rpc("tools/list").get("tools", [])

    def call(self, tool: str, **args) -> dict:
        """Call a tool and return its parsed JSON result. Raises ToolError if the tool reports an error."""
        res = self._rpc("tools/call", {"name": tool, "arguments": args})
        if res.get("structuredContent") is not None:
            data = res["structuredContent"]
            if isinstance(data, dict) and set(data) == {"result"}:
                data = data["result"]
        else:
            text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = {"text": text}
        if res.get("isError"):
            raise ToolError(f"{tool}: {json.dumps(data, ensure_ascii=False)[:500]}")
        return data

    def best_practice_key(self, refresh: bool = False) -> str | None:
        """Acknowledgment key from ha-mcp's skill guide. It rotates hourly, so it is cached per hour."""
        hour = time.strftime("%Y%m%d%H", time.gmtime())
        if refresh or not self._bp or self._bp[0] != hour:
            g = self.call("ha_get_skill_guide")
            g = g.get("data", g)
            lines = [z for z in (g.get("content") or "").splitlines() if z.startswith("Acknowledgment key")]
            self._bp = (hour, lines[0].split(": ", 1)[1].split(" ")[0] if lines else None)
        return self._bp[1]

    def write(self, tool: str, **kw):
        """Call a write tool that is gated by ha-mcp's strict best-practice mode; return its data.

        Passes BestPracticeKey and MandatoryBPS=False (otherwise every answer carries the whole skill text).
        A tool that lacks one of them is called with the other: ha_call_service knows only BestPracticeKey,
        and other tools know neither.
        """
        unknown: set[str] = set()
        refreshed = False
        while True:
            args = {"MandatoryBPS": False, "BestPracticeKey": self.best_practice_key()}
            args = {k: v for k, v in args.items() if v is not None and k not in unknown}
            try:
                r = self.call(tool, **kw, **args)
            except ToolError as e:
                msg = str(e)
                # The message also lists the valid parameters, so look only at the names it calls unknown
                named = {k for k in args if re.search(rf"[`'\"]?{k}[`'\"]?: unknown parameter", msg)}
                if named:
                    unknown |= named
                elif "BestPracticeKey" in args and "BestPracticeKey" in msg and not refreshed:
                    refreshed = True
                    self.best_practice_key(refresh=True)
                else:
                    raise
                continue
            return r.get("data", r) if isinstance(r, dict) else r

    def ws(self, command: str, **data) -> dict:
        """Run a read-only WebSocket command through ha_call_service, e.g. ws("get_states")["result"].

        With strict best-practice mode ha-mcp asks for the key here too, even though nothing is written.
        """
        try:
            r = self.call("ha_call_service", ws_command=command, data=data)
        except ToolError as e:
            if "BestPracticeKey" not in str(e):
                raise
            return self.write("ha_call_service", ws_command=command, data=data)
        return r.get("data") or r

    def state(self, *entity_ids: str, attrs: list[str] | None = None) -> str:
        """States as lines "entity: state", with attrs also "(key=value, ...)"."""
        kw = {"fields": ["state", "attributes"], "attribute_keys": list(attrs)} if attrs else {"fields": ["state"]}
        r = self.call("ha_get_state", entity_id=list(entity_ids), **kw)
        r = r.get("data", r)
        states = r.get("states") or ({entity_ids[0]: r} if len(entity_ids) == 1 else {})
        lines = []
        for e in entity_ids:
            s = states.get(e) or {}
            if "state" not in s:
                lines.append(f"{e}: (missing)")
                continue
            a = s.get("attributes") or {}
            parts = [f"{k}={json.dumps(a[k], ensure_ascii=False) if isinstance(a[k], (dict, list)) else a[k]}"
                     for k in attrs or () if k in a]
            lines.append(f"{e}: {s['state']}" + (f" ({', '.join(parts)})" if parts else ""))
        return "\n".join(lines)

    def stats(self, entity: str | list[str], kind: str = "mean", start: str = "7d", period: str = "day",
              hours: set[int] | None = None) -> str:
        """Long-term statistics as lines "time  value"; for several entities a table, one column each.

        kind: mean, min, max, sum, state, change. Counters (total_increasing) have no max, use change.
        start: ISO time or relative like 24h, 7d. period: 5minute, hour, day, week, month, year.
        hours: keep only periods starting in these hours of the day (hour and 5minute periods).
        """
        ids = [entity] if isinstance(entity, str) else list(entity)
        fmt = "%Y-%m-%d" if period in ("day", "week", "month", "year") else "%Y-%m-%d %H:%M"
        table = self.stats_table(ids, kind, start, period, hours)
        if len(ids) == 1:
            return "\n".join(f"{t.strftime(fmt)}  {v[ids[0]]}" for t, v in sorted(table.items()) if ids[0] in v)
        rows = [f"{t.strftime(fmt)}  " + "  ".join(str(v.get(e, "-")) for e in ids) for t, v in sorted(table.items())]
        return "\n".join([f"time  {'  '.join(ids)}", *rows]) if rows else ""

    def compare(self, ids: list[str], date: str, days: float | None = None, hours: set[int] | None = None) -> str:
        """Long-term statistics before and after a date, side by side: mean, min and max of measurements, the sum of
        changes for counters. Both periods are equally long: `days`, else the time since the date (at most 30 days)."""
        now = dt.datetime.now(dt.timezone.utc)
        cut = since(date, now)
        if cut >= now - dt.timedelta(hours=1):
            raise SystemExit("--compare: the date must lie at least an hour in the past.")
        if not days:  # the time since the date, in whole days (whole hours under a day), at most 30 days
            span = now - cut
            days = min(span.days, 30) if span.days >= 1 else int(span.total_seconds() // 3600) / 24
        start, end = cut - dt.timedelta(days=days), min(cut + dt.timedelta(days=days), now)
        period = "hour" if days <= 3 else "day"
        r = self.call("ha_get_history", source="statistics", entity_ids=list(ids), start_time=start.isoformat(),
                      end_time=end.isoformat(), period=period, statistic_types=["mean", "min", "max", "change"],
                      limit=1000, fields=["entities"])
        r = r.get("data", r)
        found = {e.get("entity_id"): e.get("statistics") or [] for e in r.get("entities", [])}
        fmt = "%Y-%m-%d %H:%M" if days < 2 else "%Y-%m-%d"
        local = lambda t: t.astimezone().strftime(fmt)  # noqa: E731
        lines = [f"before {local(start)} .. {local(cut)}  |  after {local(cut)} .. {local(end)}  "
                 f"({f'{days:.2f}'.rstrip('0').rstrip('.')} days each, {period} values" + (", only hours " + ",".join(map(str, sorted(hours))) if hours else "") + ")"]

        def side(rows: list[dict], after: bool) -> dict[str, float]:
            rows = [x for x in rows if (dt.datetime.fromtimestamp(x["start"] / 1000, dt.timezone.utc) >= cut) == after
                    and start <= dt.datetime.fromtimestamp(x["start"] / 1000, dt.timezone.utc) < end
                    and (not hours or dt.datetime.fromtimestamp(x["start"] / 1000).hour in hours)]
            out: dict[str, float] = {"n": len(rows)}
            if any(x.get("mean") is not None for x in rows):
                vals = [x["mean"] for x in rows if x.get("mean") is not None]
                out["mean"] = sum(vals) / len(vals)
                out["min"] = min(x["min"] if x.get("min") is not None else x["mean"] for x in rows if x.get("mean") is not None)
                out["max"] = max(x["max"] if x.get("max") is not None else x["mean"] for x in rows if x.get("mean") is not None)
            elif any(x.get("change") is not None for x in rows):
                out["change"] = sum(x["change"] or 0 for x in rows)
            return out

        width = max(len(e) for e in ids)
        for e in ids:
            rows = found.get(e, [])
            b, a = side(rows, False), side(rows, True)
            keys = [k for k in ("mean", "min", "max", "change") if k in b or k in a]
            if not keys:
                lines.append(f"{e:<{width}}  (no long-term statistics: only entities with a state_class have them)")
                continue
            for i, k in enumerate(keys):
                bv, av = b.get(k), a.get(k)
                diff = ""
                if bv is not None and av is not None:
                    diff = f"{av - bv:+.3g}" + (f" ({(av - bv) / abs(bv) * 100:+.0f} %)" if bv else "")
                cell = lambda v: "-" if v is None else f"{v:.4g}"  # noqa: E731
                lines.append(f"{e if i == 0 else '':<{width}}  {k:<6} {cell(bv):>10} {cell(av):>10}  {diff}")
            lines.append(f"{'':<{width}}  {'values':<6} {b['n']:>10} {a['n']:>10}")
        return "\n".join(lines)

    def stats_table(self, ids: list[str], kind: str = "mean", start: str = "7d", period: str = "day",
                    hours: set[int] | None = None) -> dict[dt.datetime, dict[str, float]]:
        """{period start: {entity: value}} for stats() and CSV export."""
        r = self.call("ha_get_history", source="statistics", entity_ids=ids, start_time=absolute(start), period=period,
                      statistic_types=[kind], limit=1000, fields=["entities"])
        r = r.get("data", r)
        table: dict[dt.datetime, dict[str, float]] = {}
        for e in r.get("entities", []):
            for s in e.get("statistics", []):
                if s.get(kind) is not None:
                    t = dt.datetime.fromtimestamp(s["start"] / 1000)
                    table.setdefault(t, {})[e.get("entity_id", ids[0])] = round(s[kind], 3)
        if hours and period in ("hour", "5minute"):
            table = {t: v for t, v in table.items() if t.hour in hours}
        return table

    def why(self, entity_ids: list[str], start: str = "24h", end: str | None = None, max_lines: int = 100) -> str:
        """State changes with their cause from HA's logbook: an automation, script, user, service call or another
        entity; none means the device, its integration or a remote changed it."""
        now = dt.datetime.now(dt.timezone.utc)
        data = {"start_time": since(start, now).isoformat(), "end_time": (since(end, now) if end else now).isoformat(),
                "entity_ids": list(entity_ids)}
        r = self.ws("logbook/get_events", **data)
        r = r.get("data", r) if isinstance(r, dict) else r
        r = r.get("result", r) if isinstance(r, dict) else r
        rows = sorted((x for x in r or [] if isinstance(x, dict) and x.get("entity_id") in entity_ids),
                      key=lambda x: x.get("when", 0))
        if not rows:
            return "(no logbook entries; sensors with a unit are not in the logbook, use ha-wb history)"
        skipped = max(0, len(rows) - max_lines)
        lines = [f"{dt.datetime.fromtimestamp(x['when']).strftime('%Y-%m-%d %H:%M:%S')}  "
                 + (f"{x['entity_id']}  " if len(entity_ids) > 1 else "")
                 + f"{x.get('state') or x.get('message') or ''}  <- {cause(x)}" for x in rows[skipped:]]
        if skipped:
            lines.insert(0, f"({skipped} older entries left out: shorter --start or --max)")
        return "\n".join(lines)

    def history_rows(self, entity_ids: list[str], start: str = "24h", end: str | None = None) -> list[tuple[dt.datetime, str, str]]:
        """[(time, entity, state)] oldest first, repeated states dropped."""
        kw: dict = {"start_time": absolute(start), "fields": ["entities"]}
        if end:
            kw["end_time"] = absolute(end)
        rows: list[tuple[dt.datetime, str, str]] = []
        for eid in entity_ids:
            offset, last = 0, None
            while True:  # ha-mcp pages only with a single entity
                r = self.call("ha_get_history", entity_ids=eid, order="asc", limit=1000, offset=offset, **kw)
                r = r.get("data", r)
                e = (r.get("entities") or [{}])[0]
                for s in e.get("states", []):
                    stamp = s.get("last_changed") or s.get("last_updated")
                    if not stamp or s.get("state") == last:
                        continue
                    last = s.get("state")
                    rows.append((dt.datetime.fromisoformat(stamp).astimezone(), eid, str(last)))
                if not e.get("has_more"):
                    break
                offset = e.get("next_offset") or offset + 1000
        rows.sort(key=lambda x: x[0])
        return rows

    def history(self, entity_ids: list[str], start: str = "24h", end: str | None = None, summary: bool = False,
                max_lines: int = 200) -> str:
        """State changes as lines "time  state" ("time  entity  state" for several entities), oldest first.

        summary: one line per entity with the number of changes and the time spent in each state.
        max_lines: keep the newest lines and say how many were left out.
        """
        kw: dict = {"start_time": absolute(start), "fields": ["entities"]}
        if end:
            kw["end_time"] = absolute(end)
        if summary:
            r = self.call("ha_get_history", entity_ids=list(entity_ids), summary=True, limit=50, **kw)
            r = r.get("data", r)
            lines = []
            for e in r.get("entities", []):
                s = e.get("summary") or {}
                states = sorted((s.get("states") or {}).items(), key=lambda kv: -(kv[1].get("duration_s") or 0))
                parts = [f"{k} {duration(v.get('duration_s') or 0)} ({v.get('periods', 0)}x)" for k, v in states]
                lines.append(f"{e.get('entity_id')}: {s.get('changes', 0)} changes; " + ", ".join(parts))
            return "\n".join(lines)
        rows = self.history_rows(entity_ids, start, end)
        skipped = max(0, len(rows) - max_lines)
        lines = [f"{t.strftime('%Y-%m-%d %H:%M:%S')}  " + (f"{eid}  " if len(entity_ids) > 1 else "") + state
                 for t, eid, state in rows[skipped:]]
        if skipped:
            lines.insert(0, f"({skipped} older changes left out: shorter --start, --max or --summary)")
        return "\n".join(lines)

    def automation_config(self, eid: str) -> dict:
        """{"config": ..., "config_hash": ...}; ha-mcp 9.3+ takes entity_id, older versions identifier."""
        try:
            return self.call("ha_config_get_automation", entity_id=eid)
        except ToolError as e:
            if "unknown parameter" not in str(e).lower() and "entity_id" not in str(e):
                raise
            return self.call("ha_config_get_automation", identifier=eid)

    def trace(self, entity: str, max_runs: int = 10, run_id: str | None = None) -> str:
        """Last runs of an automation or script, one line each: time, trigger, and the condition it stopped at, the
        actions that ran, or the error. With run_id one run step by step."""
        eid = entity if entity.startswith(("automation.", "script.")) else f"automation.{entity}"
        try:
            cfg = (self.automation_config(eid) if eid.startswith("automation.") else
                   self.call("ha_config_get_script", script_id=eid)).get("config") or {}
        except ToolError:
            cfg = {}  # deleted since, or defined in YAML: describe steps by their path
        if run_id:
            return trace_detail(self._trace(eid, run_id), cfg)
        r = self.call("ha_get_automation_traces", automation_id=eid, limit=max(1, min(max_runs, 50)))
        runs = r.get("traces") or []
        if not runs:
            return f"(no stored runs of {eid}; Home Assistant keeps only the last few)"
        lines = [trace_line(self._trace(eid, t["run_id"]), cfg) for t in reversed(runs)]
        more = (r.get("total_available") or 0) - len(runs)
        return "\n".join(([f"({more} older runs left out: --max)"] if more > 0 else []) + lines)

    def logs(self, start: str | None = None, errors_only: bool = False) -> str:
        """HA's error and warning log (system_log, deduplicated with counts) grouped by integration: one header line
        per integration, then one line per distinct message with its count, last and first time."""
        r = self.call("ha_get_logs", source="system", limit=500)
        entries = [e for e in r.get("entries") or [] if isinstance(e, dict)]
        if errors_only:
            entries = [e for e in entries if str(e.get("level")).upper() in ("ERROR", "CRITICAL")]
        if start:
            cut = since(start, dt.datetime.now(dt.timezone.utc)).timestamp()
            entries = [e for e in entries if (e.get("timestamp") or 0) >= cut]
        if not entries:
            return "(no errors or warnings" + (f" since {start}" if start else "") + " in HA's system log)"
        names = [log_integration(e) for e in entries]
        custom = {x.removesuffix(" (custom)") for x in names if x.endswith(" (custom)")}
        groups: dict[str, list[dict]] = {}
        for name, e in zip(names, entries):  # one group per integration, custom if any entry says so
            groups.setdefault(name + " (custom)" if name in custom else name, []).append(e)
        severe = lambda es: sum(str(e.get("level")).upper() in ("ERROR", "CRITICAL") for e in es)  # noqa: E731
        lines = []
        for name, es in sorted(groups.items(), key=lambda kv: (-severe(kv[1]), -sum(e.get("count") or 1 for e in kv[1]))):
            n_err, total = severe(es), sum(e.get("count") or 1 for e in es)
            kinds = ", ".join(x for x in (f"{n_err} error{'s' * (n_err != 1)}" if n_err else "",
                                          f"{len(es) - n_err} warning{'s' * (len(es) - n_err != 1)}" if len(es) > n_err else "") if x)
            lines.append(f"{name}  {kinds}, {total}x")
            for e in sorted(es, key=lambda e: -(e.get("timestamp") or 0)):
                msg = e.get("message")
                msg = " / ".join(msg) if isinstance(msg, list) else str(msg or "")
                exc = [z.strip() for z in str(e.get("exception") or "").splitlines() if z.strip()]
                if exc and exc[-1] not in msg:
                    msg += f" | {exc[-1]}"
                first, last = (log_time(e.get(k)) for k in ("first_occurred", "timestamp"))
                lines.append(f"  {str(e.get('level', '?')).upper():<8}{e.get('count') or 1:>6}x  last {last}"
                             + (f", first {first}" if first and first != last else "") + f"  {short(msg, 160)}")
        lines.append("(system log: the last distinct errors and warnings since HA started)")
        return "\n".join(lines)

    def health(self, hours: float | None = None, battery: int | None = None, show_unknown: bool = False,
               show_all: bool = False) -> str:
        """What is broken right now, from all states at once: devices offline, entities unavailable for longer than
        `hours`, batteries below `battery` percent, automations turned off or unavailable (a broken config)."""
        cfg = wbconfig.load(required=False)
        hours = hours if hours is not None else (cfg.health_hours if cfg else 6)
        battery = battery if battery is not None else (cfg.health_battery if cfg else 20)
        r = self.ws("get_states")
        r = r.get("data", r) if isinstance(r, dict) else r
        states = [s for s in (r.get("result", r) if isinstance(r, dict) else r) or [] if isinstance(s, dict)]
        inv: dict[str, dict] = {}
        tsv = cfg.inventory_path / "entities.tsv" if cfg else None
        if tsv and tsv.exists():
            import csv
            with tsv.open(newline="") as f:
                inv = {row["entity_id"]: row for row in csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE)}
        now = dt.datetime.now(dt.timezone.utc)

        def age(s: dict) -> float:
            try:
                return (now - dt.datetime.fromisoformat(s["last_changed"])).total_seconds() / 3600
            except (KeyError, ValueError):
                return 0

        started = max((age(s) for s in states), default=0)  # every state changed at the latest when HA started

        def when(s: dict) -> str:
            a = age(s)
            return f"since HA started ({duration(started * 3600)} ago)" if started - a < 0.05 else duration(a * 3600)

        def down(s: dict) -> bool:
            dom = s["entity_id"].split(".", 1)[0]
            return s.get("state") == "unavailable" or (s.get("state") == "unknown" and dom not in UNKNOWN_IS_NORMAL)

        by_device: dict[str, list[dict]] = {}
        for s in states:
            dev = (inv.get(s["entity_id"]) or {}).get("device") or ""
            by_device.setdefault(dev, []).append(s)
        lines: list[str] = []
        offline, partly, loose = [], [], []
        for dev, ents in sorted(by_device.items()):
            bad = [s for s in ents if down(s) and age(s) >= hours]
            if not bad:
                continue
            row = inv.get(bad[0]["entity_id"]) or {}
            where = ", ".join(x for x in (row.get("platform"), row.get("area_id")) if x)
            oldest = max(bad, key=age)
            if not dev:
                loose += bad
            elif all(down(s) for s in ents) and any(s.get("state") == "unavailable" for s in ents):
                offline.append(f"  {dev}" + (f" ({where})" if where else "") + f": {len(ents)} entit{'y' if len(ents) == 1 else 'ies'}, {when(oldest)}")
            else:
                # on a device that is otherwise up, "unknown" mostly means no data yet: count only unavailable
                bad = [s for s in bad if s.get("state") == "unavailable"]
                if not bad:
                    continue
                ids = ", ".join(s["entity_id"] for s in bad[:3]) + (f" +{len(bad) - 3}" if len(bad) > 3 else "")
                partly.append((len(bad) / len(ents), f"  {dev}" + (f" ({where})" if where else "")
                               + f": {len(bad)} of {len(ents)} unavailable, {ids}"))
        if offline:
            lines += ["Devices offline (every entity down):"] + offline
        if partly:
            partly.sort(key=lambda x: -x[0])  # most of the device gone first
            shown = partly if show_all else partly[:PARTLY_SHOWN]
            lines += [f"Devices partly unavailable ({hours:g} h or longer, largest share first):"] + [x[1] for x in shown]
            if len(partly) > len(shown):
                lines.append(f"  +{len(partly) - len(shown)} more devices with a few unavailable entities (--all)")
        if loose:
            lines += [f"Entities without a device, down {hours:g} h or longer:"]
            lines += [f"  {s['entity_id']}  {s['state']}, {when(s)}" for s in sorted(loose, key=lambda s: s["entity_id"])]
        low = []
        for s in states:
            if s.get("attributes", {}).get("device_class") != "battery" or down(s):
                continue
            if inv and "diagnostic" not in ((inv.get(s["entity_id"]) or {}).get("flags") or "").split(","):
                continue  # a device's own battery is diagnostic; a home battery's charge or a forecast is not
            dom = s["entity_id"].split(".", 1)[0]
            if dom == "binary_sensor" and s.get("state") == "on":
                low.append(f"  {s['entity_id']}  low")
            elif dom == "sensor":
                try:
                    if float(s["state"]) < battery:
                        low.append(f"  {s['entity_id']}  {float(s['state']):g} %")
                except (TypeError, ValueError):
                    pass
        if low:
            lines += [f"Batteries below {battery} %:"] + sorted(low)
        autos = [s for s in states if s["entity_id"].startswith("automation.") and s.get("state") in ("off", "unavailable")]
        if autos:
            lines += ["Automations not running:"]
            lines += [f"  {s['entity_id']}  " + ("unavailable: its config is broken, see ha-wb logs" if s["state"] == "unavailable"
                                                  else f"turned off, {when(s)}")
                      + (f"  ({s['attributes']['friendly_name']})" if s.get("attributes", {}).get("friendly_name") else "")
                      for s in sorted(autos, key=lambda s: s["entity_id"])]
        if show_unknown:
            unk = [s for s in states if s.get("state") == "unknown" and s["entity_id"].split(".", 1)[0] in UNKNOWN_IS_NORMAL]
            if unk:
                lines += ["Unknown, often normal (buttons, events, notify ...):"]
                lines += [f"  {s['entity_id']}" for s in sorted(unk, key=lambda s: s["entity_id"])]
        if not lines:
            return f"Nothing down for {hours:g} h or longer, no battery below {battery} %, every automation on."
        if not inv:
            lines.append("(no inventory: run `ha-wb inventory` to group entities by device)")
        return "\n".join(lines)

    def _trace(self, eid: str, run_id: str) -> dict:
        return self.call("ha_get_automation_traces", automation_id=eid, run_id=run_id,
                         sections="trigger,conditions,actions,error")


def publish_dashboard(url_path: str, config: dict, title: str | None = None, icon: str | None = None,
                      templates=(), argv: list[str] | None = None) -> int:
    """Write a dashboard built by a generator script, through `ha-wb dashboard push` (lock, diff, write, mirror).

    Reads the generator's own options from argv (default sys.argv[1:]):
      --dry          diff against the mirror and check `templates` in HA, write nothing
      --force        write even if the dashboard changed in HA since the last mirror pull
      --screenshot   screenshots before and after, side by side   (--view V for another view)
      --json FILE    also save the config as JSON
    Returns the exit code: sys.exit(publish_dashboard(...)).
    """
    import argparse
    import subprocess
    import tempfile

    ap = argparse.ArgumentParser(description=f"Generator for {url_path}")
    ap.add_argument("--dry", action="store_true", help="diff against the mirror, check templates, write nothing")
    ap.add_argument("--force", action="store_true", help="write even if the dashboard changed in HA")
    ap.add_argument("--screenshot", action="store_true", help="screenshots before and after")
    ap.add_argument("--view", help="view for --screenshot")
    ap.add_argument("--json", metavar="FILE", help="also save the config as JSON")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.json:
        Path(a.json).write_text(json.dumps(config, ensure_ascii=False, indent=1))
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump({"config": config, "title": title, "icon": icon, "templates": list(templates)}, f, ensure_ascii=False)
    try:
        cmd = [str(Path(__file__).resolve().parent.parent / "bin" / "ha-wb"), "dashboard", "push", url_path, "--spec", f.name]
        cmd += [o for o, on in (("--dry", a.dry), ("--force", a.force), ("--screenshot", a.screenshot)) if on]
        cmd += ["--view", a.view] if a.view else []
        return subprocess.run(cmd).returncode
    finally:
        Path(f.name).unlink(missing_ok=True)


PARTLY_SHOWN = 8
# Domains whose state is "unknown" until something happens: not a sign of trouble.
UNKNOWN_IS_NORMAL = {"button", "input_button", "event", "notify", "tts", "stt", "scene", "conversation", "image",
                     "wake_word", "assist_satellite", "ai_task", "update", "device_tracker"}


# ---------- traces ----------

CONTAINERS = ("choose", "if", "repeat", "parallel", "sequence", "then", "else", "default")


def resolve(cfg, path: str):
    """The config node a trace path like action/0/choose/1/sequence/0 points to, or None."""
    node = cfg
    for tok in path.split("/"):
        if isinstance(node, list) and tok.isdigit() and int(tok) < len(node):
            node = node[int(tok)]
        elif isinstance(node, dict) and (tok in node or tok + "s" in node):
            node = node[tok] if tok in node else node[tok + "s"]
        else:
            return None
    return node


def short(v, n: int = 40) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 1] + "…"


def entities_of(node: dict) -> str:
    ids: list[str] = []
    for v in (node.get("entity_id"), (node.get("target") or {}).get("entity_id") if isinstance(node.get("target"), dict) else None,
              (node.get("data") or {}).get("entity_id") if isinstance(node.get("data"), dict) else None):
        ids += [v] if isinstance(v, str) else [x for x in v or [] if isinstance(x, str)]
    return ", ".join(ids[:2]) + (f" +{len(ids) - 2}" if len(ids) > 2 else "")


def describe_condition(c) -> str:
    if isinstance(c, str):
        return f"template {short(c)}"
    if not isinstance(c, dict):
        return "?"
    if c.get("alias"):
        return str(c["alias"])
    kind = c.get("condition") or ("state" if "state" in c else "?")
    parts = [str(kind)]
    if kind == "template":
        parts.append(short(c.get("value_template", "")))
    elif kind in ("and", "or", "not"):
        parts.append(f"({len(c.get('conditions') or [])} conditions)")
    elif kind == "time":
        parts += [f"{k} {c[k]}" for k in ("after", "before", "weekday") if c.get(k)]
    elif kind == "trigger":
        parts.append(f"id {c.get('id')}")
    else:
        ents = entities_of(c)
        if ents:
            parts.append(ents)
        if "state" in c:
            parts.append(f"= {short(c['state'], 20)}")
        if c.get("attribute"):
            parts.append(f"[{c['attribute']}]")
        if "above" in c:
            parts.append(f"> {c['above']}")
        if "below" in c:
            parts.append(f"< {c['below']}")
    return " ".join(parts)


def describe_step(node) -> str:
    if not isinstance(node, dict):
        return "?"
    if node.get("alias"):
        return str(node["alias"])
    svc = node.get("action") or node.get("service")
    if isinstance(svc, str):
        ents = entities_of(node)
        return short(svc, 50) + (f" {ents}" if ents else "")
    if "delay" in node:
        d = node["delay"]
        if isinstance(d, dict) and all(isinstance(v, (int, float)) for v in d.values()):
            secs = (d.get("days", 0) * 86400 + d.get("hours", 0) * 3600 + d.get("minutes", 0) * 60 + d.get("seconds", 0)
                    + d.get("milliseconds", 0) / 1000)
            return f"delay {duration(secs) if secs >= 1 else f'{secs:g}s'}"
        return f"delay {d if isinstance(d, (str, int, float)) else short(d, 30)}"
    for key, word in (("wait_template", "wait for template"), ("wait_for_trigger", "wait for trigger"),
                      ("stop", "stop"), ("event", "event"), ("scene", "scene")):
        if key in node:
            return word + ("" if key.startswith("wait") else f" {short(node[key], 40)}")
    if "condition" in node:
        return "condition " + describe_condition(node)
    if "variables" in node:
        return "set variables"
    if "sequence" in node and "conditions" in node:
        return "option"
    for key in CONTAINERS:
        if key in node:
            return key
    return short(node, 40)


def trace_time(d: dict) -> tuple[str, str]:
    ts = d.get("timestamp") or {}
    start = dt.datetime.fromisoformat(ts["start"]).astimezone() if ts.get("start") else None
    end = dt.datetime.fromisoformat(ts["finish"]).astimezone() if ts.get("finish") else None
    secs = (end - start).total_seconds() if start and end else 0
    return (start.strftime("%Y-%m-%d %H:%M:%S") if start else "?"), (f" ({duration(secs)})" if secs >= 1 else "")


def step_error(d: dict) -> str:
    if d.get("error"):
        return short(d["error"], 120)
    for s in d.get("action_trace") or []:
        if isinstance(s, dict) and (s.get("error") or (s.get("result") or {}).get("error")):
            return short(s.get("error") or s["result"]["error"], 120)
    return ""


def trace_line(d: dict, cfg: dict) -> str:
    """time  trigger  ->  outcome"""
    when, took = trace_time(d)
    trig = d.get("trigger")
    trig = trig.get("description") if isinstance(trig, dict) else trig
    execution = d.get("script_execution") or d.get("state") or "?"
    if execution == "failed_conditions":
        idx = next((int(c["path"].split("/")[1]) for c in d.get("condition_results") or []
                    if re.fullmatch(r"conditions?/\d+", c.get("path", "")) and not c.get("result")), None)
        conds = cfg.get("conditions", cfg.get("condition"))
        conds = conds if isinstance(conds, list) else [conds] if conds else []
        what = (f"condition {idx + 1}: {describe_condition(conds[idx])}" if idx is not None and idx < len(conds)
                else f"condition {idx + 1}" if idx is not None else "a condition")
        outcome = f"stopped at {what}"
    else:
        ran = []
        for s in d.get("action_trace") or []:
            node = resolve(cfg, s.get("path", ""))
            if isinstance(node, dict) and not any(k in node for k in CONTAINERS) and "variables" not in node:
                if "condition" in node and not (s.get("result") or {}).get("result", True):
                    ran.append("stopped at " + describe_step(node))
                elif "condition" not in node:
                    ran.append(describe_step(node))
            elif node is None and re.fullmatch(r"(action|sequence)/\d+", s.get("path", "")):
                ran.append(s["path"])
        outcome = ("ran " + "; ".join(ran[:5]) + (f"; +{len(ran) - 5} more" if len(ran) > 5 else "")) if ran else "ran nothing"
        if execution != "finished":
            outcome = f"{execution}: {outcome}"
        err = step_error(d)
        if err:
            outcome += f"  ERROR {err}"
    return f"{when}  {trig or '?'}  ->  {outcome}{took}"


def trace_detail(d: dict, cfg: dict) -> str:
    when, took = trace_time(d)
    trig = d.get("trigger") if isinstance(d.get("trigger"), dict) else {"description": d.get("trigger")}
    lines = [f"run {d.get('run_id')}  {when}{took}  {d.get('script_execution') or d.get('state')}",
             f"trigger  {trig.get('description') or '?'}"
             + (f"  ({trig.get('from_state')} -> {trig.get('to_state')})" if trig.get("to_state") is not None else "")]
    conds = [c for c in d.get("condition_results") or [] if re.fullmatch(r"conditions?/\d+", c.get("path", ""))]
    steps = d.get("action_trace") or []
    width = max([len(x.get("path", "")) for x in conds + steps] or [0]) + 2
    for c in conds:
        path = c.get("path", "")
        lines.append(f"  {path:<{width}}{describe_condition(resolve(cfg, path))}  -> {c.get('result')}")
    for s in steps:
        path, node = s.get("path", ""), resolve(cfg, s.get("path", ""))
        res = {k: v for k, v in (s.get("result") or {}).items() if k not in ("timestamp", "params")}
        if isinstance(node, dict) and isinstance(res.get("choice"), int):
            res["choice"] = f"option {res['choice'] + 1}"
        label = describe_step(node) if isinstance(node, dict) else describe_condition(node) if node is not None else ""
        lines.append(f"  {path:<{width}}{label}" + (f"  -> {short(res, 60)}" if res else ""))
    err = step_error(d)
    if err:
        lines.append(f"ERROR {err}")
    return "\n".join(lines)


# HA's own messages that name the integration they are about, logged by a platform or helper.
LOG_NAMES = [re.compile(r"^Updating ([a-z0-9_]+) [a-z_]+ took longer than the scheduled update interval"),
             re.compile(r"\bfrom integration ([a-z0-9_]+)\b"),
             re.compile(r"\bcustom integration '([a-z0-9_]+)'"),
             re.compile(r"\bused from ([a-z0-9_]+)\. It will be removed")]


def log_integration(e: dict) -> str:
    """Integration a log entry comes from: the source file's folder, an integration the message names, else the
    logger name."""
    msg = e.get("message")
    msg = " ".join(msg) if isinstance(msg, list) else str(msg or "")
    if str(e.get("name", "")).startswith("homeassistant.") and "custom_components/" not in str(e.get("source")):
        for rx in LOG_NAMES:
            m = rx.search(msg)
            if m:
                return m.group(1) + (" (custom)" if "custom integration" in m.group(0) else "")
    src = e.get("source")
    src = src[0] if isinstance(src, list) and src else src if isinstance(src, str) else ""
    m = re.search(r"(custom_components|components)/([a-z0-9_]+)/", src)
    if m:
        return m.group(2) + (" (custom)" if m.group(1) == "custom_components" else "")
    name = str(e.get("name") or "?")
    m = re.match(r"(homeassistant\.components|custom_components)\.([a-z0-9_]+)", name)
    if m:
        return m.group(2) + (" (custom)" if m.group(1) == "custom_components" else "")
    return name.split(".", 1)[0] if not name.startswith("homeassistant.") else name.removeprefix("homeassistant.")


def log_time(stamp) -> str:
    if not isinstance(stamp, (int, float)):
        return ""
    t = dt.datetime.fromtimestamp(stamp)
    return t.strftime("%H:%M" if t.date() == dt.date.today() else "%Y-%m-%d %H:%M")


def since(value: str, now: dt.datetime) -> dt.datetime:
    """'30m' or '30min', '12h', '2d', '1w' before now, or an ISO time (local time if it has no offset)."""
    m = re.fullmatch(r"\s*(\d+)\s*(m|min|h|d|w)\s*", value, re.IGNORECASE)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        return now - dt.timedelta(**{dict(m="minutes", min="minutes", h="hours", d="days", w="weeks")[unit]: n})
    try:
        t = dt.datetime.fromisoformat(value)
    except ValueError:
        raise SystemExit(f"Cannot read time {value!r}: use 30m, 6h, 2d, 1w or an ISO time like 2026-01-10T08:00")
    return t if t.tzinfo else t.astimezone()


def absolute(value: str) -> str:
    """A relative time as ISO time for ha-mcp, which reads '30m' as 30 months. Anything else is passed on."""
    if re.fullmatch(r"\s*\d+\s*(m|min|h|d|w)\s*", value, re.IGNORECASE):
        return since(value, dt.datetime.now(dt.timezone.utc)).isoformat()
    return value


def cause(x: dict) -> str:
    """Readable cause of a logbook entry from its context fields."""
    kind, ent, name = x.get("context_event_type"), x.get("context_entity_id"), x.get("context_name")
    label = f"{ent} ({name})" if ent and name else ent or name or ""
    if kind == "automation_triggered":
        return label + (f", {x['context_message']}" if x.get("context_message") else "")
    if kind == "script_started":
        return label
    if kind == "call_service":
        return f"service {x.get('context_domain')}.{x.get('context_service')}" + (
            f" by user {x['context_user_id'][:8]}" if x.get("context_user_id") else "")
    if x.get("context_user_id"):
        return f"user {x['context_user_id'][:8]} (UI or app)"
    if ent and "context_state" in x:
        return f"{ent} became {x['context_state']}"
    if ent:
        return label
    if x.get("message"):
        return x.get("source") or "automation"
    return "no HA context: the device, its integration or a remote"


def write_csv(path: str, header: list[str], rows: list[list]) -> str:
    import csv
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return f"{path}: {len(rows)} rows"


def duration(seconds: float) -> str:
    """Compact duration: 45s, 12m, 3h05m, 2d04h."""
    s = int(round(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h{s % 3600 // 60:02d}m"
    return f"{s // 86400}d{s % 86400 // 3600:02d}h"


def hour_set(spec: str) -> set[int]:
    """'10-14' or '6-9,17-20' -> hours of the day, inclusive."""
    hours: set[int] = set()
    for part in spec.split(","):
        a, _, b = part.strip().partition("-")
        lo, hi = int(a), int(b or a)
        if not (0 <= lo <= hi <= 23):
            raise SystemExit(f"--hours: {part!r} is not a range of hours 0-23")
        hours |= set(range(lo, hi + 1))
    return hours


STORAGE_HELPERS = ["input_boolean", "input_button", "input_datetime", "input_number",
                   "input_select", "input_text", "counter", "timer", "schedule"]
FLOW_HELPER_DOMAINS = {
    "template", "group", "utility_meter", "derivative", "min_max", "threshold", "integration", "statistics",
    "trend", "random", "filter", "tod", "generic_thermostat", "switch_as_x", "generic_hygrostat",
    "history_stats", "mold_indicator",
}


def storage_helpers(c: "Client", helper_type: str) -> list[dict]:
    """Helpers of one storage type as flat rows.

    ha-mcp 10 nests the whole entity registry entry under "entity". Only the two fields that older servers sent
    are taken from it: the rest (timestamps, internal ids) would show up as changes in every mirror.
    """
    rows = []
    for h in paginate(c, "ha_config_list_helpers", "helpers", helper_type=helper_type):
        h = dict(h)
        ent = h.pop("entity", None)
        for k in ("entity_id", "original_name"):
            if isinstance(ent, dict) and ent.get(k) is not None:
                h.setdefault(k, ent[k])
        rows.append(h)
    return rows


def paginate(c: "Client", tool: str, key: str, limit: int = 200, **args) -> list[dict]:
    """Collect all pages of an ha-mcp list tool that reports has_more/next_offset."""
    items, offset = [], 0
    while True:
        r = c.call(tool, limit=limit, offset=offset, **args)
        items += r.get(key, [])
        if not r.get("has_more"):
            return items
        offset = r.get("next_offset") or offset + limit


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="Short queries against ha-mcp")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("state", help="states, one line each")
    s.add_argument("entity", nargs="+")
    s.add_argument("--attrs", help="comma-separated attribute names")
    st = sub.add_parser("stats", help="long-term statistics per period, a column per entity")
    st.add_argument("entity", nargs="+")
    st.add_argument("--type", default="mean", choices=["mean", "min", "max", "sum", "state", "change"])
    st.add_argument("--start", default="7d")
    st.add_argument("--period", default="day", choices=["5minute", "hour", "day", "week", "month", "year"])
    st.add_argument("--hours", help="only these hours of the day, e.g. 10-14 or 6-9,17-20 (hour and 5minute periods)")
    st.add_argument("--compare", metavar="DATE", help="before and after this date: mean, min, max (counters: change)")
    st.add_argument("--days", type=float, help="with --compare: length of each side (default: time since the date, max 30)")
    h = sub.add_parser("history", help="state changes, one line each")
    h.add_argument("entity", nargs="+")
    h.add_argument("--start", default="24h", help="ISO time or relative: 30m, 6h, 2d (history keeps ~10 days)")
    h.add_argument("--end", help="ISO time, default now")
    h.add_argument("--summary", action="store_true", help="number of changes and time per state instead of lines")
    h.add_argument("--max", type=int, default=200, help="at most this many lines, the newest (default 200)")
    h.add_argument("--csv", help="write time, entity, state to this CSV file instead")
    w = sub.add_parser("why", help="state changes with their cause, from the logbook")
    w.add_argument("entity", nargs="+")
    w.add_argument("--start", default="24h", help="ISO time or relative: 30m, 6h, 2d")
    w.add_argument("--end", help="ISO time, default now")
    w.add_argument("--max", type=int, default=100, help="at most this many lines, the newest (default 100)")
    st.add_argument("--csv", help="write the table to this CSV file instead")
    tr = sub.add_parser("trace", help="last runs of an automation or script, one line each")
    tr.add_argument("entity", help="automation.<id> or script.<id>")
    tr.add_argument("--max", type=int, default=10, help="at most this many runs, the newest (default 10, HA keeps 5)")
    tr.add_argument("--run", help="this run step by step (run id from ha_get_automation_traces)")
    lg = sub.add_parser("logs", help="errors and warnings grouped by integration, with counts")
    lg.add_argument("--since", help="only entries that occurred since: 30m, 6h, 2d or an ISO time")
    lg.add_argument("--errors", action="store_true", help="only errors, no warnings")
    hl = sub.add_parser("health", help="devices offline, entities down, low batteries, automations not running")
    hl.add_argument("--hours", type=float, help="down for at least this long (default health_hours, 6)")
    hl.add_argument("--battery", type=int, help="battery threshold in percent (default health_battery, 20)")
    hl.add_argument("--unknown", action="store_true", help="also list entities whose 'unknown' is usually normal")
    hl.add_argument("--all", action="store_true", help="every partly unavailable device, not only the first 8")
    sub.add_parser("tools", help="list tool names")
    a = ap.parse_args()
    hours = hour_set(a.hours) if a.cmd == "stats" and a.hours else None
    c = Client()
    if a.cmd == "state":
        print(c.state(*a.entity, attrs=a.attrs.split(",") if a.attrs else None))
    elif a.cmd == "stats" and a.compare:
        print(c.compare(a.entity, a.compare, a.days, hours))
    elif a.cmd == "stats" and a.csv:
        table = c.stats_table(a.entity, a.type, a.start, a.period, hours)
        print(write_csv(a.csv, ["time", *a.entity],
                        [[t.isoformat(), *(v.get(e, "") for e in a.entity)] for t, v in sorted(table.items())]))
    elif a.cmd == "stats":
        print(c.stats(a.entity, a.type, a.start, a.period, hours) or "(no values)")
    elif a.cmd == "history" and a.csv:
        print(write_csv(a.csv, ["time", "entity", "state"],
                        [[t.isoformat(), e, s] for t, e, s in c.history_rows(a.entity, a.start, a.end)]))
    elif a.cmd == "history":
        print(c.history(a.entity, a.start, a.end, a.summary, a.max) or "(no changes)")
    elif a.cmd == "why":
        print(c.why(a.entity, a.start, a.end, a.max))
    elif a.cmd == "health":
        print(c.health(a.hours, a.battery, a.unknown, a.all))
    elif a.cmd == "logs":
        print(c.logs(a.since, a.errors))
    elif a.cmd == "trace":
        print(c.trace(a.entity, a.max, a.run))
    else:
        print("\n".join(sorted(t["name"] for t in c.list_tools())))


if __name__ == "__main__":
    main()

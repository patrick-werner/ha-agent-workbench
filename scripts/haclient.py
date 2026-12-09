#!/usr/bin/env python3
"""Minimal MCP client for ha-mcp over Streamable HTTP, standard library only.

Library use:
    from haclient import Client
    c = Client()
    c.call("ha_get_state", entity_id=["sun.sun"])
    c.write("ha_config_set_helper", ...)   # handles ha-mcp's strict best-practice mode

Command line, one line per result, much shorter than a chat tool call:
    python3 haclient.py state sensor.a sensor.b [--attrs x,y]
    python3 haclient.py stats sensor.a [sensor.b ...] [--type mean] [--start 7d] [--period day] [--hours 10-14]
    python3 haclient.py history sensor.a [sensor.b ...] [--start 24h] [--end T] [--summary] [--max 200]
    python3 haclient.py why light.a [--start 24h] [--max 100]   changes with their cause (logbook)
    python3 haclient.py tools                    list the server's tools

The server URL usually contains a secret and is never written to the project.
It is looked up in this order:
  1. environment variable HA_MCP_URL
  2. ~/.claude.json, mcpServers[<server_name>].url (also per project)
  3. ~/.codex/config.toml, [mcp_servers.<server_name>] url
server_name comes from .ha-workbench.toml (default "home-assistant").
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import wbconfig  # noqa: E402

PROTOCOL_VERSION = "2025-06-18"


def resolve_url(server_name: str | None = None) -> str:
    """URL of the ha-mcp server (HTTP transport only; a stdio setup has no URL)."""
    url = os.environ.get("HA_MCP_URL")
    if url:
        return url
    cfg = wbconfig.load(required=False)
    if server_name is None:
        server_name = cfg.server_name if cfg else "home-assistant"
    root = str(cfg.root) if cfg else os.getcwd()
    claude = Path.home() / ".claude.json"
    if claude.exists():
        data = json.loads(claude.read_text())
        projects = data.get("projects", {})
        # The current project first (or the nearest parent), then the user-level server, then any project.
        for path in sorted((p for p in projects if root == p or root.startswith(p.rstrip("/") + "/")), key=len, reverse=True):
            srv = projects[path].get("mcpServers", {}).get(server_name)
            if srv and srv.get("url"):
                return srv["url"]
        srv = data.get("mcpServers", {}).get(server_name)
        if srv and srv.get("url"):
            return srv["url"]
        for proj in projects.values():
            srv = proj.get("mcpServers", {}).get(server_name)
            if srv and srv.get("url"):
                return srv["url"]
    codex = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    if codex.exists():
        srv = tomllib.loads(codex.read_text()).get("mcp_servers", {}).get(server_name, {})
        if srv.get("url"):
            return srv["url"]
    raise SystemExit(f"No URL for MCP server '{server_name}'. Set HA_MCP_URL, or configure ha-mcp over HTTP in "
                     "Claude Code or Codex under that name (server_name in .ha-workbench.toml).")


class ToolError(RuntimeError):
    pass


class Client:
    def __init__(self, url: str | None = None, timeout: float = 120):
        self.url = url or resolve_url()
        self.timeout = timeout
        self.session_id: str | None = None
        self._id = 0
        self._bp: tuple[str, str | None] | None = None
        try:
            init = self._rpc("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                            "clientInfo": {"name": "ha-agent-workbench", "version": "1"}})
        except (urllib.error.URLError, TimeoutError) as e:
            raise SystemExit(f"Cannot reach the ha-mcp server: {getattr(e, 'reason', e)}. Is Home Assistant up?")
        self.server_info = init.get("serverInfo", {})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _post(self, payload: dict) -> list[dict]:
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

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        rid = self._id
        for m in self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}):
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
        Tools without those parameters (e.g. ha_call_service) are called plainly.
        """
        for refresh in (False, True):
            args = dict(kw, MandatoryBPS=False)
            key = self.best_practice_key(refresh)
            if key:
                args["BestPracticeKey"] = key
            try:
                r = self.call(tool, **args)
            except ToolError as e:
                msg = str(e)
                if "unknown parameter" in msg and ("MandatoryBPS" in msg or "BestPracticeKey" in msg):
                    r = self.call(tool, **kw)
                elif refresh or "BestPracticeKey" not in msg:
                    raise
                else:
                    continue
            return r.get("data", r) if isinstance(r, dict) else r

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

    def stats_table(self, ids: list[str], kind: str = "mean", start: str = "7d", period: str = "day",
                    hours: set[int] | None = None) -> dict[dt.datetime, dict[str, float]]:
        """{period start: {entity: value}} for stats() and CSV export."""
        r = self.call("ha_get_history", source="statistics", entity_ids=ids, start_time=start, period=period,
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
        r = self.call("ha_call_service", ws_command="logbook/get_events", data=data)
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
        kw: dict = {"start_time": start, "fields": ["entities"]}
        if end:
            kw["end_time"] = end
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
        kw: dict = {"start_time": start, "fields": ["entities"]}
        if end:
            kw["end_time"] = end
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


def since(value: str, now: dt.datetime) -> dt.datetime:
    """'30m' or '30min', '12h', '2d', '1w' before now, or an ISO time (local time if it has no offset).
    Same relative forms as `history` and `stats`, which hand them to ha-mcp."""
    m = re.fullmatch(r"\s*(\d+)\s*(m|min|h|d|w)\s*", value, re.IGNORECASE)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        return now - dt.timedelta(**{dict(m="minutes", min="minutes", h="hours", d="days", w="weeks")[unit]: n})
    try:
        t = dt.datetime.fromisoformat(value)
    except ValueError:
        raise SystemExit(f"Cannot read time {value!r}: use 30m, 6h, 2d, 1w or an ISO time like 2026-01-10T08:00")
    return t if t.tzinfo else t.astimezone()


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
    sub.add_parser("tools", help="list tool names")
    a = ap.parse_args()
    hours = hour_set(a.hours) if getattr(a, "hours", None) else None
    c = Client()
    if a.cmd == "state":
        print(c.state(*a.entity, attrs=a.attrs.split(",") if a.attrs else None))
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
    else:
        print("\n".join(sorted(t["name"] for t in c.list_tools())))


if __name__ == "__main__":
    main()

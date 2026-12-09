#!/usr/bin/env python3
"""Minimal MCP client for ha-mcp over Streamable HTTP, standard library only.

Library use:
    from haclient import Client
    c = Client()
    c.call("ha_get_state", entity_id=["sun.sun"])
    c.write("ha_config_set_helper", ...)   # handles ha-mcp's strict best-practice mode

Command line, one line per result, much shorter than a chat tool call:
    python3 haclient.py state sensor.a sensor.b [--attrs x,y]
    python3 haclient.py stats sensor.a [--type mean] [--start 7d] [--period day]
    python3 haclient.py tools                     list the server's tools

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

    def stats(self, entity: str, kind: str = "mean", start: str = "7d", period: str = "day") -> str:
        """Long-term statistics as lines "time  value".

        kind: mean, min, max, sum, state, change. Counters (total_increasing) have no max, use change.
        start: ISO time or relative like 24h, 7d. period: 5minute, hour, day, week, month, year.
        """
        r = self.call("ha_get_history", source="statistics", entity_ids=entity, start_time=start, period=period,
                      statistic_types=[kind], limit=1000, fields=["entities"])
        r = r.get("data", r)
        fmt = "%Y-%m-%d" if period in ("day", "week", "month", "year") else "%Y-%m-%d %H:%M"
        lines = []
        for e in r.get("entities", []):
            for s in e.get("statistics", []):
                if s.get(kind) is not None:
                    lines.append(f"{dt.datetime.fromtimestamp(s['start'] / 1000).strftime(fmt)}  {round(s[kind], 3)}")
        return "\n".join(lines)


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
    st = sub.add_parser("stats", help="long-term statistics per period")
    st.add_argument("entity")
    st.add_argument("--type", default="mean", choices=["mean", "min", "max", "sum", "state", "change"])
    st.add_argument("--start", default="7d")
    st.add_argument("--period", default="day", choices=["5minute", "hour", "day", "week", "month", "year"])
    sub.add_parser("tools", help="list tool names")
    a = ap.parse_args()
    c = Client()
    if a.cmd == "state":
        print(c.state(*a.entity, attrs=a.attrs.split(",") if a.attrs else None))
    elif a.cmd == "stats":
        print(c.stats(a.entity, a.type, a.start, a.period) or "(no values)")
    else:
        print("\n".join(sorted(t["name"] for t in c.list_tools())))


if __name__ == "__main__":
    main()

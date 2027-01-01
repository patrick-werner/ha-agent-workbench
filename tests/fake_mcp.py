"""Minimal fake ha-mcp server for tests: streamable HTTP or stdio, answers from a JSON file read on every request.

    python fake_mcp.py <port> <data.json>
    python fake_mcp.py --stdio <data.json>     one JSON-RPC message per line; pings the client once first,
                                               and exits on demand if FAKE_MCP_EXIT is set (tests the error path)

data.json keys: automations {id: config}, scripts {id: config}, dashboards {url_path: config},
helpers {type: [items]}, entities [{entity_id, ...}], areas [...], devices [...], states {...},
strict true (ha_call_service wants the best-practice key),
fail {tool: "error text"}  (that tool answers with isError), empty [domain...] (ha_search returns nothing),
statistics {entity: [{start: ms, mean: ...}]}, logbook [{entity_id, state, when, context_...}], history {entity: [{state, last_changed}]}, summaries {entity: {...}},
energy {energy_sources: [...], ...}, resources [{id, url, type, _content?}], zones [{...}],
hide [tool...] (left out of tools/list, like an older ha-mcp),
traces {entity_id: [{run_id, timestamp, state, execution, trigger, detail: {...}}]} newest first,
system_log [{name, message, level, source, timestamp, exception, count, first_occurred}].
ha_config_set_dashboard writes into dashboards (and dashboard_meta) of data.json; a config_hash that does not
match the stored config answers RESOURCE_LOCKED. ha_eval_template fails for templates containing "broken".
all_states [{entity_id, state, attributes, last_changed}] answers ws_command get_states.
"""

import hashlib
import json
import os
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

DATA = Path(sys.argv[2])
TOOLS = ["ha_search", "ha_config_get_automation", "ha_config_get_script", "ha_config_get_scene",
         "ha_config_get_dashboard", "ha_config_list_helpers", "ha_get_integration", "ha_get_overview",
         "ha_list_floors_areas", "ha_get_entity", "ha_get_device", "ha_call_service", "ha_config_get_label",
         "ha_get_app", "ha_get_state", "ha_get_history", "ha_manage_energy_prefs", "ha_config_list_dashboard_resources",
         "ha_get_zone", "ha_get_automation_traces", "ha_get_logs", "ha_config_set_dashboard", "ha_eval_template"]


def chash(cfg) -> str:
    return hashlib.sha1(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:16]


def tool(name: str, a: dict, d: dict):
    if name in d.get("fail", {}):
        return None, d["fail"][name]
    if name == "ha_get_skill_guide":
        return {"content": "Acknowledgment key (pass as BestPracticeKey): fake-key\n# Skill"}, None
    if name == "ha_call_service" and d.get("strict") and a.get("BestPracticeKey") != "fake-key":
        return None, "BPS_ACKNOWLEDGMENT_REQUIRED: pass the key as the BestPracticeKey argument"
    if name == "ha_call_service" and "MandatoryBPS" in a:
        return None, "`MandatoryBPS`: unknown parameter. Valid parameters: domain, data, ws_command, BestPracticeKey."
    ents = d.get("entities", [])
    if name == "ha_search":
        dom = a.get("domain_filter")
        if dom in d.get("empty", []):
            return {"entities": [], "entity_has_more": False}, None
        if "area" in a.get("result_fields", []):  # since ha-mcp 10
            return None, "VALIDATION_INVALID_PARAMETER: ha_mcp_tools/search: value must be one of ['area_id', ...]"
        rows = [e for e in ents if e["entity_id"].startswith(dom + ".")]
        rows += [{"entity_id": f"automation.{k}"} for k in d.get("automations", {}) if dom == "automation"]
        rows += [{"entity_id": f"script.{k}"} for k in d.get("scripts", {}) if dom == "script"]
        return {"entities": rows, "entity_has_more": False}, None
    if name == "ha_config_get_automation":
        key = (a.get("entity_id") or a.get("identifier", "")).split(".", 1)[1]
        if key not in d.get("automations", {}):
            return None, f"Automation {key} not found"
        return {"config": d["automations"][key], "config_hash": chash(d["automations"][key])}, None
    if name == "ha_config_get_script":
        key = a["script_id"].split(".", 1)[1]
        if key not in d.get("scripts", {}):
            return None, f"Script {key} not found"
        return {"config": d["scripts"][key], "config_hash": chash(d["scripts"][key])}, None
    if name == "ha_config_get_scene":
        return {"scenes": [], "has_more": False}, None
    if name == "ha_config_get_dashboard":
        if a.get("list_only"):
            return {"dashboards": [{"url_path": k} for k in d.get("dashboards", {})]}, None
        if a["url_path"] not in d.get("dashboards", {}):
            return None, "Dashboard not found"
        return {"config": d["dashboards"][a["url_path"]], "config_hash": chash(d["dashboards"][a["url_path"]])}, None
    if name == "ha_config_list_helpers":
        return {"helpers": d.get("helpers", {}).get(a["helper_type"], []), "has_more": False}, None
    if name == "ha_get_integration":
        return {"entries": [], "has_more": False}, None
    if name == "ha_get_overview":
        return {"system_info": {"version": "2026.12.0"},
                "domain_stats": {e["entity_id"].split(".")[0]: {} for e in ents}}, None
    if name == "ha_list_floors_areas":
        return {"floors": [{"floor_id": "ground", "name": "Ground", "areas": d.get("areas", [])}],
                "unassigned_areas": [], "orphaned_areas": []}, None
    if name == "ha_get_entity":
        return {"entity_entries": [{"entity_id": e["entity_id"], "platform": e.get("platform", "demo"),
                                    "area_id": e.get("area_id"), "device_class": e.get("device_class"),
                                    "device_id": e.get("device_id"), "unique_id": e["entity_id"],
                                    **{k: e[k] for k in ("hidden_by", "effective_area_id") if k in e}}
                                   for e in ents if e["entity_id"] in a["entity_id"]]}, None
    if name == "ha_get_device":
        return {"devices": d.get("devices", []), "has_more": False}, None
    if name == "ha_call_service" and a.get("ws_command") == "logbook/get_events":
        return {"result": [x for x in d.get("logbook", []) if x.get("entity_id") in a["data"]["entity_ids"]]}, None
    if name == "ha_call_service" and a.get("ws_command") == "get_states":
        return {"result": d.get("all_states", [])}, None
    if name == "ha_call_service" and a.get("ws_command") == "config/entity_registry/list":
        return {"result": d.get("registry", [])}, None
    if name == "ha_config_get_label":
        return {"labels": []}, None
    if name == "ha_get_app":
        return {"addons": []}, None
    if name == "ha_get_history":
        ids = [a["entity_ids"]] if isinstance(a["entity_ids"], str) else a["entity_ids"]
        if a.get("source") == "statistics":
            return {"entities": [{"entity_id": e, "statistics": d.get("statistics", {}).get(e, [])} for e in ids]}, None
        if a.get("summary"):
            return {"entities": [{"entity_id": e, "summary": d.get("summaries", {}).get(e, {})} for e in ids]}, None
        if len(ids) > 1 and a.get("offset"):
            return None, "offset needs a single entity"
        out = []
        for e in ids:
            rows, off, lim = d.get("history", {}).get(e, []), a.get("offset") or 0, a.get("limit") or 100
            more = off + lim < len(rows)
            out.append({"entity_id": e, "states": rows[off:off + lim], "has_more": more,
                        "next_offset": off + lim if more else None})
        return {"entities": out}, None
    if name == "ha_manage_energy_prefs":
        cfg = {"energy_sources": [], "device_consumption": [], "device_consumption_water": [], **d.get("energy", {})}
        return {"success": True, "mode": "get", "config": cfg, "config_hash": chash(cfg)}, None
    if name == "ha_config_list_dashboard_resources":
        rows = [r if a.get("include_content") else {k: v for k, v in r.items() if k != "_content"}
                for r in d.get("resources", [])]
        off, lim = a.get("offset") or 0, a.get("limit") or 100
        more = off + lim < len(rows)
        return {"resources": rows[off:off + lim], "has_more": more, "next_offset": off + lim if more else None,
                "resource_mode": "storage"}, None
    if name == "ha_get_zone":
        return {"success": True, "zones": d.get("zones", []), "count": len(d.get("zones", []))}, None
    if name == "ha_config_set_dashboard":
        dashes = d.setdefault("dashboards", {})
        url = a["url_path"]
        if url in dashes and a.get("config_hash") and a["config_hash"] != chash(dashes[url]):
            return None, "RESOURCE_LOCKED: the dashboard changed since it was read"
        action = "updated" if url in dashes else "created"
        dashes[url] = a["config"]
        if action == "created":
            d.setdefault("dashboard_meta", {})[url] = {k: a.get(k) for k in ("title", "icon")}
        DATA.write_text(json.dumps(d))
        return {"success": True, "action": action, "config_hash": chash(a["config"])}, None
    if name == "ha_eval_template":
        if "broken" in a["template"]:
            return {"success": False, "error": "TemplateSyntaxError: unexpected end of template"}, None
        return {"success": True, "result": "ok"}, None
    if name == "ha_get_logs" and a.get("source") == "system":
        rows = d.get("system_log", [])
        return {"entries": rows, "total_entries": len(rows), "returned_entries": len(rows)}, None
    if name == "ha_get_automation_traces":
        runs = d.get("traces", {}).get(a["automation_id"], [])
        if a.get("run_id"):
            run = next((t for t in runs if t["run_id"] == a["run_id"]), None)
            if not run:
                return None, "Trace not found"
            return {"run_id": run["run_id"], "timestamp": run["timestamp"], "state": run["state"],
                    "script_execution": run["execution"], **run.get("detail", {})}, None
        lim = a.get("limit") or 10
        return {"traces": [{k: t[k] for k in ("run_id", "timestamp", "state", "execution")} | {"trigger": t["detail"].get("trigger", {}).get("description")}
                           for t in runs[:lim]], "total_available": len(runs), "has_more": len(runs) > lim}, None
    if name == "ha_get_state":
        return {"data": {"states": {e: d.get("states", {}).get(e, {}) for e in a["entity_id"]}}}, None
    return {}, None


def answer(req: dict) -> dict | None:
    """JSON-RPC answer to a request; None for a notification."""
    if "id" not in req:
        return None
    d = json.loads(DATA.read_text())
    if req["method"] == "initialize":
        res = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "fake", "version": "9.9"}}
    elif req["method"] == "tools/list":
        res = {"tools": [{"name": n} for n in TOOLS if n not in d.get("hide", [])]}
    else:
        data, err = tool(req["params"]["name"], req["params"]["arguments"], d)
        res = ({"content": [{"type": "text", "text": err}], "isError": True} if err
               else {"content": [{"type": "text", "text": json.dumps(data)}]})
    return {"jsonrpc": "2.0", "id": req["id"], "result": res}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        out = answer(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        if out is None:
            self.send_response(202)
            self.end_headers()
            return
        body = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve_stdio() -> None:
    """Like ha-mcp over stdio: logs on stderr, a ping and a log notification before the first answer."""
    print("fake ha-mcp starting", file=sys.stderr, flush=True)
    if os.environ.get("FAKE_MCP_EXIT"):
        print(os.environ["FAKE_MCP_EXIT"], file=sys.stderr, flush=True)
        sys.exit(3)
    pinged = False
    for line in sys.stdin:
        req = json.loads(line)
        if "method" not in req:  # the client's answer to our ping
            continue
        if not pinged:
            pinged = True
            print(json.dumps({"jsonrpc": "2.0", "id": "srv-1", "method": "ping"}), flush=True)
            print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message",
                              "params": {"level": "info", "data": "hello"}}), flush=True)
        out = answer(req)
        if out is not None:
            print(json.dumps(out), flush=True)


class Server(HTTPServer):
    def server_bind(self):
        # HTTPServer looks up the host name here (socket.getfqdn), which takes seconds on some CI machines.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


if sys.argv[1] == "--stdio":
    serve_stdio()
else:
    Server(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()

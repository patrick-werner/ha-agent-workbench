"""Minimal fake ha-mcp server for tests: streamable HTTP, answers from a JSON file read on every request.

    python fake_mcp.py <port> <data.json>

data.json keys: automations {id: config}, scripts {id: config}, dashboards {url_path: config},
helpers {type: [items]}, entities [{entity_id, ...}], areas [...], devices [...], states {...},
fail {tool: "error text"}  (that tool answers with isError), empty [domain...] (ha_search returns nothing),
statistics {entity: [{start: ms, mean: ...}]}, logbook [{entity_id, state, when, context_...}], history {entity: [{state, last_changed}]}, summaries {entity: {...}}.
"""

import hashlib
import json
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

DATA = Path(sys.argv[2])
TOOLS = ["ha_search", "ha_config_get_automation", "ha_config_get_script", "ha_config_get_scene",
         "ha_config_get_dashboard", "ha_config_list_helpers", "ha_get_integration", "ha_get_overview",
         "ha_list_floors_areas", "ha_get_entity", "ha_get_device", "ha_call_service", "ha_config_get_label",
         "ha_get_app", "ha_get_state", "ha_get_history"]


def chash(cfg) -> str:
    return hashlib.sha1(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:16]


def tool(name: str, a: dict, d: dict):
    if name in d.get("fail", {}):
        return None, d["fail"][name]
    ents = d.get("entities", [])
    if name == "ha_search":
        dom = a.get("domain_filter")
        if dom in d.get("empty", []):
            return {"entities": [], "entity_has_more": False}, None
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
                                    "unique_id": e["entity_id"]} for e in ents if e["entity_id"] in a["entity_id"]]}, None
    if name == "ha_get_device":
        return {"devices": d.get("devices", []), "has_more": False}, None
    if name == "ha_call_service" and a.get("ws_command") == "logbook/get_events":
        return {"result": [x for x in d.get("logbook", []) if x.get("entity_id") in a["data"]["entity_ids"]]}, None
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
    if name == "ha_get_state":
        return {"data": {"states": {e: d.get("states", {}).get(e, {}) for e in a["entity_id"]}}}, None
    return {}, None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "id" not in req:
            self.send_response(202)
            self.end_headers()
            return
        d = json.loads(DATA.read_text())
        if req["method"] == "initialize":
            res = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "fake", "version": "9.9"}}
        elif req["method"] == "tools/list":
            res = {"tools": [{"name": n} for n in TOOLS]}
        else:
            data, err = tool(req["params"]["name"], req["params"]["arguments"], d)
            res = ({"content": [{"type": "text", "text": err}], "isError": True} if err
                   else {"content": [{"type": "text", "text": json.dumps(data)}]})
        body = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": res}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(HTTPServer):
    def server_bind(self):
        # HTTPServer looks up the host name here (socket.getfqdn), which takes seconds on some CI machines.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


Server(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()

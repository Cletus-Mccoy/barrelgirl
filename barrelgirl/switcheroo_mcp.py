#!/usr/bin/env python3
"""MCP tools for the bench calendar of the switcheroo (barrelgirl card 37).

usage: switcheroo_mcp.py --mode agent|planner [--listen HOST:PORT] [--api URL] [--token-file FILE]

A small MCP server (streamable HTTP with JSON responses, stateless, standard library only) next to switcheroo.py. It holds one role
token and turns tool calls into calls on the switcheroo API, so every rule stays in one place (bench_calendar.py behind the API):

  agent    slots_list, slot_current, slot_request, slot_cancel (an agent cancels only its own requests)
  planner  the same plus slot_book and slot_decline

Owner rule (2026-12-09): the planner (Agent Zero, a weekly task) proposes the bench week, the owner approves it in chat, and only then
the planner books. The gateway gives the agent server to the ops tool group and the planner server to the planner only.
Bind it to the tailnet address; the token never leaves this process and is never part of a tool result."""
import argparse, json, os, sys, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOL = "2025-03-26"
MAX_BODY = 64 * 1024

SLOT_FIELDS = {
    "start": {"type": "string", "description": "ISO 8601 start, for example 2026-12-10T23:00 (local time of the engine host without an offset)"},
    "end": {"type": "string", "description": "ISO 8601 end; a night ends by 06:30 the next morning"},
    "owner": {"type": "string", "description": "who the slot is for: your agent or session name, or the bench run's name"},
    "purpose": {"type": "string", "description": "what runs, for example: TensorFold trial, full bench standard"},
    "card": {"type": "string", "description": "the board card, for example BGL-31 (optional)"},
}

TOOLS = {
    "slots_list": {"description": "List the bench calendar of the GPU engine host: booked nights and open requests from a week ago on, with the rules "
                                  "(window, nights per owner per week). Read this before asking for a night.",
                   "schema": {"include_closed": {"type": "boolean", "description": "also list cancelled and declined slots"}}, "required": [],
                   "roles": ("agent", "planner")},
    "slot_current": {"description": "The booked bench slot running on the GPU engine host right now, or none. Check it before touching the engine.",
                     "schema": {}, "required": [], "roles": ("agent", "planner")},
    "slot_request": {"description": "Ask for a bench night on the GPU engine host. This is a wish, not a booking: the planner collects requests into the "
                                    "weekly proposal, the owner approves it in chat, then the planner books.",
                     "schema": SLOT_FIELDS, "required": ["start", "end", "owner", "purpose"], "roles": ("agent", "planner")},
    "slot_cancel": {"description": "Withdraw a slot by id. An agent can withdraw only its own open request (give owner as in the request); the planner "
                                   "can cancel any slot.",
                    "schema": {"id": {"type": "string", "description": "slot id, for example s1a2b3c4d"},
                               "owner": {"type": "string", "description": "the owner name of the request (agents)"}},
                    "required": ["id"], "roles": ("agent", "planner")},
    "slot_book": {"description": "Put a bench night on the calendar. Only after the owner approved the week in chat. Pass request to close the "
                                 "request this booking answers.",
                  "schema": dict(SLOT_FIELDS, request={"type": "string", "description": "id of the request this booking answers (optional)"}),
                  "required": ["start", "end", "owner", "purpose"], "roles": ("planner",)},
    "slot_decline": {"description": "Turn a bench night request down (for example when the owner did not approve it).",
                     "schema": {"id": {"type": "string", "description": "the request's slot id"}}, "required": ["id"], "roles": ("planner",)},
}
ROUTES = {"slots_list": ("GET", "/api/calendar"), "slot_current": ("GET", "/api/calendar/current"), "slot_request": ("POST", "/api/calendar/request"),
          "slot_cancel": ("POST", "/api/calendar/cancel"), "slot_book": ("POST", "/api/calendar/book"), "slot_decline": ("POST", "/api/calendar/decline")}


class Server:
    def __init__(self, mode, api, token):
        self.mode, self.api, self.token = mode, api.rstrip("/"), token
        self.tools = {n: t for n, t in TOOLS.items() if mode in t["roles"]}

    def listing(self):
        return [{"name": n, "description": t["description"],
                 "inputSchema": {"type": "object", "properties": t["schema"], "required": t["required"], "additionalProperties": False}}
                for n, t in self.tools.items()]

    def api_call(self, method, path, body=None):
        req = urllib.request.Request(self.api + path, data=None if body is None else json.dumps(body).encode(), method=method,
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"null")
            except ValueError:
                return e.code, {"error": "HTTP %d" % e.code}

    def call(self, name, args):
        if name not in self.tools:
            return True, {"error": "unknown tool %s" % name}
        if not isinstance(args, dict):
            return True, {"error": "arguments must be an object"}
        allowed = set(self.tools[name]["schema"])
        extra = set(args) - allowed
        if extra:
            return True, {"error": "unknown arguments: %s" % ", ".join(sorted(extra))}
        missing = [k for k in self.tools[name]["required"] if k not in args]
        if missing:
            return True, {"error": "missing arguments: %s" % ", ".join(missing)}
        method, path = ROUTES[name]
        if name == "slots_list" and args.get("include_closed"):
            path += "?closed=1"
        code, data = self.api_call(method, path, None if method == "GET" else args)
        return code >= 400, data

    def rpc(self, msg):
        """One JSON-RPC message -> response dict, or None for a notification."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
        if mid is None:
            return None   # notifications (initialized, cancelled) need no answer
        if method == "initialize":
            ver = params.get("protocolVersion") if isinstance(params.get("protocolVersion"), str) else PROTOCOL
            res = {"protocolVersion": ver, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "switcheroo-" + self.mode, "version": "1"},
                   "instructions": "Bench calendar of the GPU engine host. Agents request nights; the planner books them after the owner approved the week."}
        elif method == "ping":
            res = {}
        elif method == "tools/list":
            res = {"tools": self.listing()}
        elif method == "tools/call":
            err, data = self.call(params.get("name"), params.get("arguments") or {})
            res = {"content": [{"type": "text", "text": json.dumps(data, indent=1)}], "isError": bool(err)}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: %s" % method}}
        return {"jsonrpc": "2.0", "id": mid, "result": res}


def handler(srv):
    class H(BaseHTTPRequestHandler):
        server_version = "switcheroo-mcp"
        sys_version = ""

        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

        def send(self, code, data=None):
            body = b"" if data is None else json.dumps(data).encode()
            self.send_response(code)
            if data is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/healthz":
                return self.send(200, {"ok": True})
            self.send(405, {"error": "POST JSON-RPC to /mcp"})   # no server-initiated stream

        def do_DELETE(self):
            self.send(405, {"error": "stateless server, no session"})

        def do_POST(self):
            if self.path.split("?")[0].rstrip("/") != "/mcp":
                return self.send(404, {"error": "not found"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self.send(413, {"error": "body too large"})
            try:
                msg = json.loads(self.rfile.read(n) or b"null")
            except ValueError:
                return self.send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            try:
                if isinstance(msg, list):
                    out = [r for r in (srv.rpc(m) for m in msg) if r is not None]
                    return self.send(200, out) if out else self.send(202)
                r = srv.rpc(msg)
                return self.send(200, r) if r is not None else self.send(202)
            except Exception as exc:  # noqa: BLE001 - never crash the server on one call
                self.send(500, {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": type(exc).__name__}})
    return H


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", required=True, choices=["agent", "planner"])
    ap.add_argument("--listen", default=os.environ.get("SWITCHEROO_MCP_LISTEN", "127.0.0.1:8171"))
    ap.add_argument("--api", default=os.environ.get("SWITCHEROO_API", "http://127.0.0.1:8170"))
    ap.add_argument("--token-file", default=os.environ.get("SWITCHEROO_MCP_TOKEN_FILE", ""))
    a = ap.parse_args(argv)
    if os.geteuid() == 0:
        sys.exit("switcheroo_mcp.py must not run as root")
    token = open(a.token_file).read().strip() if a.token_file else ""
    if len(token) < 24:
        sys.exit("a role token of 24 characters at least is required (--token-file)")
    host, port = a.listen.rsplit(":", 1)
    ThreadingHTTPServer((host, int(port)), handler(Server(a.mode, a.api, token))).serve_forever()


if __name__ == "__main__":
    sys.exit(main())

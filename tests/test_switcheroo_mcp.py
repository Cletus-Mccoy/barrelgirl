#!/usr/bin/env python3
"""Tests for the switcheroo MCP server (card 37): the tools per role, JSON-RPC over HTTP, and that every rule stays in the API."""
import json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

ROLE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROLE / "barrelgirl"))
sys.path.insert(0, str(ROLE / "tests"))
import switcheroo  # noqa: E402
import switcheroo_mcp as sm  # noqa: E402
from test_switcheroo import site  # noqa: E402

OWNER, PLANNER, AGENT = "o" * 32, "p" * 32, "a" * 32


def serve(h):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


class Mcp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pol, _ = site(self.tmp.name)
        self.app = switcheroo.App(OWNER, os.path.join(self.tmp.name, "state"), pol, "http://127.0.0.1:1", [], PLANNER, AGENT)
        self.api, api_url = serve(switcheroo.handler(self.app))
        self.agent, self.agent_url = serve(sm.handler(sm.Server("agent", api_url, AGENT)))
        self.planner, self.planner_url = serve(sm.handler(sm.Server("planner", api_url, PLANNER)))
        night = (self.app.cal.nowdt() + timedelta(days=1)).replace(hour=23, minute=0, second=0, microsecond=0)
        self.slot = {"start": night.isoformat(), "end": (night + timedelta(hours=7)).isoformat(), "owner": "tensorfold", "purpose": "TensorFold trial"}

    def tearDown(self):
        for s in (self.api, self.agent, self.planner):
            s.shutdown(); s.server_close()
        self.tmp.cleanup()

    def rpc(self, url, method, params=None, mid=1):
        body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if mid is not None:
            body["id"] = mid
        req = urllib.request.Request(url + "/mcp", json.dumps(body).encode(), {"Content-Type": "application/json",
                                                                              "Accept": "application/json, text/event-stream"})
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)

    def tool(self, url, name, args):
        _, r = self.rpc(url, "tools/call", {"name": name, "arguments": args})
        res = r["result"]
        return res["isError"], json.loads(res["content"][0]["text"])

    def test_handshake(self):
        code, r = self.rpc(self.agent_url, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r["result"]["capabilities"])
        self.assertEqual(self.rpc(self.agent_url, "notifications/initialized", mid=None), (202, None))
        self.assertEqual(self.rpc(self.agent_url, "nope")[1]["error"]["code"], -32601)

    def test_tools_per_role(self):
        names = lambda u: {t["name"] for t in self.rpc(u, "tools/list")[1]["result"]["tools"]}
        self.assertEqual(names(self.agent_url), {"slots_list", "slot_current", "slot_request", "slot_cancel"})
        self.assertEqual(names(self.planner_url), set(sm.TOOLS))

    def test_agent_requests_planner_books(self):
        err, req = self.tool(self.agent_url, "slot_request", self.slot)
        self.assertFalse(err); self.assertEqual(req["state"], "requested")
        err, out = self.tool(self.agent_url, "slot_book", self.slot)
        self.assertTrue(err); self.assertIn("unknown tool", out["error"])
        err, b = self.tool(self.planner_url, "slot_book", dict(self.slot, request=req["id"]))
        self.assertFalse(err); self.assertEqual(b["state"], "booked")
        err, cal = self.tool(self.agent_url, "slots_list", {})
        self.assertEqual([s["state"] for s in cal["slots"]], ["booked"])

    def test_the_rules_come_from_the_api(self):
        self.tool(self.planner_url, "slot_book", self.slot)
        err, out = self.tool(self.planner_url, "slot_book", dict(self.slot, owner="other"))
        self.assertTrue(err); self.assertTrue(any("overlaps" in e for e in out["errors"]))

    def test_bad_arguments(self):
        self.assertIn("missing arguments", self.tool(self.agent_url, "slot_request", {"owner": "x"})[1]["error"])
        self.assertIn("unknown arguments", self.tool(self.agent_url, "slot_current", {"x": 1})[1]["error"])

    def test_no_token_in_results(self):
        _, r = self.rpc(self.planner_url, "tools/list")
        self.assertNotIn(PLANNER, json.dumps(r))
        _, cal = self.tool(self.planner_url, "slots_list", {})
        self.assertNotIn(PLANNER, json.dumps(cal))


if __name__ == "__main__":
    unittest.main(verbosity=1)

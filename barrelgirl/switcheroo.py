#!/usr/bin/env python3
"""Network side of the switcheroo (card 15): a small HTTP API next to the engine, without docker and without root.

usage: switcheroo.py [--listen HOST:PORT] [--token-file FILE] [--state-dir DIR] [--policy FILE] [--engine URL] [--origin URL]...

Every /api call needs "Authorization: Bearer TOKEN" (the token file is readable by this service only). The service has no docker
socket and cannot start anything: a swap or revert is written as one JSON file into STATE/spool, and switcheroo_exec.py (root, started by
a systemd path unit) checks it again against the site policy and does the work. Bind it to the tailnet address only.

  GET  /                        redirect to the switcheroo page next to the bench page (ORIGIN/switcheroo.html, from the first --origin)
  GET  /healthz                 ok (no token; for the unit and the proxy)
  GET  /api/status              engine (health, running and waiting requests, KV use, served model from the metrics), the active
                                switch (recipe, version, label, end time, unit state), whether another swap or hold runs, policy summary
  POST /api/check               {recipe}: the policy problems of a recipe (nothing is started)
  POST /api/swap                {recipe, version, hash, minutes, bench?, force?, note?}: queue a swap; returns {rid}
  POST /api/revert              {note?}: queue a revert of the active switch
  GET  /api/requests/RID        the outcome switcheroo_exec wrote (or queued while it has not run yet)
  GET  /api/log?rid=RID&lines=N the last lines of the swap log of RID (lines with key, token, secret or password dropped)
--origin (repeatable) allows those page origins to call the API from a browser (CORS); the token still decides."""
import argparse, hmac, json, os, re, secrets, subprocess, sys, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import swap_policy as sp  # noqa: E402
import switcheroo_exec as sx  # noqa: E402

MAX_BODY = 256 * 1024
SCRUB = re.compile(r"key|token|secret|password|authorization", re.I)


def metrics(engine):
    out = {"healthy": False, "running": None, "waiting": None, "kv_use": None, "model": None}
    try:
        out["healthy"] = urllib.request.urlopen(engine.rstrip("/") + "/health", timeout=4).status == 200
    except Exception:
        pass
    try:
        text = urllib.request.urlopen(engine.rstrip("/") + "/metrics", timeout=4).read().decode()
    except Exception:
        return out
    for line in text.splitlines():
        for name, key in (("vllm:num_requests_running{", "running"), ("vllm:num_requests_waiting{", "waiting"),
                          ("vllm:kv_cache_usage_perc{", "kv_use"), ("vllm:gpu_cache_usage_perc{", "kv_use")):
            if line.startswith(name):
                out[key] = (out[key] or 0) + float(line.rsplit(" ", 1)[1])
                m = re.search(r'model_name="([^"]+)"', line)
                if m:
                    out["model"] = m.group(1)
    return out


def unit_state(unit):
    p = subprocess.run(["systemctl", "show", "-p", "ActiveState", "--value", unit + ".service"], capture_output=True, text=True)
    return p.stdout.strip() or "unknown"


class App:
    def __init__(self, token, state_dir, policy, engine, origins=()):
        self.token, self.state, self.policy, self.engine, self.origins = token, state_dir, policy, engine, list(origins)
        os.makedirs(os.path.join(state_dir, "spool"), exist_ok=True)

    def read(self, *parts):
        try:
            with open(os.path.join(self.state, *parts)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def status(self):
        st = self.read("state.json")
        if st and st.get("unit"):
            st["unit_state"] = unit_state(st["unit"])
            st["live"] = st["unit_state"] in ("active", "activating")
            st["seconds_left"] = max(0, st.get("ends_epoch", 0) - int(time.time())) if st["live"] else 0
            if not st["live"] and st.get("state") == "running":
                st["state"] = "ended"   # the revert timer stopped the unit; state.json (root's file) still says running (card 36)
        p = self.policy
        return {"engine": metrics(self.engine), "switch": st, "other_swap_running": sx.other_swap_running(),
                "pending": len([f for f in os.listdir(os.path.join(self.state, "spool")) if f.endswith(".json")]),
                "policy": {"host": p["host"], "images": p["images"], "launches": p["launches"], "max_minutes": p["max_minutes"],
                           "min_minutes": p["min_minutes"]}}

    def queue(self, req):
        if any(f.endswith(".json") for f in os.listdir(os.path.join(self.state, "spool"))):
            return 409, {"error": "a request is still queued; wait for it"}
        rid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        path = os.path.join(self.state, "spool", rid + ".json")
        tmp = os.path.join(self.state, "spool", "." + rid + ".tmp")
        with open(tmp, "w") as f:
            json.dump(req, f)
        os.replace(tmp, path)     # the path unit fires on the rename, so the executor never sees half a file
        return 202, {"rid": rid, "state": "queued"}

    def post(self, path, body):
        if path == "/api/check":
            r = body.get("recipe") if isinstance(body, dict) else None
            if not isinstance(r, dict):
                return 400, {"error": "send {recipe}"}
            errs = sp.check(r, self.policy, check_weights=False)   # weight folders may be closed to this user; switcheroo_exec checks them as root
            return 200, {"ok": not errs, "errors": errs}
        if path in ("/api/swap", "/api/revert"):
            if not isinstance(body, dict):
                return 400, {"error": "send a JSON object"}
            req = dict(body, action=path.rsplit("/", 1)[1])
            errs = sp.check_request(req, self.policy, check_weights=False)   # the root side checks the weights
            if errs:
                return 422, {"error": "refused by policy", "errors": errs}
            return self.queue(req)
        return 404, {"error": "not found"}

    def get(self, path, query):
        if path == "/api/status":
            return 200, self.status()
        if path.startswith("/api/requests/"):
            rid = path.rsplit("/", 1)[1]
            if not sx.RID.match(rid):
                return 400, {"error": "bad request id"}
            r = self.read("results", rid + ".json")
            if r:
                return 200, r
            queued = os.path.exists(os.path.join(self.state, "spool", rid + ".json"))
            return (200, {"rid": rid, "state": "queued"}) if queued else (404, {"error": "unknown request"})
        if path == "/api/log":
            rid = (query.get("rid") or [""])[0]
            if not sx.RID.match(rid):
                return 400, {"error": "bad request id"}
            try:
                n = max(1, min(400, int((query.get("lines") or ["80"])[0])))
            except ValueError:
                n = 80
            try:
                with open(os.path.join(self.state, "logs", rid + ".log"), errors="replace") as f:
                    lines = f.read().splitlines()[-n * 2:]
            except OSError:
                return 404, {"error": "no log"}
            return 200, {"rid": rid, "lines": [l for l in lines if not SCRUB.search(l)][-n:]}
        return 404, {"error": "not found"}


def handler(app):
    class H(BaseHTTPRequestHandler):
        server_version = "switcheroo"
        sys_version = ""

        def log_message(self, fmt, *args):   # path and status only; never headers
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

        def cors(self):
            origin = self.headers.get("Origin", "")
            if origin and origin in app.origins:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

        def reply(self, code, data):
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.cors()
            self.end_headers()
            self.wfile.write(body)

        def authed(self):
            got = self.headers.get("Authorization", "")
            return bool(app.token) and hmac.compare_digest(got.encode(), ("Bearer " + app.token).encode())

        def do_OPTIONS(self):
            self.send_response(204)
            self.cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/healthz":
                return self.reply(200, {"ok": True})
            if u.path == "/" and app.origins:   # the page lives next to the bench page (switcheroo.html); a tile or bookmark lands here
                self.send_response(302)
                self.send_header("Location", app.origins[0].rstrip("/") + "/switcheroo.html")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not self.authed():
                return self.reply(401, {"error": "token required"})
            try:
                self.reply(*app.get(u.path, parse_qs(u.query)))
            except Exception as exc:
                self.reply(500, {"error": type(exc).__name__})

        def do_POST(self):
            if not self.authed():
                return self.reply(401, {"error": "token required"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self.reply(413, {"error": "body too large"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self.reply(400, {"error": "body is not JSON"})
            try:
                self.reply(*app.post(urlparse(self.path).path, body))
            except Exception as exc:
                self.reply(500, {"error": type(exc).__name__})
    return H


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--listen", default=os.environ.get("SWITCHEROO_LISTEN", "127.0.0.1:8170"))
    ap.add_argument("--token-file", default=os.environ.get("SWITCHEROO_TOKEN_FILE", "/etc/switcheroo/token"))
    ap.add_argument("--state-dir", default=os.environ.get("SWITCHEROO_STATE_DIR", "/var/lib/switcheroo"))
    ap.add_argument("--policy", default=os.environ.get("SWITCHEROO_POLICY", "/etc/switcheroo/policy.json"))
    ap.add_argument("--engine", default=os.environ.get("SWITCHEROO_ENGINE", "http://127.0.0.1:8000"))
    ap.add_argument("--origin", action="append", default=[o for o in os.environ.get("SWITCHEROO_ORIGINS", "").split() if o])
    a = ap.parse_args(argv)
    if os.geteuid() == 0:
        sys.exit("switcheroo.py must not run as root; switcheroo_exec.py is the root side")
    token = open(a.token_file).read().strip()
    if len(token) < 24:
        sys.exit("token in %s is too short (24 characters at least)" % a.token_file)
    host, port = a.listen.rsplit(":", 1)
    app = App(token, a.state_dir, sp.load(a.policy), a.engine, a.origin)
    ThreadingHTTPServer((host, int(port)), handler(app)).serve_forever()


if __name__ == "__main__":
    sys.exit(main())

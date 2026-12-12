#!/usr/bin/env python3
"""Network side of the switcheroo (card 15): a small HTTP API next to the engine, without docker and without root.

usage: switcheroo.py [--listen HOST:PORT] [--token-file FILE] [--planner-token-file FILE] [--agent-token-file FILE]
                     [--bench-token-file FILE] [--state-dir DIR]
                     [--policy FILE] [--engine URL] [--origin URL]...

Every /api call needs "Authorization: Bearer TOKEN" (the token files are readable by this service only). Three tokens, three roles:
  owner    --token-file: everything below
  planner  --planner-token-file (optional): the bench calendar (book, cancel, decline) and the reads; no swaps
  agent    --agent-token-file (optional): the reads, request a slot, cancel its own requests
  bench    --bench-token-file (optional, card 35): the bench executor of a scheduled bench night; only the /api/bench calls below
           and /api/status. The service has no docker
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
Bench calendar (bench_calendar.py, card 34): the planner books a night only after the owner approved the week in chat.
  GET  /api/calendar[?closed=1]  slots from a week ago on (with closed ones on request), and the calendar rules     (every role)
  GET  /api/calendar/current     the booked slot running now, or null                                              (every role)
  GET  /api/calendar.ics         booked slots as iCalendar                                                         (every role)
  POST /api/calendar/request     {start, end, owner, purpose, card?}: a wish for a slot                            (every role)
  POST /api/calendar/book        {start, end, owner, purpose, card?, request?}: put a slot on the calendar         (planner, owner)
  POST /api/calendar/cancel      {id, owner?}: withdraw; an agent only its own request (owner = its name)          (every role)
  POST /api/calendar/decline     {id}: turn a request down                                                         (planner, owner)
A swap that reaches into a booked slot is refused unless it names that slot (slot) and ends by the slot's end; the root side checks again.
Bench night (bench_remote.py, card 35): the bench executor holds the engine for one entry of a scheduled job.    (bench, owner)
  GET  /api/bench/status         hold and step states (STATE/bench/*.json, unit states), the engine metrics, other swaps running
  GET  /api/bench/log?what=W     the last lines of the hold or a step log (W: hold, ladder2, ladder1, stamp, export; secrets dropped)
  POST /api/bench/hold           {recipe, label, real, slot, minutes}: a hold of a store recipe inside the named booked slot
  POST /api/bench/release        {label}: stop the hold (production comes back) and any step
  POST /api/bench/step           {step, label, real?, served?}: ladder2, ladder1, stamp (hold running) or export
  POST /api/bench/finish         {}: the night is over (leftover steps stopped, reboot hold removed)
  GET  /api/bench/export/L.json  the folders in the export of label L; GET /api/bench/export/L.tgz the archive itself
  GET  /api/requests/RID         also for the bench token, for its own bench requests
With a window scheduler as calendar (policy calendar.scheduler, card 39) the reads come from the scheduler, the writes and the .ics feed
answer 410 (they belong to the scheduler), and a swap is refused when the scheduler does not answer.
--origin (repeatable) allows those page origins to call the API from a browser (CORS); the token still decides."""
import argparse, hmac, json, os, re, secrets, subprocess, sys, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_calendar as bc  # noqa: E402
import bench_remote as bx  # noqa: E402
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


OWNER, PLANNER, AGENT, BENCH = "owner", "planner", "agent", "bench"
EXPORT = re.compile(r"/api/bench/export/([A-Za-z0-9][A-Za-z0-9._-]{0,100})\.(json|tgz)\Z")


class App:
    def __init__(self, token, state_dir, policy, engine, origins=(), planner_token="", agent_token="", bench_token=""):
        self.token, self.state, self.policy, self.engine, self.origins = token, state_dir, policy, engine, list(origins)
        self.tokens = {r: t for r, t in ((OWNER, token), (PLANNER, planner_token), (AGENT, agent_token), (BENCH, bench_token)) if t}
        os.makedirs(os.path.join(state_dir, "spool"), exist_ok=True)
        self.cal = bc.open_calendar(state_dir, policy)

    def role(self, header):
        got = (header or "").encode()
        for r, t in self.tokens.items():   # compare against every token, so the time taken does not tell which one matched
            if hmac.compare_digest(got, ("Bearer " + t).encode()):
                return r
        return None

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
        return {"engine": metrics(self.engine), "switch": st, "other_swap_running": sx.other_swap_running(), "slot": self.cal.current(),
                "pending": len([f for f in os.listdir(os.path.join(self.state, "spool")) if f.endswith(".json")]),
                "policy": {"host": p["host"], "images": p["images"], "launches": p["launches"], "max_minutes": p["max_minutes"],
                           "min_minutes": p["min_minutes"]}}

    def bench_status(self):
        """Hold and step states for the bench executor: the status files bench_remote.py writes, with the unit states."""
        hold = bx.read_status(self.state, "hold") or {"state": "none"}
        hold["unit_state"] = unit_state(bx.HOLD_UNIT)
        hold["live"] = hold["unit_state"] in ("active", "activating", "deactivating")
        if not hold["live"] and hold.get("state") in ("starting", "idle-wait", "swapping", "ready"):
            hold["state"] = "gone"   # the unit is over (released, timed out or died) but never wrote its end
        steps = {}
        for s in bx.STEPS:
            st = bx.read_status(self.state, s) or {"state": "none"}
            st["unit_state"] = unit_state(bx.STEP_UNIT % s)
            if st.get("state") in ("starting", "running") and st["unit_state"] not in ("active", "activating"):
                st["state"] = "failed"
                st["note"] = st.get("note") or "the unit ended without a result"
            steps[s] = st
        sw = self.read("state.json") or {}
        trial = bool(sw.get("unit")) and unit_state(sw["unit"]) in ("active", "activating")
        return {"hold": hold, "steps": steps, "engine": metrics(self.engine), "other_swap_running": sx.other_swap_running(),
                "trial_running": trial, "pending": len([f for f in os.listdir(os.path.join(self.state, "spool")) if f.endswith(".json")])}

    def bench_post(self, path, body):
        if not isinstance(body, dict):
            return 400, {"error": "send a JSON object"}
        action = {"/api/bench/hold": "bench-hold", "/api/bench/release": "bench-release", "/api/bench/step": "bench-step",
                  "/api/bench/finish": "bench-finish"}.get(path)
        if not action:
            return 404, {"error": "not found"}
        req = dict(body, action=action)
        errs = bx.check_request(req)
        if errs:
            return 422, {"error": "refused", "errors": errs}
        if action == "bench-hold":
            start = self.cal.nowdt()
            clash = self.cal.slot_conflict(start, start + bc.timedelta(minutes=req["minutes"]), req["slot"])
            if clash:
                return 409, {"error": "refused by the calendar", "errors": [clash]}
        return self.queue(req)

    def bench_get(self, path, query):
        if path == "/api/bench/status":
            return 200, self.bench_status()
        if path == "/api/bench/log":
            what = (query.get("what") or ["hold"])[0]
            if what not in ("hold",) + bx.STEPS:
                return 400, {"error": "what is hold or a step"}
            try:
                n = max(1, min(200, int((query.get("lines") or ["40"])[0])))
            except ValueError:
                n = 40
            return 200, {"what": what, "lines": bx.log_tail(self.state, what, n)}
        m = EXPORT.match(path)
        if m:
            base = os.path.join(bx.bench_dir(self.state), "export", m.group(1))
            if m.group(2) == "json":
                d = self.read("bench", "export", m.group(1) + ".json")
                return (200, d) if d else (404, {"error": "no export for that label"})
            try:
                fd = os.open(base + ".tgz", os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as f:
                    return 200, f.read()
            except OSError:
                return 404, {"error": "no export for that label"}
        return 404, {"error": "not found"}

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

    def calendar_post(self, path, body, role):
        if self.cal.remote:
            return 410, {"error": "the bench calendar lives in the window scheduler (%s, resource %s): request, book and cancel there" % (
                self.cal.url, self.cal.resource)}
        if path == "/api/calendar/request":
            # a request never closes another one: only a booking answers a request
            errs, slot = self.cal.add({k: v for k, v in body.items() if k != "request"} if isinstance(body, dict) else body, "requested", role)
        elif path == "/api/calendar/book":
            if role == AGENT:
                return 403, {"error": "only the planner or the owner books; send a request"}
            errs, slot = self.cal.add(body, "booked", role)
        elif path in ("/api/calendar/cancel", "/api/calendar/decline"):
            if not isinstance(body, dict):
                return 400, {"error": "send {id}"}
            if path.endswith("decline") and role == AGENT:
                return 403, {"error": "only the planner or the owner declines"}
            errs, slot = self.cal.close(body.get("id"), "declined" if path.endswith("decline") else "cancelled", body.get("owner"), role != AGENT)
        else:
            return 404, {"error": "not found"}
        if errs:
            return 422, {"error": "refused by the calendar", "errors": errs}
        return 200, slot

    def post(self, path, body, role=OWNER):
        if path.startswith("/api/bench/"):
            if role not in (OWNER, BENCH):
                return 403, {"error": "the bench calls take the bench token"}
            return self.bench_post(path, body)
        if role == BENCH:
            return 403, {"error": "the bench token may use the bench calls only"}
        if path.startswith("/api/calendar/"):
            return self.calendar_post(path, body, role)
        if role != OWNER:
            return 403, {"error": "this token may use the calendar only"}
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
            if req["action"] == "swap":
                start = self.cal.nowdt()
                clash = self.cal.slot_conflict(start, start + bc.timedelta(minutes=req["minutes"]), req.get("slot"))
                if clash:
                    return 409, {"error": "refused by the calendar", "errors": [clash]}
            return self.queue(req)
        return 404, {"error": "not found"}

    def get(self, path, query, role=OWNER):
        if path.startswith("/api/bench/"):
            if role not in (OWNER, BENCH):
                return 403, {"error": "the bench calls take the bench token"}
            return self.bench_get(path, query)
        if role == BENCH and path.startswith("/api/requests/"):
            rid = path.rsplit("/", 1)[1]
            r = self.read("results", rid + ".json") if sx.RID.match(rid) else None
            if r and str(r.get("action", "")).startswith("bench-"):
                return 200, r
            queued = sx.RID.match(rid) and os.path.exists(os.path.join(self.state, "spool", rid + ".json"))
            return (200, {"rid": rid, "state": "queued"}) if queued else (404, {"error": "unknown request"})
        if role == BENCH and path != "/api/status":
            return 403, {"error": "the bench token may use the bench calls only"}
        if path == "/api/calendar":
            closed = (query.get("closed") or ["0"])[0] == "1"
            if self.cal.remote:
                try:
                    slots = self.cal.listing(include_closed=closed)
                except bc.SchedulerError as e:
                    return 502, {"error": str(e)}
                return 200, {"slots": slots, "rules": self.cal.describe(), "now": bc.iso(self.cal.nowdt()), "readonly": True}
            return 200, {"slots": self.cal.listing(include_closed=closed), "rules": self.cal.rules, "now": bc.iso(self.cal.nowdt())}
        if path == "/api/calendar/current":
            return 200, {"slot": self.cal.current()}
        if path == "/api/status":
            return 200, self.status()
        if role != OWNER:
            return 403, {"error": "this token may use the calendar and the status only"}
        if path.startswith("/api/requests/"):
            rid = path.rsplit("/", 1)[1]
            if not sx.RID.match(rid):
                return 400, {"error": "bad request id"}
            r = self.read("results", rid + ".json")
            if r:
                if r.get("state") == "started" and r.get("unit") and unit_state(r["unit"]) not in ("active", "activating"):
                    r["state"] = "ended"   # the result is written when the unit starts; once it is gone the switch is over (card 32)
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

        def reply(self, code, data, ctype="application/json"):
            if isinstance(data, bytes):
                ctype = "application/gzip"
            body = data if isinstance(data, bytes) else data.encode() if isinstance(data, str) else json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.cors()
            self.end_headers()
            self.wfile.write(body)

        def authed(self):
            return app.role(self.headers.get("Authorization", ""))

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
            role = self.authed()
            if not role:
                return self.reply(401, {"error": "token required"})
            if u.path == "/api/calendar.ics":
                if app.cal.remote:
                    return self.reply(410, {"error": "the bench calendar lives in the window scheduler; use its feed /ical/%s.ics" % app.cal.resource})
                return self.reply(200, bc.ics(app.cal.listing(days_back=30), app.policy.get("host", "")), "text/calendar; charset=utf-8")
            try:
                self.reply(*app.get(u.path, parse_qs(u.query), role))
            except Exception as exc:
                self.reply(500, {"error": type(exc).__name__})

        def do_POST(self):
            role = self.authed()
            if not role:
                return self.reply(401, {"error": "token required"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self.reply(413, {"error": "body too large"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self.reply(400, {"error": "body is not JSON"})
            try:
                self.reply(*app.post(urlparse(self.path).path, body, role))
            except Exception as exc:
                self.reply(500, {"error": type(exc).__name__})
    return H


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--listen", default=os.environ.get("SWITCHEROO_LISTEN", "127.0.0.1:8170"))
    ap.add_argument("--token-file", default=os.environ.get("SWITCHEROO_TOKEN_FILE", "/etc/switcheroo/token"))
    ap.add_argument("--planner-token-file", default=os.environ.get("SWITCHEROO_PLANNER_TOKEN_FILE", ""))
    ap.add_argument("--agent-token-file", default=os.environ.get("SWITCHEROO_AGENT_TOKEN_FILE", ""))
    ap.add_argument("--bench-token-file", default=os.environ.get("SWITCHEROO_BENCH_TOKEN_FILE", ""))
    ap.add_argument("--state-dir", default=os.environ.get("SWITCHEROO_STATE_DIR", "/var/lib/switcheroo"))
    ap.add_argument("--policy", default=os.environ.get("SWITCHEROO_POLICY", "/etc/switcheroo/policy.json"))
    ap.add_argument("--engine", default=os.environ.get("SWITCHEROO_ENGINE", "http://127.0.0.1:8000"))
    ap.add_argument("--origin", action="append", default=[o for o in os.environ.get("SWITCHEROO_ORIGINS", "").split() if o])
    a = ap.parse_args(argv)
    if os.geteuid() == 0:
        sys.exit("switcheroo.py must not run as root; switcheroo_exec.py is the root side")
    def read_token(path, required):
        if not path or (not required and not os.path.exists(path)):
            return ""
        t = open(path).read().strip()
        if len(t) < 24:
            sys.exit("token in %s is too short (24 characters at least)" % path)
        return t
    token = read_token(a.token_file, True)
    others = [read_token(a.planner_token_file, False), read_token(a.agent_token_file, False), read_token(a.bench_token_file, False)]
    if len({token, *[t for t in others if t]}) != 1 + len([t for t in others if t]):
        sys.exit("the owner, planner, agent and bench tokens must differ")
    host, port = a.listen.rsplit(":", 1)
    app = App(token, a.state_dir, sp.load(a.policy), a.engine, a.origin, *others)
    ThreadingHTTPServer((host, int(port)), handler(app)).serve_forever()


if __name__ == "__main__":
    sys.exit(main())

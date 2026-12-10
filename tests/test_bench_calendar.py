#!/usr/bin/env python3
"""Tests for the bench calendar (card 34): the rules, the roles of the API and the swap refusal inside a booked slot."""
import json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROLE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROLE / "barrelgirl"))
sys.path.insert(0, str(ROLE / "tests"))
import bench_calendar as bc  # noqa: E402
import bench_recipe as br  # noqa: E402
import switcheroo  # noqa: E402
import switcheroo_exec as sx  # noqa: E402
from test_switcheroo import FakeRunner, site  # noqa: E402

# a fixed "now": Monday 2026-12-07 12:00 local; nights start at 23:00
NOW = datetime(2026, 12, 7, 12, 0).astimezone()


def night(day_offset, h0=23, m0=0, hours=7.5):
    s = (NOW + timedelta(days=day_offset)).replace(hour=h0, minute=m0)
    return s.isoformat(), (s + timedelta(hours=hours)).isoformat()


class Rules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cal = bc.Calendar(os.path.join(self.tmp.name, "calendar.json"), {"calendar": {"max_nights_per_owner_week": 2}}, now=NOW.timestamp)

    def tearDown(self):
        self.tmp.cleanup()

    def slot(self, day, state="booked", owner="tensorfold", **kw):
        s, e = night(day, **kw)
        return self.cal.add({"start": s, "end": e, "owner": owner, "purpose": "trial"}, state, "planner")

    def test_a_night_fits_the_window(self):
        errs, s = self.slot(0)
        self.assertEqual(errs, []); self.assertEqual(s["state"], "booked")

    def test_outside_the_window(self):
        self.assertIn("a slot must fit in the window 23:00 to 06:30", self.slot(0, h0=14, hours=2)[0])
        self.assertIn("a slot must fit in the window 23:00 to 06:30", self.slot(0, hours=8)[0])   # runs past 06:30

    def test_booked_slots_never_overlap(self):
        self.slot(0)
        errs, _ = self.slot(0, owner="other", h0=23, m0=30, hours=2)
        self.assertTrue(any("overlaps booked slot" in e for e in errs))

    def test_requests_may_overlap_each_other_not_a_booking(self):
        self.assertEqual(self.slot(1, "requested", owner="a")[0], [])
        self.assertEqual(self.slot(1, "requested", owner="b")[0], [])
        self.slot(2)
        self.assertTrue(any("overlaps" in e for e in self.slot(2, "requested", owner="c")[0]))

    def test_nights_per_owner_week(self):
        self.slot(0); self.slot(1)
        self.assertTrue(any("most is 2" in e for e in self.slot(2)[0]))
        self.assertEqual(self.slot(2, owner="someone else")[0], [])

    def test_past_and_short(self):
        self.assertIn("start is in the past", self.slot(-2)[0])
        self.assertIn("a slot lasts at least 30 minutes", self.slot(0, hours=0.25)[0])

    def test_booking_closes_the_request_it_answers(self):
        _, r = self.slot(3, "requested")
        s, e = night(3)
        errs, b = self.cal.add({"start": s, "end": e, "owner": "tensorfold", "purpose": "trial", "request": r["id"]}, "booked", "planner")
        self.assertEqual(errs, [])
        self.assertEqual([x["state"] for x in self.cal.load()], ["cancelled", "booked"])

    def test_agents_cancel_only_their_own_requests(self):
        _, r = self.slot(1, "requested", owner="a")
        _, b = self.slot(2)
        self.assertTrue(self.cal.close(r["id"], "cancelled", "b", False)[0])
        self.assertTrue(self.cal.close(b["id"], "cancelled", "tensorfold", False)[0])   # a booked slot: planner or owner only
        self.assertEqual(self.cal.close(r["id"], "cancelled", "a", False)[0], [])
        self.assertEqual(self.cal.close(b["id"], "cancelled", None, True)[0], [])

    def test_swap_conflict(self):
        _, b = self.slot(0)
        start = bc.when(b["start"])
        self.assertIsNone(self.cal.slot_conflict(NOW, NOW + timedelta(hours=2)))                        # daytime, nothing booked
        self.assertIn("booked from", self.cal.slot_conflict(start - timedelta(minutes=30), start + timedelta(minutes=30)))
        self.assertIsNone(self.cal.slot_conflict(start, start + timedelta(hours=3), b["id"]))            # inside, naming the slot
        self.assertIn("booked from", self.cal.slot_conflict(start, start + timedelta(hours=9), b["id"]))  # runs past its end
        self.assertIn("not a booked slot", self.cal.slot_conflict(NOW, NOW + timedelta(hours=1), "s00000000"))

    def test_unknown_rule_key(self):
        with self.assertRaises(ValueError):
            bc.rules({"calendar": {"nights": 3}})

    def test_ics_lists_booked_only(self):
        self.slot(0); self.slot(1, "requested", owner="x")
        text = bc.ics(self.cal.load())
        self.assertEqual(text.count("BEGIN:VEVENT"), 1)
        self.assertIn("SUMMARY:tensorfold: trial", text)


class ExecRefusal(unittest.TestCase):
    def test_root_side_refuses_a_swap_into_a_booked_slot(self):
        with tempfile.TemporaryDirectory() as t:
            pol, r = site(t)
            state = os.path.join(t, "state")
            ex = sx.Exec(state, pol, "/x/recipe_swap.py", "http://127.0.0.1:1", FakeRunner())
            cal = bc.Calendar(bc.path_in(state), pol)
            s = cal.nowdt() + timedelta(minutes=20)
            slots = [{"id": "s0000abcd", "start": bc.iso(s), "end": bc.iso(s + timedelta(hours=2)), "owner": "o", "purpose": "p",
                      "card": "", "state": "booked", "by": "planner", "created": bc.iso(s)}]
            cal.save(slots)
            load, sx.engine_load = sx.engine_load, (lambda e: 0.0)
            try:
                req = {"action": "swap", "recipe": r, "version": 1, "hash": br.recipe_hash(r), "minutes": 45}
                out = ex.handle("20261209-120000-abcdef", req)
            finally:
                sx.engine_load = load
            self.assertEqual(out["state"], "refused")
            self.assertIn("booked from", out["errors"][0])


class Api(unittest.TestCase):
    OWNER, PLANNER, AGENT = "o" * 32, "p" * 32, "a" * 32

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pol, self.r = site(self.tmp.name)
        self.app = switcheroo.App(self.OWNER, os.path.join(self.tmp.name, "state"), self.pol, "http://127.0.0.1:1", [],
                                  self.PLANNER, self.AGENT)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), switcheroo.handler(self.app))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        tomorrow = (self.app.cal.nowdt() + timedelta(days=1)).replace(hour=23, minute=0, second=0, microsecond=0)
        self.slot = {"start": tomorrow.isoformat(), "end": (tomorrow + timedelta(hours=7)).isoformat(), "owner": "tensorfold",
                     "purpose": "TensorFold trial", "card": "BGL-31"}

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close(); self.tmp.cleanup()

    def call(self, path, body=None, token=None):
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode())
        req.add_header("Authorization", "Bearer " + (token or self.OWNER))
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if r.headers.get_content_type() == "application/json" else raw.decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_agent_requests_but_cannot_book_or_swap(self):
        self.assertEqual(self.call("/api/calendar/request", self.slot, self.AGENT)[0], 200)
        self.assertEqual(self.call("/api/calendar/book", self.slot, self.AGENT)[0], 403)
        self.assertEqual(self.call("/api/swap", {}, self.AGENT)[0], 403)
        self.assertEqual(self.call("/api/log?rid=x", None, self.AGENT)[0], 403)
        self.assertEqual(self.call("/api/status", None, self.AGENT)[0], 200)

    def test_planner_books_and_everyone_sees_it(self):
        code, s = self.call("/api/calendar/book", self.slot, self.PLANNER)
        self.assertEqual((code, s["state"]), (200, "booked"))
        code, cal = self.call("/api/calendar", None, self.AGENT)
        self.assertEqual([x["id"] for x in cal["slots"]], [s["id"]])
        self.assertEqual(cal["rules"]["window"], ["23:00", "06:30"])
        self.assertEqual(self.call("/api/calendar/book", self.slot, self.PLANNER)[0], 422)   # the same night twice
        code, text = self.call("/api/calendar.ics", None, self.AGENT)
        self.assertIn("TensorFold trial", text)

    def test_planner_cannot_swap(self):
        self.assertEqual(self.call("/api/swap", {}, self.PLANNER)[0], 403)

    def test_swap_into_a_booked_slot_is_refused(self):
        now = self.app.cal.nowdt()
        soon = now + timedelta(minutes=20)
        self.app.cal.save([{"id": "s0000abcd", "start": bc.iso(soon), "end": bc.iso(soon + timedelta(hours=2)), "owner": "o",
                            "purpose": "p", "card": "", "state": "booked", "by": "planner", "created": bc.iso(now)}])
        req = {"recipe": self.r, "version": 1, "hash": br.recipe_hash(self.r), "minutes": 45}
        code, out = self.call("/api/swap", req)
        self.assertEqual(code, 409); self.assertIn("booked from", out["errors"][0])

    def test_bad_slot_id_in_a_swap(self):
        req = {"recipe": self.r, "version": 1, "hash": br.recipe_hash(self.r), "minutes": 45, "slot": "../x"}
        self.assertEqual(self.call("/api/swap", req)[0], 422)


class FakeScheduler:
    """A window scheduler stand-in: records what it is asked and answers /api/conflict with VERDICT."""
    TOKEN = "w" * 32

    def __init__(self):
        self.seen, self.verdict = [], {"allowed": True, "reason": "", "slots": []}
        self.slots = [{"id": "s1234abcd", "resource": "gpu", "kind": "bench", "start": "2026-12-11T23:00+01:00", "end": "2026-12-12T06:30+01:00",
                       "owner": "tensorfold", "purpose": "trial", "card": "", "state": "booked"}]
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, data, code=200):
                raw = json.dumps(data).encode()
                self.send_response(code); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def do_GET(self):
                fake.seen.append(("GET", self.path, self.headers.get("Authorization"), None))
                if self.headers.get("Authorization") != "Bearer " + fake.TOKEN:
                    return self.answer({"error": "token"}, 401)
                if self.path.startswith("/api/slots"):
                    return self.answer({"slots": fake.slots, "now": "x"})
                if self.path.startswith("/api/current"):
                    return self.answer({"current": fake.slots[:1], "now": "x"})
                if self.path == "/api/resources":
                    return self.answer({"resources": [{"name": "gpu", "window": ["23:00", "06:30"], "min_minutes": 30}]})
                self.answer({"error": "not found"}, 404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.seen.append(("POST", self.path, self.headers.get("Authorization"), body))
                if self.headers.get("Authorization") != "Bearer " + fake.TOKEN:
                    return self.answer({"error": "token"}, 401)
                self.answer(fake.verdict)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


def remote_policy(pol, tmp, url, token=FakeScheduler.TOKEN):
    tf = os.path.join(tmp, "scheduler-token")
    with open(tf, "w") as f:
        f.write(token + "\n")
    return dict(pol, calendar={"scheduler": url, "resource": "gpu", "token_file": tf})


class SchedulerBackend(unittest.TestCase):
    """barrelgirl card 39: the window scheduler as calendar."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeScheduler()
        self.pol, self.r = site(self.tmp.name)
        self.pol = remote_policy(self.pol, self.tmp.name, self.fake.url)

    def tearDown(self):
        self.fake.close(); self.tmp.cleanup()

    def test_rules_need_all_three_keys(self):
        for cal in ({"scheduler": "http://x:1"}, {"scheduler": "ftp://x", "resource": "gpu", "token_file": "/t"},
                    {"scheduler": "http://x:1", "resource": "GPU!", "token_file": "/t"}, {"scheduler": "http://x:1", "resource": "gpu", "token_file": "t"}):
            with self.assertRaises(ValueError, msg=cal):
                bc.rules({"calendar": cal})
        self.assertIsInstance(bc.open_calendar(self.tmp.name, self.pol), bc.RemoteCalendar)
        self.assertIsInstance(bc.open_calendar(self.tmp.name, {}), bc.Calendar)

    def test_conflict_asks_the_scheduler(self):
        cal = bc.open_calendar(self.tmp.name, self.pol)
        n = cal.nowdt()
        self.assertIsNone(cal.slot_conflict(n, n + timedelta(minutes=45), "s1234abcd"))
        method, path, auth, body = self.fake.seen[-1]
        self.assertEqual((method, path, auth), ("POST", "/api/conflict", "Bearer " + FakeScheduler.TOKEN))
        self.assertEqual((body["resource"], body["slot"]), ("gpu", "s1234abcd"))
        self.assertEqual(bc.when(body["end"]) - bc.when(body["start"]), timedelta(minutes=45))
        self.fake.verdict = {"allowed": False, "reason": "gpu is booked from A to B", "slots": []}
        self.assertEqual(cal.slot_conflict(n, n + timedelta(minutes=45)), "gpu is booked from A to B")
        self.assertNotIn("slot", self.fake.seen[-1][3])

    def test_fails_closed(self):
        self.fake.verdict = {"something": "else"}
        cal = bc.open_calendar(self.tmp.name, self.pol)
        n = cal.nowdt()
        self.assertIn("refused", cal.slot_conflict(n, n + timedelta(minutes=45)))
        bad = remote_policy(self.pol, self.tmp.name, self.fake.url, token="x" * 32)       # the scheduler says 401
        self.assertIn("HTTP 401", bc.open_calendar(self.tmp.name, bad).slot_conflict(n, n + timedelta(minutes=45)))
        gone = dict(self.pol, calendar=dict(self.pol["calendar"], token_file=os.path.join(self.tmp.name, "missing")))
        self.assertIn("token file", bc.open_calendar(self.tmp.name, gone).slot_conflict(n, n + timedelta(minutes=45)))
        url = self.fake.url
        self.fake.close()
        down = bc.open_calendar(self.tmp.name, remote_policy(self.pol, self.tmp.name, url))
        self.assertIn("did not answer", down.slot_conflict(n, n + timedelta(minutes=45)))
        self.assertIsNone(down.current())
        self.fake = FakeScheduler()   # for tearDown

    def test_root_side_asks_the_scheduler(self):
        state = os.path.join(self.tmp.name, "state")
        ex = sx.Exec(state, self.pol, "/x/recipe_swap.py", "http://127.0.0.1:1", FakeRunner())
        self.fake.verdict = {"allowed": False, "reason": "gpu is booked from A to B", "slots": []}
        load, sx.engine_load = sx.engine_load, (lambda e: 0.0)
        try:
            req = {"action": "swap", "recipe": self.r, "version": 1, "hash": br.recipe_hash(self.r), "minutes": 45}
            out = ex.handle("20261209-120000-abcdef", req)
        finally:
            sx.engine_load = load
        self.assertEqual(out, dict(out, state="refused", errors=["gpu is booked from A to B"]))
        self.assertEqual(self.fake.seen[-1][1], "/api/conflict")

    def test_api_reads_from_the_scheduler_and_refuses_writes(self):
        app = switcheroo.App("o" * 32, os.path.join(self.tmp.name, "state"), self.pol, "http://127.0.0.1:1", [], "p" * 32, "a" * 32)
        code, d = app.get("/api/calendar", {}, "agent")
        self.assertEqual((code, d["readonly"], [s["id"] for s in d["slots"]]), (200, True, ["s1234abcd"]))
        self.assertEqual((d["rules"]["resource"], d["rules"]["window"]), ("gpu", ["23:00", "06:30"]))
        self.assertNotIn("token_file", d["rules"])
        self.assertEqual(app.get("/api/calendar/current", {}, "agent")[1]["slot"]["id"], "s1234abcd")
        for path in ("/api/calendar/request", "/api/calendar/book", "/api/calendar/cancel", "/api/calendar/decline"):
            code, d = app.post(path, {"id": "s1234abcd"}, "planner")
            self.assertEqual(code, 410); self.assertIn("window scheduler", d["error"])
        self.fake.verdict = {"allowed": False, "reason": "gpu is booked from A to B", "slots": []}
        code, d = app.post("/api/swap", {"recipe": self.r, "version": 1, "hash": br.recipe_hash(self.r), "minutes": 45})
        self.assertEqual((code, d["errors"]), (409, ["gpu is booked from A to B"]))
        self.assertFalse(os.listdir(os.path.join(self.tmp.name, "state", "spool")))
        self.fake.verdict = {"allowed": True, "reason": "", "slots": []}
        self.assertEqual(app.post("/api/swap", {"recipe": self.r, "version": 1, "hash": br.recipe_hash(self.r), "minutes": 45})[0], 202)

    def test_listing_error_is_a_502(self):
        app = switcheroo.App("o" * 32, os.path.join(self.tmp.name, "state"), dict(self.pol, calendar=dict(self.pol["calendar"],
                             token_file=os.path.join(self.tmp.name, "missing"))), "http://127.0.0.1:1", [])
        code, d = app.get("/api/calendar", {}, "owner")
        self.assertEqual(code, 502); self.assertIn("token file", d["error"])


if __name__ == "__main__":
    unittest.main(verbosity=1)

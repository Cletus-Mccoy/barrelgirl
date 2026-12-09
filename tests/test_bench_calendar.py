#!/usr/bin/env python3
"""Tests for the bench calendar (card 34): the rules, the roles of the API and the swap refusal inside a booked slot."""
import json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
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
            cal = bc.Calendar(os.path.join(state, "calendar.json"), pol)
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


if __name__ == "__main__":
    unittest.main(verbosity=1)

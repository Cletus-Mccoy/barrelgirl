#!/usr/bin/env python3
"""Tests for the engine-host side of a scheduled bench night (card 35, Homelab 1393): request checks, the hold body, the export,
the bench actions of switcheroo_exec and the bench token of the switcheroo API (bench calls only, nothing else)."""
import io, json, os, signal, sys, tarfile, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "barrelgirl"))
sys.path.insert(0, str(ROOT / "tests"))
import bench_remote as bx  # noqa: E402
import switcheroo  # noqa: E402
import switcheroo_exec as sx  # noqa: E402
from test_switcheroo import FakeRunner, site  # noqa: E402

HOLD = {"action": "bench-hold", "recipe": "qwen4-35b-gw", "label": "qwen4-20261212", "real": "org/Qwen4-35B", "slot": "w1234abcd",
        "minutes": 420}


class Checks(unittest.TestCase):
    def test_requests(self):
        self.assertEqual(bx.check_request(HOLD), [])
        self.assertEqual(bx.check_request({"action": "bench-release", "label": "x"}), [])
        self.assertEqual(bx.check_request({"action": "bench-finish"}), [])
        self.assertEqual(bx.check_request({"action": "bench-step", "step": "ladder2", "label": "x", "real": "org/M", "served": "A/B"}), [])
        self.assertEqual(bx.check_request({"action": "bench-step", "step": "export", "label": "x"}), [])
        for bad, why in ((dict(HOLD, slot=None), "slot"), (dict(HOLD, recipe="../x"), "recipe"), (dict(HOLD, label="a b"), "label"),
                         (dict(HOLD, minutes=2), "minutes"), (dict(HOLD, minutes=True), "minutes"), (dict(HOLD, extra=1), "unknown"),
                         ({"action": "bench-step", "step": "shell", "label": "x"}, "step"),
                         ({"action": "bench-step", "step": "ladder2", "label": "x", "real": "org/M"}, "served"),
                         ({"action": "bench-step", "step": "ladder1", "label": "x"}, "real"), ({"action": "swap"}, "action")):
            errs = bx.check_request(bad)
            self.assertTrue(any(why in e for e in errs), (bad, errs))


class FakeChild:
    def __init__(self, rc_after, rc=143):
        self.n, self.rc_after, self.rc, self.returncode, self.signals = 0, rc_after, rc, None, []

    def poll(self):
        self.n += 1
        if self.n > self.rc_after:
            self.returncode = self.rc
        return self.returncode

    def send_signal(self, s):
        self.signals.append(s)


class Hold(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.res = os.path.join(self.tmp.name, "results")
        self.a = SimpleNamespace(recipe="r-gw", label="lab", real="org/M", state_dir=os.path.join(self.tmp.name, "state"),
                                 swap_tool="/x/recipe_swap.py", startup_timeout=2400, idle_max=60, results=self.res, engine="http://x",
                                 key_file="/dev/null")
        self.t = [0.0]

    def tearDown(self):
        self.tmp.cleanup()
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.signal(signal.SIGHUP, signal.SIG_DFL)

    def sleep(self, s):
        self.t[0] += s

    def test_never_idle_fails_without_a_swap(self):
        started = []
        rc = bx.run_hold(self.a, probes={"busy": lambda: 1, "healthy": lambda: True, "serves": lambda m: True},
                         popen=lambda *a, **k: started.append(a), sleep=self.sleep, now=lambda: self.t[0])
        self.assertEqual((rc, started), (3, []))
        self.assertEqual(bx.read_status(self.a.state_dir, "hold")["state"], "failed")

    def test_ready_then_released(self):
        os.makedirs(os.path.join(self.res, "lab"))
        Path(self.res, "lab", "manifest.json").write_text("{}")
        child = FakeChild(rc_after=4)
        seen = []

        def popen(cmd, **kw):
            seen.append(cmd)
            return child
        rc = bx.run_hold(self.a, probes={"busy": lambda: 0, "healthy": lambda: True, "serves": lambda m: m == "org/M"}, popen=popen,
                         sleep=self.sleep, now=lambda: self.t[0])
        self.assertEqual(rc, 0)
        self.assertEqual(seen[0][1:6], ["/x/recipe_swap.py", "r-gw", "--label", "lab", "--hold"])
        self.assertEqual(seen[0][seen[0].index("--max-hold-minutes") + 1], "180")   # the default without the switcheroo's minutes
        st = bx.read_status(self.a.state_dir, "hold")
        self.assertEqual((st["state"], st["rc"]), ("released", 143))
        self.assertIn("ready", st)

    def test_swap_that_never_serves_fails(self):
        rc = bx.run_hold(self.a, probes={"busy": lambda: 0, "healthy": lambda: True, "serves": lambda m: False},
                         popen=lambda *a, **k: FakeChild(rc_after=2, rc=1), sleep=self.sleep, now=lambda: self.t[0])
        self.assertEqual(rc, 1)
        self.assertEqual(bx.read_status(self.a.state_dir, "hold")["state"], "failed")


class HoldLimit(unittest.TestCase):
    def test_hold_forwards_its_minutes_to_recipe_swap(self):
        a = bx.parser().parse_args(["hold", "--recipe", "r-gw", "--label", "lab", "--max-hold-minutes", "420"])
        self.assertEqual(a.max_hold_minutes, 420)
        seen = []
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        a.state_dir, a.results, a.swap_tool, a.key_file = os.path.join(tmp.name, "s"), os.path.join(tmp.name, "r"), "/x/recipe_swap.py", "/dev/null"
        self.addCleanup(signal.signal, signal.SIGTERM, signal.SIG_DFL); self.addCleanup(signal.signal, signal.SIGHUP, signal.SIG_DFL)
        t = [0.0]
        bx.run_hold(a, probes={"busy": lambda: 0, "healthy": lambda: False, "serves": lambda m: False},
                    popen=lambda cmd, **k: seen.append(cmd) or FakeChild(rc_after=1, rc=1),
                    sleep=lambda s: t.__setitem__(0, t[0] + s), now=lambda: t[0])
        self.assertEqual(seen[0][seen[0].index("--max-hold-minutes") + 1], "420")

    def test_hold_hands_its_booking_to_recipe_swap(self):
        """Card 35: the booking id reaches recipe_swap as env, and a run without a booking inherits none."""
        os.environ["BENCH_SLOT"] = "wffffffff"; self.addCleanup(os.environ.pop, "BENCH_SLOT", None)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.SIG_DFL); self.addCleanup(signal.signal, signal.SIGHUP, signal.SIG_DFL)
        for args, want in ((["--slot", "w1234abcd"], "w1234abcd"), ([], None)):
            a = bx.parser().parse_args(["hold", "--recipe", "r-gw", "--label", "lab"] + args)
            tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
            a.state_dir, a.results, a.key_file = os.path.join(tmp.name, "s"), os.path.join(tmp.name, "r"), "/dev/null"
            envs, t = [], [0.0]
            bx.run_hold(a, probes={"busy": lambda: 0, "healthy": lambda: False, "serves": lambda m: False},
                        popen=lambda cmd, **k: envs.append(k["env"]) or FakeChild(rc_after=1, rc=1),
                        sleep=lambda s: t.__setitem__(0, t[0] + s), now=lambda: t[0])
            self.assertEqual(envs[0].get("BENCH_SLOT"), want)
            self.assertIn("PATH", envs[0])


class RecipeSwapHoldArg(unittest.TestCase):
    def test_recipe_swap_has_the_limit_and_no_fixed_loop(self):
        src = Path(__file__).resolve().parent.parent.joinpath("barrelgirl", "recipe_swap.py").read_text()
        self.assertIn("--max-hold-minutes", src)
        self.assertNotIn("range(1080)", src)


class Export(unittest.TestCase):
    def test_export_holds_only_the_label_folders(self):
        with tempfile.TemporaryDirectory() as d:
            res = os.path.join(d, "results")
            for f, name in (("lab", "manifest.json"), ("lab-ladder2", "ladder-lab.json"), ("other", "x")):
                os.makedirs(os.path.join(res, f))
                Path(res, f, name).write_text("{}")
            os.symlink("/etc/passwd", os.path.join(res, "lab", "pw"))
            a = SimpleNamespace(results=res, label="lab", state_dir=os.path.join(d, "state"))
            rc, tgz = bx.run_export(a)
            self.assertEqual(rc, 0)
            with tarfile.open(tgz) as t:
                names = sorted(t.getnames())
            self.assertEqual(names, ["lab", "lab-ladder2", "lab-ladder2/ladder-lab.json", "lab/manifest.json"])
            meta = json.loads(Path(d, "state", "bench", "export", "lab.json").read_text())
            self.assertEqual(sorted(meta["folders"]), ["lab", "lab-ladder2"])
            self.assertIsInstance(meta["folders"]["lab-ladder2"]["mtime"], int)


class ExecBench(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pol, _ = site(self.tmp.name)
        self.state = os.path.join(self.tmp.name, "state")
        self.hold_hole = os.path.join(self.tmp.name, "reboot-hold")

    def tearDown(self):
        self.tmp.cleanup()

    def ex(self, run):
        e = sx.Exec(self.state, self.pol, "/usr/local/sbin/recipe_swap.py", "http://127.0.0.1:1", run, reboot_hold=self.hold_hole)
        return e

    def test_hold_needs_its_booked_slot(self):
        run = FakeRunner()
        res = self.ex(run).handle("20261212-230000-000001", HOLD)
        self.assertEqual(res["state"], "refused")   # the local calendar has no slot w1234abcd booked
        self.assertFalse(any(c[0] == "systemd-run" for c in run.calls))

    def test_hold_starts_unit_and_slot_end_timer(self):
        run = FakeRunner()
        ex = self.ex(run)
        # the hold names a recipe of this host's store (card 46: checked before the hold starts)
        rd = os.path.join(self.tmp.name, "recipes"); os.makedirs(rd)
        os.environ["BENCH_RECIPES_DIR"] = rd
        self.addCleanup(os.environ.pop, "BENCH_RECIPES_DIR", None)
        from test_denylist import production_recipe
        rec = dict(production_recipe(), id=HOLD["recipe"])
        json.dump(rec, open(os.path.join(rd, HOLD["recipe"] + ".yml"), "w"))
        import bench_calendar as bc
        orig = bc.open_calendar
        bc.open_calendar = lambda *a: SimpleNamespace(nowdt=orig(self.state, self.pol).nowdt, slot_conflict=lambda *a: None)
        try:
            res = ex.handle("20261212-230000-000002", HOLD)
        finally:
            bc.open_calendar = orig
        self.assertEqual((res["state"], res["action"]), ("started", "bench-hold"))
        sr = [c for c in run.calls if c[0] == "systemd-run"]
        self.assertEqual(sr[0][2], bx.HOLD_UNIT)
        self.assertIn("hold", sr[0])
        self.assertIn("--on-active=420min", sr[1])
        # card BGL-48: the hold's own limit is the hold's minutes, so the slot-end timer stops it, not a fixed 3 h
        i = sr[0].index("--max-hold-minutes")
        self.assertEqual(sr[0][i + 1], "420")
        self.assertEqual(sr[0][sr[0].index("--slot") + 1], HOLD["slot"])   # card 35: the booking id goes into the run manifest
        self.assertEqual(sr[1][-3:], ["systemctl", "stop", bx.HOLD_UNIT + ".service"])
        self.assertEqual(bx.read_status(self.state, "hold")["state"], "starting")

    def test_hold_refused_while_a_trial_or_swap_runs(self):
        import bench_calendar as bc
        orig = bc.open_calendar
        bc.open_calendar = lambda *a: SimpleNamespace(nowdt=orig(self.state, self.pol).nowdt, slot_conflict=lambda *a: None)
        try:
            run = lambda cmd: (0, "99999\n") if cmd[0] == "pgrep" else (0, "")   # a recipe_swap of a trial runs
            res = self.ex(run).handle("20261212-230000-000003", HOLD)
        finally:
            bc.open_calendar = orig
        self.assertEqual(res["state"], "refused")

    def test_step_needs_the_hold_and_release_stops_it(self):
        class Run(FakeRunner):
            def __init__(self, active):
                super().__init__()
                self.active = active

            def __call__(self, cmd):
                self.calls.append(cmd)
                if cmd[:2] == ["systemctl", "is-active"]:
                    return 0, "active\n" if cmd[2] in self.active else "inactive\n"
                return super().__call__(cmd) if cmd[0] != "systemctl" else (0, "")
        step = {"action": "bench-step", "step": "ladder2", "label": "lab", "real": "org/M", "served": "A/B"}
        res = self.ex(Run(set())).handle("20261212-230000-000004", step)
        self.assertEqual(res["state"], "refused")
        run = Run({bx.HOLD_UNIT + ".service"})
        res = self.ex(run).handle("20261212-230000-000005", step)
        self.assertEqual(res["state"], "started")
        self.assertIn(bx.STEP_UNIT % "ladder2", [c[2] for c in run.calls if c[0] == "systemd-run"])
        self.assertEqual(self.ex(Run(set())).handle("20261212-230000-000006", {"action": "bench-step", "step": "export", "label": "lab"})["state"],
                         "started")
        run = Run({bx.HOLD_UNIT + ".service"})
        res = self.ex(run).handle("20261212-230000-000007", {"action": "bench-release", "label": "lab"})
        self.assertEqual(res["state"], "releasing")
        self.assertIn(["systemctl", "stop", "--no-block", bx.HOLD_UNIT + ".service"], run.calls)

    def test_finish_removes_the_reboot_hold(self):
        Path(self.hold_hole).write_text("")
        res = self.ex(FakeRunner()).handle("20261212-230000-000008", {"action": "bench-finish"})
        self.assertEqual((res["state"], res["reboot_hold_removed"]), ("finished", True))
        self.assertFalse(os.path.exists(self.hold_hole))

    def test_owner_swap_refused_during_a_bench_hold(self):
        self.assertTrue(sx.bench_hold_running(lambda cmd: (0, "active\n")))
        self.assertFalse(sx.bench_hold_running(lambda cmd: (3, "inactive\n")))


class ApiBench(unittest.TestCase):
    OWNER, BENCH, AGENT = "o" * 32, "b" * 32, "a" * 32

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pol, self.r = site(self.tmp.name)
        self.state = os.path.join(self.tmp.name, "state")
        self.app = switcheroo.App(self.OWNER, self.state, self.pol, "http://127.0.0.1:1", [], agent_token=self.AGENT, bench_token=self.BENCH)
        self.app.cal.slot_conflict = lambda *a: None
        # CI containers have no systemd and no pgrep: the unit states and the swap check come from fakes here
        self._unit, self._other = switcheroo.unit_state, sx.other_swap_running
        switcheroo.unit_state = lambda unit: "inactive"
        sx.other_swap_running = lambda runner=None: False
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), switcheroo.handler(self.app))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        switcheroo.unit_state, sx.other_swap_running = self._unit, self._other
        self.srv.shutdown(); self.srv.server_close(); self.tmp.cleanup()

    def call(self, path, body=None, token=BENCH, raw=False):
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode())
        req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                data = r.read()
                return r.status, (data if raw else json.loads(data))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_bench_token_reaches_only_the_bench_calls(self):
        body = {k: v for k, v in HOLD.items() if k != "action"}
        code, d = self.call("/api/bench/hold", body)
        self.assertEqual(code, 202, d)
        spooled = json.load(open(os.path.join(self.state, "spool", d["rid"] + ".json")))
        self.assertEqual(spooled["action"], "bench-hold")
        self.assertEqual(self.call("/api/requests/" + d["rid"])[1]["state"], "queued")
        self.assertEqual(self.call("/api/bench/release", {"label": "lab"})[0], 409)   # one request at a time
        self.assertEqual(self.call("/api/bench/hold", dict(body, recipe="../x"))[0], 422)
        self.assertEqual(self.call("/api/swap", {"recipe": self.r})[0], 403)
        self.assertEqual(self.call("/api/revert", {})[0], 403)
        self.assertEqual(self.call("/api/calendar/request", {})[0], 403)
        self.assertEqual(self.call("/api/log?rid=" + d["rid"])[0], 403)
        self.assertEqual(self.call("/api/status")[0], 200)
        self.assertEqual(self.call("/api/bench/status", token=self.AGENT)[0], 403)
        self.assertEqual(self.call("/api/bench/hold", body, token=self.AGENT)[0], 403)
        code, st = self.call("/api/bench/status")
        self.assertEqual((code, st["hold"]["state"]), (200, "none"))

    def test_status_log_and_export_reads(self):
        bx.write_status(self.state, "hold", {"label": "lab", "state": "ready"})
        bx.write_status(self.state, "ladder2", {"label": "lab", "state": "running"})
        os.makedirs(os.path.join(self.state, "bench"), exist_ok=True)
        Path(self.state, "bench", "hold.log").write_text("swapping\nauthorization: Bearer x\nup after 90s\n")
        code, st = self.call("/api/bench/status")
        self.assertEqual(st["hold"]["state"], "gone")          # the status says ready but no unit runs here
        self.assertEqual(st["steps"]["ladder2"]["state"], "failed")
        self.assertEqual(self.call("/api/bench/log?what=hold")[1]["lines"], ["swapping", "up after 90s"])
        self.assertEqual(self.call("/api/bench/log?what=../../x")[0], 400)
        self.assertEqual(self.call("/api/bench/export/lab.json")[0], 404)
        res = os.path.join(self.tmp.name, "res")
        os.makedirs(os.path.join(res, "lab"))
        Path(res, "lab", "manifest.json").write_text("{}")
        bx.run_export(SimpleNamespace(results=res, label="lab", state_dir=self.state))
        self.assertEqual(self.call("/api/bench/export/lab.json")[1]["folders"]["lab"]["mtime"] > 0, True)
        code, data = self.call("/api/bench/export/lab.tgz", raw=True)
        self.assertEqual(code, 200)
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            self.assertIn("lab/manifest.json", t.getnames())
        self.assertEqual(self.call("/api/bench/export/..%2Fx.tgz")[0], 404)


if __name__ == "__main__":
    unittest.main()

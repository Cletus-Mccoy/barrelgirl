#!/usr/bin/env python3
"""Tests for the bench executor (card 35, Homelab 1393): the port of the chain runner with fakes for the window scheduler, the
switcheroo bench calls and the bench host steps. Cutoffs, hold retry, hold gone mid-run, slot end and abort restore production,
serial agents, production passes as ordinary holds (card 46), stop control, preflight, restart recovery, and the safe import of engine-host folders."""
import io, json, os, sys, tarfile, tempfile, time, unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "barrelgirl"))
import bench_night as bn  # noqa: E402


class Clock:
    def __init__(self, start):
        self.t = start.timestamp()

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeSched:
    def __init__(self, slot, job):
        self.slot, self.job_d, self.reports = slot, job, []

    def current(self, resource):
        return [self.slot]

    def jobs(self, resource):
        return [self.job_d] if self.job_d else []

    def job(self, slot):
        return self.job_d

    def report(self, slot, status):
        self.reports.append(json.loads(json.dumps(status)))


class FakeEngine:
    """The switcheroo bench side. The hold becomes ready after READY_AFTER status calls; FAIL_HOLDS first holds fail;
    GONE_AFTER status calls after ready the hold ends on its own (the hold limit)."""
    def __init__(self, clock, ready_after=2, fail_holds=0, gone_after=None, healthy=True):
        self.clock, self.ready_after, self.fail_holds, self.gone_after, self.healthy = clock, ready_after, fail_holds, gone_after, healthy
        self.calls, self.h = [], {"state": "none", "live": False}
        self.steps, self.n, self.ready_n, self.trial = {}, 0, None, False

    def status(self):
        h = self.h
        if h.get("live"):
            self.n += 1
            if h["state"] == "starting" and self.n >= self.ready_after:
                if self.fail_holds > 0:
                    self.fail_holds -= 1
                    h.update(state="failed", live=False)
                else:
                    h["state"], self.ready_n = "ready", self.n
            elif h["state"] == "ready" and self.gone_after is not None and self.n - self.ready_n >= self.gone_after:
                h.update(state="gone", live=False)
        return {"hold": dict(h), "steps": json.loads(json.dumps(self.steps)), "engine": {"healthy": self.healthy and not h.get("live")
                                                                                          or h.get("state") == "ready"},
                "trial_running": self.trial}

    def hold(self, recipe, label, real, slot, minutes):
        self.calls.append(("hold", label, minutes))
        if self.h.get("live"):
            return {"state": "refused", "errors": ["another hold"]}
        self.n, self.h = 0, {"label": label, "state": "starting", "live": True}
        return {"state": "started"}

    def release(self, label):
        self.calls.append(("release", label))
        if self.h.get("live"):
            self.h.update(state="released", live=False)
        return {"state": "releasing"}

    def step(self, name, label, real=None, served=None):
        self.calls.append((name, label))
        if name != "export" and not (self.h.get("live") and self.h.get("label") == label):
            return {"state": "refused", "errors": ["no hold"]}
        self.steps[name] = {"label": label, "state": "done"}
        return {"state": "started"}

    def export(self, label):
        self.calls.append(("fetch", label))
        return {"folders": {label: {"mtime": 1}}}, b"tgz"

    def finish(self):
        self.calls.append(("finish",))
        return {"state": "finished"}

    def call(self, method, path, body=None, raw=False):
        self.calls.append(("call", path))
        return 202, {"rid": "x"}

    def names(self):
        return [c[0] for c in self.calls]


def engine(clock, **kw):
    return FakeEngine(clock, **kw)


class FakeProc:
    def __init__(self, clock, minutes, folder):
        self.clock, self.end, self.folder, self.stopped = clock, clock() + minutes * 60, folder, False
        self.folders = [folder]

    def running(self):
        return not self.stopped and self.clock() < self.end

    def stop(self):
        self.stopped = True

    def outcome(self):
        return (0, []) if self.stopped and self.clock() < self.end else (1, [])


class FakeLocal:
    def __init__(self, clock, task_min=30, agent_min=40):
        self.clock, self.task_min, self.agent_min = clock, task_min, agent_min
        self.calls, self.procs, self.speed = [], [], True

    def start_tasks(self, label, served, real, par, kind="vllm", tasks=None):
        self.calls.append(("tasks", label, served, real, par) + ((kind, tasks) if kind != "vllm" or tasks else ()))
        p = FakeProc(self.clock, self.task_min, "t-%s-tasks-small" % label)
        self.procs.append(p)
        return [p]

    def start_utility(self, label, served, real, kind="vllm"):
        self.calls.append(("utility", label, served, real, kind))
        p = FakeProc(self.clock, 20, "u-%s-utility" % label)
        self.procs.append(p)
        return [p]

    def start_a2a(self, label, agents):
        self.calls.append(("a2a", label, tuple(agents), self.clock()))
        ps = [FakeProc(self.clock, self.agent_min, "a-agents-a2a-%s-%s" % (a, label)) for a in agents]
        self.procs += ps
        return ps

    def stop_all(self):
        self.calls.append(("stop_all",))
        for p in self.procs:
            p.stop()

    def has_speed(self, folder):
        return self.speed

    def stack_copy(self, label):
        self.calls.append(("stack", label))

    def rebuild(self):
        self.calls.append(("rebuild",))

    def import_export(self, label, meta, data):
        self.calls.append(("import", label))
        return ["s-%s-speed" % label]

    def names(self):
        return [c[0] for c in self.calls]


CFG = {"resource": "gpu", "served_alias": "Alias/Prod", "agents": ["hermes", "agent_zero", "openclaw"], "poll_seconds": 60,
       "results_url": "https://bench.example", "ollama_url": "http://ollama.example:11434"}


class Base(unittest.TestCase):
    start_hm = (23, 0)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        day = datetime.now().astimezone().replace(microsecond=0, second=0) + timedelta(days=1)
        self.s0 = day.replace(hour=23, minute=0)
        self.s1 = self.s0 + timedelta(hours=9)                      # 23:00 to 08:00
        self.clock = Clock(self.s0.replace(hour=self.start_hm[0], minute=self.start_hm[1]) +
                           (timedelta(days=1) if self.start_hm[0] < 12 else timedelta()))
        self.slot = {"id": "w1234abcd", "kind": "bench", "start": self.s0.isoformat(), "end": self.s1.isoformat()}
        self.store = bn.Store(os.path.join(self.tmp.name, "night.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def night(self, entries, eng=None, local=None, settings=None, control="run", cfg=None):
        self.job = {"slot": self.slot["id"], "entries": entries, "settings": settings or {}, "control": control,
                    "start": self.slot["start"], "end": self.slot["end"]}
        self.sched = FakeSched(self.slot, self.job)
        self.eng = eng or engine(self.clock)
        self.local = local or FakeLocal(self.clock)
        n = bn.Night(cfg or CFG, self.sched, self.eng, self.local, self.store, clock=self.clock, sleep=self.clock.sleep)
        return n

    def row(self, label):
        return self.store.done(self.slot["id"])[label]


class Parsing(unittest.TestCase):
    def test_entries(self):
        es, errs = bn.parse_entries(["# c", "", "r-gw|lab-1|org/M|tasks,noladder,noagents", "p-production|lab-2|org/P|tasksP4,serial",
                                     "r|lab-3|org/X"])
        self.assertEqual(errs, [])
        self.assertEqual([(e.label, e.tasks, e.parallel) for e in es], [("lab-1", True, 1), ("lab-2", True, 4), ("lab-3", False, 1)])

    def test_the_no_swap_keyword_is_refused(self):
        # card 46: production used to mean a pass against the live engine without a hold; it now names the production recipe
        es, errs = bn.parse_entries(["production|lab-2|org/P|tasks", "r|lab-3|org/X|"])
        self.assertEqual([e.label for e in es], ["lab-3"])
        self.assertTrue(errs and "production recipe id" in errs[0], errs)
        for bad in (["r|l|m|fast"], ["R X|l|m|"], ["r|l|m|", "r|l|m|"], ["r|l"]):
            self.assertTrue(bn.parse_entries(bad)[1], bad)

    def test_cutoffs_from_the_slot_end(self):
        end = datetime(2026, 12, 13, 8, 0).astimezone()
        big, other = bn.cutoffs(end, {})
        self.assertEqual((big.strftime("%H:%M"), other.strftime("%H:%M")), ("04:30", "06:00"))
        big, other = bn.cutoffs(end, {"big_cutoff": "03:00", "last_start": "07:30"})
        self.assertEqual((big.day, big.strftime("%H:%M"), other.strftime("%H:%M")), (13, "03:00", "07:30"))
        big, _ = bn.cutoffs(end, {"big_cutoff": "23:30"})            # after the end time of day: the evening before
        self.assertEqual((big.day, big.hour), (12, 23))
        end = datetime(2026, 12, 13, 6, 30).astimezone()              # an old 06:30 night: 03:00 and 04:30
        self.assertEqual([c.strftime("%H:%M") for c in bn.cutoffs(end, None)], ["03:00", "04:30"])


class Entries(Base):
    def test_full_entry_order(self):
        n = self.night(["r-gw|lab-1|org/M|tasks"])
        self.assertEqual(n.run(self.slot, self.job), "done")
        self.assertEqual(self.eng.names(), ["hold", "ladder2", "stamp", "release", "export", "fetch", "finish"])
        self.assertEqual(self.local.names(), ["tasks", "a2a", "import", "stack", "rebuild"])
        self.assertEqual(self.local.calls[0][2:], ("Alias/Prod", "org/M", 1))
        self.assertEqual(self.local.calls[1][2], ("hermes", "agent_zero", "openclaw"))   # all agents at once without serial
        r = self.row("lab-1")
        self.assertEqual(r["state"], "done")
        self.assertIn("s-lab-1-speed", r["results"])
        last = self.sched.reports[-1]
        self.assertEqual((last["state"], last["entries"][0]["state"], last["results_base"]), ("done", "done", "https://bench.example"))
        self.assertTrue(self.eng.calls[0][2] <= 9 * 60)   # the hold asks for the minutes to the slot end

    def test_ladder1_and_flags(self):
        n = self.night(["r-gw|lab-1|org/M|ladder1,noladder,noagents"])
        n.run(self.slot, self.job)
        self.assertEqual(self.eng.names(), ["hold", "ladder1", "stamp", "release", "export", "fetch", "finish"])
        self.assertEqual(self.local.names(), ["import", "stack", "rebuild"])

    def test_production_pass_is_an_ordinary_hold(self):
        # card 46: the production recipe goes through the same hold as any recipe, so the engine host's served-name deny list
        # keeps the production-only alias off it and the revert timer brings production back with the alias
        n = self.night(["p-production|prod-1|org/P|tasksP4,noagents"])
        self.assertEqual(n.run(self.slot, self.job), "done")
        self.assertEqual(self.eng.names(), ["hold", "ladder2", "stamp", "release", "export", "fetch", "finish"])
        self.assertEqual(self.eng.calls[0][1], "prod-1")
        self.assertEqual(self.local.calls[0][4], 4)
        self.assertEqual(self.local.names(), ["tasks", "import", "stack", "rebuild"])
        self.assertNotIn("production", self.store.d["slots"][self.slot["id"]]["done"]["prod-1"])

    def test_serial_agents_one_at_a_time(self):
        n = self.night(["r-gw|lab-1|org/M|noladder,serial"], local=FakeLocal(self.clock, agent_min=20))
        n.run(self.slot, self.job)
        a2a = [c for c in self.local.calls if c[0] == "a2a"]
        self.assertEqual([c[2] for c in a2a], [("hermes",), ("agent_zero",), ("openclaw",)])
        self.assertTrue(a2a[1][3] - a2a[0][3] >= 20 * 60 and a2a[2][3] - a2a[1][3] >= 20 * 60)   # each waits for the one before

    def test_job_agents_setting_overrides_the_default(self):
        n = self.night(["r-gw|lab-1|org/M|noladder"], settings={"agents": ["hermes"]})
        n.run(self.slot, self.job)
        self.assertEqual([c[2] for c in self.local.calls if c[0] == "a2a"], [("hermes",)])


class OllamaEntries(Base):
    """Card 47: entries on the configured Ollama (no hold) and the utility tests."""

    def test_parsing(self):
        es, errs = bn.parse_entries(["ollama|o-1|qwen3.5:4b-q8_0|utility,tasks,medium",
                                     "ollama|o-2|hf.co/openbmb/MiniCPM5-15B-A2.5B-GGUF:Q8_0|tasksP2", "r-gw|lab-1|org/M|utility"])
        self.assertEqual(errs, [])
        self.assertEqual([(e.ollama, e.utility, e.task_list, e.parallel) for e in es],
                         [(True, True, bn.MEDIUM_TASKS, 1), (True, False, None, 2), (False, True, None, 1)])
        for flag in bn.HOLD_ONLY:
            es, errs = bn.parse_entries(["ollama|o-1|qwen3.5:4b-q8_0|tasks,%s" % flag])
            self.assertEqual(es, [])
            self.assertIn("no hold", errs[0])

    def test_medium_is_the_medium_tier_of_the_agent_tasks(self):
        import agent_tasks
        self.assertEqual(sorted(bn.MEDIUM_TASKS), sorted(k for k, v in agent_tasks.TASKS.items() if v["tier"] == "medium"))

    def test_ollama_entry_runs_without_a_hold(self):
        n = self.night(["ollama|o-1|qwen3.5:4b-q8_0|utility,tasks,medium"])
        self.assertEqual(n.run(self.slot, self.job), "done")
        self.assertEqual(self.eng.names(), ["finish"])                        # nothing held, released or exported
        self.assertEqual(self.local.names(), ["utility", "tasks", "rebuild"])  # utility first, no agent cells, no stack copy
        self.assertEqual(self.local.calls[0][2:], ("qwen3.5:4b-q8_0", "ollama/qwen3.5:4b-q8_0", "ollama"))
        self.assertEqual(self.local.calls[1][2:], ("qwen3.5:4b-q8_0", "ollama/qwen3.5:4b-q8_0", 1, "ollama", bn.MEDIUM_TASKS))
        r = self.row("o-1")
        self.assertEqual(r["state"], "done")
        self.assertIn("u-o-1-utility", r["results"])
        self.assertIsNone(self.store.d["current"])

    def test_ollama_entry_needs_the_ollama_url(self):
        cfg = {k: v for k, v in CFG.items() if k != "ollama_url"}
        n = self.night(["ollama|o-1|qwen3.5:4b-q8_0|tasks", "r-gw|lab-1|org/M|noladder,noagents"], cfg=cfg)
        n.run(self.slot, self.job)
        self.assertEqual(self.row("o-1")["state"], "failed")
        self.assertEqual(self.row("lab-1")["state"], "done")                  # the next entry still runs

    def test_utility_on_a_hold_runs_after_the_tasks(self):
        n = self.night(["r-gw|lab-1|org/M|noladder,tasks,utility,noagents"])
        self.assertEqual(n.run(self.slot, self.job), "done")
        self.assertEqual(self.local.names(), ["tasks", "utility", "import", "stack", "rebuild"])
        self.assertEqual(self.local.calls[1][2:], ("Alias/Prod", "org/M", "vllm"))
        self.assertIn("u-lab-1-utility", self.row("lab-1")["results"])

    def test_abort_of_an_ollama_entry_releases_nothing(self):
        n = self.night(["ollama|o-1|qwen3.5:4b-q8_0|tasks"], local=FakeLocal(self.clock, task_min=120))
        orig = n.guard
        def guard(*a):
            if self.clock() - self.s0.timestamp() > 30 * 60:
                self.job["control"] = "abort"
            return orig(*a)
        n.guard = guard
        self.assertEqual(n.run(self.slot, self.job), "aborted")
        self.assertNotIn("release", self.eng.names())
        self.assertIn("stop_all", self.local.names())

    def test_recover_after_an_ollama_entry_copies_nothing(self):
        self.store.d["current"] = {"slot": self.slot["id"], "label": "o-1", "hold": False, "ollama": True}
        self.store.save()
        n = self.night([])
        n.recover()
        self.assertEqual(self.eng.names(), [])
        self.assertEqual(self.row("o-1")["state"], "interrupted")


class Cutoffs(Base):
    start_hm = (5, 0)    # 05:00: past the big cutoff (04:30), before the last start (06:00)

    def test_big_entry_skipped_others_run(self):
        n = self.night(["big-gw|big-1|org/B|ladder1,noagents,big", "r-gw|lab-1|org/M|noladder,noagents"])
        self.assertEqual(n.run(self.slot, self.job), "done")
        self.assertEqual(self.row("big-1")["state"], "skipped")
        self.assertIn("04:30", self.row("big-1")["note"])
        self.assertEqual([c for c in self.eng.calls if c[0] == "hold"][0][1], "lab-1")
        self.assertEqual(self.row("lab-1")["state"], "done")


class LateCutoff(Base):
    start_hm = (6, 15)

    def test_nothing_starts_after_the_last_start(self):
        n = self.night(["r-gw|lab-1|org/M|noladder", "p-production|prod-1|org/P|tasks,noagents"])
        n.run(self.slot, self.job)
        self.assertEqual(self.row("lab-1")["state"], "skipped")
        self.assertNotIn("hold", self.eng.names())
        self.assertEqual(self.row("prod-1")["state"], "skipped")   # a production pass is a hold too (card 46): same cutoff


class Holds(Base):
    def test_one_retry_then_success(self):
        eng = engine(self.clock, fail_holds=1)
        n = self.night(["r-gw|lab-1|org/M|noladder,noagents"], eng=eng)
        t0 = self.clock()
        n.run(self.slot, self.job)
        holds = [c for c in eng.calls if c[0] == "hold"]
        self.assertEqual(len(holds), 2)
        self.assertEqual(eng.names()[:3], ["hold", "release", "hold"])
        self.assertEqual(self.row("lab-1")["state"], "done")
        self.assertTrue(self.clock() - t0 >= 10 * 60)   # the second attempt waits 10 minutes

    def test_two_failures_skip_the_entry(self):
        eng = engine(self.clock, fail_holds=2)
        n = self.night(["r-gw|lab-1|org/M|noladder", "r-gw|lab-2|org/M|noladder,noagents"], eng=eng)
        n.run(self.slot, self.job)
        self.assertEqual(self.row("lab-1")["state"], "failed")
        self.assertIn("twice", self.row("lab-1")["note"])
        self.assertEqual(self.row("lab-2")["state"], "done")
        self.assertEqual([c[0] for c in self.local.calls if len(c) > 1 and c[1] == "lab-1"], [])

    def test_hold_gone_skips_agents_and_stamp(self):
        eng = engine(self.clock, gone_after=1)
        n = self.night(["r-gw|lab-1|org/M|tasks"], eng=eng)
        n.run(self.slot, self.job)
        r = self.row("lab-1")
        self.assertEqual(r["state"], "hold-gone")
        self.assertNotIn("stamp", eng.names())
        self.assertNotIn("a2a", self.local.names())
        self.assertNotIn("tasks", self.local.names())
        self.assertIn("export", eng.names())          # what ran is still copied
        self.assertIn("rebuild", self.local.names())

    def test_preflight_fails_when_production_is_down(self):
        eng = engine(self.clock, healthy=False)
        n = self.night(["r-gw|lab-1|org/M|"], eng=eng)
        self.assertEqual(n.run(self.slot, self.job), "failed")
        self.assertNotIn("hold", eng.names())


class ApiFailure(Base):
    def test_api_error_mid_entry_fails_it_and_goes_on(self):
        n = self.night(["r-gw|lab-1|org/M|", "p-production|prod-2|org/P|noladder,noagents"])
        orig = self.eng.step

        def boom(name, label, *a):
            if name == "ladder2":
                raise bn.ApiError("switcheroo did not answer")
            return orig(name, label, *a)
        self.eng.step = boom
        self.assertEqual(n.run(self.slot, self.job), "done")
        self.assertEqual(self.row("lab-1")["state"], "failed")
        self.assertIn("release", self.eng.names())
        self.assertEqual(self.row("prod-2")["state"], "done")
        self.assertIsNone(self.store.d["current"])


class SlotEnd(Base):
    start_hm = (5, 50)

    def test_slot_end_mid_entry_restores_production(self):
        n = self.night(["r-gw|lab-1|org/M|noladder"], local=FakeLocal(self.clock, agent_min=300))
        self.assertEqual(n.run(self.slot, self.job), "ended")
        self.assertIn("stop_all", self.local.names())
        self.assertEqual(self.eng.names()[-4:], ["release", "export", "fetch", "finish"])
        self.assertFalse(self.eng.h["live"])
        self.assertEqual(self.row("lab-1")["state"], "stopped at the slot end")
        left = self.s1.timestamp() - self.clock()   # the agent cells stop just before the slot end, never after it
        self.assertTrue(0 <= left <= bn.LOCAL_LEAD, left)

    def test_the_job_does_not_start_again_in_the_last_minute(self):
        # the slot is still the current one then, and a last_start at the slot end would let the next entry begin
        n = self.night(["ollama|o-1|q:4b|tasks", "ollama|o-2|q:4b|tasks"], local=FakeLocal(self.clock, task_min=300), settings={"last_start": "08:00"})
        for _ in range(2):
            bn.serve(CFG, self.sched, self.eng, self.local, self.store, n, once=True)
        self.assertLess(self.clock(), self.s1.timestamp())
        self.assertEqual(self.local.names().count("tasks"), 1)
        self.assertNotIn("o-2", self.store.done(self.slot["id"]))
        self.assertEqual(self.sched.reports[-1]["state"], "ended")


class Controls(Base):
    def test_abort_mid_entry_releases(self):
        local = FakeLocal(self.clock, agent_min=120)
        n = self.night(["r-gw|lab-1|org/M|noladder", "r-gw|lab-2|org/M|"], local=local)
        orig = local.start_a2a

        def abort_soon(label, agents):
            self.job["control"] = "abort"
            return orig(label, agents)
        local.start_a2a = abort_soon
        self.assertEqual(n.run(self.slot, self.job), "aborted")
        self.assertEqual(self.row("lab-1")["state"], "aborted")
        self.assertNotIn("lab-2", self.store.done(self.slot["id"]))
        self.assertIn("release", self.eng.names())
        self.assertFalse(self.eng.h["live"])

    def test_stop_ends_after_the_running_entry(self):
        local = FakeLocal(self.clock)
        n = self.night(["r-gw|lab-1|org/M|noladder,noagents,tasks", "r-gw|lab-2|org/M|"], local=local)
        orig = local.start_tasks

        def stop_soon(*a):
            self.job["control"] = "stop"
            return orig(*a)
        local.start_tasks = stop_soon
        self.assertEqual(n.run(self.slot, self.job), "stopped")
        self.assertEqual(self.row("lab-1")["state"], "done")
        self.assertNotIn("lab-2", self.store.done(self.slot["id"]))

    def test_edit_while_running_adds_entries(self):
        n = self.night(["r-gw|lab-1|org/M|noladder,noagents"])
        orig = self.eng.step

        def add(name, label, *a):
            if name == "stamp" and label == "lab-1":
                self.job["entries"] = self.job["entries"] + ["p-production|prod-2|org/P|noladder,noagents"]
            return orig(name, label, *a)
        self.eng.step = add
        n.run(self.slot, self.job)
        self.assertEqual(self.row("prod-2")["state"], "done")


class Restart(Base):
    start_hm = (1, 0)

    def test_restart_mid_entry_releases_and_goes_on(self):
        self.store.d["current"] = {"slot": self.slot["id"], "label": "lab-1", "hold": True, "production": False}
        self.store.done(self.slot["id"])["lab-1"] = {"label": "lab-1", "state": "running", "results": []}
        self.store.save()
        eng = engine(self.clock)
        eng.h = {"label": "lab-1", "state": "ready", "live": True}
        n = self.night(["r-gw|lab-1|org/M|noladder", "r-gw|lab-2|org/M|noladder,noagents"], eng=eng)
        store2 = bn.Store(os.path.join(self.tmp.name, "night.json"))   # what a new process reads
        n.store = store2
        self.store = store2
        n.recover()
        self.assertEqual(eng.names()[:2], ["release", "export"])
        self.assertEqual(self.row("lab-1")["state"], "interrupted")
        self.assertIsNone(store2.d["current"])
        bn.serve(CFG, self.sched, eng, self.local, store2, n, once=True, sleep=self.clock.sleep)
        self.assertEqual(self.row("lab-2")["state"], "done")
        self.assertEqual([c[1] for c in eng.calls if c[0] == "hold"], ["lab-2"])   # lab-1 is never run again

    def test_shutdown_keeps_the_entry_for_recovery(self):
        local = FakeLocal(self.clock, agent_min=120)
        n = self.night(["r-gw|lab-1|org/M|noladder"], local=local)

        def term(label, agents):
            raise bn.Shutdown()
        local.start_a2a = term
        with self.assertRaises(bn.Shutdown):
            n.run(self.slot, self.job)
        self.assertEqual(self.store.d["current"]["label"], "lab-1")
        self.assertEqual(self.row("lab-1")["state"], "interrupted")
        self.assertIn(("call", "/api/bench/release"), self.eng.calls)   # release spooled without waiting
        self.assertNotIn("finish", self.eng.names())


class Verdicts(Base):
    """Card 47: an entry whose tests crashed or timed out is never done."""

    def bad(self, start, ran, why):
        """Make the next START of the fake report RAN tests and the reason WHY."""
        orig = getattr(self.local, start)

        def f(*a, **kw):
            ps = orig(*a, **kw)
            ps[0].outcome = lambda: (ran, [why])
            return ps
        setattr(self.local, start, f)

    def test_timeout_is_partial_and_stops_the_test_before_the_next_one(self):
        n = self.night(["ollama|o-1|q:4b|utility,tasks", "ollama|o-2|q:9b|utility"], cfg=dict(CFG, minutes={"utility": 10}))
        orig, seen = self.local.start_tasks, []
        self.local.start_tasks = lambda *a, **kw: (seen.append(self.local.procs[0].running()), orig(*a, **kw))[1]
        t0 = self.clock()
        self.assertEqual(n.run(self.slot, self.job), "done")
        self.assertEqual(seen, [False])                          # the utility test was gone when the agent tasks started
        r = self.row("o-1")
        self.assertEqual(r["state"], "partial")                  # the agent tasks ran
        self.assertIn("limit of 10 min", r["note"])
        self.assertEqual(self.row("o-2")["state"], "failed")     # its only test timed out
        self.assertEqual(self.clock() - t0, (10 + 30 + 10) * 60)
        self.assertIn("2 of 2 entries are not done", self.sched.reports[-1]["note"])

    def test_crashed_test_gives_its_reason(self):
        n = self.night(["ollama|o-1|q:4b|tasks"])
        self.bad("start_tasks", 0, "tasks-small failed (exit 1): URLError")
        n.run(self.slot, self.job)
        self.assertEqual((self.row("o-1")["state"], self.row("o-1")["note"]), ("failed", "tasks-small failed (exit 1): URLError"))

    def test_missing_dream_is_partial(self):
        n = self.night(["ollama|o-1|q:4b|utility"])
        self.bad("start_utility", 1, "dream not run, its prompt could not be fetched")
        n.run(self.slot, self.job)
        self.assertEqual(self.row("o-1")["state"], "partial")
        self.assertIn("dream not run", self.row("o-1")["note"])

    def test_reasons_do_not_leak_into_the_next_entry(self):
        n = self.night(["ollama|o-1|q:4b|utility", "ollama|o-2|q:4b|tasks"])
        self.bad("start_utility", 0, "boom")
        n.run(self.slot, self.job)
        self.assertEqual((self.row("o-2")["state"], self.row("o-2")["note"]), ("done", ""))

    def test_crashed_speed_suite_and_ladder_are_partial(self):
        n = self.night(["r-gw|lab-1|org/M|tasks,noagents"])
        self.local.speed = False
        orig = self.eng.step
        self.eng.step = lambda name, *a: {"state": "refused", "errors": ["no"]} if name == "ladder2" else orig(name, *a)
        n.run(self.slot, self.job)
        r = self.row("lab-1")
        self.assertEqual(r["state"], "partial")
        self.assertIn("ladder v2 did not finish", r["note"])
        self.assertIn("speed suite left no result", r["note"])


class RealChildren(unittest.TestCase):
    """The bench host tests as real processes: a stop reaches the whole process group and waits for it (card 47)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        for d in ("app", "results", "cache"):
            os.makedirs(os.path.join(self.dir, d))
        self.local = bn.Local({"results_dir": os.path.join(self.dir, "results"), "app_dir": os.path.join(self.dir, "app"),
                               "service_dir": self.dir, "engine_url": "http://127.0.0.1:9", "engine_key_file": "/dev/null",
                               "ollama_url": "http://127.0.0.1:9", "prompt_cache": os.path.join(self.dir, "cache")})
        self.grace, bn.STOP_GRACE = bn.STOP_GRACE, 0.5

    def tearDown(self):
        self.local.stop_all()
        bn.STOP_GRACE = self.grace
        self.tmp.cleanup()

    def script(self, name, body):
        Path(self.dir, "app", name).write_text(body)

    # a test that starts a child and hangs; both write their pid
    HANG = """import os, signal, subprocess, sys, time
%s
c = subprocess.Popen([sys.executable, "-c", %r])
time.sleep(300)
"""

    def hang(self, name, ignore):
        ign = "signal.signal(signal.SIGTERM, signal.SIG_IGN)" if ignore else ""
        self.pidfile = os.path.join(self.dir, "child.pid")
        child = "import os, signal, time\n%s\nopen(%r, 'w').write(str(os.getpid()))\ntime.sleep(300)" % (ign, self.pidfile)
        self.script(name, self.HANG % (ign, child))

    def child_pid(self):
        for _ in range(200):
            try:
                return int(Path(self.pidfile).read_text())
            except (OSError, ValueError):
                time.sleep(0.05)
        self.fail("the child never started")

    def night(self, minutes):
        """A night on the real clock whose utility limit is MINUTES and which polls twice a second."""
        now = datetime.now().astimezone()
        slot = {"id": "w1", "kind": "bench", "start": now.isoformat(), "end": (now + timedelta(hours=4)).isoformat()}
        job = {"slot": "w1", "entries": ["ollama|o-1|q:4b|utility"], "settings": {}, "control": "run", "start": slot["start"], "end": slot["end"]}
        store = bn.Store(os.path.join(self.dir, "night.json"))
        n = bn.Night(dict(CFG, poll_seconds=0.5, minutes={"utility": minutes}), FakeSched(slot, job), FakeEngine(time.time), self.local, store)
        return n, slot, job, store

    def run_to_the_limit(self, ignore):
        self.script("utility_prompts.py", "")
        self.hang("utility.py", ignore)
        self.local.rebuild = lambda: self.assertEqual(bn.group_running(self.group()), [])   # gone before the next step
        n, slot, job, store = self.night(3 / 60)
        self.assertEqual(n.run(slot, job), "done")
        child = self.child_pid()
        self.assertNotIn(child, bn.group_running(self.group()))
        self.assertEqual(bn.group_running(self.group()), [])
        r = store.done("w1")["o-1"]
        self.assertEqual(r["state"], "failed")
        self.assertIn("stopped at the limit", r["note"])

    def group(self):
        return self.local.procs[0].cur.p.pid

    def test_the_child_of_a_test_is_gone_after_the_timeout(self):
        self.run_to_the_limit(ignore=False)

    def test_a_test_that_ignores_sigterm_is_killed(self):
        self.run_to_the_limit(ignore=True)

    def test_a_child_left_behind_by_a_finished_test_is_stopped(self):
        pidfile = os.path.join(self.dir, "left.pid")
        self.script("t.py", "import subprocess, sys\nc = subprocess.Popen(['sleep', '300'])\nopen(%r, 'w').write(str(c.pid))\n" % pidfile)
        p = bn.Proc("t", [sys.executable, os.path.join(self.dir, "app", "t.py")], os.path.join(self.dir, "log"))
        p.p.wait()
        child = int(Path(pidfile).read_text())
        self.assertIn(child, bn.group_running(p.p.pid))
        self.assertTrue(p.stop())
        self.assertEqual(bn.group_running(p.p.pid), [])

    def test_stop_keeps_the_next_profile_from_starting(self):
        self.pidfile = os.path.join(self.dir, "child.pid")
        self.hang("agent_tasks.py", False)
        t = self.local.start_tasks("lab", "q", "ollama/q", 1, kind="ollama")[0]
        self.child_pid()
        self.assertEqual(self.local.stop_all(), [])
        self.assertFalse(t.running())
        self.assertEqual(len(t.folders), 1)
        self.assertEqual(self.local.procs, [])

    def test_failed_prompt_fetch_names_dream_and_runs_the_rest(self):
        self.script("utility_prompts.py", "raise OSError(30, 'Read-only file system')\n")
        self.script("utility.py", "import sys\nopen(sys.argv[2], 'w').write(sys.argv[sys.argv.index('--tasks') + 1])\n")
        u = self.local.start_utility("lab", "q", "ollama/q", kind="ollama")[0]
        u.t.join(20)
        ran, why = u.outcome()
        self.assertEqual(ran, 1)
        self.assertEqual(len(why), 1)
        self.assertIn("dream not run", why[0])
        self.assertIn("Read-only file system", why[0])
        out = Path(self.dir, "results", u.folders[0], "utility-lab.json").read_text()
        self.assertEqual(out, "graphify,compress,memorize")

    def test_crashed_profile_and_missing_result_are_problems(self):
        self.script("agent_tasks.py", "import sys\np = sys.argv[sys.argv.index('--profile') + 1]\n"
                    "if p == 'small': open(sys.argv[2], 'w').write('{}')\nif p == 'eager': raise ConnectionError('refused')\n")
        t = self.local.start_tasks("lab", "q", "ollama/q", 1, kind="ollama")[0]
        t.t.join(20)
        ran, why = t.outcome()
        self.assertEqual(ran, 1)
        self.assertIn("tasks-realistic failed (no result file)", why[0])
        self.assertIn("ConnectionError: refused", why[1])


class Waiting(Base):
    def test_upcoming_job_is_marked_waiting(self):
        self.clock.t = (self.s0 - timedelta(hours=5)).timestamp()
        n = self.night(["r-gw|lab-1|org/M|"])
        self.sched.current = lambda r: []
        bn.serve(CFG, self.sched, self.eng, self.local, self.store, n, once=True)
        self.assertEqual(self.sched.reports[-1]["state"], "waiting")
        self.assertEqual(self.eng.names(), [])


class Import(unittest.TestCase):
    def test_import_names_and_refuses_odd_members(self):
        with tempfile.TemporaryDirectory() as d:
            res = os.path.join(d, "results")
            os.makedirs(res)
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as t:
                for name, text in (("lab/manifest.json", "{}"), ("lab-ladder2/ladder-lab.json", "{}"), ("other/x", "no"),
                                   ("lab/../../evil", "no")):
                    data = text.encode()
                    ti = tarfile.TarInfo(name)
                    ti.size = len(data)
                    t.addfile(ti, io.BytesIO(data))
                ln = tarfile.TarInfo("lab/link")
                ln.type, ln.linkname = tarfile.SYMTYPE, "/etc/passwd"
                t.addfile(ln)
            loc = bn.Local({"results_dir": res, "app_dir": d, "service_dir": d})
            mt = int(datetime(2026, 12, 13, 1, 2, 3).timestamp())
            got = loc.import_export("lab", {"folders": {"lab": {"mtime": 1}, "lab-ladder2": {"mtime": mt}, "other": {}}}, buf.getvalue())
            self.assertEqual(len(got), 2)
            self.assertIn("20261213-010203-lab-ladder2", got)
            self.assertTrue(any(g.endswith("-lab-speed") for g in got))
            self.assertFalse(os.path.exists(os.path.join(d, "evil")))
            self.assertEqual(sorted(os.listdir(res)), sorted(got))
            speed = [g for g in got if g.endswith("-speed")][0]
            self.assertEqual(os.listdir(os.path.join(res, speed)), ["manifest.json"])

    def test_stack_copy(self):
        with tempfile.TemporaryDirectory() as d:
            for f in ("1-lab-ladder2", "2-agents-a2a-hermes-lab", "3-lab-tasks-small", "4-agents-a2a-hermes-lab2"):
                os.makedirs(os.path.join(d, f))
            Path(d, "1-lab-ladder2", "stack.json").write_text("{}")
            got = bn.Local({"results_dir": d, "app_dir": d, "service_dir": d}).stack_copy("lab")
            self.assertEqual(got, ["2-agents-a2a-hermes-lab", "3-lab-tasks-small"])


if __name__ == "__main__":
    unittest.main()

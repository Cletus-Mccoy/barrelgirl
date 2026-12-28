#!/usr/bin/env python3
"""Tests for the Chat / Utility lanes and the utility score (barrelgirl card 42): lane assignment, the weighted utility score and its
completeness, utility readiness capped at the utility lane's max context, lane-aware evidence and gaps, and that the chat lane judges a
large model exactly as before."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[1] / "barrelgirl"
sys.path.insert(0, str(FILES))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench_atlas  # noqa: E402
import bench_atlas_page  # noqa: E402
import history  # noqa: E402
import standard  # noqa: E402
import utility as ut  # noqa: E402
import utility_prompts as up  # noqa: E402
from test_bench_ui import a2a_run2, atlas_data, ladder_data, lrun, vbench_run  # noqa: E402

DREAM_V = up.HONCHO["version"] + " (" + up.HONCHO["commit"][:8] + ")"


def udata(model=None, scores=None, n=3, walls=None):
    """A utility result as utility.py writes it, on today's fixture. scores: {task: 0..1}."""
    scores = scores or {t: 0.5 for t in bench_atlas.UTILITY_WEIGHTS}
    walls = walls or {}
    d = {"suite": "utility", "fixture": {"hash": ut.fixture_hash(ut.DEFAULT_FIXTURE)}, "prompts": {"dream": {"version": DREAM_V}},
         "summary": {t: {"n": n if not isinstance(n, dict) else n[t], "score": s, "pass_rate": s, "mean_wall": walls.get(t, 10.0)} for t, s in scores.items()}}
    if model:
        d["model"] = model
    return d


def fe(**kw):
    return {"utility": [{"dir": "20261212-010000-u-utility", "when": "2026-12-12 01:00", "data": udata(**kw)}], "tasks": []}


def rungs(pairs, n=5):
    return [{"tokens": t, "label": f"{t // 1000}k", "best": b, "latest": b, "n": n} for t, b in pairs]


class LaneAssignment(unittest.TestCase):
    def test_params_decide(self):
        self.assertEqual(standard.lane_of(9)[0], "utility")
        self.assertEqual(standard.lane_of(16)[0], "utility")       # at the threshold
        self.assertEqual(standard.lane_of(16.5)[0], "chat")
        self.assertEqual(standard.lane_of(120, 3.0)[0], "chat")    # parameters win over a small GB figure

    def test_gb_fallback_when_params_unknown(self):
        self.assertEqual(standard.lane_of(None, 6.6)[0], "utility")
        self.assertEqual(standard.lane_of(None, 17.0)[0], "utility")
        self.assertEqual(standard.lane_of(None, 17.1)[0], "chat")
        self.assertIn("parameters unknown", standard.lane_of(None, 6.6)[1])

    def test_unknown_stays_chat(self):
        self.assertEqual(standard.lane_of(None, None), ("chat", "size unknown"))

    def test_override(self):
        self.assertEqual(standard.lane_of(9, 6, "chat")[0], "chat")
        self.assertEqual(standard.lane_of(70, 40, "utility")[0], "utility")
        self.assertEqual(standard.lane_of(9, 6, "bogus")[0], "utility")   # an unknown lane name is ignored

    def test_lane_record_sources(self):
        name = lambda t: bench_atlas.lane_record(t, None, bench_atlas.model_params(t))["lane"]
        self.assertEqual(name("qwen3.5:9b"), "utility")
        self.assertEqual(name("qwen3-8b-64k:latest"), "utility")
        self.assertEqual(name("nanbeige4.1-3b"), "utility")
        self.assertEqual(name("Qwen/Qwen3-Next-80B-A3B-Instruct"), "chat")   # total parameters count, not active
        self.assertEqual(name("qwen3.8-flash-next:iq4xs"), "chat")            # KNOWN_PARAMS
        rec = bench_atlas.lane_record("mystery-model", {"gb": 5.2}, None)
        self.assertEqual((rec["lane"], rec["gb"]), ("utility", 5.2))
        self.assertEqual(bench_atlas.lane_record("mystery-model", {"gb": 40}, None)["lane"], "chat")
        self.assertEqual(bench_atlas.lane_record("mystery-model", None, None)["lane"], "chat")
        # weights.json params beat the name, and its lane key overrides the rule
        self.assertEqual(bench_atlas.lane_record("org/thing-8b", {"gb": 5, "params": 30}, {"total": 8.0})["lane"], "chat")
        self.assertEqual(bench_atlas.lane_record("org/thing-8b", {"gb": 5, "lane": "chat"}, {"total": 8.0})["why"], "set to chat in weights.json")

    def test_lane_rungs(self):
        self.assertEqual(standard.lane_rungs("utility"), [8000, 20000, 40000, 60000])
        self.assertEqual(standard.lane_rungs("chat"), standard.STANDARD["ladder"]["rungs"])


class UtilityScore(unittest.TestCase):
    def test_weighted_not_plain_mean(self):
        u = bench_atlas.utility_record(fe(scores={"graphify": 1.0, "compress": 0.0, "memorize": 0.0, "dream": 1.0}))
        self.assertEqual(u["all"], 60.0)   # (3 + 3) / 10; a plain mean would be 50
        self.assertEqual(u["by_task"], {"graphify": 100.0, "compress": 0.0, "memorize": 0.0, "dream": 100.0})
        self.assertTrue(u["complete"])

    def test_missing_task_is_missing_not_zero(self):
        u = bench_atlas.utility_record(fe(scores={"graphify": 1.0, "compress": 0.5}))
        self.assertEqual(u["all"], round(100 * (3 * 1.0 + 2 * 0.5) / 5, 1))
        self.assertEqual((u["n"], u["N"], u["complete"], u["missing"]), (2, 4, False, ["memorize", "dream"]))

    def test_complete_needs_the_standard_reps(self):
        u = bench_atlas.utility_record(fe(n={"graphify": 3, "compress": 3, "memorize": 2, "dream": 3}))
        self.assertFalse(u["complete"])
        self.assertEqual(u["low_reps"], ["memorize"])
        self.assertTrue(bench_atlas.utility_record(fe(n=3))["complete"])

    def test_seconds_stay_out_of_the_score(self):
        slow = bench_atlas.utility_record(fe(walls={"graphify": 400.0, "compress": 20.0, "memorize": 30.0, "dream": 150.0}))
        fast = bench_atlas.utility_record(fe(walls={"graphify": 4.0, "compress": 2.0, "memorize": 3.0, "dream": 15.0}))
        self.assertEqual(slow["all"], fast["all"])
        self.assertEqual((slow["secs"], fast["secs"]), (600.0, 24.0))
        self.assertEqual(slow["wall"]["graphify"], 400.0)


class UtilityReadiness(unittest.TestCase):
    U = {"all": 80.0, "complete": True}

    def test_rungs_above_64k_are_ignored(self):
        lg = {"rungs": rungs([(8000, 100), (20000, 100), (40000, 90), (60000, 75), (80000, 10), (130000, 0)])}
        g = bench_atlas.utility_ready(self.U, lg, None)
        self.assertEqual((g["score"], g["ctx_min"], g["ctx_at"], g["depth"]), (60.0, 75, "60k", 60000))
        self.assertFalse(g["provisional"] or g["partial"])

    def test_a_64k_model_is_not_penalised_for_missing_130k(self):
        lg = {"rungs": rungs([(8000, 100), (20000, 100), (40000, 100), (60000, 100)]), "max_tokens": 60000}
        g = bench_atlas.utility_ready(self.U, lg, None)
        self.assertEqual(g["score"], 80.0)
        self.assertFalse(g["provisional"])

    def test_a_40k_model_is_provisional(self):
        g = bench_atlas.utility_ready(self.U, {"rungs": rungs([(8000, 100), (20000, 95), (40000, 90)])}, None)
        self.assertEqual(g["score"], 72.0)
        self.assertTrue(g["provisional"])

    def test_partial_when_tests_or_rungs_are_short(self):
        self.assertTrue(bench_atlas.utility_ready({"all": 80.0, "complete": False}, {"rungs": rungs([(8000, 100), (60000, 100)])}, None)["partial"])
        self.assertTrue(bench_atlas.utility_ready(self.U, {"rungs": rungs([(8000, 100), (20000, 100), (40000, 100), (60000, 100)], n=2)}, None)["partial"])

    def test_v2_stands_in_and_nothing_without_a_ladder(self):
        l2 = {"rungs": rungs([(10000, 90), (30000, 70)])}
        g = bench_atlas.utility_ready(self.U, None, l2)
        self.assertEqual((g["score"], g["v2"], g["provisional"]), (56.0, True, True))
        self.assertIsNone(bench_atlas.utility_ready(self.U, None, None))
        self.assertIsNone(bench_atlas.utility_ready(None, {"rungs": rungs([(8000, 100)])}, None))


class LaneEvidence(unittest.TestCase):
    LADDER64 = {"rungs": [{"tokens": t, "label": f"{t // 1000}k", "n": 5} for t in (8000, 20000, 40000, 60000)], "max_tokens": 60000}
    SPEED = {"best": {"src": "speed suite"}}

    def test_utility_lane_parts_and_no_agent_requirement(self):
        ev = bench_atlas.evidence_record(fe(n=3), None, self.LADDER64, {"max_tokens": 40000, "sessions": 5}, None, lane="utility", sp=self.SPEED)
        self.assertEqual([p["name"] for p in ev["parts"]], ["speed", "context ladder", "ladder v2", "utility", "agent tasks"])
        self.assertEqual({p["name"]: p["max"] for p in ev["parts"]}["context ladder"], 6.0)   # rungs 8k to 60k: 1 + 1 + 2 + 2
        self.assertEqual(ev["thin"], ["no agent tasks"])   # no agent cells, no agent load, no 130k complaint
        # utility tests count 5 x their weights (50) and only the medium agent tasks judge (2+2+2+2 x 3 profiles = 24)
        self.assertEqual(ev["pct"], round(100 * (4 + 6 + 12 + 50) / (4 + 6 + 12 + 50 + 24)))

    def test_utility_tests_are_the_largest_utility_lane_part(self):
        ev = bench_atlas.evidence_record(fe(n=3), None, self.LADDER64, None, None, lane="utility", sp=self.SPEED)
        mx = {p["name"]: p["max"] for p in ev["parts"]}
        self.assertEqual((mx["utility"], mx["agent tasks"]), (50.0, 24.0))
        self.assertEqual(max(mx, key=mx.get), "utility")
        chat = bench_atlas.evidence_record(fe(n=3), None, self.LADDER64, None)
        self.assertEqual({p["name"]: p["max"] for p in chat["parts"]}["utility"], 10.0)   # the chat lane keeps weight 1

    def test_utility_lane_judges_only_the_medium_agent_tasks(self):
        self.assertEqual(standard.lane_tasks("utility"), ["multistep", "discovery", "verify", "ambiguity"])
        self.assertEqual(len(standard.lane_tasks("chat")), 7)
        medium = {(p, t): {"n": 3} for p in bench_atlas.TASK_PROFILES for t in standard.lane_tasks("utility")}
        hard = {(p, t): {"n": 3} for p in bench_atlas.TASK_PROFILES for t in ("recovery", "stop", "longsession")}
        orig = bench_atlas.task_cells
        try:
            bench_atlas.task_cells = lambda fe_: dict(medium)
            ev = bench_atlas.evidence_record(fe(n=3), None, self.LADDER64, None, None, lane="utility", sp=self.SPEED)
            self.assertEqual({p["name"]: p["earned"] for p in ev["parts"]}["agent tasks"], 24.0)
            self.assertEqual(bench_atlas.lane_task_cover({}, "utility"), (12, 12, True))
            self.assertFalse(bench_atlas.lane_task_cover({}, "chat")[2])   # chat still wants the hard tasks
            bench_atlas.task_cells = lambda fe_: dict(hard)   # hard tasks alone earn nothing in the utility lane
            ev = bench_atlas.evidence_record(fe(n=3), None, self.LADDER64, None, None, lane="utility", sp=self.SPEED)
            self.assertEqual({p["name"]: p["earned"] for p in ev["parts"]}["agent tasks"], 0.0)
            self.assertIn("no agent tasks", ev["thin"])
        finally:
            bench_atlas.task_cells = orig

    def test_chat_lane_is_the_full_standard(self):
        ev = bench_atlas.evidence_record({"tasks": []}, None, self.LADDER64, None)
        self.assertEqual([p["name"] for p in ev["parts"]], ["agents", "context ladder", "ladder v2", "agent tasks", "agent load", "utility"])
        self.assertIn("context ladder only to 60k", ev["thin"])
        self.assertEqual(ev["lane"], "chat")


def lane_runs(root):
    """A large vLLM model with the full chat-lane results and a small Ollama-named model with speed, a ladder to 60k and utility tests."""
    big, small = "Org/Big-70B", "qwen3-8b-64k:latest"
    lad64 = ladder_data(small, tool=(1.0, 1.0, 0.9, 0.8), loop=(0, 0, 0, 0), tokens=(8000, 20000, 40000, 60000), bad=(0, 0, 0, 0))
    runs = [vbench_run("20261202-010000-speed-big", 10, big, 40.0, 200.0), vbench_run("20261202-010100-speed-small", 11, small, 90.0, 300.0),
            a2a_run2("20261202-020000-a2a-big", 20, big, "hermes", True),
            lrun("20261202-030000-ladder-big", 30, ladder_data(big, tool=(1.0, 1.0, 0.9), loop=(0, 0, 0)), None, model=big),
            lrun("20261202-030100-ladder-small", 31, lad64, None, model=small)]
    u = lrun("20261212-010000-small-utility", 40, None, None, model=small)
    u["utility"] = [udata(model=small, scores={"graphify": 0.9, "compress": 0.7, "memorize": 0.6, "dream": 0.5})]
    runs.append(u)
    for r in runs:
        r["path"] = str(root / r["dir"])
    return runs


class LaneAtlas(unittest.TestCase):
    def build(self):
        with tempfile.TemporaryDirectory() as t:
            return bench_atlas.build(lane_runs(Path(t)), history)

    def test_records_carry_their_lane(self):
        ents = {r["title"]: r for r in self.build()["modes"]["std"]["ents"]}
        small = next(r for k, r in ents.items() if "8b" in k.lower())
        big = next(r for k, r in ents.items() if "70b" in k.lower())
        self.assertEqual((small["lane"], big["lane"]), ("utility", "chat"))
        self.assertEqual(small["utility"]["all"], round(100 * (3 * .9 + 2 * .7 + 2 * .6 + 3 * .5) / 10, 1))
        self.assertEqual(small["uready"]["score"], round(small["utility"]["all"] * 80 / 100, 1))
        self.assertEqual(small["uready"]["ctx_at"], "60k")
        self.assertNotIn("agents", small["gaps"])
        self.assertNotIn("production", small["gaps"])
        self.assertNotIn("agent load speed", small["gaps"])
        self.assertEqual(small["evidence"]["lane"], "utility")
        self.assertIn("Utility readiness", small["read"]["text"])

    def test_chat_lane_unchanged_for_a_large_model(self):
        """The chat lane judges a large model exactly as before card 42: readiness, evidence, gaps and read."""
        big = next(r for r in self.build()["modes"]["std"]["ents"] if r["lane"] == "chat")
        self.assertEqual(big["ready"]["score"], round(big["agents"]["best"] * big["ladder"]["min"] / 100, 1))
        self.assertTrue(big["ready"]["provisional"])   # ladder to 60k is provisional on the chat bar, as before
        self.assertEqual(big["ready"]["cells_short"], "3 of 9 agent cells")
        self.assertIn("provisional: context only to 60k, only 3 of 9 agent cells", big["read"]["text"])
        self.assertEqual([p["name"] for p in big["evidence"]["parts"]], ["agents", "context ladder", "ladder v2", "agent tasks", "agent load", "utility"])
        self.assertEqual(big["evidence"]["parts"][1]["max"], float(sum(bench_atlas.LADDER_WEIGHTS.values())))
        self.assertEqual(big["gaps"], ["agent cells (3 of 9)", "ladder v2 (multi-step)", "agent tasks", "agent load speed", "utility tests", "production"])
        self.assertIn("context ladder only to 60k", big["evidence"]["thin"])
        self.assertTrue(big["read"]["text"].startswith("Readiness"))

    def test_page_has_the_lane_switch(self):
        page = history.render(lane_runs(Path("/nonexistent")))
        self.assertIn("lanePills", page)
        self.assertIn("'utility'", page)
        self.assertIn("Utility readiness: weighted utility score x weakest context rung to 64k", page)
        lanes = {r["lane"] for r in atlas_data(page)["modes"]["std"]["ents"]}
        self.assertEqual(lanes, {"chat", "utility"})

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_page_script_parses(self):
        js = bench_atlas_page.JS.replace("__PURE__", bench_atlas_page.JS_PURE)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(js)
        try:
            subprocess.check_call(["node", "--check", f.name])
        finally:
            os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()

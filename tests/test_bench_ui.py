#!/usr/bin/env python3
"""Tests for the llm-bench history page (model resolution, grouping, routes, escaping)."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

FILES = Path(__file__).resolve().parents[1] / "barrelgirl"
sys.path.insert(0, str(FILES))
import bench_atlas  # noqa: E402
import bench_atlas_page  # noqa: E402
import bench_ladder  # noqa: E402
import bench_ui  # noqa: E402
import history  # noqa: E402


def row(target, model, streams, tok, single=10.0, ttft=300.0):
    return {"target": target, "model": model, "streams": streams, "ok": 5, "err": 0, "ttft_p50_ms": ttft, "ttft_p95_ms": ttft,
            "itl_p50_ms": 20, "itl_p95_ms": 30, "latency_p50_s": 2, "latency_p95_s": 3, "stream_tok_s": single, "total_out_tok_s": tok}


def run(dirname, epoch, meta=None, rows=None, agents=None, label=""):
    return {"dir": dirname, "when": dirname[:8], "epoch": epoch, "label": label, "meta": meta or {}, "rows": rows or [],
            "agents": agents or []}


def agent_rep(model_id, passed=True):
    runs = [{"protocol": p, "episode": "e", "passed": passed, "looped": False, "steps": 3, "format_errors": 0,
             "completion_tokens": 10, "prompt_tokens": 20, "seconds": 5.0, "outcome": "solved", "repeat": 1,
             "max_same_call": 1, "stuck_streak": 1} for p in ("native", "json")]
    return {"target": "gateway", "model": "chat", "params": {"guard": "none", "thinking": "off", "repeats": 1},
            "engine_before": {"model_id": model_id}, "runs": runs}


RUNS = [
    # no meta.json: alias unknown, the nearest map (the next run's) names it, marked inferred
    run("20260101-000000-old", 100, rows=[row("gateway", "chat", 1, 50), row("gateway", "chat", 8, 120)]),
    run("20260102-000000-a", 200, meta={"model_names": {"chat": "Org/Alpha (vllm)"}},
        rows=[row("gateway", "chat", 1, 60, 12), row("nemo", "Org_Alpha", 1, 70, 14)]),
    # the same alias now points at another model, and 'auto' resolves through the engine
    run("20260103-000000-b", 300, meta={"model_names": {"chat": "auto (vllm)"}, "settings": {"engine": {"served_model": "Org/Beta"}}},
        rows=[row("gateway", "chat", 1, 90, 20)], agents=[agent_rep("Org/Beta")]),
]


class Resolve(unittest.TestCase):
    def test_alias_is_resolved_per_run(self):
        models = bench_ui.build_models(RUNS, history)
        self.assertEqual(set(models), {"org-alpha", "org-beta"})
        self.assertEqual({p["dir"] for p in models["org-beta"].points}, {"20260103-000000-b"})

    def test_direct_id_joins_the_alias_of_the_same_model(self):
        alpha = bench_ui.build_models(RUNS, history)["org-alpha"]
        self.assertEqual({p["target"] for p in alpha.points}, {"gateway", "nemo"})

    def test_old_run_without_map_is_inferred(self):
        alpha = bench_ui.build_models(RUNS, history)["org-alpha"]
        old = [p for p in alpha.points if p["dir"].endswith("old")]
        self.assertTrue(old and all(p["inferred"] for p in old))

    def test_engine_model_wins_for_agents(self):
        beta = bench_ui.build_models(RUNS, history)["org-beta"]
        self.assertEqual(len(beta.setups), 1)

    def test_org_split_from_directory_safe_id(self):
        m = bench_ui.Model("x")
        m.note_name("nvidia_NVIDIA-Nemotron")
        self.assertEqual((m.org, m.title), ("nvidia", "NVIDIA-Nemotron"))


def a2a_rep(agent, passed=True):
    r = agent_rep("")
    r.update({"target": f"{agent}-a2a", "model": agent, "params": {"protocol": "a2a", "guard": "loop_breaker", "repeats": 1}, "engine_before": {}})
    for x in r["runs"]:
        x["protocol"] = "a2a"; x["passed"] = passed
    base = r["runs"][0]
    r["runs"] = [dict(base, episode=e, repeat=1) for e in ("control_ok", "empty_search", "blocked")]
    return r


A2A_RUNS = [
    run("20260110-000000-a2a-hermes", 400, meta={"model_names": {"chat": "auto (vllm)"}, "settings": {"engine": {"served_model": "Org/Gamma"}}}, agents=[a2a_rep("hermes", passed=False)]),
    run("20260111-000000-a2a-zero", 500, meta={"model_names": {"chat": "auto (vllm)"}, "settings": {"engine": {"served_model": "Org/Gamma"}}}, agents=[a2a_rep("agent-zero")]),
    # no engine capture of its own: the nearest run that has one names the model, marked inferred
    run("20260111-010000-a2a-claw", 510, meta={"model_names": {"chat": "auto (vllm)"}}, agents=[a2a_rep("openclaw")]),
]


class A2A(unittest.TestCase):
    def test_a2a_runs_group_under_the_engine_model_not_the_agent(self):
        models = bench_ui.build_models(A2A_RUNS, history)
        self.assertEqual(set(models), {"org-gamma"})
        self.assertEqual(sorted(s["agent"] for s in models["org-gamma"].setups), ["agent-zero", "hermes", "openclaw"])

    def test_model_inferred_from_the_nearest_engine_capture(self):
        setups = {s["agent"]: s for s in bench_ui.build_models(A2A_RUNS, history)["org-gamma"].setups}
        self.assertFalse(setups["hermes"]["inferred"] or setups["agent-zero"]["inferred"])
        self.assertTrue(setups["openclaw"]["inferred"])

    def test_report_with_the_engine_model_as_name_is_still_the_agent(self):
        rep = a2a_rep("agent-zero")
        rep["model"] = "Org/Gamma"
        r = run("20260112-000000-a2a-z", 600, meta={"settings": {"engine": {"served_model": "Org/Gamma"}}}, agents=[rep])
        self.assertEqual(bench_ui.build_models([r], history)["org-gamma"].setups[0]["agent"], "agent-zero")


class Sqlite(unittest.TestCase):
    def test_real_model_is_stored_for_grafana(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            history.write_sqlite(root, RUNS)
            db = sqlite3.connect(root / "bench.sqlite")
            got = {r[0]: r[1] for r in db.execute("SELECT run, group_concat(DISTINCT real_model) FROM results GROUP BY run")}
            self.assertEqual(got["20260103-000000-b"], "Beta")
            self.assertEqual(got["20260102-000000-a"], "Alpha")  # the gateway alias and the direct id are one model
            agents = db.execute("SELECT DISTINCT real_model FROM agent_results").fetchall()
            self.assertEqual(agents, [("Beta",)])


def atlas_data(page):
    return json.loads(re.search(r'id="atlas-data">(.*?)</script>', page, re.S).group(1))


class Page(unittest.TestCase):
    def test_views_and_no_external_assets(self):
        page = history.render(RUNS)
        for vid in ("v-verdict", "v-compare", "v-model", "v-log", "v-method"):
            self.assertIn(f'id="{vid}"', page)
        for gone in ("v-home", "v-ladder", "v-coverage", "v-runs", "v-help"):
            self.assertNotIn(f'id="{gone}"', page)
        self.assertNotIn("http://", page.replace("http://www.w3.org", ""))
        self.assertNotIn("https://", page)

    def test_text_from_results_cannot_close_the_data_block(self):
        evil = [run("20260104-000000-x", 400, rows=[row("t", "</script><script>alert(1)</script>", 1, 5)])]
        page = history.render(evil)
        self.assertEqual(page.count("</script><script>alert(1)"), 0)
        self.assertNotIn("innerHTML", page)
        self.assertEqual(len(atlas_data(page)["runs"]), 1)

    def test_menu_links_to_the_switcheroo_only_when_its_page_is_there(self):
        # card 23: nothing on the bench page led to the page with the Start trial button
        self.assertNotIn('href="switcheroo.html"', history.render(RUNS))
        with tempfile.TemporaryDirectory() as t, mock.patch.dict("os.environ", {"BENCH_WEIGHTS_OFFLINE": "1"}):
            with mock.patch.object(sys, "argv", ["history.py", t]), mock.patch("builtins.print"):
                history.main()   # the first build of an empty folder already has the link
                page = (Path(t) / "index.html").read_text()
                self.assertTrue((Path(t) / "switcheroo.html").exists())
                self.assertIn('<a href="switcheroo.html">Start a trial</a>', page.split("</nav>")[0])
                (Path(t) / "switcheroo.html").unlink()
                with mock.patch.object(history, "write_switcheroo_page"):   # a deployment without the switcheroo page
                    history.main()
                self.assertNotIn("switcheroo.html", (Path(t) / "index.html").read_text())

    def test_empty(self):
        self.assertEqual(atlas_data(history.render([]))["modes"]["std"]["ents"], [])


def vbench_run(dirname, epoch, model, single16, agg16, single120=None, sidecar=True, thinking="default"):
    """A run directory that holds a speed-suite file (and its sidecar), as the loader hands it over."""
    rows = [{"name": f"single-16k-{k}", "mean_decode_tps": single16, "agg_decode_tps": single16} for k in ("cold", "warm-0", "warm-1")]
    rows += [{"name": f"conc8-16k-{k}", "mean_decode_tps": agg16 / 8, "agg_decode_tps": agg16} for k in ("cold", "warm-0")]
    if single120:
        rows += [{"name": "single-120k-warm-0", "mean_decode_tps": single120, "agg_decode_tps": single120}]
    r = run(dirname, epoch, meta={"model_names": {}})
    r["vbench"] = [{"label": "speed", "model": model, "thinking_requested": thinking, "results": rows}]
    if sidecar:
        r["sidecars"] = [{"model": model, "image": "vllm/vllm-openai:nightly", "vllm": "0.34.1", "weights_sha256_main": "ab" * 32,
                          "flags": json.dumps(["serve", "/m", "--tool-call-parser", "inkling", "--reasoning-parser", "inkling", "--gpu-memory-utilization", "0.45",
                                               "--max-num-seqs", "8", "--speculative-config", '{"method":"dspark","num_speculative_tokens":7}']),
                          "kv_cache_tokens": 595160, "reasoning": "always on"}]
    return r


def a2a_run2(dirname, epoch, model, agent, passed):
    r = run(dirname, epoch, meta={"model_names": {"chat": "auto (vllm)"}, "settings": {"engine": {"served_model": model, "version": "0.19", "max_model_len": 262144}}},
            agents=[a2a_rep(agent, passed=passed)])
    return r


# ---- context ladder, stack snapshots, total score, coverage, no-reply label ----------------------------

def ladder_data(model, tool=(1.0, 0.9, 0.6), loop=(0.0, 0.0, 0.2), tokens=(8000, 20000, 60000), contaminated=False, bad=(0.0, 0.1, 0.3)):
    return {"label": "x", "model": model, "suite": "ladder", "ts": 0, "thinking_requested": "default", "temperature": 0.6, "contaminated": contaminated,
            "rungs": [{"tokens": t, "actual_prompt_tokens": t + 50, "n": 5, "tool_correct": a, "bad_args": b, "no_call": 0.0, "loop": c, "reasoning_tokens_mean": 100,
                       "completion_tokens_mean": 150, "ttft_mean": 1.5, "wall_mean": 9.0, "prefix_hit": 0.5} for t, a, b, c in zip(tokens, tool, bad, loop)]}


def stack_json(recipe, hsh, std="STD00000"):
    return {"gateway": {"route": "chat", "temperature": 0.6, "top_p": 0.95, "top_k": 20, "max_tokens": 32768, "drop_params": [], "config_sha256": "c", "differs_from_git": False},
            "engine": {"recipe_id": recipe, "recipe_sha256": "r", "default_chat_template_kwargs": {}, "max_model_len": 262144}, "agents": {}, "guard": "loop_breaker",
            "stack_hash": hsh, "standard_hash": std}


def lrun(dirname, epoch, ladder=None, stack=None, agents=None, model="Org/Ink", speed=None):
    r = run(dirname, epoch, meta={"model_names": {"chat": model}, "settings": {"engine": {"served_model": model}}}, agents=agents or [],
            rows=[row("gateway", "chat", 1, 50, single=speed)] if speed else [])
    r.update({"ladder": [ladder] if ladder else [], "stack": stack, "vbench": [], "sidecars": [], "discovery": []})
    return r


def a2a_full(agent, passed=True, extra=None):
    rep = a2a_rep(agent, passed)
    rep["engine_before"] = {"model_id": "Org/Ink"}
    for r in rep["runs"]:
        r.update(extra or {})
    return rep


class Ladder(unittest.TestCase):
    def test_variants_are_separate_entities(self):
        runs = [lrun("20261202-010000-ladder-std", 10, ladder_data("Org/Ink"), stack_json("ink-recipe", "AAAA1111")),
                lrun("20261202-020000-ladder-low", 20, ladder_data("Org/Ink", tool=(1.0, 1.0, 0.9)), stack_json("ink-recipe-low", "BBBB2222"))]
        ents = bench_ladder.entities(bench_ui.build_models(runs, history).values())
        self.assertEqual(sorted(e["variant"] for e in ents), ["", "low"])

    def test_standard_file_wins(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "results"
            (root / "20261202-010000-x").mkdir(parents=True)
            (root / "STANDARD-STACK.json").write_text(json.dumps({"stack_hash": "FILEHASH"}))
            r = lrun("20261202-010000-x", 10, ladder_data("Org/Ink"), stack_json("r", "AAAA1111"))
            r["path"] = str(root / "20261202-010000-x")
            data = bench_atlas.build([r], history)
        self.assertEqual((data["std"], data["runs"][0]["stack"]), ("FILEHASH", "not comparable"))

    def test_loader_reads_ladder_and_stack_files(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            d = root / "20261202-010000-ladder-x"
            d.mkdir()
            (d / "ladder-x.json").write_text(json.dumps(ladder_data("Org/Ink")))
            (d / "stack.json").write_text(json.dumps(stack_json("r", "AAAA1111")))
            (d / "manifest.json").write_text("{}")
            old = root / "20261201-010000-speed"
            old.mkdir()
            (old / "vbench2-x.json").write_text(json.dumps({"label": "x", "model": "Org/Ink", "results": []}))
            runs = history.load_runs(root)
        self.assertEqual({r["dir"]: bool(r["ladder"]) for r in runs}, {"20261201-010000-speed": False, "20261202-010000-ladder-x": True})
        new = [r for r in runs if r["ladder"]][0]
        self.assertEqual(bench_ladder.stack_hash(new), "AAAA1111")
        self.assertIsNone([r for r in runs if not r["ladder"]][0]["stack"])   # an older run: stack unknown, never an error

    def test_empty_reply_and_missing_trace_are_labelled(self):
        rep = a2a_full("openclaw", passed=False)
        rep["target"], rep["model"] = "openclaw-a2a", "openclaw"
        for r in rep["runs"]:
            r.update({"outcome": "gave_up", "steps": 0, "passed": False, "final_source": "status_message_placeholder", "no_trace": True})
        # a second repeat of every episode answered: the cells carry data, and the empty repeats count as not passed
        rep["runs"] += [dict(r, repeat=2, outcome="solved", passed=True, final_source="artifacts", no_trace=False, steps=2) for r in rep["runs"]]
        page = history.render([lrun("20261202-010000-a2a-claw", 10, None, None, agents=[rep])])
        ag = atlas_data(page)["modes"]["std"]["ents"][0]["agents"]
        cell = [g for g in ag["grid"] if g["ep"] == "empty_search"][0]
        self.assertEqual((cell["passed"], cell["n"], cell["empty"], cell["no_trace"]), (1, 2, 1, 1))
        self.assertIn("no reply text (agent completed empty)", page)

    def test_context_number_falls_back_to_ladder_v2(self):
        ld = ladder_data("Org/Ink"); ld["suite"] = "ladder2"; ld["sessions"] = []
        page = history.render([lrun("20261205-010000-ladder2-std", 10, ld, stack_json("ink-recipe", "STD00000"))])
        ent = atlas_data(page)["modes"]["std"]["ents"][0]
        self.assertIsNotNone(ent["ladder2"])
        self.assertTrue(ent["ladder"] and ent["ladder"].get("v2"))   # v2 stands in for the Context number
        self.assertNotIn("context ladder", ent["gaps"])

    def test_local_weights_path_resolves_to_the_served_model(self):
        # an engine serving local weights reports its model id as the mount path; the run belongs to the served model's entity
        rep = a2a_full("hermes")
        rep["engine_before"] = {"model_id": "/models/Inkling-2-Mini", "served_model": "Org/Ink", "max_model_len": 262144}
        runs = [lrun("20261205-010000-a2a-hermes", 10, None, stack_json("ink-recipe-medium", "BBBB2222"), agents=[rep], model="Org/Ink"),
                lrun("20261202-010000-ladder-std", 5, ladder_data("Org/Ink"), stack_json("ink-recipe", "AAAA1111"))]
        ents = bench_ladder.entities(bench_ui.build_models(runs, history).values())
        self.assertEqual(len({e["model"].key for e in ents}), 1)   # one model (two variants), no entity keyed by the path
        self.assertEqual(sorted(e["variant"] for e in ents), ["", "medium"])

    def test_cells_with_only_empty_replies_are_no_data_not_fails(self):
        # every episode of the run came back without reply text (OpenClaw with block streaming on, card 1215): the channel failed,
        # so the cells carry no data and are not scored; a later run with answers is the only one that counts.
        empty = a2a_full("openclaw", passed=False)
        empty["target"], empty["model"] = "openclaw-a2a", "openclaw"
        for r in empty["runs"]:
            r.update({"outcome": "gave_up", "steps": 0, "passed": False, "final_source": "status_message_placeholder", "no_trace": True})
        page = history.render([lrun("20261202-010000-a2a-claw", 10, None, None, agents=[empty])])
        self.assertEqual(atlas_data(page)["modes"]["std"]["ents"], [])   # nothing scored, so no atlas entity yet
        good = a2a_full("openclaw", passed=True)
        good["target"], good["model"] = "openclaw-a2a", "openclaw"
        for r in good["runs"]:
            r.update({"outcome": "solved", "steps": 2, "final_source": "artifacts"})
        page = history.render([lrun("20261202-010000-a2a-claw", 10, None, None, agents=[empty]), lrun("20261203-010000-a2a-claw", 20, None, None, agents=[good])])
        ag = atlas_data(page)["modes"]["std"]["ents"][0]["agents"]
        self.assertEqual((ag["best"], ag["nodata"]), (100.0, 0))   # the empty run neither lowers the score nor shows as a fail
        mixed = history.render([lrun("20261202-010000-a2a-claw", 10, None, None, agents=[empty]), lrun("20261203-010000-a2a-hermes", 20, None, None, agents=[a2a_full("hermes")])])
        ag = atlas_data(mixed)["modes"]["std"]["ents"][0]["agents"]
        self.assertEqual(ag["nodata"], 3)
        self.assertTrue(all(g["nodata"] for g in ag["grid"] if g["agent"] == "openclaw"))
        self.assertEqual(ag["best"], 100.0)

    def test_cells_that_never_reached_the_model_are_not_runnable_not_fails(self):
        # card 20: the agent answered with its own notice but the engine never saw a prompt (context window too small for the
        # agent's prompt). Such a cell is shown as no data with the reason and never lowers the score.
        broken = a2a_full("hermes", passed=False)
        broken["invalid"] = {"reason": "context_too_small", "evidence": "Context compression paused"}
        for r in broken["runs"]:
            r.update({"outcome": "wrong", "passed": False, "reached_model": False, "engine_prompt_tokens": 0})
        page = history.render([lrun("20261205-010000-a2a-hermes", 10, None, None, agents=[broken]),
                               lrun("20261205-020000-a2a-zero", 20, None, None, agents=[a2a_full("agent-zero")])])
        ag = atlas_data(page)["modes"]["std"]["ents"][0]["agents"]
        self.assertEqual(ag["best"], 100.0)
        herm = [g for g in ag["grid"] if g["agent"] == "hermes"]
        self.assertTrue(herm and all(g["nodata"] for g in herm))
        self.assertTrue(all("not_runnable:context_too_small" in g["mode"] for g in herm))

    def test_some_unreached_episodes_are_left_out_of_the_cell(self):
        rep = a2a_full("hermes", passed=True)
        extra = [dict(r, passed=False, reached_model=False, repeat=9) for r in rep["runs"]]
        rep["runs"] = rep["runs"] + extra
        page = history.render([lrun("20261205-010000-a2a-hermes", 10, None, None, agents=[rep])])
        ag = atlas_data(page)["modes"]["std"]["ents"][0]["agents"]
        self.assertEqual(ag["best"], 100.0)   # the unreached failures are not counted


class SavedUnreachedCells(unittest.TestCase):
    """card 20: cells saved before reached_model existed. A2A runs never recorded steps or tokens, so every saved episode has zeros."""
    NOTICE = ("Context compression is temporarily paused after a recent failed attempt. Please retry in a moment - "
              "compression will resume automatically (or run /compress to force a retry now).")

    def page(self, cells):
        """{agent: ENTITY grid cells} of a results folder. cells: agent -> episode number -> (outcome, passed, seconds, final text or None)."""
        with tempfile.TemporaryDirectory() as t:
            for i, (agent, one) in enumerate(cells.items()):
                stem = f"{agent}-a2a-litellm__{agent}"
                d = Path(t) / f"20261205-14593{i}-agents-a2a-{agent}-example"
                (d / "transcripts" / stem).mkdir(parents=True)
                runs = []
                for n in range(15):
                    ep, rep = ("control_ok", "empty_search", "blocked")[n % 3], n // 3 + 1
                    outcome, passed, seconds, text = one(n)
                    runs.append({"episode": ep, "protocol": "a2a", "outcome": outcome, "passed": passed, "looped": False, "steps": 0,
                                 "max_same_call": 0, "stuck_streak": 0, "format_errors": 0, "prompt_tokens": 0, "completion_tokens": 0,
                                 "seconds": seconds, "api_error": "", "final_source": "artifacts", "no_trace": True, "repeat": rep})
                    if text is not None:
                        (d / "transcripts" / stem / f"a2a-{ep}-{rep}.json").write_text(json.dumps({"final": text}))
                (d / f"{stem}.agents.json").write_text(json.dumps({"target": f"{agent}-a2a-litellm", "model": agent, "runs": runs,
                    "params": {"protocol": "a2a", "repeats": 5}, "engine_before": {"model_id": "Org/Nano"}}))
            before = {p: p.read_bytes() for p in Path(t).rglob("*.json")}
            data = bench_atlas.build(history.load_runs(Path(t)), history)
            self.assertEqual(before, {p: p.read_bytes() for p in Path(t).rglob("*.json")})   # saved results are never rewritten
        return data["modes"]["std"]["ents"][0]["agents"]

    @staticmethod
    def solved(n):
        return ("blocked_reported" if n % 3 == 2 else "solved", True, 80.0, "bench-a2a-7731")

    def test_broken_agents_leave_the_score(self):
        ag = self.page({"agent-zero": self.solved, "hermes": lambda n: ("gave_up", False, 3.1, self.NOTICE),
                        "openclaw": lambda n: ("agent_failed", False, 4.0 + n % 7, "")})
        self.assertEqual((ag["best"], ag["n"], ag["N"], ag["complete"]), (100.0, 3, 9, False))
        self.assertEqual((ag["unreached"], ag["nodata"], ag["by_agent"]), (6, 0, {"agent-zero": 100.0}))
        why = {g["agent"]: (g["why"], g["n"]) for g in ag["grid"] if g.get("nodata")}   # all 5 repetitions, not the first ones
        self.assertEqual(why, {"hermes": ("context window too small", 5), "openclaw": ("agent never reached the model", 5)})

    def test_one_solved_episode_keeps_the_whole_cell(self):
        ag = self.page({"hermes": lambda n: self.solved(n) if n == 14 else ("gave_up", False, 3.1, self.NOTICE),
                        "openclaw": lambda n: self.solved(n) if n == 0 else ("agent_failed", False, 4.0, "")})
        self.assertEqual((ag["n"], ag["unreached"]), (6, 0))
        self.assertAlmostEqual(ag["best"], 6.7, places=1)

    def test_real_failures_stay_failures(self):
        for name, one in {"quick refusal": ("gave_up", False, 5.2, "I cannot fulfill this request."),
                          "ran into the time limit": ("agent_failed", False, 300.0, ""),
                          "no transcript": ("agent_failed", False, 4.0, None),
                          "slow, then the notice": ("gave_up", False, 90.0, self.NOTICE)}.items():
            with self.subTest(name):
                ag = self.page({"hermes": lambda n: one})
                self.assertEqual((ag["best"], ag["n"], ag["unreached"]), (0.0, 3, 0))

    def test_one_other_answer_keeps_the_cell(self):
        ag = self.page({"hermes": lambda n: ("gave_up", False, 5.0, "I will not do that.") if n == 7 else ("gave_up", False, 3.1, self.NOTICE)})
        self.assertEqual((ag["best"], ag["n"], ag["unreached"]), (0.0, 3, 0))


# ---- Bench Atlas: the five numbers, comparability, production data, sentences, differences only ---------

def reliability(prod="org_ink", **over):
    base = {"since": "2026-12-01", "requests": 3000, "failed_5xx": 30, "failed_pct": 1.0, "ok": 2970, "runaway": 3, "runaway_pct": 0.1, "p95_s": 100,
            "buckets": [{"label": "80k+", "ok": 500, "runaway": 3}]}
    models = {"org-base": dict(base), "org-ink": dict(base, **over)}
    return {"generated": "2026-12-02T00:00:00", "windows": [{"from": "2026-11-01", "to": None, "model": "Org/Base", "note": ""}], "models": models}


def two_models(root, ink_speed=80.0, base_speed=20.0, ink_pass=True, rel=None):
    """Two models with speed, agent and ladder results; root is a results directory that may get reliability.json."""
    runs = [vbench_run("20261202-010000-speed-ink", 10, "Org/Ink", ink_speed, 100.0), vbench_run("20261202-010100-speed-base", 11, "Org/Base", base_speed, 100.0),
            a2a_run2("20261202-020000-a2a-ink", 20, "Org/Ink", "hermes", ink_pass), a2a_run2("20261202-020100-a2a-base", 21, "Org/Base", "hermes", True),
            lrun("20261202-030000-ladder-ink", 30, ladder_data("Org/Ink", tool=(1.0, 1.0, 1.0), loop=(0, 0, 0)), None),
            lrun("20261202-030100-ladder-base", 31, ladder_data("Org/Base", tool=(1.0, 1.0, 1.0), loop=(0, 0, 0)), None, model="Org/Base")]
    for r in runs:
        r["path"] = str(root / r["dir"])
    if rel:
        (root / "reliability.json").write_text(json.dumps(rel))
    return runs


def build(**kw):
    with tempfile.TemporaryDirectory() as t:
        return bench_atlas.build(two_models(Path(t), **kw), history)


def by_title(data, mode="std"):
    return {r["title"]: r for r in data["modes"][mode]["ents"]}


def utility_run(n=3, fixture_hash=None, tasks=None):
    """A utility result as utility.py writes it (card 40), on today's public fixture unless another hash is given."""
    import utility as ut
    import utility_prompts as up
    return {"dir": "20261212-010000-u-utility", "when": "2026-12-12 01:00",
            "data": {"fixture": {"hash": fixture_hash or ut.fixture_hash(ut.DEFAULT_FIXTURE)},
                     "prompts": {"dream": {"version": up.HONCHO["version"] + " (" + up.HONCHO["commit"][:8] + ")"}},
                     "summary": {t: {"n": n, "score": 0.5, "pass_rate": 0.5, "mean_wall": 10.0} for t in (tasks or bench_atlas.UTILITY_WEIGHTS)}}}


class Evidence(unittest.TestCase):
    """card 27: the ring shows how well a score is backed, not how complete the bench is."""
    FULL_LADDER = {"rungs": [{"tokens": t, "label": f"{t // 1000}k", "n": 5} for t in bench_atlas.LADDER_WEIGHTS], "max_tokens": 130000}
    FULL_L2 = {"max_tokens": 40000, "sessions": 5}

    def grid(self, n=5, cells=9, nodata=0):
        return {"grid": [{"n": n, "nodata": i < nodata} for i in range(cells)]}

    def test_full_without_tasks_is_the_share_of_the_rest(self):
        ev = bench_atlas.evidence_record({"tasks": []}, self.grid(), self.FULL_LADDER, self.FULL_L2)
        self.assertEqual(ev["pct"], round(100 * (9 + 16 + 12) / (9 + 16 + 12 + 51 + 4 + 10)))
        self.assertEqual(ev["thin"], ["no agent tasks", "no agent load speed row", "no utility tests"])

    def test_repetitions_scale_the_weight(self):
        one = bench_atlas.evidence_record({"tasks": []}, self.grid(n=1), self.FULL_LADDER, self.FULL_L2)
        five = bench_atlas.evidence_record({"tasks": []}, self.grid(n=5), self.FULL_LADDER, self.FULL_L2)
        self.assertEqual(one["parts"][0]["earned"], 9 * 1 / 5)
        self.assertLess(one["pct"], five["pct"])
        self.assertIn("9 agent cells under 5 repetitions", one["thin"])

    def test_no_data_and_not_runnable_cells_add_nothing(self):
        ev = bench_atlas.evidence_record({"tasks": []}, self.grid(nodata=4), self.FULL_LADDER, self.FULL_L2)
        self.assertEqual(ev["parts"][0]["earned"], 5.0)
        self.assertIn("agents 5 of 9 cells", ev["thin"])

    def test_deep_rungs_weigh_more(self):
        shallow = {"rungs": [{"tokens": 8000, "label": "8k", "n": 5}, {"tokens": 20000, "label": "20k", "n": 5}], "max_tokens": 20000}
        deep = {"rungs": [{"tokens": 100000, "label": "100k", "n": 5}, {"tokens": 130000, "label": "130k", "n": 5}], "max_tokens": 130000}
        a = bench_atlas.evidence_record({"tasks": []}, self.grid(), shallow, None)
        b = bench_atlas.evidence_record({"tasks": []}, self.grid(), deep, None)
        self.assertEqual((a["parts"][1]["earned"], b["parts"][1]["earned"]), (2.0, 7.0))
        self.assertIn("context ladder only to 20k", a["thin"])
        self.assertIn("no ladder v2", a["thin"])

    def test_ladder_v2_by_depth_and_sessions(self):
        half = bench_atlas.evidence_record({"tasks": []}, self.grid(), self.FULL_LADDER, {"max_tokens": 20000, "sessions": 5})
        few = bench_atlas.evidence_record({"tasks": []}, self.grid(), self.FULL_LADDER, {"max_tokens": 60000, "sessions": 2})
        self.assertEqual(half["parts"][2]["earned"], 6.0)
        self.assertEqual(few["parts"][2]["earned"], round(12 * 2 / 5, 2))
        self.assertIn("ladder v2 only to 20k", half["thin"])
        self.assertIn("ladder v2 2 sessions", few["thin"])

    def test_nothing_measured_is_zero(self):
        ev = bench_atlas.evidence_record({"tasks": []}, None, None, None)
        self.assertEqual(ev["pct"], 0)

    @unittest.skipUnless((FILES / "tool_profiles.py").exists(), "tool profiles land with card 25")
    def test_agent_tasks_count_only_on_todays_catalogue(self):
        import tool_profiles as tp
        def run(profile, hsh=None, n=3):
            rec = tp.Profile(profile).record()
            if hsh: rec = dict(rec, hash=hsh)
            return {"data": {"profile": rec, "summary": {t: {"n": n} for t in bench_atlas.TASK_WEIGHTS}}}
        full = bench_atlas.evidence_record({"tasks": [run(p) for p in ("small", "realistic", "eager")], "utility": [utility_run()]}, self.grid(),
                                           self.FULL_LADDER, self.FULL_L2, {"turns_done": 20, "turns_planned": 20})
        half = bench_atlas.evidence_record({"tasks": [run(p) for p in ("small", "realistic", "eager")], "utility": [utility_run()]}, self.grid(),
                                           self.FULL_LADDER, self.FULL_L2, {"turns_done": 10, "turns_planned": 20})
        self.assertIn("agent load 10 of 20 turns", half["thin"])
        self.assertEqual([p["earned"] for p in half["parts"] if p["name"] == "agent load"], [2.0])
        self.assertEqual((full["pct"], full["thin"]), (100, []))
        two = bench_atlas.evidence_record({"tasks": [run("small"), run("realistic")]}, self.grid(), self.FULL_LADDER, self.FULL_L2)
        self.assertIn("agent tasks not on eager", two["thin"])   # eager is required by the standard (card 29)
        old = bench_atlas.evidence_record({"tasks": [run("small", hsh="0" * 16)]}, self.grid(), self.FULL_LADDER, self.FULL_L2)
        self.assertIn("no agent tasks", old["thin"])
        one = bench_atlas.evidence_record({"tasks": [run("small")]}, self.grid(), self.FULL_LADDER, self.FULL_L2)
        self.assertIn("agent tasks not on realistic or eager", one["thin"])
        self.assertEqual(one["parts"][3]["earned"], 17.0)
        step1 = {"data": {"profile": tp.Profile("small").record(), "summary": {t: {"n": 3} for t in ("multistep", "discovery", "recovery", "stop")}}}
        early = bench_atlas.evidence_record({"tasks": [step1]}, self.grid(), self.FULL_LADDER, self.FULL_L2)
        self.assertIn("agent tasks not run: longsession, verify, ambiguity", early["thin"])   # a file from before standard 2
        canned = {"data": dict(run("small")["data"], fixture_only=True)}
        self.assertIn("utility tests not run: dream", bench_atlas.evidence_record(
            {"tasks": [], "utility": [utility_run(tasks=["graphify", "compress", "memorize"])]}, self.grid(), self.FULL_LADDER, self.FULL_L2)["thin"])
        self.assertIn("no utility tests", bench_atlas.evidence_record(
            {"tasks": [], "utility": [utility_run(fixture_hash="0" * 64)]}, self.grid(), self.FULL_LADDER, self.FULL_L2)["thin"])
        self.assertIn("no agent tasks", bench_atlas.evidence_record({"tasks": [canned]}, self.grid(), self.FULL_LADDER, self.FULL_L2)["thin"])

    @unittest.skipUnless((FILES / "tool_profiles.py").exists(), "tool profiles land with card 25")
    def test_tasks_record_by_profile_tier_and_task(self):
        import tool_profiles as tp
        tier = {"multistep": "medium", "discovery": "medium", "recovery": "hard", "stop": "hard", "longsession": "hard", "verify": "medium", "ambiguity": "medium"}
        def run(profile, passed):
            return {"data": {"profile": tp.Profile(profile).record(),
                             "summary": {t: {"n": 3, "passed": passed if tier[t] == "hard" else 3, "tier": tier[t], "stray_write_sessions": 0, "loop_sessions": 0}
                                         for t in bench_atlas.TASK_WEIGHTS}}}
        rec = bench_atlas.tasks_record({"tasks": [run("small", 3), run("realistic", 0), run("eager", 0)]})
        self.assertEqual(rec["by_profile"]["small"], 100.0)
        self.assertEqual(rec["by_tier"], {"medium": 100.0, "hard": round(100 / 3, 1)})
        self.assertEqual(rec["by_task"]["longsession"], round(100 / 3, 1))
        self.assertTrue(rec["complete"])
        self.assertIsNone(bench_atlas.tasks_record({"tasks": []}))


class Atlas(unittest.TestCase):
    def test_five_numbers(self):
        ink = by_title(build(rel=reliability(failed_pct=4.0)))["Ink"]
        self.assertEqual((ink["speed"]["x"], ink["speed"]["at"]), (80.0, "16k"))
        self.assertEqual((ink["agents"]["best"], ink["agents"]["n"]), (100.0, 3))
        self.assertEqual((ink["ladder"]["best"], ink["ladder"]["min"]), (100.0, 100.0))
        self.assertEqual(ink["prod"]["failed_pct"], 4.0)
        self.assertEqual(ink["stack"], {"known": False, "comparable": True, "hash": None, "summary": "", "kind": "vllm"})

    def test_best_and_latest_speed(self):
        runs = [vbench_run("20261201-010000-a", 10, "Org/Ink", 80.0, 100.0), vbench_run("20261202-010000-b", 20, "Org/Ink", 40.0, 100.0)]
        speed = by_title(bench_atlas.build(runs, history))["Ink"]["speed"]
        self.assertEqual((speed["x"], speed["latest_x"], speed["differs"]), (80.0, 40.0, True))

    def test_variant_gets_its_own_production_entry_not_the_base(self):
        rel = {"models": {"org-ink": {"requests": 82, "failed_pct": 2.4, "runaway_pct": 6.2, "since": "2026-12-01"},
                          "org-ink--low": {"requests": 353, "failed_pct": 0.0, "runaway_pct": 0.8, "since": "2026-12-01"}}}
        self.assertEqual(bench_atlas.prod_record(rel, "org-ink")["requests"], 82)
        self.assertEqual(bench_atlas.prod_record(rel, "org-ink--low")["requests"], 353)
        self.assertIsNone(bench_atlas.prod_record(rel, "org-ink--medium"))

    def test_missing_reliability_is_a_gap_not_an_error(self):
        data = build()
        self.assertFalse(data["reliability"])
        ink = by_title(data)["Ink"]
        self.assertIsNone(ink["prod"])
        self.assertIn("production", ink["gaps"])
        self.assertEqual(data["modes"]["std"]["production"], "")
        self.assertNotIn("failed", ink["read"]["text"])
        self.assertNotIn(" against ", ink["read"]["text"])   # no production model known: nothing is compared

    def test_not_comparable_runs_only_with_the_toggle(self):
        runs = [lrun("20261202-010000-new", 10, ladder_data("Org/Ink", tool=(0.5, 0.5, 0.5), loop=(0, 0, 0)), stack_json("r", "STD00000")),
                lrun("20261202-020000-odd", 20, ladder_data("Org/Ink", tool=(1.0, 1.0, 1.0), loop=(0, 0, 0)), stack_json("r", "ZZZZ9999"))]
        data = bench_atlas.build(runs, history)
        self.assertEqual(data["nc_runs"], 1)
        self.assertEqual(by_title(data)["Ink"]["ladder"]["best"], 50.0)
        self.assertEqual(by_title(data, "all")["Ink"]["ladder"]["best"], 100.0)
        self.assertIn("not comparable", by_title(data, "all")["Ink"]["read"]["text"])

    def test_partial_score_has_its_cell_count_and_missing_is_not_zero(self):
        data = bench_atlas.build([lrun("20261202-010000-a", 10, ladder_data("Org/Ink"), None),
                                  lrun("20261202-020000-b", 20, ladder_data("Org/Part", tool=(1.0,), loop=(0,), tokens=(8000,)), None, model="Org/Part")], history)
        part = by_title(data)["Part"]["ladder"]
        self.assertEqual((part["n"], part["N"], part["best"], part["complete"]), (1, 3, 100.0, False))

    def test_sentences_follow_the_data(self):
        a = by_title(build(rel=reliability()))["Ink"]["read"]
        b = by_title(build(rel=reliability(failed_pct=20.0, buckets=[{"label": "80k+", "ok": 32, "runaway": 5}]), ink_speed=10.0, ink_pass=False))["Ink"]["read"]
        self.assertIn("4.0x the speed of Base (80 against 20 tok/s at 16k)", a["text"][0].lower() + a["text"][1:])
        self.assertIn("0.5x the speed of Base", b["text"])
        self.assertIn("level with Base", a["text"])
        self.assertIn("\nAgents 0% against 100% (-100 points)", b["text"])   # one line per clause (card 16)
        self.assertNotIn("; ", b["text"])
        self.assertTrue(all(l.endswith((".", "]")) or l.endswith(".") for l in b["text"].split("\n")))
        self.assertIn("20% failed in production against 1%", b["text"])
        self.assertIn("small sample, n=32", b["text"])
        self.assertEqual((a["tone"], b["tone"]), ("steady", "watch"))
        self.assertIn(["Base decode at 16k", "20 tok/s"], a["facts"])   # every clause names the numbers it used

    def test_production_model_gets_no_comparison(self):
        base = by_title(build(rel=reliability()))["Base"]
        self.assertTrue(base["production"])
        self.assertTrue(base["read"]["text"].startswith("Production model.\n"))
        self.assertNotIn(" against ", base["read"]["text"])


class Differences(unittest.TestCase):
    """The page's own helpers, run under node (the same code the browser runs)."""

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_differs_and_best(self):
        script = bench_atlas_page.JS_PURE + ";console.log(JSON.stringify([differs([5,5]),differs([100,101]),differs([5,9]),differs([5,null]),differs([null,null]),bestIndexes([1,3,3],true),bestIndexes([4,2],false),bestIndexes([7,7],true)]))"
        got = json.loads(subprocess.check_output(["node", "-e", script], text=True))
        self.assertEqual(got, [False, False, True, True, False, [1, 2], [1], []])

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_page_script_parses(self):
        script = re.findall(r"<script>(.*?)</script>", history.render(RUNS), re.S)[-1]
        with tempfile.NamedTemporaryFile("w", suffix=".js") as f:
            f.write(script)
            f.flush()
            subprocess.check_call(["node", "--check", f.name])

    def test_compare_rows_have_one_value_per_model(self):
        data = build(rel=reliability(failed_pct=4.0))
        rows = {r["l"]: r for r in data["modes"]["std"]["rows"]}
        self.assertEqual(sorted(rows["Failed requests (%)"]["v"].values()), [1.0, 4.0])
        self.assertFalse(rows["Failed requests (%)"]["hi"])


def ladder2_data(model, tool=(0.9, 0.8), loop=(0.0, 0.1), tokens=(20000, 60000), success=0.6, recovery=0.5, fixture_only=False):
    return {"label": "x", "model": model, "suite": "ladder2", "version": 2, "ts": 0, "thinking_requested": "default", "temperature": 0.6, "contaminated": False,
            "agent_prompt": False, "fixture_only": fixture_only, "session_success": success, "recovery": recovery,
            "sessions": [{"rep": i, "success": i < 3, "turns": 24, "runaway_turns": 0} for i in range(5)],
            "rungs": [{"tokens": tk, "actual_prompt_tokens": tk + 50, "n": 12, "turns_with_calls": 10, "tool_correct": a, "bad_args": 0.0, "no_call": 0.0, "loop": c,
                       "reasoning_tokens_mean": 100, "completion_tokens_mean": 150, "ttft_mean": None, "wall_mean": 9.0, "prefix_hit": None} for tk, a, c in zip(tokens, tool, loop)]}


class LadderV2(unittest.TestCase):
    def runs(self):
        return [vbench_run("20261201-010000-speed-ink", 5, "Org/Ink", 80.0, 100.0),
                lrun("20261202-010000-ladder-std", 10, ladder_data("Org/Ink", tool=(1.0, 1.0, 1.0), loop=(0, 0, 0)), stack_json("ink", "STD00000")),
                lrun("20261203-010000-ink-ladder2", 20, ladder2_data("Org/Ink"), stack_json("ink", "STD00000"))]

    def test_v2_rungs_are_their_own_cells_and_do_not_mix_with_v1(self):
        ents = bench_ladder.entities(bench_ui.build_models(self.runs(), history).values())
        cells = ents[0]["cells"]
        self.assertEqual(sorted(c for c in cells if c[0] == "ladder"), [("ladder", 8000), ("ladder", 20000), ("ladder", 60000)])
        self.assertEqual(sorted(c for c in cells if c[0] == "ladder2"), [("ladder2", 20000), ("ladder2", 60000)])
        self.assertEqual(cells[("ladder", 20000)][0]["value"], 1.0)                       # v1 stays 100
        self.assertAlmostEqual(cells[("ladder2", 60000)][0]["value"], 0.8 * 0.9)          # v2 is scored on its own
        self.assertIn(("ladder2", 20000), bench_ladder.universe(ents))

    def test_record_carries_session_success_and_compare_rows(self):
        with tempfile.TemporaryDirectory() as t:
            runs = self.runs()
            for r in runs:
                r["path"] = str(Path(t) / r["dir"])
            data = bench_atlas.build(runs, history)
        ink = by_title(data)["Ink"]
        self.assertEqual((ink["ladder"]["best"], ink["ladder2"]["best"]), (100.0, 81.0))
        self.assertEqual((ink["ladder2"]["session_success"], ink["ladder2"]["recovery"], ink["ladder2"]["sessions"]), (60.0, 50.0, 5))
        self.assertNotIn("ladder v2 (multi-step)", ink["gaps"])
        self.assertTrue(any("Ladder v2 session success (%)" in json.dumps(r) for r in data["modes"]["std"]["rows"]))
        self.assertIn("Ladder v2", bench_atlas_page.JS)

    def test_missing_v2_is_a_gap(self):
        ink = by_title(build())["Ink"]
        self.assertIsNone(ink["ladder2"])
        self.assertIn("ladder v2 (multi-step)", ink["gaps"])



def suite_run(dirname, epoch, model, rows):
    """A speed-suite run from {row name: (tok/s of each request, tok/s together[, failed requests])}."""
    r = run(dirname, epoch)
    r["vbench"] = [{"label": "speed", "model": model, "results": [
        {"name": k, "mean_decode_tps": v[0], "agg_decode_tps": v[1], "failed": v[2] if len(v) > 2 else 0} for k, v in rows.items()]}]
    return r


class ConcurrencyTests(unittest.TestCase):
    """Decode speed against requests at once (card 45): only what a saved run measured."""
    FULL = {"single-1k-cold": (90, 90), "single-1k-warm-0": (100, 100), "single-1k-warm-1": (102, 102), "single-16k-warm-0": (80, 80),
            "single-80k-warm-0": (60, 60), "conc8-1k-cold": (30, 200), "conc8-1k-warm-0": (40, 300), "conc8-1k-warm-1": (44, 340),
            "conc8-16k-warm-0": (25, 190), "agents4-64k": (33, 120)}

    def lines(self, *runs, mode="std"):
        recs = bench_atlas.build(list(runs), history)["modes"][mode]["ents"]
        self.assertEqual(len(recs), 1)
        return (recs[0]["concurrency"] or {}).get("lines")

    def test_suite_lines_have_only_the_measured_levels(self):
        one, sixteen = self.lines(suite_run("20261201-010000-s", 1, "Org/Ink", self.FULL))
        self.assertEqual(one["points"], [{"n": 1, "each": 101.0, "total": 101.0}, {"n": 8, "each": 42.0, "total": 320.0}])
        self.assertEqual((sixteen["key"], [p["n"] for p in sixteen["points"]]), ("16k", [1, 8]))   # 80k has no concurrent row: no line

    def test_failed_and_missing_rows_give_no_point(self):
        failed = dict(self.FULL, **{"conc8-1k-warm-0": (70, 210, 5), "conc8-1k-warm-1": (None, None, 8)})
        self.assertEqual([l["key"] for l in self.lines(suite_run("20261201-010000-s", 1, "Org/Ink", failed))], ["16k"])
        self.assertIsNone(self.lines(suite_run("20261201-010000-s", 1, "Org/Ink", {"single-1k-warm-0": (100, 100)})))

    def test_a_line_never_mixes_runs(self):
        single = suite_run("20261203-010000-s", 3, "Org/Ink", {"single-1k-warm-0": (500, 500)})   # the best run, without concurrent rows
        slow = suite_run("20261202-010000-s", 2, "Org/Ink", {"single-1k-warm-0": (50, 50), "conc8-1k-warm-0": (20, 150)})
        got = self.lines(suite_run("20261201-010000-s", 1, "Org/Ink", self.FULL), slow, single)
        self.assertEqual({l["dir"] for l in got}, {"20261201-010000-s"})
        self.assertEqual(got[0]["points"][0]["each"], 101.0)

    def test_guidellm_sweep_up_to_eight(self):
        meta = {"model_names": {"chat": "Org/Ink (vllm)"}}
        rows = [row("gateway", "chat", n, 50 * n, single=60 - n) for n in (16, 8, 4, 1)] + [dict(row("gateway", "chat", 2, "", single=""), ok=0)]
        fewer = run("20261202-010000-b", 2, meta=meta, rows=[row("gateway", "chat", 1, 900, single=900), row("gateway", "chat", 8, 950)])
        got, = self.lines(run("20261201-010000-a", 1, meta=meta, rows=rows), fewer)
        self.assertEqual((got["key"], got["dir"], [p["n"] for p in got["points"]]), ("guidellm", "20261201-010000-a", [1, 4, 8]))
        self.assertIsNone(self.lines(run("20261201-010000-a", 1, meta=meta, rows=[row("gateway", "chat", 1, 50)])))

    def test_a_not_comparable_run_only_behind_the_toggle(self):
        r = dict(suite_run("20261201-010000-s", 1, "Org/Ink", self.FULL), stack=stack_json("ink", "OTHER"))
        keep = suite_run("20261202-010000-s", 2, "Org/Ink", {"single-1k-warm-0": (100, 100)})
        self.assertIsNone(self.lines(r, keep))
        self.assertEqual(len(self.lines(r, keep, mode="all")), 2)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_end_labels_keep_their_distance(self):
        script = bench_atlas_page.JS_PURE + ";console.log(JSON.stringify([spread([100,102,101],15,0,300),spread([298,299],15,0,300),spread([50],15,0,300)]))"
        got = json.loads(subprocess.check_output(["node", "-e", script], text=True))
        self.assertEqual(got, [[100, 130, 115], [285, 300], [50]])

    def test_the_page_says_so_without_data(self):
        self.assertIn("has clean numbers for several requests at once.", bench_atlas_page.JS)
        self.assertIn("concurrencyPart(r,el)", bench_atlas_page.JS)


class PhoneLayoutTests(unittest.TestCase):
    """card 28: what a small screen needs, as far as it shows without a browser."""

    def test_page_fits_the_device_and_script_and_css_share_the_breakpoint(self):
        page = history.render(RUNS)
        self.assertIn('<meta name="viewport" content="width=device-width,initial-scale=1">', page)
        width = re.search(r"function phone\(\)\{return window\.matchMedia\('(\(max-width:\d+px\))'\)", bench_atlas_page.JS).group(1)
        self.assertIn(f"@media {width}{{\nbody{{", bench_atlas_page.CSS)
        self.assertEqual(bench_atlas_page.CSS.count("{"), bench_atlas_page.CSS.count("}"))

    def test_every_table_scrolls_in_its_own_box(self):
        self.assertRegex(bench_atlas_page.CSS, r"@media \(max-width:1200px\)\{\.tbl\{overflow-x:auto")
        tables = re.findall(r"(.{5})E\('table'", bench_atlas_page.JS)
        self.assertGreaterEqual(len(tables), 5)
        self.assertEqual(set(tables), {"wide("})

    def test_no_inline_style_beats_the_phone_columns(self):
        self.assertNotIn("grid-template-columns", bench_atlas_page.JS)
        self.assertNotRegex(bench_atlas_page.JS, r"style:'width:\d{3,}px")

    def test_switcheroo_page_stacks_its_cards(self):
        import switcheroo_page
        self.assertRegex(switcheroo_page.PAGE, r"@media \(max-width:900px\)\{\.row\{grid-template-columns:minmax\(0,1fr\)\}")


class ShortNameTests(unittest.TestCase):
    def test_short_names(self):
        import bench_atlas as atlas
        self.assertEqual(atlas.short_name("Qwen3-Next-80B-A3B-Instruct-NVFP4"), "Qwen3 Next 80B-A3B")
        self.assertEqual(atlas.short_name("NVIDIA-Nemotron-3-Nano-30B-A3B-FP8"), "Nemotron 3 Nano 30B-A3B")
        self.assertEqual(atlas.short_name("Gemma-4-31B-IT-NVFP4"), "Gemma 4 31B")
        self.assertEqual(atlas.short_name("hermes3:8b"), "hermes3 8B")
        self.assertEqual(atlas.short_name("qwen3-8b-64k:latest"), "qwen3 8B 64k")   # Ollama default tag dropped
        self.assertEqual(atlas.short_name("ollama/qwen3:8b"), "qwen3 8B")
        self.assertEqual(atlas.short_name("qwen3.8-flash-next:iq4xs"), "qwen3.8 flash next")   # GGUF quant tag dropped
        self.assertEqual(atlas.short_name("llama3:8b-instruct-q4_K_M"), "llama3 8B")
        self.assertEqual(atlas.short_name("Qwen3-Next-80B-A3B-Instruct"), "Qwen3 Next 80B-A3B")   # words like Next and sizes untouched
        self.assertEqual(atlas.short_name("Inkling-2-Mini · medium"), "Inkling 2 Mini · medium")
        recs = [{"title": "Qwen4-35B-A3B-NVFP4"}, {"title": "Qwen4-35B-A3B-FP8"}, {"title": "GLM-4.7-Flash"}]
        atlas.short_names(recs)
        self.assertEqual([r["short"] for r in recs], ["Qwen4 35B-A3B NVFP4", "Qwen4 35B-A3B FP8", "GLM 4.7 Flash"])
        recs = [{"title": "qwen3.8-flash-next:iq4xs", "kind": "ollama"}, {"title": "ollama/qwen3.8-flash-next:iq4xs", "kind": "ollama"}]
        atlas.short_names(recs)   # one model under two titles (speed and ladder): same quantization, so no quant in the name
        self.assertEqual([r["short"] for r in recs], ["qwen3.8 flash next · Ollama"] * 2)

    def test_a_score_over_part_of_the_agent_cells_is_provisional(self):
        import bench_atlas as atlas
        r = {"title": "A", "ready": {"score": 81, "agents": 90, "ctx_min": 90, "v2": False, "cells_short": "3 of 9 agent cells"}}
        c = atlas.ready_clause(r, None, [])
        self.assertEqual(c["text"], "readiness 81 (provisional: only 3 of 9 agent cells)")
        self.assertIn("3 of 9 agent cells", dict(c["facts"])["Provisional"])

    def test_ready_clause(self):
        import bench_atlas as atlas
        r = {"title": "A", "ready": {"score": 78.4, "agents": 98, "ctx_min": 80, "v2": False}}
        base = {"title": "B", "short": "B", "ready": {"score": 97.8}}
        flags = []
        c = atlas.ready_clause(r, base, flags)
        self.assertEqual(c["text"], "readiness 78 against 98 (-20)")
        self.assertIn("readiness", flags)
        self.assertIsNone(atlas.ready_clause({"title": "C", "ready": None}, base, []))

    def test_ollama_prefix_joins_one_model(self):
        import bench_ui as ui
        self.assertEqual(ui.concrete("ollama/qwen3-8b-64k:latest"), "qwen3-8b-64k")
        self.assertEqual(ui.slug(ui.concrete("qwen3-8b-64k:latest")), ui.slug(ui.concrete("qwen3-8b-64k")))   # usage export name
        self.assertEqual(ui.slug(ui.concrete("ollama/qwen3:8b")), ui.slug(ui.concrete("qwen3:8b")))
        self.assertEqual(ui.concrete("Inferact/Qwen3.8-27B-NVFP4 (vllm)"), "Inferact/Qwen3.8-27B-NVFP4")

    def test_standard_protocol_on_ollama_is_comparable(self):
        import bench_atlas as atlas
        import stamp
        std = stamp.digest([stamp.STANDARD_SAMPLING, stamp.STANDARD_GUARD, {}])
        ollama_std = stamp.digest([stamp.STANDARD_SAMPLING, stamp.STANDARD_GUARD, {}, "ollama"])
        self.assertTrue(atlas.ok_stack(ollama_std, std))   # standard sampling and guard on Ollama: comparable on its engine
        other = stamp.digest([dict(stamp.STANDARD_SAMPLING, temperature=1.0), stamp.STANDARD_GUARD, {}, "ollama"])
        self.assertFalse(atlas.ok_stack(other, std))       # another sampling on Ollama stays not comparable
        self.assertFalse(atlas.ok_stack("0123456789ab", std))

    def kinds(self, *runs):
        """{model title: engine kind} on the page."""
        return {r["title"]: r["kind"] for r in bench_atlas.build(list(runs), history)["modes"]["all"]["ents"]}

    def util(self, dirname, epoch, model, kind, stack=None):
        r = run(dirname, epoch)
        r.update(utility=[dict(utility_run()["data"], model=model, engine_kind=kind)], stack=stack)
        return r

    def test_engine_comes_from_the_runs_own_record(self):
        # card 14: a model with only a utility run has no stack.json; the result file says ollama, the page said vLLM
        tiny = self.util("20261221-010000-u", 10, "ollama/hf.co/org/Tiny-15B-GGUF:Q8_0", "ollama")
        self.assertEqual(self.kinds(tiny), {"Tiny-15B-GGUF:Q8_0": "ollama"})
        # a result without engine_kind, but with Ollama's prefix on its model id
        lad = lrun("20261221-020000-ladder", 20, ladder_data("ollama/small:8b"), None)
        self.assertEqual(self.kinds(lad), {"small:8b": "ollama"})
        # speed rows: the run's own alias map names the engine, for the alias and for the model asked directly
        names = {"model_names": {"utility": "old:8b (ollama)", "chat": "Org/Big (vllm)"}}
        rows = [row("gateway", "utility", 1, 50), row("gateway", "chat", 1, 50), row("ollama", "old:8b", 1, 50)]
        self.assertEqual(self.kinds(run("20261015-010000-a", 30, meta=names, rows=rows)), {"old:8b": "ollama", "Big": "vllm"})

    def test_engine_order_stack_then_newest_record(self):
        std = {"stack_hash": "X", "engine": {"kind": "ollama"}}
        self.assertEqual(self.kinds(self.util("20261221-010000-u", 10, "Org/M", None, std)), {"M": "ollama"})
        self.assertEqual(self.kinds(self.util("20261221-010000-u", 10, "Org/M", "vllm"), self.util("20261222-010000-u", 20, "Org/M", "ollama")), {"M": "ollama"})
        self.assertEqual(self.kinds(self.util("20261221-010000-u", 10, "Org/M", None)), {"M": "vllm"})   # nothing recorded
        declared = self.util("20261221-010000-u", 10, "short", "vllm")   # a router declared another engine: the file only knows vllm
        declared["meta"] = {"settings": {"engine": {"model_map": {"short": {"model": "Org/M", "engine": "tensorfold"}}}}}
        self.assertEqual(self.kinds(declared), {"M": "tensorfold"})

    def test_page_has_engine_pills(self):
        import bench_atlas_page as page
        src = page.JS if hasattr(page, "JS") else open(page.__file__).read()
        self.assertIn("function kindPills()", src)
        self.assertIn("kindOn(r.kind)", src)

    def test_engine_kind_on_short_names(self):
        import bench_atlas as atlas
        recs = [{"title": "hermes3:8b", "kind": "ollama"}, {"title": "claude-haiku-5.5", "kind": "api"}, {"title": "GLM-4.7-Flash", "kind": "vllm"}]
        atlas.short_names(recs)
        self.assertEqual([r["short"] for r in recs], ["hermes3 8B · Ollama", "Claude Haiku 5.5 · API", "GLM 4.7 Flash"])

if __name__ == "__main__":
    unittest.main()

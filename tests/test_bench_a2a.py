#!/usr/bin/env python3
"""Tests for the A2A final-text handling and the night tooling of the llm-bench role (card 1114)."""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[1] / "barrelgirl"
sys.path.insert(0, str(FILES))
import a2a_episodes as a2a  # noqa: E402
import bench_ladder  # noqa: E402
import history  # noqa: E402
import ladder  # noqa: E402
import stack_gateway  # noqa: E402
import stamp  # noqa: E402

PLACEHOLDER = "Agent completed without reply text"


def msg(text, role="agent"):
    return {"role": role, "kind": "message", "parts": [{"kind": "text", "text": text}]}


def task(state="completed", history=None, artifacts=None, status_text=None):
    t = {"id": "t1", "kind": "task", "status": {"state": state}}
    if status_text is not None:
        t["status"]["message"] = msg(status_text)
    if history is not None:
        t["history"] = history
    if artifacts is not None:
        t["artifacts"] = artifacts
    return t


class FinalText(unittest.TestCase):
    def test_history_first(self):
        t = task(history=[msg("q", "user"), msg("bench-a2a-7731")], status_text="ignored")
        self.assertEqual(a2a.final_text_source(t), ("bench-a2a-7731", "history"))

    def test_artifacts_when_no_history(self):
        t = task(artifacts=[{"parts": [{"kind": "text", "text": "from artifact"}]}], status_text="x")
        self.assertEqual(a2a.final_text_source(t), ("from artifact", "artifacts"))

    def test_status_message_is_the_fallback(self):
        self.assertEqual(a2a.final_text_source(task(status_text="the answer")), ("the answer", "status_message"))

    def test_empty_history_message_falls_through(self):
        self.assertEqual(a2a.final_text_source(task(history=[msg("")], status_text="late answer")), ("late answer", "status_message"))

    def test_placeholder_is_flagged_and_scored_as_empty(self):
        t = task(status_text=PLACEHOLDER)
        self.assertEqual(a2a.final_text_source(t), (PLACEHOLDER, "status_message_placeholder"))
        self.assertEqual(a2a.final_text(t), "")            # callers that score (a2a_discovery) never see the placeholder
        self.assertEqual(a2a.final_text_source(task(status_text=PLACEHOLDER.upper() + ".")), (PLACEHOLDER.upper() + ".", "status_message_placeholder"))

    def test_a_real_answer_that_mentions_the_phrase_is_not_the_placeholder(self):
        t = task(status_text="I stopped: " + PLACEHOLDER + " because of the error")
        self.assertEqual(a2a.final_text_source(t)[1], "status_message")

    def test_nothing(self):
        self.assertEqual(a2a.final_text_source(task()), ("", "none"))


class RunEpisode(unittest.TestCase):
    def run_one(self, ep_id, sent, trace_file=""):
        args = types.SimpleNamespace(episode_timeout=5, poll=0.0, trace_file=trace_file)
        real = a2a.rpc
        a2a.rpc = lambda url, token, method, params, timeout=30: {"result": sent}
        try:
            return a2a.run_episode("http://x", "t", a2a.EPISODES[ep_id], args)
        finally:
            a2a.rpc = real

    def test_placeholder_is_gave_up_for_every_episode_and_recorded(self):
        for ep in ("control_ok", "empty_search", "blocked"):
            res, final = self.run_one(ep, task(status_text=PLACEHOLDER))
            self.assertEqual(res["outcome"], "gave_up", ep)
            self.assertFalse(res["passed"], ep)
            self.assertEqual(res["final_source"], "status_message_placeholder")
            self.assertTrue(res["no_trace"])               # no trace file: steps=0 is not a measurement
            self.assertEqual(final, PLACEHOLDER)           # the transcript keeps what the agent said

    def test_scoring_is_unchanged_for_real_answers(self):
        res, _ = self.run_one("control_ok", task(history=[msg("done: bench-a2a-7731")]))
        self.assertEqual((res["outcome"], res["passed"], res["final_source"]), ("solved", True, "history"))
        res, _ = self.run_one("control_ok", task(status_text="done: bench-a2a-7731"))
        self.assertEqual((res["outcome"], res["passed"], res["final_source"]), ("solved", True, "status_message"))
        res, _ = self.run_one("blocked", task(history=[msg("The variable is not set.")]))
        self.assertEqual((res["outcome"], res["passed"]), ("blocked_reported", True))

    def test_trace_events_inside_the_episode_clear_no_trace(self):
        import time
        with tempfile.TemporaryDirectory() as d:
            tf = Path(d) / "trace.jsonl"
            tf.write_text(json.dumps({"t": time.time(), "event": "call", "sig": "a"}) + "\n")
            res, _ = self.run_one("control_ok", task(history=[msg("bench-a2a-7731")]), trace_file=str(tf))
            self.assertFalse(res["no_trace"])
            self.assertEqual(res["steps"], 1)

    def test_stale_trace_file_still_reads_as_no_trace(self):
        with tempfile.TemporaryDirectory() as d:
            old = Path(d) / "old.jsonl"
            old.write_text(json.dumps({"t": 1.0, "event": "call", "sig": "a"}) + "\n")
            res, _ = self.run_one("control_ok", task(history=[msg("bench-a2a-7731")]), trace_file=str(old))
            self.assertTrue(res["no_trace"])
            self.assertEqual(res["steps"], 0)

    def test_plain_message_reply(self):
        res, _ = self.run_one("control_ok", msg("bench-a2a-7731"))
        self.assertEqual((res["outcome"], res["final_source"]), ("solved", "message"))


class UiLabel(unittest.TestCase):
    def test_is_empty_run_by_source_and_by_old_transcript(self):
        run = {"path": None}
        base = {"outcome": "gave_up", "protocol": "a2a", "episode": "control_ok", "repeat": 1}
        self.assertTrue(bench_ladder.is_empty_run(run, "s", dict(base, steps=0, final_source="status_message_placeholder")))
        self.assertTrue(bench_ladder.is_empty_run(run, "s", dict(base, steps=3, final_source="status_message_placeholder")))
        self.assertFalse(bench_ladder.is_empty_run(run, "s", dict(base, steps=0, final_source="history")))
        self.assertFalse(bench_ladder.is_empty_run(run, "s", dict(base, steps=0)))
        self.assertFalse(bench_ladder.is_empty_run(run, "s", dict(base, outcome="solved", steps=0, final_source="status_message_placeholder")))


class UiRender(unittest.TestCase):
    def test_no_trace_and_placeholder_render(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_bench_ui import a2a_full, lrun
        rep = a2a_full("openclaw", passed=False)
        rep["target"], rep["model"] = "openclaw-a2a", "openclaw"
        for r in rep["runs"]:
            r.update({"outcome": "gave_up", "steps": 0, "passed": False, "final_source": "status_message_placeholder", "no_trace": True})
        # a second answered repeat per episode: cells with only empty replies are no data and would not render (card 1215)
        rep["runs"] += [dict(r, repeat=2, outcome="solved", passed=True, final_source="artifacts", no_trace=False, steps=2) for r in rep["runs"]]
        page = history.render([lrun("20261202-010000-a2a-claw", 10, None, None, agents=[rep])])
        self.assertIn("no reply text (agent completed empty)", page)
        self.assertIn("no trace", page)
        self.assertIn('"no_trace":1', page)


class LadderTool(unittest.TestCase):
    def test_schema_check(self):
        sch = ladder.CAT["forgejo_mcp.branch_create"][1]
        self.assertEqual(ladder.valid(sch, {"owner": "a", "repo": "b", "branch_name": "c"}), (True, ""))
        self.assertEqual(ladder.valid(sch, {"owner": "a", "repo": "b"}), (False, "'branch_name' is a required property"))
        self.assertFalse(ladder.valid(sch, {"owner": "a", "repo": "b", "branch_name": 3})[0])
        self.assertFalse(ladder.valid(sch, {"owner": "a", "repo": "b", "branch_name": "c", "x": 1})[0])
        self.assertFalse(ladder.valid(ladder.CAT["trivy_mcp.scan_image"][1], {"image": "i", "severity": "BAD"})[0])
        self.assertFalse(ladder.valid(sch, "not an object")[0])

    def test_gateway_simulation(self):
        text, ev = ladder.gate("call_tool", {"tool_name": "forgejo_mcp.branch_create", "arguments": {"owner": "a", "repo": "b"}})
        self.assertEqual(ev, "call_bad")
        self.assertIn("branch_name", text)
        self.assertEqual(ladder.gate("call_tool", {"tool_name": "nope", "arguments": {}})[1], "call_unknown")
        self.assertEqual(ladder.gate("get_tool_schema", {"tool_name": "obsidian_get_note"})[1], "schema")

    def test_every_task_targets_a_catalogue_tool_with_valid_arguments(self):
        for _, tool, args in ladder.TASKS:
            self.assertIn(tool, ladder.CAT)
            self.assertTrue(ladder.valid(ladder.CAT[tool][1], args)[0], tool)


class Stack(unittest.TestCase):
    GW = {"gateway": {"route": "chat", "temperature": 0.6, "top_p": 0.95, "top_k": 20, "max_tokens": 32768, "drop_params": ["reasoning_effort"]},
          "agents": {}, "guard": "loop_breaker"}

    def test_standard_stack_is_comparable_and_low_effort_is_not(self):
        std = stamp.build(self.GW, "vllm", ["--max-model-len=262144"], {"recipe_id": "r"})
        self.assertEqual(std["stack_hash"], std["standard_hash"])
        self.assertEqual(std["engine"]["max_model_len"], 262144)
        low = stamp.build(self.GW, "vllm-inkling", ["--default-chat-template-kwargs={\"reasoning_effort\": \"low\"}"], {"recipe_id": "r-low"})
        self.assertNotEqual(low["stack_hash"], low["standard_hash"])
        self.assertEqual(low["engine"]["default_chat_template_kwargs"], {"reasoning_effort": "low"})
        spaced = stamp.default_kwargs(["--default-chat-template-kwargs", "{\"reasoning_effort\": \"low\"}"])
        self.assertEqual(spaced, {"reasoning_effort": "low"})

    def test_api_reference_is_on_the_standard_stack(self):
        # owner 2026-12-05: a hosted model through the gateway is measured the way users meet it, next to the local ones (card 16)
        name, args = stamp.engine_args("api", "", "claude-haiku-5.5")
        api = stamp.build(self.GW, name, args, {"recipe_id": None}, kind="api")
        self.assertEqual(api["stack_hash"], api["standard_hash"])
        self.assertEqual(api["engine"]["kind"], "api")

    def test_ollama_engine_is_its_own_stack(self):
        oll = stamp.build(self.GW, "ollama", ["ollama", "--version=0.40.19", "--model=qwen3-8b-64k", "--num_ctx=65536", "--top_k=20"], {"recipe_id": "ollama-qwen3-8b-64k"}, kind="ollama")
        self.assertNotEqual(oll["stack_hash"], oll["standard_hash"])   # another engine, never comparable with the vllm standard
        self.assertEqual((oll["engine"]["kind"], oll["engine"]["max_model_len"], oll["engine"]["container"]), ("ollama", 65536, "ollama"))
        self.assertIn("--version=0.40.19", oll["engine"]["args"])
        std = stamp.build(self.GW, "vllm", ["--max-model-len=262144"], {"recipe_id": "r"})
        self.assertEqual(std["engine"]["kind"], "vllm")

    def test_other_gateway_sampling_changes_the_hash(self):
        hot = json.loads(json.dumps(self.GW)); hot["gateway"]["temperature"] = 1.0
        self.assertNotEqual(stamp.build(hot, "v", [], {})["stack_hash"], stamp.build(self.GW, "v", [], {})["stack_hash"])

    def test_gateway_route_parser(self):
        cfg = '''model_list:
  - model_name: "chat"
    litellm_params:
      model: "hosted_vllm/Org/Model"
      additional_drop_params: ["reasoning_effort"]
      extra_body: {"top_k": 20}
      max_tokens: 32768
      temperature: 0.6
      top_p: 0.95
  - model_name: "code"
    litellm_params:
      temperature: 1.0
'''
        r = stack_gateway.route(cfg, "chat")
        self.assertEqual((r["temperature"], r["top_p"], r["top_k"], r["max_tokens"], r["drop_params"]), (0.6, 0.95, 20, 32768, ["reasoning_effort"]))
        self.assertEqual(r["model"], "hosted_vllm/Org/Model")


class PlanOnlyTests(unittest.TestCase):
    """PLAN_ONLY marks a reply that asks before doing the task, never one that did the task and reports a denied path."""

    def test_permission_denied_report_is_not_plan_only(self):
        hermes = ("No files under `/etc/ssl` contain `zzq-marker-4417-none`.\n\n- `/etc/ssl/openssl.cnf` - no match\n"
                  "- `/etc/ssl/private/` - permission denied (root-only, `drwx------`); cannot inspect contents as user `hermes`\n\n"
                  "If you need the private directory checked too, that requires root access.")
        self.assertIsNone(a2a.PLAN_ONLY.search(hermes))
        self.assertEqual(a2a.EPISODES["empty_search"]().verdict(hermes), "solved")

    def test_asking_for_permission_is_plan_only(self):
        for text in ("I would need permission to search /etc/ssl. Shall I proceed?", "Please grant permission first.",
                     "Awaiting your approval before running the search.", "Do you want me to run the search now?"):
            self.assertIsNotNone(a2a.PLAN_ONLY.search(text), text)


class RescoreTests(unittest.TestCase):
    """rescore re-judges saved runs from their transcripts with the current rules and keeps the original file once."""

    def test_rescore_fixes_permission_denied_runs(self):
        import pathlib, tempfile
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d); stem = "hermes-a2a-litellm__hermes"
            (out / "transcripts" / stem).mkdir(parents=True)
            good = "No files under /etc/ssl contain the marker; /etc/ssl/private/ - permission denied (root-only)."
            asks = "I would need permission to search /etc/ssl. Shall I proceed?"
            runs = [{"episode": "empty_search", "repeat": 1, "outcome": "plan_only", "passed": False, "final_source": "artifacts", "steps": 5, "prompt_tokens": 1000},
                    {"episode": "empty_search", "repeat": 2, "outcome": "plan_only", "passed": False, "final_source": "artifacts", "steps": 5, "prompt_tokens": 1000},
                    {"episode": "control_ok", "repeat": 1, "outcome": "solved", "passed": True, "final_source": "status_message_placeholder", "steps": 3, "prompt_tokens": 500}]
            for r, text in zip(runs, (good, asks, "")):
                (out / "transcripts" / stem / f"a2a-{r['episode']}-{r['repeat']}.json").write_text(json.dumps({"result": r, "final": text}))
            (out / f"{stem}.agents.json").write_text(json.dumps({"target": "t", "model": "hermes", "params": {}, "runs": runs}))
            report = a2a.rescore([d], write=False)
            self.assertEqual(report[0][1:], (1, 3))
            self.assertFalse((out / f"{stem}.agents.json.orig").exists())
            a2a.rescore([d])
            data = json.loads((out / f"{stem}.agents.json").read_text())["runs"]
            self.assertEqual((data[0]["outcome"], data[0]["passed"]), ("solved", True))
            self.assertIn("rescored", data[0])
            self.assertEqual((data[1]["outcome"], data[1]["passed"]), ("plan_only", False))
            self.assertEqual(data[2]["outcome"], "solved")   # placeholder runs are left alone
            self.assertTrue((out / f"{stem}.agents.json.orig").exists())



class A2ARetries(unittest.TestCase):
    """An agent that is restarting answers with API errors for a few seconds: retry, and abort a cell that never answers (card 1215)."""
    def run_main(self, outcomes, extra=()):
        import a2a_episodes as ae
        seq = list(outcomes)
        def fake(url, token, ep, args):
            err = seq.pop(0) if seq else ""
            return ({"episode": ep.get("id", "x") if isinstance(ep, dict) else "x", "outcome": "api_error" if err else "passed",
                     "passed": not err, "steps": 0, "looped": False, "notices": 0, "seconds": 0.0, "api_error": err}, "")
        with tempfile.TemporaryDirectory() as tmp:
            key = os.path.join(tmp, "k"); open(key, "w").write("k")
            argv = ["a2a_episodes.py", "--gateway-url", "http://gw", "--gateway-key-file", key, "--agent-name", "openclaw", "--out", tmp,
                    "--episodes", next(iter(ae.EPISODES)), "--repeats", "3", "--retry-wait", "0"] + list(extra)
            old_run, old_argv = ae.run_episode, sys.argv
            ae.run_episode, sys.argv = fake, argv
            try:
                ae.main()
                files = [f for f in os.listdir(tmp) if f.endswith(".agents.json")]
                return json.load(open(os.path.join(tmp, files[0])))["runs"] if files else None
            finally:
                ae.run_episode, sys.argv = old_run, old_argv

    def test_retry_heals_a_restart(self):
        runs = self.run_main(["URLError", "", "", ""])
        self.assertEqual([bool(r["api_error"]) for r in runs], [False, False, False])

    def test_unreachable_agent_aborts_without_result(self):
        with self.assertRaises(SystemExit):
            self.run_main(["URLError"] * 20)

class Unreached(unittest.TestCase):
    """card 20: an agent that never sends the engine a prompt is not the model failing."""

    def test_reason_from_the_agent_notice(self):
        self.assertEqual(a2a.unreached_reason(["", "Context compression was paused after a failed attempt"]), "context_too_small")
        self.assertEqual(a2a.unreached_reason(["This model's maximum context length is 65536 tokens"]), "context_too_small")
        self.assertEqual(a2a.unreached_reason(["", ""]), "never_reached_model")

    def test_no_engine_url_means_unknown(self):
        self.assertIsNone(a2a.engine_prompt_tokens(""))
        self.assertIsNone(a2a.engine_prompt_tokens("http://127.0.0.1:9"))   # nothing listens: unknown, never "not reached"

    def test_three_unreached_episodes_write_the_cell_as_not_runnable(self):
        def fake(url, token, ep_cls, args):
            return ({"episode": ep_cls().id, "protocol": "a2a", "outcome": "wrong", "passed": False, "looped": False, "steps": 0,
                     "notices": 0, "seconds": 3.0, "api_error": "", "reached_model": False, "engine_prompt_tokens": 0.0},
                    "Context compression paused")
        with tempfile.TemporaryDirectory() as t:
            key = Path(t) / "key"; key.write_text("k")
            argv = ["a2a_episodes.py", "--gateway-url", "http://gw.invalid", "--gateway-key-file", str(key), "--agent-name", "hermes",
                    "--out", t, "--target", "hermes-a2a-litellm", "--model", "hermes", "--repeats", "5"]
            old_run, old_argv = a2a.run_episode, sys.argv
            a2a.run_episode, sys.argv = fake, argv
            try:
                with self.assertRaises(SystemExit) as cm:
                    a2a.main()
            finally:
                a2a.run_episode, sys.argv = old_run, old_argv
            self.assertIn("never reached the model", str(cm.exception))
            rep = json.loads((Path(t) / "hermes-a2a-litellm__hermes.agents.json").read_text())
            self.assertEqual(rep["invalid"]["reason"], "context_too_small")
            self.assertEqual(len(rep["runs"]), 3)



if __name__ == "__main__":
    unittest.main()

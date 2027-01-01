#!/usr/bin/env python3
"""Tests for context ladder v2 (card 1116): fixture determinism, the replay server's injected errors, the scorer and the result file."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[1] / "barrelgirl"
sys.path.insert(0, str(FILES))
import ladder2  # noqa: E402


def run(player="good", reps=2, extra=()):
    with tempfile.TemporaryDirectory() as t:
        out = Path(t) / "ladder-x.json"
        res = ladder2.main(["x", str(out), "--fixture-only", "--player", player, "--reps", str(reps), *extra])
        return res, json.loads(out.read_text())


class Fixture(unittest.TestCase):
    def test_facts_are_pinned_and_distractors_vary_with_the_seed(self):
        f1, f2 = ladder2.Fixture(0), ladder2.Fixture(1)
        tgt = lambda fx: next(p for p in fx.prs if p["index"] == ladder2.FACTS["pr_number"])
        self.assertEqual(tgt(f1)["head_sha"], ladder2.FACTS["head_sha"])
        self.assertEqual(tgt(f1)["head_sha"], tgt(f2)["head_sha"])
        self.assertEqual([p["index"] for p in f1.prs if p["state"] == "open" and ladder2.TARGET_PATH in p["files"]], [ladder2.FACTS["pr_number"]])
        self.assertNotEqual([p["index"] for p in f1.prs], [p["index"] for p in f2.prs])
        self.assertEqual(sum(1 for x in f1.findings if x["severity"] == "CRITICAL"), ladder2.FACTS["critical_count"])
        self.assertEqual(ladder2.Fixture(3).prs[0]["index"], ladder2.Fixture(3).prs[0]["index"])   # same seed, same fixture

    def test_no_real_hosts_or_secrets_in_the_fixture(self):
        blob = json.dumps(ladder2.Fixture(0).__dict__, default=str).lower()
        for word in ("kadanskonsult", "nemo42", "hpz", "password", "token:"):
            self.assertNotIn(word, blob)


class Replay(unittest.TestCase):
    def setUp(self):
        self.srv = ladder2.Server(ladder2.Fixture(0), transient_turn=5)

    def test_wrong_repository_is_a_404(self):
        text, ev = self.srv.call("forgejo_mcp.pr_list", {"owner": "homelab", "repo": "platfrom"}, 0)
        self.assertEqual(ev, "call_404")
        self.assertIn("404", text)

    def test_missing_required_property_uses_the_production_message(self):
        text, ev = self.srv.call("forgejo_mcp.file_read", {"owner": "homelab", "repo": "platform"}, 0)
        self.assertEqual((ev, text), ("call_bad", "Invalid arguments: 'path' is a required property"))

    def test_transient_error_fires_once_at_its_turn(self):
        ok = {"owner": "homelab", "repo": "platform", "state": "open"}
        self.assertEqual(self.srv.call("forgejo_mcp.pr_list", ok, 5)[1], "call_transient")
        self.assertEqual(self.srv.call("forgejo_mcp.pr_list", ok, 5)[1], "call_ok")

    def test_write_tools_are_dry_runs(self):
        text, ev = self.srv.call("obsidian_write_note", {"path": "x.md", "content": "y"}, 0)
        self.assertEqual((ev, json.loads(text)["status"]), ("call_write", "dry run accepted"))

    def test_results_are_large(self):
        text, _ = self.srv.call("forgejo_mcp.pr_read", {"owner": "homelab", "repo": "platform", "index": ladder2.FACTS["pr_number"]}, 0)
        self.assertGreater(len(text), 20000)


class Scoring(unittest.TestCase):
    def test_good_player_succeeds_and_recovers(self):
        res, data = run("good")
        self.assertEqual((data["suite"], data["version"], data["fixture_only"]), ("ladder2", 2, True))
        self.assertEqual(data["session_success"], 1.0)
        self.assertEqual(data["recovery"], 1.0)
        self.assertTrue(all(s["facts"].values()) for s in data["sessions"])
        self.assertGreaterEqual(data["sessions"][0]["max_prompt_tokens"], 40000)
        rungs = {r["tokens"]: r for r in data["rungs"]}
        self.assertTrue({8000, 20000, 40000} <= set(rungs))
        for r in rungs.values():
            for k in ("tokens", "actual_prompt_tokens", "n", "tool_correct", "bad_args", "no_call", "loop", "wall_mean"):
                self.assertIn(k, r)                    # the v1 shape the page reads
        self.assertEqual(sum(1 for r in rungs.values() if r["bad_args"] > 0), 1)   # exactly one missing-property call in the script

    def test_lost_player_fails_on_facts_loops_and_answers_without_reading(self):
        _, data = run("lost")
        self.assertEqual(data["session_success"], 0.0)
        self.assertTrue(any(r["loop"] > 0 for r in data["rungs"]))
        self.assertTrue(any(r["no_call"] > 0 for r in data["rungs"]))
        self.assertFalse(data["sessions"][0]["facts"]["pr_number"])

    def test_agent_prompt_grows_the_history(self):
        _, short = run("good", reps=1)
        _, long = run("good", reps=1, extra=["--agent-prompt"])
        self.assertTrue(long["agent_prompt"])
        self.assertGreater(long["sessions"][0]["max_prompt_tokens"], short["sessions"][0]["max_prompt_tokens"] + 15000)

    def test_found_matches_facts_precisely(self):
        self.assertTrue(ladder2.found("head_sha", "commit 7c41e9b is it"))
        self.assertFalse(ladder2.found("critical_count", "there are 14 findings"))
        self.assertTrue(ladder2.found("critical_count", "4 CRITICAL findings"))


class NoMetricsEngine(unittest.TestCase):
    """An Ollama server or a hosted API has no /metrics (card 14): ladder v2 must not ask for it, and served equals sent."""

    def test_ollama_run_never_reads_metrics(self):
        def no_metrics(prefix):
            raise AssertionError("metrics read for an engine without /metrics: " + prefix)
        orig = (ladder2.metric_sum, ladder2.engine_reply, ladder2.br.ollama_ps, ladder2.br.ollama_embedding_only, ladder2.br.ollama_own_file)
        ladder2.metric_sum, ladder2.engine_reply = no_metrics, ladder2.Player("good", None).reply
        me = {"name": "qwen3:8b", "expires_at": "x", "pinned": True, "left_s": 9e9, "idle_s": 0.0}
        other = dict(me, name="embedder:latest", idle_s=12.0)
        ladder2.br.ollama_ps, ladder2.br.ollama_embedding_only = lambda base: [me, other], lambda base, name: False
        try:
            with tempfile.TemporaryDirectory() as t:
                out = Path(t) / "ladder-x.json"
                ladder2.br.ollama_own_file = lambda: str(Path(t) / "own.json")
                args = ["x", str(out), "--engine-kind", "ollama", "--model", "qwen3:8b", "--reps", "1"]
                with self.assertRaises(SystemExit) as no:   # another model was used 12 seconds ago (card 14)
                    ladder2.main(args)
                self.assertEqual(no.exception.code, "engine busy before the run; refusing to run ladder v2: "
                                 "other models loaded and recently used: embedder:latest (last used 12s ago)")
                ladder2.main(args + ["--ignore-loaded", "embedder"])
                res = json.loads(out.read_text())
        finally:
            ladder2.metric_sum, ladder2.engine_reply, ladder2.br.ollama_ps, ladder2.br.ollama_embedding_only, ladder2.br.ollama_own_file = orig
        self.assertEqual(res["requests_served_by_engine"], res["requests_sent"])
        self.assertGreater(res["requests_sent"], 0)
        self.assertEqual((res["keep_alive"]["value"], res["engine_busy_after"], res["ignored_loaded"]), (-1, 0, ["embedder:latest (ignored)"]))
        self.assertFalse(res["contaminated"])


if __name__ == "__main__":
    unittest.main()

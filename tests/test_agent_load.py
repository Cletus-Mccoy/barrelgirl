#!/usr/bin/env python3
"""Tests for the agent load speed row (barrelgirl card 41): the profile, the schedule, the metrics math, and one run against the mock engine."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "barrelgirl"))
sys.path.insert(0, HERE)
import agent_load as al  # noqa: E402
import standard  # noqa: E402

TINY = {"sessions": 2, "turns": 3, "first_tokens": 2000, "new_tokens": 500, "answer": [5, 8]}


class Profile(unittest.TestCase):
    def test_standard_profile_shape(self):
        p = al.PROFILES["agents4-64k"]
        self.assertEqual(al.plan(p)[0], [44000, 52300, 60600, 68900, 77200])
        self.assertEqual(len(al.plan(p)), 4)
        self.assertEqual(al.max_tokens(p), 77500)
        self.assertGreater(al.reuse_ratio(p), 0.8)
        self.assertEqual(standard.STANDARD["agent_load"]["profile"], "agents4-64k")

    def test_hash_changes_with_the_shape(self):
        a = al.profile_record("agents4-64k")
        self.assertEqual(a["hash"], al.profile_record("agents4-64k")["hash"])
        b = al.profile_record("x", dict(al.PROFILES["agents4-64k"], new_tokens=8001))
        self.assertNotEqual(a["hash"], b["hash"])
        self.assertEqual(len(a["hash"]), 16)


class Metrics(unittest.TestCase):
    def test_interval_union(self):
        self.assertEqual(al.interval_union([(0, 2), (1, 3), (5, 6), (5.5, 5.7)]), 4.0)
        self.assertEqual(al.interval_union([]), 0.0)
        self.assertEqual(al.interval_union([(3, 3)]), 0.0)

    def test_summary_math(self):
        prof = {"sessions": 2, "turns": 2}
        turns = [
            {"session": 0, "turn": 0, "t_start": 0, "t_first": 2, "t_end": 12, "prompt_tokens": 1000, "cached_tokens": 0, "completion_tokens": 11},
            {"session": 0, "turn": 1, "t_start": 12, "t_first": 13, "t_end": 18, "prompt_tokens": 1500, "cached_tokens": 1000, "completion_tokens": 11},
            {"session": 1, "turn": 0, "t_start": 0, "t_first": 4, "t_end": 9, "prompt_tokens": 1000, "cached_tokens": None, "completion_tokens": 6},
            {"session": 1, "turn": 1, "t_start": 9, "error": "URLError"}]
        s = al.summarize(turns, prof)
        self.assertEqual((s["turns_done"], s["turns_planned"], s["errors"]), (3, 4, 1))
        self.assertEqual(s["warm_ttft"], 1.0)                      # only turn 2 of session 0 is warm
        self.assertAlmostEqual(s["mean_ttft"], (2 + 1 + 4) / 3)
        # per session decode: s0 = mean(10/10, 10/5) = 1.5, s1 = 5/5 = 1.0
        self.assertAlmostEqual(s["mean_decode_tps"], 1.25)
        self.assertAlmostEqual(s["agg_decode_tps"], 28 / 18)        # all output over the span of the run
        # new prompt tokens: 1000 + (1500 - 1000 cached) + 1000 (no cache count: growth over nothing) = 2500, over the prefill union [0,4] + [12,13]
        self.assertEqual(s["new_prompt_tokens"], 2500)
        self.assertAlmostEqual(s["prefill_tps"], 2500 / 5)
        self.assertAlmostEqual(s["cache_hit"], 1000 / 1500)
        self.assertEqual([x["max_prompt_tokens"] for x in s["sessions"]], [1500, 1000])


class MockRun(unittest.TestCase):
    def test_sessions_run_concurrently_and_turns_in_order(self):
        import mock_engine
        srv = mock_engine.serve(0, prefill=200000, decode=2000)
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        try:
            corpus = al.Corpus(["def f%d():\n    return %d\n" % (i, i) * 40 for i in range(50)])
            stream = al.make_stream(base, "m", {"Content-Type": "application/json"}, "ollama", answer=tuple(TINY["answer"]))
            turns, s = al.run_profile(stream, TINY, corpus, 4.0, 1, log=lambda x: None)
        finally:
            srv.shutdown(); srv.server_close()
        self.assertEqual((s["turns_done"], s["errors"]), (6, 0))
        for k in (0, 1):
            ts = [t for t in turns if t["session"] == k]
            self.assertEqual([t["turn"] for t in ts], [0, 1, 2])
            self.assertTrue(all(ts[i]["t_start"] >= ts[i - 1]["t_end"] for i in (1, 2)))   # a turn waits for the previous answer
            self.assertTrue(all(ts[i]["prompt_tokens"] > ts[i - 1]["prompt_tokens"] for i in (1, 2)))   # the context grows
        self.assertLess(max(t["t_start"] for t in turns if t["turn"] == 0) - min(t["t_start"] for t in turns), 0.5)   # sessions start together
        self.assertGreater(s["cache_hit"], 0.5)   # later turns reuse the previous prompt
        self.assertTrue(s["prefill_tps"] and s["agg_decode_tps"] and s["mean_decode_tps"])


if __name__ == "__main__":
    unittest.main()

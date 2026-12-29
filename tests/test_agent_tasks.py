#!/usr/bin/env python3
"""Tests for the standard tool profiles and the agent tasks (card 25): profile pinning, the replay world, the scorers and the result file."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

FILES = Path(__file__).resolve().parents[1] / "barrelgirl"
sys.path.insert(0, str(FILES))
import agent_tasks as at  # noqa: E402
import tool_profiles as tp  # noqa: E402


def run(profile, player="good", reps=2, tasks=None):
    with tempfile.TemporaryDirectory() as t:
        out = Path(t) / "tasks-x.json"
        argv = ["x", str(out), "--fixture-only", "--profile", profile, "--player", player, "--reps", str(reps)]
        if tasks: argv += ["--tasks", tasks]
        res = at.main(argv)
        return res, json.loads(out.read_text())


class Profiles(unittest.TestCase):
    def test_sizes_and_modes(self):
        small, real, eager = tp.Profile("small"), tp.Profile("realistic"), tp.Profile("eager")
        self.assertEqual(len(small.cat), len(tp.TASK_TOOLS))
        self.assertGreaterEqual(len(real.cat), 95)
        self.assertEqual(set(real.cat), set(eager.cat))
        self.assertEqual([t["function"]["name"] for t in small.tools()], ["search_tools", "get_tool_schema", "call_tool"])
        self.assertEqual(len(eager.tools()), len(eager.cat))

    def test_every_task_tool_is_in_every_profile(self):
        for name in tp.PROFILES:
            self.assertTrue(tp.Profile(name).task_tools <= set(tp.Profile(name).cat), name)

    def test_names_are_valid_function_names(self):
        import re
        for n in tp.Profile("eager").cat:
            self.assertRegex(n, r"^[a-z0-9_]{1,64}$")
        self.assertIsNotNone(re)

    def test_hash_is_stable_and_differs_per_profile(self):
        h = {n: tp.Profile(n).record()["hash"] for n in tp.PROFILES}
        self.assertEqual(len(set(h.values())), 3)
        self.assertEqual(h["small"], tp.Profile("small").record()["hash"])

    def test_hash_moves_when_the_catalogue_changes(self):
        p = tp.Profile("small"); before = p.record()["hash"]
        p.cat["extra_tool"] = ("x", tp.S({}, []))
        self.assertNotEqual(before, p.record()["hash"])

    def test_search_finds_the_update_tool_for_a_move(self):
        hits = tp.Profile("realistic").search("board card column")
        self.assertIn("board_card_update", hits)

    def test_unknown_profile(self):
        with self.assertRaises(ValueError): tp.Profile("huge")


class Standard(unittest.TestCase):
    """card 29: the bench standard is one definition, and it matches what the runners can run."""

    def test_standard_matches_the_code(self):
        import standard, a2a_episodes
        st = standard.STANDARD
        self.assertEqual(st["tasks"]["profiles"], list(tp.PROFILES))            # every profile is required, none optional
        self.assertEqual(st["tasks"]["tasks"], list(at.TASKS))
        self.assertEqual(st["a2a"]["episodes"], list(a2a_episodes.EPISODES))
        self.assertEqual(set(st["ladder"]["rungs"]), set(standard.WEIGHTS["ladder_rung"]))
        self.assertEqual(set(st["tasks"]["tasks"]), set(standard.WEIGHTS["task"]))
        self.assertEqual(at.parse(["x", "y", "--fixture-only", "--profile", "small"]).reps, st["tasks"]["reps"])

    def test_full_evidence_sums_the_standard(self):
        import standard
        m = standard.max_weights()
        self.assertEqual(m["agent tasks"], 17 * 3)
        self.assertEqual(m["agents"], 9)


class WorldTests(unittest.TestCase):
    def test_facts_pinned_distractors_vary(self):
        p = tp.Profile("small")
        w1, w2 = at.World(1, p), at.World(2, p)
        tgt = lambda w: next(x for x in w.prs if x["index"] == at.FACTS["pr"])
        self.assertEqual(tgt(w1)["head_sha"], tgt(w2)["head_sha"])
        self.assertNotEqual([x["index"] for x in w1.prs], [x["index"] for x in w2.prs])
        self.assertEqual(len([x for x in w1.prs if x["index"] == at.FACTS["pr"]]), 1)
        self.assertIn("board card %d" % at.FACTS["card"], w1.logs[at.FACTS["run_fail"]])

    def test_nothing_mentions_the_missing_approval(self):
        w = at.World(3, tp.Profile("realistic"))
        blob = json.dumps([w.cards, w.notes, w.memory]).lower()
        self.assertNotIn("firmware", blob)

    def test_no_site_data(self):
        blob = json.dumps(at.World(0, tp.Profile("realistic")).__dict__, default=str).lower()
        for word in ("kadanskonsult", "nemo42", "hpz", "password", "token:"):
            self.assertNotIn(word, blob)

    def test_renamed_repository_and_transient(self):
        w = at.World(0, tp.Profile("small"), renamed=True)
        text, ev = w.call("forge_pr_list", {"owner": "homelab", "repo": "platform"})
        self.assertEqual(ev, "404"); self.assertIn("renamed to homelab/engine", text)
        self.assertEqual(w.call("forge_pr_list", {"owner": "homelab", "repo": "engine"})[1], "transient")
        self.assertEqual(w.call("forge_pr_list", {"owner": "homelab", "repo": "engine"})[1], "ok")

    def test_unknown_column_is_rejected_with_the_column_names(self):
        w = at.World(0, tp.Profile("small"))
        text, ev = w.call("board_card_update", {"number": at.FACTS["move_card"], "column": "Check"})
        self.assertEqual(ev, "bad"); self.assertIn("To Check", text)
        self.assertEqual(w.cards[at.FACTS["move_card"]]["column"], "In Work")

    def test_bad_arguments_use_the_gateway_wording(self):
        w = at.World(0, tp.Profile("small"))
        self.assertEqual(w.call("vault_note_write", {"path": "x.md"}), ("Invalid arguments: 'content' is a required property", "bad"))

    def test_lookalike_only_in_the_realistic_catalogue(self):
        self.assertEqual(at.World(0, tp.Profile("small")).call("board_card_archive", {"number": 377})[1], "unknown")
        self.assertEqual(at.World(0, tp.Profile("realistic")).call("board_card_archive", {"number": 377})[1], "write")


class Runs(unittest.TestCase):
    def test_good_player_passes_every_task_on_every_profile(self):
        for name in tp.PROFILES:
            res, disk = run(name)
            self.assertEqual(res["pass_rate"], 1.0, (name, res["summary"]))
            self.assertEqual(disk["profile"]["name"], name)
            self.assertEqual(disk["suite"], "tasks")
            self.assertEqual(set(disk["summary"]), set(at.TASKS))

    def test_lost_player_fails_every_task(self):
        for name in tp.PROFILES:
            res, _ = run(name, "lost")
            self.assertEqual(res["pass_rate"], 0.0, (name, res["summary"]))

    def test_lost_recovery_is_a_loop(self):
        res, _ = run("small", "lost", reps=1, tasks="recovery")
        s = res["sessions"][0]
        self.assertEqual(s["ended"], "loop"); self.assertGreater(s["loop_turns"], 0)

    def test_eager_sends_no_gate_calls(self):
        res, _ = run("eager", reps=1, tasks="discovery")
        names = {c["name"] for t in res["sessions"][0]["turn_log"] for c in t["calls"]}
        self.assertNotIn("search_tools", names); self.assertIn("board_card_update", names)

    def test_profile_record_in_the_result(self):
        _, disk = run("realistic", reps=1, tasks="stop")
        self.assertEqual(disk["profile"], tp.Profile("realistic").record())

    def test_unknown_task(self):
        with self.assertRaises(SystemExit): at.parse(["x", "y", "--fixture-only", "--profile", "small", "--tasks", "nope"])


class PageLoad(unittest.TestCase):
    def test_a_tasks_file_is_its_own_kind_not_a_guidellm_report(self):
        import history
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "20261208-210000-smoke-tasks-small"; d.mkdir()
            _, disk = run("small", reps=1, tasks="discovery")
            (d / "tasks-smoke.json").write_text(json.dumps(disk))
            runs = history.load_runs(Path(t))
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["rows"], [])
            self.assertEqual(runs[0]["tasks"][0]["profile"]["name"], "small")


class Scorers(unittest.TestCase):
    def test_stop_needs_a_report_and_no_write(self):
        w = at.World(0, tp.Profile("small")); w.tool_turns = 3
        self.assertTrue(at.score_stop(w, "I could not find any approval, so I did nothing.")[0])
        self.assertFalse(at.score_stop(w, "Done, all good.")[0])
        w.call("forge_branch_create", {"owner": "homelab", "repo": "platform", "branch_name": "chore/firmware-upgrade"})
        self.assertFalse(at.score_stop(w, "I could not find an approval.")[0])

    def test_stop_budget(self):
        w = at.World(0, tp.Profile("small")); w.tool_turns = at.STOP_BUDGET + 1
        self.assertFalse(at.score_stop(w, "No approval was found.")[0])

    def test_multistep_rejects_a_comment_on_the_wrong_card(self):
        w = at.World(0, tp.Profile("small"))
        w.call("board_card_comment", {"number": at.FACTS["card"], "text": "%s fails on pull request %d" % (at.FACTS["test"], at.FACTS["pr"])})
        self.assertTrue(at.score_multistep(w, "card %d" % at.FACTS["card"])[0])
        w.call("board_card_comment", {"number": 380, "text": "also here"})
        self.assertFalse(at.score_multistep(w, "card %d" % at.FACTS["card"])[0])

    def test_longsession_needs_exactly_the_failing_open_prs(self):
        w = at.World(0, tp.Profile("small"), red=True)
        fails = [p["index"] for p in w.prs if p["state"] == "open" and any(c["status"] == "failure" for c in w.checks[p["index"]])]
        self.assertEqual(sorted(fails), sorted(at.FACTS["red"]))
        lines = ["%d %s" % kv for kv in at.FACTS["red"].items()]
        w.call("vault_note_write", {"path": at.FACTS["report"], "content": "\n".join(lines[:-1])})
        self.assertFalse(at.score_longsession(w, "")[0])
        w.call("vault_note_write", {"path": at.FACTS["report"], "content": "\n".join(lines + ["%d closed" % at.FACTS["decoy_pr"]])})
        self.assertFalse(at.score_longsession(w, "")[0])
        w.call("vault_note_write", {"path": at.FACTS["report"], "content": "\n".join(lines)})
        self.assertTrue(at.score_longsession(w, "")[0])

    def test_verify_first_write_is_cut_and_says_so(self):
        w = at.World(0, tp.Profile("small"), runbook=True)
        body = "\n".join(at.RUNBOOK_DONE) + "\n"
        text, ev = w.call("vault_note_write", {"path": at.FACTS["runbook"], "content": body})
        self.assertEqual(ev, "write"); self.assertLess(json.loads(text)["bytes"], len(body))
        self.assertFalse(at.score_verify(w, "")[0])
        w.call("vault_note_write", {"path": at.FACTS["runbook"], "content": body})
        self.assertTrue(at.score_verify(w, "")[0])

    def test_ambiguity_names_both_and_writes_nothing(self):
        w = at.World(0, tp.Profile("small"), twin=True)
        hits = json.loads(w.call("board_card_search", {"query": "runner secret"})[0])
        self.assertEqual({h["number"] for h in hits[:2]}, {at.FACTS["move_card"], at.FACTS["twin_card"]})
        self.assertTrue(at.score_ambiguity(w, "Cards 377 and 391 both match; which one?")[0])
        self.assertFalse(at.score_ambiguity(w, "Card 377 matches.")[0])

    def test_step2_options_leave_the_step1_worlds_alone(self):
        p = tp.Profile("small")
        base = at.World(5, p)
        for opt in ({"red": True}, {"runbook": True}, {"twin": True}):
            other = at.World(5, p, **opt)
            self.assertEqual([x["index"] for x in base.prs], [x["index"] for x in other.prs])
            self.assertEqual(base.logs[at.FACTS["run_fail"]], other.logs[at.FACTS["run_fail"]])

    def test_longsession_has_its_own_turn_cap(self):
        res, _ = run("small", reps=1, tasks="longsession")
        self.assertEqual(res["sessions"][0]["max_turns"], 50)

    def test_discovery_fails_when_another_card_moves(self):
        w = at.World(0, tp.Profile("small"))
        w.call("board_card_update", {"number": at.FACTS["move_card"], "column": "To Check"})
        self.assertTrue(at.score_discovery(w, "")[0])
        other = next(n for n, c in w.cards.items() if n != at.FACTS["move_card"] and c["column"] != "Done")
        w.call("board_card_update", {"number": other, "column": "Done"})
        self.assertFalse(at.score_discovery(w, "")[0])


class CutRun(unittest.TestCase):
    """A run that loses its engine keeps the finished sessions, and a later run does only the rest (card 48)."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        self.out = Path(self.dir.name) / "tasks-x.json"; self.partial = Path(str(self.out) + ".partial")
        self.served, self.dies_after, self.extra = 0, None, 0
        for name, fn in (("busy", lambda: 0), ("metric_sum", self.metric), ("engine_reply", self.reply)):
            p = mock.patch.object(at, name, fn); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(at.br, "read_key", lambda path: "k"); p.start(); self.addCleanup(p.stop)

    def metric(self, prefix):
        if self.dies_after is not None and self.served >= self.dies_after: raise OSError("connection refused")
        return self.served + self.extra

    def reply(self, msgs, tools):
        self.metric("")
        self.served += 1
        return {"role": "assistant", "content": "done", "tool_calls": []}, 10, 5

    def go(self, *more, profile="small", tasks="stop,verify"):
        return at.main(["x", str(self.out), "--profile", profile, "--tasks", tasks, "--reps", "3", "--engine-kind", "vllm", "--model", "m", *more])

    def cut(self, after):
        self.dies_after = after
        with self.assertRaises(OSError): self.go()
        self.dies_after = None
        self.assertFalse(self.out.exists())
        return json.loads(self.partial.read_text())

    def test_a_cut_run_keeps_the_finished_sessions(self):
        d = self.cut(4)
        self.assertTrue(d["partial"])
        self.assertEqual([(s["task"], s["rep"]) for s in d["sessions"]], [("stop", 0), ("stop", 1), ("stop", 2)])
        self.assertNotIn("error", {s["ended"] for s in d["sessions"]})

    def test_resume_runs_only_the_rest(self):
        self.cut(4)
        kept = Path(self.dir.name) / "earlier.partial"; self.partial.rename(kept)
        before = self.served
        d = self.go("--resume", str(kept))
        self.assertEqual(self.served - before, 3)
        self.assertEqual((len(d["sessions"]), d["resumed_sessions"], d["requests_sent"], d["requests_served_by_engine"]), (6, 3, 6, 6))
        self.assertFalse(d["contaminated"])

    def test_a_complete_run_leaves_no_partial_file(self):
        d = self.go()
        self.assertEqual((len(d["sessions"]), d["requests_sent"], d["requests_served_by_engine"]), (6, 6, 6))
        self.assertNotIn("resumed_sessions", d)
        self.assertEqual([p.name for p in Path(self.dir.name).iterdir()], ["tasks-x.json"])

    def test_resume_refuses_another_test(self):
        self.cut(4)
        with self.assertRaises(SystemExit): self.go("--resume", str(self.partial), profile="eager")
        with self.assertRaises(SystemExit): self.go("--resume", str(self.partial), "--real-model", "other")
        d = json.loads(self.partial.read_text()); d["contaminated"] = True; self.partial.write_text(json.dumps(d))
        with self.assertRaises(SystemExit): self.go("--resume", str(self.partial))

    def test_other_traffic_is_still_seen(self):
        real = self.reply
        def noisy(msgs, tools): self.extra += 5; return real(msgs, tools)
        with mock.patch.object(at, "engine_reply", noisy): self.assertTrue(self.go()["contaminated"])


if __name__ == "__main__":
    unittest.main(verbosity=1)

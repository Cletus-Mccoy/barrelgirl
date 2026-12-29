#!/usr/bin/env python3
"""Tests for the utility tests (barrelgirl card 40): fixture, prompt provenance, renderers, scorers, the Honcho renderer and the
canned players. No network and no engine: the Honcho prompt is rendered from a small stand-in source here."""
import hashlib, io, json, os, sys, tempfile, unittest, urllib.error
from unittest import mock

FILES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "barrelgirl")
sys.path.insert(0, FILES)
import standard  # noqa: E402
import utility as ut  # noqa: E402
import utility_prompts as up  # noqa: E402


def fx():
    return ut.load_fixture(ut.DEFAULT_FIXTURE)


class Fixture(unittest.TestCase):
    def test_hash_is_stable_and_covers_every_file(self):
        self.assertEqual(ut.fixture_hash(ut.DEFAULT_FIXTURE), ut.fixture_hash(ut.DEFAULT_FIXTURE))
        with tempfile.TemporaryDirectory() as t:
            with open(os.path.join(t, "a.json"), "w") as f:
                f.write("1")
            h1 = ut.fixture_hash(t)
            os.makedirs(os.path.join(t, "__pycache__"))
            with open(os.path.join(t, "__pycache__", "x.pyc"), "w") as f:
                f.write("junk")
            self.assertEqual(h1, ut.fixture_hash(t))   # caches never change the hash
            with open(os.path.join(t, "a.json"), "w") as f:
                f.write("2")
            self.assertNotEqual(h1, ut.fixture_hash(t))

    def test_every_task_has_references_and_sources(self):
        f = fx()
        for d in f["graphify"]["docs"]:
            self.assertTrue(d["entities"] and d["relations"] and d["source"].startswith("https://") and "public domain" in d["licence"])
            self.assertTrue(os.path.exists(os.path.join(ut.DEFAULT_FIXTURE, d["file"])))
        self.assertEqual({c["doc"] for c in f["_chunks"]["chunks"]}, {d["id"] for d in f["graphify"]["docs"]})
        self.assertGreaterEqual(len(f["compress"]["must_keep"]), 5)
        self.assertGreaterEqual(len(f["memorize"]["durable"]), 5)
        ex = f["_world"]["expect"]
        ids = {o["id"] for o in f["_world"]["observations"]}
        for u in ex["updates"]:
            self.assertTrue({u["old"], u["new"]} <= ids)
        self.assertTrue(all(set(i["premises"]) <= ids for i in ex["implications"]))

    def test_chunks_respect_the_consumer_settings(self):
        f = fx()
        for c in f["_chunks"]["chunks"]:
            self.assertEqual(c["user"].count("<untrusted_source "), len(c["paths"]))
            self.assertLessEqual(len(c["user"]) // 4, f["_chunks"]["token_budget"] + 2000)
        # every part of a document is in exactly one chunk, in order
        paths = [p for c in f["_chunks"]["chunks"] for p in c["paths"]]
        self.assertEqual(len(paths), len(set(paths)))

    def test_no_site_data_in_the_fixture(self):
        """Generic guards (the repo carries no site data): no private or tailnet addresses, no tailnet names, and in the synthetic
        files no mail addresses (the public PEPs keep their authors' headers)."""
        import re
        text, synth = "", ""
        for root, _, files in os.walk(ut.DEFAULT_FIXTURE):
            for fn in files:
                with open(os.path.join(root, fn), encoding="utf-8") as fh:
                    t = fh.read().lower()
                text += t
                synth += t if fn.endswith(".json") and fn != "graphify-chunks.json" else ""
        self.assertIsNone(re.search(r"\b(10\.\d+|192\.168|172\.(1[6-9]|2\d|3[01])|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d+\.\d+\b", text))
        self.assertNotIn(".ts.net", text)
        self.assertEqual(re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", synth), [])

    def test_synth_reproduces_the_frozen_files(self):
        import utility_synth as us
        c, meta = us.chat()
        frozen = fx()["_chat"]
        self.assertEqual(frozen["messages"], json.loads(json.dumps(c)))
        self.assertEqual(frozen["topics"], meta["topics"])
        self.assertEqual(fx()["_world"], json.loads(json.dumps(us.dream_world())))


class Prompts(unittest.TestCase):
    def test_vendored_prompts_match_the_pinned_upstream_files(self):
        # sha256 of the upstream files at the pinned versions (graphify: the rendered _EXTRACTION_SYSTEM string)
        self.assertEqual(up.graphify()["sha256"][:16], "75a0650be173a22b")
        for name, digest in (("a0.topic_summary.sys.md", "934e2bc5d85accdf"), ("a0.topic_summary.msg.md", "02ff70a19752e964"),
                             ("a0.memories_sum.sys.md", "1575c22d2cfed416")):
            with open(os.path.join(up.PROMPT_DIR, name), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest()[:16], digest, name)

    def test_records_carry_source_version_and_hash(self):
        for p in (up.graphify(), up.compress(), up.memorize()):
            r = up.record(p)
            self.assertTrue(r["source"] and r["version"] and r["licence"] and len(r["sha256"]) == 64)

    def test_a0_placeholder_is_str_of_the_value(self):
        self.assertEqual(up.render_a0("x {{content}}", content=["a", "b"]), "x ['a', 'b']")

    def pinned(self, answer):
        """A pin on one small made-up file, and the network replaced by answer (bytes, or an exception)."""
        pin = dict(up.HONCHO, files={"src/a.py": hashlib.sha256(b"the prompt").hexdigest()})
        get = mock.Mock(side_effect=answer if isinstance(answer, Exception) else lambda *a, **k: io.BytesIO(answer))
        for p in (mock.patch.object(up, "HONCHO", pin), mock.patch("urllib.request.urlopen", get)):
            p.start(); self.addCleanup(p.stop)
        return get

    def test_dream_prompt_is_pinned_to_a_commit_and_checksums(self):
        self.assertRegex(up.HONCHO["commit"], "^[0-9a-f]{40}$")
        self.assertIn("{commit}", up.HONCHO["raw"])
        self.assertTrue(all(len(d) == 64 for d in up.HONCHO["files"].values()))

    def test_fetch_downloads_once_and_replaces_a_damaged_copy(self):
        get = self.pinned(b"the prompt")
        with tempfile.TemporaryDirectory() as t:
            for _ in range(2):
                self.assertEqual(up.honcho_texts(t, download=True), ["the prompt"])
            self.assertEqual(get.call_count, 1)
            self.assertIn(up.HONCHO["commit"], get.call_args[0][0])
            local = os.path.join(t, "honcho-" + up.HONCHO["version"], "src", "a.py")
            with open(local, "w") as f:
                f.write("the pro")   # cut off
            with self.assertRaisesRegex(SystemExit, "utility_prompts.py fetch"):
                up.honcho_texts(t)
            self.assertEqual(up.honcho_texts(t, download=True), ["the prompt"])
            self.assertEqual(os.listdir(os.path.dirname(local)), ["a.py"])

    def test_a_wrong_or_failed_download_stops_with_the_reason_and_stores_nothing(self):
        for answer, why in ((b"another text", "sha256 mismatch"), (urllib.error.URLError("no route"), "cannot download the Honcho dream prompt.*no route")):
            self.pinned(answer)
            with tempfile.TemporaryDirectory() as t:
                with self.assertRaisesRegex(SystemExit, why):
                    up.honcho_texts(t, download=True)
                self.assertEqual([f for _, _, fs in os.walk(t) for f in fs], [])

    def test_a_real_run_without_the_prompt_stops_and_never_uses_the_stand_in(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaisesRegex(SystemExit, "dream prompt is not in .*fetch first"):
                ut.prompts_for(fx(), ["dream"], t)

    def test_honcho_renderer_builds_strings_without_running_code(self):
        src = '''
MAX = 40
STEP = """
### Step"""
def section(*, can_edit):
    return "rules" + (f" edit up to {MAX}" if can_edit else " rewrite")
def _schema():
    return {"type": "object", "properties": {"content": {"type": "string"}}}
TOOLS = {"get_recent_observations": {"name": "get_recent_observations", "description": "recent", "input_schema": {"type": "object"}},
         "search_memory": {"name": "search_memory", "description": ("a " "b"), "input_schema": {"type": "object"}},
         "search_messages": {"name": "search_messages", "description": "m", "input_schema": {"type": "object"}},
         "create_observations_deductive": {"name": "create_observations_deductive", "description": "c", "input_schema": {"items": _schema()}},
         "delete_observations": {"name": "delete_observations", "description": "d", "input_schema": {}},
         "edit_peer_card": {"name": "edit_peer_card", "description": "e", "input_schema": {}},
         "update_peer_card": {"name": "update_peer_card", "description": "u", "input_schema": {}}}
class BaseSpecialist:
    note: str = "base note"
    def _build_target_observee_context(self, observed):
        return f"Target: {observed}\\n"
    def _build_peer_card_context(self, peer_card):
        if not peer_card:
            return ""
        facts = "\\n".join(f"- {fact}" for fact in peer_card)
        return f"CARD ({len(peer_card)} of {MAX})\\n{facts}\\n{self.peer_card_update_instruction}"
class DeductionSpecialist(BaseSpecialist):
    peer_card_update_instruction: str = "edit it"
    def build_system_prompt(self, observed, *, peer_card_enabled=True):
        _ = observed
        card = ""
        if peer_card_enabled:
            card = STEP + section(can_edit=True)
        return f"""You reason.{card}
Use {{"observations": []}}"""
    def build_user_prompt(self, observed, hints, peer_card=None, *, work_list_shown=False, peer_card_enabled=False):
        ctx = self._build_target_observee_context(observed)
        cc = self._build_peer_card_context(peer_card)
        task = "\\n4. card" if peer_card_enabled else ""
        if hints:
            return "hinted"
        start = ("WORK" if work_list_shown else "Start with recent.")
        return f"""{ctx}{cc}{start}{task}"""
'''
        system, user, tools = up.render_dream([src], "kestrel", ["IDENTITY: Name: Kestrel"])
        self.assertEqual(system, 'You reason.\n### Steprules edit up to 40\nUse {"observations": []}')
        self.assertEqual(user, "Target: kestrel\nCARD (1 of 40)\n- IDENTITY: Name: Kestrel\nedit itStart with recent.\n4. card")
        self.assertEqual([t["function"]["name"] for t in tools], up.DREAM_TOOLS)
        self.assertEqual(tools[1]["function"]["description"], "a b")
        self.assertEqual(tools[3]["function"]["parameters"]["items"]["properties"]["content"]["type"], "string")
        with self.assertRaises(up.Unsupported):
            up.render_dream([src.replace('return "rules"', 'return __import__("os").getcwd()')], "k")


class Scorers(unittest.TestCase):
    def test_loose_json(self):
        self.assertEqual(ut.loose_json('{"a": 1}', dict), ({"a": 1}, True))
        self.assertEqual(ut.loose_json('```json\n{"a": 1}\n```', dict), ({"a": 1}, False))
        self.assertEqual(ut.loose_json('~~~json\n["x", "y",\n]\n~~~', list), (["x", "y"], False))
        self.assertEqual(ut.loose_json("no json here", list), (None, False))

    def test_has_any_matches_word_starts(self):
        self.assertTrue(ut.has_any("Retention is 14 days now", [["14", "day"]]))
        self.assertTrue(ut.has_any("a contradiction", ["contradict"]))
        self.assertFalse(ut.has_any("postgres 160", [["postgres", "16"]]))
        self.assertTrue(ut.has_any("PostgreSQL 16.4", [["postgresql", "16"]]))

    def chunk(self):
        return {"paths": ["docs/a.part-01.md", "docs/a.part-02.md"]}

    def test_graphify_chunk_needs_every_file(self):
        node = lambda i, p: {"id": i, "label": i, "file_type": "document", "source_file": p}
        both = json.dumps({"nodes": [node("x", "docs/a.part-01.md"), node("y", "docs/a.part-02.md")],
                           "edges": [{"source": "x", "target": "y", "relation": "references", "confidence": "EXTRACTED"}]})
        d, nodes, edges = ut.score_chunk(self.chunk(), both, "stop")
        self.assertTrue(d["passed"])
        one = json.dumps({"nodes": [node("x", "docs/a.part-01.md")], "edges": []})
        self.assertFalse(ut.score_chunk(self.chunk(), one, "stop")[0]["passed"])   # a file left out: the shrink guard's failure
        self.assertFalse(ut.score_chunk(self.chunk(), both, "length")[0]["passed"])   # cut off at the output limit
        h = ut.score_chunk(self.chunk(), '{"nodes": [], "edges": []}', "stop")[0]
        self.assertTrue(h["hollow"] and not h["passed"])
        self.assertTrue(ut.score_chunk(self.chunk(), "<think>x</think>" + both, "stop")[0]["passed"])

    def test_graphify_doc_recall(self):
        ref = {"entities": ["ensurepip", "pip", "PyPI"], "relations": [["ensurepip", "pip"], ["*", "PEP 439"]]}
        nodes = [{"id": "pep_0453_ensurepip", "label": "ensurepip module"}, {"id": "p", "label": "pip"}, {"id": "r", "label": "PEP 439"}]
        edges = [{"source": "pep_0453_ensurepip", "target": "p"}, {"source": "p", "target": "r"}]
        r = ut.score_doc(ref, nodes, edges)
        self.assertAlmostEqual(r["entity_recall"], 2 / 3)
        self.assertEqual(r["relation_recall"], 1.0)

    def test_compress(self):
        ref = {"must_keep": [{"fact": "t", "any": [["02:30"]]}, {"fact": "r", "any": [["14", "day"]]}],
               "must_not": [{"fact": "old", "any": [["03:00"]], "unless": [["02:30"]]}], "max_words": 150}
        good = ut.score_compress(ref, 10000, "The timer moved from 03:00 to 02:30 UTC and retention is 14 days.", "stop")
        self.assertTrue(good["passed"]) and self.assertEqual(good["score"], 1.0)
        stale = ut.score_compress(ref, 10000, "The timer runs at 03:00 with 14 days of retention.", "stop")
        self.assertFalse(stale["passed"])
        self.assertEqual(stale["detail"]["stale"], ["old"])
        bullets = ut.score_compress(ref, 10000, "- 02:30\n- 14 days", "stop")
        self.assertFalse(bullets["detail"]["format_ok"])
        self.assertEqual(ut.score_compress(ref, 10, "x" * 100, "stop")["score"], 0.0)   # longer than the input

    def test_memorize(self):
        ref = {"durable": [{"fact": "name", "any": [["dana"]]}, {"fact": "db", "any": [["postgres", "16"]]}],
               "ephemeral": [{"fact": "old db", "any": [["postgres 15"]], "unless": [["postgres", "16"]]}, {"fact": "marker", "any": [["zebra"]]}]}
        ok = ut.score_memorize(ref, '~~~json\n["User is Dana", "Reports DB is Postgres 16 (not Postgres 15)",\n]\n~~~', "stop")
        self.assertTrue(ok["passed"]) and self.assertFalse(ok["detail"]["strict_json"])
        bad = ut.score_memorize(ref, '["User is Dana", "Test marker ZEBRA used"]', "stop")
        self.assertEqual(bad["detail"]["ephemeral"], ["marker"])
        self.assertFalse(bad["passed"])
        self.assertEqual(ut.score_memorize(ref, "I memorized it.", "stop")["score"], 0.0)


class Renderers(unittest.TestCase):
    def test_compress_input_is_the_middle_of_the_longest_topic(self):
        chat = {"topics": [2, 4], "messages": [{"ai": False, "content": {"user_message": "a"}}, {"ai": True, "content": "b"},
                                               {"ai": False, "content": {"user_message": "c"}}, {"ai": True, "content": "{\n \"x\": 1\n}"},
                                               {"ai": False, "content": {"tool_name": "t", "tool_result": "r"}}, {"ai": True, "content": "end"}]}
        self.assertEqual(ut.compress_input(chat), ['ai: {\n "x": 1\n}', 'user: {"tool_name":"t","tool_result":"r"}'])
        self.assertEqual(up.render_a0("{{content}}", content=ut.compress_input(chat))[:6], "['ai: ")

    def test_memorize_input_keeps_the_tail(self):
        chat = {"messages": [{"ai": False, "content": {"user_message": "x" * 100}}, {"ai": True, "content": "end"}]}
        t = ut.memorize_input(chat, 50)
        self.assertEqual(len(t), 50)
        self.assertTrue(t.endswith("assistant: end"))
        self.assertGreater(len(ut.memorize_input(fx()["_chat"], 10 ** 9)), 80000)   # past the cut: the cut matters


class Dream(unittest.TestCase):
    def test_store_rejects_invented_ids_and_final_round_refuses_search(self):
        w = fx()["_world"]
        s = ut.Store(w)
        r = s.call("create_observations_deductive", {"observations": [{"content": "x", "source_ids": ["nope"], "premises": ["p"]}]})
        self.assertIn("rejected 1", r)
        self.assertEqual((s.invented, len(s.created)), (1, 0))
        self.assertEqual(s.call("delete_observations", {"observation_ids": ["obs_u1a", "nope"]}), "Deleted 1 observations")
        self.assertIn("[id:obs_u1b]", s.call("search_memory", {"query": "platform sync"}))
        self.assertTrue(s.call("unknown", {}).startswith("ERROR"))

    def test_wrong_deletes_cost(self):
        f = fx()
        p = ut.prompts_for(f, ["dream"], "/nonexistent", fixture_only=True)["dream"]
        class Deleter:
            step = 0
            def __call__(self, msgs, params, task, ctx):
                self.step += 1
                tc = [{"id": "1", "function": {"name": "delete_observations", "arguments": json.dumps({"observation_ids": ["obs_f00", "obs_d1a", "obs_d1b"]})}}]
                return {"content": "" if self.step == 1 else "DONE", "tool_calls": tc if self.step == 1 else [], "finish": "stop", "wall": 0,
                        "prompt_tokens": 0, "completion_tokens": 0}
        r = ut.run_dream(f, p, Deleter(), 0, 20)
        self.assertFalse(r["passed"])
        self.assertIn("obs_f00", r["detail"]["wrongful_deletes"])
        self.assertIn("obs_d1a", r["detail"]["wrongful_deletes"])   # both copies of a duplicate gone

    def test_round_limit(self):
        f = fx()
        p = ut.prompts_for(f, ["dream"], "/nonexistent", fixture_only=True)["dream"]
        seen = []
        def searcher(msgs, params, task, ctx):
            seen.append([t["function"]["name"] for t in params["tools"]])
            tc = [{"id": "1", "function": {"name": "search_memory", "arguments": "{\"query\": \"kestrel\"}"}}]
            return {"content": "", "tool_calls": tc, "finish": "stop", "wall": 0, "prompt_tokens": 0, "completion_tokens": 0}
        r = ut.run_dream(f, p, searcher, 0, 3)
        self.assertEqual(len(seen), 4)
        self.assertNotIn("search_memory", seen[-1])   # the final call at the limit offers only the write tools
        self.assertEqual(r["detail"]["ended"], "max_rounds")


class Players(unittest.TestCase):
    def run_player(self, player):
        with tempfile.TemporaryDirectory() as t:
            out = os.path.join(t, "u.json")
            ut.main(["x", out, "--fixture-only", "--player", player, "--reps", "2", "--prompt-cache", os.path.join(t, "none")])
            with open(out) as f:
                return json.load(f)

    def test_good_passes_everything_lost_nothing(self):
        good, lost = self.run_player("good"), self.run_player("lost")
        self.assertEqual(good["suite"], "utility")
        self.assertTrue(all(v["passed"] == v["n"] == 2 for v in good["summary"].values()))
        self.assertEqual(good["score"], 1.0)
        self.assertTrue(all(v["passed"] == 0 for v in lost["summary"].values()))
        self.assertEqual(lost["score"], 0.0)
        self.assertTrue(good["fixture_only"] and good["prompts"]["dream"]["version"] == "stand-in")
        self.assertEqual(good["fixture"]["hash"], ut.fixture_hash(ut.DEFAULT_FIXTURE))
        self.assertEqual(set(good["summary"]), set(standard.STANDARD["utility"]["tasks"]))


class Atlas(unittest.TestCase):
    def test_utility_record_counts_only_todays_fixture(self):
        import bench_atlas
        ok = {"dir": "d1", "when": "w", "data": {"fixture": {"hash": ut.fixture_hash(ut.DEFAULT_FIXTURE)},
                                                 "prompts": {"dream": {"version": up.HONCHO["version"] + " (" + up.HONCHO["commit"][:8] + ")"}},
                                                 "summary": {"graphify": {"n": 3, "score": 0.5, "pass_rate": 0.0}, "dream": {"n": 3, "score": 1.0, "pass_rate": 1.0}}}}
        old = {"dir": "d0", "when": "w", "data": dict(ok["data"], fixture={"hash": "0" * 64}, summary={"compress": {"n": 3, "score": 1.0, "pass_rate": 1.0}})}
        stand_in = {"dir": "d2", "when": "w", "data": dict(ok["data"], prompts={"dream": {"version": "stand-in"}}, summary={"dream": {"n": 5, "score": 0.0, "pass_rate": 0}})}
        r = bench_atlas.utility_record({"utility": [ok, old, stand_in]})
        self.assertEqual(r["by_task"], {"graphify": 50.0, "compress": None, "memorize": None, "dream": 100.0})
        self.assertEqual((r["all"], r["n"], r["complete"]), (75.0, 2, False))
        self.assertIsNone(bench_atlas.utility_record({"utility": [old]}))


class Standard(unittest.TestCase):
    def test_utility_is_in_the_standard_for_every_model(self):
        self.assertEqual(standard.STANDARD["utility"]["tasks"], ut.TASKS)
        self.assertEqual(set(standard.WEIGHTS["utility"]), set(ut.TASKS))
        self.assertEqual(standard.max_weights()["utility"], 10.0)


if __name__ == "__main__":
    unittest.main()

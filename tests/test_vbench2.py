#!/usr/bin/env python3
"""Tests for the speed suite (vbench2.py) when requests fail (cards 47 and 55): an empty answer or an HTTP error is recorded as a failed
request, counts in no speed number, and the rows around it survive."""
import datetime as dt, json, os, subprocess, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "barrelgirl"))
import bench_recipe as br  # noqa: E402
import bench_ui as ui  # noqa: E402


FOREVER = br.OLLAMA_FOREVER_S


def expiry(seconds):
    """expires_at as Ollama prints it, SECONDS from now: FOREVER - 30 is a pinned model last used 30 seconds ago."""
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%f") + "123Z"


class Handler(BaseHTTPRequestHandler):
    bad, n, lock = {}, 0, threading.Lock()   # bad: streamed request number (from 1) -> how it fails; 0 stands for every request

    ps = []   # what /api/ps lists; None: it does not answer
    caps = {}   # model -> capabilities in /api/show; a model that is not here gets an answer without them

    def log_message(self, *a):
        pass

    def do_GET(self):
        ok = self.path == "/api/ps" and self.ps is not None
        self.send_response(200 if ok else 404)
        self.end_headers()
        self.wfile.write(json.dumps({"models": self.ps}).encode() if ok else b"")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        how = None
        if self.path == "/api/show":
            self.send_response(200); self.end_headers()
            self.wfile.write(json.dumps({"capabilities": self.caps[body["model"]]} if body["model"] in self.caps else {}).encode())
            return
        if body.get("stream"):
            with self.lock:
                Handler.n += 1
                how = self.bad.get(0) or self.bad.get(Handler.n)
        self.send_response(500 if how == "http" else 200)
        self.end_headers()
        if not body.get("stream"):
            self.wfile.write(json.dumps({"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": 100, "completion_tokens": 1}}).encode())
            return
        ev = [] if how in ("empty", "http") else [{"choices": [{"delta": {"content": "" if how == "no-text" else "a"}}]}] * 3
        if how not in ("empty", "http"):
            ev = ev + [{"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 0 if how == "no-text" else 30}}]
        for e in ev:
            self.wfile.write(b"data: " + json.dumps(e).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


class FailedRequests(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def bench(self, bad, rows="1k,c8-1k", ps=(), more=(), caps={}):
        Handler.caps = caps
        Handler.bad, Handler.n, Handler.ps = bad, 0, ps if ps is None else list(ps)
        out = Path(self.tmp.name, "vbench2-x.json")
        p = subprocess.run([sys.executable, str(ROOT / "barrelgirl" / "vbench2.py"), "x", str(out), "--model", "m", "--rows", rows, "--engine-kind", "ollama",
                            "--base", "http://127.0.0.1:%d" % self.srv.server_port, *more], capture_output=True, env=dict(os.environ, XDG_CACHE_HOME=self.tmp.name), text=True, timeout=120)
        return p, json.loads(out.read_text()) if out.exists() else None

    def test_clean_run(self):
        p, d = self.bench({})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((d["requests_sent"], d["requests_failed"], [r["failed"] for r in d["results"]]), (27, 0, [0] * 6))

    def test_busy_ollama_is_refused_and_can_be_accepted_by_name(self):
        ps = [{"name": "m:latest", "expires_at": expiry(300)}, {"name": "embedder:latest", "expires_at": expiry(FOREVER - 30)}]
        p, d = self.bench({}, rows="1k", ps=ps)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("engine busy before the run; refusing to benchmark: other models loaded and recently used: embedder:latest (last used ", p.stderr)
        self.assertEqual((d, Handler.n), (None, 0))   # no request was sent
        p, d = self.bench({}, rows="1k", ps=ps, more=["--ignore-loaded", "embedder"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((d["ignored_loaded"], d["engine_busy_after"]), (["embedder:latest (ignored)"], 0))
        p, d = self.bench({}, rows="1k", ps=None)
        self.assertIn("refusing to benchmark: cannot read /api/ps", p.stderr)

    def test_an_embedding_only_model_does_not_count_but_is_recorded(self):
        ps = [{"name": "embedder:latest", "expires_at": expiry(FOREVER - 1)}]
        p, d = self.bench({}, rows="1k", ps=ps, caps={"embedder:latest": ["embedding"]})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((d["ignored_loaded"], d["engine_busy_after"]), (["embedder:latest (embedding only)"], 0))
        for caps in ({"embedder:latest": ["embedding", "completion"]}, {"embedder:latest": []}, {}):
            p, d = self.bench({}, rows="1k", ps=ps, caps=caps)
            self.assertIn("refusing to benchmark: other models loaded and recently used: embedder:latest", p.stderr, caps)

    def test_the_second_model_of_a_chain_runs_while_the_first_is_still_loaded(self):
        first = {"name": "m:latest", "expires_at": expiry(10800)}
        p, _ = self.bench({}, rows="1k", ps=[first])
        self.assertEqual(p.returncode, 0, p.stderr)
        second = ["--model", "n"]   # the later flag wins
        p, d = self.bench({}, rows="1k", ps=[first, {"name": "n:latest", "expires_at": expiry(10800)}], more=second)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(d["ignored_loaded"], ["m:latest (last used by the bench)"])
        p, _ = self.bench({}, rows="1k", ps=[dict(first, expires_at=expiry(10860))], more=second)   # somebody else used m since
        self.assertIn("other models loaded and recently used: m:latest (used within its keep_alive)", p.stderr)

    def test_keep_alive_in_effect_is_recorded(self):
        _, d = self.bench({}, rows="1k", ps=[{"name": "m:latest", "expires_at": expiry(FOREVER)}])
        self.assertEqual((d["keep_alive"]["value"], d["keep_alive"]["source"]), (-1, "api_ps"))
        _, d = self.bench({3: "empty"}, rows="1k", ps=[{"name": "m:latest", "expires_at": expiry(600)}])   # the last request failed
        self.assertIsNone(d["keep_alive"]["value"])
        self.assertGreater(d["keep_alive"]["at_least_s"], 500)
        _, d = self.bench({}, rows="1k")
        self.assertNotIn("keep_alive", d)   # not loaded: nothing recorded

    def test_failed_requests_are_recorded_and_the_rest_is_kept(self):
        # requests 1 to 3 are the single rows (cold, warm 0, warm 1), 4 to 11 the cold row of 8
        p, d = self.bench({2: "empty", 3: "no-text", 5: "http"})
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = {r["name"]: r for r in d["results"]}
        self.assertEqual(len(rows), 6)
        self.assertEqual(d["requests_failed"], 3)
        for name in ("single-1k-warm-0", "single-1k-warm-1"):
            r = rows[name]
            self.assertEqual((r["failed"], r["mean_ttft"], r["mean_decode_tps"], r["agg_decode_tps"]), (1, None, None, None))
            self.assertIn("empty response", r["reqs"][0]["error"])
        c = rows["conc8-1k-cold"]
        ok = [q for q in c["reqs"] if "error" not in q]
        self.assertEqual((c["n"], c["failed"], len(ok), c["completion_tokens"]), (8, 1, 7, 210))
        self.assertAlmostEqual(c["mean_ttft"], sum(q["ttft"] for q in ok) / 7)
        self.assertEqual(sum("HTTPError" in q.get("error", "") for q in c["reqs"]), 1)
        self.assertIn("FAILED 1 of 8", p.stdout)
        # the page: a failed warm row gives no number, never a zero
        self.assertIsNone(ui.vbench_decode({"rows": rows}, "1k"))
        self.assertGreater(ui.vbench_ttft({"rows": rows}, "1k"), 0)

    def test_all_failed_writes_no_result(self):
        p, d = self.bench({0: "empty"}, rows="1k")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("every request failed", p.stderr)
        self.assertIsNone(d)


class OllamaPs(unittest.TestCase):
    """What the bench reads from /api/ps (card 14)."""
    M = staticmethod(lambda name, **k: dict({"name": name, "expires_at": "x", "pinned": False, "left_s": 100.0, "idle_s": None}, **k))

    def read(self, models, date="Fri, 01 Jan 2027 21:07:19 GMT"):
        res = mock.MagicMock()
        res.__enter__.return_value = mock.Mock(headers={"Date": date}, read=lambda: json.dumps({"models": models}).encode())
        with mock.patch("urllib.request.urlopen", return_value=res):
            return br.ollama_ps("http://o")

    def test_reads_the_servers_own_answer(self):
        # a live answer of Ollama 0.40.21: a pinned model whose last request the server log puts at 21:07:17
        a, b, c = self.read([{"name": "e:latest", "expires_at": "2319-04-13T20:54:34.1288534Z"},
                             {"name": "u:8b", "expires_at": "2027-01-01T22:11:19.123456789+01:00"}, {"name": "odd", "expires_at": ""}])
        self.assertTrue(a["pinned"])
        self.assertAlmostEqual(a["idle_s"], 1.7, delta=0.1)
        self.assertEqual((b["pinned"], round(b["left_s"]), b["idle_s"]), (False, 240, None))
        self.assertEqual((c["left_s"], c["idle_s"]), (None, None))

    def test_only_other_recently_used_models_count(self):
        for name, value in (("ollama_embedding_only", False), ("ollama_own", {})):
            p = mock.patch.object(br, name, return_value=value); p.start(); self.addCleanup(p.stop)
        pin = lambda n, idle: self.M(n, pinned=True, left_s=9e9, idle_s=idle)
        others = lambda *ms, **k: [t.split(" ")[0] for t in br.ollama_others("http://o", ms, "ollama/me", **k)[0]]
        self.assertEqual(others(self.M("me:latest"), pin("old", 301.0), pin("new", 299.0), pin("odd", None), self.M("plain")), ["new", "odd", "plain"])
        self.assertEqual(others(pin("new:latest", 1.0), self.M("plain"), ignore="new, other"), ["plain"])

    def test_keep_alive_says_only_what_was_seen(self):
        ka = br.ollama_keep_alive
        self.assertEqual(ka([self.M("m", left_s=298.4)], "m", since=1.2)["value"], 300)
        rec = ka([self.M("m", left_s=170.9)], "m:latest")   # a stamp long after the last request: a lower bound, no value
        self.assertEqual((rec["value"], rec["at_least_s"]), (None, 170))
        self.assertIsNone(ka([self.M("other")], "m", since=1))
        self.assertIsNone(ka([self.M("m", left_s=-5.0)], "m", since=1))

    def test_a_finished_run_survives_an_ollama_that_went_away(self):
        with mock.patch.object(br, "ollama_ps", side_effect=OSError("gone")):
            self.assertEqual(br.ollama_after("http://o", "m", left=["e (embedding only)"]), {"engine_busy_after": None, "ignored_loaded": ["e (embedding only)"]})


class OtherSuites(unittest.TestCase):
    """ladder.py, agent_tasks.py and utility.py leave the same note, so a chain may end on any of them (card 14)."""

    def test_each_suite_notes_its_model(self):
        import agent_tasks, contextlib, io, ladder, utility
        rep = dict(turns=1, correct=True, bad_args=False, no_call=False, loop=False, prompt_tokens=8000, reasoning=0, completion=10, ttft=None, wall=1.0)
        play = utility.Player(utility.load_fixture(str(ROOT / "barrelgirl/fixtures/utility")), "good")
        with tempfile.TemporaryDirectory() as t, mock.patch.object(br, "ollama_remember") as note, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(ladder, "rep", return_value=rep), mock.patch.object(utility, "engine_call", play), \
                mock.patch.object(agent_tasks, "engine_reply", side_effect=OSError("down")):
            common = ["--engine-kind", "ollama", "--base", "http://o:1", "--reps", "1"]
            ladder.main(["x", t + "/l.json", "--model", "l:1", "--max-ctx", "40000", "--rungs", "8000"] + common)
            utility.main(["x", t + "/u.json", "--model", "u:1", "--tasks", "compress"] + common)
            agent_tasks.main(["x", t + "/a.json", "--model", "a:1", "--profile", "small", "--tasks", "multistep"] + common)
        self.assertEqual([c.args for c in note.call_args_list], [("http://o:1", m) for m in ("l:1", "u:1", "a:1")])


if __name__ == "__main__":
    unittest.main()

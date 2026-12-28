#!/usr/bin/env python3
"""Tests for the speed suite (vbench2.py) when requests fail (cards 47 and 55): an empty answer or an HTTP error is recorded as a failed
request, counts in no speed number, and the rows around it survive."""
import json, subprocess, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "barrelgirl"))
import bench_ui as ui  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    bad, n, lock = {}, 0, threading.Lock()   # bad: streamed request number (from 1) -> how it fails; 0 stands for every request

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        how = None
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

    def bench(self, bad, rows="1k,c8-1k"):
        Handler.bad, Handler.n = bad, 0
        out = Path(self.tmp.name, "vbench2-x.json")
        p = subprocess.run([sys.executable, str(ROOT / "barrelgirl" / "vbench2.py"), "x", str(out), "--model", "m", "--rows", rows, "--engine-kind", "ollama",
                            "--base", "http://127.0.0.1:%d" % self.srv.server_port], capture_output=True, text=True, timeout=120)
        return p, json.loads(out.read_text()) if out.exists() else None

    def test_clean_run(self):
        p, d = self.bench({})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((d["requests_sent"], d["requests_failed"], [r["failed"] for r in d["results"]]), (27, 0, [0] * 6))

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


if __name__ == "__main__":
    unittest.main()

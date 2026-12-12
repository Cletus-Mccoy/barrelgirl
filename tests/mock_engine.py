#!/usr/bin/env python3
"""A tiny OpenAI-compatible streaming engine for tests and dry runs of the speed rows (card 41). No model: it counts 4 characters as a
token, keeps a prefix cache per conversation (keyed by the system message), prefills one request at a time at PREFILL tok/s (the
uncached part only) and shares DECODE tok/s between the streams that are decoding. Usage reports prompt and cached tokens.

usage: mock_engine.py PORT [--prefill 1750] [--decode 20]"""
import argparse, json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Engine:
    def __init__(self, prefill, decode):
        self.prefill, self.decode = prefill, decode
        self.cache, self.lock, self.prefill_lock, self.decoding = {}, threading.Lock(), threading.Lock(), 0

    def handler(self):
        eng = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                msgs = body["messages"]
                text = "".join(m.get("content") or "" for m in msgs)
                prompt = len(text) // 4
                key = msgs[0].get("content", "") if msgs else ""
                with eng.lock:
                    cached = min(eng.cache.get(key, 0), prompt)
                with eng.prefill_lock:   # one prefill at a time, like a busy engine step
                    time.sleep((prompt - cached) / eng.prefill)
                n = max(1, min(body.get("max_tokens") or 16, max(body.get("min_tokens") or 1, 1)))
                if not body.get("stream"):
                    self._send(200, json.dumps({"choices": [{"message": {"content": "x"}, "finish_reason": "stop"}],
                                                "usage": {"prompt_tokens": prompt, "completion_tokens": 1}}).encode())
                    return
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
                with eng.lock:
                    eng.decoding += 1
                try:
                    for i in range(n):
                        with eng.lock:
                            share = eng.decoding
                        time.sleep(share / eng.decode)
                        self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": "tok%d " % i}}]}).encode() + b"\n\n")
                finally:
                    with eng.lock:
                        eng.decoding -= 1
                        eng.cache[key] = prompt + n
                u = {"prompt_tokens": prompt, "completion_tokens": n, "prompt_tokens_details": {"cached_tokens": cached}}
                self.wfile.write(b"data: " + json.dumps({"choices": [], "usage": u}).encode() + b"\n\ndata: [DONE]\n\n")

            def _send(self, code, data):
                self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(data)
        return H


def serve(port, prefill, decode):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Engine(prefill, decode).handler())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("port", type=int); ap.add_argument("--prefill", type=float, default=1750); ap.add_argument("--decode", type=float, default=20)
    a = ap.parse_args()
    serve(a.port, a.prefill, a.decode)
    print("mock engine on 127.0.0.1:%d" % a.port, flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        sys.exit(0)

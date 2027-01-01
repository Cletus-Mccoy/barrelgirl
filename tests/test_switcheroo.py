#!/usr/bin/env python3
"""Tests for the switcheroo (card 15): the site policy, the root executor and the unprivileged HTTP API."""
import copy, datetime as dt, json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROLE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROLE / "barrelgirl"))
import bench_recipe as br  # noqa: E402
import swap_policy as sp  # noqa: E402
import switcheroo_exec as sx  # noqa: E402
import switcheroo  # noqa: E402


def site(tmp):
    """A policy that admits the example recipe, with its weights folder and an HF cache in TMP."""
    weights = os.path.join(tmp, "models", "Inkling-2-Mini")
    os.makedirs(weights)
    hub = os.path.join(tmp, "hf", "hub", "models--org--m", "snapshots", "abc")
    os.makedirs(hub)
    pol = dict(sp.DEFAULTS, host="example-host", images=["vllm/vllm-openai"], docker_flags=["--gpus=all", "--ipc=host", "--privileged", "--restart=no"],
               mounts=["%s:/models/Inkling-2-Mini:ro" % weights], forbidden_containers=["vllm"], hf_cache=os.path.join(tmp, "hf"),
               local_weights_roots=[os.path.join(tmp, "models")])
    r = br.load(str(ROLE / "tests/fixtures/example-recipe.yml"))
    r["model"]["weights_path_on_host"] = weights
    r["serve"]["mounts"] = ["%s:/models/Inkling-2-Mini:ro" % weights]
    return pol, r


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pol, self.r = site(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def bad(self, mutate, needle):
        r = copy.deepcopy(self.r)
        mutate(r)
        errs = sp.check(r, self.pol)
        self.assertTrue(any(needle in e for e in errs), errs)

    def test_example_recipe_passes(self):
        self.assertEqual(sp.check(self.r, self.pol), [])

    def test_hf_weights_must_be_in_cache(self):
        r = copy.deepcopy(self.r)
        r["model"].update(source="hf", name="org/m"); r["serve"]["served_names"][0] = "org/m"; r["serve"]["mounts"] = []
        self.assertEqual(sp.check(r, self.pol), [])
        r["model"]["name"] = r["serve"]["served_names"][0] = "org/other"
        self.assertTrue(any("HF cache" in e for e in sp.check(r, self.pol)))

    def test_refusals(self):
        self.bad(lambda r: r["engine"].update(image="evil/vllm:latest"), "image")
        self.bad(lambda r: r["engine"].update(image_digest="sha256:xyz"), "digest")
        self.bad(lambda r: r["serve"]["docker"].append("--volume=/:/host"), "docker flag")
        self.bad(lambda r: r["serve"]["docker"].append("--cap-add=ALL"), "docker flag")
        self.bad(lambda r: r["serve"]["mounts"].append("/etc:/etc"), "mount")
        self.bad(lambda r: r["serve"]["env"].update(LD_PRELOAD="/x.so"), "env")
        self.bad(lambda r: r["serve"]["env"].update(VLLM_API_KEY="x"), "env")
        self.bad(lambda r: r["serve"]["env"].update(VLLM_X="a b"), "unsafe")
        self.bad(lambda r: r["serve"]["args"].append("--x=$(id)"), "unsafe value")
        self.bad(lambda r: r["serve"]["args"].append("--x=`id`"), "unsafe value")
        self.bad(lambda r: r["serve"]["args"].append("--api-key=abc"), "set by the swap tool")
        self.bad(lambda r: r["serve"]["args"].append("rm"), "--flag")
        self.bad(lambda r: r["serve"]["served_names"].append("a'b"), "served name")
        self.bad(lambda r: r["serve"].update(container_name="vllm"), "container")
        self.bad(lambda r: r["serve"].update(port=8001), "port")
        self.bad(lambda r: r["serve"].update(command_prefix=["sh", "-c"]), "command_prefix")
        self.bad(lambda r: r["serve"].update(speculative_config={"method": "x'; id"}), "speculative")
        self.bad(lambda r: r.update(host="other"), "host")
        self.bad(lambda r: r["model"].update(weights_path_on_host="/etc"), "outside")
        self.bad(lambda r: r["model"].update(weights_path_on_host=os.path.join(self.tmp.name, "models", "..", "..")), "outside")

    def test_json_arg_only_for_docker_run(self):
        r = copy.deepcopy(self.r)
        r["serve"]["args"].append('--default-chat-template-kwargs={"reasoning_effort": "low"}')
        self.assertEqual(sp.check(r, self.pol), [])
        r["serve"]["args"][-1] = '--default-chat-template-kwargs={"reasoning_effort": "lo w"}'
        self.assertTrue(sp.check(r, self.pol))
        r["serve"]["args"][-1] = '--default-chat-template-kwargs={"reasoning_effort": "low"}'
        r["engine"]["launch"] = "compose-serve"
        pol = dict(self.pol, launches=["docker-run", "compose-serve"])
        self.assertTrue(any("unsafe value" in e for e in sp.check(r, pol)))

    def test_dotted_flag_and_compose_container(self):
        r = copy.deepcopy(self.r); r["serve"]["args"].append("--attention-config.indexer_kv_dtype=fp8")
        self.assertEqual(sp.check(r, self.pol), [])
        r["serve"].update(container_name="vllm"); r["engine"]["launch"] = "compose-serve"
        self.assertEqual(sp.check(r, dict(self.pol, launches=["docker-run", "compose-serve"])), [])

    def test_compose_serve_needs_policy(self):
        r = copy.deepcopy(self.r); r["engine"]["launch"] = "compose-serve"
        self.assertTrue(any("launch" in e for e in sp.check(r, self.pol)))

    def test_request(self):
        req = {"action": "swap", "recipe": self.r, "version": 2, "hash": br.recipe_hash(self.r), "minutes": 30}
        self.assertEqual(sp.check_request(req, self.pol), [])
        self.assertTrue(sp.check_request(dict(req, hash="0" * 64), self.pol))
        self.assertTrue(sp.check_request(dict(req, minutes=600), self.pol))
        self.assertTrue(sp.check_request(dict(req, minutes=True), self.pol))
        self.assertTrue(sp.check_request(dict(req, extra=1), self.pol))
        self.assertTrue(sp.check_request(dict(req, action="shell"), self.pol))
        self.assertEqual(sp.check_request({"action": "revert"}, self.pol), [])

    def test_policy_file_rejects_unknown_keys(self):
        p = os.path.join(self.tmp.name, "p.json")
        json.dump({"images": [], "allow_everything": True}, open(p, "w"))
        with self.assertRaises(ValueError):
            sp.load(p)


class FakeRunner:
    def __init__(self, units="", pgrep=1):
        self.calls, self.units, self.pgrep = [], units, pgrep

    def __call__(self, cmd):
        self.calls.append(cmd)
        if cmd[:2] == ["systemctl", "list-units"]:
            return 0, self.units
        if cmd[0] == "pgrep":
            return self.pgrep, ""
        return 0, ""


class ExecTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pol, self.r = site(self.tmp.name)
        self.state = os.path.join(self.tmp.name, "state")
        self.req = {"action": "swap", "recipe": self.r, "version": 3, "hash": br.recipe_hash(self.r), "minutes": 45}
        self._load = sx.engine_load
        sx.engine_load = lambda engine: 0.0

    def tearDown(self):
        sx.engine_load = self._load
        self.tmp.cleanup()

    def ex(self, runner):
        return sx.Exec(self.state, self.pol, "/usr/local/sbin/recipe_swap.py", "http://127.0.0.1:1", runner)

    def test_swap_starts_unit_and_revert_timer(self):
        run = FakeRunner()
        res = self.ex(run).handle("20261205-090000-abcdef", self.req)
        self.assertEqual(res["state"], "started", res)
        start = [c for c in run.calls if c[0] == "systemd-run"]
        self.assertEqual(len(start), 2)
        self.assertIn("switcheroo-20261205-090000-abcdef", start[0])
        self.assertIn("--hold", start[0]); self.assertIn("--no-bench", start[0])
        self.assertIn("--recipe-version", start[0])
        self.assertIn("--on-active=45min", start[1])
        self.assertEqual(start[1][-3:], ["systemctl", "stop", "switcheroo-20261205-090000-abcdef.service"])
        st = json.load(open(os.path.join(self.state, "state.json")))
        self.assertEqual((st["recipe"], st["version"], st["state"]), ("example-recipe", 3, "running"))
        saved = json.load(open(os.path.join(self.state, "recipes", "20261205-090000-abcdef.json")))
        self.assertEqual(br.recipe_hash(saved), self.req["hash"])

    def test_refuses_while_other_swap_or_busy(self):
        run = FakeRunner()
        res = self.ex(lambda c: (0, "123") if c[0] == "pgrep" else run(c)).handle("20261205-090000-000001", self.req)
        self.assertEqual(res["state"], "refused")
        sx.engine_load = lambda engine: 2.0
        res = self.ex(FakeRunner()).handle("20261205-090000-000002", self.req)
        self.assertEqual(res["state"], "refused")
        self.assertIn("busy", res["errors"][0])
        res = self.ex(FakeRunner()).handle("20261205-090000-000003", dict(self.req, force=True))
        self.assertEqual(res["state"], "started")

    def test_the_executor_does_not_count_itself_as_another_swap(self):
        # its own command line carries --swap-tool .../recipe_swap.py, so pgrep -f finds the executor itself
        run = FakeRunner()
        res = self.ex(lambda c: (0, str(os.getpid())) if c[0] == "pgrep" else run(c)).handle("20261205-090000-000005", self.req)
        self.assertEqual(res["state"], "started", res)
        self.assertFalse(sx.other_swap_running(lambda c: (0, str(os.getpid()) + "\n")))
        self.assertTrue(sx.other_swap_running(lambda c: (0, str(os.getpid()) + "\n4242\n")))
        self.assertFalse(sx.other_swap_running(lambda c: (1, "")))

    def test_results_and_logs_take_the_group_of_their_folder(self):
        seen = []
        real = sx.os.chown
        sx.os.chown = lambda path, uid, gid: seen.append((os.path.basename(path), uid, gid))
        try:
            ex = self.ex(FakeRunner())
            ex.handle("20261205-090000-000006", self.req)
        finally:
            sx.os.chown = real
        gid = os.stat(os.path.join(self.state, "results")).st_gid
        names = {n for n, u, g in seen if (u, g) == (-1, gid)}
        self.assertIn("20261205-090000-000006.json.tmp", names)
        self.assertIn("20261205-090000-000006.log", names)

    def test_policy_checked_again(self):
        bad = copy.deepcopy(self.r); bad["serve"]["docker"].append("--volume=/:/host")
        run = FakeRunner()
        res = self.ex(run).handle("20261205-090000-000004", dict(self.req, recipe=bad, hash=br.recipe_hash(bad)))
        self.assertEqual(res["state"], "refused")
        self.assertFalse([c for c in run.calls if c[0] == "systemd-run"])

    def test_revert_stops_only_switch_units(self):
        run = FakeRunner(units="switcheroo-20261205-090000-abcdef.service loaded active running x\n"
                               "switcheroo-20261205-090000-abcdef-revert.service loaded active running y\n"
                               "switcheroo-exec.service loaded activating start z\n")
        res = self.ex(run).handle("20261205-091000-abcdef", {"action": "revert"})
        self.assertEqual(res["state"], "reverted")
        stops = [c for c in run.calls if c[:2] == ["systemctl", "stop"]]
        self.assertEqual(stops, [["systemctl", "stop", "switcheroo-20261205-090000-abcdef.service"]])

    def test_drain_removes_files_and_ignores_links(self):
        ex = self.ex(FakeRunner())
        spool = os.path.join(self.state, "spool")
        json.dump({"action": "revert"}, open(os.path.join(spool, "20261205-092000-aaaaaa.json"), "w"))
        secret = os.path.join(self.tmp.name, "secret"); open(secret, "w").write("x")
        os.symlink(secret, os.path.join(spool, "20261205-092001-bbbbbb.json"))
        open(os.path.join(spool, "notarid.json"), "w").write("{}")
        out = ex.drain()
        self.assertEqual(sorted(r["state"] for r in out), ["nothing to revert", "refused"])
        self.assertEqual(os.listdir(spool), [])
        self.assertTrue(os.path.exists(secret))


def ollama_recipe():
    """An Ollama model trial (card 30): a model already in the production Ollama, with parameters, no docker."""
    return {"schema": 1, "id": "qwen3-14b-ollama-32k", "title": "Qwen3 14B in Ollama, 32k context", "host": "example-host",
            "model": {"name": "qwen3:14b", "source": "ollama"},
            "engine": {"kind": "ollama", "launch": "ollama-model"},
            "serve": {"served_names": ["qwen3:14b"], "args": [], "parameters": {"num_ctx": 32768, "temperature": 0.6}},
            "thinking": {}, "provenance": {"state": "reconstructed"}}


class OllamaTrialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pol, _ = site(self.tmp.name)
        self.pol = dict(pol, kinds=["vllm", "ollama"], launches=["docker-run", "ollama-model"])
        self.r = ollama_recipe()
        self._models = sp.ollama_models
        sp.ollama_models = lambda url: {"qwen3:14b", "other:7b"}
        self._load = sx.engine_load

    def tearDown(self):
        sp.ollama_models = self._models
        sx.engine_load = self._load
        self.tmp.cleanup()

    def bad(self, mutate, needle, pol=None):
        r = copy.deepcopy(self.r)
        mutate(r)
        errs = sp.check(r, pol or self.pol)
        self.assertTrue(any(needle in e for e in errs), errs)

    def test_valid_recipe_passes(self):
        self.assertEqual(br.validate(self.r), [])
        self.assertEqual(sp.check(self.r, self.pol), [])

    def test_kind_is_opt_in(self):
        errs = sp.check(self.r, dict(self.pol, kinds=["vllm"]))
        self.assertTrue(any("engine.kind 'ollama' is not allowed" in e for e in errs), errs)
        self.assertEqual(sp.DEFAULTS["kinds"], ["vllm"])

    def test_launch_must_fit_the_kind(self):
        self.assertTrue(any("does not fit" in e for e in br.validate(dict(self.r, engine={"kind": "ollama", "launch": "docker-run"}))))
        self.assertTrue(any("does not fit" in e for e in br.validate(dict(self.r, engine={"kind": "vllm", "launch": "ollama-model", "image": "x"}))))

    def test_refusals(self):
        self.bad(lambda r: (r["model"].update(name="missing:1b"), r["serve"].update(served_names=["missing:1b"])), "never pulls")
        self.bad(lambda r: r["serve"]["parameters"].update(num_gpu=99), "parameter 'num_gpu' is not allowed")
        self.bad(lambda r: r["serve"]["parameters"].update(temperature="0.6; rm -rf /"), "number or a safe word")
        self.bad(lambda r: r["serve"].update(docker=["--privileged"]), "serve.docker has no meaning")
        self.bad(lambda r: r["engine"].update(image="ollama/ollama"), "engine.image has no meaning")
        self.bad(lambda r: (r["model"].update(name="Bad Name"), r["serve"].update(served_names=["Bad Name"])), "not an Ollama model name")
        self.bad(lambda r: None, "ollama_trial_name", pol=dict(self.pol, ollama_trial_name="qwen3:14b"))
        self.assertTrue(any("must be empty" in e for e in br.validate(dict(self.r, serve=dict(self.r["serve"], args=["--x"])))))

    def test_ollama_down_is_refused(self):
        sp.ollama_models = lambda url: None
        self.bad(lambda r: None, "does not answer")

    def test_executor_skips_the_vllm_busy_check_and_passes_the_trial_settings(self):
        def boom(engine):
            raise AssertionError("an Ollama trial must not ask the vLLM engine")
        sx.engine_load = boom
        run = FakeRunner()
        req = {"action": "swap", "recipe": self.r, "version": 1, "hash": br.recipe_hash(self.r), "minutes": 30}
        res = sx.Exec(os.path.join(self.tmp.name, "state"), self.pol, "/usr/local/sbin/recipe_swap.py", "http://127.0.0.1:1", run).handle(
            "20261208-200000-abcdef", req)
        self.assertEqual(res["state"], "started", res)
        start = [c for c in run.calls if c[0] == "systemd-run"][0]
        self.assertEqual(start[start.index("--ollama-url") + 1], "http://127.0.0.1:11434")
        self.assertEqual(start[start.index("--trial-name") + 1], "bench-trial")
        self.assertEqual(start[start.index("SuccessExitStatus=143") - 1], "-p", "a timed revert (SIGTERM, exit 143) is a normal end, not a failed unit (card 32)")

    def test_restore_reloads_the_models_the_trial_unloaded(self):
        # card 32, seen live: OLLAMA_MAX_LOADED_MODELS 2 unloaded both pinned production models, and restore did not load them back
        calls = []

        def call(path, body=None, method="POST", timeout=0):
            calls.append((path, body))
            if path == "/api/ps":
                return {"models": [{"name": "qwen3-8b-64k:latest", "expires_at": "2318-03-01T00:00:00Z"},
                                   {"name": "mxbai-embed-large:latest", "expires_at": "2318-03-01T00:00:00Z"},
                                   {"name": "small:latest", "expires_at": "2026-12-09T13:00:00Z"}]}
            if path == "/api/generate" and body["model"].startswith("mxbai"):
                raise urllib.error.HTTPError(path, 400, "does not support generate", {}, None)
            return {}
        loaded = br.ollama_loaded(call)
        self.assertEqual(loaded, [("qwen3-8b-64k:latest", -1), ("mxbai-embed-large:latest", -1), ("small:latest", "5m")], "pinned stays pinned")
        calls.clear()
        self.assertEqual([br.ollama_reload(call, n, k) for n, k in loaded], ["ok", "ok", "ok"])
        self.assertIn(("/api/generate", {"model": "qwen3-8b-64k:latest", "keep_alive": -1}), calls)
        self.assertIn(("/api/embed", {"model": "mxbai-embed-large:latest", "input": "warm", "keep_alive": -1}), calls, "an embedding model loads through embed")

        def down(path, body=None, method="POST", timeout=0):
            raise urllib.error.URLError("refused")
        self.assertEqual(br.ollama_loaded(down), [], "Ollama unreachable: nothing to reload, no crash")
        self.assertTrue(br.ollama_reload(down, "x", -1).startswith("failed"))

    def test_swap_tool_dry_run_plans_the_trial(self):
        import subprocess
        f = os.path.join(self.tmp.name, "r.json")
        json.dump(self.r, open(f, "w"))
        out = subprocess.run([sys.executable, str(ROLE / "barrelgirl/recipe_swap.py"), self.r["id"], "--label", "t", "--recipe-file", f,
                              "--results", self.tmp.name, "--dry-run", "--ollama-url", "http://127.0.0.1:9"],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("create bench-trial from qwen3:14b", out.stdout)


class TrialSpeedRows(unittest.TestCase):
    """card 14: a trial in a small fake Ollama: the keep_alive it asked for is recorded, and its speed rows only go when production is in use."""

    def trial(self, t, ps, caps):
        """Run recipe_swap.py with PS as the loaded models; (stdout, manifest, vbench2 result or None, requests seen)."""
        import subprocess, threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        asked = []
        used_now = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=br.OLLAMA_FOREVER_S)).strftime("%Y-%m-%dT%H:%M:%SZ")   # pinned

        class Ollama(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
                asked.append((self.path, body))
                if self.path == "/api/generate" and body.get("keep_alive") in (-1, "5m"):   # the reload after the trial is a use of the model
                    ps[:] = [dict(m, expires_at=used_now) if m["name"] == body["model"] else m for m in ps]
                usage = {"prompt_tokens": 100, "completion_tokens": 1}
                out = {"/api/tags": {"models": [{"name": "qwen3:14b"}]}, "/api/version": {"version": "0.40.21"}, "/api/ps": {"models": ps},
                       "/api/show": {"capabilities": caps.get(body.get("model"), ["completion"])},
                       "/v1/chat/completions": {"choices": [{"message": {"content": "x"}}], "usage": usage}}.get(self.path, {})
                self.send_response(200); self.end_headers()
                if body.get("stream"):
                    for e in [{"choices": [{"delta": {"content": "a"}}]}] * 2 + [{"choices": [], "usage": dict(usage, completion_tokens=30)}]:
                        self.wfile.write(b"data: " + json.dumps(e).encode() + b"\n\n")
                else:
                    self.wfile.write(json.dumps(out).encode())
            do_GET = do_POST = do_DELETE = answer
        srv = ThreadingHTTPServer(("127.0.0.1", getattr(self, "port", 0)), Ollama)
        self.port = srv.server_port   # a second trial meets the same Ollama
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            f = os.path.join(t, "r.json")
            with open(f, "w") as h:
                json.dump(ollama_recipe(), h)
            out = subprocess.run([sys.executable, str(ROLE / "barrelgirl/recipe_swap.py"), ollama_recipe()["id"], "--label", "t", "--recipe-file", f, "--rows", "1k",
                                  "--results", t, "--ollama-url", "http://127.0.0.1:%d" % srv.server_port], capture_output=True, text=True, timeout=60,
                                 env=dict(os.environ, XDG_CACHE_HOME=t))
        finally:
            srv.shutdown(); srv.server_close()
        self.assertEqual(out.returncode, 0, out.stderr)
        with open(os.path.join(t, "t", "manifest.json")) as h:
            man = json.load(h)
        vb = os.path.join(t, "t", "vbench2-t.json")
        res = json.load(open(vb)) if os.path.exists(vb) else None
        return out.stdout, man, res, asked

    def test_speed_rows_stay_next_to_an_embedding_model(self):
        with tempfile.TemporaryDirectory() as t:
            out, man, res, asked = self.trial(t, [{"name": "embedder:latest", "expires_at": "2027-01-01T00:00:00Z"}], {"embedder:latest": ["embedding"]})
        self.assertNotIn("no speed rows", out)
        self.assertEqual([r["name"] for r in res["results"]], ["single-1k-cold", "single-1k-warm-0", "single-1k-warm-1"])
        self.assertEqual((res["requests_failed"], res["ignored_loaded"], man["bench"]["suite"]), (0, ["embedder:latest (embedding only)"], "vbench2"))
        self.assertEqual(man["live"]["keep_alive"], {"value": "180m", "source": "request"})
        self.assertIn("180m", [b.get("keep_alive") for p, b in asked if p == "/api/generate"])   # the record is what was really asked

    def test_production_in_use_costs_the_speed_rows_and_the_log_says_so(self):
        with tempfile.TemporaryDirectory() as t:
            out, _, res, _ = self.trial(t, [{"name": "prod:latest", "expires_at": "2027-01-01T00:00:00Z"}], {})
        self.assertIsNone(res)
        self.assertIn("no speed rows: engine busy before the run; refusing to benchmark: other models loaded and recently used: prod:latest", out)

    def test_the_reload_after_a_trial_is_not_production_traffic(self):
        with tempfile.TemporaryDirectory() as t:
            old = "2319-04-13T10:00:00Z"   # a pinned model, last used long ago
            ps = [{"name": "prod:latest", "expires_at": old}]
            self.trial(t, ps, {})
            self.assertNotEqual(ps[0]["expires_at"], old)   # the trial's own reload moved it
            out, _, res, _ = self.trial(t, ps, {})
        self.assertNotIn("no speed rows", out)
        self.assertEqual(res["ignored_loaded"], ["prod:latest (last used by the bench)"])


class EndedTrial(unittest.TestCase):
    """card 36: a trial the revert timer stopped is shown as ended, not as running (inactive contains active)."""

    def test_inactive_unit_reads_as_ended(self):
        with tempfile.TemporaryDirectory() as t:
            pol, _ = site(t)
            app = switcheroo.App("t" * 32, os.path.join(t, "state"), pol, "http://127.0.0.1:1")
            Path(t, "state", "state.json").write_text(json.dumps({"rid": "x", "unit": "switcheroo-x", "state": "running", "ends_epoch": 0,
                                                                   "kind": "ollama"}))
            keep = switcheroo.unit_state
            try:
                switcheroo.unit_state = lambda u: "inactive"
                st = app.status()["switch"]
                self.assertEqual((st["live"], st["state"], st["seconds_left"]), (False, "ended", 0))
                switcheroo.unit_state = lambda u: "active"
                self.assertTrue(app.status()["switch"]["live"])
            finally:
                switcheroo.unit_state = keep

    def test_a_request_whose_unit_is_gone_reads_as_ended(self):
        # card 32: the request result is written as started when the unit starts; after the revert it said started for ever
        with tempfile.TemporaryDirectory() as t:
            pol, _ = site(t)
            app = switcheroo.App("t" * 32, os.path.join(t, "state"), pol, "http://127.0.0.1:1")
            os.makedirs(os.path.join(t, "state", "results"), exist_ok=True)
            rid = "20261209-122303-a2cd8b"
            Path(t, "state", "results", rid + ".json").write_text(json.dumps({"rid": rid, "state": "started", "unit": "switcheroo-" + rid}))
            keep = switcheroo.unit_state
            try:
                switcheroo.unit_state = lambda u: "inactive"
                self.assertEqual(app.get("/api/requests/" + rid, {})[1]["state"], "ended")
                switcheroo.unit_state = lambda u: "active"
                self.assertEqual(app.get("/api/requests/" + rid, {})[1]["state"], "started")
            finally:
                switcheroo.unit_state = keep

    def test_page_uses_live_not_a_substring(self):
        import switcheroo_page
        text = switcheroo_page.page([], "now")
        self.assertNotIn("/active|activating/", text)
        self.assertIn("Ollama, next to production", text)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pol, self.r = site(self.tmp.name)
        self.app = switcheroo.App("t" * 32, os.path.join(self.tmp.name, "state"), self.pol, "http://127.0.0.1:1", ["https://bench.example"])
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), switcheroo.handler(self.app))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close(); self.tmp.cleanup()

    def call(self, path, body=None, token="t" * 32, origin=None):
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode())
        if token:
            req.add_header("Authorization", "Bearer " + token)
        if origin:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read()), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read()), dict(e.headers)

    def test_token_required(self):
        self.assertEqual(self.call("/healthz", token=None)[0], 200)
        self.assertEqual(self.call("/api/status", token=None)[0], 401)
        self.assertEqual(self.call("/api/status", token="x" * 32)[0], 401)
        self.assertEqual(self.call("/api/swap", {}, token=None)[0], 401)

    def test_swap_queues_one_request(self):
        req = {"recipe": self.r, "version": 1, "hash": br.recipe_hash(self.r), "minutes": 30}
        code, body, _ = self.call("/api/swap", req)
        self.assertEqual(code, 202, body)
        spooled = json.load(open(os.path.join(self.tmp.name, "state", "spool", body["rid"] + ".json")))
        self.assertEqual(spooled["action"], "swap")
        self.assertEqual(self.call("/api/requests/" + body["rid"])[1]["state"], "queued")
        self.assertEqual(self.call("/api/swap", req)[0], 409)

    def test_swap_refused_by_policy_is_not_queued(self):
        bad = copy.deepcopy(self.r); bad["serve"]["mounts"].append("/:/host")
        code, body, _ = self.call("/api/swap", {"recipe": bad, "version": 1, "hash": br.recipe_hash(bad), "minutes": 30})
        self.assertEqual(code, 422)
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, "state", "spool")), [])
        self.assertEqual(self.call("/api/swap", {"recipe": self.r, "version": 1, "hash": br.recipe_hash(self.r), "minutes": 30, "action": "revert"})[0], 202)

    def test_cors_only_for_listed_origin(self):
        self.assertEqual(self.call("/api/status", origin="https://bench.example")[2].get("Access-Control-Allow-Origin"), "https://bench.example")
        self.assertIsNone(self.call("/api/status", origin="https://evil.example")[2].get("Access-Control-Allow-Origin"))

    def test_log_scrubs_secret_lines(self):
        os.makedirs(os.path.join(self.tmp.name, "state", "logs"))
        open(os.path.join(self.tmp.name, "state", "logs", "20261205-090000-abcdef.log"), "w").write("up after 90s\napi_key=abc\nok\n")
        code, body, _ = self.call("/api/log?rid=20261205-090000-abcdef")
        self.assertEqual(body["lines"], ["up after 90s", "ok"])
        self.assertEqual(self.call("/api/log?rid=../../etc/passwd")[0], 400)



class PageTests(unittest.TestCase):
    def test_page_carries_adopted_recipes_and_escapes(self):
        import recipes, switcheroo_page
        with tempfile.TemporaryDirectory() as tmp:
            db = recipes.open_db(os.path.join(tmp, "bench.sqlite"))
            r = br.load(str(ROLE / "tests/fixtures/example-recipe.yml"))
            r["title"] = "x </script><b>y"
            recipes.store(db, r)
            d2 = copy.deepcopy(r); d2["id"] = "draft-one"
            recipes.store(db, d2, state="draft")
            rs = switcheroo_page.store_recipes(db)
            self.assertEqual([x["id"] for x in rs], ["example-recipe"])
            self.assertEqual(rs[0]["hash"], br.recipe_hash(r))
            html = switcheroo_page.page(rs, "2026-12-05 10:00")
            self.assertNotIn("</script><b>", html)
            data = html.split('<script id="recipes" type="application/json">')[1].split("</script>")[0]
            self.assertEqual(json.loads(data)[0]["recipe"]["title"], "x </script><b>y")

    def test_root_redirects_to_page(self):
        tmp = tempfile.TemporaryDirectory()
        pol, _ = site(tmp.name)
        app = switcheroo.App("t" * 32, os.path.join(tmp.name, "state"), pol, "http://127.0.0.1:1", ["https://bench.example"])
        srv = ThreadingHTTPServer(("127.0.0.1", 0), switcheroo.handler(app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        c.request("GET", "/")
        r = c.getresponse()
        self.assertEqual((r.status, r.getheader("Location")), (302, "https://bench.example/switcheroo.html"))
        srv.shutdown(); srv.server_close(); tmp.cleanup()

if __name__ == "__main__":
    unittest.main()

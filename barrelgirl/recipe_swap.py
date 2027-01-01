#!/usr/bin/env python3
"""Serve one model from a recipe on the GPU host, benchmark it, stamp the manifest, and give the production engine back.

usage: recipe_swap.py RECIPE_ID --label LABEL [--hold] [--no-bench] [--dry-run] [--rows 1k,16k,...]

Runs on the engine host as root. Nothing happens unless the engine is idle (no running or waiting requests); production is always restored (trap).
  1. refuse if the engine is busy; read and validate the recipe (bench_recipe.py)
  2. stop production, start the recipe: engine.launch compose-serve rewrites the production serve.sh and recreates the production container,
     docker-run starts a separate container; wait for health
  3. record the live facts, run vbench2 with the primary served name, write manifest.json and recipe.json next to the result
  4. with --hold, wait for /tmp/next-release (at most --max-hold-minutes, default 3 h; 0 = until stopped) so agent benches can
     run from elsewhere, then restore
An Ollama recipe (engine.kind ollama, launch ollama-model, card 30) is a model trial inside the running production Ollama: the trial
name (--trial-name, default bench-trial) is created from a model already on the host with the recipe's serve.parameters, warmed,
benched with the ollama engine kind and deleted on restore. Production keeps running; nothing is pulled and no container changes.
Served-name deny list (card 46): the names in served_name_denylist of the switcheroo site policy (--policy, else SWITCHEROO_POLICY,
else /etc/switcheroo/policy.json; no file = no list) are removed from the recipe before the engine starts and the removal is logged
and stamped (live.served_names_removed); a recipe that cannot run without one is refused, an unreadable policy refuses everything,
and an engine that still lists a denied name once it is up is torn down (production restored). Every caller goes through here:
the switcheroo swaps and bench holds and the old chains alike.
Results go to RESULTS/LABEL/ (default ~/bench-results). Paths: flags, else BENCH_RECIPES_DIR, BENCH_VLLM_SERVICE_DIR and
BENCH_RESULTS_DIR, else discovery (bench_recipe.py). --dry-run prints the plan and writes the files it would use, touching nothing."""
import argparse, glob, json, os, shlex, subprocess, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402
try:   # the machine the result was measured on (card 49); an older host install without hardware.py still runs
    import hardware as hw  # noqa: E402
except ImportError:
    hw = None

ap = argparse.ArgumentParser()
ap.add_argument("recipe_id"); ap.add_argument("--label", required=True)
ap.add_argument("--recipes-dir", default=br.recipes_dir())
ap.add_argument("--recipe-file", default=None, help="read the recipe from this file (JSON or YAML, any path) instead of RECIPES_DIR/RECIPE_ID.yml: "
                "the export of the recipe store (recipes.py show or export). RECIPE_ID must match the file's id.")
ap.add_argument("--recipe-version", type=int, default=None, help="store version of --recipe-file, stamped into the manifest")
ap.add_argument("--service-dir", default=br.vllm_service_dir())
ap.add_argument("--results", default=br.results_dir())
ap.add_argument("--hold", action="store_true")
ap.add_argument("--max-hold-minutes", type=int, default=180, help="how long --hold waits for /tmp/next-release before restoring by itself; "
                "0 = until stopped (the caller's revert timer is the limit, card BGL-48)")
ap.add_argument("--no-bench", action="store_true"); ap.add_argument("--dry-run", action="store_true")
ap.add_argument("--rows", default="1k,16k,80k,120k,c8-1k,c8-16k,agents4-64k")
ap.add_argument("--startup-timeout", type=int, default=1800)
ap.add_argument("--ollama-url", default=br.engine_url("ollama"), help="the production Ollama an Ollama recipe runs in")
ap.add_argument("--trial-name", default="bench-trial", help="the name an Ollama trial is created under")
ap.add_argument("--policy", default=None, help="the switcheroo site policy whose served_name_denylist applies "
                "(default SWITCHEROO_POLICY, else /etc/switcheroo/policy.json; a missing file means no deny list)")
a = ap.parse_args()

BASE = "http://127.0.0.1:8000"


def sh(cmd, check=False):
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check and p.returncode:
        raise SystemExit("failed: %s\n%s" % (cmd, p.stderr[-800:]))
    return p.stdout.strip()


def key():
    return br.read_key(os.path.join(a.service_dir, "secrets", "api_key"))


def get(path, timeout=8):
    return urllib.request.urlopen(urllib.request.Request(BASE + path, headers={"Authorization": "Bearer " + key()}), timeout=timeout).read().decode()


def busy():
    try:
        return sum(float(l.rsplit(" ", 1)[1]) for l in get("/metrics").splitlines() if l.startswith(("vllm:num_requests_running", "vllm:num_requests_waiting")))
    except (Exception, SystemExit):
        return 0.0   # no engine answering (or no key file yet): nothing to protect; the launch itself needs the key and says so


def healthy():
    try:
        return urllib.request.urlopen(BASE + "/health", timeout=5).status == 200
    except Exception:
        return False


path = a.recipe_file or os.path.join(a.recipes_dir, a.recipe_id + ".yml")
recipe = br.load(path)
errs = br.validate(recipe)
if errs:
    sys.exit("recipe invalid: " + "; ".join(errs))
if recipe["id"] != a.recipe_id:
    sys.exit("recipe id %r in %s does not match RECIPE_ID %r" % (recipe["id"], path, a.recipe_id))
# the served-name deny list (card 46): before anything is touched, also in a dry run
try:
    DENIED = br.policy_denylist(a.policy)
except ValueError as exc:
    sys.exit("refused: %s" % exc)
recipe, REMOVED, errs = br.strip_denied(recipe, DENIED)
if errs:
    sys.exit("refused by the served-name deny list: " + "; ".join(errs))
if REMOVED:
    print("served-name deny list: %s will not be served by %s (production-only names; the gateway falls back while this runs)"
          % (", ".join(REMOVED), recipe["id"]), flush=True)
if recipe["engine"]["kind"] == "ollama" and a.trial_name in DENIED:
    sys.exit("refused: the Ollama trial name %s is on the served-name deny list" % a.trial_name)
# where the recipe came from, for the manifest: a store export carries its store version; a file of the deployed copy keeps the git lookup
source = {"store": "bench.sqlite", "version": a.recipe_version, "file": os.path.abspath(path), "source": "recipe store export"} if a.recipe_file else None
out = os.path.join(a.results, a.label)


def hold():
    limit = a.max_hold_minutes * 60
    print("holding for /tmp/next-release (%s)" % ("max %d min" % a.max_hold_minutes if limit > 0 else "until stopped"), flush=True)
    t0 = time.time()
    while limit <= 0 or time.time() - t0 < limit:
        if os.path.exists("/tmp/next-release"):
            break
        time.sleep(10)
    if os.path.exists("/tmp/next-release"):
        os.remove("/tmp/next-release")


TRIAL_KEEP_ALIVE = "180m"   # a trial stays loaded through its hold; the requests after the load set none, so this one stays in effect


def ollama_trial():
    """A model trial inside the running production Ollama (card 30). Returns the exit code."""
    url, trial, model = a.ollama_url.rstrip("/"), a.trial_name, recipe["model"]["name"]
    params = recipe["serve"].get("parameters") or {}

    def call(path, body=None, method="POST", timeout=900):
        req = urllib.request.Request(url + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"}, method=method)
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode() or "{}")

    create = {"model": trial, "from": model, "stream": False}
    if params:
        create["parameters"] = params
    if trial == model:
        sys.exit("the trial name must differ from the model")
    if a.dry_run:
        print("recipe %s (%s), Ollama model trial in %s: create %s from %s with %s" % (recipe["id"], recipe["provenance"]["state"], url, trial, model, json.dumps(params)))
        return 0
    have = {m.get("name") for m in call("/api/tags", method="GET").get("models", [])}
    if model not in have:
        sys.exit("model %s is not in the Ollama at %s (a trial never pulls)" % (model, url))
    os.makedirs(out, exist_ok=True)
    state = {"started": False}
    # A host that caps loaded models (OLLAMA_MAX_LOADED_MODELS) unloads production models to make room for the trial, and Ollama
    # does not load them back by itself (card 32, seen live: both pinned models gone after the first trial). Remember what was
    # loaded and reload it on restore, pinned again when it was pinned (keep_alive -1 shows as an expiry centuries ahead).
    loaded = br.ollama_loaded(call)

    def restore():
        print("removing the trial %s %s" % (trial, time.strftime("%T")), flush=True)
        for path, body, method in (("/api/generate", {"model": trial, "keep_alive": 0}, "POST"), ("/api/delete", {"model": trial}, "DELETE")):
            try:
                call(path, body, method, timeout=60)
            except Exception as exc:   # already gone, or Ollama restarting: nothing left to undo
                print("restore %s: %s" % (path, type(exc).__name__), flush=True)
        for name, keep in loaded:
            print("reloading %s (keep_alive %s): %s" % (name, keep, br.ollama_reload(call, name, keep)), flush=True)
        if loaded:   # these reloads are ours: the next trial must not take them for production traffic (card 14)
            br.ollama_remember(url, *(name for name, _ in loaded))

    br.install_restore_handlers(restore, started=lambda: state["started"])
    print("=== %s %s (%s)" % (a.label, recipe["id"], time.strftime("%T")), flush=True)
    state["started"] = True
    call("/api/create", create)
    t0 = time.time()
    call("/api/generate", {"model": trial, "prompt": "ok", "stream": False, "options": {"num_predict": 1}, "keep_alive": TRIAL_KEEP_ALIVE},
         timeout=a.startup_timeout)
    print("loaded after %ds" % (time.time() - t0), flush=True)
    details = call("/api/show", {"model": trial}).get("details", {})
    live = {"engine": "ollama", "engine_idle": True, "ollama_version": call("/api/version", method="GET").get("version"),
            "served_names": [model], "trial_name": trial, "parameters": params,
            "keep_alive": {"value": TRIAL_KEEP_ALIVE, "source": "request"},
            "details": {k: details.get(k) for k in ("family", "parameter_size", "quantization_level", "format")},
            "served_names_removed": REMOVED}
    if hw:
        live["hardware"] = hw.probe("ollama", live["ollama_version"])
    bench = {}
    if not a.no_bench:
        vb = os.path.join(out, "vbench2-%s.json" % a.label)
        here = os.path.dirname(os.path.abspath(__file__))
        cmd = [sys.executable, os.path.join(here, "vbench2.py"), a.label, vb, "--model", trial, "--rows", a.rows,
               "--engine-kind", "ollama", "--base", url]
        if params.get("num_ctx"):
            cmd += ["--max-ctx", str(int(params["num_ctx"]))]
        r = subprocess.run(cmd, capture_output=True, text=True)
        open(os.path.join(out, "vbench2-%s.log" % a.label), "w").write(r.stdout + r.stderr)
        print(r.stdout[-1500:], flush=True)
        if r.returncode:   # for example refused because another model was in use: say so, the trial itself goes on
            print("no speed rows: " + r.stderr.strip()[-500:], flush=True)
        if os.path.exists(vb):
            d = json.load(open(vb))
            bench = {"suite": "vbench2", "rows": a.rows, "requests_sent": d.get("requests_sent"),
                     "requests_served_by_engine": d.get("requests_served_by_engine"), "contaminated": d.get("contaminated")}
    m = br.stamp(path, out, live=live, bench=bench, source=source)
    print(json.dumps({"label": a.label, "recipe": m["recipe_id"], "clean": m["clean"], "drift": m["drift"], "out": out}), flush=True)
    if a.hold:
        hold()
    return 0


if recipe["engine"]["kind"] == "ollama":
    sys.exit(ollama_trial())

primary = recipe["serve"]["served_names"][0]
launch = recipe["engine"]["launch"]
compose_dir = a.service_dir
serve_sh = os.path.join(compose_dir, "serve.sh")

if a.dry_run:
    os.makedirs(out, exist_ok=True)
    print("recipe %s (%s), launch=%s, primary name %s" % (recipe["id"], recipe["provenance"]["state"], launch, primary))
    print("served names: %s%s" % (" ".join(recipe["serve"]["served_names"]),
                                  " (removed by the deny list: %s)" % " ".join(REMOVED) if REMOVED else ""))
    if launch == "compose-serve":
        text = br.render_serve_sh(recipe, open(serve_sh).read() if os.path.exists(serve_sh) else '#!/usr/bin/env bash\nset -euo pipefail\nexec vllm serve "x"\n')
        open(os.path.join(out, "serve.sh.rendered"), "w").write(text); print(text)
        if os.path.exists(serve_sh):   # how far the recipe is from what runs now: a recipe of the running model should show no real difference
            import difflib
            norm = lambda t: sorted(" ".join(l.rstrip(" \\").split()) for l in t.splitlines() if l.strip())
            diff = list(difflib.unified_diff(norm(open(serve_sh).read()), norm(text), "current serve.sh", "from recipe", lineterm="", n=0))
            print("difference from the current serve.sh (order ignored):\n" + ("\n".join(diff) if diff else "none"))
    else:
        print(br.docker_run(recipe))
    print("engine busy now: %s" % busy())
    sys.exit(0)

if busy() != 0:
    print("engine busy, not starting"); sys.exit(2)
os.makedirs(out, exist_ok=True)
orig = open(serve_sh).read() if launch == "compose-serve" else None
started = False


def restore():
    print("restoring production %s" % time.strftime("%T"), flush=True)
    if launch == "docker-run":
        sh("docker rm -f %s" % shlex.quote(recipe["serve"].get("container_name", recipe["id"])))
        sh("cd %s && docker compose up -d" % shlex.quote(compose_dir))
    else:
        open(serve_sh, "w").write(orig)
        sh("cd %s && docker compose up -d --force-recreate" % shlex.quote(compose_dir))


br.install_restore_handlers(restore, started=lambda: started)   # exit, error, SIGTERM, SIGHUP, SIGINT: restore once
print("=== %s %s (%s)" % (a.label, recipe["id"], time.strftime("%T")), flush=True)
idle_before = busy() == 0
cname = recipe["serve"].get("container_name", "vllm")
started = True
if launch == "compose-serve":
    open(serve_sh, "w").write(br.render_serve_sh(recipe, orig))
    sh("cd %s && docker compose up -d --force-recreate" % shlex.quote(compose_dir), check=True)
else:
    sh("cd %s && docker compose stop" % shlex.quote(compose_dir)); time.sleep(15)
    os.environ["VLLM_API_KEY"] = key()   # docker run -e VLLM_API_KEY copies it from this environment, so it is on no command line
    sh(br.docker_run(recipe), check=True)
t0 = time.time()
while time.time() - t0 < a.startup_timeout:
    time.sleep(10)
    if healthy():
        time.sleep(20); break
    if sh("docker inspect -f '{{.State.Running}}' %s" % shlex.quote(cname)) != "true" and time.time() - t0 > 60:
        break
if not healthy():
    print(sh("docker logs --tail 40 %s 2>&1 | grep -v -i key" % shlex.quote(cname)))
    sys.exit("FAILED to come up")
print("up after %ds" % (time.time() - t0), flush=True)
LIVE_NAMES = [m["id"] for m in json.loads(get("/v1/models"))["data"]]
if br.denied_live(LIVE_NAMES, DENIED):   # the last line of defence: whatever the launch did, a denied name never stays served
    sys.exit("FAILED: the engine serves the denied name(s) %s; restoring production" % ", ".join(br.denied_live(LIVE_NAMES, DENIED)))

live = {"engine_idle": idle_before, "container": cname, "image_id": sh("docker inspect %s --format '{{.Image}}'" % shlex.quote(cname)),
        "image_digest": (sh("docker image inspect %s --format '{{index .RepoDigests 0}}'" % shlex.quote(recipe["engine"]["image"])) or "").split("@")[-1] or None,
        "vllm_version": sh("docker exec %s python3 -c 'import vllm;print(vllm.__version__)'" % shlex.quote(cname)),
        "served_names": LIVE_NAMES, "served_names_removed": REMOVED,
        "gpu": sh("nvidia-smi --query-gpu=name,driver_version --format=csv,noheader"), "kernel": sh("uname -r"),
        "mem_total_gb": sh("free -g | awk '/Mem:/{print $2}'"), "container_args": sh("docker inspect %s --format '{{json .Args}}'" % shlex.quote(cname))}
if hw:
    live["hardware"] = hw.probe("vllm", live["vllm_version"])
bench = {}
if not a.no_bench:
    vb = os.path.join(out, "vbench2-%s.json" % a.label)
    here = os.path.dirname(os.path.abspath(__file__))
    r = subprocess.run([sys.executable, os.path.join(here, "vbench2.py"), a.label, vb, "--model", primary, "--rows", a.rows], capture_output=True, text=True)
    open(os.path.join(out, "vbench2-%s.log" % a.label), "w").write(r.stdout + r.stderr)
    print(r.stdout[-1500:], flush=True)
    if os.path.exists(vb):
        d = json.load(open(vb))
        bench = {"suite": "vbench2", "rows": a.rows, "requests_sent": d.get("requests_sent"), "requests_served_by_engine": d.get("requests_served_by_engine"),
                 "contaminated": d.get("contaminated"), "thinking_requested": d.get("thinking_requested")}
        live["engine_idle"] = live["engine_idle"] and d.get("engine_busy_after", 0) == 0
        if d.get("contaminated"):
            live["engine_idle"] = False
m = br.stamp(path, out, live=live, bench=bench, source=source)
print(json.dumps({"label": a.label, "recipe": m["recipe_id"], "clean": m["clean"], "drift": m["drift"], "out": out}), flush=True)
if a.hold:
    hold()

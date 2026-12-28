#!/usr/bin/env python3
"""Engine-host side of a scheduled bench night (barrelgirl card 35, Homelab card 1393).

usage: bench_remote.py hold --recipe ID --label LABEL --real MODEL [--state-dir DIR] [--swap-tool PATH] [--engine URL] ...
       bench_remote.py step NAME --label LABEL [--real MODEL] [--served NAME] [--state-dir DIR] ...   (NAME: ladder2, ladder1, stamp, export)

The bench executor (bench_night.py, on the bench host) drives the engine host through the switcheroo API with its own bench
token. The API only spools a request; switcheroo_exec.py (root) checks it with check_request below and starts one of these as a
transient unit. Nothing here listens on the network:

  hold   unit switcheroo-bench-hold: waits for an idle engine (3 quiet samples 5 s apart, at most --idle-max seconds), then runs
         recipe_swap.py RECIPE --label LABEL --hold (the swap, the speed rows, the manifest, then a hold until stopped or its own
         limit, --max-hold-minutes, which switcheroo_exec sets to the hold's minutes so the slot end comes first, card BGL-48). It marks the hold ready once the engine is healthy, serves REAL and the manifest is written. Stopping the unit
         (release, the revert timer at the slot end, or the hold limit) makes recipe_swap restore production.
  step   unit switcheroo-bench-NAME: ladder2 (ladder v2, 5 reps, through the served alias), ladder1 (ladder v1 to 130k, 5 reps,
         direct to the real model), stamp (stack.json for the label while the engine is live), export (the label's result folders
         as one tar.gz the bench executor fetches through the API).

Progress goes to STATE/bench/NAME.json (state, label, times, exit code), the output to STATE/bench/NAME.log; both carry the group of
the folder so the unprivileged API reads them. Every log line with key, token, secret or password is dropped on the way out."""
import argparse, json, os, re, signal, subprocess, sys, tarfile, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402

HOLD_UNIT = "switcheroo-bench-hold"
STEPS = ("ladder2", "ladder1", "stamp", "export")
STEP_UNIT = "switcheroo-bench-%s"
RECIPE = re.compile(r"[a-z0-9][a-z0-9._-]{0,80}\Z")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}\Z")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:-]{0,160}\Z")
SLOT = re.compile(r"[sw][0-9a-f]{8}\Z")
SCRUB = re.compile(r"key|token|secret|password|authorization", re.I)
REQUEST_KEYS = {"bench-hold": {"action", "recipe", "label", "real", "slot", "minutes"},
                "bench-release": {"action", "label"},
                "bench-step": {"action", "step", "label", "real", "served"},
                "bench-finish": {"action"}}
MAX_HOLD_MINUTES = 16 * 60


def check_request(req):
    """Problems of one bench request (the JSON the API takes and the spool carries); [] when it may run."""
    if not isinstance(req, dict) or req.get("action") not in REQUEST_KEYS:
        return ["action must be one of %s" % ", ".join(sorted(REQUEST_KEYS))]
    extra = set(req) - REQUEST_KEYS[req["action"]]
    if extra:
        return ["unknown keys: %s" % ", ".join(sorted(extra))]
    errs, a = [], req["action"]
    if a != "bench-finish" and not (isinstance(req.get("label"), str) and LABEL.match(req["label"])):
        errs.append("label is letters, digits . _ - (at most 101)")
    if a == "bench-hold":
        if not (isinstance(req.get("recipe"), str) and RECIPE.match(req["recipe"])):
            errs.append("recipe is a recipe id of the store (lower case letters, digits . _ -)")
        if not (isinstance(req.get("real"), str) and MODEL.match(req["real"])):
            errs.append("real is the model name the held engine serves")
        if not (isinstance(req.get("slot"), str) and SLOT.match(req["slot"])):
            errs.append("slot is the booked slot the hold runs in (a bench hold always names its slot)")
        m = req.get("minutes")
        if not isinstance(m, int) or isinstance(m, bool) or not 5 <= m <= MAX_HOLD_MINUTES:
            errs.append("minutes is a whole number from 5 to %d (the time to the slot end)" % MAX_HOLD_MINUTES)
    if a == "bench-step":
        if req.get("step") not in STEPS:
            errs.append("step is one of %s" % ", ".join(STEPS))
        if req.get("step") in ("ladder2", "ladder1") and not (isinstance(req.get("real"), str) and MODEL.match(req["real"])):
            errs.append("a ladder needs real (the model the held engine serves)")
        if req.get("step") == "ladder2" and not (isinstance(req.get("served"), str) and MODEL.match(req["served"])):
            errs.append("ladder2 needs served (the name the gateway alias serves)")
        for k in ("real", "served"):
            if k in req and not (isinstance(req[k], str) and MODEL.match(req[k])):
                errs.append("%s is a model name" % k)
    return errs


# ---------------------------------------------------------------- status files
def bench_dir(state_dir):
    return os.path.join(state_dir, "bench")


def _share_group(path):
    try:
        os.chown(path, -1, os.stat(os.path.dirname(path)).st_gid)
    except OSError:
        pass


def write_status(state_dir, name, data):
    d = bench_dir(state_dir)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name + ".json")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(dict(data, at=time.strftime("%Y-%m-%dT%H:%M:%S%z")), f, indent=1, sort_keys=True)
    os.chmod(tmp, 0o640)
    _share_group(tmp)
    os.replace(tmp, path)


def read_status(state_dir, name):
    try:
        fd = os.open(os.path.join(bench_dir(state_dir), name + ".json"), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def log_tail(state_dir, name, lines=40):
    """The last LINES lines of STATE/bench/NAME.log, lines that look like they carry a secret dropped."""
    try:
        fd = os.open(os.path.join(bench_dir(state_dir), name + ".log"), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, errors="replace") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 64 * 1024))
            got = f.read().splitlines()
    except OSError:
        return []
    return [l[:300] for l in got if not SCRUB.search(l)][-lines:]


def open_log(state_dir, name):
    d = bench_dir(state_dir)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name + ".log")
    f = open(path, "w")
    os.chmod(path, 0o640)
    _share_group(path)
    return f


# ---------------------------------------------------------------- engine probes (root side: the key file is readable)
def engine_busy(engine, key):
    try:
        req = urllib.request.Request(engine.rstrip("/") + "/metrics", headers={"Authorization": "Bearer " + key} if key else {})
        text = urllib.request.urlopen(req, timeout=5).read().decode()
    except Exception:
        return None
    return sum(float(l.rsplit(" ", 1)[1]) for l in text.splitlines()
               if l.startswith(("vllm:num_requests_running{", "vllm:num_requests_waiting{")))


def engine_healthy(engine):
    try:
        return urllib.request.urlopen(engine.rstrip("/") + "/health", timeout=5).status == 200
    except Exception:
        return False


def engine_serves(engine, key, model):
    """Does the engine list MODEL as a served name or as the root of a served name (bench recipes serve the gateway alias)?"""
    try:
        req = urllib.request.Request(engine.rstrip("/") + "/v1/models", headers={"Authorization": "Bearer " + key})
        data = json.loads(urllib.request.urlopen(req, timeout=8).read().decode()).get("data") or []
    except Exception:
        return False
    return any(model in (m.get("id"), m.get("root")) for m in data if isinstance(m, dict))


# ---------------------------------------------------------------- hold
def run_hold(a, probes=None, popen=subprocess.Popen, sleep=time.sleep, now=time.time):
    """The body of unit switcheroo-bench-hold. Returns the exit code (0 for a normal end: released, timed out or restored)."""
    key = br.read_key(a.key_file) if a.key_file else br.read_key()
    p = probes or {"busy": lambda: engine_busy(a.engine, key), "healthy": lambda: engine_healthy(a.engine),
                   "serves": lambda m: engine_serves(a.engine, key, m)}
    st = {"label": a.label, "recipe": a.recipe, "real": a.real, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "state": "idle-wait"}
    write_status(a.state_dir, "hold", st)
    with open_log(a.state_dir, "hold") as log:
        return _hold(a, p, st, log, popen, sleep, now)


def _hold(a, p, st, log, popen, sleep, now):
    stop = {"asked": False, "child": None}

    def on_term(signum, frame):
        stop["asked"] = True
        if stop["child"] is not None and stop["child"].poll() is None:
            stop["child"].send_signal(signal.SIGTERM)   # recipe_swap restores production on SIGTERM

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGHUP, on_term)
    quiet, t0 = 0, now()
    while now() - t0 < a.idle_max and not stop["asked"]:
        b = p["busy"]()
        quiet = quiet + 1 if b == 0 else 0
        if quiet >= 3:
            break
        sleep(5)
    log.write("%s engine quiet streak %d\n" % (time.strftime("%T"), quiet)); log.flush()
    if stop["asked"]:
        write_status(a.state_dir, "hold", dict(st, state="released", ended=time.strftime("%Y-%m-%dT%H:%M:%S%z"), note="released before the swap"))
        return 0
    if quiet < 3:
        write_status(a.state_dir, "hold", dict(st, state="failed", ended=time.strftime("%Y-%m-%dT%H:%M:%S%z"), note="engine never idle"))
        return 3
    st["state"] = "swapping"
    write_status(a.state_dir, "hold", st)
    cmd = [sys.executable, a.swap_tool, a.recipe, "--label", a.label, "--hold", "--startup-timeout", str(a.startup_timeout),
           "--max-hold-minutes", str(getattr(a, "max_hold_minutes", 180))]
    if a.results:
        cmd += ["--results", a.results]
    env = {k: v for k, v in os.environ.items() if k != "BENCH_SLOT"}
    if getattr(a, "slot", ""):
        env["BENCH_SLOT"] = a.slot   # into the run manifest (card 35); as env, so a recipe_swap from before it still starts
    stop["child"] = child = popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env)
    manifest = os.path.join(a.results or br.results_dir(), a.label, "manifest.json")
    ready = False
    while child.poll() is None:
        if not ready and p["healthy"]() and p["serves"](a.real) and os.path.exists(manifest):
            ready = True
            st.update(state="ready", ready=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
            write_status(a.state_dir, "hold", st)
        sleep(10)
    rc = child.returncode
    normal = rc in (0, 143, -signal.SIGTERM)
    st.update(state="released" if (stop["asked"] or (normal and ready)) else "failed", ended=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
              rc=rc, note="" if normal else "recipe_swap exit %s" % rc)
    if normal and ready and not stop["asked"]:
        st["note"] = "the hold ended on its own (recipe_swap hold limit); production is back"
    if not ready and not stop["asked"]:
        st["state"] = "failed"
        st["note"] = st["note"] or "the engine never served %s" % a.real
    write_status(a.state_dir, "hold", st)
    return 0 if normal else (rc if isinstance(rc, int) and rc > 0 else 1)


# ---------------------------------------------------------------- steps
def step_plan(a):
    """(command or None, result file to expect) for step A.step."""
    tools, R, L = a.tools, a.results or br.results_dir(), a.label
    if a.step == "ladder2":
        out = os.path.join(R, L + "-ladder2")
        return ([os.path.join(tools, "waitrun.sh"), "25", os.path.join(tools, "ladder2.py"), L, os.path.join(out, "ladder-%s.json" % L),
                 "--model", a.served, "--real-model", a.real, "--reps", "5"], os.path.join(out, "ladder-%s.json" % L), out)
    if a.step == "ladder1":
        out = os.path.join(R, L + "-ladder")
        return ([os.path.join(tools, "waitrun.sh"), "25", os.path.join(tools, "ladder.py"), L, os.path.join(out, "ladder-%s.json" % L),
                 "--model", a.real, "--reps", "5"], os.path.join(out, "ladder-%s.json" % L), out)
    return None, None, None


def run_stamp(a, log, run=subprocess.run):
    """n-stamp: stack.json from the ladder v2 folder (or a side folder) copied into the speed folder of LABEL."""
    R, L = a.results or br.results_dir(), a.label
    stamp = os.path.join(a.tools, "stamp.py")
    lad, side, speed = os.path.join(R, L + "-ladder2"), os.path.join(R, L + "-stamp"), os.path.join(R, L)
    src = None
    if os.path.isdir(lad):
        run([sys.executable, stamp, L, lad], stdout=log, stderr=subprocess.STDOUT)
        if os.path.exists(os.path.join(lad, "stack.json")):
            src = os.path.join(lad, "stack.json")
    if src is None:
        os.makedirs(side, exist_ok=True)
        run([sys.executable, stamp, L, side], stdout=log, stderr=subprocess.STDOUT)
        if os.path.exists(os.path.join(side, "stack.json")):
            src = os.path.join(side, "stack.json")
    if src is None:
        return 1, None
    os.makedirs(speed, exist_ok=True)
    with open(src, "rb") as f, open(os.path.join(speed, "stack.json"), "wb") as g:
        g.write(f.read())
    return 0, os.path.join(speed, "stack.json")


def run_export(a):
    """The label's result folders (speed, ladder v2, ladder v1) as STATE/bench/export/LABEL.tgz plus LABEL.json: per folder the
    time of its main result file (the bench executor names the copies by it)."""
    R, L = a.results or br.results_dir(), a.label
    out = os.path.join(bench_dir(a.state_dir), "export")
    os.makedirs(out, exist_ok=True)
    folders = {}
    tgz = os.path.join(out, L + ".tgz")
    tmp = tgz + ".tmp"
    with tarfile.open(tmp, "w:gz") as t:
        for name, main in ((L, "manifest.json"), (L + "-ladder2", "ladder-%s.json" % L), (L + "-ladder", "ladder-%s.json" % L)):
            d = os.path.join(R, name)
            if not os.path.isdir(d) or os.path.islink(d):
                continue
            mf = os.path.join(d, main)
            folders[name] = {"mtime": int(os.path.getmtime(mf)) if os.path.exists(mf) else None}
            t.add(d, arcname=name, filter=lambda ti: None if (ti.issym() or ti.islnk()) else ti)
    os.chmod(tmp, 0o640)
    _share_group(tmp)
    os.replace(tmp, tgz)
    meta = os.path.join(out, L + ".json")
    with open(meta + ".tmp", "w") as f:
        json.dump({"label": L, "folders": folders, "size": os.path.getsize(tgz)}, f)
    os.chmod(meta + ".tmp", 0o640)
    _share_group(meta + ".tmp")
    os.replace(meta + ".tmp", meta)
    return 0 if folders else 1, tgz


def run_step(a, run=subprocess.run):
    st = {"label": a.label, "step": a.step, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "state": "running"}
    write_status(a.state_dir, a.step, st)
    with open_log(a.state_dir, a.step) as log:
        if a.step in ("ladder2", "ladder1"):
            cmd, result, out = step_plan(a)
            os.makedirs(out, exist_ok=True)
            env = dict(os.environ, BENCH_VLLM_KEY_FILE=a.key_file or br.vllm_key_file(), ENGINE_URL=a.engine)
            rc = run(cmd, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
            ok = os.path.exists(result) and os.path.getsize(result) > 0
        elif a.step == "stamp":
            rc, result = run_stamp(a, log, run)
            ok = rc == 0
        else:
            rc, result = run_export(a)
            ok = rc == 0
    write_status(a.state_dir, a.step, dict(st, state="done" if ok else "failed", rc=rc, ended=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                           note="" if ok else "no result (exit %s)" % rc))
    return 0 if ok else 1


def parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("hold", "step"):
        p = sub.add_parser(name)
        if name == "step":
            p.add_argument("step", choices=STEPS)
        p.add_argument("--label", required=True)
        p.add_argument("--real", default="")
        p.add_argument("--state-dir", default=os.environ.get("SWITCHEROO_STATE_DIR", "/var/lib/switcheroo"))
        p.add_argument("--engine", default=os.environ.get("SWITCHEROO_ENGINE", "http://127.0.0.1:8000"))
        p.add_argument("--key-file", default="", help="the engine api key file (default: discovered, bench_recipe.py)")
        p.add_argument("--results", default="", help="the bench results folder (default: bench_recipe.results_dir())")
        p.add_argument("--tools", default="/usr/local/sbin", help="where recipe_swap.py, ladder2.py, ladder.py, stamp.py, waitrun.sh are")
        if name == "hold":
            p.add_argument("--recipe", required=True)
            p.add_argument("--swap-tool", default="/usr/local/sbin/recipe_swap.py")
            p.add_argument("--slot", default="", help="the booked slot the hold runs in, recorded in the run manifest (card 35)")
            p.add_argument("--startup-timeout", type=int, default=2400)
            p.add_argument("--idle-max", type=int, default=3600, help="seconds to wait for an idle engine before giving up")
            p.add_argument("--max-hold-minutes", type=int, default=180, help="passed to recipe_swap: the hold's own limit; switcheroo_exec "
                           "sets the hold's minutes, so the revert timer at the slot end stops it first (card BGL-48)")
        else:
            p.add_argument("--served", default="")
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    if os.geteuid() != 0:
        sys.exit("bench_remote.py runs as root, started by switcheroo_exec.py")
    req = {"action": "bench-hold", "recipe": a.recipe, "label": a.label, "real": a.real, "slot": a.slot or "w00000000", "minutes": 60} \
        if a.cmd == "hold" else {"action": "bench-step", "step": a.step, "label": a.label, **({"real": a.real} if a.real else {}),
                                 **({"served": a.served} if getattr(a, "served", "") else {})}
    errs = check_request(req)
    if errs:
        sys.exit("refused: " + "; ".join(errs))
    return run_hold(a) if a.cmd == "hold" else run_step(a)


if __name__ == "__main__":
    sys.exit(main())

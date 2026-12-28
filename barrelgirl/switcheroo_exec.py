#!/usr/bin/env python3
"""Root side of the switcheroo (card 15): takes the requests switcheroo.py spooled and starts or stops a swap.

usage: switcheroo_exec.py [--state-dir DIR] [--policy FILE] [--swap-tool PATH] [--engine URL]

Runs as root from a systemd path unit whenever the spool directory changes (deployment: switcheroo-exec.path/.service), handles
every request file once and exits. switcheroo.py, the network side, has no docker access and no root; this side trusts nothing it wrote:

  swap    the request is checked again against the site policy (swap_policy.py, policy file owned by root), then refused when another
          swap or bench hold runs (a recipe_swap process or an active model-switch unit) or, unless force, when the engine has running or
          waiting requests. Otherwise the recipe is written to STATE/recipes/RID.json and recipe_swap.py starts as the transient unit
          switcheroo-RID with --hold (and --no-bench unless bench), output to STATE/logs/RID.log; a transient timer
          switcheroo-RID-revert stops that unit after the minutes, and stopping it restores production (recipe_swap's restore handlers).
          Served names on the policy's served_name_denylist (card 46) are removed from the recipe before it is written, and the
          removal is logged (stdout, the result and state.json); a recipe that cannot run without a denied name is refused.
  revert  stops the active model-switch unit (only units this switcheroo started; a bench chain hold is never touched).
Bench requests (card 35, Homelab 1393), spooled by the bench token, checked with bench_remote.check_request:
  bench-hold     refused unless it names a booked slot of the calendar and ends by its end, and no other swap, trial or bench hold
                 runs; then bench_remote.py hold runs as the unit switcheroo-bench-hold (it waits for an idle engine itself) with a
                 revert timer at the slot end, so production comes back even when the bench executor is gone. The recipe must be
                 in the recipe store of this host and pass the served-name deny list (card 46), checked here before the hold
                 starts; recipe_swap.py removes the denied names itself when it launches
  bench-release  stops the hold and any bench step (no-block: the restore runs in the unit)
  bench-step     ladder2, ladder1 or stamp while the hold runs, export any time: bench_remote.py step as switcheroo-bench-STEP
  bench-finish   the night is over: stops leftover bench units and removes the reboot hold file
The outcome of each request is STATE/results/RID.json; STATE/state.json is the active switch, read by the status endpoint."""
import argparse, glob, json, os, re, subprocess, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_calendar as bc  # noqa: E402
import bench_recipe as br  # noqa: E402
import bench_remote as bx  # noqa: E402
import swap_policy as sp  # noqa: E402

RID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}\Z")
MAX_BYTES = 256 * 1024
UNIT = "switcheroo-"
TRIAL = re.compile(r"switcheroo-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}\.service\Z")


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def share_group(path):
    """Give a file the group of its folder. The executor runs as root and the unprivileged daemon reads its files through
    that group; without this they stay root:root 0640 and the daemon answers 404 for a request that has a result."""
    try:
        os.chown(path, -1, os.stat(os.path.dirname(path)).st_gid)
    except OSError:
        pass


def write_json(path, data, mode=0o640):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.chmod(tmp, mode)
    share_group(tmp)
    os.replace(tmp, path)


def engine_load(engine):
    """Running plus waiting requests from the engine metrics (no key needed), None when no engine answers."""
    try:
        text = urllib.request.urlopen(engine.rstrip("/") + "/metrics", timeout=5).read().decode()
    except Exception:
        return None
    return sum(float(l.rsplit(" ", 1)[1]) for l in text.splitlines()
               if l.startswith(("vllm:num_requests_running{", "vllm:num_requests_waiting{")))


def active_switch_units(runner=run):
    rc, out = runner(["systemctl", "list-units", "--type=service", "--state=active,activating", "--plain", "--no-legend", UNIT + "*"])
    # only trial units (switcheroo-RID.service): the service itself (switcheroo, switcheroo-exec) and the revert timers do not count
    return [l.split()[0] for l in out.splitlines() if l.strip() and TRIAL.match(l.split()[0])]


def other_swap_running(runner=run):
    rc, out = runner(["pgrep", "-f", "recipe_swap.py"])
    # pgrep -f matches whole command lines, and this executor is started with --swap-tool .../recipe_swap.py: it finds itself
    # (the pgrep process excludes only itself). Every request was refused as "another swap running" until it left itself out.
    return rc == 0 and any(p.isdigit() and int(p) != os.getpid() for p in out.split())


def journal(text):
    """One line to the executor's journal (stdout of the oneshot unit)."""
    print(text, flush=True)


def hold_recipe_check(recipe_id, policy, recipes_dir=None):
    """(removed names, errors) for the stored recipe a bench hold names (card 46): it must exist in the recipe store recipe_swap.py
    reads, be valid, and pass the served-name deny list. The removal itself happens in recipe_swap.py at launch."""
    path = os.path.join(recipes_dir or br.recipes_dir(), recipe_id + ".yml")
    if not os.path.isfile(path):
        return [], ["recipe %s is not in the recipe store of this host (%s); a production pass names the production recipe id, "
                    "not the word production" % (recipe_id, os.path.dirname(path))]
    try:
        recipe = br.load(path)
    except Exception as exc:
        return [], ["recipe %s cannot be read: %s" % (recipe_id, type(exc).__name__)]
    errs = br.validate(recipe)
    if errs:
        return [], ["recipe %s is invalid: %s" % (recipe_id, "; ".join(errs))]
    _, removed, errs = sp.apply_denylist(recipe, policy)
    return removed, errs


def unit_active(unit, runner=run):
    rc, out = runner(["systemctl", "is-active", unit])
    return out.strip() in ("active", "activating", "deactivating", "reloading")


def bench_hold_running(runner=run):
    return unit_active(bx.HOLD_UNIT + ".service", runner)


REBOOT_HOLD = "/var/lib/autoupdate/reboot-hold"


class Exec:
    def __init__(self, state_dir, policy, swap_tool, engine, runner=run, reboot_hold=REBOOT_HOLD):
        self.state, self.policy, self.swap_tool, self.engine, self.run = state_dir, policy, swap_tool, engine, runner
        self.reboot_hold = reboot_hold
        for d in ("spool", "results", "logs", "recipes", "bench"):
            os.makedirs(os.path.join(state_dir, d), exist_ok=True)

    def result(self, rid, data):
        data = dict(data, rid=rid, at=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        write_json(os.path.join(self.state, "results", rid + ".json"), data)
        return data

    def handle_file(self, path):
        rid = os.path.basename(path)[:-5]
        err = ""
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)   # the spool belongs to the unprivileged side: never follow a link it planted
            with os.fdopen(fd) as f:
                if os.fstat(f.fileno()).st_size > MAX_BYTES:
                    raise ValueError("request too large")
                req = json.load(f)
        except (OSError, ValueError) as exc:
            req = None
            err = str(exc)
        finally:
            try:
                os.remove(path)        # a request is handled once, a bad one never loops
            except OSError:
                pass
        if not RID.match(rid):
            return None
        if req is None:
            return self.result(rid, {"state": "refused", "errors": ["unreadable request: " + err]})
        return self.handle(rid, req)

    def bench(self, rid, req):
        """A bench request from the bench executor (card 35). Refusals carry the reason; nothing here waits for the engine."""
        errs = bx.check_request(req)
        res = lambda d: self.result(rid, dict(d, action=req.get("action") if isinstance(req, dict) else None))
        if errs:
            return res({"state": "refused", "errors": errs})
        a, me = req["action"], os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "bench_remote.py"))
        tools = os.path.dirname(self.swap_tool)
        common = ["--state-dir", self.state, "--engine", self.engine, "--tools", tools]
        if a == "bench-hold":
            cal = bc.open_calendar(self.state, self.policy)
            start = cal.nowdt()
            clash = cal.slot_conflict(start, start + bc.timedelta(minutes=req["minutes"]), req["slot"])
            if clash:
                return res({"state": "refused", "errors": [clash]})
            if bench_hold_running(self.run) or active_switch_units(self.run) or other_swap_running(self.run):
                return res({"state": "refused", "errors": ["another swap, trial or bench hold is running"]})
            removed, errs = hold_recipe_check(req["recipe"], self.policy)
            if errs:
                return res({"state": "refused", "errors": errs})
            if removed:
                journal("%s: bench hold of %s will not serve %s (served_name_denylist)" % (rid, req["recipe"], ", ".join(removed)))
            bx.write_status(self.state, "hold", {"label": req["label"], "recipe": req["recipe"], "real": req["real"], "state": "starting",
                                                 "slot": req["slot"]})
            for st in bx.STEPS:   # a new hold starts with clean step states
                bx.write_status(self.state, st, {"label": req["label"], "step": st, "state": "none"})
            self.run(["systemctl", "reset-failed", bx.HOLD_UNIT + ".service"])
            rc, out = self.run(["systemd-run", "--unit", bx.HOLD_UNIT, "--collect", "--quiet", "-p", "KillMode=mixed",
                                "-p", "TimeoutStopSec=900", "-p", "SuccessExitStatus=143",
                                sys.executable, me, "hold", "--recipe", req["recipe"], "--label", req["label"], "--real", req["real"],
                                "--swap-tool", self.swap_tool,
                                # the hold lasts as long as its revert timer (the slot end), not a fixed 3 h (card BGL-48)
                                "--max-hold-minutes", str(req["minutes"]), "--slot", req["slot"]] + common)
            if rc:
                bx.write_status(self.state, "hold", {"label": req["label"], "state": "failed", "note": "systemd-run failed"})
                return res({"state": "failed", "errors": ["systemd-run: " + out.strip()[-400:]]})
            rc, out = self.run(["systemd-run", "--unit", bx.HOLD_UNIT + "-revert", "--collect", "--quiet",
                                "--on-active=%dmin" % req["minutes"], "systemctl", "stop", bx.HOLD_UNIT + ".service"])
            if rc:   # no stop at the slot end means no hold
                self.run(["systemctl", "stop", "--no-block", bx.HOLD_UNIT + ".service"])
                return res({"state": "failed", "errors": ["revert timer: " + out.strip()[-400:]]})
            return res(dict({"state": "started", "unit": bx.HOLD_UNIT, "label": req["label"]},
                            **({"served_names_removed": removed} if removed else {})))
        if a == "bench-release":
            units = [bx.HOLD_UNIT + "-revert.timer"] + [bx.STEP_UNIT % s + ".service" for s in ("ladder2", "ladder1", "stamp")]
            for u in units:
                self.run(["systemctl", "stop", "--no-block", u])
            running = bench_hold_running(self.run)
            if running:
                self.run(["systemctl", "stop", "--no-block", bx.HOLD_UNIT + ".service"])
            return res({"state": "releasing" if running else "nothing to release", "label": req["label"]})
        if a == "bench-step":
            unit = bx.STEP_UNIT % req["step"]
            if unit_active(unit + ".service", self.run):
                return res({"state": "refused", "errors": ["%s still runs" % unit]})
            if req["step"] != "export" and not bench_hold_running(self.run):
                return res({"state": "refused", "errors": ["no bench hold runs; %s needs the held engine" % req["step"]]})
            args = ["step", req["step"], "--label", req["label"]]
            for k in ("real", "served"):
                if req.get(k):
                    args += ["--" + k, req[k]]
            bx.write_status(self.state, req["step"], {"label": req["label"], "step": req["step"], "state": "starting"})
            self.run(["systemctl", "reset-failed", unit + ".service"])
            rc, out = self.run(["systemd-run", "--unit", unit, "--collect", "--quiet", "-p", "KillMode=mixed", sys.executable, me] + args + common)
            if rc:
                bx.write_status(self.state, req["step"], {"label": req["label"], "step": req["step"], "state": "failed", "note": "systemd-run failed"})
                return res({"state": "failed", "errors": ["systemd-run: " + out.strip()[-400:]]})
            return res({"state": "started", "unit": unit, "label": req["label"]})
        # bench-finish
        for s in ("ladder2", "ladder1", "stamp"):
            self.run(["systemctl", "stop", "--no-block", bx.STEP_UNIT % s + ".service"])
        removed = False
        try:
            os.remove(self.reboot_hold)
            removed = True
        except OSError:
            pass
        return res({"state": "finished", "reboot_hold_removed": removed})

    def handle(self, rid, req):
        if isinstance(req, dict) and str(req.get("action", "")).startswith("bench-"):
            return self.bench(rid, req)
        errs = sp.check_request(req, self.policy)
        if errs:
            return self.result(rid, {"state": "refused", "errors": errs})
        if req["action"] == "revert":
            units = active_switch_units(self.run)
            for u in units:
                self.run(["systemctl", "stop", u])
            st = self.read_state()
            if st and st.get("unit") in [u[:-8] if u.endswith(".service") else u for u in units]:
                st.update(state="reverted", ended=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
                write_json(os.path.join(self.state, "state.json"), st)
            return self.result(rid, {"state": "reverted" if units else "nothing to revert", "units": units})
        # the served-name deny list (card 46): remove reserved names before anything is written or started, and say so
        recipe, removed, errs = sp.apply_denylist(req["recipe"], self.policy)
        if errs:
            return self.result(rid, {"state": "refused", "errors": errs})
        if removed:
            journal("%s: swap of %s will not serve %s (served_name_denylist)" % (rid, recipe["id"], ", ".join(removed)))
        cal = bc.open_calendar(self.state, self.policy)   # the local file or the window scheduler (fails closed)
        start = cal.nowdt()
        clash = cal.slot_conflict(start, start + bc.timedelta(minutes=req["minutes"]), req.get("slot"))
        if clash:   # checked again here: the root side trusts nothing the network side decided
            return self.result(rid, {"state": "refused", "errors": [clash]})
        if active_switch_units(self.run) or other_swap_running(self.run) or bench_hold_running(self.run):
            return self.result(rid, {"state": "refused", "errors": ["another swap or bench hold is running; revert it or wait"]})
        ollama = recipe.get("engine", {}).get("kind") == "ollama"
        # an Ollama model trial runs next to production (card 30): there is no vLLM engine to find busy
        load = None if ollama else engine_load(self.engine)
        if load and not req.get("force"):
            return self.result(rid, {"state": "refused", "errors": ["engine busy (%g running or waiting requests); retry or force" % load]})
        rfile = os.path.join(self.state, "recipes", rid + ".json")
        write_json(rfile, recipe)
        log = os.path.join(self.state, "logs", rid + ".log")
        open(log, "a").close(); os.chmod(log, 0o640); share_group(log)
        unit = UNIT + rid
        label = "switch-%s-%s" % (recipe["id"], rid)
        cmd = ["systemd-run", "--unit", unit, "--collect", "--quiet",
               "-p", "StandardOutput=append:" + log, "-p", "StandardError=append:" + log, "-p", "TimeoutStopSec=600",
               # the revert timer stops the unit with SIGTERM; recipe_swap restores and exits 143, which is the normal end (card 32)
               "-p", "SuccessExitStatus=143",
               sys.executable, self.swap_tool, recipe["id"], "--label", label,
               "--recipe-file", rfile, "--recipe-version", str(req["version"]), "--hold",
               "--max-hold-minutes", str(req["minutes"])]
        if not req.get("bench"):
            cmd.append("--no-bench")
        if ollama:
            p = dict(sp.DEFAULTS, **self.policy)
            cmd += ["--ollama-url", p["ollama_url"], "--trial-name", p["ollama_trial_name"]]
        rc, out = self.run(cmd)
        if rc:
            return self.result(rid, {"state": "failed", "errors": ["systemd-run: " + out.strip()[-400:]]})
        rc, out = self.run(["systemd-run", "--unit", unit + "-revert", "--collect", "--quiet",
                            "--on-active=%dmin" % req["minutes"], "systemctl", "stop", unit + ".service"])
        if rc:   # no auto-revert means no swap: stop it again at once
            self.run(["systemctl", "stop", unit + ".service"])
            return self.result(rid, {"state": "failed", "errors": ["revert timer: " + out.strip()[-400:]]})
        now = time.time()
        st = {"rid": rid, "unit": unit, "label": label, "recipe": recipe["id"], "version": req["version"], "hash": req["hash"],
              "title": recipe.get("title", ""), "model": recipe["model"]["name"], "bench": bool(req.get("bench")),
              "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)), "ends_epoch": int(now + 60 * req["minutes"]),
              "minutes": req["minutes"], "state": "running", "note": req.get("note", ""), "kind": recipe.get("engine", {}).get("kind", "vllm"),
              "slot": req.get("slot", ""), "served_names_removed": removed}
        write_json(os.path.join(self.state, "state.json"), st)
        return self.result(rid, dict({"state": "started", "unit": unit, "label": label},
                                     **({"served_names_removed": removed} if removed else {})))

    def read_state(self):
        try:
            with open(os.path.join(self.state, "state.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def drain(self):
        files = sorted(glob.glob(os.path.join(self.state, "spool", "*.json")), key=lambda f: os.path.getmtime(f))
        return [r for r in (self.handle_file(f) for f in files) if r]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state-dir", default=os.environ.get("SWITCHEROO_STATE_DIR", "/var/lib/switcheroo"))
    ap.add_argument("--policy", default=os.environ.get("SWITCHEROO_POLICY", "/etc/switcheroo/policy.json"))
    ap.add_argument("--swap-tool", default=os.environ.get("SWITCHEROO_SWAP_TOOL", "/usr/local/sbin/recipe_swap.py"))
    ap.add_argument("--engine", default=os.environ.get("SWITCHEROO_ENGINE", "http://127.0.0.1:8000"))
    a = ap.parse_args(argv)
    if os.geteuid() != 0:
        sys.exit("switcheroo_exec.py runs as root (it starts the engine)")
    st = os.stat(a.policy)
    if st.st_uid != 0 or st.st_mode & 0o022:
        sys.exit("policy %s must be owned by root and not group or world writable" % a.policy)
    ex = Exec(a.state_dir, sp.load(a.policy), a.swap_tool, a.engine)
    for r in ex.drain():
        print(json.dumps({k: r[k] for k in ("rid", "state") if k in r}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

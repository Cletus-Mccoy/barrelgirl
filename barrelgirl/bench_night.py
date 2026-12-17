#!/usr/bin/env python3
"""Bench executor: runs the bench job of a booked window scheduler slot (barrelgirl card 35, Homelab card 1393).

usage: bench_night.py --config FILE [--once]

A window scheduler slot of kind bench may carry a job: entries RECIPE|LABEL|REAL_MODEL|FLAGS (the format of the old chain lists)
and optional settings (big_cutoff, last_start, agents). This service runs on the bench host next to the results. It polls the
scheduler; when a slot with a job starts it runs the entries in order and reports progress onto the slot. It holds no SSH and no
vault: the engine host is driven through the switcheroo API with a bench token (bench_remote.py does the root work there), the
bench host steps (agent tasks, A2A agent cells, stack copy, page rebuild) run here as child processes.

Per entry (the port of chain3.sh, the 2026-12-10 to 12-12 lessons included). Every entry is a hold of a stored recipe (card 46): a
pass on the production recipe names the production recipe id and runs as an ordinary hold, so the engine host's served-name deny
list keeps production-only names (and the gateway roles routed to them) off the engine under test; the word production alone is
refused, it used to mean a pass against the live engine without a hold.
  every recipe        start cutoff: flag big not after big_cutoff (default slot end minus 3.5 h), others not after last_start
                      (default slot end minus 2 h); hold start through the switcheroo (it waits for an idle engine itself), wait for
                      ready (75 min); on failure release, wait 10 min, one more try, then skip; ladder v2 (unless noladder or
                      agentsonly), ladder v1 (ladder1); if the hold is gone by then (hold limit, crash) the agent cells and the stamp
                      are skipped (they would measure production) and the results so far are copied; agent tasks (tasks, tasksPn =
                      parallel n), agent cells (unless noagents; serial = one agent at a time); stamp while the engine is live;
                      release and wait for production; copy the speed and ladder folders here; stack copy; rebuild
                      flag utility: the utility tests (standard v4: graphify, compress, memorize, dream) after the agent tasks,
                      while the hold is live; flag medium: only the medium tier of the agent tasks
  recipe ollama       (card 47) no hold: REAL_MODEL is a tag on the configured Ollama (ollama_url); the utility tests (utility), then
                      the agent tasks (tasks, tasksPn, medium), engine-direct, filed under ollama/<tag>; no ladders, stamp, release
                      or agent cells (those go through the gateway to production), so ladder1, big, serial and agentsonly are refused
Controls on the job: stop = no new entry after the running one; abort = stop the running entry now and restore production.
At the slot end the running entry is stopped the same way and production restored; the switcheroo also stops the hold at the
slot end by its own timer, so production comes back even when this service is gone.
Restart (decided for card 1393): a restarted executor never resumes a half-run entry. If its state file names an entry in
progress, or the engine host reports a bench hold, it releases the hold, waits for production, copies what results exist, marks
that entry interrupted and goes on with the remaining entries if the slot still runs (the cutoffs decide what still starts).
Done entries are never run twice: the state file keeps them per slot."""
import argparse, io, json, os, re, signal, subprocess, sys, tarfile, threading, time, urllib.error, urllib.parse, urllib.request
from collections import deque
from datetime import datetime, timedelta

RECIPE = re.compile(r"[a-z0-9][a-z0-9._-]{0,80}\Z")
NO_SWAP = "production"   # the old no-swap keyword (card 46): refused with a pointer to the production recipe id
OLLAMA = "ollama"        # card 47: an entry on the configured Ollama (no hold); REAL_MODEL is the Ollama tag
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}\Z")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:-]{0,160}\Z")
FLAGS = ("tasks", "noladder", "agentsonly", "ladder1", "noagents", "big", "serial", "utility", "medium")
HOLD_ONLY = ("ladder1", "big", "serial", "agentsonly")   # need a hold (or agent cells, which go through the gateway to production)
# flag medium: the medium tier of the agent tasks (agent_tasks.py TASKS), what the utility-lane models run (card 42)
MEDIUM_TASKS = ("multistep", "discovery", "verify", "ambiguity")
FLAG_PAR = re.compile(r"tasksP([1-9][0-9]?)\Z")
HM = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]\Z")
PROFILES = ("small", "realistic", "eager")
MINUTES = {"hold_ready": 75, "retry_wait": 10, "ladder2": 150, "ladder1": 240, "tasks": 300, "a2a": 150, "release": 15, "stamp": 30,
           "export": 15, "preflight": 30, "utility": 60}
BIG_BEFORE_END, OTHER_BEFORE_END = timedelta(hours=3, minutes=30), timedelta(hours=2)


class Shutdown(BaseException):
    """SIGTERM: the executor itself stops (restart, deploy). The hold is released without waiting; the next start recovers."""


class Stop(Exception):
    """The running entry must stop now: the job was aborted or the slot ended."""
    def __init__(self, state, note):
        super().__init__(note)
        self.state, self.note = state, note


# ---------------------------------------------------------------- job parsing and cutoffs
class Entry:
    def __init__(self, recipe, label, real, flags):
        self.recipe, self.label, self.real, self.flags = recipe, label, real, flags
        m = next((FLAG_PAR.match(f) for f in flags if FLAG_PAR.match(f)), None)
        self.parallel = int(m.group(1)) if m else 1
        self.tasks = "tasks" in flags or m is not None
        self.ollama, self.utility = recipe == OLLAMA, "utility" in flags
        self.task_list = MEDIUM_TASKS if "medium" in flags else None

    def has(self, flag):
        return flag in self.flags


def parse_entries(lines):
    """Entries from the job's lines -> (entries, errors); the same grammar the window scheduler checks on attach."""
    out, errs, seen = [], [], set()
    for n, raw in enumerate(lines or [], 1):
        line = raw.strip() if isinstance(raw, str) else ""
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")] + ([""] if line.count("|") == 2 else [])
        if len(parts) != 4:
            errs.append("line %d: four fields RECIPE|LABEL|REAL_MODEL|FLAGS" % n)
            continue
        recipe, label, real, flags = parts
        if recipe == NO_SWAP:
            errs.append("line %d: production is no longer a pass without a hold (card 46): name the production recipe id, it runs "
                        "as an ordinary hold" % n)
            continue
        fl = tuple(f for f in (x.strip() for x in flags.split(",")) if f)
        bad = [f for f in fl if f not in FLAGS and not FLAG_PAR.match(f)]
        if not RECIPE.match(recipe) or not LABEL.match(label) or not MODEL.match(real) or bad or label in seen:
            errs.append("line %d: bad entry %s" % (n, line[:80]))
            continue
        if recipe == OLLAMA and any(f in HOLD_ONLY for f in fl):
            errs.append("line %d: an ollama entry runs no hold and no agent cells, so %s do not apply" % (n, ", ".join(f for f in fl if f in HOLD_ONLY)))
            continue
        seen.add(label)
        out.append(Entry(recipe, label, real, fl))
    return out, errs


def when(text):
    try:
        d = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.astimezone()


def cutoff(end, hm, default):
    """The start cutoff for a slot ending at END: HH:MM on the last such time before END, else END minus DEFAULT."""
    if hm and HM.match(hm):
        h, m = (int(x) for x in hm.split(":"))
        c = end.astimezone().replace(hour=h, minute=m, second=0, microsecond=0)
        return c - timedelta(days=1) if c > end else c
    return end - default


def cutoffs(end, settings):
    s = settings or {}
    return cutoff(end, s.get("big_cutoff"), BIG_BEFORE_END), cutoff(end, s.get("last_start"), OTHER_BEFORE_END)


# ---------------------------------------------------------------- HTTP clients (no proxy, token from a file on every call)
class ApiError(Exception):
    pass


class Http:
    def __init__(self, url, token_file, timeout=20):
        self.url, self.token_file, self.timeout = url.rstrip("/"), token_file, timeout
        self._open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def token(self):
        with open(self.token_file) as f:
            return f.read().strip()

    def call(self, method, path, body=None, raw=False):
        req = urllib.request.Request(self.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + self.token(), "Content-Type": "application/json"})
        try:
            with self._open(req, timeout=self.timeout) as r:
                data = r.read()
                code = r.status
        except urllib.error.HTTPError as e:
            data, code = e.read(), e.code
        except OSError as e:
            raise ApiError("%s did not answer (%s)" % (self.url, type(e).__name__))
        if raw and code == 200:
            return code, data
        try:
            return code, json.loads(data.decode() or "null")
        except ValueError:
            raise ApiError("%s sent no JSON (HTTP %d)" % (self.url, code))


class Scheduler(Http):
    def current(self, resource):
        code, d = self.call("GET", "/api/current?" + urllib.parse.urlencode({"resource": resource}))
        if code != 200:
            raise ApiError("scheduler current: HTTP %d" % code)
        return d.get("current") or []

    def jobs(self, resource):
        code, d = self.call("GET", "/api/jobs?" + urllib.parse.urlencode({"resource": resource}))
        return d.get("jobs") or [] if code == 200 else []

    def job(self, slot):
        code, d = self.call("GET", "/api/job?" + urllib.parse.urlencode({"slot": slot}))
        if code != 200:
            raise ApiError("scheduler job: HTTP %d" % code)
        return d.get("job")

    def report(self, slot, status):
        code, d = self.call("POST", "/api/job/status", {"slot": slot, "status": status})
        if code != 200:
            raise ApiError("scheduler status: HTTP %d %s" % (code, (d or {}).get("errors", "")))


class Engine(Http):
    """The switcheroo bench calls on the engine host."""
    def __init__(self, url, token_file, timeout=20, sleep=time.sleep):
        super().__init__(url, token_file, timeout)
        self.sleep = sleep

    def status(self):
        code, d = self.call("GET", "/api/bench/status")
        if code != 200:
            raise ApiError("bench status: HTTP %d" % code)
        return d

    def request(self, path, body):
        """Spool one bench request and wait for the root side's verdict -> the result dict (state started, refused, ...)."""
        for _ in range(24):
            code, d = self.call("POST", path, body)
            if code != 409 or "queued" not in json.dumps(d):
                break
            self.sleep(5)   # another request is still in the spool
        if code in (409, 422):
            return {"state": "refused", "errors": (d or {}).get("errors") or [(d or {}).get("error", "refused")]}
        if code != 202:
            raise ApiError("%s: HTTP %d" % (path, code))
        rid = d["rid"]
        for _ in range(60):
            self.sleep(2)
            code, r = self.call("GET", "/api/requests/" + rid)
            if code == 200 and r.get("state") != "queued":
                return r
        return {"state": "unknown", "errors": ["no verdict on request %s within 2 minutes" % rid]}

    def hold(self, recipe, label, real, slot, minutes):
        return self.request("/api/bench/hold", {"recipe": recipe, "label": label, "real": real, "slot": slot, "minutes": minutes})

    def release(self, label):
        return self.request("/api/bench/release", {"label": label})

    def step(self, step, label, real=None, served=None):
        body = {"step": step, "label": label}
        if real:
            body["real"] = real
        if served:
            body["served"] = served
        return self.request("/api/bench/step", body)

    def finish(self):
        return self.request("/api/bench/finish", {})

    def export(self, label):
        code, meta = self.call("GET", "/api/bench/export/%s.json" % label)
        if code != 200:
            return None, None
        code, data = self.call("GET", "/api/bench/export/%s.tgz" % label, raw=True)
        return (meta, data) if code == 200 and isinstance(data, bytes) else (None, None)


# ---------------------------------------------------------------- bench host steps
class Proc:
    def __init__(self, name, cmd, log, env=None, cwd=None, popen=subprocess.Popen):
        self.name = name
        with open(log, "a") as f:
            self.p = popen(cmd, stdout=f, stderr=subprocess.STDOUT, env=env, cwd=cwd, start_new_session=True)

    def running(self):
        return self.p.poll() is None

    def stop(self):
        if self.running():
            try:
                os.killpg(self.p.pid, signal.SIGTERM)
            except OSError:
                pass


class TasksRun:
    """The three task profiles one after the other (h-tasks-start), in a thread; on vLLM each profile waits for an idle engine first.
    KIND ollama runs against the configured Ollama without a key (card 47); TASKS limits the task list (flag medium)."""
    def __init__(self, local, label, served, real, par, kind="vllm", tasks=None):
        self.local, self.label, self.served, self.real, self.par = local, label, served, real, par
        self.kind, self.tasks = kind, tasks
        self.folders, self.cur, self.stopped = [], None, False
        self.t = threading.Thread(target=self.body, daemon=True)
        self.t.start()

    def body(self):
        L = self.local
        for prof in PROFILES:
            if self.stopped:
                return
            out = os.path.join(L.results, "%s-%s-tasks-%s" % (L.stamp(), self.label, prof))
            os.makedirs(out, exist_ok=True)
            self.folders.append(os.path.basename(out))
            log = os.path.join(out, "run.log")
            if self.kind == "vllm":
                self.cur = Proc("waitrun", ["bash", os.path.join(L.app, "waitrun.sh"), "25", "true"], log, env=L.env())
                self.cur.p.wait()
                if self.stopped:
                    return
            self.cur = Proc("tasks-" + prof, [sys.executable, os.path.join(L.app, "agent_tasks.py"), self.label,
                                               os.path.join(out, "tasks-%s.json" % self.label), "--profile", prof, "--model", self.served,
                                               "--real-model", self.real, "--reps", "3", "--parallel", str(self.par)] + L.engine_args(self.kind)
                            + (["--tasks", ",".join(self.tasks)] if self.tasks else []), log, env=L.env())
            self.cur.p.wait()

    def running(self):
        return self.t.is_alive()

    def stop(self):
        self.stopped = True
        if self.cur:
            self.cur.stop()


class UtilityRun:
    """The utility tests (h-utility-start, standard v4, card 40): graphify, compress, memorize and dream x 3 reps on the public fixture,
    in a thread. Dream needs Honcho's prompt in the prompt cache (utility_prompts.py fetch, sha256-checked); without it the run goes
    on without dream and the page shows dream as not run."""
    TASKS = ("graphify", "compress", "memorize", "dream")

    def __init__(self, local, label, served, real, kind="vllm"):
        self.local, self.label, self.served, self.real, self.kind = local, label, served, real, kind
        self.folders, self.cur, self.stopped = [], None, False
        self.t = threading.Thread(target=self.body, daemon=True)
        self.t.start()

    def body(self):
        L = self.local
        out = os.path.join(L.results, "%s-%s-utility" % (L.stamp(), self.label))
        os.makedirs(out, exist_ok=True)
        self.folders.append(os.path.basename(out))
        log, cache = os.path.join(out, "run.log"), L.prompt_cache()
        tasks = list(self.TASKS)
        self.cur = Proc("utility-prompts", [sys.executable, os.path.join(L.app, "utility_prompts.py"), "fetch", "--cache", cache], log,
                        env=L.env())
        if self.cur.p.wait() != 0:
            tasks.remove("dream")
        if self.stopped:
            return
        self.cur = Proc("utility", [sys.executable, os.path.join(L.app, "utility.py"), self.label, os.path.join(out, "utility-%s.json" % self.label),
                                    "--model", self.served, "--real-model", self.real, "--tasks", ",".join(tasks), "--reps", "3",
                                    "--prompt-cache", cache] + L.engine_args(self.kind), log, env=L.env())
        self.cur.p.wait()

    def running(self):
        return self.t.is_alive()

    def stop(self):
        self.stopped = True
        if self.cur:
            self.cur.stop()


class Local:
    """What runs on the bench host: tasks, A2A agent cells, stack copy, the page rebuild, the import of engine-host folders."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.results, self.app, self.service = cfg["results_dir"], cfg["app_dir"], cfg["service_dir"]
        self.procs = []

    def stamp(self):
        return time.strftime("%Y%m%d-%H%M%S")

    def env(self):
        return dict(os.environ, ENGINE_URL=self.cfg["engine_url"], BENCH_VLLM_KEY_FILE=self.cfg["engine_key_file"],
                    TZ=self.cfg.get("timezone", "UTC"), BENCH_TZ=self.cfg.get("timezone", "UTC"))

    def engine_args(self, kind):
        """The engine arguments of agent_tasks.py and utility.py: vLLM with its key file, or the Ollama URL without a key."""
        if kind == "ollama":
            return ["--engine-kind", "ollama", "--base", self.cfg["ollama_url"]]
        return ["--engine-kind", "vllm", "--base", self.cfg["engine_url"], "--key-file", self.cfg["engine_key_file"]]

    def prompt_cache(self):
        return self.cfg.get("prompt_cache") or os.path.join(self.service, "cache", "utility-prompts")

    def start_tasks(self, label, served, real, par, kind="vllm", tasks=None):
        t = TasksRun(self, label, served, real, par, kind=kind, tasks=tasks)
        self.procs.append(t)
        return [t]

    def start_utility(self, label, served, real, kind="vllm"):
        u = UtilityRun(self, label, served, real, kind=kind)
        self.procs.append(u)
        return [u]

    def start_a2a(self, label, agents):
        out = []
        targets = self.cfg.get("a2a_targets") or {}
        for agent in agents:
            t = targets.get(agent) or {}
            tname = t.get("target") or ("%s-a2a-litellm" % agent.replace("_", "-"))
            model = t.get("model") or (agent.replace("_", "-") if agent == "agent_zero" else agent)
            d = os.path.join(self.results, "%s-agents-a2a-%s-%s" % (self.stamp(), agent.replace("_", "-"), label))
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "meta.json"), "w") as f:
                json.dump({"started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "label": label, "kind": "agents",
                           "targets": [{"name": tname, "url": self.cfg["gateway_url"].rstrip("/") + "/a2a/" + agent}],
                           "note": self.cfg.get("a2a_note", "scheduled bench night (bench_night.py)")}, f, indent=1)
            if self.cfg.get("settings_config"):
                try:
                    subprocess.run([sys.executable, os.path.join(self.app, "capture_settings.py"), d, self.cfg["settings_config"]],
                                   capture_output=True, timeout=120)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            p = Proc("a2a-" + agent, [sys.executable, os.path.join(self.app, "a2a_episodes.py"), "--gateway-url", self.cfg["gateway_url"],
                                     "--gateway-key-file", self.cfg["gateway_key_file"], "--agent-name", agent, "--target", tname,
                                     "--model", model, "--out", d, "--repeats", "5", "--episode-timeout", "600",
                                     "--engine-url", self.cfg["engine_url"], "--engine-key-file", self.cfg["engine_key_file"]],
                     os.path.join(d, "run.log"), env=self.env())
            p.folder = os.path.basename(d)
            out.append(p)
            time.sleep(0.1)   # distinct folder stamps are not needed (agent names differ), but keep starts apart
        self.procs += out
        return out

    def stop_all(self):
        for p in self.procs:
            p.stop()
        self.procs = [p for p in self.procs if p.running()]

    def stack_copy(self, label):
        """h-stack-copy: the agent and task folders of LABEL get the stack.json of its ladder v2 (or speed) folder."""
        src = None
        for suffix in ("-%s-ladder2" % label, "-%s-speed" % label):
            for d in sorted(os.listdir(self.results)):
                if d.endswith(suffix) and os.path.exists(os.path.join(self.results, d, "stack.json")):
                    src = os.path.join(self.results, d, "stack.json")
                    break
            if src:
                break
        if not src:
            return []
        done = []
        for d in sorted(os.listdir(self.results)):
            if (re.search(r"-agents-a2a-.*-%s\Z" % re.escape(label), d) or ("-%s-tasks-" % label) in d) and os.path.isdir(os.path.join(self.results, d)):
                with open(src, "rb") as f, open(os.path.join(self.results, d, "stack.json"), "wb") as g:
                    g.write(f.read())
                done.append(d)
        return done

    def rebuild(self):
        try:
            r = subprocess.run([sys.executable, os.path.join(self.app, "history.py"), "results"], cwd=self.service, capture_output=True,
                               text=True, timeout=1800)
            return r.returncode
        except (OSError, subprocess.TimeoutExpired):
            return -1

    def import_export(self, label, meta, data):
        """Unpack the engine host's export of LABEL into the results: LABEL-ladder2 -> <ladder time>-LABEL-ladder2,
        LABEL-ladder -> <now>-LABEL-ladder, LABEL -> <now>-LABEL-speed. Only those folders, only plain files and folders."""
        folders = (meta or {}).get("folders") or {}
        now = self.stamp()
        dest = {}
        for name, info in folders.items():
            if name == label + "-ladder2":
                if not (info or {}).get("mtime"):
                    continue   # no ladder result: nothing to name it by (xfer-ladder said: no stamp)
                dest[name] = time.strftime("%Y%m%d-%H%M%S", time.localtime(info["mtime"])) + "-" + name
            elif name == label + "-ladder":
                dest[name] = "%s-%s-ladder" % (now, label)
            elif name == label:
                dest[name] = "%s-%s-speed" % (now, label)
        made = set()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            for m in t.getmembers():
                parts = m.name.split("/")
                if m.name.startswith("/") or ".." in parts or parts[0] not in dest or not (m.isfile() or m.isdir()):
                    continue
                target = os.path.join(self.results, dest[parts[0]], *parts[1:])
                if os.path.exists(os.path.join(self.results, dest[parts[0]])) and parts[0] not in made and len(parts) == 1:
                    continue
                made.add(parts[0])
                if m.isdir():
                    os.makedirs(target, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with t.extractfile(m) as src, open(target, "wb") as g:
                    g.write(src.read())
        return sorted(dest[n] for n in made)


# ---------------------------------------------------------------- state across restarts
class Store:
    def __init__(self, path):
        self.path = path
        self.d = {"slots": {}, "current": None}
        try:
            with open(path) as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("slots"), dict):
                self.d = d
        except (OSError, ValueError):
            pass

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.d, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)

    def done(self, slot):
        return self.d["slots"].setdefault(slot, {"done": {}})["done"]


# ---------------------------------------------------------------- the night
class Night:
    def __init__(self, cfg, sched, engine, local, store, clock=time.time, sleep=time.sleep, log=None):
        self.cfg, self.sched, self.engine, self.local, self.store = cfg, sched, engine, local, store
        self.clock, self.sleep = clock, sleep
        self.mins = dict(MINUTES, **(cfg.get("minutes") or {}))
        self.poll = cfg.get("poll_seconds", 60)
        self.lines = deque(maxlen=60)
        self.logfile = log
        self.slot = self.job = None
        self.status = {}

    # helpers
    def now(self):
        return datetime.fromtimestamp(self.clock()).astimezone()

    def log(self, text):
        line = "%s %s" % (self.now().strftime("%H:%M:%S"), text)
        self.lines.append(line[:300])
        if self.logfile:
            with open(self.logfile, "a") as f:
                f.write(self.now().strftime("%F ") + line + "\n")

    def report(self, **kw):
        self.status.update(kw)
        if not self.slot:
            return
        done = self.store.done(self.slot["id"])
        entries, _ = parse_entries((self.job or {}).get("entries") or [])
        rows = [done.get(e.label) or {"label": e.label, "state": "pending"} for e in entries]
        rows += [v for k, v in done.items() if k not in {e.label for e in entries}]
        st = dict(self.status, entries=rows, log=list(self.lines), results_base=self.cfg.get("results_url", ""))
        try:
            self.sched.report(self.slot["id"], st)
        except ApiError as e:
            self.lines.append("report failed: %s" % e)

    def guard(self):
        """Between polls: the slot end and the job's controls. Raises Stop when the running entry must end now."""
        if self.now() >= self.end:
            raise Stop("ended", "the slot ended")
        try:
            job = self.sched.job(self.slot["id"])
        except ApiError:
            job = self.job   # the scheduler is unreachable: keep going, the slot end is known here
        if job is None or job.get("control") == "abort":
            raise Stop("aborted", "aborted by the owner or planner" if job else "the job was removed")
        self.job = job
        self.report()

    def wait(self, check, maxmin, what, guarded=True):
        """Poll CHECK every poll_seconds until it says done (True) or failed (False); None after MAXMIN minutes."""
        t0 = self.clock()
        while True:
            try:
                r = check()
            except ApiError as e:
                r = None
                self.log("%s: %s" % (what, e))
            if r is True:
                self.log("%s: done" % what)
                return True
            if r is False:
                self.log("%s: FAILED" % what)
                return False
            if self.clock() - t0 > maxmin * 60:
                self.log("%s: TIMEOUT after %d min" % (what, maxmin))
                return None
            self.sleep(self.poll)
            if guarded:
                self.guard()

    def pause(self, minutes):
        t0 = self.clock()
        while self.clock() - t0 < minutes * 60:
            self.sleep(self.poll)
            self.guard()

    def step(self, name):
        self.report(step=name)
        self.log(name)

    # engine-host checks
    def hold_state(self, label):
        h = self.engine.status().get("hold") or {}
        return h if h.get("label") == label else {"state": "none", "live": False}

    def hold_ready(self, label):
        h = self.hold_state(label)
        if h.get("state") == "ready":
            return True
        if h.get("state") in ("failed", "gone", "released"):
            self.log("hold %s: %s %s" % (label, h.get("state"), h.get("note", "")))
            return False
        return None

    def hold_alive(self, label):
        try:
            h = self.hold_state(label)
        except ApiError:
            return True   # unknown is not gone: the stamp and release steps find out
        return bool(h.get("live")) and h.get("state") == "ready"

    def released(self):
        s = self.engine.status()
        h = s.get("hold") or {}
        return True if not h.get("live") and (s.get("engine") or {}).get("healthy") else None

    def step_done(self, name, label):
        st = (self.engine.status().get("steps") or {}).get(name) or {}
        if st.get("label") != label:
            return None
        return True if st.get("state") == "done" else False if st.get("state") == "failed" else None

    # building blocks
    def remote_step(self, name, e, maxmin, real=None, served=None, guarded=True):
        r = self.engine.step(name, e.label, real, served)
        if r.get("state") != "started":
            self.log("%s refused: %s" % (name, "; ".join(r.get("errors") or [r.get("state", "?")])))
            return False
        return self.wait(lambda: self.step_done(name, e.label), maxmin, name, guarded) is True

    def hold_up(self, e, cur):
        for attempt in (1, 2):
            minutes = int((self.end - self.now()).total_seconds() // 60)
            self.step("hold start %s (attempt %d)" % (e.recipe, attempt))
            r = self.engine.hold(e.recipe, e.label, e.real, self.slot["id"], minutes)
            ok = False
            if r.get("state") == "started":
                self.store.d["current"]["hold"] = True
                self.store.save()
                self.step("hold ready")
                ok = self.wait(lambda: self.hold_ready(e.label), self.mins["hold_ready"], "hold ready") is True
            else:
                self.log("hold refused: %s" % "; ".join(r.get("errors") or [r.get("state", "?")]))
            if ok:
                return True
            self.release(e, guarded=True)
            if attempt == 1:
                self.log("hold did not come up, released; second attempt in %d min" % self.mins["retry_wait"])
                self.pause(self.mins["retry_wait"])
        cur["note"] = "hold failed twice, skipped"
        return False

    def release(self, e, guarded=True):
        self.step("release")
        self.engine.release(e.label)
        self.wait(self.released, self.mins["release"], "production back", guarded)

    def transfer(self, e, cur, guarded=True):
        self.step("copy results")
        if not self.remote_step("export", e, self.mins["export"], guarded=guarded):
            return
        meta, data = self.engine.export(e.label)
        if data:
            got = self.local.import_export(e.label, meta, data)
            cur["results"] += got
            self.log("copied %s" % (", ".join(got) or "nothing"))

    def agents(self):
        return ((self.job or {}).get("settings") or {}).get("agents") or self.cfg.get("agents") or []

    def run_local(self, procs, maxmin, what):
        self.step(what)
        return self.wait(lambda: None if any(p.running() for p in procs) else True, maxmin, what)

    def run_entry(self, e, cur):
        big, other = cutoffs(self.end, (self.job or {}).get("settings"))
        cut = big if e.has("big") else other
        if self.now() >= cut:
            cur.update(state="skipped", note="past the start cutoff %s" % cut.strftime("%H:%M"))
            self.log("SKIP %s: past the start cutoff %s, not started" % (e.label, cut.strftime("%H:%M")))
            return
        if e.ollama:
            self.run_ollama(e, cur)
            return
        if not self.hold_up(e, cur):
            cur["state"] = "failed"
            return
        if not e.has("noladder") and not e.has("agentsonly"):
            self.step("ladder v2")
            self.remote_step("ladder2", e, self.mins["ladder2"], real=e.real, served=self.cfg["served_alias"])
        if e.has("ladder1"):
            self.step("ladder v1")
            self.remote_step("ladder1", e, self.mins["ladder1"], real=e.real)
        if not self.hold_alive(e.label):
            self.log("HOLD GONE before the agent cells: skipping agents and stamp (they would measure production under %s)" % e.label)
            self.transfer(e, cur)
            self.local.rebuild()
            cur.update(state="hold-gone", note="the hold ended before the agent cells; agents and stamp skipped")
            return
        if e.tasks:
            procs = self.local.start_tasks(e.label, self.cfg["served_alias"], e.real, e.parallel)
            cur["results"] += [f for p in procs for f in getattr(p, "folders", [])]
            self.run_local(procs, self.mins["tasks"], "agent tasks (parallel %d)" % e.parallel)
            cur["results"] = sorted(set(cur["results"] + [f for p in procs for f in getattr(p, "folders", [])]))
            if not self.hold_alive(e.label):
                self.log("HOLD GONE during the agent tasks: results after the hold end measured production; check the task log times")
                cur["note"] = "the hold ended during the agent tasks"
        if e.utility and self.hold_alive(e.label):
            procs = self.local.start_utility(e.label, self.cfg["served_alias"], e.real)
            cur["results"] += [f for p in procs for f in getattr(p, "folders", [])]
            self.run_local(procs, self.mins["utility"], "utility tests")
            cur["results"] = sorted(set(cur["results"] + [f for p in procs for f in getattr(p, "folders", [])]))
        if not e.has("noagents"):
            agents = self.agents()
            self.log("agent cells: %s%s" % (" ".join(agents), " (serial)" if e.has("serial") else ""))
            groups = [[a] for a in agents] if e.has("serial") else [agents]
            for g in groups:
                if not g:
                    continue
                procs = self.local.start_a2a(e.label, g)
                cur["results"] += [p.folder for p in procs if getattr(p, "folder", None)]
                self.run_local(procs, self.mins["a2a"], "agent cells %s" % " ".join(g))
        self.step("stamp")
        self.remote_step("stamp", e, self.mins["stamp"])
        self.release(e)
        self.store.d["current"]["hold"] = False
        self.store.save()
        self.transfer(e, cur)
        self.step("stack copy and rebuild")
        self.local.stack_copy(e.label)
        self.local.rebuild()
        cur["state"] = "done"

    def run_ollama(self, e, cur):
        """An entry on the configured Ollama (card 47): no hold, so no ladders, stamp, release or engine-host folders; the utility
        tests, then the agent tasks, engine-direct. Results are filed under ollama/<tag>, as the control-node chains did."""
        if not self.cfg.get("ollama_url"):
            self.log("FAILED %s: an ollama entry needs ollama_url in the executor config" % e.label)
            cur.update(state="failed", note="no ollama_url in the executor config")
            return
        self.store.d["current"]["ollama"] = True
        self.store.save()
        real = "ollama/" + e.real
        if e.utility:
            procs = self.local.start_utility(e.label, e.real, real, kind="ollama")
            cur["results"] += [f for p in procs for f in getattr(p, "folders", [])]
            self.run_local(procs, self.mins["utility"], "utility tests (ollama)")
        if e.tasks:
            procs = self.local.start_tasks(e.label, e.real, real, e.parallel, kind="ollama", tasks=e.task_list)
            cur["results"] += [f for p in procs for f in getattr(p, "folders", [])]
            self.run_local(procs, self.mins["tasks"], "agent tasks (ollama, parallel %d)" % e.parallel)
            cur["results"] = sorted(set(cur["results"] + [f for p in procs for f in getattr(p, "folders", [])]))
        self.step("rebuild")
        self.local.rebuild()
        cur["state"] = "done"

    def close_entry(self, cur):
        cur["ended"] = self.now().isoformat(timespec="seconds")
        self.store.d["current"] = None
        self.store.save()
        self.report(entry="", step="")

    def wind_down(self, e, cur, stop):
        """Stop the running entry and restore production (abort or slot end). Never guarded: it must finish."""
        self.log("STOP %s: %s" % (e.label, stop.note))
        self.local.stop_all()
        try:
            if not e.ollama:   # an ollama entry holds nothing on the engine host
                self.release(e, guarded=False)
                self.transfer(e, cur, guarded=False)
        except ApiError as x:
            self.log("wind down: %s (the switcheroo timer still ends the hold at the slot end)" % x)
        self.local.rebuild()
        cur.update(state={"aborted": "aborted", "ended": "stopped at the slot end"}.get(stop.state, "failed"), note=stop.note)

    def run(self, slot, job):
        """Run JOB in SLOT until its entries are done, the job is stopped or aborted, or the slot ends -> final state."""
        self.slot, self.job, self.end = slot, job, when(slot["end"])
        big, other = cutoffs(self.end, job.get("settings"))
        self.status = {"state": "preflight", "entry": "", "step": "preflight", "note": "", "started": self.now().isoformat(timespec="seconds"),
                       "ended": "", "cutoffs": {"big": big.isoformat(timespec="minutes"), "other": other.isoformat(timespec="minutes")}}
        self.log("job on slot %s (%s to %s): big cutoff %s, last start %s" % (slot["id"], slot["start"], slot["end"],
                                                                               big.strftime("%H:%M"), other.strftime("%H:%M")))
        final, note = "done", ""
        try:
            ok = self.wait(lambda: True if (lambda s: (s.get("engine") or {}).get("healthy") and not (s.get("hold") or {}).get("live")
                                            and not s.get("trial_running"))(self.engine.status()) else None,
                           self.mins["preflight"], "preflight: production healthy, no hold or trial")
            if not ok:
                final, note = "failed", "preflight failed: production not healthy or a hold or trial still runs"
                return final
            self.report(state="running")
            while True:
                self.guard()
                if self.job.get("control") == "stop":
                    final, note = "stopped", "stopped by the owner or planner"
                    break
                entries, errs = parse_entries(self.job.get("entries"))
                for x in errs:
                    self.log("job: %s" % x)
                done = self.store.done(slot["id"])
                e = next((x for x in entries if x.label not in done), None)
                if e is None:
                    break
                cur = {"label": e.label, "state": "running", "started": self.now().isoformat(timespec="seconds"), "note": "", "results": []}
                done[e.label] = cur
                self.store.d["current"] = {"slot": slot["id"], "label": e.label, "hold": False}
                self.store.save()
                self.log("=== %s (%s, %s) flags=%s" % (e.label, e.recipe, e.real, ",".join(e.flags)))
                self.report(entry=e.label, step="start")
                try:
                    self.run_entry(e, cur)
                except Stop as x:
                    self.wind_down(e, cur, x)
                    final, note = x.state, x.note
                    self.close_entry(cur)
                    return final
                except ApiError as x:   # the engine host or the scheduler failed mid-entry: restore and go on with the next entry
                    self.wind_down(e, cur, Stop("failed", "API error: %s" % x))
                except Shutdown:
                    cur.update(state="interrupted", note="the executor stopped during this entry")
                    self.store.save()   # current stays: the next start releases and copies (recover)
                    raise
                self.close_entry(cur)
        except Stop as x:   # between entries or in the preflight
            final, note = x.state, x.note
        except Shutdown:
            final, note = "interrupted", "the executor stopped; it releases the hold and goes on when it starts again"
            cur = self.store.d.get("current")
            if cur and not cur.get("production") and not cur.get("ollama"):   # production: a state file from before card 46 (no hold then)
                try:
                    self.engine.call("POST", "/api/bench/release", {"label": cur["label"]})   # spool only, no wait
                except ApiError:
                    pass
            self.local.stop_all()
            raise
        finally:
            if final != "interrupted":
                try:
                    self.engine.finish()
                except ApiError:
                    pass
            self.log("job end: %s %s" % (final, note))
            self.store.d["slots"].setdefault(slot["id"], {"done": {}})["final"] = final
            self.store.save()
            self.report(state=final, note=note, step="", entry="", ended=self.now().isoformat(timespec="seconds"))
        return final

    def recover(self):
        """After a restart: release a hold this executor may have left, copy what exists, mark the entry interrupted."""
        cur = self.store.d.get("current")
        try:
            hold = (self.engine.status().get("hold") or {})
        except ApiError as e:
            self.log("recover: engine host unreachable (%s); the switcheroo timer ends any hold at the slot end" % e)
            return
        label = (cur or {}).get("label") or hold.get("label")
        if hold.get("live"):
            self.log("recover: a bench hold runs (%s); releasing it" % hold.get("label"))
            self.engine.release(hold.get("label") or "unknown")
            self.wait(self.released, self.mins["release"], "production back", guarded=False)
        if cur:
            done = self.store.done(cur["slot"])
            row = done.setdefault(cur["label"], {"label": cur["label"], "results": []})
            row.setdefault("results", [])
            if not cur.get("production") and not cur.get("ollama") and label:
                try:
                    self.transfer(Entry("x", label, "x", ()), row, guarded=False)
                except ApiError:
                    pass
            row.update(state="interrupted", note="the executor restarted during this entry; released and not resumed",
                       ended=self.now().isoformat(timespec="seconds"))
            self.store.d["current"] = None
            self.store.save()


def pending(store, slot, job):
    entries, _ = parse_entries(job.get("entries"))
    done = store.done(slot)
    return [e for e in entries if e.label not in done]


def serve(cfg, sched, engine, local, store, night, once=False, sleep=time.sleep):
    night.recover()
    seen_waiting = set()
    while True:
        try:
            for slot in sched.current(cfg["resource"]):
                if slot.get("kind") != "bench":
                    continue
                job = sched.job(slot["id"])
                if job and job.get("control", "run") == "run" and pending(store, slot["id"], job):
                    night.run(slot, job)
            for job in sched.jobs(cfg["resource"]):   # tell the page the executor has seen upcoming jobs
                if job.get("status") is None and job["slot"] not in seen_waiting and when(job.get("start")) and when(job["start"]) > night.now():
                    big, other = cutoffs(when(job["end"]), job.get("settings"))
                    sched.report(job["slot"], {"state": "waiting", "note": "the executor starts it at the slot start",
                                               "cutoffs": {"big": big.isoformat(timespec="minutes"), "other": other.isoformat(timespec="minutes")}})
                    seen_waiting.add(job["slot"])
        except ApiError as e:
            night.log("poll: %s" % e)
        if once:
            return
        sleep(cfg.get("poll_seconds", 60))


def load_config(path):
    with open(path) as f:
        cfg = json.load(f)
    need = ("resource", "scheduler", "switcheroo", "service_dir", "results_dir", "app_dir", "engine_url", "engine_key_file",
            "gateway_url", "gateway_key_file", "served_alias", "state_dir")
    missing = [k for k in need if not cfg.get(k)]
    if missing:
        raise SystemExit("config: missing %s" % ", ".join(missing))
    return cfg


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.environ.get("BENCH_NIGHT_CONFIG", "/etc/bench-night/config.json"))
    ap.add_argument("--once", action="store_true", help="one poll, then exit (a check of the wiring)")
    a = ap.parse_args(argv)
    if os.geteuid() == 0:
        sys.exit("bench_night.py must not run as root")
    cfg = load_config(a.config)
    if cfg.get("timezone"):
        os.environ["TZ"] = cfg["timezone"]
        time.tzset()
    sched = Scheduler(cfg["scheduler"]["url"], cfg["scheduler"]["token_file"])
    engine = Engine(cfg["switcheroo"]["url"], cfg["switcheroo"]["token_file"])
    store = Store(os.path.join(cfg["state_dir"], "night.json"))
    night = Night(cfg, sched, engine, Local(cfg), store, log=os.path.join(cfg["state_dir"], "night.log"))
    def on_term(*_):
        raise Shutdown()
    signal.signal(signal.SIGTERM, on_term)
    try:
        serve(cfg, sched, engine, night.local, store, night, once=a.once)
    except Shutdown:
        night.log("executor stopped (SIGTERM)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

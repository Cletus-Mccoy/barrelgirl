#!/usr/bin/env python3
"""Serving recipes and run manifests for llm-bench.

A recipe (recipes/*.yml, in git) describes how an engine is launched. A manifest (manifest.json, written at the start of a run) couples a result
to the recipe it ran on: recipe id, a hash of the parsed recipe, the git commit it was read at, and the facts only the live engine knows.

usage:
  bench_recipe.py validate RECIPE...            check the schema, exit 1 on problems
  bench_recipe.py hash RECIPE                   sha256 of the canonical (parsed) recipe
  bench_recipe.py docker-run RECIPE             print the docker run command the recipe stands for (a launcher executes it)
  bench_recipe.py stamp RECIPE OUT_DIR [--live JSON] [--bench JSON]   write OUT_DIR/manifest.json and OUT_DIR/recipe.json
Needs PyYAML only to read a .yml recipe; a manifest and recipe.json are plain JSON and are read anywhere."""
import hashlib, json, os, shlex, subprocess, sys, time

SCHEMA = 1
REQUIRED = {"schema": int, "id": str, "title": str, "host": str, "model": dict, "engine": dict, "serve": dict, "thinking": dict, "provenance": dict}
STATES = ("captured", "reconstructed")
LAUNCHES = ("compose-serve", "docker-run", "ollama-model")
# compose-serve: rewrite the production serve.sh and recreate; docker-run: a separate container; ollama-model: a model trial inside
# the running production Ollama (card 30): the trial name is created from a model already on the host, production keeps running.
KINDS = {"vllm": ("compose-serve", "docker-run"), "tensorfold": ("docker-run",), "ollama": ("ollama-model",)}


# ---- where the host helpers find the engine, its key, the recipes and the results -------------------------------------
# Environment first, then discovery of a compose layout (<root>/services/vllm with secrets/api_key), never a site name.
# A deployment sets the BENCH_* variables; without them the defaults fit one engine host whose helpers run as root.
def _first(pattern):
    import glob
    hits = sorted(glob.glob(pattern))
    return hits[0] if hits else ""


def vllm_service_dir():
    return os.environ.get("BENCH_VLLM_SERVICE_DIR") or _first("/opt/docker/*/services/vllm") or "/opt/vllm"


def vllm_key_file():
    return os.environ.get("BENCH_VLLM_KEY_FILE") or os.path.join(vllm_service_dir(), "secrets", "api_key")


def read_key(path=""):
    """The engine api key from PATH or the discovered key file. Callers never print it."""
    path = path or vllm_key_file()
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        raise SystemExit("no engine api key at %s: set BENCH_VLLM_KEY_FILE or pass --key-file" % path)


def engine_kind(default="vllm"):
    """vllm, ollama or api: BENCH_ENGINE_KIND, else DEFAULT (the --engine-kind flag still wins)."""
    return os.environ.get("BENCH_ENGINE_KIND") or default


def engine_url(kind="vllm"):
    """Base URL of the engine the suites talk to when no --base is given: vllm BENCH_VLLM_URL (127.0.0.1:8000),
    ollama BENCH_OLLAMA_URL (127.0.0.1:11434, Ollama's own default), api BENCH_GATEWAY_URL (the gateway, required)."""
    if kind == "ollama":
        return (os.environ.get("BENCH_OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
    if kind == "api":
        return (os.environ.get("BENCH_GATEWAY_URL") or "").rstrip("/")
    return (os.environ.get("BENCH_VLLM_URL") or "http://127.0.0.1:8000").rstrip("/")


# What an Ollama server says about its loaded models (card 14). /api/ps gives one time per model, expires_at: the end of its last
# request plus its keep_alive. It does not say whether a request is running, and does not give the keep_alive itself.
OLLAMA_RECENT_S = 300                 # "recently used" for a pinned model: Ollama's own default keep_alive
OLLAMA_FOREVER_S = (2 ** 63 - 1) / 1e9   # keep_alive -1 is the longest Go duration, so a pinned expires_at minus this is the last use


def ollama_name(name):
    """One spelling per model: without the gateway's ollama/ prefix and the default tag."""
    return str(name or "").removeprefix("ollama/").removesuffix(":latest")


def ollama_ps(base):
    """[{name, expires_at, pinned, left_s, idle_s}] of the models loaded in the Ollama at BASE; raises when it does not answer.
    left_s: seconds until Ollama unloads it, idle_s: seconds since its last finished request, known only for a pinned model.
    Both use the server's own clock (the Date header, whole seconds)."""
    import datetime as dt, email.utils, re, urllib.request
    with urllib.request.urlopen(base + "/api/ps", timeout=15) as f:
        date, models = f.headers.get("Date"), json.loads(f.read()).get("models") or []
    now = email.utils.parsedate_to_datetime(date).timestamp() if date else time.time()
    out = []
    for m in models:
        raw = str(m.get("expires_at") or "")
        try:   # Go prints up to nine decimals, Python reads six
            at = dt.datetime.fromisoformat(re.sub(r"(\.\d{1,6})\d*", lambda x: x.group(1).ljust(7, "0"), raw).replace("Z", "+00:00"))
            left = (at - dt.datetime.fromtimestamp(now, dt.timezone.utc)).total_seconds()
        except (ValueError, TypeError):
            at, left = None, None
        pinned = bool(at and at.year >= 2100)
        idle = OLLAMA_FOREVER_S - left if pinned else None
        out.append({"name": m.get("name") or m.get("model") or "", "expires_at": raw, "pinned": pinned, "left_s": left,
                    "idle_s": max(0.0, idle) if idle is not None and idle > -60 else None})
    return out


def ollama_embedding_only(base, name):
    """True when /api/show says model NAME embeds and does not complete. No capabilities or no answer: False, so it counts as busy."""
    import urllib.request
    try:
        req = urllib.request.Request(base + "/api/show", json.dumps({"model": name}).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as f:
            caps = json.loads(f.read()).get("capabilities") or []
        return "embedding" in caps and "completion" not in caps
    except Exception:  # noqa: BLE001
        return False


def ollama_own_file():
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "barrelgirl", "ollama-own.json")


def ollama_own(base):
    """{model: expires_at} as the bench on this machine left the models of the Ollama at BASE."""
    try:
        with open(ollama_own_file()) as f:
            return dict(json.load(f).get(base) or {})
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def ollama_remember(base, *models):
    """Note the expires_at of MODELS after the bench's own last request to them. While it stays the same nobody else finished a
    request on that model, so the next run of a chain does not count it as busy. Never raises; the note is only a convenience."""
    try:
        time.sleep(1)   # Ollama sets the new expiry just after it has sent the answer
        names = {ollama_name(m) for m in models}
        own = {ollama_name(m["name"]): m["expires_at"] for m in ollama_ps(base) if ollama_name(m["name"]) in names}
        path = ollama_own_file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        data[base] = dict(ollama_own(base), **own)
        with open(path + ".tmp", "w") as f:
            json.dump(data, f)
        os.replace(path + ".tmp", path)
    except Exception:  # noqa: BLE001
        pass


def ollama_others(base, loaded, model, ignore=""):
    """(busy, left out) for a run of MODEL, one text per OTHER loaded model. Busy: it was used recently. A model that is not pinned is
    only loaded because it was used within its keep_alive; a pinned one counts for OLLAMA_RECENT_S after its last request.
    Left out of that decision: the models in IGNORE (comma list), an embedding-only model, and one only the bench itself used last."""
    skip = {ollama_name(n.strip()) for n in ignore.split(",") if n.strip()}
    own, busy, left = ollama_own(base), [], []
    for m in loaded:
        name = ollama_name(m["name"])
        if name == ollama_name(model):
            continue
        why = ("ignored" if name in skip else "embedding only" if ollama_embedding_only(base, m["name"]) else
               "last used by the bench" if m["expires_at"] and own.get(name) == m["expires_at"] else "")
        if why:
            left.append("%s (%s)" % (m["name"], why))
        elif m["idle_s"] is None or m["idle_s"] < OLLAMA_RECENT_S:
            busy.append("%s (%s)" % (m["name"], "last used %ds ago" % m["idle_s"] if m["idle_s"] is not None else
                                     "last use unknown" if m["pinned"] or m["left_s"] is None else "used within its keep_alive"))
    return busy, left


def ollama_refusal(base, model, ignore=""):
    """(why, left out): WHY not to start a run of MODEL on the Ollama at BASE, "" when it may start; and the loaded models that were
    left out of that decision, for the result."""
    try:
        busy, left = ollama_others(base, ollama_ps(base), model, ignore)
    except Exception as exc:  # noqa: BLE001 - an unknown state is not an idle one
        return "cannot read /api/ps (%s)" % type(exc).__name__, []
    return "other models loaded and recently used: " + ", ".join(busy) if busy else "", left


def ollama_keep_alive(loaded, model, since=None):
    """The keep_alive in effect for MODEL as far as /api/ps shows it, or None when the model is not loaded.
    value -1: pinned. SINCE (seconds since this run's last answer): value is the time left plus SINCE, to the nearest 5 seconds.
    Without SINCE the time left only says the keep_alive is at least that long: value None and at_least_s."""
    m = next((m for m in loaded if ollama_name(m["name"]) == ollama_name(model)), None)
    if not m or (m["left_s"] is None or m["left_s"] <= 0):
        return None
    rec = {"value": -1 if m["pinned"] else None, "source": "api_ps", "expires_at": m["expires_at"]}
    if not m["pinned"] and since is not None:
        rec["value"] = int(5 * round((m["left_s"] + since) / 5))
    elif not m["pinned"]:
        rec["at_least_s"] = int(m["left_s"])
    return rec


def ollama_after(base, model, ignore="", left=(), last=None):
    """What a run of MODEL records about the Ollama when it ends: {"engine_busy_after": how many other models were used recently,
    "ignored_loaded": the models left out of the busy check, at the start (LEFT) or now, "keep_alive": record}. LAST: when the run's
    last answer came in. Never raises: a finished run must not be lost over this."""
    out = {"engine_busy_after": None, "ignored_loaded": list(left)}
    try:
        ollama_remember(base, model)   # waits a second for the new expiry
        loaded = ollama_ps(base)
        keep = ollama_keep_alive(loaded, model, None if last is None else time.time() - last)
        if keep:
            out["keep_alive"] = keep
        busy, now = ollama_others(base, loaded, model, ignore)
        out.update(engine_busy_after=len(busy), ignored_loaded=sorted(set(left) | set(now)))
    except Exception:  # noqa: BLE001
        pass
    return out


def recipes_dir():
    return os.environ.get("BENCH_RECIPES_DIR") or "/usr/local/share/llm-bench-recipes"


def results_dir():
    return os.environ.get("BENCH_RESULTS_DIR") or os.path.expanduser("~/bench-results")


def gateway_config():
    return os.environ.get("BENCH_GATEWAY_CONFIG") or _first("/opt/docker/*/services/litellm/litellm-config.yaml") or "/opt/litellm/litellm-config.yaml"


def stack_gw_json():
    return os.environ.get("BENCH_STACK_GW_JSON") or os.path.expanduser("~/stack-gw.json")


def load(path):
    with open(path) as f:
        text = f.read()
    if path.endswith(".json"):
        return json.loads(text)
    import yaml
    return yaml.safe_load(text)


def canonical(recipe):
    return json.dumps(recipe, sort_keys=True, separators=(",", ":"))


def recipe_hash(recipe):
    return hashlib.sha256(canonical(recipe).encode()).hexdigest()


def validate(r):
    errs = []
    if not isinstance(r, dict):
        return ["recipe is not a mapping"]
    for k, t in REQUIRED.items():
        if k not in r:
            errs.append("missing key: " + k)
        elif not isinstance(r[k], t):
            errs.append("%s must be a %s" % (k, t.__name__))
    if errs:
        return errs
    if r["schema"] != SCHEMA:
        errs.append("schema must be %d" % SCHEMA)
    if not r["model"].get("name"):
        errs.append("model.name is required")
    kind = r["engine"].get("kind")
    if kind not in KINDS:
        errs.append("engine.kind must be one of %s" % (tuple(KINDS),))
    elif r["engine"].get("launch") in LAUNCHES and r["engine"]["launch"] not in KINDS[kind]:
        errs.append("engine.launch %s does not fit engine.kind %s" % (r["engine"]["launch"], kind))
    if kind != "ollama" and not r["engine"].get("image"):
        errs.append("engine.image is required")
    names = r["serve"].get("served_names")
    if not isinstance(names, list) or not names:
        errs.append("serve.served_names must be a non-empty list")
    elif names[0] != r["model"].get("name"):
        errs.append("serve.served_names[0] must be the real model name %r (archival uses the primary name)" % r["model"].get("name"))
    if not isinstance(r["serve"].get("args"), list):
        errs.append("serve.args must be a list")
    if "command_prefix" in r["serve"] and not (isinstance(r["serve"]["command_prefix"], list) and all(isinstance(x, str) for x in r["serve"]["command_prefix"])):
        errs.append("serve.command_prefix must be a list of strings (e.g. [vllm, serve] for the NGC image)")
    if r["engine"].get("launch") not in LAUNCHES:
        errs.append("engine.launch must be one of %s" % (LAUNCHES,))
    if r["engine"].get("kind") == "tensorfold" and r["engine"].get("launch") != "docker-run":
        errs.append("engine.kind tensorfold needs engine.launch docker-run (the production serve.sh is vLLM's)")
    params = r["serve"].get("parameters", {})
    if not isinstance(params, dict):
        errs.append("serve.parameters must be a mapping")
    if kind == "ollama":
        if r["model"].get("source") != "ollama":
            errs.append("model.source must be ollama for an Ollama recipe (a model already in the engine's store)")
        if r["serve"].get("args"):
            errs.append("serve.args must be empty for an Ollama recipe; Ollama settings go in serve.parameters")
    elif r["model"].get("source") not in ("hf", "local"):
        errs.append("model.source must be hf (repo id in the HF cache) or local (a path on the host, set model.weights_path_on_host)")
    elif r["model"]["source"] == "local" and not r["model"].get("weights_path_on_host"):
        errs.append("model.weights_path_on_host is required when model.source is local")
    if r["provenance"].get("state") not in STATES:
        errs.append("provenance.state must be one of %s" % (STATES,))
    return errs


# ---- served-name deny list (card 46) ------------------------------------------------------------------------------------
# A site may reserve served names for its production engine (the switcheroo policy key served_name_denylist, filled by the
# deployment from the engines' production aliases). A gateway routes production-only roles to such a name, so a swap or hold
# must never serve it: then vLLM answers 404 for it and the gateway falls back. The rule lives here because recipe_swap.py (the
# one tool that starts an engine, for the switcheroo, the bench holds and the old chains) and the switcheroo executor both use it.
DENYLIST_KEY = "served_name_denylist"
DEFAULT_POLICY = "/etc/switcheroo/policy.json"


def policy_denylist(path=None):
    """The served-name deny list of the site policy at PATH (default SWITCHEROO_POLICY, else /etc/switcheroo/policy.json).
    No policy file means no deny list (a host without a switcheroo); a policy file that cannot be read or has a malformed deny
    list raises ValueError, so a caller fails closed instead of starting an engine with the reserved names."""
    path = path or os.environ.get("SWITCHEROO_POLICY") or DEFAULT_POLICY
    if not os.path.exists(path):
        return []
    try:
        with open(path) as f:
            pol = json.load(f)
    except (OSError, ValueError) as exc:
        raise ValueError("site policy %s is unreadable (%s): refusing to start an engine without its deny list" % (path, exc))
    if not isinstance(pol, dict):
        raise ValueError("site policy %s is not a mapping" % path)
    return check_denylist(pol.get(DENYLIST_KEY, []))


def check_denylist(value):
    """VALUE as a list of served names, or ValueError. An older policy without the key is the empty list."""
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() == x and x for x in value):
        raise ValueError("%s must be a list of served names (non-empty strings without spaces around them)" % DENYLIST_KEY)
    return list(value)


def _arg_words(arg):
    """The words of one serve arg that could be a served name: the value after = split on commas and spaces."""
    _, _, value = str(arg).partition("=")
    return set(value.replace(",", " ").split()) | {str(arg)}


def strip_denied(recipe, denied):
    """Apply the served-name deny list DENIED to RECIPE -> (recipe, removed, errors).

    Denied names are removed from serve.served_names of a copy (the caller logs REMOVED); the engine still starts with the same
    image, flags and weights, only without the reserved names. Refused (errors) when nothing can be served without a denied name:
    the primary served name is denied (it is the model name and the archive identity of the run, so it cannot be dropped), or a
    serve arg names a denied name (a name smuggled past served_names). An Ollama trial runs under one fixed trial name, which the
    caller checks; its served names are removed the same way."""
    denied = set(denied or [])
    if not denied:
        return recipe, [], []
    names = list((recipe.get("serve") or {}).get("served_names") or [])
    errs = []
    if names and names[0] in denied:
        errs.append("the primary served name %r is on the site's served-name deny list (a production-only name); a recipe "
                    "whose model name is reserved cannot run in a swap or hold" % names[0])
    kept = [n for n in names if n not in denied]
    removed = [n for n in names if n in denied]
    if names and not kept:
        errs.append("every served name of the recipe is on the site's served-name deny list")
    for a in (recipe.get("serve") or {}).get("args") or []:
        hit = sorted(_arg_words(a) & denied)
        if hit:
            errs.append("serve arg %s names the denied served name %s" % (str(a).split("=", 1)[0], ", ".join(hit)))
    if errs:
        return recipe, removed, errs
    if not removed:
        return recipe, [], []
    out = json.loads(json.dumps(recipe))
    out["serve"]["served_names"] = kept
    return out, removed, []


def denied_live(names, denied):
    """The names of a live engine (its /v1/models ids) that are on the deny list; a swap that shows any is torn down."""
    return sorted(set(names or []) & set(denied or []))


def docker_run(r):
    s, e = r["serve"], r["engine"]
    tf = e.get("kind") == "tensorfold"
    cmd = ["docker", "run", "-d", "--name", s.get("container_name", r["id"])] + list(s.get("docker", []))
    cmd += ["-p", "127.0.0.1:%d:%d" % (s.get("port", 8000), s.get("port", 8000))]
    for k, v in sorted(s.get("env", {}).items()):
        cmd += ["-e", "%s=%s" % (k, v)]
    if not tf:
        cmd += ["-e", "VLLM_API_KEY"]   # value comes from the caller environment, never from a command line
    for m in s.get("mounts", []):
        cmd += ["-v", m]
    image = e["image"] + ("@" + e["image_digest"] if e.get("image_digest") else "")
    model = "/models/" + r["model"]["name"].split("/")[-1] if r["model"]["source"] == "local" else r["model"]["name"]
    if tf:
        # TensorFold (barrelgirl card 31): its own CLI. The first served name is --name, the rest --alias (the gateway alias of a -gw
        # recipe); the key goes in as a file (--api-key-file in serve.args, the file in serve.mounts), never on the command line.
        names = s["served_names"]
        args = ["serve", model, "--host", "0.0.0.0", "--port", str(s.get("port", 8000)), "--name", names[0]]
        for alias in names[1:]:
            args += ["--alias", alias]
        return " ".join(shlex.quote(c) for c in cmd + ["--entrypoint", "tensorfold-native", image] + args + list(s["args"]))
    # serve.command_prefix (e.g. [vllm, serve]) for images whose entrypoint runs the command it is given, such as the NGC vLLM image;
    # the vllm/vllm-openai images already have `vllm serve` as their entrypoint, so the model is the first argument there.
    args = list(s.get("command_prefix", [])) + [model, "--host", "0.0.0.0", "--port", str(s.get("port", 8000)), "--served-model-name"] + s["served_names"] + list(s["args"])
    if s.get("speculative_config"):
        args += ["--speculative-config", json.dumps(s["speculative_config"], separators=(",", ":"))]
    return " ".join(shlex.quote(c) for c in cmd + [image] + args)


def render_serve_sh(r, current):
    """A serve.sh for the production container: the lines of the running serve.sh before its `exec vllm serve` line (shebang, secret export)
    are kept, then the exec line is built from the recipe. Returns the text."""
    head = []
    for line in current.splitlines():
        if line.startswith("exec vllm serve"):
            break
        head.append(line)
    else:
        raise ValueError("the current serve.sh has no 'exec vllm serve' line")
    s = r["serve"]
    parts = ['exec vllm serve "%s"' % r["model"]["name"], "--host 0.0.0.0", "--port %d" % s.get("port", 8000)]
    for a in s["args"]:
        parts.append(a.replace("=", " ", 1) if a.startswith("--") and "=" in a else a)
    parts.append("--served-model-name " + " ".join(s["served_names"]))
    if s.get("speculative_config"):
        parts.append("--speculative-config '%s'" % json.dumps(s["speculative_config"], separators=(",", ":")))
    return "\n".join(head).rstrip("\n") + "\n" + " \\\n  ".join(parts) + "\n"


def install_restore_handlers(restore, started=lambda: True, _signal=None):
    """Run restore exactly once when the process ends: on a normal exit, on an uncaught error and on SIGTERM, SIGHUP
    or SIGINT (systemctl stop, a lost terminal, Ctrl-C). Without the signal handlers a stopped unit left the trial
    engine serving and production down (card 1092). started() says whether there is anything to restore yet."""
    import atexit
    import signal as _sig
    sig = _signal or _sig
    state = {"done": False, "reason": ""}

    def once(reason=""):
        if state["done"] or not started():
            return
        state["done"] = True
        reason = reason or state["reason"]
        if reason:
            print("restoring production on %s" % reason, flush=True)
        restore()

    def on_signal(signum, _frame):
        # Only end the process here, the atexit hook restores. A signal can land in the middle of a print, and a print
        # from the handler then raises (reentrant call): the restore was lost that way.
        state["reason"] = state["reason"] or "signal %d" % signum
        raise SystemExit(128 + signum)

    atexit.register(once)
    for name in ("SIGTERM", "SIGHUP", "SIGINT"):
        if hasattr(sig, name):
            sig.signal(getattr(sig, name), on_signal)
    return once


def git_commit(path):
    """Where the recipe comes from in git. Inside a checkout: the last commit touching the file. On a host, where
    the recipes directory is a plain copy, the deploy writes GIT_COMMIT next to the recipes ("<sha>" or
    "<sha> dirty", the inventory commit at deploy time), and that is what gets stamped (card 1091)."""
    d = os.path.dirname(os.path.abspath(path))
    try:
        out = subprocess.run(["git", "-C", d, "log", "-1", "--format=%H", "--", os.path.abspath(path)], capture_output=True, text=True, timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "-C", d, "status", "--porcelain", "--", os.path.abspath(path)], capture_output=True, text=True, timeout=10).stdout.strip()
        if out:
            return {"commit": out, "modified_since_commit": bool(dirty), "source": "git"}
    except Exception:
        pass
    try:
        words = open(os.path.join(d, "GIT_COMMIT")).read().split()
        if words:
            return {"commit": words[0], "modified_since_commit": "dirty" in words[1:], "source": "GIT_COMMIT file (inventory commit at deploy)"}
    except OSError:
        pass
    return {"commit": None, "modified_since_commit": None, "source": "unknown (no git checkout, no GIT_COMMIT file)"}


def stamp(recipe_path, out_dir, live=None, bench=None, source=None):
    """source: where the recipe came from when it was not read from a git checkout or a deployed copy, for example
    {"store": "recipes.sqlite", "version": 3} from recipes.py; it replaces the recipe_git lookup in the manifest.
    BENCH_SLOT: the window scheduler booking the run belongs to (card 35, set by bench_remote.py), kept as manifest slot."""
    r = load(recipe_path)
    errs = validate(r)
    if errs:
        raise SystemExit("recipe invalid: " + "; ".join(errs))
    os.makedirs(out_dir, exist_ok=True)
    live = live or {}
    drift = []
    exp, got = r["engine"].get("expected_version"), live.get("vllm_version")
    if exp and got and exp != got:
        drift.append("vLLM version %s differs from the recipe's %s" % (got, exp))
    pin, dig = r["engine"].get("image_digest"), live.get("image_digest")
    if pin and dig and pin != dig:
        drift.append("image digest differs from the recipe's pin")
    if live.get("served_names") and live["served_names"][:1] != r["serve"]["served_names"][:1]:
        drift.append("primary served name %r differs from the recipe" % live["served_names"][:1])
    if live.get("engine_idle") is False:
        drift.append("engine was not idle at the start")
    manifest = {"manifest_schema": 1, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "recipe_id": r["id"],
                "recipe_sha256": recipe_hash(r), "recipe_git": source if source else git_commit(recipe_path),
                "recipe_state": r["provenance"]["state"],
                "live": live, "bench": bench or {}, "drift": drift, "clean": not drift}
    slot = os.environ.get("BENCH_SLOT", "")
    if slot:
        manifest["slot"] = slot
    with open(os.path.join(out_dir, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1)
    with open(os.path.join(out_dir, "recipe.json"), "w") as f:
        json.dump(r, f, indent=1, sort_keys=True)
    return manifest


def main(argv):
    if len(argv) < 3:
        print(__doc__); return 2
    cmd = argv[1]
    if cmd == "validate":
        bad = 0
        for p in argv[2:]:
            errs = validate(load(p))
            print(("FAIL " if errs else "ok   ") + p + "".join("\n  - " + e for e in errs)); bad += bool(errs)
        return 1 if bad else 0
    if cmd == "hash":
        print(recipe_hash(load(argv[2]))); return 0
    if cmd == "docker-run":
        r = load(argv[2]); errs = validate(r)
        if errs: print("\n".join(errs), file=sys.stderr); return 1
        print(docker_run(r)); return 0
    if cmd == "stamp":
        opts = dict(zip(argv[4::2], argv[5::2]))
        m = stamp(argv[2], argv[3], json.loads(opts.get("--live", "{}")), json.loads(opts.get("--bench", "{}")))
        print(json.dumps({"recipe_id": m["recipe_id"], "clean": m["clean"], "drift": m["drift"]})); return 0
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))


# Ollama model trials (card 30): what was loaded before a trial, and loading it again afterwards (card 32).
def ollama_loaded(call):
    """[(name, keep_alive)] of the models Ollama has loaded now: -1 for a pinned one, else the default."""
    try:
        models = call("/api/ps", method="GET", timeout=30).get("models", [])
    except Exception:
        return []
    out = []
    for m in models:
        exp = str(m.get("expires_at") or "")
        out.append((m.get("name") or m.get("model"), -1 if exp[:4].isdigit() and int(exp[:4]) >= 2100 else "5m"))
    return [(n, k) for n, k in out if n]


def ollama_reload(call, name, keep):
    """Load a model again: a chat model through generate, an embedding model (which refuses generate) through embed."""
    for path, body in (("/api/generate", {"model": name, "keep_alive": keep}), ("/api/embed", {"model": name, "input": "warm", "keep_alive": keep})):
        try:
            call(path, body, timeout=300)
            return "ok"
        except Exception as exc:
            err = type(exc).__name__
    return "failed (%s)" % err

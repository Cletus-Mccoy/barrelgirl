#!/usr/bin/env python3
"""Site policy for recipes the switcheroo may start (card 15).

The switcheroo takes a recipe from the network, and a recipe becomes a `docker run` (or a rewritten serve.sh) executed as root. The recipe
validator (bench_recipe.validate) only checks the shape; this module decides what a recipe may DO on this host. Everything that reaches
docker or a shell has to be on a list the site wrote, or made of characters that cannot leave a word:

  image          the repository (or repository:tag) is in policy images; a digest is a plain sha256
  docker flags   each one is in policy docker_flags, exactly (so no extra --volume, --cap-add, --network, --pid, --device ...)
  mounts         each one is in policy mounts, exactly
  env            names match policy env_keys (default: HF_HOME, VLLM_*, CUDA_*, NCCL_*, TORCH_*), never VLLM_API_KEY; values are safe words
  port           policy port (the production port the gateway uses)
  container      a plain name, not one of policy forbidden_containers (the production container)
  command_prefix one of policy command_prefixes
  names, args    model and served names are org/name words; every arg is --flag or --flag=value with a safe value; a JSON value
                 (e.g. --default-chat-template-kwargs) only for docker-run, where every word is quoted, and only flat with safe strings;
                 flags in policy deny_args (the key, host, port and names the swap tool sets itself) are refused
  weights        hf: already in policy hf_cache (the switcheroo never downloads a model, so it never fetches new remote code);
                 local: weights_path_on_host under one of policy local_weights_roots and present
  launch         in policy launches; compose-serve renders the args into a shell script, so there JSON values are refused as well
  served names   policy served_name_denylist (card 46) lists names reserved for the production engine (default none). The executor
                 removes them from a recipe before it starts the engine and logs that; a recipe whose primary name is denied, or
                 whose args name a denied name, is refused. recipe_swap.py applies the same rule again (it reads this file).
  kind           in policy kinds (default vllm only). An Ollama recipe (kind ollama, launch ollama-model, card 30) never touches
                 docker: the model must already be in the production Ollama at policy ollama_url (the switcheroo never pulls),
                 its name is an Ollama name, serve.parameters only use policy ollama_params with numbers or safe words, and the
                 trial is created under the fixed policy ollama_trial_name

usage:
  swap_policy.py POLICY.json RECIPE...     check recipes against a policy, exit 1 on problems
The policy is a JSON file owned by root on the engine host (rendered by the deployment); keys missing from it take the defaults below,
and an empty list means nothing is allowed."""
import json, os, re, sys, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402

SAFE = re.compile(r"[A-Za-z0-9_.,:/=+@%-]+\Z")          # a value that is one shell word without quoting
WORD = re.compile(r"[A-Za-z0-9_.,:/+@%-]*\Z")            # a string inside a JSON value
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)?\Z")
FLAG = re.compile(r"--[a-z0-9][a-z0-9-]*(\.[a-z0-9_]+)*\Z")   # vLLM takes dotted sub-flags (--attention-config.indexer_kv_dtype)
CONTAINER = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}\Z")
IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9_.-]+)?\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
OLLAMA_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]*(/[a-z0-9][a-z0-9_.-]*)*(:[A-Za-z0-9_.-]+)?\Z")

DEFAULTS = {
    "host": "",                       # the recipe host must be this name ("" = not checked)
    "images": [],                     # "repo" (any tag) or "repo:tag"
    "docker_flags": [],
    "mounts": [],
    "env_keys": r"(HF_HOME|VLLM_[A-Z0-9_]+|CUDA_[A-Z0-9_]+|NCCL_[A-Z0-9_]+|TORCH_[A-Z0-9_]+)",
    "port": 8000,
    "launches": ["docker-run"],
    "forbidden_containers": [],
    "command_prefixes": [[], ["vllm", "serve"]],
    "deny_args": ["--api-key", "--host", "--port", "--served-model-name", "--speculative-config", "--ssl-keyfile",
                  "--ssl-certfile", "--allowed-local-media-path", "--uvicorn-log-level"],
    "hf_cache": "",                   # the HF cache on the host (the hub folder or its parent); "" = not checked
    "local_weights_roots": [],
    "max_minutes": 180,               # a manual swap holds at most 3 h (bench holds run to their slot end)
    "min_minutes": 5,
    "kinds": ["vllm"],                # engine kinds a recipe may use here; add "ollama" (and launch ollama-model) for model trials
    "ollama_url": "http://127.0.0.1:11434",   # the production Ollama; an Ollama trial lives inside it
    "ollama_trial_name": "bench-trial",       # the one name a trial is created under (a static gateway alias can route to it)
    "ollama_params": ["num_ctx", "temperature", "top_p", "top_k", "min_p", "repeat_penalty", "num_predict", "seed"],
    "served_name_denylist": [],       # served names no swap or hold may serve (card 46): the production engine's aliases
    "calendar": {},                   # bench calendar rules (bench_calendar.DEFAULTS: window, min_minutes, max_nights_per_owner_week)
}
DENY_ENV = {"VLLM_API_KEY", "LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONSTARTUP", "PATH"}


def load(path):
    with open(path) as f:
        p = json.load(f)
    if not isinstance(p, dict):
        raise ValueError("policy is not a mapping")
    unknown = set(p) - set(DEFAULTS)
    if unknown:
        raise ValueError("unknown policy keys: %s" % ", ".join(sorted(unknown)))
    import bench_calendar
    bench_calendar.rules(p)   # an unknown calendar key stops the service like an unknown policy key
    out = dict(DEFAULTS, **p)
    check_policy_denylist(out)
    return out


def check_policy_denylist(p):
    """The deny list must be a list of served names, and the fixed Ollama trial name may not be one of them (an Ollama trial
    always serves that name). ValueError otherwise, which stops the service like an unknown key."""
    denied = br.check_denylist(p.get("served_name_denylist", []))
    bad = [n for n in denied if not (NAME.match(n) or OLLAMA_NAME.match(n))]
    if bad:
        raise ValueError("served_name_denylist has names with unsafe characters: %s" % ", ".join(bad))
    if p.get("ollama_trial_name", DEFAULTS["ollama_trial_name"]) in denied:
        raise ValueError("ollama_trial_name is on served_name_denylist")
    return denied


def apply_denylist(recipe, policy):
    """(recipe without the denied served names, removed names, errors) under POLICY; see bench_recipe.strip_denied."""
    return br.strip_denied(recipe, dict(DEFAULTS, **policy).get("served_name_denylist") or [])


def image_allowed(image, allowed):
    if not IMAGE.match(image or ""):
        return False
    repo = image.rsplit(":", 1)[0] if ":" in image.rsplit("/", 1)[-1] else image
    return image in allowed or repo in allowed


def hf_present(cache, name):
    hub = cache if os.path.basename(cache.rstrip("/")) == "hub" else os.path.join(cache, "hub")
    snap = os.path.join(hub, "models--" + name.replace("/", "--"), "snapshots")
    try:
        with os.scandir(snap) as it:
            return any(it)
    except OSError:
        return False


def json_value_ok(text):
    try:
        v = json.loads(text)
    except ValueError:
        return False
    if not isinstance(v, dict):
        return False
    for k, x in v.items():
        if not WORD.match(k):
            return False
        if isinstance(x, str) and not WORD.match(x):
            return False
        if not isinstance(x, (str, int, float, bool)) and x is not None:
            return False
    return True


def ollama_models(url):
    """Names of the models in the Ollama at URL (its /api/tags), None when it does not answer."""
    try:
        data = json.load(urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=5))
        return {x.get("name") for x in data.get("models", [])} | {x.get("model") for x in data.get("models", [])}
    except Exception:
        return None


def check_ollama(recipe, p, check_weights=True):
    """An Ollama model trial (card 30): no docker, no image; the model must already be in the production Ollama."""
    errs = []
    e, s, m = recipe["engine"], recipe["serve"], recipe["model"]
    if e.get("launch") not in p["launches"]:
        errs.append("engine.launch %r is not allowed here (%s)" % (e.get("launch"), ", ".join(p["launches"])))
    for k in ("image", "image_digest"):
        if e.get(k):
            errs.append("engine.%s has no meaning for an Ollama trial" % k)
    for k in ("docker", "mounts", "env", "command_prefix", "speculative_config", "container_name"):
        if s.get(k):
            errs.append("serve.%s has no meaning for an Ollama trial" % k)
    if not OLLAMA_NAME.match(str(m.get("name", ""))):
        errs.append("model.name is not an Ollama model name")
    for n in s["served_names"]:
        if not OLLAMA_NAME.match(str(n)):
            errs.append("served name %r has unsafe characters" % n)
    for k, v in (s.get("parameters") or {}).items():
        if k not in p["ollama_params"]:
            errs.append("parameter %r is not allowed (%s)" % (k, ", ".join(p["ollama_params"])))
        elif isinstance(v, bool) or not (isinstance(v, (int, float)) or (isinstance(v, str) and SAFE.match(v))):
            errs.append("parameter %s must be a number or a safe word" % k)
    if not OLLAMA_NAME.match(str(p["ollama_trial_name"])) or p["ollama_trial_name"] == m.get("name"):
        errs.append("policy ollama_trial_name must be a plain name other than the model")
    if check_weights:
        have = ollama_models(p["ollama_url"])
        if have is None:
            errs.append("the Ollama at %s does not answer" % p["ollama_url"])
        elif m.get("name") not in have:
            errs.append("model %s is not in the Ollama of this host (the switcheroo never pulls)" % m.get("name"))
    return errs


def check(recipe, policy, check_weights=True):
    """Problems of RECIPE under POLICY (a dict from load or DEFAULTS); an empty list means the switcheroo may start it."""
    errs = br.validate(recipe)
    if errs:
        return errs
    p = dict(DEFAULTS, **policy)
    e, s, m = recipe["engine"], recipe["serve"], recipe["model"]
    errs += br.strip_denied(recipe, p["served_name_denylist"])[2]   # removable names are fine; the executor strips and logs them
    if p["host"] and recipe["host"] != p["host"]:
        errs.append("recipe host %r is not this host (%s)" % (recipe["host"], p["host"]))
    if e.get("kind") not in p["kinds"]:
        errs.append("engine.kind %r is not allowed here (%s)" % (e.get("kind"), ", ".join(p["kinds"])))
        return errs
    if e.get("kind") == "ollama":
        return errs + check_ollama(recipe, p, check_weights)
    if e.get("launch") not in p["launches"]:
        errs.append("engine.launch %r is not allowed here (%s)" % (e.get("launch"), ", ".join(p["launches"])))
    if not image_allowed(e.get("image"), p["images"]):
        errs.append("image %r is not in the allowed images" % e.get("image"))
    if e.get("image_digest") and not DIGEST.match(str(e["image_digest"])):
        errs.append("engine.image_digest must be sha256:<64 hex>")
    for d in s.get("docker", []):
        if d not in p["docker_flags"]:
            errs.append("docker flag %r is not allowed" % d)
    for mt in s.get("mounts", []):
        if mt not in p["mounts"]:
            errs.append("mount %r is not allowed" % mt)
    env = s.get("env", {}) or {}
    if not isinstance(env, dict):
        errs.append("serve.env must be a mapping")
        env = {}
    for k, v in env.items():
        if k in DENY_ENV or not re.fullmatch(p["env_keys"], str(k)):
            errs.append("env %r is not allowed" % k)
        elif not SAFE.match(str(v)):
            errs.append("env %s has unsafe characters" % k)
    if s.get("port", 8000) != p["port"]:
        errs.append("serve.port must be %d" % p["port"])
    cname = s.get("container_name", recipe["id"])
    # compose-serve recreates the production container itself; only a separate docker-run container must not take a production name
    if not CONTAINER.match(str(cname)) or (e.get("launch") == "docker-run" and cname in p["forbidden_containers"]):
        errs.append("container name %r is not allowed" % cname)
    if list(s.get("command_prefix", [])) not in [list(x) for x in p["command_prefixes"]]:
        errs.append("serve.command_prefix %r is not allowed" % (s.get("command_prefix"),))
    if not NAME.match(str(m.get("name", ""))):
        errs.append("model.name has unsafe characters")
    for n in s["served_names"]:
        if not NAME.match(str(n)):
            errs.append("served name %r has unsafe characters" % n)
    for a in s["args"]:
        a = str(a)
        flag, _, value = a.partition("=")
        if not FLAG.match(flag):
            errs.append("arg %r is not --flag or --flag=value" % a)
        elif flag.split(".", 1)[0] in p["deny_args"]:
            errs.append("arg %s is set by the swap tool, not by a recipe" % flag)
        elif "=" in a and not SAFE.match(value):
            if not (e.get("launch") == "docker-run" and json_value_ok(value)):
                errs.append("arg %s has an unsafe value" % flag)
    spec = s.get("speculative_config")
    if spec:
        if not isinstance(spec, dict) or not json_value_ok(json.dumps(spec)):
            errs.append("serve.speculative_config must be a flat mapping of safe words and numbers")
    if m.get("source") == "hf":
        if check_weights and p["hf_cache"] and not hf_present(p["hf_cache"], m["name"]):
            errs.append("weights of %s are not in the HF cache of this host (the switcheroo never downloads)" % m["name"])
    elif m.get("source") == "local":
        path = os.path.realpath(str(m.get("weights_path_on_host", "")))
        if not any(path == r or path.startswith(r.rstrip("/") + "/") for r in (os.path.realpath(x) for x in p["local_weights_roots"])):
            errs.append("weights_path_on_host is outside the allowed weight folders")
        elif check_weights and not os.path.isdir(path):
            errs.append("weights_path_on_host does not exist on this host")
    return errs


REQUEST_KEYS = {"swap": {"action", "recipe", "version", "hash", "minutes", "bench", "force", "note", "slot"},
                "revert": {"action", "note"}}


def check_request(req, policy, check_weights=True):
    """Problems of one switcheroo request (the JSON the API takes and the spool carries)."""
    if not isinstance(req, dict) or req.get("action") not in REQUEST_KEYS:
        return ["action must be swap or revert"]
    extra = set(req) - REQUEST_KEYS[req["action"]]
    if extra:
        return ["unknown keys: %s" % ", ".join(sorted(extra))]
    note = req.get("note", "")
    if not isinstance(note, str) or len(note) > 200:
        return ["note must be a string of at most 200 characters"]
    if req["action"] == "revert":
        return []
    p = dict(DEFAULTS, **policy)
    errs = []
    if "slot" in req and not (isinstance(req["slot"], str) and re.match(r"[sw][0-9a-f]{8}\Z", req["slot"])):
        errs.append("slot must be a slot id from the bench calendar")
    v, mins = req.get("version"), req.get("minutes")
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        errs.append("version must be the store version (an integer from 1)")
    if not isinstance(mins, int) or isinstance(mins, bool) or not p["min_minutes"] <= mins <= p["max_minutes"]:
        errs.append("minutes must be an integer from %d to %d" % (p["min_minutes"], p["max_minutes"]))
    for k in ("bench", "force"):
        if not isinstance(req.get(k, False), bool):
            errs.append("%s must be true or false" % k)
    recipe = req.get("recipe")
    if not isinstance(recipe, dict):
        return errs + ["recipe must be the recipe mapping"]
    if req.get("hash") != br.recipe_hash(recipe):
        errs.append("hash does not match the recipe (send the store hash of that version)")
    return errs + check(recipe, p, check_weights)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    pol = load(argv[0])
    bad = 0
    for path in argv[1:]:
        errs = check(br.load(path), pol)
        bad += bool(errs)
        print("%s %s%s" % ("FAIL" if errs else "ok  ", path, "".join("\n  - " + x for x in errs)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""stamp.py SRC_LABEL DEST_DIR [--gw-json PATH] [--engine-kind vllm|ollama --container NAME --model M]  (run on the engine host, card 1114)

Copies manifest.json and recipe.json of the recipe_swap run SRC_LABEL into DEST_DIR and writes stack.json: the gateway half
(from stack_gateway.py) merged with the engine half (the container arguments: default chat template kwargs, max model
length). For vLLM the arguments come from the manifest, which recipe_swap recorded when the run's engine came up (card 48);
only a manifest without that record falls back to the live container (--container, else the first one named like vllm). stack_hash covers what changes behaviour (gateway sampling, guard, engine default kwargs); standard_hash is the hash
of the standard stack, so a run whose two hashes differ is not comparable (for example the low reasoning effort variant).
Paths: --gw-json and --results, else BENCH_STACK_GW_JSON and BENCH_RESULTS_DIR, else ~/stack-gw.json and ~/bench-results. Never writes keys."""
import argparse, hashlib, json, os, re, shutil, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402
try:   # the machine the result was measured on (card 49); an older host install without hardware.py still runs
    import hardware as hw  # noqa: E402
except ImportError:
    hw = None

STANDARD_SAMPLING = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "max_tokens": 32768, "drop_params": ["reasoning_effort"]}
STANDARD_GUARD = "loop_breaker"


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:12]


def _get_json(url):
    import urllib.request
    with urllib.request.urlopen(url, timeout=15) as f:
        return json.loads(f.read())


def _post_json(url, body):
    import urllib.request
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as f:
        return json.loads(f.read())


def recorded_args(manifest):
    """(container, args) the run's engine had when recipe_swap brought it up (manifest live.container and live.container_args),
    or (container or "", None) when the manifest has no usable record (card 48)."""
    live = (manifest or {}).get("live") or {}
    name, raw = live.get("container") or "", live.get("container_args")
    if isinstance(raw, list):
        return name, raw
    if isinstance(raw, str) and raw.strip().startswith("["):
        try:
            return name, json.loads(raw)
        except ValueError:
            pass
    return name, None


def engine_args(kind="vllm", container="", model="", manifest=None):
    """The live engine half: for vllm the container's arguments; for ollama (card 14) the server version and the model's parameters
    as `ollama show --parameters` prints them (num_ctx and the sampling defaults), rendered as pseudo arguments."""
    if kind == "api":   # a hosted model through the gateway (card 16): nothing to inspect on an engine host
        return "api", ["api", "--model=" + model]
    if kind == "ollama":
        # the server's HTTP API first (works for a native install, a remote server or a container alike), docker exec as the fallback;
        # both give the same version string and the same parameter lines, so the stack hash does not depend on the route
        name, ver, params = container or "ollama", None, ""
        if not container:
            try:
                base = br.engine_url("ollama")
                ver = _get_json(base + "/api/version")["version"]
                if model:
                    params = _post_json(base + "/api/show", {"model": model}).get("parameters") or ""
                name = base
            except Exception:
                ver = None
        if ver is None:
            ver = subprocess.check_output(["docker", "exec", name, "ollama", "--version"], text=True).strip().split()[-1]
            if model:
                params = subprocess.check_output(["docker", "exec", name, "ollama", "show", model, "--parameters"], text=True)
        args = ["ollama", "--version=" + ver, "--model=" + model]
        if model:
            for line in params.splitlines():
                parts = line.split(None, 1)
                if len(parts) == 2 and parts[0] in ("num_ctx", "temperature", "top_p", "top_k", "repeat_penalty", "num_batch"):
                    args.append("--%s=%s" % (parts[0], parts[1].strip()))
        return name, args
    if not container:
        # the run's own engine as the manifest recorded it at the swap (card 48): a recipe container that is not named like vllm
        # gave an empty name here, and after the hold ended the search found the production container and stamped its arguments
        rec_name, rec_args = recorded_args(manifest)
        if rec_args is not None:
            return rec_name or "recorded", rec_args
    name = container or subprocess.check_output("docker ps --format '{{.Names}}' | grep -i vllm | head -1", shell=True, text=True).strip()
    if not name:
        raise SystemExit("stamp: no engine container: pass --container, or stamp a run whose manifest records live.container_args")
    return name, json.loads(subprocess.check_output(["docker", "inspect", name, "--format", "{{json .Args}}"], text=True) or "[]")


def keep_alive(container="", model="", manifest=None):
    """The keep_alive of an Ollama MODEL (card 14), recorded beside the arguments and not in the stack hash: what the bench asked for
    when recipe_swap loaded the trial (manifest live.keep_alive), else what the server shows now. -1 is pinned; a model with an
    ordinary keep_alive only shows its remaining time here, so value stays None. None when the model is not loaded."""
    asked = ((manifest or {}).get("live") or {}).get("keep_alive")
    if asked:
        return asked
    try:
        if not container:
            return br.ollama_keep_alive(br.ollama_ps(br.engine_url("ollama")), model)
        for line in subprocess.check_output(["docker", "exec", container, "ollama", "ps"], text=True).splitlines()[1:]:
            if line.split() and br.ollama_name(line.split()[0]) == br.ollama_name(model):
                until = re.split(r"\s{2,}", line.strip())[-1]
                return {"value": -1 if until == "Forever" else None, "source": "ollama ps", "until": until}
    except Exception:  # noqa: BLE001 - the stamp is worth more than this field
        pass
    return None


def default_kwargs(args):
    kw = {}
    for i, x in enumerate(args):
        if x.startswith("--default-chat-template-kwargs="):
            kw = json.loads(x.split("=", 1)[1])
        elif x == "--default-chat-template-kwargs" and i + 1 < len(args):
            kw = json.loads(args[i + 1])
    return kw


def build(gw, name, args, manifest, kind="vllm"):
    g = gw["gateway"]
    samp = {k: g[k] for k in STANDARD_SAMPLING}
    kw = default_kwargs(args)
    mml = next((int(x.split("=")[1]) for x in args if x.startswith("--max-model-len=") or x.startswith("--num_ctx=")), None)
    engine = {"container": name, "kind": kind, "recipe_id": manifest.get("recipe_id"), "recipe_sha256": manifest.get("recipe_sha256"),
              "default_chat_template_kwargs": kw, "max_model_len": mml}
    if kind not in ("vllm", "api"):   # another engine is another stack: its runs are never comparable with the vllm standard (card 14)
        engine["args"] = args
        return {"gateway": g, "engine": engine, "agents": gw["agents"], "guard": gw["guard"], "stack_hash": digest([samp, gw["guard"], kw, kind]),
                "standard_hash": digest([STANDARD_SAMPLING, STANDARD_GUARD, {}])}
    return {"gateway": g, "engine": engine, "agents": gw["agents"], "guard": gw["guard"], "stack_hash": digest([samp, gw["guard"], kw]),
            "standard_hash": digest([STANDARD_SAMPLING, STANDARD_GUARD, {}])}


def bench_versions():
    """The bench standard and the tool profile hashes this run was measured with (card 25). Recorded beside the stack, not in its hash:
    the page already compares agent tasks only on equal profile hashes."""
    try:
        import standard, tool_profiles as tp
        return {"standard_version": standard.VERSION, "tool_profiles": {p: tp.Profile(p).record()["hash"] for p in tp.PROFILES}}
    except Exception:  # noqa: BLE001 - an older checkout without the modules: record nothing rather than fail the stamp
        return {}


def stack_hardware(manifest, kind):
    """The machine of this run (card 49), recorded beside the stack, not in its hash: the page filters on it (hardware toggle).
    The manifest's live block was probed when the engine started; stamp runs on the engine host, so it probes as a fallback."""
    if hw is None:
        return None
    found = hw.resolve(manifest=manifest)
    if found:
        return found
    return hw.api() if kind == "api" else hw.probe(kind, ((manifest.get("live") or {}).get("vllm_version") or (manifest.get("live") or {}).get("ollama_version")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src_label"); ap.add_argument("dest")
    ap.add_argument("--gw-json", default=br.stack_gw_json()); ap.add_argument("--results", default=br.results_dir())
    ap.add_argument("--engine-kind", default=br.engine_kind(), choices=["vllm", "ollama", "api"]); ap.add_argument("--container", default="", help="engine container name (default: the run's recorded engine from the manifest, else the vllm one; ollama: the HTTP API at BENCH_OLLAMA_URL, else docker exec into ollama)")
    ap.add_argument("--model", default="", help="ollama: the model whose parameters go into the stack")
    a = ap.parse_args()
    os.makedirs(a.dest, exist_ok=True)
    for f in ("manifest.json", "recipe.json"):
        if os.path.exists(os.path.join(a.results, a.src_label, f)):
            shutil.copy(os.path.join(a.results, a.src_label, f), a.dest)
    man = json.load(open(os.path.join(a.dest, "manifest.json"))) if os.path.exists(os.path.join(a.dest, "manifest.json")) else {}
    name, args = engine_args(a.engine_kind, a.container, a.model, man)
    out = build(json.load(open(a.gw_json)), name, args, man, a.engine_kind)
    keep = keep_alive(a.container, a.model, man) if a.engine_kind == "ollama" else None
    if keep:
        out["engine"]["keep_alive"] = keep
    out["bench"] = bench_versions()
    hwb = stack_hardware(man, a.engine_kind)
    if hwb:
        out["hardware"] = hwb
    json.dump(out, open(os.path.join(a.dest, "stack.json"), "w"), indent=1)
    print(a.dest, "stack_hash", out["stack_hash"], "standard", out["standard_hash"], "comparable" if out["stack_hash"] == out["standard_hash"] else "NOT comparable", out["engine"]["default_chat_template_kwargs"])


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""stamp.py SRC_LABEL DEST_DIR [--gw-json PATH]  (run on the engine host, card 1114)

Copies manifest.json and recipe.json of the recipe_swap run SRC_LABEL into DEST_DIR and writes stack.json: the gateway half
(from stack_gateway.py) merged with the engine half (the live container arguments: default chat template kwargs, max model
length). stack_hash covers what changes behaviour (gateway sampling, guard, engine default kwargs); standard_hash is the hash
of the standard stack, so a run whose two hashes differ is not comparable (for example the low reasoning effort variant).
Paths: --gw-json and --results, else BENCH_STACK_GW_JSON and BENCH_RESULTS_DIR, else ~/stack-gw.json and ~/bench-results. Never writes keys."""
import argparse, hashlib, json, os, shutil, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402

STANDARD_SAMPLING = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "max_tokens": 32768, "drop_params": ["reasoning_effort"]}
STANDARD_GUARD = "loop_breaker"


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:12]


def engine_args():
    name = subprocess.check_output("docker ps --format '{{.Names}}' | grep -i vllm | head -1", shell=True, text=True).strip()
    return name, json.loads(subprocess.check_output(["docker", "inspect", name, "--format", "{{json .Args}}"], text=True) or "[]")


def default_kwargs(args):
    kw = {}
    for i, x in enumerate(args):
        if x.startswith("--default-chat-template-kwargs="):
            kw = json.loads(x.split("=", 1)[1])
        elif x == "--default-chat-template-kwargs" and i + 1 < len(args):
            kw = json.loads(args[i + 1])
    return kw


def build(gw, name, args, manifest):
    g = gw["gateway"]
    samp = {k: g[k] for k in STANDARD_SAMPLING}
    kw = default_kwargs(args)
    mml = next((int(x.split("=")[1]) for x in args if x.startswith("--max-model-len=")), None)
    engine = {"container": name, "recipe_id": manifest.get("recipe_id"), "recipe_sha256": manifest.get("recipe_sha256"), "default_chat_template_kwargs": kw, "max_model_len": mml}
    return {"gateway": g, "engine": engine, "agents": gw["agents"], "guard": gw["guard"], "stack_hash": digest([samp, gw["guard"], kw]),
            "standard_hash": digest([STANDARD_SAMPLING, STANDARD_GUARD, {}])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src_label"); ap.add_argument("dest")
    ap.add_argument("--gw-json", default=br.stack_gw_json()); ap.add_argument("--results", default=br.results_dir())
    a = ap.parse_args()
    os.makedirs(a.dest, exist_ok=True)
    for f in ("manifest.json", "recipe.json"):
        if os.path.exists(os.path.join(a.results, a.src_label, f)):
            shutil.copy(os.path.join(a.results, a.src_label, f), a.dest)
    man = json.load(open(os.path.join(a.dest, "manifest.json"))) if os.path.exists(os.path.join(a.dest, "manifest.json")) else {}
    name, args = engine_args()
    out = build(json.load(open(a.gw_json)), name, args, man)
    json.dump(out, open(os.path.join(a.dest, "stack.json"), "w"), indent=1)
    print(a.dest, "stack_hash", out["stack_hash"], "standard", out["standard_hash"], "comparable" if out["stack_hash"] == out["standard_hash"] else "NOT comparable", out["engine"]["default_chat_template_kwargs"])


if __name__ == "__main__":
    main()

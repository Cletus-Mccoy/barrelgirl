#!/usr/bin/env python3
"""weights.py RESULTS_DIR [--ollama URL] [--refresh]  (card 14, owner 2026-12-07: the chart sizes each model by its weight in GB;
barrelgirl card 43, owner 2026-12-12: every model's size is filled in automatically, so it lands in the right lane)

Writes RESULTS_DIR/weights.json: {model key: {"gb": weight files in GB, "src": where the GB come from, "params": total parameters in
billions, "params_src": where they come from}} for every model the results know. A model named by a Hugging Face repo id (org/name)
gets the summed size of its .safetensors files from the Hub API, which is what the engine loads; an Ollama model gets the size Ollama
reports for it (--ollama, the server's base URL, default BENCH_OLLAMA_URL). Parameters, in order: the count Ollama reports for the
model, else the size in the model name (27B, 35B-A3B, qwen3:8b), else the Hub's safetensors parameter counts summed over the dtypes
(the Hub's own total under-counts packed 4-bit weights), else bench_atlas.KNOWN_PARAMS. Hosted API models have no weights here and are
left out. Known values, hand-added keys (lane, params) included, are kept unless --refresh; a missing one is filled in. No keys are
needed or sent. history.py runs fill() before every page build, so a new model is sized without a manual step.
"""
import argparse, json, os, re, sys, urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_ui as ui  # noqa: E402
import history  # noqa: E402


def get_json(url, timeout=30):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "barrelgirl-weights"}), timeout=timeout) as f:
        return json.loads(f.read())


def hf_info(repo, timeout=30):
    """{"gb", "src", "params"} of a Hub repo (params None when the Hub has no safetensors counts), or None when unreachable or
    without .safetensors files."""
    try:
        d = get_json("https://huggingface.co/api/models/%s?blobs=true" % repo, timeout)
    except Exception:
        return None
    total = sum(s.get("size") or 0 for s in d.get("siblings", []) if s.get("rfilename", "").endswith(".safetensors"))
    if not total:
        return None
    counts = (d.get("safetensors") or {}).get("parameters") or {}
    n = sum(v for v in counts.values() if isinstance(v, (int, float)))
    return {"gb": round(total / 1e9, 1), "src": "hf %s@%s" % (repo, (d.get("sha") or "")[:8]),
            "params": round(n / 1e9, 1) if n else None}


def hf_weights(repo):
    """(GB, source) of the .safetensors files of a Hub repo, or None."""
    got = hf_info(repo)
    return (got["gb"], got["src"]) if got else None


def parse_param_size(text):
    """Billions from Ollama's parameter_size ('8.2B', '999.89M', '1.5T'), or None."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMBT])\s*", str(text or ""), re.I)
    if not m:
        return None
    return round(float(m.group(1)) * {"K": 1e-6, "M": 1e-3, "B": 1.0, "T": 1e3}[m.group(2).upper()], 2)


def ollama_models(base, timeout=30):
    """{cleaned model name: {"gb", "params"}} from the Ollama server's model list (params from details.parameter_size, or None)."""
    try:
        tags = get_json(base.rstrip("/") + "/api/tags", timeout).get("models", [])
    except Exception:
        return {}
    return {ui.clean_name(t["name"]): {"gb": round(t.get("size", 0) / 1e9, 1) if t.get("size") else None,
                                       "params": parse_param_size((t.get("details") or {}).get("parameter_size"))}
            for t in tags if t.get("name")}


def ollama_sizes(base):
    """{cleaned model name: GB} from the Ollama server's model list."""
    return {k: v["gb"] for k, v in ollama_models(base).items() if v["gb"]}


def name_params(name):
    """(billions, source) from the model name or bench_atlas.KNOWN_PARAMS, or None."""
    import bench_atlas  # the page's own parser, so the lane and the chart read a name the same way
    p = bench_atlas.model_params(name)
    return (p["total"], p["src"]) if p else None


def fill(root, ollama="", refresh=False, timeout=30, quiet=False, runs=None):
    """Bring RESULTS_DIR/weights.json up to date: GB and parameters for every model that lacks them. Returns the entries.
    runs: history.load_runs(root) when the caller already has them."""
    root = Path(root); out = root / "weights.json"
    known = {}
    if not refresh and out.exists():
        try:
            known = json.loads(out.read_text())
        except ValueError:
            known = {}
    before = json.dumps(known, sort_keys=True)
    models = ui.build_models(runs if runs is not None else history.load_runs(root), history)
    oll = ollama_models(ollama, timeout) if ollama else {}
    for key, m in (models.items() if isinstance(models, dict) else ((x.key, x) for x in models)):
        if key.startswith("claude"):
            continue
        e = dict(known.get(key) or {})
        have_gb, have_params = isinstance(e.get("gb"), (int, float)), isinstance(e.get("params"), (int, float))
        if have_gb and have_params:
            continue
        name = m.display or key
        o = oll.get(ui.clean_name(name)) or oll.get(ui.clean_name(key)) or {}
        hf = hf_info(name, timeout) if "/" in name and not o else None
        if not have_gb:
            if hf:
                e["gb"], e["src"] = hf["gb"], hf["src"]
            elif o.get("gb"):
                e["gb"], e["src"] = o["gb"], "ollama"
        if not have_params:
            got = (o["params"], "ollama") if o.get("params") else name_params(name)
            if not got and hf and hf.get("params"):
                got = (hf["params"], "hf safetensors")
            if got:
                e["params"], e["params_src"] = got
        if e:
            known[key] = e
            if not quiet:
                print("%-45s %6s GB  %6s B  %s / %s" % (key, e.get("gb", "-"), e.get("params", "-"), e.get("src", "-"), e.get("params_src", "-")))
    if json.dumps(known, sort_keys=True) != before or not out.exists():
        tmp = out.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(known, indent=1, sort_keys=True))
        os.replace(tmp, out)
    return known


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("results"); ap.add_argument("--ollama", default=os.environ.get("BENCH_OLLAMA_URL", ""), help="Ollama base URL (default BENCH_OLLAMA_URL)"); ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args(argv)
    known = fill(a.results, a.ollama, a.refresh)
    print("weights: %d models -> %s" % (len(known), Path(a.results) / "weights.json"))


if __name__ == "__main__":
    main()

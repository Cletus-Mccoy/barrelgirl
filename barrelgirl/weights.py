#!/usr/bin/env python3
"""weights.py RESULTS_DIR [--ollama URL] [--refresh]  (card 14, owner 2026-12-07: the chart sizes each model by its weight in GB)

Writes RESULTS_DIR/weights.json: {model key: {"gb": weight files in GB, "src": where the number comes from}} for every model the
results know. A model named by a Hugging Face repo id (org/name) gets the summed size of its .safetensors files from the Hub API,
which is what the engine loads; an Ollama model gets the size Ollama reports for it (--ollama, the server's base URL, default BENCH_OLLAMA_URL). Hosted API
models have no weights here and are left out. Known entries are kept unless --refresh. No keys are needed or sent.
"""
import argparse, json, os, sys, urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_ui as ui  # noqa: E402
import history  # noqa: E402


def get_json(url, timeout=30):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "barrelgirl-weights"}), timeout=timeout) as f:
        return json.loads(f.read())


def hf_weights(repo):
    """(GB, source) of the .safetensors files of a Hub repo, or None."""
    try:
        d = get_json("https://huggingface.co/api/models/%s?blobs=true" % repo)
    except Exception:
        return None
    total = sum(s.get("size") or 0 for s in d.get("siblings", []) if s.get("rfilename", "").endswith(".safetensors"))
    return (round(total / 1e9, 1), "hf %s@%s" % (repo, (d.get("sha") or "")[:8])) if total else None


def ollama_sizes(base):
    """{cleaned model name: GB} from the Ollama server's model list."""
    try:
        tags = get_json(base.rstrip("/") + "/api/tags").get("models", [])
    except Exception:
        return {}
    return {ui.clean_name(t["name"]): round(t.get("size", 0) / 1e9, 1) for t in tags if t.get("size")}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("results"); ap.add_argument("--ollama", default=os.environ.get("BENCH_OLLAMA_URL", ""), help="Ollama base URL (default BENCH_OLLAMA_URL)"); ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.results); out = root / "weights.json"
    known = {} if a.refresh or not out.exists() else json.loads(out.read_text())
    models = ui.build_models(history.load_runs(root), history)
    oll = ollama_sizes(a.ollama) if a.ollama else {}
    for key, m in (models.items() if isinstance(models, dict) else ((x.key, x) for x in models)):
        if key in known or key.startswith("claude"):
            continue
        name = m.display or key
        got = hf_weights(name) if "/" in name else None
        if not got and ui.clean_name(name) in oll:
            got = (oll[ui.clean_name(name)], "ollama")
        if got:
            known[key] = {"gb": got[0], "src": got[1]}
            print("%-45s %6.1f GB  %s" % (key, got[0], got[1]))
    out.write_text(json.dumps(known, indent=1, sort_keys=True))
    print("weights: %d models -> %s" % (len(known), out))


if __name__ == "__main__":
    main()

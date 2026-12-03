#!/usr/bin/env python3
"""stack_gateway.py [--config PATH] [--out PATH]  (run on the gateway host, card 1114)

Writes the gateway and agent half of the stack snapshot: the effective sampling of the `chat` route of the rendered LiteLLM
config (temperature, top_p, top_k, max_tokens, dropped parameters), a hash of that file, whether it still matches the standard,
and the image ids of the agent containers. Copy the output to the engine host (default ~/stack-gw.json) where stamp.py
merges it with the engine half. The config path is --config, else BENCH_GATEWAY_CONFIG, else discovery. Never reads or writes keys."""
import argparse, hashlib, json, os, re, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402

STANDARD = (0.6, 0.95, 20, 32768)   # temperature, top_p, top_k, max_tokens of vars/model_config.yml (chat role)


def route(text, name):
    m = re.search(r'- model_name: "%s"\n(.*?)(?=\n  - model_name:|\Z)' % re.escape(name), text, re.S)
    b = m.group(1) if m else ""
    g = lambda k: (re.search(r"\n\s+%s: (.+)" % k, b) or [None, None])[1]
    top_k = re.search(r'"top_k": (\d+)', b)
    return {"route": name, "model": (g("model") or "").strip('"'), "temperature": float(g("temperature") or 0), "top_p": float(g("top_p") or 0),
            "top_k": int(top_k.group(1)) if top_k else None, "max_tokens": int(g("max_tokens") or 0),
            "drop_params": re.findall(r'"([a-z_]+)"', g("additional_drop_params") or "")}


def image_id(container):
    try:
        return subprocess.check_output(["docker", "inspect", "-f", "{{.Image}}", container], text=True, stderr=subprocess.DEVNULL).strip()[:19]
    except (OSError, subprocess.CalledProcessError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=br.gateway_config())
    ap.add_argument("--out", default="/tmp/stack-gw.json")
    ap.add_argument("--agents", default="agent-zero,hermes,openclaw", help="agent container names")
    a = ap.parse_args()
    text = open(a.config).read()
    chat = route(text, "chat")
    standard = (chat["temperature"], chat["top_p"], chat["top_k"], chat["max_tokens"]) == STANDARD
    agents = {n: {"image_id": image_id(n)} for n in a.agents.split(",") if n}
    out = {"gateway": dict(chat, config_sha256=hashlib.sha256(text.encode()).hexdigest(), differs_from_git=not standard), "agents": agents, "guard": "loop_breaker"}
    json.dump(out, open(a.out, "w"), indent=1)
    print(json.dumps(out["gateway"]))


if __name__ == "__main__":
    main()

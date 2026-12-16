#!/usr/bin/env python3
"""Record the settings a benchmark run happened under, so runs can be compared by setting.

Usage: capture_settings.py <run-dir> <settings-config.json>
Reads what the engine, the gateway and the agents on this host are configured with and
stores it under "settings" in <run-dir>/meta.json. Every source is best effort: an
unreachable engine or an unreadable file is recorded as such and never fails the run.
Secrets are dropped by key name; nothing here is read from a command line.

Also importable: engine_snapshot() gives the engine's own view (cache config, prefix cache
and speculative decoding counters) for before/after comparisons, plus model_map: the full model
name and engine each served id declares in /v1/models (a router such as llama-swap serves short
ids; the page resolves them through this map).
"""
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

SECRET_KEY = re.compile(r"key|token|secret|password|authorization|credential", re.I)
LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')
SAMPLE = re.compile(r"^([a-zA-Z_:][\w:]*)(\{.*\})?\s+(\S+)$")
COUNTERS = {
    "vllm:prefix_cache_queries_total": "prefix_cache_queries",
    "vllm:prefix_cache_hits_total": "prefix_cache_hits",
    "vllm:spec_decode_num_drafts_total": "spec_drafts",
    "vllm:spec_decode_num_draft_tokens_total": "spec_draft_tokens",
    "vllm:spec_decode_num_accepted_tokens_total": "spec_accepted_tokens",
    "vllm:prompt_tokens_total": "prompt_tokens",
    "vllm:generation_tokens_total": "generation_tokens",
}
HERMES_KEYS = re.compile(r"tool_search|context_length|max_tokens|temperature|top_p|compress|threshold|"
                         r"^\s*(model|default|provider|base_url)\s*:", re.I)


def http_get(url, key="", timeout=8):
    req = urllib.request.Request(url)
    if key:
        req.add_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - a missing source is data, not an error
        return None


def parse_prom(text):
    out = {}
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        m = SAMPLE.match(line.strip())
        if not m:
            continue
        labels = dict(LABEL.findall(m.group(2) or ""))
        try:
            value = float(m.group(3))
        except ValueError:
            continue
        out.setdefault(m.group(1), []).append((labels, value))
    return out


def scrub(obj):
    """Drop every key that looks like a secret, recursively."""
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if not SECRET_KEY.search(str(k))}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    return obj


def declared(entry):
    """{model, engine} a /v1/models entry declares about itself, or {}.

    One rule for every server: meta.model and meta.engine. llama-swap nests all of a model's configured metadata under
    meta.llamaswap (it cannot write top-level meta keys), so the same two keys are read there when meta has none."""
    meta = entry.get("meta") if isinstance(entry, dict) else None
    if not isinstance(meta, dict):
        return {}
    nested = meta.get("llamaswap") if isinstance(meta.get("llamaswap"), dict) else {}
    out = {}
    for k in ("model", "engine"):
        v = meta.get(k) or nested.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()
    return out


def served_map(text):
    """served id -> {model, engine} for every /v1/models entry that declares either; {} when none do (a plain engine)."""
    try:
        data = json.loads(text or "").get("data") or []
    except (ValueError, AttributeError):
        return {}
    out = {}
    for entry in data if isinstance(data, list) else []:
        d = declared(entry)
        if d and isinstance(entry.get("id"), str):
            out[entry["id"]] = d
    return dict(sorted(out.items()))


def engine_snapshot(url, key=""):
    """The engine's own view: version, uptime, *_config_info labels, counters and derived rates."""
    if not url:
        return {"error": "no engine url configured"}
    base = url.rstrip("/")
    out = {"url": base, "taken": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    version = http_get(base + "/version")
    if version:
        try:
            out["version"] = json.loads(version).get("version", "")
        except ValueError:
            pass
    models = http_get(base + "/v1/models", key)
    model_map = served_map(models)
    if model_map:
        out["model_map"] = model_map
    if models and key:
        try:
            first = json.loads(models).get("data", [{}])[0]
            out["max_model_len"] = first.get("max_model_len")
            # root is the real weights id; id is the served name, which a swap may set to another
            # model's name so the gateway keeps routing to it (a trial must not be recorded as it)
            out["model_id"] = first.get("root") or first.get("id", "")
            out["served_name"] = first.get("id", "")
        except (ValueError, IndexError):
            pass
    text = http_get(base + "/metrics")
    if text is None:
        out["error"] = "metrics unreachable"
        return out
    prom = parse_prom(text)
    start = prom.get("process_start_time_seconds")
    if start:
        out["uptime_s"] = round(time.time() - start[0][1])
    for name, samples in prom.items():
        if name.endswith("_config_info") and samples:
            out[name.replace("vllm:", "")] = {k: v for k, v in samples[0][0].items()
                                                if k != "engine" and v not in ("None", "[]")}
    for name, short in COUNTERS.items():
        if name in prom:
            out[short] = round(sum(v for _, v in prom[name]))
            model = prom[name][0][0].get("model_name")
            if model:
                out["served_model"] = model
    queries, hits = out.get("prefix_cache_queries"), out.get("prefix_cache_hits")
    if queries:
        out["prefix_hit_rate"] = round(hits / queries, 4)
    drafted, accepted = out.get("spec_draft_tokens"), out.get("spec_accepted_tokens")
    out["speculative_decoding"] = "spec_drafts" in out
    if drafted:
        out["spec_accept_rate"] = round(accepted / drafted, 4)
    return out


def gateway_snapshot(url, key):
    out = {"url": url.rstrip("/")}
    info = http_get(out["url"] + "/model/info", key)
    if info is None:
        out["error"] = "model/info unreachable"
        return out
    try:
        data = json.loads(info).get("data", [])
    except ValueError:
        out["error"] = "model/info not json"
        return out
    models = {}
    for item in data:
        name = item.get("model_name")
        if not name:
            continue
        params = scrub(item.get("litellm_params", {}))
        models[name] = {k: params[k] for k in sorted(params)}
    out["models"] = dict(sorted(models.items()))
    ready = http_get(out["url"] + "/health/readiness")
    if ready:
        try:
            out["litellm_version"] = json.loads(ready).get("litellm_version", "")
        except ValueError:
            pass
    return out


def agent_zero(root):
    preset = Path(root) / "usr/plugins/_model_config/presets.yaml"
    out = {}
    try:
        lines = preset.read_text().splitlines()
    except OSError as exc:
        return {"error": f"presets unreadable: {exc.__class__.__name__}"}
    block, in_chat, in_kwargs = {}, False, False
    for line in lines:
        if re.match(r"^  chat:\s*$", line):
            in_chat = True
            continue
        if in_chat and re.match(r"^  \w", line):
            break
        if not in_chat or not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r"^    (\w+):\s*(.*)$", line)
        if m:
            in_kwargs = m.group(1) == "kwargs"
            if not in_kwargs and not SECRET_KEY.search(m.group(1)):
                block[m.group(1)] = m.group(2).strip('"')
            elif in_kwargs:
                block.setdefault("kwargs", {})
            continue
        m = re.match(r"^      (\w+):\s*(.*)$", line)
        if m and in_kwargs:
            block["kwargs"][m.group(1)] = m.group(2)
    out["chat"] = block
    plugins = Path(root) / "usr/plugins"
    try:
        out["user_plugins"] = sorted(p.name for p in plugins.iterdir() if p.is_dir())
    except OSError:
        pass
    return out


def openclaw(root):
    try:
        cfg = json.loads((Path(root) / "config/openclaw.json").read_text())
    except (OSError, ValueError) as exc:
        return {"error": f"openclaw.json unreadable: {exc.__class__.__name__}"}
    out = {"version": cfg.get("meta", {}).get("lastTouchedVersion", ""),
           "tool_search": cfg.get("tools", {}).get("toolSearch", "unset"),
           "primary_model": cfg.get("agents", {}).get("defaults", {}).get("model", {}).get("primary", ""),
           "compaction": cfg.get("agents", {}).get("defaults", {}).get("compaction", {})}
    models = {}
    for prov in cfg.get("models", {}).get("providers", {}).values():
        for m in prov.get("models", []):
            models[m.get("id", "?")] = m.get("contextWindow", "")
    out["context_windows"] = models
    servers = {}
    for name, srv in cfg.get("mcp", {}).get("servers", {}).items():
        servers[name] = re.sub(r"[?#].*$", "", str(srv.get("url", "")))
    out["mcp_servers"] = servers
    out["skills_disabled"] = sorted(k for k, v in cfg.get("skills", {}).get("entries", {}).items()
                                    if v.get("enabled") is False)
    return out


def hermes(root):
    try:
        lines = (Path(root) / "data/config.yaml").read_text().splitlines()
    except OSError as exc:
        return {"error": f"config.yaml unreadable: {exc.__class__.__name__}"}
    keep = [ln.rstrip() for ln in lines
            if ln.strip() and not ln.lstrip().startswith("#") and HERMES_KEYS.search(ln)
            and not SECRET_KEY.search(ln)]
    return {"config_lines": keep[:40]}


AGENTS = {"agent-zero": agent_zero, "openclaw": openclaw, "hermes": hermes}


def read_key(path):
    try:
        return Path(path).read_text().strip() if path else ""
    except OSError:
        return ""


def snapshot(cfg):
    out = {"captured": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "engine": engine_snapshot(cfg.get("engine_url", ""), read_key(cfg.get("engine_key_file")))}
    key = read_key(cfg.get("gateway_key_file"))
    if cfg.get("gateway_url"):
        out["gateway"] = gateway_snapshot(cfg["gateway_url"], key)
    agents = {}
    for name, root in (cfg.get("agents") or {}).items():
        reader = AGENTS.get(name)
        if reader:
            try:
                agents[name] = reader(root)
            except Exception as exc:  # noqa: BLE001
                agents[name] = {"error": exc.__class__.__name__}
    out["agents"] = agents
    return out


def main():
    run_dir, cfg_path = Path(sys.argv[1]), Path(sys.argv[2])
    cfg = json.loads(cfg_path.read_text())
    meta_file = run_dir / "meta.json"
    try:
        meta = json.loads(meta_file.read_text())
    except (OSError, ValueError):
        meta = {}
    meta["settings"] = snapshot(cfg)
    meta_file.write_text(json.dumps(meta, indent=1))
    eng = meta["settings"]["engine"]
    print(f"capture_settings: engine {eng.get('served_model', eng.get('error', '?'))}, "
          f"gateway {'ok' if 'models' in meta['settings'].get('gateway', {}) else 'n/a'}, "
          f"agents {','.join(meta['settings']['agents']) or 'none'}")


if __name__ == "__main__":
    main()

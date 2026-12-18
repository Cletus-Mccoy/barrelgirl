#!/usr/bin/env python3
"""Export production reliability per model from the LiteLLM usage database.

Writes reliability.json next to the benchmark result folders so the bench UI can show a
Production column and knows which model serves production (card 1115). Counts and timings only: no prompts, no responses, no keys.

Each call is credited to a model in this order: a declared attribution window that covers it (a model
name for a time range, kept for variants the gateway cannot tell apart, such as an effort setting), else
the model the gateway recorded as served (LiteLLM_SpendLogs.model, provider prefix dropped), else the model
served by the call before it (router failures record only the alias), else default_model. Requests made by
the master key (alias "-") are left out (benchmark sweeps, admin), and so are the exclude windows: the ones
declared in CONFIG plus one per benchmark result folder next to OUT, because agent benches go through the
consumer keys and swap the engine to other models for hours. A bench folder's window runs from its name
stamp to its last file written within max_run_hours (default 12) of that stamp, plus two minutes: files
written later come from re-scoring and do not extend the run (card 50).

The production model is the open attribution window if one covers now, else the model of the newest call.

usage_export.py CONFIG.json OUT.json
CONFIG: {"container": "litellm-db", "route": "chat", "default_model": "<slug>",
         "windows": [{"from": ISO, "to": ISO, "model": "<slug>", "note": str}],
         "exclude": [{"from": ISO, "to": ISO, "note": str}],
         "runaway_tokens": 32000, "recent_days": 21, "max_run_hours": 12}
"""
import csv
import io
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

BUCKETS = (("<20k", 0, 20000), ("20-80k", 20000, 80000), ("80k+", 80000, 10**12))
SQL = """COPY (
  SELECT to_char("startTime" AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'), COALESCE(model_group, ''), status,
         COALESCE(prompt_tokens, 0), COALESCE(completion_tokens, 0), COALESCE(request_duration_ms, 0),
         COALESCE(metadata::jsonb ->> 'user_api_key_alias', '-'),
         COALESCE(metadata::jsonb -> 'error_information' ->> 'error_code', ''), COALESCE(model, '')
  FROM "LiteLLM_SpendLogs" WHERE model_group = %s ORDER BY "startTime"
) TO STDOUT WITH CSV"""


def parse_time(text):
    when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


OUTAGE_SLOT_SECONDS = 600
OUTAGE_MIN_REQUESTS = 5
OUTAGE_FAILED_SHARE = 0.9


def outage_slots(calls):
    """Slots of OUTAGE_SLOT_SECONDS in which nearly every call failed with a 5xx: the engine was down (a model
    swap, a restart, a deploy), which is availability, not model behaviour. calls: (when, status, is_5xx, ...)."""
    per = {}
    for c in calls:
        slot = int(c[0].timestamp()) // OUTAGE_SLOT_SECONDS
        n, f = per.get(slot, (0, 0))
        per[slot] = (n + 1, f + (1 if c[1] == "failure" and c[2] else 0))
    return {s for s, (n, f) in per.items() if n >= OUTAGE_MIN_REQUESTS and f >= OUTAGE_FAILED_SHARE * n}


STAMP = re.compile(r"^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})")
SETTLE_SECONDS = 120
MAX_RUN_HOURS = 12


def auto_exclude(results_dir, max_run_hours=MAX_RUN_HOURS):
    """One exclude window per benchmark run folder: its name stamp (local time of this host, like the folder
    names history.py makes) to the newest file inside it plus SETTLE_SECONDS. Only files written within
    max_run_hours of the stamp count: a later re-scoring rewrites results and keeps the old ones as .orig, and
    must not stretch the window over weeks of production traffic. Folders without such files are skipped."""
    out = []
    try:
        names = sorted(os.listdir(results_dir))
    except OSError:
        return out
    for name in names:
        m = STAMP.match(name)
        path = os.path.join(results_dir, name)
        if not m or not os.path.isdir(path):
            continue
        start = datetime(*(int(x) for x in m.groups())).astimezone()
        limit = start.timestamp() + max_run_hours * 3600
        newest = 0.0
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    mtime = os.stat(os.path.join(root, f)).st_mtime
                except OSError:
                    continue
                if mtime <= limit:
                    newest = max(newest, mtime)
        if not newest:
            continue
        end = datetime.fromtimestamp(newest, timezone.utc) + timedelta(seconds=SETTLE_SECONDS)
        if end < start:
            continue
        out.append({"from": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "to": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "note": "bench run " + name})
    return out


def _inside(when, spans):
    return any(parse_time(s["from"]) <= when < parse_time(s["to"]) for s in spans)


def window_model(when, cfg):
    for window in cfg.get("windows", []):
        if parse_time(window["from"]) <= when < parse_time(window["to"]):
            return window["model"]
    return None


def attribute(when, cfg):
    return window_model(when, cfg) or cfg["default_model"]


# LiteLLM prefixes the served model with its provider route ("hosted_vllm/Inferact/Qwen3.8-27B-NVFP4").
PROVIDERS = {"hosted_vllm", "vllm", "openai", "lm_studio", "ollama", "ollama_chat", "litellm_proxy", "openrouter",
             "anthropic", "deepseek", "gemini", "groq", "together_ai", "fireworks_ai", "huggingface"}


def served_key(model, route=""):
    """The bench page's key for the model the gateway recorded, or "" when the row names no real model (a router
    failure records the route alias). Same slug as bench_ui.slug, so the keys match the page's entity ids."""
    name = str(model or "").strip()
    head, _, rest = name.partition("/")
    if rest and head in PROVIDERS:
        name = rest
    if name.endswith(":latest"):
        name = name[: -len(":latest")]
    if not name or name == route:
        return ""
    return re.sub(r"[^a-z0-9.]+", "-", name.lower().replace("/", "_")).strip("-")


def attributed(rows, cfg):
    """(model key, call) for every row that counts as production, in time order. call: (when, status, is_5xx,
    prompt, completion, seconds). rows may carry the served model as a ninth field (older callers pass eight)."""
    route = str(cfg.get("route", "chat"))
    last_served = ""
    out = []
    for r in sorted(rows, key=lambda r: r[0]):
        iso, _group, status, prompt, completion, ms, alias, code = r[:8]
        when = parse_time(iso)
        served = served_key(r[8], route) if len(r) > 8 else ""
        last_served = served or last_served
        if alias == "-" or _inside(when, cfg.get("exclude", [])):
            continue
        model = window_model(when, cfg) or served or last_served or cfg["default_model"]
        is_5xx = str(code).isdigit() and int(code) >= 500
        out.append((model, (when, status, is_5xx, int(prompt), int(completion), int(ms) / 1000.0)))
    return out


def production(calls, cfg, now):
    """The open window if one covers now, else the model of the newest production call, else default_model."""
    return window_model(now, cfg) or (calls[-1][0] if calls else cfg["default_model"])


def p95(values):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]


def _stats(rows, runaway_at):
    """rows: (when, status, is_5xx, prompt, completion, seconds). Counts over one set of calls."""
    m = {"since": min(r[0] for r in rows).strftime("%Y-%m-%dT%H:%M:%SZ"), "requests": len(rows), "failed_5xx": 0,
         "failed_other": 0, "ok": 0, "runaway": 0, "dur": [], "buckets": {b[0]: [0, 0] for b in BUCKETS}}
    for _when, status, is_5xx, prompt, completion, seconds in rows:
        if status == "failure":
            m["failed_5xx" if is_5xx else "failed_other"] += 1
            continue
        m["ok"] += 1
        m["dur"].append(seconds)
        big = completion >= runaway_at
        m["runaway"] += big
        for label, low, high in BUCKETS:
            if low <= prompt < high:
                m["buckets"][label][0] += 1
                m["buckets"][label][1] += big
    pct = lambda n, d: round(100.0 * n / d, 2) if d else 0.0  # noqa: E731
    return {"since": m["since"], "requests": m["requests"], "failed_5xx": m["failed_5xx"], "failed_other": m["failed_other"],
            "failed_pct": pct(m["failed_5xx"], m["requests"]), "ok": m["ok"], "runaway": m["runaway"],
            "runaway_pct": pct(m["runaway"], m["ok"]), "p95_s": round(p95(m["dur"]), 1) if m["dur"] else None,
            "buckets": [{"label": k, "ok": v[0], "runaway": v[1]} for k, v in m["buckets"].items()]}


def aggregate(rows, cfg):
    """rows: (iso time, model_group, status, prompt, completion, duration_ms, key alias, error code[, served model])."""
    return aggregate_calls(attributed(rows, cfg), cfg)


def aggregate_calls(calls, cfg):
    """calls: (model key, call) pairs from attributed().

    Per model the headline figures cover the trailing recent_days of that model's own serving time (default 21),
    with the engine-down slots (see outage_slots) left out and reported under "outage"; all_time keeps the whole
    record and its own outage count."""
    runaway_at = cfg.get("runaway_tokens", 32000)
    recent_days = int(cfg.get("recent_days", 21))
    per_model = {}
    for model, call in calls:
        per_model.setdefault(model, []).append(call)
    down = outage_slots([c for calls in per_model.values() for c in calls])
    out = {}
    for model, calls in sorted(per_model.items()):
        up = [c for c in calls if int(c[0].timestamp()) // OUTAGE_SLOT_SECONDS not in down]
        gone = len(calls) - len(up)
        slots = {int(c[0].timestamp()) // OUTAGE_SLOT_SECONDS for c in calls} & down
        if not up:
            continue
        last = max(c[0] for c in up)
        recent = [c for c in up if (last - c[0]).total_seconds() <= recent_days * 86400]
        rslots = {int(c[0].timestamp()) // OUTAGE_SLOT_SECONDS for c in calls if (last - c[0]).total_seconds() <= recent_days * 86400} & down
        entry = _stats(recent, runaway_at)
        entry["recent_days"] = recent_days
        entry["outage"] = {"minutes": len(rslots) * OUTAGE_SLOT_SECONDS // 60, "requests": sum(1 for c in calls if int(c[0].timestamp()) // OUTAGE_SLOT_SECONDS in rslots)}
        entry["all_time"] = _stats(calls, runaway_at)
        entry["all_time"]["outage"] = {"minutes": len(slots) * OUTAGE_SLOT_SECONDS // 60, "requests": gone}
        out[model] = entry
    return out


def fetch(cfg):
    quoted = "'" + str(cfg["route"]).replace("'", "''") + "'"
    cmd = ["docker", "exec", "-i", cfg.get("container", "litellm-db"), "sh", "-c",
           'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -v ON_ERROR_STOP=1']
    done = subprocess.run(cmd, input=SQL % quoted, capture_output=True, text=True, timeout=300)
    if done.returncode != 0:
        raise SystemExit("usage export: psql failed: " + done.stderr.strip()[-300:])
    return list(csv.reader(io.StringIO(done.stdout)))


def main(argv):
    if len(argv) != 3:
        raise SystemExit(__doc__)
    cfg = json.load(open(argv[1]))
    auto = auto_exclude(cfg.get("results_dir") or os.path.dirname(os.path.abspath(argv[2])),
                        float(cfg.get("max_run_hours", MAX_RUN_HOURS)))
    cfg["exclude"] = list(cfg.get("exclude", [])) + auto
    now = datetime.now(timezone.utc)
    calls = attributed(fetch(cfg), cfg)
    report = {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "excluded_bench_runs": len(auto),
              # The model serving production right now. The bench UI uses it as the base every other model is
              # compared against.
              "production": production(calls, cfg, now),
              "windows": cfg.get("windows", []), "models": aggregate_calls(calls, cfg)}
    tmp = argv[2] + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(report, handle, indent=1)
    os.replace(tmp, argv[2])
    print("usage export: %d models, %d bench runs excluded -> %s" % (len(report["models"]), len(auto), argv[2]))


if __name__ == "__main__":
    main(sys.argv)

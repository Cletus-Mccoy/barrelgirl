#!/usr/bin/env python3
"""Export production reliability per model from the LiteLLM usage database.

Writes reliability.json next to the benchmark result folders so the bench UI can show a
Production column and knows which model serves production (card 1115). Counts and timings only: no prompts, no responses, no keys.

The gateway alias hides which engine served a call, so the site declares attribution windows
(a model name for a time range) in the inventory; calls outside every window belong to
default_model. Requests made by the master key (alias "-") are left out (benchmark sweeps,
admin), and so are the exclude windows (benchmark A2A runs that went through consumer keys).

usage_export.py CONFIG.json OUT.json
CONFIG: {"container": "litellm-db", "route": "chat", "default_model": "<slug>",
         "windows": [{"from": ISO, "to": ISO, "model": "<slug>", "note": str}],
         "exclude": [{"from": ISO, "to": ISO, "note": str}],
         "runaway_tokens": 32000, "recent_days": 21}
"""
import csv
import io
import json
import subprocess
import sys
from datetime import datetime, timezone

BUCKETS = (("<20k", 0, 20000), ("20-80k", 20000, 80000), ("80k+", 80000, 10**12))
SQL = """COPY (
  SELECT to_char("startTime" AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'), COALESCE(model_group, ''), status,
         COALESCE(prompt_tokens, 0), COALESCE(completion_tokens, 0), COALESCE(request_duration_ms, 0),
         COALESCE(metadata::jsonb ->> 'user_api_key_alias', '-'),
         COALESCE(metadata::jsonb -> 'error_information' ->> 'error_code', '')
  FROM "LiteLLM_SpendLogs" WHERE model_group = %s ORDER BY "startTime"
) TO STDOUT WITH CSV"""


def parse_time(text):
    when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _inside(when, spans):
    return any(parse_time(s["from"]) <= when < parse_time(s["to"]) for s in spans)


def attribute(when, cfg):
    for window in cfg.get("windows", []):
        if parse_time(window["from"]) <= when < parse_time(window["to"]):
            return window["model"]
    return cfg["default_model"]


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
    """rows: (iso time, model_group, status, prompt, completion, duration_ms, key alias, error code).

    Per model the headline figures cover the trailing recent_days of that model's own serving time (default 21),
    because all-time failed percent mostly counts infrastructure outages; the whole record is kept under all_time."""
    runaway_at = cfg.get("runaway_tokens", 32000)
    recent_days = int(cfg.get("recent_days", 21))
    per_model = {}
    for iso, _group, status, prompt, completion, ms, alias, code in rows:
        when = parse_time(iso)
        if alias == "-" or _inside(when, cfg.get("exclude", [])):
            continue
        is_5xx = str(code).isdigit() and int(code) >= 500
        per_model.setdefault(attribute(when, cfg), []).append((when, status, is_5xx, int(prompt), int(completion), int(ms) / 1000.0))
    out = {}
    for model, calls in sorted(per_model.items()):
        last = max(c[0] for c in calls)
        recent = [c for c in calls if (last - c[0]).total_seconds() <= recent_days * 86400]
        entry = _stats(recent, runaway_at)
        entry["recent_days"] = recent_days
        entry["all_time"] = _stats(calls, runaway_at)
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
    now = datetime.now(timezone.utc)
    report = {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
              # The model serving production right now: the open window if one covers now, else the default.
              # The bench UI uses it as the base every other model is compared against.
              "production": attribute(now, cfg),
              "windows": cfg.get("windows", []), "models": aggregate(fetch(cfg), cfg)}
    tmp = argv[2] + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(report, handle, indent=1)
    import os
    os.replace(tmp, argv[2])
    print("usage export: %d models -> %s" % (len(report["models"]), argv[2]))


if __name__ == "__main__":
    main(sys.argv)

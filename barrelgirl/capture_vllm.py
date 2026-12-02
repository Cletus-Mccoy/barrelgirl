#!/usr/bin/env python3
"""Save the vLLM load graphs for one benchmark run, so they outlive Prometheus retention.

Usage: capture_vllm.py <run-dir> <start-epoch> <end-epoch> <prometheus-url>
Asks Prometheus for the dashboard's key vLLM series over the run window (padded a
minute each side) and writes <run-dir>/vllm-metrics.json. history.py loads that file
into bench.sqlite. Best effort: a Prometheus that is down only means no graphs.
"""
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

PAD = 60
STEP = 15
R = "[1m]"
# metric key -> PromQL, same series as the vllm-inference dashboard, per engine.
QUERIES = {
    "running": "sum by (instance) (vllm:num_requests_running)",
    "waiting": "sum by (instance) (vllm:num_requests_waiting)",
    "kv_cache": "max by (instance) (vllm:kv_cache_usage_perc or vllm:gpu_cache_usage_perc)",
    "gen_tok_s": f"sum by (instance) (rate(vllm:generation_tokens_total{R}))",
    "prompt_tok_s": f"sum by (instance) (rate(vllm:prompt_tokens_total{R}))",
    "ttft_p95_s": "histogram_quantile(0.95, sum by (instance, le) "
                  f"(rate(vllm:time_to_first_token_seconds_bucket{R})))",
    "tpot_p95_s": "histogram_quantile(0.95, sum by (instance, le) "
                  f"(rate(vllm:request_time_per_output_token_seconds_bucket{R})))",
    "e2e_p95_s": "histogram_quantile(0.95, sum by (instance, le) "
                 f"(rate(vllm:e2e_request_latency_seconds_bucket{R})))",
    "preempt_s": f"sum by (instance) (rate(vllm:num_preemptions_total{R}))",
}


def query_range(base, expr, start, end):
    qs = urllib.parse.urlencode({"query": expr, "start": start, "end": end, "step": STEP})
    with urllib.request.urlopen(f"{base.rstrip('/')}/api/v1/query_range?{qs}", timeout=20) as r:
        return json.load(r)["data"]["result"]


def main():
    run_dir, start, end, base = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    out = {"start": start, "end": end, "step": STEP, "series": []}
    for key, expr in QUERIES.items():
        try:
            result = query_range(base, expr, start - PAD, end + PAD)
        except Exception as exc:  # noqa: BLE001 - one missing metric must not lose the rest
            print(f"capture_vllm: {key}: {exc}", file=sys.stderr)
            continue
        for s in result:
            vals = [[float(t), float(v)] for t, v in s["values"] if v not in ("NaN", "+Inf", "-Inf")]
            if vals:
                out["series"].append({"metric": key, "instance": s["metric"].get("instance", ""),
                                      "values": vals})
    (run_dir / "vllm-metrics.json").write_text(json.dumps(out))
    print(f"capture_vllm: {len(out['series'])} series -> {run_dir / 'vllm-metrics.json'}")


if __name__ == "__main__":
    main()

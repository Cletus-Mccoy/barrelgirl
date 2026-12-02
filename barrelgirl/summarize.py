#!/usr/bin/env python3
"""Turn GuideLLM JSON reports into one comparison table (Markdown + CSV).

Usage: summarize.py <results-dir>
Reads every *.json under the directory, writes summary.md and summary.csv.
"""
import csv
import json
import sys
from pathlib import Path

COLUMNS = [
    "target", "model", "streams", "ok", "err",
    "ttft_p50_ms", "ttft_p95_ms", "itl_p50_ms", "itl_p95_ms",
    "latency_p50_s", "latency_p95_s", "stream_tok_s", "total_out_tok_s",
]


def stat(metric, key):
    try:
        return metric["successful"]["percentiles"][key] if key.startswith("p") \
            else metric["successful"][key]
    except (KeyError, TypeError):
        return None


def num(value, digits=1):
    return "" if value is None else round(value, digits)


def rows_for(path):
    report = json.loads(path.read_text())
    target, _, model = path.stem.partition("__")
    for bench in report.get("benchmarks", []):
        m = bench.get("metrics", {})
        totals = m.get("request_totals", {})
        itl50 = stat(m.get("inter_token_latency_ms", {}), "p50")
        yield {
            "target": target,
            "model": model,
            "streams": bench.get("config", {}).get("strategy", {}).get("streams", ""),
            "ok": totals.get("successful", ""),
            "err": totals.get("errored", ""),
            "ttft_p50_ms": num(stat(m.get("time_to_first_token_ms", {}), "p50")),
            "ttft_p95_ms": num(stat(m.get("time_to_first_token_ms", {}), "p95")),
            "itl_p50_ms": num(itl50),
            "itl_p95_ms": num(stat(m.get("inter_token_latency_ms", {}), "p95")),
            "latency_p50_s": num(stat(m.get("request_latency", {}), "p50"), 2),
            "latency_p95_s": num(stat(m.get("request_latency", {}), "p95"), 2),
            # Per-stream decode speed is 1000 / inter-token latency.
            "stream_tok_s": num(1000 / itl50) if itl50 else "",
            "total_out_tok_s": num(stat(m.get("output_tokens_per_second", {}), "mean")),
        }


def main():
    root = Path(sys.argv[1])
    rows = []
    for path in sorted(root.rglob("*.json")):
        try:
            rows.extend(rows_for(path))
        except (ValueError, OSError) as exc:
            print(f"skip {path}: {exc}", file=sys.stderr)
    rows.sort(key=lambda r: (r["target"], r["model"], r["streams"] or 0))
    with open(root / "summary.csv", "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    lines = ["| " + " | ".join(COLUMNS) + " |",
             "|" + "---|" * len(COLUMNS)]
    for r in rows:
        lines.append("| " + " | ".join(str(r[c]) for c in COLUMNS) + " |")
    (root / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()

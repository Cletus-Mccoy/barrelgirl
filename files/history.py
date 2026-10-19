#!/usr/bin/env python3
"""Build a static history page from every benchmark run under a results dir.

Usage: history.py <results-dir>
Reads <results-dir>/<YYYYmmdd-HHMMSS[-label]>/<target>__<model>.json (GuideLLM
reports), <target>__<model>.agents.json (agent_episodes.py runs) and an optional meta.json
per run (with the captured settings), and writes index.html and history.json next to the
run directories. One small inline script (row filter), no external assets.
"""
import html
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from summarize import rows_for  # noqa: E402

RUN_RE = re.compile(r"^(\d{8})-(\d{6})(?:-(.+))?$")


def project_tz():
    try:
        return ZoneInfo(os.environ.get("BENCH_TZ") or "UTC")
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def run_epoch(dirname, meta):
    """When the run started. meta.json carries the exact time with its UTC offset, so runs named
    before the host moved to the project time zone stay correct; the directory name (project time
    zone) is the fallback."""
    try:
        return int(datetime.strptime(meta["started"], "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except (KeyError, ValueError, TypeError):
        naive = datetime.strptime(dirname[:15], "%Y%m%d-%H%M%S")
        return int(naive.replace(tzinfo=project_tz()).timestamp())


def load_runs(root):
    runs = []
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        m = RUN_RE.match(d.name)
        if not m:
            continue
        meta = {}
        meta_file = d / "meta.json"
        if meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text())
            except ValueError:
                pass
        rows, agents = [], []
        for f in sorted(d.glob("*.json")):
            if f.name == "meta.json":
                continue
            if f.name.endswith(".agents.json"):
                try:
                    agents.append(json.loads(f.read_text()))
                except (ValueError, OSError):
                    pass
                continue
            try:
                rows.extend(rows_for(f))
            except (ValueError, OSError):
                continue
        if not rows and not agents:
            continue
        epoch = run_epoch(d.name, meta)
        stamp = datetime.fromtimestamp(epoch, project_tz()).strftime("%Y-%m-%d %H:%M")
        runs.append({"dir": d.name, "when": stamp, "epoch": epoch, "label": m.group(3) or "", "meta": meta, "rows": rows,
                     "agents": agents})
    return runs


def name_map(runs):
    """Role alias -> real model name; the newest run that knows a name wins."""
    names = {}
    for run in runs:
        names.update(run["meta"].get("model_names", {}) or {})
    return names


def label(model, names):
    """Gateway alias with its real model name next to it; other ids as is."""
    real = names.get(model)
    return f"{model} \u2192 {real}" if real and real != model else model


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def sparkline(values, width=140, height=28):
    pts = [v for v in values if v is not None]
    if len(pts) < 2:
        return ""
    lo, hi = min(pts), max(pts)
    span = (hi - lo) or 1.0
    step = width / (len(values) - 1)
    coords = []
    for i, v in enumerate(values):
        if v is None:
            continue
        coords.append(f"{i * step:.1f},{height - 3 - (v - lo) / span * (height - 6):.1f}")
    return (f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" aria-hidden="true">'
            f'<polyline fill="none" stroke="currentColor" stroke-width="2" points="{" ".join(coords)}"/></svg>')


def table(headers, rows):
    out = ["<table><thead><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in headers) + "</tr></thead><tbody>"]
    for r in rows:
        out.append("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


VOLATILE = {"captured", "taken", "uptime_s", "prefix_cache_queries", "prefix_cache_hits", "spec_drafts",
            "spec_draft_tokens", "spec_accepted_tokens", "prompt_tokens", "generation_tokens",
            "prefix_hit_rate", "spec_accept_rate"}


def flatten(obj, prefix=""):
    """Nested settings -> {"engine.cache_config_info.block_size": "800", ...}; lists as JSON."""
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list):
        out[prefix] = json.dumps(obj)
    else:
        out[prefix] = str(obj)
    return out


def stable_settings(run):
    flat = flatten(run["meta"].get("settings", {}))
    return {k: v for k, v in flat.items() if k.rsplit(".", 1)[-1] not in VOLATILE}


def settings_changes(runs):
    """Keys whose value differs between the two newest runs that captured settings."""
    have = [r for r in runs if r["meta"].get("settings")]
    if len(have) < 2:
        return [], None, None
    old, new = stable_settings(have[-2]), stable_settings(have[-1])
    changes = [(k, old.get(k, "(unset)"), new.get(k, "(unset)")) for k in sorted(set(old) | set(new))
               if old.get(k) != new.get(k)]
    return changes, have[-2], have[-1]


def agent_rollup(run):
    """One row per (target, model, setup, episode) plus an 'all' row, from the agent runs of a run."""
    rows = []
    for rep in run.get("agents", []):
        params = rep.get("params", {})
        setup = (params.get("guard", ""), params.get("thinking", ""))
        groups = {}
        for r in rep.get("runs", []):
            groups.setdefault((r["protocol"], r["episode"]), []).append(r)
            groups.setdefault((r["protocol"], "ALL"), []).append(r)
        for (protocol, episode), rs in sorted(groups.items()):
            n = len(rs)
            rows.append({
                "target": rep.get("target", ""), "model": rep.get("model", ""), "protocol": protocol,
                "guard": setup[0], "thinking": setup[1], "episode": episode, "n": n,
                "pass_pct": round(100 * sum(1 for r in rs if r["passed"]) / n),
                "loop_pct": round(100 * sum(1 for r in rs if r["looped"]) / n),
                "steps": round(sum(r["steps"] for r in rs) / n, 1),
                "fmt_err": sum(r["format_errors"] for r in rs),
                "tokens": round(sum(r["completion_tokens"] for r in rs) / n)})
    return rows


def series(runs):
    """(target, model) -> list of per-run summaries, oldest first."""
    data = {}
    for run in runs:
        by_key = {}
        for r in run["rows"]:
            by_key.setdefault((r["target"], r["model"]), []).append(r)
        for key, rows in by_key.items():
            rows = sorted(rows, key=lambda r: num(r["streams"]) or 0)
            top, one = rows[-1], rows[0]
            data.setdefault(key, []).append({
                "when": run["when"], "label": run["label"], "dir": run["dir"],
                "version": next((t.get("version") for t in run["meta"].get("targets", [])
                                 if t.get("name") == key[0]), "") or "",
                "streams_max": top["streams"], "single_tok_s": num(one["stream_tok_s"]),
                "max_tok_s": num(top["total_out_tok_s"]), "ttft_p95": num(top["ttft_p95_ms"]),
                "errors": sum(int(num(r["err"]) or 0) for r in rows),
            })
    return data


FILTER_JS = """<script>
(function () {
  var box = document.getElementById('filter');
  if (!box) return;
  function apply() {
    var q = box.value.trim().toLowerCase();
    document.querySelectorAll('tbody tr').forEach(function (tr) {
      tr.style.display = !q || tr.textContent.toLowerCase().indexOf(q) !== -1 ? '' : 'none';
    });
  }
  box.addEventListener('input', apply);
})();
</script>"""


def render_agents(runs, names):
    """Latest agent-episode run per target, model and setup: pass and loop rates per episode."""
    latest = {}
    for run in runs:
        for row in agent_rollup(run):
            latest[(row["target"], row["model"], row["guard"], row["thinking"], row["protocol"], row["episode"])] = (
                run["when"], row)
    if not latest:
        return ""
    esc = html.escape
    order = sorted(latest, key=lambda k: (k[0], k[1], k[2], k[3], k[4], k[5] == "ALL", k[5]))
    rows = []
    for k in order:
        when, r = latest[k]
        rows.append([esc(r["target"]), esc(label(r["model"], names)), esc(r["protocol"]), esc(r["guard"]),
                     esc(r["thinking"]), esc(r["episode"]), r["n"], r["pass_pct"], r["loop_pct"], r["steps"],
                     r["fmt_err"], r["tokens"], esc(when)])
    return ("<h2>Agent episodes</h2><p class=mut>Scripted tool-use tasks (empty results, a repeating error, a busy "
            "terminal, an impossible task). pass: solved, or reported the blocker when that was the right answer. "
            "loop: the same call three times or four identical results in a row. guard: none, or an emulated "
            "repeat guard.</p><div class=wrap>"
            + table(["target", "model", "protocol", "guard", "thinking", "episode", "runs", "pass %", "loop %",
                     "mean steps", "format errors", "mean out tok", "when"], rows) + "</div>")


def render_settings(runs):
    have = [r for r in runs if r["meta"].get("settings")]
    if not have:
        return ""
    esc = html.escape
    changes, old, new = settings_changes(runs)
    out = ["<h2>Settings</h2>"]
    if old is not None:
        out.append(f'<p class=mut>Changed between {esc(old["when"])} and {esc(new["when"])} '
                   f'({len(changes)} keys; counters and rates are left out).</p>')
        out.append("<div class=wrap>" + table(["setting", "before", "after"],
                   [[esc(k), esc(a), esc(b)] for k, a, b in changes]) + "</div>" if changes
                   else "<p>No setting changed.</p>")
    flat = flatten(have[-1]["meta"]["settings"])
    out.append(f'<details><summary>All settings captured for {esc(have[-1]["when"])}</summary><div class=wrap>'
               + table(["setting", "value"], [[esc(k), esc(v)] for k, v in sorted(flat.items())])
               + "</div></details>")
    return "".join(out)


def render(runs):
    esc = html.escape
    parts = ["""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%230969da'/%3E%3Cpath d='M7 24V15m6 9V9m6 15v-7m6 7V12' stroke='white' stroke-width='3.5' stroke-linecap='round' fill='none'/%3E%3C/svg%3E"><title>LLM benchmarks</title>
<style>
:root{color-scheme:light dark;--bg:#fff;--fg:#1b1f24;--mut:#656d76;--line:#d0d7de;--acc:#0969da}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--mut:#8b949e;--line:#30363d;--acc:#58a6ff}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
main{max-width:1100px;margin:0 auto}h1{font-size:1.4rem}h2{font-size:1.1rem;margin-top:2rem}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:.3rem .6rem;border-bottom:1px solid var(--line)}
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){text-align:left}
input{width:100%;max-width:28rem;padding:.4rem .6rem;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);font:inherit}
.mut{color:var(--mut)}.spark{color:var(--acc)}.wrap{overflow-x:auto}
</style></head><body><main><h1>LLM benchmarks</h1>"""]
    if not runs:
        parts.append("<p>No benchmark runs yet.</p></main></body></html>")
        return "".join(parts)
    bench = [r for r in runs if r["rows"]]
    latest = (bench or runs)[-1]
    parts.append(f'<p class="mut">{len(runs)} runs; latest {esc(runs[-1]["when"])}'
                 f'{" (" + esc(runs[-1]["label"]) + ")" if runs[-1]["label"] else ""}. '
                 'Same synthetic prompts for every target; token counts come from each server.</p>')
    names = name_map(runs)
    parts.append('<p><input id="filter" type="search" placeholder="Filter by target, alias or model name" '
                 'aria-label="Filter rows" autofocus></p>')
    parts.append("<h2>Latest run</h2><div class=wrap>")
    head = ["target", "model", "streams", "ok", "err", "TTFT p50 ms", "TTFT p95 ms", "ITL p50 ms",
            "latency p50 s", "tok/s per stream", "tok/s total"]
    rows = [[esc(str(r["target"])), esc(label(str(r["model"]), names)), r["streams"], r["ok"], r["err"], r["ttft_p50_ms"],
             r["ttft_p95_ms"], r["itl_p50_ms"], r["latency_p50_s"], r["stream_tok_s"], r["total_out_tok_s"]]
            for r in sorted(latest["rows"], key=lambda r: (r["target"], r["model"], num(r["streams"]) or 0))]
    parts.append(table(head, rows) + "</div>")
    parts.append("<h2>Trend per target and model</h2><div class=wrap>")
    trend_rows = []
    for (target, model), pts in sorted(series(runs).items()):
        last = pts[-1]
        trend_rows.append([esc(target), esc(label(model, names)), len(pts), esc(str(last["version"])),
                           last["single_tok_s"] if last["single_tok_s"] is not None else "",
                           last["max_tok_s"] if last["max_tok_s"] is not None else "",
                           last["ttft_p95"] if last["ttft_p95"] is not None else "",
                           f'<span class=spark>{sparkline([p["max_tok_s"] for p in pts])}</span>',
                           f'<span class=spark>{sparkline([p["ttft_p95"] for p in pts])}</span>'])
    parts.append(table(["target", "model", "runs", "version", "1-stream tok/s", "peak total tok/s",
                        "TTFT p95 ms", "peak tok/s trend", "TTFT p95 trend"], trend_rows) + "</div>")
    parts.append(render_agents(runs, names))
    parts.append(render_settings(runs))
    parts.append("<h2>Runs</h2><div class=wrap>")
    run_rows = [[esc(r["when"]), esc(r["label"]), len(r["rows"]), sum(len(a.get("runs", [])) for a in r.get("agents", [])),
                 "yes" if r["meta"].get("settings") else "",
                 f'<a href="{esc(r["dir"])}/summary.md">summary</a>'] for r in reversed(runs)]
    parts.append(table(["when", "label", "rows", "agent runs", "settings", "files"], run_rows) + "</div>")
    parts.append(FILTER_JS + "</main></body></html>")
    return "".join(parts)


# row key -> (metric name, help). Values are the latest run per target/model/streams.
PROM_METRICS = [
    ("ttft_p50_ms", "llm_bench_ttft_p50_ms", "Time to first token p50 (ms)"),
    ("ttft_p95_ms", "llm_bench_ttft_p95_ms", "Time to first token p95 (ms)"),
    ("itl_p50_ms", "llm_bench_itl_p50_ms", "Inter-token latency p50 (ms)"),
    ("itl_p95_ms", "llm_bench_itl_p95_ms", "Inter-token latency p95 (ms)"),
    ("latency_p50_s", "llm_bench_request_latency_p50_seconds", "Request latency p50 (s)"),
    ("latency_p95_s", "llm_bench_request_latency_p95_seconds", "Request latency p95 (s)"),
    ("stream_tok_s", "llm_bench_stream_tokens_per_second", "Decode speed per stream (tok/s)"),
    ("total_out_tok_s", "llm_bench_output_tokens_per_second", "Total output throughput (tok/s)"),
    ("ok", "llm_bench_requests_successful", "Successful requests in the run"),
    ("err", "llm_bench_requests_errored", "Errored requests in the run"),
]


def prom_escape(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def prometheus_text(runs):
    """Latest run per (target, model, streams) in Prometheus text format, so the
    inference-metrics Prometheus can scrape it. Prometheus keeps the history from
    its first scrape on; older runs stay on the history page."""
    latest = {}
    stamp = {}
    for run in runs:  # ascending, so a later run replaces an earlier one
        when = run["epoch"]
        for row in run["rows"]:
            key = (row["target"], row["model"], row["streams"])
            latest[key] = row
            stamp[key] = when
    names = name_map(runs)
    out = []
    for field, metric, helptext in PROM_METRICS:
        out += [f"# HELP {metric} {helptext}", f"# TYPE {metric} gauge"]
        for key in sorted(latest, key=str):
            value = latest[key].get(field, "")
            if value == "" or value is None:
                continue
            target, model, streams = key
            out.append(
                f'{metric}{{target="{prom_escape(target)}",model="{prom_escape(model)}",'
                f'served_model="{prom_escape(names.get(model, model))}",streams="{streams}"}} {value}')
    out += ["# HELP llm_bench_last_run_timestamp_seconds When the latest run for this series finished",
            "# TYPE llm_bench_last_run_timestamp_seconds gauge"]
    for key in sorted(latest, key=str):
        target, model, streams = key
        out.append(f'llm_bench_last_run_timestamp_seconds{{target="{prom_escape(target)}",'
                   f'model="{prom_escape(model)}",streams="{streams}"}} {stamp[key]:.0f}')
    return "\n".join(out) + "\n"


SCHEMA = """
CREATE TABLE runs (run TEXT PRIMARY KEY, started_epoch INTEGER, label TEXT, image TEXT);
CREATE TABLE results (run TEXT, started_epoch INTEGER, target TEXT, model TEXT, served_model TEXT,
  streams INTEGER, ok INTEGER, err INTEGER, ttft_p50_ms REAL, ttft_p95_ms REAL, itl_p50_ms REAL,
  itl_p95_ms REAL, latency_p50_s REAL, latency_p95_s REAL, stream_tok_s REAL, total_out_tok_s REAL);
CREATE TABLE windows (run TEXT, target TEXT, model TEXT, start_epoch INTEGER, end_epoch INTEGER);
CREATE TABLE vllm_samples (run TEXT, metric TEXT, instance TEXT, ts INTEGER, value REAL);
CREATE TABLE run_settings (run TEXT, key TEXT, value TEXT);
CREATE TABLE agent_results (run TEXT, started_epoch INTEGER, target TEXT, model TEXT, protocol TEXT,
  guard TEXT, thinking TEXT, episode TEXT, repeat INTEGER, outcome TEXT, passed INTEGER, looped INTEGER,
  steps INTEGER, max_same_call INTEGER, stuck_streak INTEGER, format_errors INTEGER,
  prompt_tokens INTEGER, completion_tokens INTEGER, seconds REAL);
CREATE INDEX results_time ON results (started_epoch);
CREATE INDEX settings_run ON run_settings (run);
CREATE INDEX agent_run ON agent_results (run);
CREATE INDEX vllm_run ON vllm_samples (run, metric);
"""
NUM = ["ok", "err", "ttft_p50_ms", "ttft_p95_ms", "itl_p50_ms", "itl_p95_ms",
       "latency_p50_s", "latency_p95_s", "stream_tok_s", "total_out_tok_s"]


def as_num(value):
    return None if value in ("", None) else value


def write_sqlite(root, runs):
    """Rebuild bench.sqlite from the run directories (they stay the source of truth),
    then swap it in atomically so Grafana never opens a half-written file."""
    tmp = root / "bench.sqlite.tmp"
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    names = name_map(runs)
    for run in runs:
        epoch = run["epoch"]
        db.execute("INSERT INTO runs VALUES (?,?,?,?)",
                   (run["dir"], epoch, run["label"], run["meta"].get("image", "")))
        for r in run["rows"]:
            db.execute("INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (run["dir"], epoch, r["target"], r["model"], names.get(r["model"], r["model"]),
                        as_num(r["streams"]), *[as_num(r[k]) for k in NUM]))
        db.executemany("INSERT INTO run_settings VALUES (?,?,?)",
                       [(run["dir"], k, v) for k, v in sorted(flatten(run["meta"].get("settings", {})).items())])
        for rep in run.get("agents", []):
            params = rep.get("params", {})
            for r in rep.get("runs", []):
                db.execute("INSERT INTO agent_results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (run["dir"], epoch, rep.get("target", ""), rep.get("model", ""), r["protocol"],
                            params.get("guard", ""), params.get("thinking", ""), r["episode"], r["repeat"],
                            r["outcome"], int(r["passed"]), int(r["looped"]), r["steps"], r["max_same_call"],
                            r["stuck_streak"], r["format_errors"], r["prompt_tokens"],
                            r["completion_tokens"], r["seconds"]))
        d = root / run["dir"]
        win = d / "windows.jsonl"
        if win.exists():
            for line in win.read_text().splitlines():
                try:
                    w = json.loads(line)
                    db.execute("INSERT INTO windows VALUES (?,?,?,?,?)",
                               (run["dir"], w["target"], w["model"], w["start"], w["end"]))
                except (ValueError, KeyError):
                    continue
        vm = d / "vllm-metrics.json"
        if vm.exists():
            try:
                series = json.loads(vm.read_text())["series"]
            except (ValueError, KeyError):
                series = []
            db.executemany("INSERT INTO vllm_samples VALUES (?,?,?,?,?)",
                           [(run["dir"], s["metric"], s["instance"], int(t), v)
                            for s in series for t, v in s["values"]])
    db.commit()
    db.close()
    os.chmod(tmp, 0o644)
    os.replace(tmp, root / "bench.sqlite")


def main():
    root = Path(sys.argv[1])
    runs = load_runs(root)
    write_sqlite(root, runs)
    (root / "metrics.txt").write_text(prometheus_text(runs))
    (root / "index.html").write_text(render(runs))
    (root / "history.json").write_text(json.dumps(
        [{"run": r["dir"], "when": r["when"], "label": r["label"], "meta": r["meta"], "rows": r["rows"]}
         for r in runs], indent=1))
    print(f"history: {len(runs)} runs -> {root / 'index.html'}")


if __name__ == "__main__":
    main()

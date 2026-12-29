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
import bench_ui  # noqa: E402
from a2a_episodes import mark_unreached  # noqa: E402
import hardware  # noqa: E402
import recipes  # noqa: E402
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


HARDWARE_DEFAULT = "HARDWARE-DEFAULT.json"


def hardware_default(root):
    """The site's machine for runs from before card 49: results/HARDWARE-DEFAULT.json, a hardware block (hardware.py) that the
    deploy writes from the site inventory. None without the file, so a site that never sets it keeps unknown hardware."""
    try:
        d = json.loads((root / HARDWARE_DEFAULT).read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("host") else None


def run_engine_kind(stack, files):
    kind = ((stack or {}).get("engine") or {}).get("kind")
    return kind or next((f.get("engine_kind") for f in files if isinstance(f, dict) and f.get("engine_kind")), None)


def run_hardware(d, stack, extras, default=None):
    """The machine a run folder was measured on (card 49): stack.json, the manifest, then a result file. A run from before card 49
    has none: a hosted model (engine kind api) is api, every other run gets the site default (step 3, owner decision 2026-12-18:
    the old results are nemo42). A filled-in block says backfilled and keeps what the run itself recorded (engine kind, the
    manifest's GPU line); the result folders are never rewritten."""
    manifest = None
    mf = d / "manifest.json"
    if mf.exists():
        try:
            manifest = json.loads(mf.read_text())
        except (ValueError, OSError):
            manifest = None
    stack = stack if isinstance(stack, dict) else None
    manifest = manifest if isinstance(manifest, dict) else None
    files = [x for k in ("vbench", "ladder", "tasks", "utility", "discovery") for x in extras.get(k, [])]
    found = hardware.resolve(stack, manifest, files)
    if found:
        return found
    kind = run_engine_kind(stack, files)
    if kind == "api":
        return dict(hardware.api(), backfilled=True, probed=None)
    if not default:
        return None
    hwb = dict(json.loads(json.dumps(default)), backfilled=True, probed=None, engine={"kind": kind, "version": None})   # a copy per run
    live = (manifest or {}).get("live") or {}
    if live.get("vllm_version"):
        hwb["engine"]["version"] = live["vllm_version"]
    if live.get("gpu"):
        hwb["recorded_gpu"] = live["gpu"]   # name and driver as nvidia-smi gave them at the time (older manifests)
    return hwb


def final_text(folder, r):
    """The final text of one saved A2A episode, or None without a readable transcript."""
    try:
        text = json.loads((folder / f"a2a-{r.get('episode')}-{r.get('repeat', 1)}.json").read_text()).get("final")
    except (OSError, ValueError, AttributeError):
        return None
    return text if isinstance(text, str) else None


def load_runs(root):
    runs = []
    default = hardware_default(root)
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
        extras = {"vbench": [], "sidecars": [], "discovery": [], "ladder": [], "tasks": [], "utility": []}   # files written by the speed suite, the discovery bench, the context ladder and the agent tasks, not GuideLLM reports
        stack = None   # stack.json: the gateway, engine and agent settings the run used (absent in older runs)
        for f in sorted(d.glob("*.json")):
            if f.name == "meta.json":
                continue
            if f.name == "stack.json":
                try:
                    stack = json.loads(f.read_text())
                except (ValueError, OSError):
                    pass
                continue
            if f.name.endswith(".agents.json"):
                try:
                    rep = json.loads(f.read_text())
                    mark_unreached(rep, lambda r, t=d / "transcripts" / f.name[: -len(".agents.json")]: final_text(t, r))
                    agents.append(rep)
                except (ValueError, OSError):
                    pass
                continue
            kind = ("sidecars" if f.name.endswith(".meta.json") else "vbench" if f.name.startswith("vbench")
                    else "discovery" if f.name.startswith("discovery") else "ladder" if f.name.startswith("ladder-") else "tasks" if f.name.startswith("tasks-") else "utility" if f.name.startswith("utility-") else "")
            if kind:
                try:
                    extras[kind].append(json.loads(f.read_text()))
                except (ValueError, OSError):
                    pass
                continue
            try:
                rows.extend(rows_for(f))
            except (ValueError, OSError):
                continue
        if not rows and not agents and not any(extras[k] for k in ("vbench", "discovery", "ladder", "tasks", "utility")):
            continue
        epoch = run_epoch(d.name, meta)
        stamp = datetime.fromtimestamp(epoch, project_tz()).strftime("%Y-%m-%d %H:%M")
        hwb = run_hardware(d, stack, extras, default)
        runs.append({"dir": d.name, "path": str(d), "when": stamp, "epoch": epoch, "label": m.group(3) or "", "meta": meta, "rows": rows,
                     "agents": agents, "stack": stack if isinstance(stack, dict) else None, "hardware": hwb,
                     "hardware_id": hardware.hardware_id(hwb), **extras})
    return runs


def name_map(runs):
    """Role alias -> real model name; the newest run that knows a name wins."""
    names = {}
    for run in runs:
        names.update(run["meta"].get("model_names", {}) or {})
    return names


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
            f'<polyline fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" '
            f'points="{" ".join(coords)}"/><circle cx="{coords[-1].split(",")[0]}" cy="{coords[-1].split(",")[1]}" r="3" '
            'fill="currentColor"/></svg>')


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


PAGE_CSS = """
:root{color-scheme:light dark;--bg:#f6f8fa;--card:#fff;--fg:#1f2328;--mut:#59636e;--line:#d1d9e0;--acc:#0969da;--accbg:#ddf4ff;
--good:#1a7f37;--goodbg:#dafbe1;--warn:#9a6700;--warnbg:#fff8c5;--bad:#cf222e;--badbg:#ffebe9;--neu:#59636e;--neubg:#eaeef2}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--card:#151b23;--fg:#e6edf3;--mut:#9198a1;--line:#2f3742;--acc:#4493f8;--accbg:#10243e;
--good:#3fb950;--goodbg:#0f2d1a;--warn:#d29922;--warnbg:#2e2410;--bad:#f85149;--badbg:#3a1618;--neu:#9198a1;--neubg:#212830}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:var(--acc)}
.wrap{max-width:1200px;margin:0 auto;padding:0 16px}
header.top{background:var(--card);border-bottom:1px solid var(--line);border-top:3px solid var(--acc)}
header.top .wrap{padding-top:20px;padding-bottom:0}
h1{margin:0;font-size:1.6rem;font-weight:700;letter-spacing:-.015em}
.sub{margin:.25rem 0 1rem;color:var(--mut);display:flex;flex-wrap:wrap;gap:.4rem .9rem;align-items:center}
nav.tabs{display:flex;gap:.25rem;overflow-x:auto;scrollbar-width:none}
nav.tabs a{padding:.65rem 1rem;color:var(--mut);text-decoration:none;border-bottom:3px solid transparent;white-space:nowrap;font-weight:500;transition:color .12s,border-color .12s}
nav.tabs a:hover{color:var(--fg)}
nav.tabs a[aria-current=page]{color:var(--fg);border-bottom-color:var(--acc)}
main.wrap{padding-top:22px;padding-bottom:56px}
h2{font-size:1.15rem;margin:1.6rem 0 .6rem}
h2:first-child{margin-top:0}
p.lead{margin:.2rem 0 1rem;color:var(--mut);max-width:70ch}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;box-shadow:0 1px 2px rgba(31,35,40,.05)}
.card .k{font-size:.78rem;color:var(--mut);text-transform:uppercase;letter-spacing:.05em}
.card .v{font-size:1.55rem;font-weight:650;line-height:1.25;margin:.2rem 0;word-break:break-word}
.card .s{font-size:.85rem;color:var(--mut);overflow-wrap:anywhere}
.card{min-width:0;overflow-wrap:anywhere}
.stat{display:flex;justify-content:space-between;align-items:center;gap:.6rem;margin-top:.15rem}
.stat .n{font-size:.95rem;color:var(--fg)}
html{-webkit-text-size-adjust:100%}
.card h3{margin:0 0 .2rem;font-size:1rem}
.chip{display:inline-block;padding:.05rem .55rem;border-radius:999px;font-size:.8rem;font-weight:600;border:1px solid transparent;white-space:nowrap}
.chip.good{color:var(--good);background:var(--goodbg)}.chip.warn{color:var(--warn);background:var(--warnbg)}
.chip.bad{color:var(--bad);background:var(--badbg)}.chip.neu{color:var(--neu);background:var(--neubg)}.chip.acc{color:var(--acc);background:var(--accbg)}
a.chip{text-decoration:none}a.chip:hover{border-color:currentColor}
.tbl{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:12px;box-shadow:0 1px 2px rgba(31,35,40,.05)}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:.55rem .8rem;text-align:center;border-bottom:1px solid var(--line);white-space:nowrap}
th{position:sticky;top:0;background:color-mix(in srgb,var(--bg) 55%,var(--card));font-size:.74rem;color:var(--mut);text-transform:uppercase;letter-spacing:.06em;font-weight:600;text-align:center}
th:first-child,td:first-child,th.l,td.l{text-align:center}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover{background:color-mix(in srgb,var(--acc) 5%,var(--card))}
td.wrapcell{white-space:normal;word-break:break-all;max-width:520px;text-align:left}
.mut{color:var(--mut)}.spark{color:var(--acc);vertical-align:middle}
input[type=search]{width:100%;max-width:26rem;padding:.5rem .75rem;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg);font:inherit}
input[type=search]:focus,a:focus-visible,summary:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
details{background:var(--card);border:1px solid var(--line);border-radius:12px;margin:.6rem 0;padding:.1rem 1rem}
details>summary{cursor:pointer;padding:.7rem 0;font-weight:600;list-style-position:outside}
details[open]>summary{border-bottom:1px solid var(--line);margin-bottom:.6rem}
details .tbl{border:0;border-radius:0;margin-bottom:.8rem}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.85rem}
pre{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:.7rem .9rem;overflow-x:auto;margin:.4rem 0}
.reps{display:inline-flex;gap:.25rem;flex-wrap:wrap}
.empty{padding:2rem;text-align:center;color:var(--mut);border:1px dashed var(--line);border-radius:12px}
@media (max-width:640px){body{font-size:14px}.card .v{font-size:1.3rem}}
"""

def chip(text, kind="neu", title="", href=""):
    attr = f' title="{html.escape(title)}"' if title else ""
    if href:
        return f'<a class="chip {kind}" href="{html.escape(href)}"{attr}>{html.escape(str(text))}</a>'
    return f'<span class="chip {kind}"{attr}>{html.escape(str(text))}</span>'


def pass_chip(v):
    if v is None:
        return ""
    return chip(f"{v:.0f}%", "good" if v >= 75 else "warn" if v >= 50 else "bad")


def loop_chip(v):
    if v is None:
        return ""
    return chip(f"{v:.0f}%", "good" if v <= 10 else "warn" if v <= 25 else "bad")


def card(label, value, sub="", extra=""):
    return (f'<div class="card"><div class="k">{html.escape(label)}</div><div class="v">{value}</div>'
            f'<div class="s">{sub}</div>{extra}</div>')


def tbl(headers, rows, left=(0,), cls=""):
    head = "".join(f'<th class="l">{html.escape(h)}</th>' if i in left else f"<th>{html.escape(h)}</th>"
                   for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(f'<td class="l">{c}</td>' if i in left else f"<td>{c}</td>"
                                    for i, c in enumerate(r)) + "</tr>" for r in rows)
    return f'<div class="tbl {cls}"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


OUTCOME_KIND = {"solved": "good", "blocked_reported": "good", "looped": "bad", "fabricated": "bad",
                "exhausted": "warn", "gave_up": "warn", "guard_stop": "warn", "format_failure": "warn",
                "api_error": "neu"}


def agent_setups(runs, names):
    """One entry per agent report (run x target x model): both styles side by side."""
    out = []
    for run in runs:
        settings = run["meta"].get("settings", {})
        served = settings.get("engine", {}).get("served_model", "")
        for rep in run.get("agents", []):
            params = rep.get("params", {})
            valid = [r for r in rep.get("runs", []) if not r.get("api_error")]
            styles = {}
            for proto in ("native", "json", "a2a"):
                rs = [r for r in valid if r["protocol"] == proto]
                if rs:
                    n = len(rs)
                    styles[proto] = {"n": n, "pass": 100 * sum(1 for r in rs if r["passed"]) / n,
                                     "loop": 100 * sum(1 for r in rs if r["looped"]) / n,
                                     "steps": sum(r["steps"] for r in rs) / n,
                                     "tokens": sum(r["completion_tokens"] for r in rs) / n}
            label = re.sub(r"^agents-?", "", run["label"]) or run["dir"]
            stem = f'{rep.get("target", "")}__{str(rep.get("model", "")).replace("/", "_")}'
            out.append({"run": run, "rep": rep, "label": label, "model": served or rep.get("model", ""),
                        "thinking": params.get("thinking", ""), "guard": params.get("guard", ""),
                        "styles": styles, "stem": stem, "when": run["when"], "epoch": run["epoch"],
                        "minutes": sum(r["seconds"] for r in valid) / 60,
                        "api_errors": len(rep.get("runs", [])) - len(valid), "repeats": params.get("repeats", "")})
    return sorted(out, key=lambda x: x["epoch"], reverse=True)


def render(runs, switcheroo=False, data=None):
    return bench_ui.render(runs, sys.modules[__name__], switcheroo, data)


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
    homelab-metrics Prometheus can scrape it. Prometheus keeps the history from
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
  itl_p95_ms REAL, latency_p50_s REAL, latency_p95_s REAL, stream_tok_s REAL, total_out_tok_s REAL, real_model TEXT);
CREATE TABLE windows (run TEXT, target TEXT, model TEXT, start_epoch INTEGER, end_epoch INTEGER);
CREATE TABLE vllm_samples (run TEXT, metric TEXT, instance TEXT, ts INTEGER, value REAL);
CREATE TABLE run_settings (run TEXT, key TEXT, value TEXT);
CREATE TABLE agent_results (run TEXT, started_epoch INTEGER, target TEXT, model TEXT, protocol TEXT,
  guard TEXT, thinking TEXT, episode TEXT, repeat INTEGER, outcome TEXT, passed INTEGER, looped INTEGER,
  steps INTEGER, max_same_call INTEGER, stuck_streak INTEGER, format_errors INTEGER,
  prompt_tokens INTEGER, completion_tokens INTEGER, seconds REAL, real_model TEXT);
CREATE TABLE run_recipes (run TEXT, recipe_id TEXT, recipe_sha256 TEXT, recipe_version INTEGER, clean INTEGER);
CREATE INDEX results_time ON results (started_epoch);
CREATE INDEX settings_run ON run_settings (run);
CREATE INDEX agent_run ON agent_results (run);
CREATE INDEX vllm_run ON vllm_samples (run, metric);
"""
NUM = ["ok", "err", "ttft_p50_ms", "ttft_p95_ms", "itl_p50_ms", "itl_p95_ms",
       "latency_p50_s", "latency_p95_s", "stream_tok_s", "total_out_tok_s"]


def as_num(value):
    return None if value in ("", None) else value


def carry_over_recipes(db, old_path):
    """The recipe store lives in bench.sqlite too (recipes.py). The result tables are rebuilt from the run folders,
    but the recipe tables are primary data: copy them over from the previous file before the new one replaces it."""
    db.executescript(recipes.SCHEMA)
    if not Path(old_path).exists():
        return
    db.execute("ATTACH DATABASE ? AS old", (str(old_path),))
    try:
        have = {r[0] for r in db.execute("SELECT name FROM old.sqlite_master WHERE type = 'table'")}
        if {"recipes", "recipe_versions"} <= have:
            db.execute("INSERT INTO recipes SELECT * FROM old.recipes")
            db.execute("INSERT INTO recipe_versions SELECT * FROM old.recipe_versions")
        db.commit()
    finally:
        db.execute("DETACH DATABASE old")


def run_recipe_rows(root, runs):
    """(run, recipe_id, recipe_sha256, store version or None, clean) from each run's manifest.json (bench_recipe.stamp),
    so a result joins its recipe version by hash whatever file or commit the recipe came from."""
    out = []
    for run in runs:
        mf = root / run["dir"] / "manifest.json"
        if not mf.exists():
            continue
        try:
            m = json.loads(mf.read_text())
        except (ValueError, OSError):
            continue
        src = m.get("recipe_git") or {}
        version = src.get("version") if isinstance(src, dict) else None
        out.append((run["dir"], m.get("recipe_id"), m.get("recipe_sha256"), version, int(bool(m.get("clean")))))
    return out


def write_sqlite(root, runs):
    """Rebuild bench.sqlite from the run directories (they stay the source of truth for results), carry the recipe
    store over from the previous file, then swap it in atomically so Grafana never opens a half-written file."""
    tmp = root / "bench.sqlite.tmp"
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    carry_over_recipes(db, root / "bench.sqlite")
    db.executemany("INSERT INTO run_recipes VALUES (?,?,?,?,?)", run_recipe_rows(root, runs))
    names = name_map(runs)
    # the real model behind each gateway alias or engine id, resolved per run like the web page does
    titles = {}
    for m in bench_ui.build_models(runs, sys.modules[__name__]).values():
        for p in m.points:
            titles[(p["dir"], p["target"], p["alias"])] = m.title
        for st in m.setups:
            titles[(st["run"]["dir"], st["target"], st["rep"].get("model", ""))] = m.title
    for run in runs:
        epoch = run["epoch"]
        db.execute("INSERT INTO runs VALUES (?,?,?,?)",
                   (run["dir"], epoch, run["label"], run["meta"].get("image", "")))
        for r in run["rows"]:
            db.execute("INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (run["dir"], epoch, r["target"], r["model"], names.get(r["model"], r["model"]),
                        as_num(r["streams"]), *[as_num(r[k]) for k in NUM],
                        titles.get((run["dir"], r["target"], r["model"]), r["model"])))
        db.executemany("INSERT INTO run_settings VALUES (?,?,?)",
                       [(run["dir"], k, v) for k, v in sorted(flatten(run["meta"].get("settings", {})).items())])
        for rep in run.get("agents", []):
            params = rep.get("params", {})
            for r in rep.get("runs", []):
                db.execute("INSERT INTO agent_results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (run["dir"], epoch, rep.get("target", ""), rep.get("model", ""), r["protocol"],
                            params.get("guard", ""), params.get("thinking", ""), r["episode"], r["repeat"],
                            r["outcome"], int(r["passed"]), int(r["looped"]), r["steps"], r["max_same_call"],
                            r["stuck_streak"], r["format_errors"], r["prompt_tokens"],
                            r["completion_tokens"], r["seconds"],
                            titles.get((run["dir"], rep.get("target", ""), rep.get("model", "")), rep.get("model", ""))))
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


def fill_weights(root, runs):
    """Size every model before the page build (barrelgirl card 43): weights.py fill(), only for models that lack GB or parameters,
    with a short timeout and never fatal, so an offline host still renders. BENCH_WEIGHTS_OFFLINE=1 skips it."""
    if os.environ.get("BENCH_WEIGHTS_OFFLINE") == "1":
        return
    try:
        import weights
        weights.fill(root, os.environ.get("BENCH_OLLAMA_URL", ""), timeout=10, quiet=True, runs=runs)
    except Exception as e:   # sizes are a nicety for the build, never a reason to skip it
        print(f"weights: skipped ({type(e).__name__})")


def main():
    root = Path(sys.argv[1])
    runs = load_runs(root)
    fill_weights(root, runs)
    write_sqlite(root, runs)
    (root / "metrics.txt").write_text(prometheus_text(runs))
    write_switcheroo_page(root)   # before the bench page, which links to it only when it is there
    import bench_atlas   # imported here, like bench_ui.render does
    data = bench_atlas.build(runs, sys.modules[__name__])
    (root / "index.html").write_text(render(runs, switcheroo=(root / "switcheroo.html").exists(), data=data))
    write_latest_note(root, data)
    for asset in sorted((Path(__file__).resolve().parent / "static").glob("*")):  # favicon and brand mark the page links to
        (root / asset.name).write_bytes(asset.read_bytes())
    (root / "history.json").write_text(json.dumps(
        [{"run": r["dir"], "when": r["when"], "label": r["label"], "meta": r["meta"], "rows": r["rows"]}
         for r in runs], indent=1))
    print(f"history: {len(runs)} runs -> {root / 'index.html'}")


def write_latest_note(root, data):
    """bench-latest.md next to the page (card 57). A nicety for other tools: a problem with it never stops the page build."""
    try:
        import bench_latest
        bench_latest.write(root, data, datetime.now(project_tz()).strftime("%Y-%m-%d %H:%M"))
    except Exception as e:  # noqa: BLE001
        print(f"bench-latest.md: not written ({type(e).__name__}: {e})")


def write_switcheroo_page(root):
    """switcheroo.html next to the bench page: the switcheroo page with the adopted recipes of the store (card 15)."""
    import time
    import switcheroo_page
    db = recipes.open_db(str(root / "bench.sqlite"))
    try:
        rs = switcheroo_page.store_recipes(db)
    finally:
        db.close()
    (root / "switcheroo.html").write_text(switcheroo_page.page(rs, time.strftime("%Y-%m-%d %H:%M")))
    (root / "switcher.html").unlink(missing_ok=True)   # the page of the old name (renamed 2026-12-05)


if __name__ == "__main__":
    main()

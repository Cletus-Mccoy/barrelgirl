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
            f'<polyline fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" '
            f'points="{" ".join(coords)}"/><circle cx="{coords[-1].split(",")[0]}" cy="{coords[-1].split(",")[1]}" r="3" '
            'fill="currentColor"/></svg>')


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


PAGE_CSS = """
:root{color-scheme:light dark;--bg:#f6f8fa;--card:#fff;--fg:#1f2328;--mut:#59636e;--line:#d1d9e0;--acc:#0969da;--accbg:#ddf4ff;
--good:#1a7f37;--goodbg:#dafbe1;--warn:#9a6700;--warnbg:#fff8c5;--bad:#cf222e;--badbg:#ffebe9;--neu:#59636e;--neubg:#eaeef2}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--card:#151b23;--fg:#e6edf3;--mut:#9198a1;--line:#2f3742;--acc:#4493f8;--accbg:#10243e;
--good:#3fb950;--goodbg:#0f2d1a;--warn:#d29922;--warnbg:#2e2410;--bad:#f85149;--badbg:#3a1618;--neu:#9198a1;--neubg:#212830}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:var(--acc)}
.wrap{max-width:1200px;margin:0 auto;padding:0 16px}
header.top{background:var(--card);border-bottom:1px solid var(--line)}
header.top .wrap{padding-top:20px;padding-bottom:0}
h1{margin:0;font-size:1.5rem;letter-spacing:-.01em}
.sub{margin:.25rem 0 1rem;color:var(--mut);display:flex;flex-wrap:wrap;gap:.4rem .9rem;align-items:center}
nav.tabs{display:flex;gap:.25rem;overflow-x:auto;scrollbar-width:none}
nav.tabs a{padding:.6rem .95rem;color:var(--mut);text-decoration:none;border-bottom:3px solid transparent;white-space:nowrap;font-weight:500}
nav.tabs a:hover{color:var(--fg)}
nav.tabs a[aria-current=page]{color:var(--fg);border-bottom-color:var(--acc)}
main.wrap{padding-top:22px;padding-bottom:56px}
section.tab{margin-bottom:2.2rem}
.js section.tab{display:none}.js section.tab.on{display:block}
h2{font-size:1.15rem;margin:1.6rem 0 .6rem}
h2:first-child{margin-top:0}
p.lead{margin:.2rem 0 1rem;color:var(--mut);max-width:70ch}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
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
.tbl{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:12px}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:.5rem .75rem;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{position:sticky;top:0;background:var(--card);font-size:.78rem;color:var(--mut);text-transform:uppercase;letter-spacing:.04em;text-align:right}
th:first-child,td:first-child,th.l,td.l{text-align:left}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover{background:var(--bg)}
td.wrapcell{white-space:normal;word-break:break-all;max-width:520px}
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

PAGE_JS = """<script>
(function () {
  var root = document.documentElement; root.className += ' js';
  var tabs = [].slice.call(document.querySelectorAll('nav.tabs a'));
  var secs = [].slice.call(document.querySelectorAll('section.tab'));
  function show(id) {
    if (!secs.some(function (s) { return s.id === 'tab-' + id; })) id = 'overview';
    secs.forEach(function (s) { s.classList.toggle('on', s.id === 'tab-' + id); });
    window.scrollTo(0, 0);
    tabs.forEach(function (a) { if (a.getAttribute('href') === '#' + id) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); });
  }
  window.addEventListener('hashchange', function () { show(location.hash.slice(1)); });
  show(location.hash.slice(1));
  var box = document.getElementById('filter');
  if (box) box.addEventListener('input', function () {
    var q = box.value.trim().toLowerCase();
    document.querySelectorAll('#tab-speed .filterable').forEach(function (el) {
      el.style.display = !q || el.textContent.toLowerCase().indexOf(q) !== -1 ? '' : 'none';
    });
  });
})();
</script>"""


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
            for proto in ("native", "json"):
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


def render_agents(runs, names):
    setups = agent_setups(runs, names)
    if not setups:
        return ('<div class="empty">No agent episodes yet. Run <code>run-agents.sh</code> on the host '
                "(see Overview).</div>")
    esc = html.escape
    out = ['<p class="lead">Scripted tool-use tasks against a simulated shell: a control task, a search that returns '
           "nothing, an error that repeats until fixed, a terminal that stays busy until reset, and an impossible task. "
           "<b>Pass</b> = solved, or reported the blocker when that was the right answer. <b>Loop</b> = the same call "
           "three times, or four identical results in a row. Native = tool calling (Hermes, OpenClaw); JSON = one JSON "
           "object per reply (Agent Zero). Green is good.</p>"]
    rows = []
    for st in setups:
        n, j = st["styles"].get("native"), st["styles"].get("json")
        warn = chip(f'{st["api_errors"]} API errors', "warn", "Runs that failed on the API are left out of the rates") \
            if st["api_errors"] else ""
        rows.append([f'<b>{esc(st["label"])}</b> {warn}<div class="mut">{esc(st["when"])}</div>',
                     f'{esc(str(st["model"]))}<div>{chip("thinking " + str(st["thinking"]), "neu")} '
                     f'{chip("guard " + str(st["guard"]), "neu")}</div>',
                     pass_chip(n and n["pass"]), loop_chip(n and n["loop"]),
                     pass_chip(j and j["pass"]), loop_chip(j and j["loop"]),
                     f'{j["tokens"]:.0f}' if j else "", f'{st["minutes"]:.0f}'])
    out.append(tbl(["Setup", "Model and settings", "Native pass", "Native loop", "JSON pass", "JSON loop",
                    "JSON out tok/run", "Min"], rows, left=(0, 1)))
    out.append("<h2>Episode detail</h2>"
               '<p class="lead">Each chip is one repeat; click it to read the transcript. '
               "Green solved or reported the blocker, red looped, amber ran out of steps or gave up.</p>")
    for st in setups:
        by = {}
        for r in st["rep"].get("runs", []):
            by.setdefault((r["episode"], r["protocol"]), []).append(r)
        body = []
        for (episode, proto), rs in sorted(by.items()):
            valid = [r for r in rs if not r.get("api_error")]
            n = len(valid) or 1
            chips = "".join(chip(f'#{r["repeat"]}', OUTCOME_KIND.get(r["outcome"], "neu"),
                                 f'{r["outcome"]}, {r["steps"]} steps, {r["completion_tokens"]} out tokens',
                                 f'{st["run"]["dir"]}/transcripts/{st["stem"]}/{proto}-{episode}-{r["repeat"]}.json')
                            for r in sorted(rs, key=lambda r: r["repeat"]))
            body.append([esc(episode), esc(proto), pass_chip(100 * sum(1 for r in valid if r["passed"]) / n if valid else None),
                         loop_chip(100 * sum(1 for r in valid if r["looped"]) / n if valid else None),
                         f'{sum(r["steps"] for r in valid) / n:.1f}' if valid else "",
                         f'{sum(r["completion_tokens"] for r in valid) / n:.0f}' if valid else "",
                         f'<span class="reps">{chips}</span>'])
        out.append(f'<details><summary>{esc(st["label"])} <span class="mut">· {esc(str(st["model"]))} · thinking '
                   f'{esc(str(st["thinking"]))} · guard {esc(str(st["guard"]))} · {esc(st["when"])}</span></summary>'
                   + tbl(["Episode", "Style", "Pass", "Loop", "Steps", "Out tok/run", "Repeats"], body, left=(0, 1, 6))
                   + "</details>")
    return "".join(out)


def render_settings(runs):
    have = [r for r in runs if r["meta"].get("settings")]
    if not have:
        return '<div class="empty">No settings captured yet; they are stored with every run from now on.</div>'
    esc = html.escape
    changes, old, new = settings_changes(runs)
    out = []
    if old is not None:
        out.append(f'<h2>Changed between {esc(old["when"])} and {esc(new["when"])}</h2>')
        if changes:
            out.append(tbl(["Setting", "Before", "After"], [[esc(k), esc(a), esc(b)] for k, a, b in changes],
                           left=(0, 1, 2)))
        else:
            out.append('<div class="empty">No setting changed between the two newest runs (counters and rates are '
                       "left out).</div>")
    flat = flatten(have[-1]["meta"]["settings"])
    out.append(f'<details><summary>All settings captured for {esc(have[-1]["when"])} ({len(flat)})</summary>'
               + tbl(["Setting", "Value"], [[esc(k), f'<span class="wrapcell">{esc(v)}</span>'] for k, v in sorted(flat.items())],
                     left=(0, 1)) + "</details>")
    return "".join(out)


def render(runs):
    esc = html.escape
    head = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%230969da'/%3E%3Cpath d='M7 24V15m6 9V9m6 15v-7m6 7V12' stroke='white' stroke-width='3.5' stroke-linecap='round' fill='none'/%3E%3C/svg%3E"><title>LLM benchmarks</title>
<style>{PAGE_CSS}</style></head><body>"""
    if not runs:
        return head + '<main class="wrap"><h1>LLM benchmarks</h1><div class="empty">No benchmark runs yet.</div></main></body></html>'
    names = name_map(runs)
    bench = [r for r in runs if r["rows"]]
    latest = (bench or runs)[-1]
    with_settings = [r for r in runs if r["meta"].get("settings")]
    engine = with_settings[-1]["meta"]["settings"].get("engine", {}) if with_settings else {}
    cache = engine.get("cache_config_info", {})
    setups = agent_setups(runs, names)
    n_agent = sum(1 for r in runs if r.get("agents"))

    chips_top = []
    if engine.get("served_model"):
        chips_top.append(chip(engine["served_model"], "acc", "Model served at the last captured run"))
    if cache:
        chips_top.append(chip("prefix cache " + ("on" if cache.get("enable_prefix_caching") == "True" else "off"), "neu"))
    if engine:
        chips_top.append(chip("MTP " + ("on" if engine.get("speculative_decoding") else "off"), "neu"))
    top = (f'<header class="top"><div class="wrap"><h1>LLM benchmarks</h1><div class="sub">'
           f'<span>{len(runs)} runs ({len(bench)} speed, {n_agent} agent)</span><span>latest {esc(runs[-1]["when"])}'
           f'{" · " + esc(runs[-1]["label"]) if runs[-1]["label"] else ""}</span>{"".join(chips_top)}</div>'
           '<nav class="tabs" aria-label="Sections"><a href="#overview">Overview</a><a href="#speed">Speed</a>'
           '<a href="#agents">Agents</a><a href="#settings">Settings</a><a href="#runs">Runs</a></nav></div></header>')

    # ---- Overview ------------------------------------------------------------------
    cards = []
    if bench:
        top_row = max(latest["rows"], key=lambda r: num(r["total_out_tok_s"]) or 0)
        cards.append(card("Peak throughput, latest speed run", f'{num(top_row["total_out_tok_s"]):.0f} tok/s',
                          f'{esc(label(str(top_row["model"]), names))} at {esc(str(top_row["streams"]))} streams · '
                          f'TTFT p95 {esc(str(top_row["ttft_p95_ms"]))} ms · {esc(latest["when"])}'))
    if setups:
        best = max((s for s in setups if s["styles"]), key=lambda s: (
            sum(v["pass"] for v in s["styles"].values()) / len(s["styles"]), -sum(v["loop"] for v in s["styles"].values())))
        avg_pass = sum(v["pass"] for v in best["styles"].values()) / len(best["styles"])
        avg_loop = sum(v["loop"] for v in best["styles"].values()) / len(best["styles"])
        cards.append(card("Best agent setup", f'{avg_pass:.0f}% pass',
                          f'{esc(best["label"])} · {esc(str(best["model"]))} · loops {avg_loop:.0f}% · {esc(best["when"])}'))
    changes, old, new = settings_changes(runs)
    if old is not None:
        cards.append(card("Settings changed in the last run", str(len(changes)),
                          f'{esc(old["when"])} to {esc(new["when"])}' if changes else "nothing changed between the last two runs"))
    if engine:
        cards.append(card("Engine at the last capture", esc(str(engine.get("served_model", "?")).split("/")[-1]),
                          f'vLLM {esc(str(engine.get("version", "?")).split("+")[0])} · max context '
                          f'{esc(str(engine.get("max_model_len", "?")))} · cache mode {esc(str(cache.get("mamba_cache_mode", "n/a")))}'))
    overview = ['<section class="tab" id="tab-overview"><div class="grid">' + "".join(cards) + "</div>"]
    if setups:
        recent = setups[:4]
        overview.append("<h2>Recent agent runs</h2>" + tbl(
            ["Setup", "Model", "Native pass", "Native loop", "JSON pass", "JSON loop"],
            [[f'<b>{esc(s["label"])}</b><div class="mut">{esc(s["when"])}</div>', esc(str(s["model"])),
              pass_chip(s["styles"].get("native", {}).get("pass")), loop_chip(s["styles"].get("native", {}).get("loop")),
              pass_chip(s["styles"].get("json", {}).get("pass")), loop_chip(s["styles"].get("json", {}).get("loop"))]
             for s in recent], left=(0, 1)))
    overview.append("<h2>Run it</h2><div class=grid><div class=card><h3>Speed sweep</h3><div class=s>Synthetic load through the "
                    "gateway: tokens per second, time to first token.</div><pre>./run-bench.sh [label]</pre></div>"
                    "<div class=card><h3>Agent episodes</h3><div class=s>Do the models loop? Run with the engine idle; "
                    "5 or more repeats for a comparison.</div><pre>REPEATS=5 THINKING=off GUARD=escalating \\\n"
                    "  ./run-agents.sh my-label</pre></div></div></section>")

    # ---- Speed ---------------------------------------------------------------------
    speed = ['<section class="tab" id="tab-speed">']
    data = series(runs)
    if not data:
        speed.append('<div class="empty">No speed runs yet.</div>')
    else:
        speed.append('<p><input id="filter" type="search" placeholder="Filter by target, alias or model name" '
                     'aria-label="Filter speed results"></p><h2>Trend per target and model</h2><div class="grid">')
        for (target, model), pts in sorted(data.items()):
            last = pts[-1]
            speed.append(
                f'<div class="card filterable"><h3>{esc(label(model, names))}</h3><div class="s">{esc(target)} · '
                f'{len(pts)} runs · {esc(str(last["version"]))}</div>'
                f'<div class="v">{(str(last["max_tok_s"]) + " tok/s") if last["max_tok_s"] is not None else "n/a"}</div>'
                f'<div class="stat"><span class="s">peak throughput</span>'
                f'<span class="spark">{sparkline([p["max_tok_s"] for p in pts], 96)}</span></div>'
                f'<div class="stat"><span class="s">TTFT p95 <span class="n">'
                f'{last["ttft_p95"] if last["ttft_p95"] is not None else "n/a"} ms</span></span>'
                f'<span class="spark">{sparkline([p["ttft_p95"] for p in pts], 96)}</span></div>'
                f'<div class="s">1 stream: {last["single_tok_s"] if last["single_tok_s"] is not None else "n/a"} tok/s</div></div>')
        speed.append("</div>")
        head_cols = ["Target", "Model", "Streams", "OK", "Err", "TTFT p50 ms", "TTFT p95 ms", "ITL p50 ms",
                     "Latency p50 s", "tok/s per stream", "tok/s total"]
        rows = [[esc(str(r["target"])), esc(label(str(r["model"]), names)), r["streams"], r["ok"], r["err"], r["ttft_p50_ms"],
                 r["ttft_p95_ms"], r["itl_p50_ms"], r["latency_p50_s"], r["stream_tok_s"], r["total_out_tok_s"]]
                for r in sorted(latest["rows"], key=lambda r: (r["target"], r["model"], num(r["streams"]) or 0))]
        speed.append(f'<h2>Latest speed run <span class="mut">· {esc(latest["when"])}</span></h2>'
                     + tbl(head_cols, rows, left=(0, 1), cls="filterable"))
    speed.append("</section>")

    # ---- Agents / Settings / Runs ------------------------------------------------------
    agents = '<section class="tab" id="tab-agents">' + render_agents(runs, names) + "</section>"
    settings = '<section class="tab" id="tab-settings">' + render_settings(runs) + "</section>"
    run_rows = []
    for r in reversed(runs):
        kinds = (chip("speed", "acc") if r["rows"] else "") + " " + (chip("agents", "good") if r.get("agents") else "")
        links = []
        if r["rows"]:
            links.append(f'<a href="{esc(r["dir"])}/summary.md">summary</a>')
        run_rows.append([esc(r["when"]), esc(r["label"]), kinds,
                         len(r["rows"]) or "", sum(len(a.get("runs", [])) for a in r.get("agents", [])) or "",
                         chip("settings", "neu") if r["meta"].get("settings") else "", " · ".join(links)])
    runs_sec = ('<section class="tab" id="tab-runs">' + tbl(["When", "Label", "Kind", "Speed rows", "Agent runs", "Settings", "Files"],
                                                         run_rows, left=(0, 1, 2)) + "</section>")
    return head + top + '<main class="wrap">' + "".join(overview) + "".join(speed) + agents + settings + runs_sec \
        + "</main>" + PAGE_JS + "</body></html>"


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

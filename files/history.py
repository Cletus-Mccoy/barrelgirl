#!/usr/bin/env python3
"""Build a static history page from every benchmark run under a results dir.

Usage: history.py <results-dir>
Reads <results-dir>/<YYYYmmdd-HHMMSS[-label]>/<target>__<model>.json (GuideLLM
reports, plus an optional meta.json per run) and writes index.html and
history.json next to the run directories. One small inline script (row filter), no external assets.
"""
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from summarize import rows_for  # noqa: E402

RUN_RE = re.compile(r"^(\d{8})-(\d{6})(?:-(.+))?$")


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
        rows = []
        for f in sorted(d.glob("*.json")):
            if f.name == "meta.json":
                continue
            try:
                rows.extend(rows_for(f))
            except (ValueError, OSError):
                continue
        if not rows:
            continue
        stamp = f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:]} {m.group(2)[:2]}:{m.group(2)[2:4]}"
        runs.append({"dir": d.name, "when": stamp, "label": m.group(3) or "", "meta": meta, "rows": rows})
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
    latest = runs[-1]
    parts.append(f'<p class="mut">{len(runs)} runs; latest {esc(latest["when"])}'
                 f'{" (" + esc(latest["label"]) + ")" if latest["label"] else ""}. '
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
    parts.append("<h2>Runs</h2><div class=wrap>")
    run_rows = [[esc(r["when"]), esc(r["label"]), len(r["rows"]),
                 f'<a href="{esc(r["dir"])}/summary.md">summary</a>'] for r in reversed(runs)]
    parts.append(table(["when", "label", "rows", "files"], run_rows) + "</div>")
    parts.append(FILTER_JS + "</main></body></html>")
    return "".join(parts)


def main():
    root = Path(sys.argv[1])
    runs = load_runs(root)
    (root / "index.html").write_text(render(runs))
    (root / "history.json").write_text(json.dumps(
        [{"run": r["dir"], "when": r["when"], "label": r["label"], "meta": r["meta"], "rows": r["rows"]}
         for r in runs], indent=1))
    print(f"history: {len(runs)} runs -> {root / 'index.html'}")


if __name__ == "__main__":
    main()

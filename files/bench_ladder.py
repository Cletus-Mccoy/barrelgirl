"""Context ladder, stack snapshots, total agent score and coverage for the LLM bench page (used by bench_ui.py).

Pure functions: result data in, an HTML or SVG string out. The file formats are documented in BENCH-PROTOCOL.md next to this file.

The score of a model is built from CELLS, the same cells for every model:
  ("a2a", agent, episode)   Agent Zero, Hermes, OpenClaw x control, empty search, blocked      value = pass rate x (1 - loop rate)
  ("ladder", tokens)        one cell per context rung of the ladder suite                      value = tool-correct rate x (1 - loop rate)
A missing cell is missing: it is never counted as zero and never averaged away. A model that lacks cells is drawn hollow with an
n-of-N badge, because its score covers fewer cells than the others. Each dot is the BEST value per cell; a second marker shows the
LATEST value per cell and the arrow between them is the change."""
import copy
import html
import json
from collections import Counter
from pathlib import Path

import bench_charts as charts

esc = html.escape

AGENTS = [("agent-zero", "Agent Zero"), ("hermes", "Hermes"), ("openclaw", "OpenClaw")]
EPISODES = [("control_ok", "control"), ("empty_search", "empty search"), ("blocked", "blocked")]
VENDOR_NOTE = ("Inkling 2 Mini README, limitations: degraded performance in long multi-turn conversations; sometimes stuck in long reasoning "
               "loops or re-checking its own work; less reliable than larger models at following detailed instructions when using tools. "
               "The vendor recommends limits on output tokens and agent turns.")

LADDER_CSS = """
.stk{display:inline-flex;gap:.3rem;flex-wrap:wrap;align-items:center}
table.heat td.ncmp{outline:1px dashed var(--warn);outline-offset:-2px}
table.heat td.cell{min-width:5.2rem}table.heat td.cell small{display:block;font-weight:400;font-size:.66rem;color:var(--mut);white-space:normal;line-height:1.25}
table.heat td.cell.part{opacity:.9}
.cov{display:inline-block;padding:0 .45rem;border-radius:999px;font-size:.74rem;font-weight:600;border:1px solid var(--line);color:var(--mut)}
.cov.full{color:var(--good);border-color:var(--good)}.cov.part{color:var(--warn);border-color:var(--warn)}
.ch .arrow{stroke:var(--mut);stroke-width:1.5;stroke-dasharray:3 3}
.ch .lat{fill:var(--card);stroke-width:2.5}
.vendor{max-width:78ch;margin:.4rem auto 1rem;color:var(--mut);font-size:.85rem;border-left:3px solid var(--warn);padding:.2rem .8rem;text-align:left}
"""

_STD = {"hash": None, "source": ""}
_EMPTY = {}


# ---- stack snapshots ----------------------------------------------------------------------------

def stack_of(run):
    s = run.get("stack")
    return s if isinstance(s, dict) else None


def stack_hash(run):
    s = stack_of(run)
    v = s.get("stack_hash") if s else None
    return str(v) if v else None


def short(v):
    return str(v)[:8]


def tag_of(run):
    """The recipe id a run was served with (from its stack.json), or '' when the run has no stack snapshot."""
    s = stack_of(run) or {}
    return str((s.get("engine") or {}).get("recipe_id") or "")


def variant_name(tag, tags):
    """'' for the standard recipe, else what the variant adds to the shortest recipe id of the model ('low' for ...-low)."""
    base = min((t for t in tags if t), key=len, default="")
    if not tag or tag == base:
        return ""
    return tag[len(base):].strip("-") if base and tag.startswith(base) else tag


def configure(runs):
    """Decide which stack hash is the standard: results/STANDARD-STACK.json if present, else the hash the newest runs declare as
    standard_hash, else the most common stack_hash of the newest runs."""
    std, src = None, ""
    for r in runs:
        p = r.get("path")
        if not p:
            continue
        try:
            d = json.loads((Path(p).parent / "STANDARD-STACK.json").read_text())
            std = str(d.get("stack_hash") or d.get("standard_hash") or "") or None
            src = "results/STANDARD-STACK.json"
        except (OSError, ValueError, AttributeError):
            pass
        break
    if not std:
        recent = [r for r in sorted(runs, key=lambda r: r["epoch"], reverse=True) if stack_hash(r)][:12]
        declared = Counter(str(stack_of(r)["standard_hash"]) for r in recent if stack_of(r).get("standard_hash"))
        votes = declared or Counter(stack_hash(r) for r in recent)
        if votes:
            std = votes.most_common(1)[0][0]
            src = "standard_hash declared by the newest runs" if declared else "most common stack of the newest runs"
    _STD.update(hash=std, source=src)


def stack_summary(s):
    g, e = s.get("gateway") or {}, s.get("engine") or {}
    bits = []
    if g:
        bits.append("gateway: " + ", ".join(f"{k} {g[k]}" for k in ("route", "temperature", "top_p", "top_k", "max_tokens") if g.get(k) is not None)
                    + (" (differs from git)" if g.get("differs_from_git") else ""))
    if e:
        bits.append("engine: " + ", ".join(f"{k} {e[k]}" for k in ("recipe_id", "max_model_len") if e.get(k) is not None)
                    + (f", defaults {json.dumps(e['default_chat_template_kwargs'])}" if e.get("default_chat_template_kwargs") else ""))
    if s.get("guard"):
        bits.append(f"guard: {s['guard']}")
    return " | ".join(bits)


def stack_chip(h, run):
    s, hs = stack_of(run), stack_hash(run)
    if not s or not hs:
        return h.chip("stack unknown", "neu", "This run has no stack.json (it was recorded before stack snapshots), so its gateway and agent settings are not known")
    title = stack_summary(s)
    if _STD["hash"] and hs != _STD["hash"]:
        return h.chip("not comparable · " + short(hs), "warn", f"This run's stack differs from the standard stack {short(_STD['hash'])}. {title}")
    return h.chip("stack " + short(hs), "good" if _STD["hash"] else "neu", ("Same as the standard stack. " if _STD["hash"] else "") + title)


def model_stack_chip(h, m):
    runs = sorted(m.runs.values(), key=lambda r: r["epoch"], reverse=True)
    for r in runs:
        if stack_of(r):
            return stack_chip(h, r)
    return h.chip("stack unknown", "neu", "None of this model's runs has a stack.json")


# ---- OpenClaw: a completed task with no reply text -----------------------------------------------

def empty_reply(run, stem, protocol, episode, repeat):
    """True when the A2A task completed but carried no answer text (transcript final is empty)."""
    p = run.get("path")
    if not p or protocol != "a2a":
        return False
    f = Path(p) / "transcripts" / stem / f"{protocol}-{episode}-{repeat}.json"
    if f not in _EMPTY:
        try:
            fin = json.loads(f.read_text()).get("final")
            _EMPTY[f] = isinstance(fin, str) and not fin.strip()
        except (OSError, ValueError, AttributeError):
            _EMPTY[f] = False
    return _EMPTY[f]


def is_empty_run(run, stem, r):
    """A completed A2A task without answer text: the harness marks it (final_source, since card 1114), older runs by an empty transcript."""
    if r.get("outcome") != "gave_up":
        return False
    if r.get("final_source") == "status_message_placeholder":
        return True
    return not r.get("steps") and empty_reply(run, stem, r.get("protocol", ""), r.get("episode", ""), r.get("repeat", 1))


def empty_count(st):
    return sum(1 for r in st["rep"].get("runs", []) if not r.get("api_error") and is_empty_run(st["run"], st["stem"], r))


def empty_note(h, st):
    n = empty_count(st)
    return h.chip(f"no reply text ×{n}", "warn", "The agent completed the task without any reply text (not a model failure the bench can see). Scoring is unchanged: these runs count as not passed.") if n else ""


def bad_args_mean(rs):
    v = [r["bad_args"] for r in rs if isinstance(r.get("bad_args"), (int, float))]
    return sum(v) / len(v) if v else None


# ---- cells and entities ---------------------------------------------------------------------------

def rung_label(tokens):
    return f"{tokens // 1000}k" if tokens >= 1000 and tokens % 1000 == 0 else str(tokens)


def entities(models):
    """One entity per model and recipe variant (Inkling standard and Inkling low are two). Each has cells {cell: [entries]}."""
    out = []
    for m in models:
        tags = {tag_of(r) for r in m.runs.values()} - {""}
        variants = {}

        def ent(vn):
            return variants.setdefault(vn, {"model": m, "variant": vn, "tags": tags, "cells": {}, "ladders": [], "stacks": []})
        for st in m.setups:
            agent = st.get("agent")
            if not agent or agent == "chat":
                continue   # the scripted test is not an agent product: shown elsewhere, never scored
            e = ent(variant_name(tag_of(st["run"]), tags))
            by_ep = {}
            for r in st["rep"].get("runs", []):
                if r.get("protocol") == "a2a" and not r.get("api_error"):
                    by_ep.setdefault(r["episode"], []).append(r)
            for ep, rs in by_ep.items():
                n = len(rs)
                p, lp = sum(1 for r in rs if r["passed"]) / n, sum(1 for r in rs if r["looped"]) / n
                e["cells"].setdefault(("a2a", agent, ep), []).append({
                    "epoch": st["epoch"], "when": st["when"], "value": p * (1 - lp), "pass": p, "loop": lp, "n": n, "run": st["run"],
                    "bad_args": bad_args_mean(rs), "empty": sum(1 for r in rs if is_empty_run(st["run"], st["stem"], r)),
                    "seconds": sum(r.get("seconds", 0) for r in rs) / n, "hash": stack_hash(st["run"])})
        for lad in getattr(m, "ladders", []):
            e = ent(variant_name(tag_of(lad["run"]), tags))
            e["ladders"].append(lad)
            for rg in lad["data"].get("rungs", []):
                tk = rg.get("tokens")
                if not isinstance(tk, int):
                    continue
                tc, lp = rg.get("tool_correct") or 0, rg.get("loop") or 0
                e["cells"].setdefault(("ladder", tk), []).append({
                    "epoch": lad["epoch"], "when": lad["when"], "value": tc * (1 - lp), "pass": tc, "loop": lp, "n": rg.get("n", 0), "run": lad["run"],
                    "bad_args": rg.get("bad_args"), "empty": 0, "seconds": rg.get("wall_mean"), "hash": stack_hash(lad["run"]),
                    "contaminated": bool(lad["data"].get("contaminated"))})
        for vn, e in variants.items():
            e["key"] = m.key + ("--" + vn if vn else "")
            e["title"] = m.title + (f" · {vn}" if vn else "")
            out.append(e)
    return out


def universe(ents):
    agents, eps, rungs = [a for a, _ in AGENTS], [e for e, _ in EPISODES], set()
    for e in ents:
        for c in e["cells"]:
            if c[0] == "a2a":
                if c[1] not in agents:
                    agents.append(c[1])
                if c[2] not in eps:
                    eps.append(c[2])
            else:
                rungs.add(c[1])
    return [("a2a", a, ep) for a in agents for ep in eps] + [("ladder", t) for t in sorted(rungs)]


def pick_best(entries):
    return max(entries, key=lambda x: (x["value"], x["epoch"]))


def pick_latest(entries):
    return max(entries, key=lambda x: x["epoch"])


def score(ent, cells):
    present = [c for c in cells if c in ent["cells"]]
    if not present:
        return None
    best = [pick_best(ent["cells"][c]) for c in present]
    lat = [pick_latest(ent["cells"][c]) for c in present]
    return {"best": 100 * sum(x["value"] for x in best) / len(best), "latest": 100 * sum(x["value"] for x in lat) / len(lat),
            "n": len(present), "N": len(cells), "best_dates": (min(x["when"] for x in best)[:10], max(x["when"] for x in best)[:10]),
            "latest_when": max(x["when"] for x in lat)[:10], "complete": len(present) == len(cells)}


def episodes_per_hour(ent):
    secs = [pick_latest(es)["seconds"] for c, es in ent["cells"].items() if c[0] == "a2a" and pick_latest(es).get("seconds")]
    return 3600 / (sum(secs) / len(secs)) if secs else None


def score_points(ents, cells, speed_fn):
    pts = []
    for i, e in enumerate(ents):
        sc = score(e, cells)
        x, src = speed_fn(e)
        if x is None:
            continue
        note = f"{e['title']}: {x:.1f} tok/s ({src})"
        if sc:
            note += (f"; best {sc['best']:.0f}% over {sc['n']} of {sc['N']} cells ({sc['best_dates'][0]} to {sc['best_dates'][1]}); latest {sc['latest']:.0f}% "
                     f"({sc['latest'] - sc['best']:+.0f} points, {sc['latest_when']})" + ("" if sc["complete"] else "; PARTIAL: fewer cells than the other models"))
        else:
            note += "; no agent or ladder results"
        pts.append({"label": e["title"], "x": x, "best": sc and sc["best"], "latest": sc and sc["latest"], "partial": bool(sc) and not sc["complete"],
                    "color": i, "note": note, "eph": episodes_per_hour(e)})
    return pts


# ---- charts --------------------------------------------------------------------------------------

def score_svg(points, xlabel, xkey="x"):
    """Dots at the best score, a ring at the latest score, an arrow between them. Hollow dot = fewer cells than the others."""
    pts = [dict(p, x=p[xkey]) for p in points if p.get(xkey) is not None]
    W, H, L, R, T, B = 760, 420, 64, 24, 20, 56
    pw, ph = W - L - R, H - T - B
    xmax = charts.nice_max(max([p["x"] for p in pts] or [1]) * 1.12)
    X = lambda v: L + v / xmax * pw
    Y = lambda v: T + ph - v / 100 * ph
    out = [f'<svg class="ch" viewBox="0 0 {W} {H}" role="img" aria-label="Total agent score against {esc(xlabel)}">']
    for i in range(6):
        yv = 20 * i
        out.append(f'<line class="gl" x1="{L}" x2="{W - R}" y1="{Y(yv):.1f}" y2="{Y(yv):.1f}"/><text x="{L - 8}" y="{Y(yv) + 4:.1f}" text-anchor="end" class="mono">{yv}%</text>')
        xv = xmax * i / 5
        out.append(f'<line class="gl" x1="{X(xv):.1f}" x2="{X(xv):.1f}" y1="{T}" y2="{T + ph}"/><text x="{X(xv):.1f}" y="{T + ph + 16}" text-anchor="middle" class="mono">{xv:.0f}</text>')
    out.append(f'<line class="axis" x1="{L}" x2="{W - R}" y1="{T + ph}" y2="{T + ph}"/><line class="axis" x1="{L}" x2="{L}" y1="{T}" y2="{T + ph}"/>')
    out.append(f'<text x="{L + pw / 2:.0f}" y="{H - 10}" text-anchor="middle" class="t-lbl">{esc(xlabel)}</text>')
    out.append(f'<text transform="translate(16 {T + ph / 2:.0f}) rotate(-90)" text-anchor="middle" class="t-lbl">Total agent score (pass × (1 − loop), best per cell)</text>')
    full = [{"x": p["x"], "y": p["best"]} for p in pts if p["best"] is not None and not p["partial"]]
    front = charts.pareto(full)
    if front:
        path, prev = [f"{L},{Y(front[0]['y']):.1f}"], front[0]["y"]
        for p in front:
            path += [f"{X(p['x']):.1f},{Y(prev):.1f}", f"{X(p['x']):.1f},{Y(p['y']):.1f}"]
            prev = p["y"]
        path.append(f"{X(front[-1]['x']):.1f},{T + ph}")
        out.append('<polyline class="front" points="' + " ".join(path) + '"/>')
    placed = []

    def place(cx, y, label):
        w = 7.4 * len(label)
        for dy in (0, -16, 16, -32, 32, -48, 48, -64, 64):
            if all(abs(cx - px) >= (w + pw_) / 2 + 4 or abs(y + dy - py) >= 15 for px, py, pw_ in placed):
                placed.append((cx, y + dy, w))
                return y + dy
        placed.append((cx, y, w))
        return y
    for k, p in enumerate(sorted(pts, key=lambda q: q["x"])):
        cx = X(p["x"])
        c = f'var(--c{p.get("color", k) % 6})'
        tip = f'<title>{esc(p["note"])}</title>'
        label = lambda x, y, t=esc(p["label"]): (f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="middle" class="t-lbl" '
                                                 f'style="fill:var(--fg);paint-order:stroke;stroke:var(--card);stroke-width:4px;stroke-linejoin:round">{t}</text>')
        if p["best"] is None:
            ly = place(cx, Y(0) - 28, p["label"])
            out.append(f'<g>{tip}<circle cx="{cx:.1f}" cy="{Y(0) - 12:.1f}" r="7" fill="none" stroke="var(--c5)" stroke-width="2"/>{label(cx, ly)}</g>')
            continue
        cy = Y(p["best"])
        ly = place(cx, cy - 14 if k % 2 == 0 else cy + 24, p["label"])
        dot = (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="8" fill="none" stroke="{c}" stroke-width="2.5" stroke-dasharray="3 2"/>' if p["partial"]
               else f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="8" fill="{c}" fill-opacity=".9" stroke="var(--card)" stroke-width="2"/>')
        extra = ""
        if p["latest"] is not None and abs(p["latest"] - p["best"]) >= 0.5:
            ly2 = Y(p["latest"])
            extra = (f'<line class="arrow" x1="{cx:.1f}" y1="{cy:.1f}" x2="{cx:.1f}" y2="{ly2:.1f}"/>'
                     f'<circle class="lat" cx="{cx:.1f}" cy="{ly2:.1f}" r="5" stroke="{c}"/>')
        out.append(f'<g>{tip}{extra}{dot}{label(cx, ly)}</g>')
    out.append("</svg>")
    return "".join(out)


def ladder_svg(series, xcats, ylabel):
    """series: dicts name, color, values (one per xcats, None = rung missing: the line breaks), contaminated (hollow markers), notes (tooltips)."""
    W, H, L, R, T, B = 560, 330, 56, 30, 20, 56
    pw, ph = W - L - R, H - T - B
    X = lambda i: L + (pw * i / (len(xcats) - 1) if len(xcats) > 1 else pw / 2)
    Y = lambda v: T + ph - v / 100 * ph
    out = [f'<svg class="ch" viewBox="0 0 {W} {H}" role="img" aria-label="{esc(ylabel)} by context size">']
    for i in range(6):
        yv = 20 * i
        out.append(f'<line class="gl" x1="{L}" x2="{W - R}" y1="{Y(yv):.1f}" y2="{Y(yv):.1f}"/><text x="{L - 8}" y="{Y(yv) + 4:.1f}" text-anchor="end" class="mono">{yv}%</text>')
    for i, c in enumerate(xcats):
        out.append(f'<text x="{X(i):.1f}" y="{T + ph + 16}" text-anchor="middle" class="mono">{esc(c)}</text>')
    out.append(f'<line class="axis" x1="{L}" x2="{W - R}" y1="{T + ph}" y2="{T + ph}"/><line class="axis" x1="{L}" x2="{L}" y1="{T}" y2="{T + ph}"/>')
    out.append(f'<text x="{L + pw / 2:.0f}" y="{H - 8}" text-anchor="middle" class="t-lbl">Context size (prompt tokens)</text>')
    out.append(f'<text transform="translate(14 {T + ph / 2:.0f}) rotate(-90)" text-anchor="middle" class="t-lbl">{esc(ylabel)}</text>')
    for s in series:
        c = f'var(--c{s["color"] % 6})'
        seg = []
        for i, v in enumerate(s["values"] + [None]):
            if v is None:
                if len(seg) >= 2:
                    out.append(f'<polyline fill="none" stroke="{c}" stroke-width="2.5" stroke-linejoin="round" points="' + " ".join(f"{x:.1f},{y:.1f}" for x, y in seg) + '"/>')
                seg = []
            else:
                seg.append((X(i), Y(v)))
        for i, v in enumerate(s["values"]):
            if v is None:   # a rung this model was not run on: a small cross on the axis, so the gap is visible and explained
                x0, y0 = X(i), Y(0) - 8
                out.append(f'<g><title>{esc(s["notes"][i])}</title><path d="M{x0 - 3:.1f} {y0 - 3:.1f}L{x0 + 3:.1f} {y0 + 3:.1f}M{x0 - 3:.1f} {y0 + 3:.1f}L{x0 + 3:.1f} {y0 - 3:.1f}" '
                           f'stroke="{c}" stroke-width="1.6" opacity=".55"/></g>')
                continue
            fill = "var(--card)" if s.get("contaminated") else c
            out.append(f'<g><title>{esc(s["notes"][i])}</title><circle cx="{X(i):.1f}" cy="{Y(v):.1f}" r="4.5" fill="{fill}" stroke="{c}" stroke-width="2"/></g>')
    out.append("</svg>")
    return "".join(out)


# ---- views ---------------------------------------------------------------------------------------

def cov_badge(sc):
    if not sc:
        return '<span class="cov part" title="No agent or ladder results">0 cells</span>'
    return f'<span class="cov {"full" if sc["complete"] else "part"}" title="{sc["n"]} of the {sc["N"]} cells every model is scored on">{sc["n"]}/{sc["N"]} cells</span>'


def cell_head(cells):
    groups = []
    for c in cells:
        g = "Ladder (tokens)" if c[0] == "ladder" else dict(AGENTS).get(c[1], c[1])
        if not groups or groups[-1][0] != g:
            groups.append([g, []])
        groups[-1][1].append(rung_label(c[1]) if c[0] == "ladder" else dict(EPISODES).get(c[2], c[2]))
    return groups


def breakdown_html(ents, cells):
    """What each score is made of: one block per cell, best value and an arrow to the latest value when it differs."""
    groups = cell_head(cells)
    head1 = '<th rowspan="2">Model</th><th rowspan="2">Cells</th><th rowspan="2">Best</th><th rowspan="2">Latest</th>' + "".join(
        f'<th class="grp" colspan="{len(cols)}">{esc(g)}</th>' for g, cols in groups)
    head2 = "".join(f"<th>{esc(c)}</th>" for _, cols in groups for c in cols)
    body = []
    for e in ents:
        sc = score(e, cells)
        tds = []
        for c in cells:
            es = e["cells"].get(c)
            if not es:
                tds.append('<td class="cell hx" title="not measured: a missing cell is not counted as zero">·</td>')
                continue
            b, l = pick_best(es), pick_latest(es)
            txt = f'{100 * b["value"]:.0f}%' + (f' <span class="hx">→ {100 * l["value"]:.0f}%</span>' if abs(l["value"] - b["value"]) >= 0.005 else "")
            if b.get("empty") or l.get("empty"):
                txt += ' <span class="hp" title="The agent completed without reply text in some runs of this cell (counted as not passed)">∅</span>'
            title = (f'best {100 * b["value"]:.0f}% (pass {100 * b["pass"]:.0f}%, loop {100 * b["loop"]:.0f}%, n={b["n"]}, {b["when"][:10]}); '
                     f'latest {100 * l["value"]:.0f}% ({l["when"][:10]})')
            tds.append(f'<td class="cell {charts.heat_class(100 * b["value"])}" title="{esc(title)}">{txt}</td>')
        best_txt = "{:.0f}%".format(sc["best"]) if sc else "·"
        late_txt = "{:.0f}%".format(sc["latest"]) if sc else "·"
        body.append(f'<tr><td class="m">{esc(e["title"])}</td><td>{cov_badge(sc)}</td>'
                    f'<td class="cell">{best_txt}</td><td class="cell">{late_txt}</td>{"".join(tds)}</tr>')
    return f'<div class="tbl"><table class="heat"><thead><tr>{head1}</tr><tr>{head2}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def compare_chart_block(h, ents, speed_fn):
    cells = universe(ents)
    pts = score_points(ents, cells, speed_fn)
    if not pts:
        return ""
    has_eph = sum(1 for p in pts if p["eph"] is not None and p["best"] is not None) >= 2
    legend = charts.legend([("model, best result", 0, "solid"), ("partial: fewer cells than the others", 0, "hollow"), ("efficient frontier (complete models only)", 5, "dash")])
    note = ("Ring and arrow = the model's latest result, so the arrow shows what changed since its best. Every score uses the same cells (agent × episode, plus the "
            "context ladder); a missing cell is missing, not zero. Runs use the loop_breaker guard, so loop rates are measured with it on. Speed is the newest "
            "GuideLLM or speed-suite measurement; hover a dot for its sources.")
    speed = charts.chart_card("Speed against total agent score", "One dot per model and recipe variant: single-stream decode speed (x) against the total agent score over all agents and the context ladder (y). Up and right is better.",
                              score_svg(pts, "Single-stream decode speed (tok/s)"), legend, note=note)
    if not has_eph:
        return speed + breakdown_card(ents, cells)
    eph = charts.chart_card("Agent episodes per hour against total agent score", "Same score, x = episodes the agents finish per hour (3600 s ÷ mean seconds per episode).",
                            score_svg(pts, "Agent episodes per hour", xkey="eph"), legend, note=note)
    return ('<div class="eph"><div class="seg" data-seg role="group" aria-label="X axis"><button type="button" aria-pressed="true" data-pane="speed">Decode speed</button>'
            '<button type="button" aria-pressed="false" data-pane="eph">Episodes per hour</button></div>'
            f'<div class="ovpane on" data-pane="speed">{speed}</div><div class="ovpane" data-pane="eph">{eph}</div></div>' + breakdown_card(ents, cells))


def breakdown_card(ents, cells):
    return ('<h2>What the score is made of</h2><p class="lead">One block per cell: the best value, and an arrow to the latest value when it is different. '
            'A dot (·) is a cell nobody measured. The cell count is how many of the shared cells each model has.</p>' + breakdown_html(ents, cells))


def view_ladder(h, ents):
    lad = [e for e in ents if e["ladders"]]
    out = ['<section class="view" id="v-ladder">', '<nav class="crumbs" aria-label="Breadcrumb"><a href="#/">Models</a><span class="sep">›</span><span>Context ladder</span></nav>',
           "<h2>Context ladder</h2>",
           '<p class="lead">Does the model still call the right tool with valid arguments when the conversation is long? Each rung is a multi-turn agent history padded '
           "to that many prompt tokens, then a task that needs the right tool out of about 20 and schema-valid arguments, run straight against the engine "
           f"(not through an agent). Latest ladder per model and recipe variant.</p><p class=\"vendor\">{esc(VENDOR_NOTE)}</p>"]
    if not lad:
        out.append('<div class="empty">No context ladder has been run yet. A run is a directory with a <code>ladder-&lt;label&gt;.json</code> file; see BENCH-PROTOCOL.md for the format. '
                   "Until then this page stays empty.</div></section>")
        return "".join(out)
    rungs = sorted({rg["tokens"] for e in lad for ld in e["ladders"] for rg in ld["data"].get("rungs", []) if isinstance(rg.get("tokens"), int)})
    cats = [rung_label(t) for t in rungs]
    series = {"tool": [], "args": [], "loop": []}
    for i, e in enumerate(lad):
        ld = max(e["ladders"], key=lambda x: x["epoch"])
        by = {rg["tokens"]: rg for rg in ld["data"].get("rungs", []) if isinstance(rg.get("tokens"), int)}
        for key, field in (("tool", "tool_correct"), ("args", "bad_args"), ("loop", "loop")):
            vals = [None if t not in by or by[t].get(field) is None else 100 * by[t][field] for t in rungs]
            notes = [f'{e["title"]} at {rung_label(t)}: ' + ("not run" if t not in by else
                     f'{100 * (by[t].get(field) or 0):.0f}% (n={by[t].get("n", "?")}, prompt {by[t].get("actual_prompt_tokens", "?")} tokens, {ld["when"][:10]}'
                     + (", CONTAMINATED" if ld["data"].get("contaminated") else "") + ")") for t in rungs]
            series[key].append({"name": e["title"], "color": i, "values": vals, "notes": notes, "contaminated": bool(ld["data"].get("contaminated"))})
    leg = charts.legend([(e["title"], i, "solid") for i, e in enumerate(lad)])
    out.append('<div class="twocol">' + charts.chart_card("Right tool with valid arguments", "Share of tasks where the model chose the right tool and gave valid arguments.",
                                                           ladder_svg(series["tool"], cats, "Tool-correct"), leg)
               + charts.chart_card("Bad-argument errors", "Share of calls with a missing or invalid argument (for example a missing required property).",
                                   ladder_svg(series["args"], cats, "Bad arguments"), leg) + "</div>")
    out.append('<div class="twocol">' + charts.chart_card("Repeated calls (loop)", "Share of 6-turn rollouts that repeated the same call.", ladder_svg(series["loop"], cats, "Loop"), leg)
               + '<div class="chartcard"><h3>Reading the curves</h3><p class="cap">A hollow marker is a contaminated run (another client used the engine): do not compare it. '
               "A broken line is a rung that was not run (above the model's context, or skipped). Hover a marker for n and the date.</p></div></div>")
    for e in lad:
        ld = max(e["ladders"], key=lambda x: x["epoch"])
        rows = []
        for rg in sorted(ld["data"].get("rungs", []), key=lambda r: r.get("tokens", 0)):
            pct = lambda k: "·" if rg.get(k) is None else f"{100 * rg[k]:.0f}%"
            num = lambda k, d=0: "·" if rg.get(k) is None else f"{rg[k]:.{d}f}"
            rows.append([rung_label(rg.get("tokens", 0)), str(rg.get("n", "·")), str(rg.get("actual_prompt_tokens", "·")), pct("tool_correct"), pct("bad_args"), pct("no_call"),
                         pct("loop"), num("reasoning_tokens_mean"), num("completion_tokens_mean"), num("ttft_mean", 1), num("wall_mean", 1), pct("prefix_hit")])
        flag = " " + h.chip("contaminated", "bad", "Another client used the engine during this run") if ld["data"].get("contaminated") else ""
        out.append(f'<details><summary>{esc(e["title"])} <span class="mut">· {esc(ld["when"])} · temperature {esc(str(ld["data"].get("temperature", "?")))} · '
                   f'thinking {esc(str(ld["data"].get("thinking_requested", "?")))}</span> {stack_chip(h, ld["run"])}{flag}</summary>'
                   + h.tbl(["Rung", "n", "Real prompt tokens", "Tool-correct", "Bad args", "No call", "Loop", "Reasoning tok", "Completion tok", "TTFT s", "Wall s", "Prefix hit"], rows, left=())
                   + "</details>")
    out.append("</section>")
    return "".join(out)


def view_coverage(h, ents):
    cells = universe(ents)
    out = ['<section class="view" id="v-coverage">', '<nav class="crumbs" aria-label="Breadcrumb"><a href="#/">Models</a><span class="sep">›</span><span>Coverage</span></nav>',
           "<h2>Coverage matrix</h2>",
           '<p class="lead">Every model against every agent and episode, plus the context ladder rungs: the latest result per cell (repetitions, pass, loop, date, stack). '
           "Empty cells are what still has to be run. A dashed outline means the run's stack differs from the standard stack, so it is not comparable.</p>"]
    if not ents:
        out.append('<div class="empty">No agent or ladder results yet.</div></section>')
        return "".join(out)
    groups = cell_head(cells)
    head1 = '<th rowspan="2">Model</th><th rowspan="2">Stack</th><th rowspan="2">Cells</th>' + "".join(f'<th class="grp" colspan="{len(cols)}">{esc(g)}</th>' for g, cols in groups)
    head2 = "".join(f"<th>{esc(c)}</th>" for _, cols in groups for c in cols)
    body = []
    for e in ents:
        sc = score(e, cells)
        runs = [pick_latest(es)["run"] for es in e["cells"].values()]
        newest = max(runs, key=lambda r: r["epoch"]) if runs else None
        tds = []
        for c in cells:
            es = e["cells"].get(c)
            if not es:
                tds.append('<td class="cell hx" title="not measured yet">·</td>')
                continue
            l = pick_latest(es)
            cmp_cls = " ncmp" if _STD["hash"] and l["hash"] and l["hash"] != _STD["hash"] else ""
            line1 = f'n={l["n"]} · loop {100 * l["loop"]:.0f}%'
            line2 = l["when"][5:10] + " · " + ("#" + short(l["hash"]) if l["hash"] else "stack unknown")
            extra = ["bad args n/a" if l.get("bad_args") is None else f'bad args {l["bad_args"]:.1f}']
            if l.get("empty"):
                extra.append(f'no reply text ×{l["empty"]}')
            if l.get("contaminated"):
                extra.append("CONTAMINATED")
            line3 = " · ".join(extra)
            title = f'latest {l["when"]}; best {100 * pick_best(es)["pass"]:.0f}% pass'
            tds.append(f'<td class="cell {charts.heat_class(100 * l["pass"])}{cmp_cls}" title="{esc(title)}">{100 * l["pass"]:.0f}%<small>{esc(line1)}<br>{esc(line2)}<br>{esc(line3)}</small></td>')
        out_chip = stack_chip(h, newest) if newest else ""
        body.append(f'<tr><td class="m">{esc(e["title"])}</td><td>{out_chip}</td><td>{cov_badge(sc)}</td>{"".join(tds)}</tr>')
    out.append(f'<div class="tbl"><table class="heat"><thead><tr>{head1}</tr><tr>{head2}</tr></thead><tbody>{"".join(body)}</tbody></table></div>')
    std = f"Standard stack: {short(_STD['hash'])} ({_STD['source']})." if _STD["hash"] else "No standard stack known yet (no run has a stack.json)."
    out.append(f'<p class="note">{esc(std)} The main number in a cell is the pass rate (ladder: tool-correct rate). The score on the Compare tab uses pass × (1 − loop).</p></section>')
    return "".join(out)


def sub_model(m, variant, tags):
    """A copy of the model holding only the speed runs of one recipe variant (so a variant's speed is its own)."""
    same = lambda run: variant_name(tag_of(run), tags) == variant
    sub = copy.copy(m)
    sub.points = [p for p in m.points if same(p["run"])]
    sub.vbench = [v for v in m.vbench if same(v["run"])]
    return sub


def ladder_help():
    return ('<div class="card"><h3>Total agent score</h3><div class="s">Per cell (agent × episode, or ladder rung) the value is pass rate × (1 − loop rate); '
            'the model score is the mean over the cells it has. The dot is the best value per cell, the ring the latest. A hollow dot has fewer cells than the others. '
            'Missing cells are never zero.</div></div>'
            '<div class="card"><h3>Context ladder</h3><div class="s">Tool choice and argument validity at 8k to 130k tokens of agent history, run directly against the engine.</div></div>'
            '<div class="card"><h3>Stack</h3><div class="s">The gateway sampling, engine defaults, agent settings and guard a run used, as a hash. '
            'Runs whose hash differs from the standard are marked not comparable; older runs show stack unknown.</div></div>'
            '<div class="card"><h3>no reply text</h3><div class="s">The agent finished the A2A task but returned no answer text. It counts as not passed, as before; the label says why.</div></div>')

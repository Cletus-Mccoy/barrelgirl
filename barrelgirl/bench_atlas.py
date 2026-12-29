"""barrelgirl data layer: result folders in, one JSON-serialisable dict out (rendered by bench_atlas_page.py, used by bench_ui.render).

One unit per model and recipe variant (an "entity", from bench_ladder.entities, plus entities for models that only have speed runs).
Every entity carries the same five numbers, so any two models line up:
  speed       decode tok/s of one request at 1k context (speed suite, else GuideLLM single stream), best run and latest run
  agents      mean over the agent cells (agent x episode) of pass x (1 - loop), best per cell, latest per cell
  context     the same for the ladder rungs
  production  failed and runaway percent from reliability.json (optional, written by the usage export of card 1115)
  stack       the newest stack snapshot and whether it is the standard stack
Not-comparable results (stack hash differs from the standard) are left out of the numbers unless include_nc is set; the page embeds both
datasets and a toggle picks one. Nothing is invented: a missing number is None and the page draws a gap.
"""
import json
import re
from collections import Counter
from pathlib import Path

import bench_ladder as lad
import bench_ui as ui

SIZES = ("1k", "16k", "80k", "120k")
RUNAWAY_BUCKET = "80k+"


import stamp as _stamp  # noqa: E402  (the standard stack definition lives with the stamper)

# The standard protocol on another engine (card 14): stamp.py hashes an Ollama stack with its engine kind, so a run with the
# standard sampling and guard on Ollama gets this hash. It is comparable on its own engine; the engine stays visible as its group.
ENGINE_STANDARDS = {_stamp.digest([_stamp.STANDARD_SAMPLING, _stamp.STANDARD_GUARD, {}, k]): k for k in ("ollama",)}


def ok_stack(hash_, std):
    """True when a result may be compared: its stack is the standard one (on vLLM, or the standard protocol on another engine),
    or nothing is known (old runs) or no standard exists."""
    return not hash_ or not std or hash_ == std or hash_ in ENGINE_STANDARDS


def num(v, nd=1):
    return None if v is None else round(float(v), nd)


# ---- entities --------------------------------------------------------------------------------------

def all_entities(models):
    """lad.entities plus an empty entity for every model and variant that only has speed runs, so no benched model is missing."""
    ents = lad.entities(models)
    have = {e["key"] for e in ents}
    for m in models:
        tags = {lad.tag_of(r) for r in m.runs.values()} - {""}
        variants = {lad.variant_name(lad.tag_of(x["run"]), tags) for x in list(m.points) + list(m.vbench)} or {""}
        for vn in sorted(variants):
            key = m.key + ("--" + vn if vn else "")
            if key in have:
                continue
            ents.append({"model": m, "variant": vn, "tags": tags, "cells": {}, "ladders": [], "stacks": [], "key": key,
                         "title": m.title + (f" · {vn}" if vn else "")})
            have.add(key)
    return sorted(ents, key=lambda e: (e["model"].title.lower(), e["variant"]))


def filtered(e, std, include_nc):
    keep = (lambda x: True) if include_nc else (lambda x: ok_stack(x.get("hash"), std))
    cells = {c: [x for x in es if keep(x)] for c, es in e["cells"].items()}
    return dict(e, cells={c: es for c, es in cells.items() if es},
                ladders=[l for l in e["ladders"] if include_nc or ok_stack(lad.stack_hash(l["run"]), std)],
                tasks=[t for t in e.get("tasks", []) if include_nc or ok_stack(lad.stack_hash(t["run"]), std)],
                utility=[u for u in e.get("utility", []) if include_nc or ok_stack(lad.stack_hash(u["run"]), std)])


# ---- speed -----------------------------------------------------------------------------------------

def vb_summary(v):
    dec = {s: num(ui.vbench_decode(v, s)) for s in SIZES}
    ttft = {s: num(ui.vbench_ttft(v, s)) for s in SIZES}
    return {"dec": dec, "ttft": ttft, "conc8": num(ui.vbench_decode(v, "1k", conc=True) or ui.vbench_decode(v, "16k", conc=True)),
            "dir": v["dir"], "when": v["when"], "epoch": v["epoch"], "hash": lad.stack_hash(v["run"]), "thinking": v.get("thinking") or "",
            "src": "speed suite"}


def gl_summary(p):
    return {"dec": {"1k": num(p["single"])}, "ttft": {"1k": num((p["ttft"] or 0) / 1000) if p["ttft"] is not None else None}, "conc8": None,
            "dir": p["dir"], "when": p["when"], "epoch": p["epoch"], "hash": lad.stack_hash(p["run"]), "thinking": "", "src": "GuideLLM single stream"}


def headline(s):
    for size in SIZES:
        if s["dec"].get(size) is not None:
            return s["dec"][size], size
    return None, ""


def speed_record(e, std, include_nc):
    sub = lad.sub_model(e["model"], e["variant"], e["tags"])
    keep = lambda run: include_nc or ok_stack(lad.stack_hash(run), std)
    sums = [vb_summary(v) for v in sub.vbench if keep(v["run"])]
    if not sums:
        sums = [gl_summary(p) for p in sub.points if p["single"] is not None and keep(p["run"])]
    sums = [s for s in sums if headline(s)[0] is not None]
    if not sums:
        return None
    best = max(sums, key=lambda s: (headline(s)[0], s["epoch"]))
    latest = max(sums, key=lambda s: s["epoch"])
    x, at = headline(best)
    lx, _ = headline(latest)
    return {"x": x, "at": at, "best": best, "latest": latest, "latest_x": lx,
            "differs": latest["dir"] != best["dir"] and lx is not None and abs(lx - x) >= 0.05 * x,
            "latest_hash_differs": bool(latest["hash"] and best["hash"] and latest["hash"] != best["hash"])}


MAX_AT_ONCE = 8
SUITE_AT_ONCE = {"single": 1, "conc8": 8}   # the levels the speed suite measures with one request type (vbench2.py)


def suite_lines(v):
    """The speed suite's lines of one run: per prompt size, decode speed by requests at once. Only sizes measured at two levels."""
    out = []
    for size in SIZES:
        got = [(n, ui.vbench_level(v, f"{row}-{size}")) for row, n in SUITE_AT_ONCE.items()]
        points = [{"n": n, "each": num(g[0]), "total": num(g[1])} for n, g in got if g]
        if len(points) > 1:
            out.append({"key": size, "label": size + " prompts", "points": points})
    return out


def sweep_line(p):
    """The GuideLLM sweep of one run and target as a line, or None with fewer than two levels up to MAX_AT_ONCE."""
    levels = {}
    for r in p["rows"]:
        n, each, total, ok = (v if isinstance(v, (int, float)) else None for v in map(r.get, ("streams", "stream_tok_s", "total_out_tok_s", "ok")))
        if n and n <= MAX_AT_ONCE and each and total and ok:
            levels[int(n)] = {"n": int(n), "each": num(each), "total": num(total)}
    return {"key": "guidellm", "label": "GuideLLM sweep", "points": [levels[n] for n in sorted(levels)]} if len(levels) > 1 else None


def concurrency_record(e, std, include_nc):
    """Decode speed against requests at once, up to 8 (card 45), or None: measured points only, nothing filled in between.

    A line never mixes runs. The suite lines come from one run, the fastest one that measured several levels; the GuideLLM sweep, whose
    prompts are its own, from the run with the most levels, the fastest on a tie."""
    sub = lad.sub_model(e["model"], e["variant"], e["tags"])
    keep = lambda run: include_nc or ok_stack(lad.stack_hash(run), std)
    suite = [(v, suite_lines(v)) for v in sub.vbench if keep(v["run"])]
    suite = [(headline(vb_summary(v))[0] or 0, v["epoch"], v, ls) for v, ls in suite if ls]
    sweeps = [(p, sweep_line(p)) for p in sub.points if keep(p["run"])]
    sweeps = [(len(l["points"]), l["points"][0]["each"], p["epoch"], p, l) for p, l in sweeps if l]
    lines = []
    if suite:
        _, _, v, ls = max(suite, key=lambda x: x[:2])
        lines += [dict(l, dir=v["dir"]) for l in ls]
    if sweeps:
        _, _, _, p, l = max(sweeps, key=lambda x: x[:3])
        lines.append(dict(l, dir=p["dir"]))
    return {"lines": lines} if lines else None


# ---- agents and context ----------------------------------------------------------------------------

def outcome_text(outcomes):
    return ", ".join(f"{k} {v}" for k, v in sorted(outcomes.items(), key=lambda kv: (-kv[1], kv[0])))


UNREACHED = {"context_too_small": "context window too small", "never_reached_model": "agent never reached the model"}


def unreached_text(outcomes):
    """Why a cell is not runnable (card 20) in plain words, '' for any other cell."""
    why = next((k.partition(":")[2] for k in outcomes if k.startswith("not_runnable:")), "")
    return UNREACHED.get(why, why)


def transcript_links(entry, agent, ep, cap=5):
    run, stem = entry["run"], entry.get("stem") or ""
    root = Path(run["path"]) / "transcripts" if run.get("path") else None
    if root is not None and not (root / stem).is_dir():   # a rebuilt report may name the directory after the agent
        stem = stem.split("__")[0] + "__" + agent
    base = root / stem if root is not None else None
    links = []
    for rep in entry.get("repeats", [])[:cap]:
        rel = f'{run["dir"]}/transcripts/{stem}/a2a-{ep}-{rep}.json'
        if base is None or (base / f"a2a-{ep}-{rep}.json").exists():
            links.append({"k": "t", "p": rel, "l": f"{ep} repetition {rep}"})
    return links


def agent_record(fe, a2a_cells):
    sc = lad.score(fe, a2a_cells)
    if not sc:
        return None
    grid, per_agent = [], {}
    for c in a2a_cells:
        es = fe["cells"].get(c)
        if not es:
            continue
        us = lad.usable(es)
        if not us:   # only runs without any reply text: shown as no data, not scored (card 1215)
            l = lad.pick_latest(es)
            grid.append({"agent": c[1], "ep": c[2], "nodata": True, "why": unreached_text(l["outcomes"]), "passed": None, "n": l["n"], "loop": None, "mode": outcome_text(l["outcomes"]),
                         "when": l["when"][:10], "dir": l["run"]["dir"], "hash": l["hash"], "partial": False, "empty": l["empty"], "no_trace": l["no_trace"],
                         "latest": None, "links": transcript_links(l, c[1], c[2])})
            continue
        b, l = lad.pick_best(us), lad.pick_latest(us)
        per_agent.setdefault(c[1], []).append(b["value"])
        grid.append({"agent": c[1], "ep": c[2], "passed": b["passed"], "n": b["n"], "loop": round(100 * b["loop"]), "mode": outcome_text(b["outcomes"]),
                     "when": b["when"][:10], "dir": b["run"]["dir"], "hash": b["hash"], "partial": b["partial"], "empty": b["empty"], "no_trace": b["no_trace"],
                     "latest": None if l is b else {"passed": l["passed"], "n": l["n"], "when": l["when"][:10]},
                     "links": transcript_links(b, c[1], c[2])})
    return {"best": num(sc["best"]), "latest": num(sc["latest"]), "n": sc["n"], "N": sc["N"], "complete": sc["complete"],
            "partial": any(g["partial"] for g in grid), "empty": sum(g["empty"] for g in grid if not g.get("nodata")),
            "nodata": sum(1 for g in grid if g.get("nodata") and not g["why"]), "unreached": sum(1 for g in grid if g.get("nodata") and g["why"]),
            "by_agent": {a: num(100 * sum(v) / len(v)) for a, v in per_agent.items()},
            "grid": grid}


def ladder_record(fe, ladder_cells):
    sc = lad.score(fe, ladder_cells)
    if not sc:
        return None
    rungs = []
    for c in ladder_cells:
        es = fe["cells"].get(c)
        if not es:
            continue
        b, l = lad.pick_best(es), lad.pick_latest(es)
        rungs.append({"tokens": c[1], "label": lad.rung_label(c[1]), "best": num(100 * b["value"]), "latest": num(100 * l["value"]), "n": b["n"],
                      "bad_args": num(None if b["bad_args"] is None else 100 * b["bad_args"]), "when": b["when"][:10], "dir": b["run"]["dir"], "hash": b["hash"]})
    ttft = None
    if fe["ladders"]:
        newest = max(fe["ladders"], key=lambda x: x["epoch"])
        big = max((r for r in newest["data"].get("rungs", []) if isinstance(r.get("tokens"), int)), key=lambda r: r["tokens"], default=None)
        ttft = num(big.get("ttft_mean")) if big else None
    return {"best": num(sc["best"]), "latest": num(sc["latest"]), "n": sc["n"], "N": sc["N"], "complete": sc["complete"], "rungs": rungs,
            "min": min((r["best"] for r in rungs), default=None), "max_tokens": max((r["tokens"] for r in rungs), default=None), "ttft_top": ttft}


def ladder2_record(fe, cells):
    """Ladder v2 (card 1116): the rung record over its own cells plus what only a multi-step session has: success, recovery, turns."""
    rec = ladder_record(fe, cells)
    if not rec:
        return None
    files = [l for l in fe["ladders"] if l["data"].get("suite") == "ladder2"]
    newest = max(files, key=lambda x: x["epoch"]) if files else None
    d = newest["data"] if newest else {}
    ss = d.get("sessions") or []
    rec.update({"session_success": num(100 * d["session_success"]) if d.get("session_success") is not None else None,
                "recovery": num(100 * d["recovery"]) if d.get("recovery") is not None else None,
                "sessions": len(ss), "turns_mean": num(sum(s.get("turns", 0) for s in ss) / len(ss)) if ss else None,
                "runaway_turns": sum(s.get("runaway_turns", 0) for s in ss), "agent_prompt": bool(d.get("agent_prompt")),
                "fixture_only": bool(d.get("fixture_only")), "when": newest["when"][:10] if newest else None, "dir": newest["dir"] if newest else None})
    rec["ttft_top"] = None
    return rec


# ---- evidence: how well a model's score is backed (card 27) -------------------------------------------
# Not how complete the bench is, but how representative the score is: only results that feed the score count (no-data and
# not runnable cells, runs that never reached the model and non-comparable stacks add nothing), a cell earns its weight times
# its repetitions over the standard's repetitions, and harder evidence weighs more. The suite and the weights are the bench
# standard (standard.py, card 29): every model is measured against the same full suite.
import standard as _std  # noqa: E402
FULL_REPS = _std.STANDARD["a2a"]["reps"]
LADDER_REPS = _std.STANDARD["ladder"]["reps"]
LADDER_WEIGHTS = _std.WEIGHTS["ladder_rung"]
LADDER2_WEIGHT, LADDER2_DEPTH, LADDER2_SESSIONS = _std.WEIGHTS["ladder2"], _std.STANDARD["ladder2"]["depth"], _std.STANDARD["ladder2"]["sessions"]
TASK_WEIGHTS = _std.WEIGHTS["task"]
TASK_PROFILES = tuple(_std.STANDARD["tasks"]["profiles"])
TASK_REPS = _std.STANDARD["tasks"]["reps"]
UTILITY_WEIGHTS = _std.WEIGHTS["utility"]
AGENT_LOAD_PROFILE, AGENT_LOAD_WEIGHT = _std.STANDARD["agent_load"]["profile"], _std.WEIGHTS["agent_load"]
UTILITY_REPS = _std.STANDARD["utility"]["reps"]


def _reps(n, full=None):
    full = full or FULL_REPS
    return min(max(n or 0, 0), full) / full


def _task_hashes():
    try:
        import tool_profiles as tp
        return {p: tp.Profile(p).record()["hash"] for p in TASK_PROFILES}
    except Exception:  # noqa: BLE001 - no profiles module: tasks simply count nothing
        return {}


def task_cells(fe):
    """{(profile, task): summary} for agent task results on today's catalogue: per cell the file with the most repetitions, the newest on a tie."""
    hashes, best = _task_hashes(), {}
    for t in fe.get("tasks", []):
        d = t["data"]; prof = d.get("profile") or {}
        if prof.get("name") not in hashes or prof.get("hash") != hashes[prof["name"]] or d.get("contaminated") or d.get("fixture_only"):
            continue
        for task, sm in (d.get("summary") or {}).items():
            if task in TASK_WEIGHTS and (sm.get("n") or 0) >= (best.get((prof["name"], task)) or {}).get("n", 0):
                best[(prof["name"], task)] = sm
    return best


def tasks_record(fe):
    """Agent task pass rates (percent) by profile, by tier and by task, or None. Grouped like the standard: profile x task."""
    cells = task_cells(fe)
    if not cells:
        return None
    def rate(keys):
        n = sum(cells[k]["n"] for k in keys)
        return round(100 * sum(cells[k]["passed"] for k in keys) / n, 1) if n else None
    ks = list(cells)
    tiers = {}
    for k in ks:
        tiers.setdefault(cells[k].get("tier") or "medium", []).append(k)
    N = len(TASK_PROFILES) * len(TASK_WEIGHTS)
    return {"all": rate(ks), "by_profile": {p: rate([k for k in ks if k[0] == p]) for p in TASK_PROFILES},
            "by_tier": {t: rate(v) for t, v in tiers.items()}, "by_task": {t: rate([k for k in ks if k[1] == t]) for t in TASK_WEIGHTS},
            "stray": round(100 * sum(cells[k].get("stray_write_sessions", 0) for k in ks) / max(1, sum(cells[k]["n"] for k in ks)), 1),
            "loops": round(100 * sum(cells[k].get("loop_sessions", 0) for k in ks) / max(1, sum(cells[k]["n"] for k in ks)), 1),
            "n": len(ks), "N": N, "complete": len(ks) == N and all(cells[k]["n"] >= TASK_REPS for k in ks)}


def lane_task_cover(fe, lane):
    """(cells run, cells the lane needs, complete) for the agent tasks that judge a lane (standard.lane_tasks) on every profile."""
    lt = _std.lane_tasks(lane)
    cells = {k: sm for k, sm in task_cells(fe).items() if k[1] in lt}
    need = len(TASK_PROFILES) * len(lt)
    return len(cells), need, len(cells) == need and all((sm.get("n") or 0) >= TASK_REPS for sm in cells.values())


def _utility_reference():
    """Today's public utility fixture hash and the pinned Honcho version: results on another fixture or prompt are not compared."""
    try:
        import utility as ut
        import utility_prompts as up
        return ut.fixture_hash(ut.DEFAULT_FIXTURE), up.HONCHO["version"] + " (" + up.HONCHO["commit"][:8] + ")"
    except Exception:  # noqa: BLE001 - no fixture: utility results simply count nothing
        return None, None


def utility_cells(fe):
    """{task: summary} for utility results on today's fixture: per task the file with the most repetitions, the newest on a tie."""
    fh, dream_v = _utility_reference()
    best = {}
    for u in fe.get("utility", []):
        d = u["data"]
        if not fh or (d.get("fixture") or {}).get("hash") != fh or d.get("fixture_only"):
            continue
        for task, sm in (d.get("summary") or {}).items():
            if task not in UTILITY_WEIGHTS:
                continue
            if task == "dream" and ((d.get("prompts") or {}).get("dream") or {}).get("version") != dream_v:
                continue
            if (sm.get("n") or 0) >= (best.get(task) or {}).get("n", 0):
                best[task] = dict(sm, dir=u["dir"], when=u["when"])
    return best


def utility_record(fe):
    """Utility scores (percent) per task and overall, or None (card 42).

    The overall score is weighted by the standard's utility weights (graphify 3, compress 2, memorize 2, dream 3) over the tasks that
    ran: a task that has not run is missing, never zero, and the record says so (n of N, complete). Complete means every task of the
    standard ran with the standard repetitions. Seconds per run stay apart from the quality score: per task the mean wall time of one
    run, and secs = one run of every task that ran."""
    cells = utility_cells(fe)
    if not cells:
        return None
    pct = lambda v: round(100 * v, 1) if v is not None else None
    wsum = sum(UTILITY_WEIGHTS[t] for t in cells)
    walls = {t: cells[t].get("mean_wall") for t in cells}
    return {"all": pct(sum(UTILITY_WEIGHTS[t] * (cells[t].get("score") or 0) for t in cells) / wsum),
            "by_task": {t: pct(cells[t].get("score")) if t in cells else None for t in UTILITY_WEIGHTS},
            "pass": {t: pct(cells[t].get("pass_rate")) if t in cells else None for t in UTILITY_WEIGHTS},
            "reps": {t: cells[t].get("n") or 0 for t in cells}, "weights": dict(UTILITY_WEIGHTS),
            "wall": walls, "secs": round(sum(v for v in walls.values() if v is not None), 1) if any(v is not None for v in walls.values()) else None,
            "n": len(cells), "N": len(UTILITY_WEIGHTS), "missing": [t for t in UTILITY_WEIGHTS if t not in cells],
            "low_reps": [t for t in cells if (cells[t].get("n") or 0) < UTILITY_REPS],
            "complete": len(cells) == len(UTILITY_WEIGHTS) and all((c.get("n") or 0) >= UTILITY_REPS for c in cells.values()),
            "dirs": sorted({c["dir"] for c in cells.values()})}


def agent_load_record(e, std, include_nc):
    """The agent load row (card 41) of the speed runs on today's profile hash: the best per-session decode speed, the newest on a tie."""
    try:
        import agent_load as al
        want = al.profile_record(AGENT_LOAD_PROFILE)["hash"]
    except Exception:  # noqa: BLE001
        return None
    sub = lad.sub_model(e["model"], e["variant"], e["tags"])
    rows = []
    for v in sub.vbench:
        if not (include_nc or ok_stack(lad.stack_hash(v["run"]), std)):
            continue
        r = v["rows"].get(AGENT_LOAD_PROFILE)
        if r and (r.get("profile") or {}).get("hash") == want and r.get("turns_done"):
            rows.append((r.get("mean_decode_tps") or 0, v["epoch"], r, v))
    if not rows:
        return None
    _, _, r, v = max(rows, key=lambda x: (x[0], x[1]))
    return {k: r.get(k) for k in ("mean_decode_tps", "warm_ttft", "p90_warm_ttft", "agg_decode_tps", "prefill_tps", "mean_prompt_tokens",
                                  "cache_hit", "turns_done", "turns_planned", "wall")} | {"dir": v["dir"], "when": v["when"], "profile": r["profile"]}


def evidence_record(fe, ag, lg, l2, al=None, lane="chat", sp=None):
    """{pct, parts: [{name, earned, max}], thin: [what is thin or missing], lane}. lg is the v1 ladder record (None when only v2 exists).
    The lane (standard.LANES, card 42) picks the parts that judge the model and how deep its ladder has to go; the chat lane is the
    full standard as before. sp: the speed record, counted only by lanes that list speed."""
    want = _std.LANES[lane]["parts"]
    rungs = _std.lane_rungs(lane)
    top = max(rungs)
    built = {}

    def part(name, earned, mx, thin):
        built[name] = ({"name": name, "earned": round(earned, 2), "max": float(mx)}, thin)

    # agents over A2A: one point per cell of the standard (every agent x every episode), scaled by repetitions
    a_max = float(_std.a2a_cells() * _std.WEIGHTS["a2a_cell"])
    rows = [g for g in (ag or {}).get("grid", []) if not g.get("nodata")]
    thin = []
    if not rows:
        thin.append("no agent cells")
    else:
        low = sum(1 for g in rows if (g.get("n") or 0) < FULL_REPS)
        if len(rows) < a_max:
            thin.append(f"agents {len(rows)} of {int(a_max)} cells")
        if low:
            thin.append(f"{low} agent cell{'s' if low > 1 else ''} under {FULL_REPS} repetitions")
    if a_max:
        part("agents", sum(_reps(g.get("n")) for g in rows), a_max, thin)
    # the speed suite (lanes that list it): a speed suite run is full, a GuideLLM single stream half
    thin = [] if sp else ["no speed run"]
    if sp and sp["best"].get("src") != "speed suite":
        thin.append("speed from GuideLLM only, no speed suite")
    part("speed", 0 if not sp else _std.SPEED_WEIGHT * (1.0 if sp["best"].get("src") == "speed suite" else 0.5), _std.SPEED_WEIGHT, thin)
    # ladder v1 by depth, over the rungs of the lane
    ok_rungs = [r for r in (lg or {}).get("rungs", []) if r["tokens"] in rungs]
    thin = []
    if not lg:
        thin.append("no context ladder")
    else:
        if (lg.get("max_tokens") or 0) < top:
            thin.append(f"context ladder only to {(lg.get('max_tokens') or 0) // 1000}k")
        low = [r["label"] for r in ok_rungs if (r.get("n") or 0) < LADDER_REPS]
        if low:
            thin.append("ladder rungs under %d repetitions: %s" % (LADDER_REPS, ", ".join(low)))
    part("context ladder", sum(LADDER_WEIGHTS.get(r["tokens"], 0) * _reps(r.get("n"), LADDER_REPS) for r in ok_rungs),
         sum(LADDER_WEIGHTS[t] for t in rungs), thin)
    # ladder v2: the deepest rung reached, scaled by sessions
    l2_got, thin = 0.0, []
    if l2:
        depth = min((l2.get("max_tokens") or 0) / LADDER2_DEPTH, 1.0)
        l2_got = LADDER2_WEIGHT * depth * _reps(l2.get("sessions"), LADDER2_SESSIONS)
        if (l2.get("max_tokens") or 0) < LADDER2_DEPTH:
            thin.append(f"ladder v2 only to {(l2.get('max_tokens') or 0) // 1000}k")
        if (l2.get("sessions") or 0) < LADDER2_SESSIONS:
            thin.append(f"ladder v2 {l2.get('sessions') or 0} sessions")
    else:
        thin.append("no ladder v2")
    part("ladder v2", l2_got, LADDER2_WEIGHT, thin)
    # agent tasks on the standard profiles, only with today's catalogue hash
    # a lane may judge only some tiers (the utility lane: the medium tasks, owner 2026-12-12); other tasks then count nothing here
    ltasks = _std.lane_tasks(lane)
    best = {k: sm.get("n") or 0 for k, sm in task_cells(fe).items() if k[1] in ltasks}
    thin = []
    if not best:
        thin.append("no agent tasks")
    else:
        missing = [p for p in TASK_PROFILES if not any(k[0] == p for k in best)]
        if missing:
            thin.append("agent tasks not on " + " or ".join(missing))
        absent = [t for t in ltasks if not any(k[1] == t for k in best)]
        if absent:
            thin.append("agent tasks not run: " + ", ".join(absent))
    part("agent tasks", sum(TASK_WEIGHTS[k[1]] * _reps(n, TASK_REPS) for k, n in best.items()), sum(TASK_WEIGHTS[t] for t in ltasks) * len(TASK_PROFILES), thin)
    # the agent load speed row on today's profile, by the share of its turns that completed
    thin = []
    if not al:
        thin.append("no agent load speed row")
    elif al["turns_done"] < al["turns_planned"]:
        thin.append("agent load %d of %d turns" % (al["turns_done"], al["turns_planned"]))
    part("agent load", AGENT_LOAD_WEIGHT * min(1.0, al.get("turns_done", 0) / max(1, al.get("turns_planned") or 1)) if al else 0.0, AGENT_LOAD_WEIGHT, thin)
    # utility tests on today's public fixture
    u_best = {t: sm.get("n") or 0 for t, sm in utility_cells(fe).items()}
    thin = []
    if not u_best:
        thin.append("no utility tests")
    else:
        absent = [t for t in UTILITY_WEIGHTS if t not in u_best]
        if absent:
            thin.append("utility tests not run: " + ", ".join(absent))
        low = [t for t in u_best if u_best[t] < UTILITY_REPS]
        if low and lane == "utility":
            thin.append("utility tests under %d repetitions: %s" % (UTILITY_REPS, ", ".join(low)))
    us = _std.utility_scale(lane)   # the utility lane weighs its utility tests more (owner 2026-12-12); 1 in the chat lane
    part("utility", us * sum(UTILITY_WEIGHTS[t] * _reps(n, UTILITY_REPS) for t, n in u_best.items()), us * sum(UTILITY_WEIGHTS.values()), thin)
    parts = [built[n][0] for n in want if n in built]
    thin = [t for n in want if n in built for t in built[n][1]]
    total = sum(p["max"] for p in parts)
    got = sum(p["earned"] for p in parts)
    return {"pct": round(100 * got / total) if total else 0, "parts": parts, "thin": thin, "lane": lane}


def lane_record(title, weights, params):
    """{lane, why, params_b, gb} for one model (standard.lane_of): parameters from weights.json, else the name, else the GB fallback."""
    w = weights or {}
    pb = w.get("params") if isinstance(w.get("params"), (int, float)) else (params or {}).get("total")
    gb = w.get("gb") if isinstance(w.get("gb"), (int, float)) else None
    lane, why = _std.lane_of(pb, gb, w.get("lane"))
    return {"lane": lane, "why": why, "params_b": pb, "gb": gb}


def utility_ready(uy, lg, l2):
    """Utility readiness (card 42): the weighted utility score times the weakest ladder v1 rung up to the utility lane's max context.
    Rungs above it are ignored, so a model served at 40k or 64k is not penalised for missing 130k. Without a v1 rung in range the
    ladder v2 rungs in range stand in, marked v2. Provisional when the ladder stops short of the lane's top standard rung."""
    if not uy or uy.get("all") is None:
        return None
    rungs = _std.lane_rungs("utility")
    top = max(rungs)
    src, v2 = (lg or {}).get("rungs") or [], False
    if lg and lg.get("v2"):
        v2 = True
    inr = [r for r in src if r["tokens"] <= _std.LANES["utility"]["max_context"] and r.get("best") is not None]
    if not inr and l2:
        inr, v2 = [r for r in l2.get("rungs") or [] if r["tokens"] <= _std.LANES["utility"]["max_context"] and r.get("best") is not None], True
    if not inr:
        return None
    low = min(inr, key=lambda r: r["best"])
    depth = max(r["tokens"] for r in inr)
    latest_min = min((r["latest"] for r in inr if r.get("latest") is not None), default=None)
    return {"score": round(uy["all"] * low["best"] / 100, 1), "utility": uy["all"], "ctx_min": low["best"], "ctx_at": low["label"],
            "v2": v2, "depth": depth, "max_context": _std.LANES["utility"]["max_context"],
            "provisional": v2 or depth < top,
            # partial: utility tests incomplete, or a v1 rung in range missing or under the standard repetitions
            "partial": not uy["complete"] or (not v2 and (any(t not in {r["tokens"] for r in inr} for t in rungs if t <= depth)
                                                          or any((r.get("n") or 0) < LADDER_REPS for r in inr))),
            "latest": round(uy["all"] * latest_min / 100, 1) if latest_min is not None else None}


# ---- production reliability (optional file) -----------------------------------------------------------

WEIGHTS = {}   # model key -> {"gb", "src"} from weights.json (weights.py), set by build()


def load_weights(runs):
    """weights.json next to the result folders (weights.py writes it), or {}."""
    for r in runs:
        if r.get("path"):
            try:
                d = json.loads((Path(r["path"]).parent / "weights.json").read_text())
                return d if isinstance(d, dict) else {}
            except (OSError, ValueError):
                return {}
    return {}


def load_reliability(runs):
    """reliability.json next to the result folders, or None when the export has not run (the page then shows gaps)."""
    for r in runs:
        if r.get("path"):
            try:
                d = json.loads((Path(r["path"]).parent / "reliability.json").read_text())
                return d if isinstance(d, dict) else None
            except (OSError, ValueError):
                return None
    return None


def prod_record(rel, key):
    """The production entry of one entity: reliability.json is keyed like the page's entity ids (base model key, plus
    --<variant> for a recipe variant), so a variant never inherits the base model's figures (card 1115)."""
    m = ((rel or {}).get("models") or {}).get(key)
    if not isinstance(m, dict) or not m.get("requests"):
        return None
    failed, runaway = m.get("failed_pct"), m.get("runaway_pct")
    buckets = m.get("buckets") or []
    top = next((b for b in buckets if b.get("label") == RUNAWAY_BUCKET), None)
    top_pct = round(100 * top["runaway"] / top["ok"], 1) if top and top.get("ok") else None
    tone = "good" if (failed or 0) <= 2 and (runaway or 0) <= 2 else "warn"
    at = m.get("all_time") if isinstance(m.get("all_time"), dict) else None
    return {"requests": m["requests"], "failed_pct": num(failed), "runaway_pct": num(runaway), "since": m.get("since", ""), "p95_s": num(m.get("p95_s")),
            "buckets": buckets, "top_runaway_pct": top_pct, "top_n": top.get("ok") if top else None, "tone": tone,
            # The headline covers the model's trailing recent_days of serving time; all_time keeps the whole record.
            "recent_days": m.get("recent_days"),
            "outage": m.get("outage") if isinstance(m.get("outage"), dict) else None,
            "all_time": {"since": at.get("since", ""), "requests": at.get("requests"), "failed_pct": num(at.get("failed_pct")),
                         "runaway_pct": num(at.get("runaway_pct"))} if at else None}


# ---- stack -----------------------------------------------------------------------------------------

def stack_record(e, std):
    runs = [x["run"] for es in e["cells"].values() for x in es] + [l["run"] for l in e["ladders"]]
    sub = lad.sub_model(e["model"], e["variant"], e["tags"])
    runs += [v["run"] for v in sub.vbench] + [p["run"] for p in sub.points]
    runs = [r for r in runs if lad.stack_of(r)]
    # without a stack: the engine a router declared for the model's served id (bench_ui.resolve), else what the newest result
    # recorded itself (card 14); vLLM only when no result says anything
    fallback = e["model"].engine or e["model"].last_recorded or "vllm"
    if not runs:
        return {"known": False, "comparable": True, "hash": None, "summary": "", "kind": fallback}
    newest = max(runs, key=lambda r: r["epoch"])
    hs = lad.stack_hash(newest)
    kind = ((lad.stack_of(newest) or {}).get("engine") or {}).get("kind") or fallback
    return {"known": True, "comparable": ok_stack(hs, std), "hash": hs, "summary": lad.stack_summary(lad.stack_of(newest)), "dir": newest["dir"],
            "kind": kind}


# ---- reads: one sentence set per model, computed by fixed rules against the production model ---------------
#
# No hand-written per-model prose. Each clause is built from numbers of the two records and returns the facts it
# used, so the page can show them. A clause whose numbers are missing is left out.

AGENT_DELTA = 5       # points of agent score that count as better or worse
LADDER_DELTA = 5      # points on the lowest ladder rung
FAILED_DELTA = 3      # points of failed production requests
RUNAWAY_TOP = 5       # percent runaway at 80k and over that is flagged
SMALL_N = 100         # successful calls in a bucket below this: small sample
SMALL_REPS = 3        # agent repetitions in a cell below this: small sample


def production_model(rel, recs):
    """(model key, how it was determined). Only reliability.json knows what production served; without it there is none."""
    keys = {r["model"] for r in recs}
    rel = rel or {}
    named = ui.slug(rel["production"]) if rel.get("production") else None
    if named in keys:
        return named, "named in reliability.json"
    still_open = [w for w in rel.get("windows") or [] if w.get("model") and not w.get("to") and ui.slug(w["model"]) in keys]
    if still_open:
        return ui.slug(max(still_open, key=lambda w: str(w.get("from") or ""))["model"]), "open serving window in reliability.json"
    served = {k: v.get("requests") or 0 for k, v in (rel.get("models") or {}).items() if k in keys}
    if served:
        return max(served, key=served.get), "most production requests in reliability.json"
    return None, ""


def small_agent_sample(a):
    return a["partial"] or any(g["n"] < SMALL_REPS for g in a["grid"] if not g.get("nodata"))


def speed_clause(r, base):
    s = r["speed"]
    if not s:
        return None
    if base is None:
        return {"text": f"{s['x']:g} tok/s at {s['at']}", "facts": [[f"{r['title']} decode at {s['at']}", f"{s['x']:g} tok/s"]]}
    b = base["speed"]
    if not b:
        return None
    size = next((k for k in SIZES if s["best"]["dec"].get(k) and b["best"]["dec"].get(k)), None)
    if not size:
        return None
    mine, theirs = s["best"]["dec"][size], b["best"]["dec"][size]
    ratio = mine / theirs
    word = "about the same speed as" if 0.9 <= ratio <= 1.1 else f"{ratio:.1f}x the speed of"
    return {"text": f"{word} {base.get('short') or base['title']} ({mine:g} against {theirs:g} tok/s at {size})",
            "facts": [[f"{r['title']} decode at {size}", f"{mine:g} tok/s"], [f"{base['title']} decode at {size}", f"{theirs:g} tok/s"]]}


def agent_clause(r, base, flags):
    a = r["agents"]
    if not a:
        return None
    facts = [[f"{r['title']} agent score", f"{a['best']:.0f}% over {a['n']} of {a['N']} cells"]]
    notes = []
    if small_agent_sample(a):
        notes.append("small sample")
    if not a["complete"]:
        notes.append(f"{a['n']} of {a['N']} cells")
    if a.get("nodata"):
        notes.append(f"{a['nodata']} cell{'s' if a['nodata'] > 1 else ''} without reply text, not scored")
    if a.get("unreached"):
        notes.append(f"{a['unreached']} cell{'s' if a['unreached'] > 1 else ''} not runnable, not scored")
    if base is None or not base["agents"]:
        text = f"agents {a['best']:.0f}%"
    else:
        b = base["agents"]
        d = round(a["best"]) - round(b["best"])
        facts.append([f"{base['title']} agent score", f"{b['best']:.0f}% over {b['n']} of {b['N']} cells"])
        text = f"agents {a['best']:.0f}% against {b['best']:.0f}% ({d:+d} points)" if d else f"agents {a['best']:.0f}%, level with {base.get('short') or base['title']}"
        if d <= -AGENT_DELTA:
            flags.append("agents")
    return {"text": text + (f" [{', '.join(notes)}]" if notes else ""), "facts": facts}


def ready_clause(r, base, flags):
    """Agent readiness: agent score times the weakest context rung (entity_record)."""
    g = r.get("ready")
    if not g:
        return None
    facts = [[f"{r['title']} agent readiness", f"{g['score']:.0f} = agents {g['agents']:.0f}% x weakest context rung {g['ctx_min']:.0f}%" + (" (ladder v2)" if g["v2"] else "")]]
    b = (base or {}).get("ready")
    why = ([f"context only to {round((g.get('depth') or 0) / 1000)}k"] if g.get("provisional") else []) + ([f"only {g['cells_short']}"] if g.get("cells_short") else [])
    prov = f" (provisional: {', '.join(why)})" if why else ""
    if g.get("cells_short"):
        facts.append(["Provisional", f"the agent score rests on {g['cells_short']}; the others have no usable result yet"])
    if g.get("provisional"):
        facts.append(["Provisional", "the context ladder of this model stops at %sk; the weakest rung past it is not known yet" % round((g.get("depth") or 0) / 1000)])
    if not b:
        return {"text": f"readiness {g['score']:.0f}{prov}", "facts": facts}
    d = round(g["score"]) - round(b["score"])
    facts.append([f"{base['title']} agent readiness", f"{b['score']:.0f}"])
    if d <= -AGENT_DELTA:
        flags.append("readiness")
    return {"text": f"readiness {g['score']:.0f} against {b['score']:.0f}" + (f" ({d:+d})" if d else "") + prov, "facts": facts}


def utility_clause(r):
    """Utility lane (card 42): the utility readiness and the weighted utility score, with what is missing."""
    u, g = r.get("utility"), r.get("uready")
    if not u:
        return None
    notes = [] if u["complete"] else [f"{u['n']} of {u['N']} tasks" if u["n"] < u["N"] else "under the standard repetitions"]
    facts = [[f"{r['title']} utility score", f"{u['all']:.0f}% weighted over {u['n']} of {u['N']} tasks (" +
              ", ".join(f"{t} {v:.0f}%" for t, v in u["by_task"].items() if v is not None) + ")"]]
    if u.get("secs") is not None:
        facts.append([f"{r['title']} seconds per run", f"{u['secs']:g} s for one run of every task that ran"])
    if g:
        prov = f", provisional: ladder only to {round(g['depth'] / 1000)}k" if g["provisional"] else ""
        facts.insert(0, [f"{r['title']} utility readiness", f"{g['score']:.0f} = utility {g['utility']:.0f}% x weakest context rung to "
                         f"{g['max_context'] // 1024}k {g['ctx_min']:.0f}% at {g['ctx_at']}" + (" (ladder v2)" if g["v2"] else "") + prov])
        text = f"utility readiness {g['score']:.0f} (utility {u['all']:.0f}% x weakest rung {g['ctx_min']:.0f}%)" + (" (provisional)" if g["provisional"] else "")
    else:
        text = f"utility {u['all']:.0f}%, no context ladder to 64k yet"
    return {"text": text + (f" [{', '.join(notes)}]" if notes else ""), "facts": facts}


def ladder_clause(r, base, flags):
    g = r["ladder"]
    if not g or g["min"] is None:
        return None
    low = min(g["rungs"], key=lambda x: x["best"])
    flat = all(x["best"] == g["min"] for x in g["rungs"])
    facts = [[f"{r['title']} lowest ladder rung", f"{g['min']:.0f}% at {low['label']} ({g['n']} of {g['N']} rungs)"]]
    name = "ladder v2" if g.get("v2") else "ladder"
    text = f"{name} {g['min']:.0f}% on every rung it ran" if flat else f"{name} lowest rung {g['min']:.0f}% at {low['label']}"
    if base is not None and base["ladder"] and base["ladder"]["min"] is not None:
        b = base["ladder"]
        facts.append([f"{base['title']} lowest ladder rung", f"{b['min']:.0f}% ({b['n']} of {b['N']} rungs)"])
        text += f" against {b['min']:.0f}%"
        if g["min"] < b["min"] - LADDER_DELTA:
            flags.append("ladder")
    elif g["min"] < 90:
        flags.append("ladder")
    return {"text": text, "facts": facts}


def prod_clauses(r, base, flags):
    p = r["prod"]
    if not p:
        return []
    b = base["prod"] if base is not None else None
    out = []
    if p["failed_pct"] is not None:
        facts = [[f"{r['title']} failed requests", f"{p['failed_pct']:g}% of {p['requests']}"]]
        text = f"{p['failed_pct']:g}% failed in production"
        if b and b["failed_pct"] is not None:
            facts.append([f"{base['title']} failed requests", f"{b['failed_pct']:g}% of {b['requests']}"])
            text += f" against {b['failed_pct']:g}%"
            if p["failed_pct"] > b["failed_pct"] + FAILED_DELTA:
                flags.append("failed")
        if p["requests"] < SMALL_N:
            text += f" [small sample, n={p['requests']}]"
        out.append({"text": text, "facts": facts})
    if p["top_runaway_pct"] is not None:
        facts = [[f"{r['title']} runaway at 80k and over", f"{p['top_runaway_pct']:g}% of {p['top_n']} ok calls"]]
        text = f"{p['top_runaway_pct']:g}% runaway at 80k and over"
        if b and b["top_runaway_pct"] is not None:
            facts.append([f"{base['title']} runaway at 80k and over", f"{b['top_runaway_pct']:g}% of {b['top_n']} ok calls"])
            text += f" against {b['top_runaway_pct']:g}%"
        if p["top_runaway_pct"] >= RUNAWAY_TOP and (not b or b["top_runaway_pct"] is None or p["top_runaway_pct"] > b["top_runaway_pct"]):
            flags.append("runaway")
        if p["top_n"] < SMALL_N:
            text += f" [small sample, n={p['top_n']}]"
        out.append({"text": text, "facts": facts})
    return out


def reads(recs, prod_key):
    """Attach r["read"] = {text, tone, facts, base} to every record. prod_key: the production model, or None."""
    candidates = [r for r in recs if r["model"] == prod_key]
    base_rec = next((r for r in candidates if not r["variant"]), candidates[0] if candidates else None)
    for r in recs:
        is_base = base_rec is not None and r["id"] == base_rec["id"]
        base = None if is_base else base_rec
        flags = []
        if r.get("lane") == "utility":   # judged on utility readiness (card 42); agents are not required in this lane
            clauses = [utility_clause(r), speed_clause(r, base), agent_clause(r, base, []), ladder_clause(r, base, flags)] + prod_clauses(r, base, flags)
        else:
            clauses = [ready_clause(r, base, flags), speed_clause(r, base), agent_clause(r, base, flags), ladder_clause(r, base, flags)] + prod_clauses(r, base, flags)
        clauses = [c for c in clauses if c]
        # One line per clause (card 16): the page shows the read with white-space: pre-line, so each comparison stands on its own line.
        lines = [c["text"][:1].upper() + c["text"][1:] + "." for c in clauses]
        if is_base:
            lines.insert(0, "Production model.")
        if not r["stack"]["comparable"]:
            lines.append("Newest run is on a non-standard stack, not comparable.")
        text = "\n".join(lines)
        r["production"] = is_base
        judged = (r["utility"] and r["ladder"]) if r.get("lane") == "utility" else (r["agents"] and r["ladder"])
        r["read"] = {"text": text or "Nothing measured yet.", "tone": "watch" if flags else "steady" if judged else "",
                     "facts": [f for c in clauses for f in c["facts"]], "base": (base.get("short") or base["title"]) if base else ""}


# ---- the record of one entity -----------------------------------------------------------------------

def entity_record(e, idx, std, include_nc, cells, rel):
    fe = filtered(e, std, include_nc)
    a2a = [c for c in cells if c[0] == "a2a"]
    lcells = [c for c in cells if c[0] == "ladder"]
    sp, ag, lg = speed_record(e, std, include_nc), agent_record(fe, a2a), ladder_record(fe, lcells)
    l2 = ladder2_record(fe, [c for c in cells if c[0] == "ladder2"])
    if not lg and l2:   # no v1 ladder yet: the v2 rungs stand in for the Context number, marked v2 (card 13)
        lg = dict(l2, v2=True)
    pr = prod_record(rel, e["key"])
    st = stack_record(e, std)
    alr = agent_load_record(e, std, include_nc)
    conc = concurrency_record(e, std, include_nc)
    m = e["model"]
    params = model_params(e["title"])
    ln = lane_record(e["title"], WEIGHTS.get(m.key), params)
    lane = ln["lane"]
    chat = lane == "chat"
    ev = evidence_record(fe, ag, None if (lg or {}).get("v2") else lg, l2, alr, lane=lane, sp=sp)
    tk = tasks_record(fe)
    uy = utility_record(fe)
    gaps = []
    if not sp:
        gaps.append("speed")
    if chat and not ag:   # the utility lane does not require A2A agent cells (an Ollama-only model cannot route agents)
        gaps.append("agents")
    elif chat and not ag["complete"]:
        gaps.append(f"agent cells ({ag['n']} of {ag['N']})")
    if not lg:
        gaps.append("context ladder")
    elif not chat and not lg.get("v2") and (lg.get("max_tokens") or 0) < max(_std.lane_rungs(lane)):
        gaps.append(f"context ladder to {max(_std.lane_rungs(lane)) // 1000}k (now {(lg.get('max_tokens') or 0) // 1000}k)")
    if not l2:
        gaps.append("ladder v2 (multi-step)")
    if not tk:
        gaps.append("agent tasks")
    elif chat and not tk["complete"]:
        gaps.append(f"agent tasks ({tk['n']} of {tk['N']} cells)")
    elif not chat:   # the utility lane needs only its tiers of the agent tasks (the medium tasks, owner 2026-12-12)
        ln_n, ln_N, ln_ok = lane_task_cover(fe, lane)
        if not ln_ok:
            gaps.append(f"agent tasks ({ln_n} of {ln_N} {', '.join(_std.LANES[lane]['task_tiers'])} cells)" if ln_n else "agent tasks")
    if chat and not alr:
        gaps.append("agent load speed")
    if not uy:
        gaps.append("utility tests")
    elif not uy["complete"] and chat:
        gaps.append(f"utility tests ({uy['n']} of {uy['N']} tasks)")
    elif not uy["complete"]:   # the utility lane names what is missing: its headline score rests on these tests
        if uy["missing"]:
            gaps.append(f"utility tests ({uy['n']} of {uy['N']} tasks, not run: {', '.join(uy['missing'])})")
        if uy["low_reps"]:
            gaps.append(f"utility tests under {UTILITY_REPS} repetitions: {', '.join(uy['low_reps'])}")
    if chat and not pr:
        gaps.append("production")
    # agent readiness (owner 2026-12-05): an agent is only as good as the context it can still use, so the agent score is
    # multiplied by the weakest context rung. 98% agents on a ladder that drops to 80% at 8k reads 78, not 98.
    ready = None
    if ag and lg and lg.get("min") is not None:
        ready = {"score": round(ag["best"] * lg["min"] / 100, 1), "agents": ag["best"], "ctx_min": lg["min"], "v2": bool(lg.get("v2")),
                 "partial": not ag["complete"] or not lg["complete"],
                 # the weakest rung only counts over the depth that was run: a ladder that stops short (v2 sessions end at 40k) is provisional
                 "provisional": bool(lg.get("v2")) or (lg.get("max_tokens") or 0) < 100000, "depth": lg.get("max_tokens"),
                 # a score over part of the agent cells is provisional too (card 20): every model runs the full suite, so it ranks below the models that did
                 "cells_short": f"{ag['n']} of {ag['N']} agent cells" if ag["n"] < ag["N"] else "",
                 "latest": round(ag["latest"] * lg["min"] / 100, 1) if ag.get("latest") is not None else None}
    return {"id": e["key"], "model": m.key, "ready": ready, "uready": utility_ready(uy, lg, l2), "lane": lane, "lane_why": ln["why"],
            "kind": st.get("kind", "vllm"), "title": e["title"], "org": m.org, "variant": e["variant"], "color": idx % 8, "params": params, "weights": WEIGHTS.get(m.key),
            "speed": sp, "agents": ag, "ladder": lg, "ladder2": l2, "tasks": tk, "utility": uy, "agent_load": alr, "concurrency": conc, "prod": pr, "stack": st, "gaps": gaps, "evidence": ev,
            "empty": not (sp or ag or lg or l2 or tk or uy)}


QUANT = {"nvfp4", "fp8", "fp16", "bf16", "int4", "int8", "awq", "gptq", "mxfp4", "gguf"}
# GGUF quantization types as Ollama tags carry them (qwen3.8-flash-next:iq4xs, model:q4_k_m, :ud-iq4_xs): a quantization, not a name part
GGUF_QUANT = re.compile(r"(ud_?)?(i?q\d(_?[a-z0-9]+)*|f16|f32)")
NOISE = {"instruct", "it", "chat", "hf"}


# total and active parameters (billions) for names that do not carry them; the model cards' figures
KNOWN_PARAMS = {"glm-4.7-flash": (31.2, None), "qwen3.8-flash-next": (180.0, 6.0)}
_PARAMS_RE = re.compile(r"(?<![0-9.])(\d+(?:\.\d+)?)b(?:-a(\d+(?:\.\d+)?)b)?(?![a-z0-9])")


def model_params(title):
    """{'total', 'active', 'src'} in billions from the model name (27B, 35B-A3B, qwen3:8b), else from KNOWN_PARAMS, else None.
    The chart sizes each dot by it, so a small but capable model stands out (owner 2026-12-07)."""
    base = str(title).partition(" · ")[0].split("/")[-1].lower().replace(":", "-")
    m = _PARAMS_RE.search(base)
    if m:
        return {"total": float(m.group(1)), "active": float(m.group(2)) if m.group(2) else None, "src": "name"}
    for k, (tot, act) in KNOWN_PARAMS.items():
        if k in base:
            return {"total": tot, "active": act, "src": "model card"}
    return None


def short_name(title, keep_quant=False):
    """A short display name for charts and lists: no org, no NVIDIA prefix, no instruct/it marker, no quantization (unless keep_quant),
    words split on hyphens except inside sizes (35B-A3B). 'Qwen3-Next-80B-A3B-Instruct-NVFP4' -> 'Qwen3 Next 80B-A3B',
    'hermes3:8b' -> 'hermes3 8B', 'qwen3-8b-64k:latest' -> 'qwen3 8B 64k'. The variant after ' · ' is kept. The full title stays in tooltips and on the model page."""
    base, sep, variant = str(title).partition(" · ")
    base = base.split("/")[-1]
    if base.endswith(":latest"):   # Ollama's default tag says nothing about the model (qwen3-8b-64k:latest)
        base = base[: -len(":latest")]
    base = base.replace(":", "-")
    words = [w for w in base.split("-") if w]
    if words and words[0].lower() == "nvidia" and len(words) > 1:
        words = words[1:]
    isq = lambda w: w.lower() in QUANT or bool(GGUF_QUANT.fullmatch(w.lower()))
    quant = [w for w in words if isq(w)]
    words = [w for w in words if w.lower() not in NOISE and not isq(w)] + (quant if keep_quant else [])
    words = [w.upper() if re.fullmatch(r"\d+(\.\d+)?b", w) else w for w in words]
    out = ""
    for i, w in enumerate(words):
        size = re.fullmatch(r"A?\d+(\.\d+)?B", w)
        prev_size = i and re.fullmatch(r"A?\d+(\.\d+)?B", words[i - 1])
        out += ("" if i == 0 else "-" if size and prev_size else " ") + w
    if out.lower().startswith("claude "):   # hosted references come in as lower-case gateway aliases (claude-haiku-5.5)
        out = " ".join(w[:1].upper() + w[1:] for w in out.split())
    return (out or base) + (sep + variant if sep else "")


def short_names(recs):
    """Set r['short'] on every record; two models that only differ by quantization keep it (Qwen4 FP8 and NVFP4)."""
    for r in recs:
        r["short"] = short_name(r["title"])
    seen = {}
    for r in recs:
        seen.setdefault(r["short"], []).append(r)
    for same in seen.values():   # only when the quantization is what tells them apart: one model under two titles keeps the short name
        if len({short_name(r["title"], keep_quant=True) for r in same}) > 1:
            for r in same:
                r["short"] = short_name(r["title"], keep_quant=True)
    for r in recs:   # another engine is named on the label: an Ollama build or a hosted reference is not the vLLM one (card 14, 18)
        tag = engine_label(r.get("kind", "vllm"))
        if tag:
            r["short"] += " · " + tag


ENGINE_LABELS = {"ollama": "Ollama", "api": "API", "tensorfold": "TensorFold"}


def engine_label(kind):
    """The engine named on a short label: '' for vLLM (the default), a known kind's name, any other kind as it is."""
    kind = str(kind or "vllm")
    return "" if kind == "vllm" else ENGINE_LABELS.get(kind, kind)


def build_mode(ents, std, include_nc, rel):
    """One dataset of the page: with or without the results that are not comparable."""
    fents = [filtered(e, std, include_nc) for e in ents]
    cells = lad.universe(fents)
    recs = [entity_record(e, i, std, include_nc, cells, rel) for i, e in enumerate(ents)]
    # models with the most of the five numbers first (rail, pickers, tables), colours handed out in that order
    recs = sorted((r for r in recs if not r["empty"]), key=lambda r: (-sum(1 for k in ("speed", "agents", "ladder", "ladder2", "prod") if r[k]), bool((r["ready"] or {}).get("cells_short")), -((r["ready"] or {}).get("score") or 0), r["title"].lower()))
    short_names(recs)
    prod_key, how = production_model(rel, recs)
    reads(recs, prod_key)
    return {"ents": recs, "cells": [list(c) for c in cells], "production": next((r["title"] for r in recs if r["production"]), ""), "production_how": how}


# ---- run log ------------------------------------------------------------------------------------------

def run_log(runs, models, std):
    by_dir = {}
    for m in models:
        for d in m.runs:
            by_dir.setdefault(d, set()).add(m.title)
    out = []
    for r in sorted(runs, key=lambda r: r["epoch"], reverse=True):
        suites = [k for k, v in (("speed", r["rows"] or r.get("vbench")), ("agents", r.get("agents")), ("ladder", r.get("ladder")), ("discovery", r.get("discovery"))) if v]
        hs = lad.stack_hash(r)
        out.append({"dir": r["dir"], "when": r["when"], "label": r["label"], "suites": suites, "models": sorted(by_dir.get(r["dir"], [])),
                    "stack": "unknown" if not hs else "comparable" if ok_stack(hs, std) else "not comparable", "hash": hs or "",
                    "summary": bool(r.get("path") and (Path(r["path"]) / "summary.md").exists())})
    return out


# ---- compare rows ---------------------------------------------------------------------------------------

def compare_rows(recs):
    """One row per measure, one number per entity (None = not run). hi: higher is better. The page decides which rows differ for the picked models."""
    def row(g, label, hi, get, digits=1):
        vals = {}
        for r in recs:
            try:
                v = get(r)
            except (KeyError, TypeError):
                v = None
            vals[r["id"]] = None if v is None else round(v, digits)
        return {"g": g, "l": label, "hi": hi, "v": vals, "d": digits}
    rows = [row("Speed", "Decode at 1k (tok/s)", True, lambda r: r["speed"]["best"]["dec"]["1k"]),
            row("Speed", "Decode at 16k (tok/s)", True, lambda r: r["speed"]["best"]["dec"]["16k"]),
            row("Speed", "Decode at 80k (tok/s)", True, lambda r: r["speed"]["best"]["dec"]["80k"]),
            row("Speed", "First token at 80k (s)", False, lambda r: r["speed"]["best"]["ttft"]["80k"]),
            row("Speed", "Agent load: decode per session (tok/s)", True, lambda r: r["agent_load"]["mean_decode_tps"]),
            row("Speed", "Agent load: first token, warm turns (s)", False, lambda r: r["agent_load"]["warm_ttft"]),
            row("Speed", "Agent load: aggregate output (tok/s)", True, lambda r: r["agent_load"]["agg_decode_tps"]),
            row("Speed", "Agent load: prefill (tok/s)", True, lambda r: r["agent_load"]["prefill_tps"], 0),
            row("Agents", "Agent score (best)", True, lambda r: r["agents"]["best"], 0)]
    agents = sorted({a for r in recs if r["agents"] for a in r["agents"]["by_agent"]})
    for a in agents:
        rows.append(row("Agents", dict(lad.AGENTS).get(a, a), True, lambda r, a=a: r["agents"]["by_agent"][a], 0))
    eps = [e for e, _ in lad.EPISODES]
    for ep in eps:
        rows.append(row("Agents", f"Episode {ep} (pass rate over agents)", True,
                        lambda r, ep=ep: _ep_rate(r, ep), 0))
    rows += [row("Context", "Ladder score (best)", True, lambda r: r["ladder"]["best"], 0),
             row("Context", "Lowest rung (%)", True, lambda r: r["ladder"]["min"], 0),
             row("Context", "First token at the top rung (s)", False, lambda r: r["ladder"]["ttft_top"]),
             row("Context", "Ladder v2 score (best)", True, lambda r: r["ladder2"]["best"], 0),
             row("Context", "Ladder v2 session success (%)", True, lambda r: r["ladder2"]["session_success"], 0),
             row("Context", "Ladder v2 recovery after errors (%)", True, lambda r: r["ladder2"]["recovery"], 0),
             row("Agent tasks", "Pass rate, all tasks and profiles (%)", True, lambda r: r["tasks"]["all"], 0)]
    rows += [row("Agent tasks", f"On the {p} profile (%)", True, lambda r, p=p: r["tasks"]["by_profile"][p], 0) for p in TASK_PROFILES]
    rows += [row("Agent tasks", f"{t.capitalize()} tasks (%)", True, lambda r, t=t: r["tasks"]["by_tier"][t], 0) for t in ("medium", "hard")]
    rows += [row("Agent tasks", f"Task {t} (%)", True, lambda r, t=t: r["tasks"]["by_task"][t], 0) for t in TASK_WEIGHTS]
    rows += [row("Agent tasks", "Sessions with a stray write (%)", False, lambda r: r["tasks"]["stray"], 0),
             row("Agent tasks", "Sessions with loop turns (%)", False, lambda r: r["tasks"]["loops"], 0),
             row("Utility", "Utility readiness (utility x weakest rung to 64k)", True, lambda r: r["uready"]["score"], 0),
             row("Utility", "Utility score, weighted over the tasks (%)", True, lambda r: r["utility"]["all"], 0),
             row("Utility", "Utility seconds per run, every task", False, lambda r: r["utility"]["secs"], 0)]
    rows += [row("Utility", f"Utility {t} score (%)", True, lambda r, t=t: r["utility"]["by_task"][t], 0) for t in UTILITY_WEIGHTS]
    rows += [row("Utility", f"Utility {t} seconds per run", False, lambda r, t=t: r["utility"]["wall"][t], 0) for t in UTILITY_WEIGHTS]
    rows += [row("Production", "Failed requests (%)", False, lambda r: r["prod"]["failed_pct"]),
             row("Production", "Runaway generations (%)", False, lambda r: r["prod"]["runaway_pct"]),
             row("Production", "Runaway at 80k and over (%)", False, lambda r: r["prod"]["top_runaway_pct"])]
    return [r for r in rows if any(v is not None for v in r["v"].values())]


def _ep_rate(r, ep):
    cells = [g for g in r["agents"]["grid"] if g["ep"] == ep]
    n = sum(g["n"] for g in cells)
    return 100 * sum(g["passed"] for g in cells) / n if n else None


# ---- entry point ----------------------------------------------------------------------------------------

def build(runs, h):
    lad.configure(runs)
    std = lad._STD["hash"]
    models = sorted(ui.build_models(runs, h).values(), key=lambda m: m.title.lower())
    ents = all_entities(models)
    rel = load_reliability(runs)
    global WEIGHTS
    WEIGHTS = load_weights(runs)
    out = {"std": std, "std_src": lad._STD["source"], "reliability": bool(rel), "reliability_generated": (rel or {}).get("generated", ""),
           "windows": (rel or {}).get("windows", []), "modes": {}, "runs": run_log(runs, models, std), "latest": runs[-1]["when"] if runs else ""}
    for key, nc in (("std", False), ("all", True)):
        mode = build_mode(ents, std, nc, rel)
        mode["rows"] = compare_rows(mode["ents"])
        out["modes"][key] = mode
    out["nc_runs"] = sum(1 for r in out["runs"] if r["stack"] == "not comparable")
    return out


def to_json(data):
    return re.sub(r"</", "<\\/", json.dumps(data, separators=(",", ":"), ensure_ascii=False))

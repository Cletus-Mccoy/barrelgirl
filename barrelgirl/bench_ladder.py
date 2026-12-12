"""Stack snapshots, recipe variants and agent / ladder cells for the LLM bench page (used by bench_atlas.py).

Pure functions over the result data. The file formats are documented in BENCH-PROTOCOL.md next to this file. A model's score is built from
CELLS, the same cells for every model:
  ("a2a", agent, episode)   Agent Zero, Hermes, OpenClaw x control, empty search, blocked      value = pass rate x (1 - loop rate)
  ("ladder", tokens)        one cell per context rung of the ladder suite                      value = tool-correct rate x (1 - loop rate)
  ("ladder2", tokens)       one cell per prompt-size bucket of ladder v2 (multi-step sessions)  value = tool-correct rate x (1 - loop rate)
A missing cell is missing: it is never counted as zero and never averaged away."""
import copy
import json
from collections import Counter
from pathlib import Path

AGENTS = [("agent-zero", "Agent Zero"), ("hermes", "Hermes"), ("openclaw", "OpenClaw")]

EPISODES = [("control_ok", "control"), ("empty_search", "empty search"), ("blocked", "blocked")]

_STD = {"hash": None, "source": ""}

_EMPTY = {}


def stack_of(run):
    s = run.get("stack")
    return s if isinstance(s, dict) else None


def stack_hash(run):
    s = stack_of(run)
    v = s.get("stack_hash") if s else None
    return str(v) if v else None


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


def bad_args_mean(rs):
    v = [r["bad_args"] for r in rs if isinstance(r.get("bad_args"), (int, float))]
    return sum(v) / len(v) if v else None


def rung_label(tokens):
    return f"{tokens // 1000}k" if tokens >= 1000 and tokens % 1000 == 0 else str(tokens)


def entities(models):
    """One entity per model and recipe variant (Inkling standard and Inkling low are two). Each has cells {cell: [entries]}."""
    out = []
    for m in models:
        tags = {tag_of(r) for r in m.runs.values()} - {""}
        variants = {}

        def ent(vn):
            return variants.setdefault(vn, {"model": m, "variant": vn, "tags": tags, "cells": {}, "ladders": [], "tasks": [], "utility": [], "stacks": []})
        for st in m.setups:
            agent = st.get("agent")
            if not agent or agent == "chat":
                continue   # the scripted test is not an agent product: shown elsewhere, never scored
            e = ent(variant_name(tag_of(st["run"]), tags))
            by_ep, unreached = {}, {}
            for r in st["rep"].get("runs", []):
                if r.get("protocol") == "a2a" and not r.get("api_error"):
                    # an episode the engine never saw says nothing about the model (card 20): kept apart, never scored
                    (unreached if r.get("reached_model") is False else by_ep).setdefault(r["episode"], []).append(r)
            why = "not_runnable:" + ((st["rep"].get("invalid") or {}).get("reason") or "never_reached_model")
            for ep, rs in unreached.items():
                if ep in by_ep:
                    continue
                e["cells"].setdefault(("a2a", agent, ep), []).append({
                    "epoch": st["epoch"], "when": st["when"], "value": 0.0, "pass": 0.0, "loop": 0.0, "n": len(rs), "run": st["run"],
                    "bad_args": None, "no_trace": sum(1 for r in rs if r.get("no_trace")), "empty": 0, "nodata": True,
                    "seconds": sum(r.get("seconds", 0) for r in rs) / len(rs), "hash": stack_hash(st["run"]), "passed": 0,
                    "outcomes": {why: len(rs)}, "stem": st["stem"], "repeats": sorted(r.get("repeat", 1) for r in rs), "partial": True})
            for ep, rs in by_ep.items():
                n = len(rs)
                p, lp = sum(1 for r in rs if r["passed"]) / n, sum(1 for r in rs if r["looped"]) / n
                empties = sum(1 for r in rs if is_empty_run(st["run"], st["stem"], r))
                e["cells"].setdefault(("a2a", agent, ep), []).append({
                    "epoch": st["epoch"], "when": st["when"], "value": p * (1 - lp), "pass": p, "loop": lp, "n": n, "run": st["run"],
                    "bad_args": bad_args_mean(rs), "no_trace": sum(1 for r in rs if r.get("no_trace")), "empty": empties,
                    # every episode completed without reply text: the channel failed, not the model (card 1215); such a run is
                    # no data for the cell and never a fail. A run with some empty episodes still counts them as not passed.
                    "nodata": empties == n,
                    "seconds": sum(r.get("seconds", 0) for r in rs) / n, "hash": stack_hash(st["run"]),
                    "passed": sum(1 for r in rs if r["passed"]), "outcomes": dict(Counter(r.get("outcome") or "?" for r in rs)),
                    "stem": st["stem"], "repeats": sorted(r.get("repeat", 1) for r in rs),
                    "partial": bool((st["rep"].get("params") or {}).get("partial"))})
        for tk in getattr(m, "tasks", []):
            ent(variant_name(tag_of(tk["run"]), tags))["tasks"].append(tk)
        for ut in getattr(m, "utility", []):
            ent(variant_name(tag_of(ut["run"]), tags))["utility"].append(ut)
        for lad in getattr(m, "ladders", []):
            e = ent(variant_name(tag_of(lad["run"]), tags))
            e["ladders"].append(lad)
            fam = "ladder2" if lad["data"].get("suite") == "ladder2" else "ladder"
            for rg in lad["data"].get("rungs", []):
                tk = rg.get("tokens")
                if not isinstance(tk, int) or rg.get("tool_correct") is None:
                    continue
                ap = rg.get("actual_prompt_tokens")
                if fam == "ladder" and isinstance(ap, (int, float)) and ap and ap < 0.75 * tk:
                    continue   # ladder v1 fills to the rung; a prompt far short of it (served context too small) did not measure that rung.
                               # Ladder v2 rungs are session budgets that start small, so its prompt size says nothing here.

                tc, lp = rg.get("tool_correct") or 0, rg.get("loop") or 0
                e["cells"].setdefault((fam, tk), []).append({
                    "epoch": lad["epoch"], "when": lad["when"], "value": tc * (1 - lp), "pass": tc, "loop": lp, "n": rg.get("n", 0), "run": lad["run"],
                    "bad_args": rg.get("bad_args"), "empty": 0, "seconds": rg.get("wall_mean"), "hash": stack_hash(lad["run"]),
                    "contaminated": bool(lad["data"].get("contaminated"))})
        for vn, e in variants.items():
            e["key"] = m.key + ("--" + vn if vn else "")
            e["title"] = m.title + (f" · {vn}" if vn else "")
            out.append(e)
    return out


def universe(ents):
    agents, eps, rungs, rungs2 = [a for a, _ in AGENTS], [e for e, _ in EPISODES], set(), set()
    for e in ents:
        for c in e["cells"]:
            if c[0] == "a2a":
                if c[1] not in agents:
                    agents.append(c[1])
                if c[2] not in eps:
                    eps.append(c[2])
            elif c[0] == "ladder2":
                rungs2.add(c[1])
            else:
                rungs.add(c[1])
    return [("a2a", a, ep) for a in agents for ep in eps] + [("ladder", t) for t in sorted(rungs)] + [("ladder2", t) for t in sorted(rungs2)]


def usable(entries):
    """The entries of a cell that carry data: runs where every episode came back without reply text are left out."""
    return [x for x in entries if not x.get("nodata")]


def pick_best(entries):
    return max(entries, key=lambda x: (x["value"], x["epoch"]))


def pick_latest(entries):
    return max(entries, key=lambda x: x["epoch"])


def score(ent, cells):
    present = [c for c in cells if usable(ent["cells"].get(c, []))]
    if not present:
        return None
    best = [pick_best(usable(ent["cells"][c])) for c in present]
    lat = [pick_latest(usable(ent["cells"][c])) for c in present]
    return {"best": 100 * sum(x["value"] for x in best) / len(best), "latest": 100 * sum(x["value"] for x in lat) / len(lat),
            "n": len(present), "N": len(cells), "best_dates": (min(x["when"] for x in best)[:10], max(x["when"] for x in best)[:10]),
            "latest_when": max(x["when"] for x in lat)[:10], "complete": len(present) == len(cells)}


def sub_model(m, variant, tags):
    """A copy of the model holding only the speed runs of one recipe variant (so a variant's speed is its own)."""
    same = lambda run: variant_name(tag_of(run), tags) == variant
    sub = copy.copy(m)
    sub.points = [p for p in m.points if same(p["run"])]
    sub.vbench = [v for v in m.vbench if same(v["run"])]
    return sub

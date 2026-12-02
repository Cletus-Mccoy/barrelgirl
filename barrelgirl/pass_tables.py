#!/usr/bin/env python3
"""pass_tables.py RESULTS_DIR [DATE_PREFIX] : markdown tables of one bench pass from the result folders (context ladder
rungs, agent A2A cells per episode). DATE_PREFIX (YYYYMMDD, default: every run) selects the pass; labels drop that date."""
import json, glob, os, re, sys, collections
R = sys.argv[1] if len(sys.argv) > 1 else "results"
DAY = sys.argv[2] if len(sys.argv) > 2 else ""
out = []
lad = []
for f in sorted(glob.glob(R + "/" + DAY + "*-ladder/ladder-*.json")):
    d = json.load(open(f)); st = {}
    try: st = json.load(open(os.path.dirname(f) + "/stack.json"))
    except Exception: pass
    lad.append((re.sub("-" + DAY + "$", "", d["label"]) if DAY else d["label"], d, st.get("stack_hash") == st.get("standard_hash")))
if lad:
    rungs = sorted({r["tokens"] for _, d, _ in lad for r in d["rungs"]})
    out.append("### Context ladder, tool-correct % (bad-argument % / no-call % / loop % in the next table)\n")
    out.append("| model/recipe | comparable stack | " + " | ".join("%dk" % (t // 1000) for t in rungs) + " |"); out.append("|---|---|" + "---|" * len(rungs))
    for lab, d, comp in lad:
        by = {r["tokens"]: r for r in d["rungs"]}
        out.append("| %s | %s | " % (lab, "yes" if comp else "no (low effort or other sampling)") + " | ".join(("%.0f" % (100 * by[t]["tool_correct"])) if t in by else "-" for t in rungs) + " |")
    out.append("\n| model/recipe | bad-arg % (max over rungs) | no-call % (max) | loop % (max) | ttft at 130k (s) | n per rung |"); out.append("|---|---|---|---|---|---|")
    for lab, d, comp in lad:
        rs = d["rungs"]; mx = lambda k: max((100 * r[k] for r in rs), default=0)
        t130 = next((r["ttft_mean"] for r in rs if r["tokens"] == 130000), None)
        out.append("| %s | %.0f | %.0f | %.0f | %s | %s |" % (lab, mx("bad_args"), mx("no_call"), mx("loop"), ("%.0f" % t130) if t130 else "-", rs[0]["n"] if rs else "-"))
cells = collections.defaultdict(dict)
for d in sorted(glob.glob(R + "/" + DAY + "*agents-a2a-*")):
    m = re.match(r".*/\d{8}-\d{6}-agents-a2a-(.*)$", d)
    if not m: continue
    label = m.group(1)
    for f in glob.glob(d + "/*.agents.json"):
        j = json.load(open(f)); agent = os.path.basename(f).split("__")[-1].replace(".agents.json", "")
        by = collections.defaultdict(list)
        for r in j.get("runs", []):
            if r.get("protocol") == "a2a" and not r.get("api_error"): by[r["episode"]].append(r)
        cells[(re.sub("-" + DAY + "$", "", label.replace("hermes-", "")) if DAY else label.replace("hermes-", ""), agent)] = {ep: (len(rs), sum(1 for r in rs if r.get("passed")), sum(1 for r in rs if r.get("looped")), collections.Counter(r.get("outcome") for r in rs)) for ep, rs in by.items()}
if cells:
    out.append("\n### Agents A2A" + (", " + DAY if DAY else "") + " (reps, passed, looped; outcomes)\n"); out.append("| model/recipe | agent | control_ok | empty_search | blocked |"); out.append("|---|---|---|---|---|")
    for (lab, ag), e in sorted(cells.items()):
        f = lambda x: ("%d reps, %d pass, %d loop (%s)" % (e[x][0], e[x][1], e[x][2], ", ".join("%s %d" % kv for kv in e[x][3].items()))) if x in e else "-"
        out.append("| %s | %s | %s | %s | %s |" % (lab, ag, f("control_ok"), f("empty_search"), f("blocked")))
print("\n".join(out))

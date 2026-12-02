#!/usr/bin/env python3
"""coverage.py RESULTS_DIR [OUT] : model x agent x episode coverage from the result folders. cell = reps/pass/loop of the NEWEST run, date."""
import json, glob, os, re, sys, collections
R = sys.argv[1] if len(sys.argv) > 1 else "results"
cells = collections.defaultdict(dict)   # (model, agent) -> episode -> (date, reps, passed, looped)
for d in sorted(glob.glob(R + "/*agents-a2a-*")):
    m = re.match(r".*/(\d{8})-\d{6}-agents-a2a-(.*)$", d)
    if not m: continue
    date, label = m.groups()
    for f in glob.glob(d + "/*.agents.json"):
        try: j = json.load(open(f))
        except Exception: continue
        agent = os.path.basename(f).split("__")[-1].replace(".agents.json", "")
        by = collections.defaultdict(list)
        for r in j.get("runs", []):
            if r.get("protocol") == "a2a" and not r.get("api_error"): by[r["episode"]].append(r)
        for ep, rs in by.items():
            cells[(label, agent)][ep] = (date, len(rs), sum(1 for r in rs if r.get("passed")), sum(1 for r in rs if r.get("looped")))
eps = ["control_ok", "empty_search", "blocked"]
lines = ["model/label | agent | " + " | ".join(eps)]
for (label, agent), e in sorted(cells.items()):
    lines.append("%s | %s | " % (label, agent) + " | ".join(("%d reps %d pass %d loop %s" % (e[x][1], e[x][2], e[x][3], e[x][0])) if x in e else "-" for x in eps))
txt = "\n".join(lines); print(txt)
if len(sys.argv) > 2: open(sys.argv[2], "w").write(txt)

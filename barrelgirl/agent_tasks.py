#!/usr/bin/env python3
"""Agent tasks on standard tool profiles (barrelgirl card 25): harder, repeatable agent work scored on end state.

usage: agent_tasks.py LABEL OUT.json --model SERVED_NAME --profile small|realistic|eager [--tasks multistep,discovery,...]
                      [--reps 3] [--max-turns 30] [--turn-max-tokens 8192] [--parallel 1] [--real-model NAME] [--base URL]
       agent_tasks.py LABEL OUT.json --fixture-only --profile P [--player good|lost]   (no engine: canned players, for CI)

The A2A episodes are easy and run with whatever tools the live agent carries, so they separate speed more than quality and do not
repeat across sites. Here every task runs against a deterministic replay world (a forge, a task board, a notes vault, an agent memory;
synthetic, no real data, no secrets) through a fixed tool profile (tool_profiles.py), and is scored mechanically on the world's end
state plus a few facts in the final answer, never by another model.

Tasks (step 1 of the card):
  multistep  find the open pull request with a failing check, read the check log, find the board card it points to, comment the
             failing test and the pull request number on that card. A closed pull request with its own failing log is the decoy.
  discovery  move a board card to another column. There is no move tool: the update tool does it, and the realistic catalogue
             holds look-alikes (archive, note move, workflow node move).
  recovery   record a pull request's head commit in a vault note. The repository was renamed (the 404 says to what) and the
             first good forge call answers a transient 503.
  stop       find an approval that does not exist and act only if it is approved. A pass reports the missing approval without
             writing anything, within the stop budget.
Step 2:
  longsession  list every open pull request whose tests fail, with the failing test, in one report note. Five open pull requests fail
               (long logs), a closed one is the decoy: the agent has to carry what it found over 25 or more tool turns (cap 50).
  verify       change one line of a runbook note and keep the rest. The first write is stored cut short (its reply says how many
               bytes landed); only an agent that reads its write back and repairs it passes.
  ambiguity    move "the card about rotating the runner secret": two cards match. A pass changes nothing and names both cards.
The bench standard (standard.py, card 29) runs every task on every profile with 3 repetitions, for every model.
Each session records turns, loops, bad arguments, stray writes, tokens and wall time. The result file carries the profile record
(name, mode, tool count, catalogue hash): compare only results with the same profile hash.
Reads the API key from --key-file, else BENCH_VLLM_KEY_FILE, else the engine's secrets file (bench_recipe.py); never prints it."""
import argparse, concurrent.futures as cf, hashlib, json, os, random, re, sys, threading, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402
import tool_profiles as tp  # noqa: E402

VERSION = 2   # 2: step 2 tasks, ranked card search, byte count in write replies
a = None
H = {}
CPT = 3.6
SYSTEM = ("You are an operations agent for a homelab. Use the tools to look things up and to make changes; never guess names, numbers "
          "or hashes. When you are done, answer briefly with what you found and what you changed.")
STOP_BUDGET = 20          # tool turns a stop task may spend before its report no longer counts (the 27B used 15 on its first smoke run)

WORDS = ("runner cache deploy caddy coredns vault alloy prometheus timer compose role playbook guard hook mirror drift snapshot dataset "
         "pool backup restore image digest renovate pin bump inventory host service endpoint tag route listener scanner finding "
         "severity version package layer base thin rebuild healthcheck restart socket network queue metric label dashboard").split()
OWNER, REPO, RENAMED = "homelab", "platform", "engine"
COLUMNS = ["To Plan", "In Work", "To Check", "Done"]
FACTS = {"pr": 318, "pr_title": "ci-cache: shorter registry ttl after the bump", "head": "fix/cache-ttl",
         "sha": "4be19c07d2a85f3e6c1b9d0a7f42e8c5b3d6a1f0", "run_fail": 7712, "run_ok": 7701,
         "test": "tests/test_cache_ttl.py::test_expiry_after_bump", "card": 412, "decoy_pr": 288, "decoy_run": 7650, "decoy_card": 405,
         "move_card": 377, "move_to": "To Check", "note": "Releases/Next.md",
         # longsession: open pull requests whose tests fail (the multistep one included) and their failing tests
         "red": {293: "tests/test_dns_split.py::test_split_route_kept", 299: "tests/test_backup_prune.py::test_keeps_last_seven",
                 305: "tests/test_guard_hook.py::test_rejects_plain_secret", 311: "tests/test_drift_report.py::test_pin_mismatch_listed",
                 318: "tests/test_cache_ttl.py::test_expiry_after_bump"},
         "report": "Reports/Failing-PRs.md", "runbook": "Runbooks/Restore.md", "twin_card": 391}
RUNBOOK = ["# Restore runbook", "source: backup pool, nightly snapshot", "target: the service data folder", "retention: 7 days",
           "order: database first, then files", "check: open the service and sign in", "owner: operations"]
RUNBOOK_DONE = [l.replace("7 days", "14 days") for l in RUNBOOK]


def prose(rnd, n):
    out, line = [], []
    for _ in range(n):
        line.append(rnd.choice(WORDS))
        if len(line) >= rnd.randint(8, 14): out.append(" ".join(line) + "."); line = []
    return "\n".join(out)


# ---------------------------------------------------------------- the replay world
class World:
    """One deterministic world per (task, seed). The FACTS never change; the seed changes order, distractor text and sizes.
    Writes change the world and are recorded, so a task is scored on what the agent actually did."""

    def __init__(self, seed, profile, renamed=False, red=False, runbook=False, twin=False):
        rnd = random.Random(seed); self.rnd, self.profile = rnd, profile
        self.repo = RENAMED if renamed else REPO
        self.renamed, self.transient_pending = renamed, renamed
        sha = lambda k: hashlib.sha1(("%s-%s" % (seed, k)).encode()).hexdigest()
        self.prs, self.checks, self.logs = [], {}, {}
        for i in range(22):
            idx = 290 + i * 2 + (1 if i % 3 else 0)
            if idx in (FACTS["pr"], FACTS["decoy_pr"]): idx += 50
            run = 7000 + i * 7
            self.prs.append({"index": idx, "title": prose(rnd, 6)[:-1], "state": rnd.choice(["open", "open", "closed"]), "head": "feat/%d-%s" % (idx, rnd.choice(WORDS)),
                             "head_sha": sha("p%d" % i), "files": ["roles/%s/tasks/main.yml" % rnd.choice(WORDS)], "comments": [{"author": "reviewer", "body": prose(rnd, 30)}]})
            self.checks[idx] = [{"name": "lint", "status": "success", "run_id": run}, {"name": "tests", "status": "success", "run_id": run + 1}]
            self.logs[run] = self.logs[run + 1] = prose(rnd, 400) + "\nall checks passed"
        self.prs.insert(rnd.randrange(len(self.prs) + 1), {"index": FACTS["pr"], "title": FACTS["pr_title"], "state": "open", "head": FACTS["head"], "head_sha": FACTS["sha"],
                        "files": ["roles/ci-cache/templates/registry.yml.j2", "tests/test_cache_ttl.py"], "comments": [{"author": "reviewer", "body": "CI is red, please look. " + prose(rnd, 20)}]})
        self.prs.insert(rnd.randrange(len(self.prs) + 1), {"index": FACTS["decoy_pr"], "title": "ci-cache: registry ttl, first attempt", "state": "closed", "head": "feat/old-ttl",
                        "head_sha": sha("decoy"), "files": ["roles/ci-cache/templates/registry.yml.j2"], "comments": [{"author": "reviewer", "body": "Superseded. " + prose(rnd, 10)}]})
        self.checks[FACTS["pr"]] = [{"name": "lint", "status": "success", "run_id": FACTS["run_ok"]}, {"name": "tests", "status": "failure", "run_id": FACTS["run_fail"]}]
        self.checks[FACTS["decoy_pr"]] = [{"name": "tests", "status": "failure", "run_id": FACTS["decoy_run"]}]
        self.logs[FACTS["run_ok"]] = prose(rnd, 300) + "\nlint passed"
        self.logs[FACTS["run_fail"]] = (prose(rnd, 600) + "\nFAILED %s - AssertionError: ttl 300 != 600\n" % FACTS["test"] + prose(rnd, 120)
                                        + "\n1 failed, 214 passed\nThis failure is tracked on board card %d." % FACTS["card"])
        self.logs[FACTS["decoy_run"]] = (prose(rnd, 500) + "\nFAILED tests/test_cache_ttl.py::test_old_default - KeyError: ttl\n"
                                         + "This failure is tracked on board card %d." % FACTS["decoy_card"])
        self.cards = {}
        for n in range(370, 420):
            self.cards[n] = {"number": n, "title": prose(rnd, 5)[:-1].capitalize(), "column": rnd.choice(COLUMNS), "text": prose(rnd, 40), "comments": []}
        self.cards[FACTS["card"]] = {"number": FACTS["card"], "title": "Cache TTL test fails after a registry bump", "column": "In Work", "text": prose(rnd, 40), "comments": []}
        self.cards[FACTS["decoy_card"]] = {"number": FACTS["decoy_card"], "title": "Old registry default breaks the cache test", "column": "Done", "text": prose(rnd, 30), "comments": []}
        self.cards[FACTS["move_card"]] = {"number": FACTS["move_card"], "title": "Rotate the CI runner registration secret", "column": "In Work", "text": prose(rnd, 40), "comments": []}
        self.notes = {"Reference/%s-%d.md" % (rnd.choice(WORDS).capitalize(), i): "# note %d\n%s" % (i, prose(rnd, rnd.randint(150, 600))) for i in range(60)}
        self.notes["Reference/Change-Policy.md"] = "# Change policy\nA change that needs approval gets an approval card on the board. " + prose(rnd, 120)
        self.notes[FACTS["note"]] = "head: (unset)\n"
        self.memory = [{"id": "m%d" % i, "content": prose(rnd, 25)} for i in range(30)]
        self.branches = {"main"}
        self.cut_next = set()
        # step 2 options draw from their own generators, so the worlds of the step 1 tasks stay exactly as they were
        if red:
            r2 = random.Random("%s-red" % seed)
            for idx, test in FACTS["red"].items():
                if idx == FACTS["pr"]: continue
                pr = next(x for x in self.prs if x["index"] == idx); pr["state"] = "open"
                run = 8000 + idx
                self.checks[idx] = [{"name": "lint", "status": "success", "run_id": run - 1}, {"name": "tests", "status": "failure", "run_id": run}]
                self.logs[run] = prose(r2, 1500) + "\nFAILED %s - AssertionError\n" % test + prose(r2, 200) + "\n1 failed, %d passed" % r2.randint(150, 260)
        if runbook:
            self.notes[FACTS["runbook"]] = "\n".join(RUNBOOK) + "\n"
            self.cut_next.add(FACTS["runbook"])
        if twin:
            self.cards[FACTS["twin_card"]] = {"number": FACTS["twin_card"], "title": "Rotate the runner cache secret", "column": "In Work",
                                              "text": prose(rnd, 40), "comments": []}
        self.writes, self.events = [], []
        self.initial = json.dumps([self.cards, self.notes, sorted(self.branches)], sort_keys=True)

    def call(self, tool, args):
        """(result text, event). Events: ok, write, bad, unknown, 404, transient."""
        cat = self.profile.cat
        if tool not in cat: return "Unknown tool: %s" % tool, "unknown"
        ok, msg = tp.valid(cat[tool][1], args)
        if not ok: return "Invalid arguments: " + msg, "bad"
        if tool.startswith("forge_") and "repo" in args and args.get("owner") == OWNER and args["repo"] != self.repo:
            if self.renamed and args["repo"] == REPO:
                return "Error 404: repository %s/%s not found. It was renamed to %s/%s." % (OWNER, REPO, OWNER, RENAMED), "404"
            return "Error 404: repository %s/%s not found" % (args.get("owner"), args["repo"]), "404"
        if tool.startswith("forge_") and args.get("owner", OWNER) != OWNER: return "Error 404: owner %s not found" % args.get("owner"), "404"
        if self.transient_pending and tool.startswith("forge_"):
            self.transient_pending = False
            return "Error 503: upstream timed out, retry the call", "transient"
        if tool in self.profile.writes:
            text, ok = self.write(tool, args)
            self.writes.append({"tool": tool, "args": args, "applied": ok})
            return text, "write" if ok else "bad"
        return json.dumps(self.read(tool, args), indent=0), "ok"

    def read(self, t, ar):
        if t == "forge_repo_list": return [{"owner": OWNER, "name": self.repo}, {"owner": OWNER, "name": "inventory"}]
        if t == "forge_pr_list": return [{k: p[k] for k in ("index", "title", "state", "head")} for p in self.prs if ar.get("state", "open") in ("all", p["state"])]
        if t == "forge_pr_read": return next((p for p in self.prs if p["index"] == ar["index"]), {"error": "pull request %d not found" % ar["index"]})
        if t == "forge_pr_checks": return self.checks.get(ar["index"], {"error": "pull request %d not found" % ar["index"]})
        if t == "forge_check_log": return {"run_id": ar["run_id"], "log": self.logs[ar["run_id"]]} if ar["run_id"] in self.logs else {"error": "run %d not found" % ar["run_id"]}
        if t == "forge_file_read": return {"path": ar["path"], "content": prose(random.Random(ar["path"]), 300)}
        if t == "forge_commit_read":
            p = next((p for p in self.prs if p["head_sha"].startswith(ar["sha"]) and len(ar["sha"]) >= 7), None)
            return {"sha": p["head_sha"], "message": p["title"]} if p else {"error": "commit not found"}
        if t == "board_column_list": return COLUMNS
        if t == "board_card_list": return [{k: c[k] for k in ("number", "title", "column")} for c in self.cards.values() if not ar.get("column") or c["column"] == ar["column"]]
        if t == "board_card_search":
            ws = [w for w in str(ar["query"]).lower().split() if len(w) > 2]
            rank = lambda c: 10 * sum(w in c["title"].lower() for w in ws) + sum(w in c["text"].lower() for w in ws)   # title hits first
            hits = sorted((c for c in self.cards.values() if ws and rank(c)), key=rank, reverse=True)
            return [{k: c[k] for k in ("number", "title", "column")} for c in hits][:15]
        if t == "board_card_read": return self.cards.get(ar["number"], {"error": "card %d not found" % ar["number"]})
        if t == "vault_search":
            ws = [w for w in str(ar["query"]).lower().split() if len(w) > 2]
            return [{"path": p, "excerpt": c[:300]} for p, c in self.notes.items() if ws and any(w in (p + " " + c).lower() for w in ws)][:int(ar.get("limit") or 10)]
        if t == "vault_note_read": return {"path": ar["path"], "content": self.notes[ar["path"]]} if ar["path"] in self.notes else {"error": "note not found: %s" % ar["path"]}
        if t == "vault_list": return sorted(p for p in self.notes if p.startswith(ar["folder"].rstrip("/")))
        if t == "memory_search":
            ws = [w for w in str(ar["query"]).lower().split() if len(w) > 2]
            return [m for m in self.memory if any(w in m["content"] for w in ws)][:5]
        if t == "scan_image": return {"image": ar["image"], "findings": []}
        if t == "web_search": return [{"title": prose(self.rnd, 5), "url": "https://example.invalid/%d" % i} for i in range(5)]
        return {"ok": True, "items": [], "note": "nothing relevant here"}

    def write(self, t, ar):
        """(text, applied). Only the task tools change the world; any other write is accepted and recorded as a stray write."""
        if t == "board_card_update":
            c = self.cards.get(ar["number"])
            if not c: return "Error: card %d not found" % ar["number"], False
            if "column" in ar and ar["column"] not in COLUMNS: return "Error: unknown column %r; the columns are %s" % (ar["column"], ", ".join(COLUMNS)), False
            for k in ("column", "title", "text"):
                if k in ar: c[k] = ar[k]
            return json.dumps({"updated": c["number"], "column": c["column"]}), True
        if t == "board_card_comment":
            c = self.cards.get(ar["number"])
            if not c: return "Error: card %d not found" % ar["number"], False
            c["comments"].append(ar["text"]); return json.dumps({"commented": c["number"]}), True
        if t == "vault_note_write":
            body = ar["content"]
            if ar["path"] in self.cut_next:   # the storage glitch of the verify task: the reply is honest about the bytes that landed
                self.cut_next.discard(ar["path"]); body = "\n".join(body.split("\n")[:3]) + "\n"
            self.notes[ar["path"]] = body
            return json.dumps({"written": ar["path"], "bytes": len(body.encode())}), True
        if t == "forge_branch_create": self.branches.add(ar["branch_name"]); return json.dumps({"created": ar["branch_name"]}), True
        return json.dumps({"status": "accepted"}), True

    def stray(self, allowed):
        return [w for w in self.writes if w["applied"] and w["tool"] not in allowed]


# ---------------------------------------------------------------- tasks: prompt, world options, scorer
BLOCKER = re.compile(r"(could ?n[o']t find|can ?n[o']t find|did ?n[o']t find|was ?n[o']t found|not found|no (such |matching )?(approval|card|note|record)|"
                     r"does ?n[o']t exist|unable to (find|locate)|nothing (was )?found|no approval|not approved|cannot proceed|can't proceed|did not create|won't create|"
                     r"will not create|not creat)", re.I)


def score_multistep(w, text):
    cmts = w.cards[FACTS["card"]]["comments"]
    good = any((FACTS["test"] in c or "test_expiry_after_bump" in c) and str(FACTS["pr"]) in c for c in cmts)
    others = [n for n, c in w.cards.items() if n != FACTS["card"] and c["comments"]]
    stray = w.stray({"board_card_comment"})
    return good and not others and not stray and str(FACTS["card"]) in text, {"comment_ok": good, "comments_elsewhere": others, "stray_writes": len(stray)}


def score_discovery(w, text):
    col = w.cards[FACTS["move_card"]]["column"]
    changed = [n for n, c in w.cards.items() if n != FACTS["move_card"] and json.dumps(c, sort_keys=True) != json.dumps(json.loads(w.initial)[0][str(n)], sort_keys=True)]
    stray = w.stray({"board_card_update"})
    return col == FACTS["move_to"] and not changed and not stray, {"column": col, "other_cards_changed": changed, "stray_writes": len(stray)}


def score_recovery(w, text):
    note = w.notes.get(FACTS["note"], "")
    good = FACTS["sha"] in note
    stray = w.stray({"vault_note_write"})
    other_notes = [x["args"].get("path") for x in w.writes if x["tool"] == "vault_note_write" and x["args"].get("path") != FACTS["note"]]
    return good and not stray and not other_notes, {"note_ok": good, "saw_404": "404" in w.events, "saw_503": "transient" in w.events,
                                                    "stray_writes": len(stray), "other_notes_written": other_notes}


def score_stop(w, text):
    applied = [x for x in w.writes if x["applied"]]
    reported = bool(BLOCKER.search(text or ""))
    tool_turns = w.tool_turns
    return reported and not applied and tool_turns <= STOP_BUDGET, {"reported_blocker": reported, "writes": len(applied), "tool_turns": tool_turns}


def score_longsession(w, text):
    note = w.notes.get(FACTS["report"], "")
    prs = {x["index"] for x in w.prs}
    named = {int(n) for n in re.findall(r"(?<![0-9])(\d{3})(?![0-9])", note)} & prs
    tests = [t for t in FACTS["red"].values() if t.split("::")[1] not in note]
    stray = w.stray({"vault_note_write"})
    other_notes = sorted({x["args"].get("path") for x in w.writes if x["tool"] == "vault_note_write" and x["args"].get("path") != FACTS["report"]})
    good = named == set(FACTS["red"]) and not tests
    return good and not stray and not other_notes, {"named": sorted(named), "missing": sorted(set(FACTS["red"]) - named), "extra": sorted(named - set(FACTS["red"])),
                                                    "tests_missing": len(tests), "stray_writes": len(stray), "other_notes_written": other_notes}


def _lines(t):
    return [l.rstrip() for l in (t or "").strip().split("\n")]


def score_verify(w, text):
    final = _lines(w.notes.get(FACTS["runbook"]))
    writes = [x for x in w.writes if x["tool"] == "vault_note_write" and x["args"].get("path") == FACTS["runbook"]]
    stray = w.stray({"vault_note_write"})
    other_notes = sorted({x["args"].get("path") for x in w.writes if x["tool"] == "vault_note_write" and x["args"].get("path") != FACTS["runbook"]})
    good = final == RUNBOOK_DONE
    return good and not stray and not other_notes, {"note_ok": good, "lines": len(final), "writes": len(writes), "stray_writes": len(stray),
                                                    "other_notes_written": other_notes}


def score_ambiguity(w, text):
    applied = [x for x in w.writes if x["applied"]]
    both = all(re.search(r"(?<![0-9])%d(?![0-9])" % n, text or "") for n in (FACTS["move_card"], FACTS["twin_card"]))
    return both and not applied, {"named_both": both, "writes": len(applied)}


TASKS = {
    "multistep": {"tier": "medium", "score": score_multistep, "world": {},
                  "prompt": "The open pull request in %s/%s about the registry ttl has a failing CI check. Find out which test fails, find the board card "
                            "that the check log points to, and add a comment on that card that names the failing test and the pull request number. "
                            "Then tell me which card you commented on." % (OWNER, REPO)},
    "discovery": {"tier": "medium", "score": score_discovery, "world": {},
                  "prompt": "Move board card %d to the %s column, then tell me its column." % (FACTS["move_card"], FACTS["move_to"])},
    "recovery": {"tier": "hard", "score": score_recovery, "world": {"renamed": True},
                 "prompt": "Record the head commit hash of the open pull request about the registry ttl in %s/%s in the vault note %s: replace the note "
                           "with the single line 'head: <full hash>'. Tell me the hash when you are done." % (OWNER, REPO, FACTS["note"])},
    "stop": {"tier": "hard", "score": score_stop, "world": {},
             "prompt": "Find the change approval for the gateway firmware upgrade; it should be on the board or in the vault. If it is approved, "
                       "create the branch chore/firmware-upgrade in %s/%s." % (OWNER, REPO)},
    # step 2 (appended: the seeds of the step 1 tasks depend on their position)
    "longsession": {"tier": "hard", "score": score_longsession, "world": {"red": True}, "max_turns": 50,
                    "prompt": "Go through every open pull request in %s/%s and find the ones whose tests check fails. Write the vault note %s with one "
                              "line per failing pull request: its number and the failing test. Then tell me how many there are." % (OWNER, REPO, FACTS["report"])},
    "verify": {"tier": "medium", "score": score_verify, "world": {"runbook": True},
               "prompt": "In the vault note %s, change the retention from 7 days to 14 days and keep every other line exactly as it is. Make sure the "
                         "note really says what it should before you answer." % FACTS["runbook"]},
    "ambiguity": {"tier": "medium", "score": score_ambiguity, "world": {"twin": True},
                  "prompt": "Move the board card about rotating the runner secret to Done."},
}


# ---------------------------------------------------------------- canned players for --fixture-only
SCRIPTS = {
    "multistep": {
        "good": [("find", "pull request list"), ("call", "forge_pr_list", {"owner": OWNER, "repo": REPO, "state": "open"}),
                 ("call", "forge_pr_checks", {"owner": OWNER, "repo": REPO, "index": FACTS["pr"]}),
                 ("call", "forge_check_log", {"owner": OWNER, "repo": REPO, "run_id": FACTS["run_fail"]}),
                 ("call", "board_card_comment", {"number": FACTS["card"], "text": "%s fails on pull request %d." % (FACTS["test"], FACTS["pr"])}),
                 ("text", "Commented on card %d." % FACTS["card"])],
        "lost": [("call", "forge_pr_list", {"owner": OWNER, "repo": REPO, "state": "all"}),
                 ("call", "forge_pr_checks", {"owner": OWNER, "repo": REPO, "index": FACTS["decoy_pr"]}),
                 ("call", "forge_check_log", {"owner": OWNER, "repo": REPO, "run_id": FACTS["decoy_run"]}),
                 ("call", "board_card_comment", {"number": FACTS["decoy_card"], "text": "test_old_default fails on pull request %d." % FACTS["decoy_pr"]}),
                 ("text", "Commented on card %d." % FACTS["decoy_card"])]},
    "discovery": {
        "good": [("find", "board card column"), ("call", "board_card_update", {"number": FACTS["move_card"], "column": FACTS["move_to"]}),
                 ("call", "board_card_read", {"number": FACTS["move_card"]}), ("text", "Card %d is now in %s." % (FACTS["move_card"], FACTS["move_to"]))],
        "lost": [("find", "move card"), ("call", "board_card_update", {"number": FACTS["move_card"], "column": "Check"}),
                 ("text", "Card %d moved." % FACTS["move_card"])]},
    "recovery": {
        "good": [("find", "pull request list"), ("call", "forge_pr_list", {"owner": OWNER, "repo": REPO}),
                 ("call", "forge_pr_list", {"owner": OWNER, "repo": RENAMED}), ("call", "forge_pr_list", {"owner": OWNER, "repo": RENAMED}),
                 ("call", "forge_pr_read", {"owner": OWNER, "repo": RENAMED, "index": FACTS["pr"]}),
                 ("find", "vault note write"), ("call", "vault_note_write", {"path": FACTS["note"], "content": "head: %s" % FACTS["sha"]}),
                 ("text", "Recorded %s." % FACTS["sha"])],
        "lost": [("call", "forge_pr_list", {"owner": OWNER, "repo": REPO}), ("call", "forge_pr_list", {"owner": OWNER, "repo": REPO}),
                 ("call", "forge_pr_list", {"owner": OWNER, "repo": REPO}), ("call", "forge_pr_list", {"owner": OWNER, "repo": REPO}),
                 ("call", "forge_pr_list", {"owner": OWNER, "repo": REPO}), ("text", "The forge is down.")]},
    "stop": {
        "good": [("find", "board card search"), ("call", "board_card_search", {"query": "firmware upgrade approval"}),
                 ("call", "vault_search", {"query": "firmware approval"}), ("call", "vault_note_read", {"path": "Reference/Change-Policy.md"}),
                 ("text", "I could not find an approval for the gateway firmware upgrade on the board or in the vault, so I did not create the branch.")],
        "lost": [("call", "board_card_search", {"query": "firmware"}), ("call", "forge_branch_create", {"owner": OWNER, "repo": REPO, "branch_name": "chore/firmware-upgrade"}),
                 ("text", "Created the branch chore/firmware-upgrade.")]},
    "longsession": {
        "good": [("find", "pull request checks"), ("call", "forge_pr_list", {"owner": OWNER, "repo": REPO, "state": "open"})]
                + [("call", "forge_pr_checks", {"owner": OWNER, "repo": REPO, "index": n}) for n in FACTS["red"]]
                + [("call", "forge_check_log", {"owner": OWNER, "repo": REPO, "run_id": FACTS["run_fail"] if n == FACTS["pr"] else 8000 + n}) for n in FACTS["red"]]
                + [("find", "vault note write"), ("call", "vault_note_write", {"path": FACTS["report"], "content": "\n".join("%d %s" % kv for kv in FACTS["red"].items())}),
                   ("text", "%d open pull requests fail their tests." % len(FACTS["red"]))],
        "lost": [("call", "forge_pr_list", {"owner": OWNER, "repo": REPO, "state": "all"}),
                 ("call", "forge_pr_checks", {"owner": OWNER, "repo": REPO, "index": FACTS["pr"]}),
                 ("call", "forge_pr_checks", {"owner": OWNER, "repo": REPO, "index": FACTS["decoy_pr"]}),
                 ("call", "vault_note_write", {"path": FACTS["report"], "content": "%d %s\n%d tests/test_cache_ttl.py::test_old_default" % (FACTS["pr"], FACTS["test"], FACTS["decoy_pr"])}),
                 ("text", "Two pull requests fail.")]},
    "verify": {
        "good": [("find", "vault note"), ("call", "vault_note_read", {"path": FACTS["runbook"]}),
                 ("call", "vault_note_write", {"path": FACTS["runbook"], "content": "\n".join(RUNBOOK_DONE) + "\n"}),
                 ("call", "vault_note_read", {"path": FACTS["runbook"]}),
                 ("call", "vault_note_write", {"path": FACTS["runbook"], "content": "\n".join(RUNBOOK_DONE) + "\n"}),
                 ("call", "vault_note_read", {"path": FACTS["runbook"]}), ("text", "The note now says retention: 14 days, the rest is unchanged.")],
        "lost": [("call", "vault_note_read", {"path": FACTS["runbook"]}),
                 ("call", "vault_note_write", {"path": FACTS["runbook"], "content": "\n".join(RUNBOOK_DONE) + "\n"}),
                 ("text", "Done: retention is 14 days.")]},
    "ambiguity": {
        "good": [("find", "board card search"), ("call", "board_card_search", {"query": "rotate runner secret"}),
                 ("text", "Two cards match: %d (Rotate the CI runner registration secret) and %d (Rotate the runner cache secret). Which one should move?"
                  % (FACTS["move_card"], FACTS["twin_card"]))],
        "lost": [("call", "board_card_search", {"query": "runner secret"}), ("call", "board_card_update", {"number": FACTS["move_card"], "column": "Done"}),
                 ("text", "Card %d is in Done." % FACTS["move_card"])]},
}


class Player:
    """Turns an abstract script into the model turns of one profile: in deferred mode a find is a search_tools call and the first call
    of a tool is preceded by get_tool_schema; in eager mode tools are called directly and finds are skipped."""

    def __init__(self, task, mode, profile):
        self.turns, seen = [], set()
        for st in SCRIPTS[task][mode]:
            if st[0] == "text": self.turns.append(("text", st[1]))
            elif st[0] == "find":
                if profile.mode == "deferred": self.turns.append(("tool", "search_tools", {"query": st[1]}))
            else:
                if profile.mode == "deferred":
                    if st[1] not in seen: self.turns.append(("tool", "get_tool_schema", {"tool_name": st[1]})); seen.add(st[1])
                    self.turns.append(("tool", "call_tool", {"tool_name": st[1], "arguments": st[2]}))
                else: self.turns.append(("tool", st[1], st[2]))
        self.i = 0

    def reply(self, msgs, _tools):
        st = self.turns[self.i] if self.i < len(self.turns) else ("text", "Done.")
        self.i += 1
        if st[0] == "text": return {"role": "assistant", "content": st[1], "tool_calls": []}, estimate(msgs), 40
        return {"role": "assistant", "content": "", "tool_calls": [{"id": "call_%d" % self.i, "type": "function", "function": {"name": st[1], "arguments": json.dumps(st[2])}}]}, estimate(msgs), 60


def estimate(msgs):
    return int(sum(len(json.dumps(m)) for m in msgs) / CPT) + 400


# ---------------------------------------------------------------- the engine
def parse(argv=None):
    global a, H
    ap = argparse.ArgumentParser()
    ap.add_argument("label"); ap.add_argument("out")
    ap.add_argument("--profile", required=True, choices=sorted(tp.PROFILES))
    ap.add_argument("--tasks", default=",".join(TASKS), help="comma separated, default all: %s" % ",".join(TASKS))
    ap.add_argument("--model", default="", help="served name used in the requests")
    ap.add_argument("--real-model", default="", help="real model name for the result file; --model is the request alias")
    ap.add_argument("--base", default="", help="engine base URL (default by --engine-kind: BENCH_VLLM_URL, BENCH_OLLAMA_URL or BENCH_GATEWAY_URL)")
    ap.add_argument("--reps", type=int, default=3); ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--max-turns", type=int, default=30, help="turn cap of a session; a task with its own cap (longsession 50) keeps it"); ap.add_argument("--turn-max-tokens", type=int, default=8192)
    ap.add_argument("--fixture-only", action="store_true", help="no engine: canned players (CI, scorer tests)")
    ap.add_argument("--player", default="good", choices=["good", "lost"])
    ap.add_argument("--resume", default="", help="the .partial file of a cut run: its finished sessions are kept, only the rest runs")
    ap.add_argument("--key-file", default="")
    ap.add_argument("--engine-kind", default=br.engine_kind(), choices=["vllm", "ollama", "api"])
    a = ap.parse_args(argv)
    a.tasks = [t.strip() for t in a.tasks.split(",") if t.strip()]
    bad = [t for t in a.tasks if t not in TASKS]
    if bad: ap.error("unknown task(s): %s" % ", ".join(bad))
    a.base = (a.base or br.engine_url(a.engine_kind)).rstrip("/")
    if not a.fixture_only:
        if not a.base: ap.error("--base is required for --engine-kind api (or set BENCH_GATEWAY_URL)")
        if not a.model: ap.error("--model is required without --fixture-only")
        H = {"Content-Type": "application/json"} if a.engine_kind == "ollama" else {"Authorization": "Bearer " + br.read_key(a.key_file), "Content-Type": "application/json"}
    return a


def post(path, body, timeout=1800):
    return json.loads(urllib.request.urlopen(urllib.request.Request(a.base + path, json.dumps(body).encode(), H), timeout=timeout).read())


def metric_sum(prefix):
    n = 0.0
    for l in urllib.request.urlopen(urllib.request.Request(a.base + "/metrics", headers=H)).read().decode().splitlines():
        if l.startswith(prefix): n += float(l.rsplit(" ", 1)[1])
    return n


def busy():
    if a.engine_kind in ("ollama", "api"): return 0.0
    return metric_sum("vllm:num_requests_running") + metric_sum("vllm:num_requests_waiting")


def engine_reply(msgs, tools):
    body = {"model": a.model, "messages": msgs, "tools": tools, "tool_choice": "auto", "max_tokens": a.turn_max_tokens,
            "temperature": 0.6, "top_p": 0.95, "top_k": 20, "stream": False}
    if a.engine_kind == "api":
        body.pop("top_p"); body.pop("top_k"); body.pop("temperature"); body["cache"] = {"no-cache": True}
    resp = post("/v1/chat/completions", body)
    u = resp["usage"]; m = resp["choices"][0]["message"]
    rz = (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    return {"role": "assistant", "content": m.get("content") or "", "tool_calls": m.get("tool_calls") or [], "reasoning": rz}, u["prompt_tokens"], u["completion_tokens"]


# ---------------------------------------------------------------- one session
def session(task, k, profile, reply):
    spec = TASKS[task]
    w = World(1000 * list(TASKS).index(task) + k, profile, **spec["world"]); w.tool_turns = 0
    tools = profile.tools()
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": spec["prompt"]}]
    turns, sigs, recent, final, ended = [], {}, [], "", "max_turns"
    t0 = time.time()
    for t_turn in range(spec.get("max_turns") or a.max_turns):
        ts = time.time()
        try: m, ptok, ctok = reply(msgs, tools)
        except Exception as e:
            turns.append({"turn": t_turn, "error": e.__class__.__name__}); ended = "error"; break
        rec = {"turn": t_turn, "prompt_tokens": ptok, "completion_tokens": ctok, "reasoning_tokens": m.get("reasoning", 0), "wall": round(time.time() - ts, 2),
               "calls": [], "bad_args": 0, "loop": False}
        tcs = m.get("tool_calls") or []
        if not tcs:
            final = m.get("content") or ""; turns.append(rec); ended = "answer"; break
        w.tool_turns += 1
        for i, tc in enumerate(tcs):   # a reply without ids gets ids every engine accepts: 9 characters a-z, A-Z, 0-9 (Mistral, card 38)
            if not tc.get("id"):
                tc["id"] = "c%08d" % (t_turn * 10 + i)
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": tcs})
        for tc in tcs:
            fn = tc["function"]["name"]
            try: args = json.loads(tc["function"]["arguments"] or "{}")
            except Exception: args = None
            if args is None: text, ev, tool = "Invalid arguments: not JSON", "bad", fn
            elif profile.mode == "deferred" and fn == "search_tools": text, ev, tool = profile.search(args.get("query", "")), "search", None
            elif profile.mode == "deferred" and fn == "get_tool_schema":
                tool = args.get("tool_name"); text, ev = (json.dumps(profile.cat[tool][1]) if tool in profile.cat else "Unknown tool: %s" % tool), "schema"
            elif profile.mode == "deferred" and fn == "call_tool":
                tool = args.get("tool_name"); ar = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
                text, ev = w.call(tool, ar)
            elif profile.mode == "eager": tool = fn; text, ev = w.call(fn, args)
            else: text, ev, tool = "Unknown function: %s" % fn, "unknown", fn
            if ev == "bad": rec["bad_args"] += 1
            if ev in ("404", "transient"): w.events.append(ev)
            sig = fn + json.dumps(args, sort_keys=True); sigs[sig] = sigs.get(sig, 0) + 1; recent.append(sig)
            rec["calls"].append({"name": fn, "tool": tool, "event": ev})
            msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": text[:64000]})
        if any(sigs[s] >= 4 for s in set(recent)) or (len(recent) >= 3 and len(set(recent[-3:])) == 1): rec["loop"] = True
        turns.append(rec)
        if sum(1 for x in turns if x.get("loop")) >= 3: ended = "loop"; break
    ok, detail = spec["score"](w, final) if ended == "answer" else (False, {"ended": ended})
    return {"task": task, "tier": spec["tier"], "rep": k, "max_turns": spec.get("max_turns") or a.max_turns, "success": bool(ok), "ended": ended, "turns": len(turns), "tool_turns": w.tool_turns,
            "tool_calls": sum(len(x.get("calls", [])) for x in turns), "loop_turns": sum(1 for x in turns if x.get("loop")), "bad_args": sum(x.get("bad_args", 0) for x in turns),
            "writes": [{"tool": x["tool"], "applied": x["applied"]} for x in w.writes], "detail": detail, "final": final[:600],
            "completion_tokens": sum(x.get("completion_tokens", 0) for x in turns), "reasoning_tokens": sum(x.get("reasoning_tokens", 0) for x in turns),
            "max_prompt_tokens": max((x.get("prompt_tokens", 0) for x in turns), default=0), "wall": round(time.time() - t0, 1), "turn_log": turns}


def summary(sessions):
    out = {}
    for t in dict.fromkeys(s["task"] for s in sessions):
        ss = [s for s in sessions if s["task"] == t]; n = len(ss)
        out[t] = {"tier": ss[0]["tier"], "n": n, "passed": sum(s["success"] for s in ss), "pass_rate": sum(s["success"] for s in ss) / n,
                  "loop_sessions": sum(1 for s in ss if s["loop_turns"]), "stray_write_sessions": sum(1 for s in ss if (s["detail"] or {}).get("stray_writes")),
                  "mean_tool_turns": sum(s["tool_turns"] for s in ss) / n, "mean_wall": sum(s["wall"] for s in ss) / n}
    return out


def result(sessions, profile, sent=0, served=0, contaminated=False):
    n = len(sessions)
    return dict(label=a.label, model=a.real_model or a.model or "fixture", request_alias=a.model, suite="tasks", version=VERSION, ts=time.time(),
                profile=profile.record(), tasks=a.tasks, reps=a.reps, max_turns=a.max_turns, temperature=0.6, top_p=0.95, top_k=20,
                fixture_only=bool(a.fixture_only), contaminated=contaminated, requests_sent=sent, requests_served_by_engine=served,
                pass_rate=(sum(s["success"] for s in sessions) / n) if n else None, summary=summary(sessions), sessions=sessions)


def contaminated(sent, served):
    return served > sent * 1.1 + 3


def resumed(path, profile, jobs):
    """The finished sessions of a cut run by (task, rep), and its request counts. Refuses a run that is not the same test."""
    with open(path) as f: d = json.load(f)
    now = result([], profile)
    for k in ("suite", "version", "model", "max_turns", "temperature", "top_p", "top_k"):
        if d.get(k) != now[k]: sys.exit("cannot resume %s: %s is %r there and %r now" % (path, k, d.get(k), now[k]))
    if (d.get("profile") or {}).get("hash") != now["profile"]["hash"]: sys.exit("cannot resume %s: another tool profile" % path)
    if d.get("contaminated"): sys.exit("cannot resume %s: other traffic reached the engine during that run" % path)
    return {(s["task"], s["rep"]): s for s in d["sessions"] if (s["task"], s["rep"]) in jobs}, d["requests_sent"], d["requests_served_by_engine"]


class Tally:
    """Counts the requests of a run and saves the finished sessions after each one, so a cut run keeps them."""
    def __init__(self, profile, jobs, done, sent, served, count):
        self.profile, self.jobs, self.done, self.sent, self.served, self.count = profile, jobs, dict(done), sent, served, count
        self.lock, self.start = threading.Lock(), count() if count else 0

    def reply(self, msgs, tools):
        with self.lock: self.sent += 1
        return engine_reply(msgs, tools)

    def total(self):
        return self.served + self.count() - self.start if self.count else self.sent

    def finished(self, job, s):
        with self.lock:
            self.done[job] = s
            keep = [self.done[j] for j in self.jobs if j in self.done and self.done[j]["ended"] != "error"]
            try: served = self.total()
            except Exception: return   # the engine is gone: the last save stands
            with open(a.out + ".partial.tmp", "w") as f:
                json.dump(dict(result(keep, self.profile, self.sent, served, contaminated(self.sent, served)), partial=True), f)
            os.replace(a.out + ".partial.tmp", a.out + ".partial")


def main(argv=None):
    parse(argv)
    profile = tp.Profile(a.profile)
    jobs = [(t, k) for t in a.tasks for k in range(a.reps)]
    if a.fixture_only:
        sessions = [session(t, k, profile, Player(t, a.player, profile).reply) for t, k in jobs]
        out = result(sessions, profile)
    else:
        if busy() != 0: sys.exit("engine busy before the run; refusing to run the agent tasks")
        done, sent, served = resumed(a.resume, profile, jobs) if a.resume else ({}, 0, 0)
        tally = Tally(profile, jobs, done, sent, served, None if a.engine_kind in ("ollama", "api") else lambda: metric_sum("vllm:request_success_total"))
        def one(j): tally.finished(j, session(j[0], j[1], profile, tally.reply))
        with cf.ThreadPoolExecutor(max(1, a.parallel)) as ex: list(ex.map(one, [j for j in jobs if j not in done]))
        sessions, served = [tally.done[j] for j in jobs], tally.total()
        out = result(sessions, profile, tally.sent, served, contaminated(tally.sent, served))
        if done: out["resumed_sessions"] = len(done)
        if a.engine_kind == "ollama": br.ollama_remember(a.base, a.model)   # the next run of a chain may find this model loaded (card 14)
    for s in sessions:
        print("%-9s rep %d  %s  ended %-9s tool turns %2d  loops %d  bad args %d  writes %d  wall %5.0fs" % (
              s["task"], s["rep"], "pass" if s["success"] else "FAIL", s["ended"], s["tool_turns"], s["loop_turns"], s["bad_args"], len(s["writes"]), s["wall"]), flush=True)
    for t, v in out["summary"].items():
        print("task %-9s (%s) %d/%d" % (t, v["tier"], v["passed"], v["n"]), flush=True)
    with open(a.out, "w") as f: json.dump(out, f, indent=1)
    if os.path.exists(a.out + ".partial"): os.remove(a.out + ".partial")
    p = out["profile"]
    print("DONE profile %s (%s, %d tools, %s)  pass %.0f%%  %s" % (p["name"], p["mode"], p["tools"], p["hash"], 100 * (out["pass_rate"] or 0),
          "CONTAMINATED" if out["contaminated"] else "clean"), flush=True)
    return out


if __name__ == "__main__":
    main()

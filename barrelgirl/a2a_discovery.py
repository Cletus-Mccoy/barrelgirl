#!/usr/bin/env python3
"""Tool-discovery bench through the LiteLLM A2A gateway (card #929): seven read-only tasks that
each need an MCP tool, sent to one agent (openclaw, agent_zero, hermes).

usage: a2a_discovery.py <agent> <label> [--timeout 330] [--settle 300] [--only a,b]

Why it is built this way (2026-11-09, OpenClaw): the gateway answers a send with HTTP 500 after
300 s while the agent keeps working, and an agent runs one task at a time, so one slow task made every
later task queue behind it and fail too. The gateway rejects non-blocking sends (HTTP 500 at once), so
the send is blocking; when it does not complete, the bench waits --settle seconds for the abandoned
run to finish before the next task. Scoring: completed, non-empty, no give-up phrase, and for the Ticky task the
expected column. The other tasks only check that a tool was used, read the printed text.
"""
import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import a2a_episodes as a  # noqa: E402

GATEWAY = os.environ.get("BENCH_GATEWAY_URL") or sys.exit("BENCH_GATEWAY_URL is not set: point it at the LiteLLM gateway, e.g. http://<gateway host>:4040")
KEY_FILE = os.environ.get("BENCH_GATEWAY_KEY_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "env", "gateway.key"))
GIVE_UP = re.compile(r"(cannot|can't|unable to|no (such )?tool|not available|don't have (a |any )?tool|do not have (a |any )?tool|no access|couldn.t finish|isn't reachable|can't reach)", re.I)
TERMINAL = {"completed", "failed", "canceled", "rejected"}


# A card that sits in Done for good, so the answer is fixed and can be checked. (The earlier fixture,
# a ZZ-A0-TEST card, was deleted from the board; the agent then guessed "Done" and the lenient
# scorer passed it.) Override with BENCH_TICKY_CARD="<title>|<expected column regex>" (by title: Ticky tools take the internal Id, which differs from the card number).
TICKY_CARD = os.environ.get("BENCH_TICKY_CARD", "Troubleshoot syncthing discovery|done").split("|")


def tasks():
    return [
        ("ticky_read", "In which column is the Ticky card titled \"%s\"? Answer with just the column name." % TICKY_CARD[0], TICKY_CARD[1]),
        ("homelab_health", "Using your tools, what is the current health status of the ticky service? Answer in one sentence.", None),
        ("honcho_search", "Search your honcho memories for the word Qwen3 and tell me how many results you found.", None),
        ("obsidian_list", "List the notes in my Obsidian vault and name three of them.", None),
        ("graphify_stats", "How many nodes and edges does the code knowledge graph have? Use your graph tools.", None),
        ("n8n_count", "How many n8n workflows exist right now? Use your tools.", None),
        ("freqtrade_bots", "Which freqtrade bots exist and are they running? Use your tools.", None),
    ]


def ask(url, key, prompt, timeout):
    """Returns (state, text, seconds). Blocking send; the gateway gives up on its own after 300 s."""
    t0 = time.time()
    try:
        task = a.rpc(url, key, "message/send", a.message_params(prompt), timeout=timeout).get("result") or {}
        tid = task.get("id")
        state = (task.get("status") or {}).get("state")
        while tid and state not in TERMINAL and time.time() - t0 < timeout:
            time.sleep(3)
            task = a.rpc(url, key, "tasks/get", {"id": tid}, timeout=60).get("result") or {}
            state = (task.get("status") or {}).get("state")
        return state or "unknown", a.final_text(task), time.time() - t0
    except Exception as exc:  # network error, or the gateway's HTTP 500 after 300 s
        return "error", str(exc), time.time() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("agent")
    ap.add_argument("label")
    ap.add_argument("--timeout", type=int, default=330, help="seconds per send")
    ap.add_argument("--settle", type=int, default=300, help="seconds to let an abandoned run finish after a task that did not complete")
    ap.add_argument("--only", default="", help="comma separated task names")
    ap.add_argument("--out", default="", help="results directory of the run: also writes discovery-<agent>.json there (the history page reads it)")
    args = ap.parse_args()
    key = open(KEY_FILE).read().strip()
    url = "%s/a2a/%s" % (GATEWAY, args.agent)
    only = {n for n in args.only.split(",") if n}
    rows, results = [], []
    for name, prompt, expect in tasks():
        if only and name not in only:
            continue
        state, text, secs = ask(url, key, prompt, args.timeout)
        ok = state == "completed" and bool(text.strip()) and not GIVE_UP.search(text[:400])
        if ok and expect:
            ok = bool(re.search(expect, text, re.I))
        rows.append((ok, secs))
        results.append({"task": name, "ok": ok, "state": state, "seconds": round(secs, 1)})
        print("%-15s %s %-9s %4.0fs | %s" % (name, "PASS" if ok else "FAIL", state, secs, re.sub(r"\s+", " ", text[:110])), flush=True)
        if state != "completed":
            time.sleep(args.settle)
    if rows and args.out:
        with open(os.path.join(args.out, "discovery-%s.json" % args.agent), "w") as f:
            json.dump({"agent": args.agent, "label": args.label, "tasks": results}, f, indent=1)
    if rows:
        print("SUMMARY %s %s: %d/%d pass, mean %.0fs" % (args.agent, args.label, sum(1 for r in rows if r[0]), len(rows), sum(r[1] for r in rows) / len(rows)))
    return 0 if rows and all(r[0] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())

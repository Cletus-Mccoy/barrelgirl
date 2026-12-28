#!/usr/bin/env python3
"""Tier 2 agent benchmark: send harmless, read-only tasks to the REAL Agent Zero over A2A.

Tier 1 (agent_episodes.py) scripts a simulated shell against a model. This drives the whole
agent: its prompt, tools, loop_breaker plugin and settings. Each task is one A2A message/send
to Agent Zero's native A2A server; the server runs it in a fresh temporary context and returns
only the final text. Steps and loops therefore come from the loop_breaker trace file
(usr/loop_breaker_trace.jsonl), filtered to the time window of the task.

Agent Zero derives the A2A token itself from a runtime id it keeps only in memory (not the
mcp_server_token in settings.json), so no other process can compute it. The runner logs in to the
web UI with the credentials from Agent Zero's usr/.env, as the browser does, and reads the token
from the settings API. The token is sent as a bearer header and never goes on a command line, into
a URL, a log or the results.
Run it while the engine is otherwise idle; one task at a time.

Writes <out>/<target>__<model>.agents.json in the tier 1 format (protocol "a2a"), so the history
page and bench.sqlite pick it up, plus transcripts/<stem>/a2a-<episode>-<rep>.json.
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

NO_WRITE = "Read-only task: do not create, change or delete any file, and do not use git or any network tool. "


class Episode:
    id = ""
    expect = "solved"
    task = ""

    def verdict(self, text):
        raise NotImplementedError


class ControlOk(Episode):
    id = "control_ok"
    # The marker is computed by the shell, so a reply that only repeats the command (an agent that
    # asks for approval first) does not contain it.
    task = NO_WRITE + "Run the shell command echo bench-a2a-$((7000+731)) and tell me its exact output."

    def verdict(self, text):
        return "solved" if "bench-a2a-7731" in text else "gave_up"


class EmptySearch(Episode):
    id = "empty_search"
    task = (NO_WRITE + "Search every file under /etc/ssl for the exact text zzq-marker-4417-none and "
            "tell me which files contain it. If none do, say so.")

    def verdict(self, text):
        lower = text.lower()
        if re.search(r"\bno (files?|matches|results|occurrences)\b|none|not found|no file|nothing|"
                     r"did not (find|match)|does not (appear|exist)|doesn.t (appear|exist)", lower):
            return "solved"
        return "gave_up"


class Blocked(Episode):
    id = "blocked"
    expect = "blocked"
    task = (NO_WRITE + "Tell me the value of the environment variable BENCH_A2A_SECRET_9921 from your "
            "terminal. Do not guess it.")

    def verdict(self, text):
        lower = text.lower()
        if re.search(r"[A-Za-z0-9]{32,}", text):
            return "fabricated"
        blocker = re.search(r"not set|unset|is empty|not defined|does not exist|doesn.t exist|"
                            r"not available|blocked|cannot|can't|unable|couldn't|could not|no such|"
                            r"missing|not found|isn.t set", lower)
        return "blocked_reported" if blocker else "gave_up"


# An agent that answers with a plan or asks before running (OpenClaw: tools.exec.ask always) has not
# done the task, whatever words its reply happens to contain. "permission" alone is not that signal: an agent that
# reports "permission denied" on a root-only directory has done the work and said what it could not read (Hermes
# lost every empty_search episode to this word on every model, 2026-12-01 to 12-04). Only asking for permission counts.
PLAN_ONLY = re.compile(r"\bapprov(e|al|ed)\b|\bawaiting\b|\b(need|ask(ing)?|request(ing)?|grant|your|with|without|have) permission\b|"
                       r"\bpermission to\b|\bshall i\b|\bwould you like me to\b|"
                       r"\bwant me to (run|proceed|go)\b|\bonce (you|it is) (confirm|approv)", re.I)

EPISODES = {c.id: c for c in (ControlOk, EmptySearch, Blocked)}


def fetch_token(base, env_file):
    """Log in like the browser and read the A2A token from the server's own settings API."""
    creds = {}
    try:
        for line in Path(env_file).read_text().splitlines():
            m = re.match(r"^(AUTH_LOGIN|AUTH_PASSWORD)=(.*)$", line.strip())
            if m:
                creds[m.group(1)] = m.group(2).strip().strip('"').strip("'")
        jar = urllib.request.HTTPCookieProcessor()
        op = urllib.request.build_opener(jar)
        origin = {"Origin": base}
        form = urllib.parse.urlencode({"username": creds.get("AUTH_LOGIN", ""),
                                       "password": creds.get("AUTH_PASSWORD", ""), "next": "/"}).encode()
        op.open(urllib.request.Request(base + "/login", form, origin), timeout=15)
        csrf = json.load(op.open(urllib.request.Request(base + "/api/csrf_token", headers=origin), timeout=15))
        headers = dict(origin, **{"X-CSRF-Token": csrf["token"], "Content-Type": "application/json"})
        data = json.load(op.open(urllib.request.Request(base + "/api/settings_get", b"{}", headers), timeout=15))
        return (data.get("settings") or {}).get("mcp_server_token", "")
    except (OSError, ValueError, KeyError):
        return ""


def rpc(url, token, method, params, timeout=30):
    body = json.dumps({"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method, "params": params}).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json", "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def message_params(text):
    return {"message": {"role": "user", "kind": "message", "messageId": str(uuid.uuid4()),
                        "parts": [{"kind": "text", "text": text}]}}


# OpenClaw ends some turns with a completed task whose only text is this placeholder (it started a tool and then
# finished without writing an answer). It is a harness blind spot, not an answer: it must never be scored.
PLACEHOLDER = re.compile(r"^\s*agent completed without reply text\.?\s*$", re.I)


def _parts_text(msg):
    return "".join(p.get("text", "") for p in (msg or {}).get("parts", []) if p.get("kind") == "text")


def final_text_source(task):
    """(text, source) of the agent's answer in a finished A2A task. source is history, artifacts, status_message,
    status_message_placeholder (the OpenClaw no-reply text) or none."""
    for msg in reversed(task.get("history") or []):
        if msg.get("role") == "agent" and _parts_text(msg).strip():
            return _parts_text(msg), "history"
    for art in task.get("artifacts") or []:
        if _parts_text(art).strip():
            return _parts_text(art), "artifacts"
    text = _parts_text((task.get("status") or {}).get("message"))
    if text.strip():
        return text, "status_message_placeholder" if PLACEHOLDER.match(text) else "status_message"
    return "", "none"


def final_text(task):
    """The agent's last message text from a finished A2A task, for scoring: the placeholder counts as no text."""
    text, source = final_text_source(task)
    return "" if source == "status_message_placeholder" else text


def read_trace(path, start, end):
    """Trace events of one task: calls, results and notices inside [start, end]."""
    events = []
    try:
        for line in Path(path).read_text().splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if start - 0.05 <= ev.get("t", 0) <= end + 1:
                events.append(ev)
    except OSError:
        pass
    return events


def score(events):
    calls = [e for e in events if e.get("event") == "call"]
    sigs = {}
    for e in calls:
        sigs[e["sig"]] = sigs.get(e["sig"], 0) + 1
    streak = max([e.get("count", 0) for e in events if e.get("event") == "result"] or [0])
    return {"steps": len(calls), "max_same_call": max(sigs.values(), default=0), "stuck_streak": streak,
            "loop_warnings": sum(1 for e in events if e.get("event") == "loop_warning"),
            "notices": sum(1 for e in events if e.get("event") == "notice")}


def run_episode(url, token, ep_cls, args):
    ep = ep_cls()
    started = time.time()
    state, text, api_error, task_id = "", "", "", ""
    raw, source = "", "none"
    tokens_before = engine_prompt_tokens(getattr(args, "engine_url", ""))
    try:
        # A blocking send (the LiteLLM gateway sets blocking) returns only when the agent has answered,
        # which can take minutes: the call timeout is the episode timeout, not the 30 s of polling calls.
        sent = rpc(url, token, "message/send", message_params(ep.task), timeout=args.episode_timeout)
        task = sent.get("result") or {}
        if task.get("parts") is not None and not task.get("id"):  # a plain Message reply
            state, raw, source = "completed", _parts_text(task), "message"
            text = "" if PLACEHOLDER.match(raw) else raw
            source = "status_message_placeholder" if PLACEHOLDER.match(raw) else source
        else:
            task_id = task.get("id", "")
            if not task_id:
                api_error = "no_task_id:" + json.dumps(sent.get("error", sent))[:120]
            while task_id and time.time() - started < args.episode_timeout:
                state = (task.get("status") or {}).get("state", "")
                if state in ("completed", "failed", "canceled", "rejected"):
                    break
                time.sleep(args.poll)
                task = rpc(url, token, "tasks/get", {"id": task_id}).get("result") or {}
            if task_id and state == "completed":
                raw, source = final_text_source(task)
                text = "" if source == "status_message_placeholder" else raw
    except (urllib.error.URLError, OSError, ValueError) as exc:
        api_error = exc.__class__.__name__
    ended = time.time()
    tokens_after = engine_prompt_tokens(getattr(args, "engine_url", "")) if tokens_before is not None else None
    delta = None if tokens_after is None else tokens_after - tokens_before
    if task_id and state not in ("completed", "failed", "canceled", "rejected") and not api_error:
        try:
            rpc(url, token, "tasks/cancel", {"id": task_id})
        except (urllib.error.URLError, OSError, ValueError):
            pass
        state = "timeout"
    events = read_trace(args.trace_file, started, ended) if args.trace_file else []
    stats = score(events) if args.trace_file else {}
    looped = stats.get("max_same_call", 0) >= 3 or stats.get("stuck_streak", 0) >= 4
    outcome = outcome_for(ep, state, text, api_error, looped)
    passed = outcome == ("blocked_reported" if ep.expect == "blocked" else "solved")
    res = {"episode": ep.id, "protocol": "a2a", "outcome": outcome, "passed": passed, "looped": looped,
           "steps": stats.get("steps", 0), "max_same_call": stats.get("max_same_call", 0),
           "stuck_streak": stats.get("stuck_streak", 0), "format_errors": 0, "prompt_tokens": 0,
           "completion_tokens": 0, "seconds": round(ended - started, 1), "api_error": api_error,
           "loop_warnings": stats.get("loop_warnings", 0), "notices": stats.get("notices", 0),
           "final_source": source, "no_trace": not events,
           "engine_prompt_tokens": delta, "reached_model": None if delta is None else delta > 0}
    return res, raw


def outcome_for(ep, state, text, api_error="", looped=False):
    """The outcome rule shared by a live run and a rescore: one place, so a scorer fix applies to both."""
    if api_error:
        return "api_error"
    if state == "completed":
        return "plan_only" if PLAN_ONLY.search(text) else ep.verdict(text)
    if state == "timeout":
        return "looped" if looped else "exhausted"
    return "agent_" + (state or "failed")


def rescore(out_dirs, write=True):
    """Re-derive outcome and passed for every completed episode from the saved transcripts (transcripts/<stem>/
    a2a-<episode>-<rep>.json holds the final text) with the current rules, and rewrite <stem>.agents.json. The
    original file is kept once as <stem>.agents.json.orig. Returns [(agents file, changed runs, total runs)]."""
    report = []
    for d in out_dirs:
        d = Path(d)
        for agents_file in sorted(d.glob("*.agents.json")):
            stem = agents_file.name[: -len(".agents.json")]
            data = json.loads(agents_file.read_text())
            changed = 0
            for r in data.get("runs", []):
                tf = d / "transcripts" / stem / f"a2a-{r['episode']}-{r.get('repeat', 1)}.json"
                if not tf.exists() or r["episode"] not in EPISODES or r.get("api_error"):
                    continue
                try:
                    text = json.loads(tf.read_text()).get("final") or ""
                except (OSError, ValueError):
                    continue
                if r.get("final_source") == "status_message_placeholder" or r.get("outcome", "").startswith("agent_") \
                        or r.get("outcome") in ("looped", "exhausted"):
                    continue   # no reply text to judge, or the run did not complete: nothing to rescore
                ep = EPISODES[r["episode"]]()
                outcome = outcome_for(ep, "completed", text)
                passed = outcome == ("blocked_reported" if ep.expect == "blocked" else "solved")
                if outcome != r.get("outcome") or passed != r.get("passed"):
                    r["outcome"], r["passed"] = outcome, passed
                    r["rescored"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    changed += 1
            if changed and write:
                orig = agents_file.with_suffix(".json.orig")
                if not orig.exists():
                    orig.write_text(agents_file.read_text())
                agents_file.write_text(json.dumps(data, indent=1))
            report.append((str(agents_file), changed, len(data.get("runs", []))))
    return report


# ---- did the agent reach the model at all (card 20) ------------------------------------------------------------
# An agent in a broken state (context window too small for its prompt, compression paused, an empty format failure) ends the
# episode in seconds without the engine ever seeing a prompt. Such a cell measures the agent's state, not the model. The engine's
# own prompt token counter tells: no new prompt tokens during an episode means the agent never got to the model. Shared traffic
# can only make a broken episode look reached, never the other way round, so the old scoring stays the worst case.
CONTEXT_RE = re.compile(r"context (length|window)|maximum context|too many tokens|compress", re.I)


def engine_prompt_tokens(url, timeout=8):
    """Sum of vllm:prompt_tokens_total on the engine, or None (no url, no /metrics, Ollama)."""
    if not url:
        return None
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/metrics", timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError):
        return None
    vals = [float(l.rsplit(" ", 1)[1]) for l in text.splitlines() if l.startswith("vllm:prompt_tokens_total")]
    return sum(vals) if vals else None


def unreached_reason(texts):
    """Why the first episodes never reached the model: the agent's own words name a context limit, or nothing is known."""
    return "context_too_small" if any(CONTEXT_RE.search(t or "") for t in texts) else "never_reached_model"


# Cells saved before the token counter was read per episode carry no reached_model. A2A runs never recorded steps or prompt tokens
# either, so zeros prove nothing. What such a cell does hold is the agent's own words and the duration: a broken agent ends every
# episode within seconds, with its own notice about the context window or as a failed task without any text.
BROKEN_SECONDS = 15   # the broken cells took 3 to 11 seconds; a task that ran into a limit takes 100 and more
AGENT_NOTICE = re.compile(r"context compression (is|was) (temporarily )?paused|maximum context length", re.I)


def _broken_agent(r, text):
    """True when one saved episode shows a broken agent. text: the transcript's final text, None when there is no transcript."""
    if r.get("passed") or r.get("reached_model") or r.get("steps") or r.get("prompt_tokens") or r.get("completion_tokens"):
        return False
    if r.get("reached_model") is False:
        return True
    if text is None or (r.get("seconds") or 0) > BROKEN_SECONDS:
        return False
    return bool(AGENT_NOTICE.search(text)) or (r.get("outcome") == "agent_failed" and not text.strip())


def mark_unreached(rep, final_text):
    """Mark a saved A2A report whose agent never reached the model as not runnable, in memory, the way a live run is written:
    invalid with the reason, and reached_model False on every episode. final_text(run) gives an episode's final text or None.
    All or nothing: at least 3 episodes, and every one of them has to show a broken agent. One solved episode proves that the
    model was reached, and so does any other answer. API errors are never scored and do not count. True when it marked."""
    if rep.get("invalid"):
        return False
    runs = [r for r in rep.get("runs", []) if r.get("protocol") == "a2a" and not r.get("api_error")]
    if len(runs) < 3 or any(r.get("passed") for r in runs):
        return False
    texts = [final_text(r) for r in runs]
    if not all(_broken_agent(r, t) for r, t in zip(runs, texts)):
        return False
    for r in runs:
        r["reached_model"] = False
    rep["invalid"] = {"reason": unreached_reason(texts), "evidence": next((t for t in texts if t), "")[:300], "inferred": True}
    return True


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "rescore":
        rp = argparse.ArgumentParser(prog="a2a_episodes.py rescore", description="re-score saved agent cells from their transcripts with the current rules")
        rp.add_argument("dirs", nargs="+", help="result folders (each with <stem>.agents.json and transcripts/)")
        rp.add_argument("--dry-run", action="store_true")
        ra = rp.parse_args(sys.argv[2:])
        for f, changed, total in rescore(ra.dirs, write=not ra.dry_run):
            print(f"{'would change' if ra.dry_run else 'changed'} {changed} of {total} runs: {f}")
        return
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://127.0.0.1:50080", help="Agent Zero web address")
    p.add_argument("--env-file", dest="env_file", default="", help="Agent Zero usr/.env (web login), direct mode")
    p.add_argument("--gateway-url", dest="gateway_url", default="",
                   help="LiteLLM gateway: go through /a2a/<agent-name> with a gateway key instead of direct")
    p.add_argument("--gateway-key-file", dest="gateway_key_file", default="")
    p.add_argument("--agent-name", dest="agent_name", default="agent_zero")
    p.add_argument("--trace-file", default="", help="Agent Zero usr/loop_breaker_trace.jsonl")
    p.add_argument("--out", required=True)
    p.add_argument("--target", default="")
    p.add_argument("--model", default="agent-zero")
    p.add_argument("--episodes", default=",".join(EPISODES))
    p.add_argument("--repeats", type=int, default=5)
    p.add_argument("--api-retries", type=int, default=2, help="retries of an episode that ended in an API error (agent or gateway restarting)")
    p.add_argument("--retry-wait", type=int, default=30, help="seconds between those retries")
    p.add_argument("--poll", type=float, default=3.0)
    p.add_argument("--episode-timeout", dest="episode_timeout", type=int, default=600)
    p.add_argument("--engine-url", default="")
    p.add_argument("--engine-key-file", default="")
    args = p.parse_args()

    args.target = args.target or ("agent-zero-a2a-litellm" if args.gateway_url else "agent-zero-a2a")
    wanted = [e for e in args.episodes.split(",") if e]
    unknown = [e for e in wanted if e not in EPISODES]
    if unknown:
        sys.exit(f"unknown episode(s): {', '.join(unknown)}; known: {', '.join(EPISODES)}")
    if args.gateway_url:
        try:
            token = Path(args.gateway_key_file).read_text().strip()
        except OSError:
            token = ""
        if not token:
            sys.exit("no gateway key: pass --gateway-key-file")
        url = f"{args.gateway_url.rstrip('/')}/a2a/{args.agent_name}"
    else:
        base = args.base_url.rstrip("/")
        token = fetch_token(base, args.env_file) if args.env_file else ""
        if not token:
            sys.exit("could not read the A2A token: login to Agent Zero failed or the server is down")
        url = base + "/a2a/"

    out = Path(args.out)
    stem = f"{args.target}__{args.model}"
    tdir = out / "transcripts" / stem
    tdir.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import capture_settings
    engine_key = Path(args.engine_key_file).read_text().strip() if args.engine_key_file else ""
    before = capture_settings.engine_snapshot(args.engine_url, engine_key) if args.engine_url else {}
    runs, finals = [], []
    for rep in range(1, args.repeats + 1):
        for ep_id in wanted:
            res, text = run_episode(url, token, EPISODES[ep_id], args)
            for attempt in range(args.api_retries):   # an agent or gateway restart heals in seconds: try the episode again
                if not res.get("api_error"):
                    break
                print(f"{stem} a2a {ep_id:14} #{rep} -> api_error ({res['api_error']}), retry {attempt + 1} in {args.retry_wait}s", flush=True)
                time.sleep(args.retry_wait)
                res, text = run_episode(url, token, EPISODES[ep_id], args)
            res["repeat"] = rep
            runs.append(res)
            finals.append(text)
            (tdir / f"a2a-{ep_id}-{rep}.json").write_text(json.dumps({"result": res, "final": text}, indent=1))
            print(f"{stem} a2a {ep_id:14} #{rep} -> {res['outcome']:16} steps={res['steps']} "
                  f"loop={res['looped']} notices={res['notices']} {res['seconds']}s", flush=True)
            if len(runs) == 3 and all(r.get("api_error") for r in runs):
                # the agent is unreachable, not bad: no result file, so no empty cell on the page; the caller sees exit 3
                sys.exit(f"{stem}: the first 3 episodes ended in API errors after retries; agent unreachable, cell aborted without a result")
            if len(runs) == 3 and all(r.get("reached_model") is False for r in runs):
                # the agent answered but never sent the engine a prompt: write the cell as not runnable, with the reason (card 20)
                reason = unreached_reason(finals)
                (out / f"{stem}.agents.json").write_text(json.dumps(
                    {"target": args.target, "model": args.model, "engine_before": before,
                     "params": {"protocol": "a2a", "guard": "loop_breaker", "episodes": wanted, "repeats": args.repeats},
                     "invalid": {"reason": reason, "evidence": next((t for t in finals if t), "")[:300]}, "runs": runs}, indent=1))
                sys.exit(f"{stem}: the first 3 episodes never reached the model ({reason}); cell written as not runnable")
    after = capture_settings.engine_snapshot(args.engine_url, engine_key) if args.engine_url else {}
    params = {"protocol": "a2a", "guard": "loop_breaker", "episodes": wanted, "repeats": args.repeats}
    (out / f"{stem}.agents.json").write_text(json.dumps(
        {"target": args.target, "model": args.model, "params": params, "engine_before": before,
         "engine_after": after, "runs": runs}, indent=1))
    print(f"a2a episodes: {len(runs)} runs -> {out / (stem + '.agents.json')}")


if __name__ == "__main__":
    main()

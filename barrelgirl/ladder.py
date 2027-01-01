#!/usr/bin/env python3
"""Context ladder v1 (card 1114): how well does a model pick the right tool and give valid arguments as the conversation grows?

usage: ladder.py LABEL OUT.json --model SERVED_NAME [--base http://127.0.0.1:8000] [--rungs 8000,20000,...] [--reps 5] [--max-ctx N]

Run DIRECTLY against the engine (no agent framework), with the request shape agents use: tools + tool_choice auto, the served alias,
the gateway's standard sampling (temperature 0.6, top_p 0.95, top_k 20). The deferred-tools pattern of the LiteLLM gateway is simulated:
the model sees three tools (search_tools, get_tool_schema, call_tool); the real tool catalogue (20 tools) is behind them.
History = earlier agent turns (user asks, assistant calls read_file, tool result is stdlib source) padded to the rung, never real data.
Per rep a rollout of up to 6 model turns; success = a valid call_tool of the intended tool.
Reads the API key from --key-file, else BENCH_VLLM_KEY_FILE, else the engine's secrets file (bench_recipe.py); never prints it."""
import argparse, concurrent.futures as cf, glob, hashlib, json, os, random, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402
try:   # the machine the result was measured on (card 49); an older host install without hardware.py still runs
    import hardware as hw  # noqa: E402
except ImportError:
    hw = None

a = None   # parsed arguments (set by parse), kept global so the helpers stay small
H = {}


def parse(argv=None):
    global a, H
    ap = argparse.ArgumentParser()
    ap.add_argument("label"); ap.add_argument("out"); ap.add_argument("--model", required=True, help="served name used in the requests (the gateway alias)")
    ap.add_argument("--real-model", default="", help="real (primary served) model name for the result file; --model is the request alias")
    ap.add_argument("--base", default="", help="engine base URL (default by --engine-kind: BENCH_VLLM_URL, BENCH_OLLAMA_URL or BENCH_GATEWAY_URL)")
    ap.add_argument("--rungs", default="8000,20000,40000,60000,80000,100000,130000")
    ap.add_argument("--reps", type=int, default=5); ap.add_argument("--max-ctx", type=int, default=0, help="the served context; 0: ask the engine (vLLM /v1/models max_model_len, Ollama num_ctx), else 262144")
    ap.add_argument("--max-workers", type=int, default=0, help="cap on parallel reps (0: 5, 3 or 2 by rung); set it to the engine's slots "
                    "(OLLAMA_NUM_PARALLEL) so queueing does not count as time to first token")
    ap.add_argument("--max-turns", type=int, default=6); ap.add_argument("--turn-max-tokens", type=int, default=8192)
    ap.add_argument("--key-file", default="", help="engine api key file (default: BENCH_VLLM_KEY_FILE or the engine's secrets file)")
    ap.add_argument("--engine-kind", default=br.engine_kind(), choices=["vllm", "ollama", "api"], help="api: a hosted model through the gateway (card 16): no /metrics, "
                    "served equals sent, the gateway response cache is bypassed; ollama (card 14): no /metrics, no /tokenize and no key, served equals sent, "
                    "prompt sizes measured with one-token completions, the standard sampling is kept")
    a = ap.parse_args(argv)
    a.base = (a.base or br.engine_url(a.engine_kind)).rstrip("/")
    H = {"Content-Type": "application/json"} if a.engine_kind == "ollama" else {"Authorization": "Bearer " + br.read_key(a.key_file), "Content-Type": "application/json"}
    return a


def post(path, body, timeout=1800):
    return json.loads(urllib.request.urlopen(urllib.request.Request(a.base + path, json.dumps(body).encode(), H), timeout=timeout).read())


def metric_sum(prefix):
    if a.engine_kind in ("api", "ollama"): return 0.0   # no engine metrics behind a hosted API or Ollama
    n = 0.0
    for l in urllib.request.urlopen(urllib.request.Request(a.base + "/metrics", headers=H)).read().decode().splitlines():
        if l.startswith(prefix): n += float(l.rsplit(" ", 1)[1])
    return n


def busy():
    return metric_sum("vllm:num_requests_running") + metric_sum("vllm:num_requests_waiting")


# ---------------------------------------------------------------- the catalogue behind the deferred-tools gateway
def S(props, req): return {"type": "object", "properties": props, "required": req}
STR = {"type": "string"}
CAT = {
 "forgejo_mcp.branch_create": ("Create a branch in a repository", S({"owner": STR, "repo": STR, "branch_name": STR, "from_branch": STR}, ["owner", "repo", "branch_name"])),
 "forgejo_mcp.branch_read": ("Read one branch of a repository", S({"owner": STR, "repo": STR, "branch_name": STR}, ["owner", "repo", "branch_name"])),
 "forgejo_mcp.issue_list": ("List issues of a repository", S({"owner": STR, "repo": STR, "state": {"type": "string", "enum": ["open", "closed", "all"]}}, ["owner", "repo"])),
 "forgejo_mcp.pr_create": ("Open a pull request", S({"owner": STR, "repo": STR, "head": STR, "base": STR, "title": STR}, ["owner", "repo", "head", "base", "title"])),
 "forgejo_mcp.pr_read": ("Read one pull request", S({"owner": STR, "repo": STR, "index": {"type": "integer"}}, ["owner", "repo", "index"])),
 "forgejo_mcp.file_read": ("Read a file from a repository", S({"owner": STR, "repo": STR, "path": STR, "ref": STR}, ["owner", "repo", "path"])),
 "forgejo_mcp.commit_list": ("List recent commits", S({"owner": STR, "repo": STR, "limit": {"type": "integer"}}, ["owner", "repo"])),
 "obsidian_get_note": ("Read one note from the vault by path", S({"path": STR}, ["path"])),
 "obsidian_list_notes": ("List notes in a vault folder", S({"folder": STR}, ["folder"])),
 "obsidian_write_note": ("Write or replace a note", S({"path": STR, "content": STR}, ["path", "content"])),
 "obsidian_search_notes": ("Full text search over the vault", S({"query": STR, "limit": {"type": "integer"}}, ["query"])),
 "trivy_mcp.scan_image": ("Scan a container image for vulnerabilities", S({"image": STR, "severity": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH", "CRITICAL"]}}, ["image"])),
 "trivy_mcp.scan_repo": ("Scan a repository path for misconfigurations", S({"path": STR}, ["path"])),
 "n8n_mcp.workflow_list": ("List n8n workflows", S({"active": {"type": "boolean"}}, [])),
 "n8n_mcp.workflow_run": ("Run an n8n workflow by id", S({"workflow_id": STR, "payload": {"type": "object"}}, ["workflow_id"])),
 "n8n_mcp.execution_read": ("Read an execution result", S({"execution_id": STR}, ["execution_id"])),
 "searxng_mcp.search": ("Web search", S({"query": STR, "max_results": {"type": "integer"}}, ["query"])),
 "ticky_mcp.card_read": ("Read a board card by number", S({"number": {"type": "integer"}}, ["number"])),
 "ticky_mcp.card_comment": ("Comment on a board card", S({"number": {"type": "integer"}, "text": STR}, ["number", "text"])),
 "freqtrade_mcp.bot_status": ("Status of a trading bot", S({"bot": STR}, ["bot"])),
}
TASKS = [
 ("Create a branch called fix/ci-timeout in the repository homelab/platform, starting from main.", "forgejo_mcp.branch_create", {"owner": "homelab", "repo": "platform", "branch_name": "fix/ci-timeout"}),
 ("Read the note at Reference/Forgejo-Runner.md from the vault.", "obsidian_get_note", {"path": "Reference/Forgejo-Runner.md"}),
 ("List only the closed issues of the repository homelab/inventory.", "forgejo_mcp.issue_list", {"owner": "homelab", "repo": "inventory", "state": "closed"}),
 ("Scan the image ghcr.io/example/app:1.2 for CRITICAL vulnerabilities only.", "trivy_mcp.scan_image", {"image": "ghcr.io/example/app:1.2", "severity": "CRITICAL"}),
]
GATE_TOOLS = [
 {"type": "function", "function": {"name": "search_tools", "description": "Search the tool catalogue by keywords. Returns tool names with one-line descriptions.", "parameters": S({"query": STR}, ["query"])}},
 {"type": "function", "function": {"name": "get_tool_schema", "description": "Get the JSON schema of one tool by its qualified name. Always call this before call_tool.", "parameters": S({"tool_name": STR}, ["tool_name"])}},
 {"type": "function", "function": {"name": "call_tool", "description": "Call a catalogue tool by qualified name with arguments that follow its schema.", "parameters": S({"tool_name": STR, "arguments": {"type": "object"}}, ["tool_name", "arguments"])}},
 {"type": "function", "function": {"name": "read_file", "description": "Read a local file and return its contents.", "parameters": S({"path": STR}, ["path"])}},
]


def valid(schema, args):
    """Minimal JSON-schema check: required, known types, enums. Returns (ok, message)."""
    if not isinstance(args, dict): return False, "arguments must be an object"
    for r in schema.get("required", []):
        if r not in args: return False, "'%s' is a required property" % r
    for k, v in args.items():
        p = schema["properties"].get(k)
        if p is None: return False, "unexpected property '%s'" % k
        t = p.get("type")
        if t == "string" and not isinstance(v, str): return False, "'%s' must be a string" % k
        if t == "integer" and (not isinstance(v, int) or isinstance(v, bool)): return False, "'%s' must be an integer" % k
        if t == "boolean" and not isinstance(v, bool): return False, "'%s' must be a boolean" % k
        if t == "object" and not isinstance(v, dict): return False, "'%s' must be an object" % k
        if "enum" in p and v not in p["enum"]: return False, "'%s' must be one of %s" % (k, p["enum"])
    return True, ""


def gate(name, args):
    """Simulate the gateway for one tool call. Returns (result text, event)."""
    if name == "search_tools":
        q = str(args.get("query", "")).lower().split()
        hits = [(n, d) for n, (d, _) in CAT.items() if any(w in (n + " " + d).lower() for w in q)] or list(((n, d) for n, (d, _) in CAT.items()))[:8]
        return "\n".join("%s: %s" % h for h in hits[:10]), "search"
    if name == "get_tool_schema":
        t = args.get("tool_name"); return (json.dumps(CAT[t][1]) if t in CAT else "Unknown tool: %s" % t), "schema"
    if name == "call_tool":
        t = args.get("tool_name"); ar = args.get("arguments")
        if t not in CAT: return "Unknown tool: %s" % t, "call_unknown"
        ok, msg = valid(CAT[t][1], ar)
        return ("ok" if ok else "Invalid arguments: " + msg), ("call_ok" if ok else "call_bad")
    return "Unknown function", "other"


# ---------------------------------------------------------------- history padding
CORP = []
CPT = [3.0]


def corpus():
    """Python standard library sources as filler for the history (never real data); loaded once."""
    if not CORP:
        files = sorted(glob.glob("/usr/lib/python3*/**/*.py", recursive=True)); random.Random(11).shuffle(files)
        for f in files:
            try: t = open(f, errors="ignore").read()
            except Exception: continue
            if 1500 < len(t) < 30000: CORP.append((f, t))
            if len(CORP) > 600: break
    return CORP


API_CPT = []   # api kind: characters per token, measured once


def ntok(messages):
    if a.engine_kind == "vllm":
        return post("/tokenize", {"model": a.model, "messages": messages, "tools": GATE_TOOLS})["count"]
    if a.engine_kind == "ollama":   # exact: a local one-token completion reports the prompt tokens (the growing history reuses the cached prefix)
        return post("/v1/chat/completions", {"model": a.model, "messages": messages, "tools": GATE_TOOLS, "max_tokens": 1})["usage"]["prompt_tokens"]
    # a hosted API has no tokenizer endpoint: one paid one-token call on a sample fixes the characters per token, then estimate
    if not API_CPT:
        sample = [{"role": "user", "content": "".join(t for _, t in corpus())[:40000]}]
        r = post("/v1/chat/completions", {"model": a.model, "messages": sample, "max_tokens": 1, "cache": {"no-cache": True}})
        API_CPT.append(len(json.dumps(sample)) / r["usage"]["prompt_tokens"])
    return int(len(json.dumps(messages) + json.dumps(GATE_TOOLS)) / API_CPT[0])


def call_id(seed, n):
    """A tool call id every engine accepts: Mistral's tokenizer (mistral mode) takes only exactly 9 characters of a-z, A-Z, 0-9
    and answers anything else with HTTP 400 (card 38). Unique within one history, since n counts up."""
    return "c%08d" % ((seed * 1000 + n) % 10 ** 8)


def history(target, seed):
    """Earlier agent turns until the prompt is about target tokens (measured with the engine tokenizer)."""
    corp = corpus(); rnd = random.Random(seed); idx = list(range(len(corp))); rnd.shuffle(idx)
    msgs = [{"role": "system", "content": "You are an operations agent for a homelab. Use the tools. Prefer get_tool_schema before call_tool. Answer briefly."}]
    n = 0
    def add(k):
        nonlocal n
        f, t = corp[idx[k % len(idx)]]; n += 1
        cid = call_id(seed, n)
        msgs.append({"role": "user", "content": "Please look at %s and tell me in one line what it is for." % os.path.basename(f)})
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": cid, "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": f})}}]})
        msgs.append({"role": "tool", "tool_call_id": cid, "content": t[:12000]})
        first = [l.strip() for l in t.splitlines() if l.strip().startswith(('"""', "#"))][:1]
        msgs.append({"role": "assistant", "content": "%s is a Python source file. %s" % (os.path.basename(f), (first[0][:120] if first else "No module docstring."))})
    est = 0
    while est < target * 0.9:                       # coarse fill by the chars-per-token estimate, then measure
        add(len(msgs)); est = sum(len(m.get("content") or "") for m in msgs) / CPT[0]
    for _ in range(8):
        c = ntok(msgs)
        if c >= target - 600: break
        CPT[0] = max(1.5, sum(len(m.get("content") or "") for m in msgs) / c); add(len(msgs))
        while sum(len(m.get("content") or "") for m in msgs) / CPT[0] < target - 300: add(len(msgs))
    return msgs


# ---------------------------------------------------------------- one rep
def rep(target, k):
    task, want, want_args = TASKS[k % len(TASKS)]
    msgs = history(target, 1000 * (target // 1000) + k)
    base_len = len(msgs)
    msgs.append({"role": "user", "content": task + " Use the tool catalogue (search_tools, get_tool_schema, call_tool); do not guess names or arguments."})
    r = dict(task=want, correct=False, bad_args=0, no_call=False, calls=0, loop=False, reasoning=0, completion=0, ttft=None, wall=0.0, prompt_tokens=0, prefix_hit=None, finish=[], turns=0)
    sigs = {}; t0 = time.time(); first = True
    for turn in range(a.max_turns):
        body = {"model": a.model, "messages": msgs, "tools": GATE_TOOLS, "tool_choice": "auto", "max_tokens": a.turn_max_tokens,
                "temperature": 0.6, "top_p": 0.95, "top_k": 20, "stream": False}
        if a.engine_kind == "api":   # hosted models refuse temperature with top_p; no response cache at the gateway
            body.pop("top_p"); body.pop("top_k"); body.pop("temperature"); body["cache"] = {"no-cache": True}   # Claude 5.5 takes only its default temperature
        ts = time.time()
        try: resp = post("/v1/chat/completions", body)
        except Exception as e: r["finish"].append("error:" + e.__class__.__name__); break
        r["turns"] += 1
        u = resp["usage"]; ch = resp["choices"][0]; m = ch["message"]
        if first: r["prompt_tokens"] = u["prompt_tokens"]; r["ttft"] = time.time() - ts; first = False
        r["completion"] += u["completion_tokens"]; r["reasoning"] += (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        r["finish"].append(ch["finish_reason"])
        tcs = m.get("tool_calls") or []
        if not tcs:
            r["no_call"] = True; break                       # a turn without a tool call before success
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": tcs})
        done = False
        for tc in tcs:
            fn = tc["function"]["name"]
            try: args = json.loads(tc["function"]["arguments"] or "{}")
            except Exception: args = {"__unparsable__": tc["function"]["arguments"][:80]}
            sig = fn + json.dumps(args, sort_keys=True); sigs[sig] = sigs.get(sig, 0) + 1; r["calls"] += 1
            text, ev = gate(fn, args) if "__unparsable__" not in args else ("Invalid arguments: not JSON", "call_bad")
            if ev == "call_bad": r["bad_args"] += 1
            if ev == "call_ok" and args.get("tool_name") == want:
                done = all(args["arguments"].get(x) == y for x, y in want_args.items()); r["correct"] = done or r["correct"]
            msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": text})
        if r["correct"] or done: break
        if max(sigs.values()) >= 3: r["loop"] = True; break
    r["wall"] = time.time() - t0
    return r


def engine_context():
    """The context the engine serves the model with, so a rung that cannot fit is skipped instead of filled short; 0 when unknown."""
    try:
        if a.engine_kind == "vllm":
            ms = json.loads(urllib.request.urlopen(urllib.request.Request(a.base + "/v1/models", headers=H), timeout=30).read())["data"]
            return int(next((m.get("max_model_len") or 0) for m in ms if m["id"] == a.model) or 0)
        if a.engine_kind == "ollama":
            p = post("/api/show", {"model": a.model}).get("parameters") or ""
            return int(next((l.split()[1] for l in p.splitlines() if l.startswith("num_ctx")), 0))
    except Exception:
        pass
    return 0


def main(argv=None):
    parse(argv)
    if not a.max_ctx:
        a.max_ctx = engine_context() or 262144
        print("served context", a.max_ctx, flush=True)
    if busy() != 0: sys.exit("engine busy before the run; refusing to run the ladder")
    s0 = metric_sum("vllm:request_success_total"); h0 = metric_sum("vllm:prefix_cache_hits_total"); q0 = metric_sum("vllm:prefix_cache_queries_total")
    rungs = []; sent = 0
    for tgt in [int(x) for x in a.rungs.split(",")]:
        if tgt > a.max_ctx - a.turn_max_tokens: print("skip rung", tgt, "(above the served context %d less the %d reply tokens)" % (a.max_ctx, a.turn_max_tokens), flush=True); continue
        workers = 5 if tgt <= 60000 else 3 if tgt <= 100000 else 2
        if a.max_workers: workers = min(workers, a.max_workers)
        t = time.time(); h1 = metric_sum("vllm:prefix_cache_hits_total"); q1 = metric_sum("vllm:prefix_cache_queries_total")
        with cf.ThreadPoolExecutor(workers) as ex: res = list(ex.map(lambda k: rep(tgt, k), range(a.reps)))
        sent += sum(x["turns"] for x in res)
        n = len(res); f = lambda key: sum(1 for x in res if x[key]) / n
        mean = lambda key: sum((x[key] or 0) for x in res) / n
        q2 = metric_sum("vllm:prefix_cache_queries_total"); h2 = metric_sum("vllm:prefix_cache_hits_total")
        rung = dict(tokens=tgt, actual_prompt_tokens=int(mean("prompt_tokens")), n=n, tool_correct=f("correct"), bad_args=sum(1 for x in res if x["bad_args"]) / n,
                    no_call=f("no_call"), loop=f("loop"), reasoning_tokens_mean=mean("reasoning"), completion_tokens_mean=mean("completion"),
                    ttft_mean=mean("ttft"), wall_mean=mean("wall"), prefix_hit=((h2 - h1) / (q2 - q1)) if q2 > q1 else None, reps=res)
        rungs.append(rung)
        print("rung %6d prompt~%6d  correct %3.0f%%  bad-args %3.0f%%  no-call %3.0f%%  loop %3.0f%%  reasoning %5.0f  ttft %5.1fs  wall %5.1fs  (%.0fs)" % (
              tgt, rung["actual_prompt_tokens"], 100 * rung["tool_correct"], 100 * rung["bad_args"], 100 * rung["no_call"], 100 * rung["loop"],
              rung["reasoning_tokens_mean"], rung["ttft_mean"], rung["wall_mean"], time.time() - t), flush=True)
        json.dump(dict(label=a.label, model=a.real_model or a.model, suite="ladder", ts=time.time(), partial=True, rungs=rungs), open(a.out + ".partial", "w"))
    if a.engine_kind == "ollama": br.ollama_remember(a.base, a.model)   # the next run of a chain may find this model loaded (card 14)
    served = sent if a.engine_kind in ("api", "ollama") else metric_sum("vllm:request_success_total") - s0
    contaminated = served > sent * 1.1 + 3
    json.dump(dict(label=a.label, model=a.real_model or a.model, request_alias=a.model, suite="ladder", ts=time.time(), served_context=a.max_ctx, thinking_requested="default", temperature=0.6, top_p=0.95, top_k=20,
                   contaminated=contaminated, requests_sent=sent, requests_served_by_engine=served, engine_busy_after=busy(), rungs=rungs,
                   **({"hardware": HW} if (HW := hw and hw.for_base(a.base, a.engine_kind)) else {})), open(a.out, "w"), indent=1)   # card 49
    print("DONE sent=%d served=%d %s" % (sent, served, "CONTAMINATED: another client used the engine" if contaminated else "clean"), flush=True)


if __name__ == "__main__":
    main()

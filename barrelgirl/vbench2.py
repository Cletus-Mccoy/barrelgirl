#!/usr/bin/env python3
"""Speed suite v2 for a vLLM engine, or an Ollama server with --engine-kind ollama (docs: BENCH-PROTOCOL). One model per run, always requested by its real (primary served) name.

usage: vbench2.py LABEL OUT.json --model REAL_NAME [--thinking default|off] [--base http://127.0.0.1:8000] [--max-ctx 130000]

What is fixed, so runs of different models are comparable:
  - the same rows (prompt sizes 1k, 16k, 80k, 120k; single and 8 concurrent; the agent load row agents4-64k, card 41: four concurrent
    sessions of growing 44k to 76k contexts, agent_load.py), the same output length (min 250, max 300 tokens), temperature 0;
  - cold rows use prompts that no earlier run could have cached (the seed includes a per-run nonce); warm rows re-send the cold prompt;
  - the first token is the first streamed content OR reasoning delta (models that think first still get a time to first token);
  - a request that fails or answers nothing is recorded with its error and counts in no speed number; the row says how many failed;
  - the thinking mode is recorded (requested mode, and the reasoning tokens the engine actually reported);
  - nothing else may use the engine during a run (the caller checks /metrics before and after).
Reads the API key from --key-file, else BENCH_VLLM_KEY_FILE, else the engine's secrets file (bench_recipe.py); never prints it."""
import argparse, glob, json, os, random, sys, threading, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402
try:   # the machine the result was measured on (card 49); an older host install without hardware.py still runs
    import hardware as hw  # noqa: E402
except ImportError:
    hw = None
import agent_load  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("label"); ap.add_argument("out"); ap.add_argument("--model", required=True)
ap.add_argument("--thinking", default="default", choices=["default", "off"]); ap.add_argument("--base", default="", help="engine base URL (default by --engine-kind: BENCH_VLLM_URL, BENCH_OLLAMA_URL or BENCH_GATEWAY_URL)")
ap.add_argument("--max-ctx", type=int, default=130000, help="skip rows whose prompt would not fit")
ap.add_argument("--rows", default="1k,16k,80k,120k,c8-1k,c8-16k,agents4-64k", help="comma list of rows to run")
ap.add_argument("--key-file", default="", help="engine api key file (default: BENCH_VLLM_KEY_FILE or the engine's secrets file)")
ap.add_argument("--engine-kind", default=br.engine_kind(), choices=["vllm", "ollama", "api"],
                help="ollama: OpenAI-compatible endpoint without /metrics or /tokenize (card 14); the busy check only sees which other models were used recently (/api/ps), no contamination check, "
                     "prompt sizes are measured with a one-token completion, min_tokens is not honoured; "
                     "api: a hosted model through the gateway (card 16), --base is the gateway and --key-file its key, the same limits as ollama, "
                     "and the gateway response cache is bypassed on every request")
ap.add_argument("--ignore-loaded", default=os.environ.get("BENCH_OLLAMA_IGNORE", ""), help="ollama: comma list of other models that may be in use next to this run (default BENCH_OLLAMA_IGNORE); embedding-only models never count")
a = ap.parse_args()
a.base = (a.base or br.engine_url(a.engine_kind)).rstrip("/")
if not a.base: ap.error("--base is required for --engine-kind api (or set BENCH_GATEWAY_URL)")
OLLAMA = a.engine_kind == "ollama"
API = a.engine_kind == "api"
NOMETRICS = OLLAMA or API   # no /metrics and no /tokenize: served equals sent, sizes from a one-token completion
H = {"Content-Type": "application/json"} if OLLAMA else {"Authorization": "Bearer " + br.read_key(a.key_file), "Content-Type": "application/json"}
NONCE = int(time.time())


def post(path, body):
    return urllib.request.urlopen(urllib.request.Request(a.base + path, json.dumps(body).encode(), H), timeout=3600)


files = sorted(glob.glob("/usr/lib/python3*/**/*.py", recursive=True)); random.Random(7).shuffle(files)
corp = []
for f in files:
    try: t = open(f, errors="ignore").read()
    except Exception: continue
    if 2000 < len(t) < 60000: corp.append("# file: " + f + "\n" + t)
    if sum(map(len, corp)) > 3_000_000: break
CPT = None


def ntok(text):
    if NOMETRICS:   # no tokenizer endpoint: the prompt token count of a one-token completion
        b = {"model": a.model, "messages": [{"role": "user", "content": text}], "max_tokens": 1, "temperature": 0}
        if API: b.pop("temperature"); b["cache"] = {"no-cache": True}
        r = json.loads(post("/v1/chat/completions", b).read())
        return r["usage"]["prompt_tokens"]
    return json.loads(post("/tokenize", {"model": a.model, "prompt": text}).read())["count"]


def build(target_tokens, seed):
    global CPT
    rnd = random.Random(seed); idx = list(range(len(corp))); rnd.shuffle(idx)
    if CPT is None:
        s = "".join(corp[i] for i in idx[:20])[:60000]; CPT = len(s) / ntok(s)
    chars = int(target_tokens * CPT); buf = []; n = 0
    for i in idx:
        buf.append(corp[i]); n += len(corp[i])
        if n >= chars: break
    return "Session %d.\n" % seed + "".join(buf)[:chars] + "\n\nQuestion: describe in detail what the code above does, file by file, and point out any bugs or risky constructs."


def one(prompt, out, i):
    """One request -> out[i]: its numbers, or {"error": why}. A failed or empty answer has no speed: it never counts as a fast one."""
    try:
        out[i] = request(prompt)
    except Exception as e:  # noqa: BLE001 - one failed request must not lose the rows already measured
        out[i] = {"error": ("%s: %s" % (type(e).__name__, e))[:200]}


def request(prompt):
    body = {"model": a.model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 300, "min_tokens": 250, "temperature": 0,
            "stream": True, "stream_options": {"include_usage": True}}
    if a.thinking == "off" and not API: body["chat_template_kwargs"] = {"enable_thinking": False}
    if API:   # a hosted model takes no vLLM extras; the gateway must not answer from its response cache
        body.pop("min_tokens", None); body.pop("temperature", None); body["cache"] = {"no-cache": True}   # Claude 5.5 takes only its default temperature
    t0 = time.time(); tf = None; usage = None
    for line in post("/v1/chat/completions", body):
        if not line.startswith(b"data: ") or line.startswith(b"data: [DONE]"): continue
        d = json.loads(line[6:])
        if d.get("choices"):
            dl = d["choices"][0]["delta"]
            if tf is None and (dl.get("content") or dl.get("reasoning") or dl.get("reasoning_content")): tf = time.time()
        if d.get("usage"): usage = d["usage"]
    te = time.time(); ct = (usage or {}).get("completion_tokens") or 0
    if tf is None or not ct: raise ValueError("empty response (%s)" % ("no usage" if usage is None else "%d completion tokens, no text" % ct))
    return dict(prompt_tokens=usage["prompt_tokens"], completion_tokens=ct, reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                ttft=tf - t0, decode_tps=(ct - 1) / max(1e-6, te - tf), total=te - t0, t_first=tf, t_end=te)


def metrics():
    m = {}
    if NOMETRICS: return m
    for l in urllib.request.urlopen(urllib.request.Request(a.base + "/metrics", headers=H)).read().decode().splitlines():
        if (l.startswith("vllm:spec_decode") or l.startswith("vllm:prefix_cache")) and "created" not in l:
            k, v = l.rsplit(" ", 1); m[k.split("{")[0]] = m.get(k.split("{")[0], 0) + float(v)
    return m


res = []
SENT = [0]


def busy():
    n = 0
    if NOMETRICS: return n   # no queue to read: Ollama has its own check (br.ollama_refusal), a hosted API has none
    for l in urllib.request.urlopen(urllib.request.Request(a.base + "/metrics", headers=H)).read().decode().splitlines():
        if l.startswith("vllm:num_requests_running") or l.startswith("vllm:num_requests_waiting"): n += float(l.rsplit(" ", 1)[1])
    return n


def served():
    n = 0
    if NOMETRICS: return SENT[0]   # no request counter: served equals sent, contamination cannot be detected
    for l in urllib.request.urlopen(urllib.request.Request(a.base + "/metrics", headers=H)).read().decode().splitlines():
        if l.startswith("vllm:request_success_total"): n += float(l.rsplit(" ", 1)[1])
    return n




def run(name, prompts):
    out = [None] * len(prompts); m0 = metrics(); ts = []; t0 = time.time(); SENT[0] += len(prompts)
    for i, p in enumerate(prompts):
        th = threading.Thread(target=one, args=(p, out, i)); th.start(); ts.append(th)
    for th in ts: th.join()
    m1 = metrics(); ok = [o for o in out if "error" not in o]
    mean = lambda k: sum(o[k] for o in ok) / len(ok) if ok else None
    span = max(o["t_end"] for o in ok) - min(o["t_first"] for o in ok) if ok else None
    r = dict(name=name, n=len(prompts), failed=len(out) - len(ok), wall=time.time() - t0, reqs=out,
             agg_decode_tps=sum(o["completion_tokens"] for o in ok) / max(1e-6, span) if ok else None,
             mean_ttft=mean("ttft"), mean_decode_tps=mean("decode_tps"),
             reasoning_tokens=sum((o["reasoning_tokens"] or 0) for o in ok), completion_tokens=sum(o["completion_tokens"] for o in ok),
             spec={k: m1[k] - m0.get(k, 0) for k in m1 if "spec_decode" in k},
             prefix_hits=m1.get("vllm:prefix_cache_hits_total", 0) - m0.get("vllm:prefix_cache_hits_total", 0),
             prefix_queries=m1.get("vllm:prefix_cache_queries_total", 0) - m0.get("vllm:prefix_cache_queries_total", 0))
    res.append(r)
    if ok:
        print("%-24s n=%d ttft=%6.1fs decode/req=%5.1f agg=%6.1f tok/s prompt~%d reasoning=%d/%d tok" % (name, len(prompts), r["mean_ttft"], r["mean_decode_tps"], r["agg_decode_tps"],
              ok[0]["prompt_tokens"], r["reasoning_tokens"], r["completion_tokens"]), flush=True)
    if r["failed"]:
        print("%-24s FAILED %d of %d requests: %s" % (name, r["failed"], len(prompts), next(o["error"] for o in out if "error" in o)), flush=True)


if busy() != 0: sys.exit("engine busy before the run; refusing to benchmark")
WHY, LEFT = br.ollama_refusal(a.base, a.model, a.ignore_loaded) if OLLAMA else ("", [])
if WHY: sys.exit("engine busy before the run; refusing to benchmark: " + WHY)
SERVED0 = served()
SIZES = {"1k": 1000, "16k": 16000, "80k": 80000, "120k": 120000}
for row in a.rows.split(","):
    if row in agent_load.PROFILES:   # production-shaped load (card 41): concurrent multi-turn sessions with a reused prefix
        if agent_load.max_tokens(agent_load.PROFILES[row]) > a.max_ctx: continue
        m0 = metrics()
        r = agent_load.row(row, a.base, a.model, H, a.engine_kind, a.thinking, corpus=agent_load.Corpus(corp), log=lambda s: None, nonce=NONCE)
        m1 = metrics(); SENT[0] += len(r["turns"]) + 1
        r["prefix_hits"] = m1.get("vllm:prefix_cache_hits_total", 0) - m0.get("vllm:prefix_cache_hits_total", 0)
        r["prefix_queries"] = m1.get("vllm:prefix_cache_queries_total", 0) - m0.get("vllm:prefix_cache_queries_total", 0)
        r["spec"] = {k: m1[k] - m0.get(k, 0) for k in m1 if "spec_decode" in k}
        res.append(r)
        print("%-24s n=%d per-session decode=%5.1f warm ttft=%6.1fs agg=%6.1f tok/s prefill=%6.0f tok/s turns %d/%d" % (
              row, r["n"], r["mean_decode_tps"] or 0, r["warm_ttft"] or 0, r["agg_decode_tps"] or 0, r["prefill_tps"] or 0, r["turns_done"], r["turns_planned"]), flush=True)
        continue
    if row.startswith("c8-"):
        n = SIZES[row[3:]]
        if n > a.max_ctx: continue
        ps = [build(n, NONCE + 1000 * n // 1000 + k) for k in range(8)]
        run("conc8-%s-cold" % row[3:], ps)
        for k in range(1 if n >= 80000 else 2): run("conc8-%s-warm-%d" % (row[3:], k), ps)
    else:
        n = SIZES[row]
        if n > a.max_ctx: continue
        p = build(n, NONCE + n)
        run("single-%s-cold" % row, [p])
        for k in range(1 if n >= 80000 else 2): run("single-%s-warm-%d" % (row, k), [p])
T_LAST = time.time()
FAILED = sum(r.get("failed", 0) for r in res)
if res and all(r.get("mean_decode_tps") is None for r in res): sys.exit("every request failed, no result written")
# a failed last row says nothing about when Ollama last finished a request, so its keep_alive is then only a lower bound
AFTER = br.ollama_after(a.base, a.model, a.ignore_loaded, LEFT, None if res and (res[-1].get("failed") or res[-1].get("errors")) else T_LAST) if OLLAMA else {"engine_busy_after": busy()}
SERVED = served() - SERVED0
contaminated = SERVED > SENT[0] * 1.1 + 3   # the engine served clearly more requests than this run sent: someone else used it
json.dump(dict(label=a.label, model=a.model, thinking_requested=a.thinking, nonce=NONCE, ts=time.time(), suite="vbench2", engine_kind=a.engine_kind,
               requests_sent=SENT[0], requests_failed=FAILED, requests_served_by_engine=SERVED, contaminated=contaminated, results=res,
               **AFTER,
               # the machine measured (card 49): only when the engine is on this machine, else the run folder's manifest says it
               **({"hardware": HW} if (HW := hw and hw.for_base(a.base, a.engine_kind)) else {})), open(a.out, "w"), indent=1)
print("DONE sent=%d served=%d failed=%d %s" % (SENT[0], SERVED, FAILED, "CONTAMINATED: another client used the engine, do not publish these numbers" if contaminated else "clean"), flush=True)

#!/usr/bin/env python3
"""Production-shaped speed (barrelgirl card 41): concurrent long-context agent sessions, the load real agents put on an engine.

The single-stream rows and the 8-request rows of the speed suite stop at 16k, and the context ladders run one request at a time,
so an engine that is fast in the bench can still crawl under a few live agent chats: every agent turn re-sends a 60k-plus history,
the prefix cache covers most of it, and the new part of every turn has to be prefilled while the other sessions decode. This row
replays that shape. A profile fixes it (named, hashed; compare only equal hashes):

  sessions      concurrent agent sessions, each a thread with its own conversation
  turns         turns per session; a turn waits for the previous turn's answer (agents are sequential within a chat)
  first_tokens  the first prompt of a session (distinct per session, never cached by an earlier run: the seed has a run nonce)
  new_tokens    what each later turn appends after the previous prompt and its answer (tool results, a user message)
  answer        output tokens per turn (min, max), temperature 0

Per turn it records the time to first token, decode tok/s, the prompt tokens and, where the engine reports it, the cached prompt
tokens. Per run: the mean per-session decode speed, the mean time to first token of the warm turns (turn 2 on), the aggregate
output tok/s over the run, and the prefill rate (new prompt tokens over the union of the prefill windows).

usage: agent_load.py LABEL OUT.json --model NAME [--profile agents4-64k] [--engine-kind vllm|ollama|api] [--base URL] [--key-file F]
                     [--thinking default|off]
       (vbench2.py runs the same row as part of the speed suite: --rows ...,agents4-64k)
Reads the API key from --key-file, else BENCH_VLLM_KEY_FILE, else the engine's secrets file (bench_recipe.py); never prints it."""
import argparse, glob, hashlib, json, os, random, sys, threading, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

VERSION = 1
PROFILES = {
    # about the live load that motivated it: four agent chats, prompts around 64k, a large cached prefix and a few thousand new
    # tokens per turn. Contexts 44k, 52k, 60k, 68k, 76k (mean about 60k); later turns reuse about 85 to 90 percent of their prompt.
    "agents4-64k": {"sessions": 4, "turns": 5, "first_tokens": 44000, "new_tokens": 8000, "answer": [250, 300]},
}


def profile_record(name, prof=None):
    p = dict(prof or PROFILES[name])
    canon = json.dumps({"version": VERSION, "profile": p}, sort_keys=True)
    return {"name": name, "version": VERSION, **p, "hash": hashlib.sha256(canon.encode()).hexdigest()[:16]}


def plan(prof):
    """Target prompt tokens per session and turn: the first prompt, then the previous prompt plus its answer plus the new tokens."""
    out = []
    for _ in range(prof["sessions"]):
        t, turns = prof["first_tokens"], []
        for k in range(prof["turns"]):
            if k:
                t += prof["answer"][1] + prof["new_tokens"]
            turns.append(t)
        out.append(turns)
    return out


def max_tokens(prof):
    return plan(prof)[0][-1] + prof["answer"][1]


def reuse_ratio(prof):
    """Share of the later turns' prompts that repeats the previous prompt (what a prefix cache can serve)."""
    p = plan(prof)[0]
    return sum(p[k - 1] / p[k] for k in range(1, len(p))) / max(1, len(p) - 1)


def interval_union(iv):
    """Total length of the union of [start, end] intervals."""
    tot, cur = 0.0, None
    for s, e in sorted((s, e) for s, e in iv if e > s):
        if cur is None or s > cur[1]:
            if cur:
                tot += cur[1] - cur[0]
            cur = [s, e]
        else:
            cur[1] = max(cur[1], e)
    return tot + (cur[1] - cur[0] if cur else 0.0)


def summarize(turns, prof):
    """Metrics of one run from its turn records [{session, turn, t_start, t_first, t_end, prompt_tokens, cached_tokens, completion_tokens}]."""
    ok = [t for t in turns if not t.get("error")]
    for t in ok:
        t["ttft"] = t["t_first"] - t["t_start"]
        t["decode_tps"] = (t["completion_tokens"] - 1) / max(1e-6, t["t_end"] - t["t_first"])
    by_s = {}
    for t in sorted(ok, key=lambda x: (x["session"], x["turn"])):
        by_s.setdefault(t["session"], []).append(t)
    new_tok = 0
    for ts in by_s.values():
        prev = 0
        for t in ts:
            # what had to be prefilled: the engine's own uncached count when it reports one, else the growth over the previous prompt
            new = t["prompt_tokens"] - t["cached_tokens"] if t.get("cached_tokens") is not None else t["prompt_tokens"] - prev
            t["new_prompt_tokens"] = max(0, new)
            new_tok += t["new_prompt_tokens"]
            prev = t["prompt_tokens"]
    warm = [t for t in ok if t["turn"] > 0]
    sess = [{"session": s, "turns": len(ts), "mean_ttft": mean([t["ttft"] for t in ts]), "mean_decode_tps": mean([t["decode_tps"] for t in ts]),
             "max_prompt_tokens": max(t["prompt_tokens"] for t in ts)} for s, ts in sorted(by_s.items())]
    span = (max(t["t_end"] for t in ok) - min(t["t_start"] for t in ok)) if ok else 0
    prefill_time = interval_union([(t["t_start"], t["t_first"]) for t in ok])
    cached = [t for t in ok if t.get("cached_tokens") is not None and t["turn"] > 0]
    return {"turns_done": len(ok), "turns_planned": prof["sessions"] * prof["turns"], "errors": len(turns) - len(ok),
            "mean_ttft": mean([t["ttft"] for t in ok]), "warm_ttft": mean([t["ttft"] for t in warm]),
            "p90_warm_ttft": pct([t["ttft"] for t in warm], 0.9),
            "mean_decode_tps": mean([s["mean_decode_tps"] for s in sess]),   # per session: what one agent chat sees
            "agg_decode_tps": sum(t["completion_tokens"] for t in ok) / span if span else None,
            "prefill_tps": new_tok / prefill_time if prefill_time else None, "new_prompt_tokens": new_tok,
            "mean_prompt_tokens": mean([t["prompt_tokens"] for t in ok]),
            "cache_hit": (sum(t["cached_tokens"] for t in cached) / sum(t["prompt_tokens"] for t in cached)) if cached else None,
            "wall": span, "sessions": sess}


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def pct(xs, q):
    xs = sorted(x for x in xs if x is not None)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else None


# ---------------------------------------------------------------- the run
class Corpus:
    """Filler text: the host's Python standard library files in a fixed shuffle (the speed suite's corpus), or given texts."""

    def __init__(self, texts=None, seed=7):
        if texts is None:
            files = sorted(glob.glob("/usr/lib/python3*/**/*.py", recursive=True))
            random.Random(seed).shuffle(files)
            texts = []
            for f in files:
                try:
                    t = open(f, errors="ignore").read()
                except OSError:
                    continue
                if 2000 < len(t) < 60000:
                    texts.append("# file: " + f + "\n" + t)
                if sum(map(len, texts)) > 4_000_000:
                    break
        self.texts = texts

    def take(self, chars, seed):
        rnd = random.Random(seed)
        idx = list(range(len(self.texts))); rnd.shuffle(idx)
        buf, n = [], 0
        for i in idx * (1 + chars // max(1, sum(map(len, self.texts)))):
            buf.append(self.texts[i]); n += len(self.texts[i])
            if n >= chars:
                break
        return "".join(buf)[:chars]


def run_profile(stream, prof, corpus, cpt, nonce, log=print):
    """Run every session of PROF in its own thread. stream(messages) -> {t_first, t_end, prompt_tokens, cached_tokens,
    completion_tokens, content}. cpt: characters per token of the corpus. Returns (turn records, summary)."""
    turns, lock = [], threading.Lock()
    targets = plan(prof)

    def session(s):
        msgs = [{"role": "system", "content": "You are a coding agent. Session %d of run %d." % (s, nonce)}]
        for k, target in enumerate(targets[s]):
            add = prof["first_tokens"] if k == 0 else prof["new_tokens"]
            text = corpus.take(int(add * cpt), nonce * 1000 + s * 100 + k)
            ask = ("Read the files above. " if k == 0 else "Here is more output from the last tool call. ") + \
                  "Describe in detail what the new code does and point out risky constructs."
            msgs.append({"role": "user", "content": text + "\n\n" + ask})
            t0 = time.time()
            try:
                r = stream(msgs)
                rec = {"session": s, "turn": k, "target_tokens": target, "t_start": t0, "t_first": r["t_first"], "t_end": r["t_end"],
                       "prompt_tokens": r["prompt_tokens"], "cached_tokens": r.get("cached_tokens"), "completion_tokens": r["completion_tokens"]}
                msgs.append({"role": "assistant", "content": r.get("content") or "(no text)"})
            except Exception as e:  # noqa: BLE001 - a failed turn ends the session, recorded
                rec = {"session": s, "turn": k, "target_tokens": target, "t_start": t0, "error": type(e).__name__}
            with lock:
                turns.append(rec)
            log("session %d turn %d: %s" % (s, k, ("prompt %d tok, ttft %.1fs" % (rec["prompt_tokens"], rec["t_first"] - t0)) if "error" not in rec else rec["error"]))
            if "error" in rec:
                return

    th = [threading.Thread(target=session, args=(s,)) for s in range(prof["sessions"])]
    for t in th:
        t.start()
    for t in th:
        t.join()
    return sorted(turns, key=lambda t: (t["session"], t["turn"])), summarize(turns, prof)


def make_stream(base, model, headers, kind, thinking="default", answer=(250, 300), timeout=3600):
    """The streaming chat call the speed suite makes (first token = first content or reasoning delta)."""
    def stream(msgs):
        body = {"model": model, "messages": msgs, "max_tokens": answer[1], "min_tokens": answer[0], "temperature": 0, "stream": True,
                "stream_options": {"include_usage": True}}
        if thinking == "off" and kind != "api":
            body["chat_template_kwargs"] = {"enable_thinking": False}
        if kind == "api":
            body.pop("min_tokens"); body.pop("temperature"); body["cache"] = {"no-cache": True}
        tf, usage, parts = None, None, []
        for line in urllib.request.urlopen(urllib.request.Request(base + "/v1/chat/completions", json.dumps(body).encode(), headers), timeout=timeout):
            if not line.startswith(b"data: ") or line.startswith(b"data: [DONE]"):
                continue
            d = json.loads(line[6:])
            if d.get("choices"):
                dl = d["choices"][0].get("delta") or {}
                if dl.get("content"):
                    parts.append(dl["content"])
                if tf is None and (dl.get("content") or dl.get("reasoning") or dl.get("reasoning_content")):
                    tf = time.time()
            if d.get("usage"):
                usage = d["usage"]
        te = time.time()
        usage = usage or {}
        return {"t_first": tf or te, "t_end": te, "prompt_tokens": usage.get("prompt_tokens") or 0,
                "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                "completion_tokens": usage.get("completion_tokens") or 0, "content": "".join(parts)}
    return stream


def calibrate(base, model, headers, kind, corpus):
    """Characters per token of the corpus, from the prompt token count of a one-token completion (works on every engine kind)."""
    s = corpus.take(40000, 1)
    body = {"model": model, "messages": [{"role": "user", "content": s}], "max_tokens": 1, "temperature": 0}
    if kind == "api":
        body.pop("temperature"); body["cache"] = {"no-cache": True}
    r = json.loads(urllib.request.urlopen(urllib.request.Request(base + "/v1/chat/completions", json.dumps(body).encode(), headers), timeout=600).read())
    return len(s) / max(1, r["usage"]["prompt_tokens"])


def row(name, base, model, headers, kind, thinking="default", corpus=None, log=print, nonce=None):
    """One speed-suite row (vbench2 result shape) for profile NAME."""
    prof = PROFILES[name]
    corpus = corpus or Corpus()
    cpt = calibrate(base, model, headers, kind, corpus)
    nonce = nonce if nonce is not None else int(time.time())
    turns, sm = run_profile(make_stream(base, model, headers, kind, thinking, tuple(prof["answer"])), prof, corpus, cpt, nonce, log)
    return dict(name=name, kind="agent_load", n=prof["sessions"], profile=profile_record(name), chars_per_token=round(cpt, 3), turns=turns, **sm)


def main(argv=None):
    import bench_recipe as br
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("label"); ap.add_argument("out"); ap.add_argument("--model", required=True)
    ap.add_argument("--profile", default="agents4-64k", choices=sorted(PROFILES))
    ap.add_argument("--engine-kind", default=br.engine_kind(), choices=["vllm", "ollama", "api"])
    ap.add_argument("--base", default=""); ap.add_argument("--key-file", default="")
    ap.add_argument("--thinking", default="default", choices=["default", "off"])
    a = ap.parse_args(argv)
    base = (a.base or br.engine_url(a.engine_kind)).rstrip("/")
    h = {"Content-Type": "application/json"}
    if a.engine_kind != "ollama":
        h["Authorization"] = "Bearer " + br.read_key(a.key_file)
    r = row(a.profile, base, a.model, h, a.engine_kind, a.thinking)
    out = dict(label=a.label, model=a.model, thinking_requested=a.thinking, ts=time.time(), suite="vbench2", engine_kind=a.engine_kind, results=[r])
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1)
    print("DONE %s: per-session decode %.1f tok/s, warm ttft %.1fs, aggregate %.1f tok/s, prefill %.0f tok/s, %d/%d turns" % (
        a.profile, r["mean_decode_tps"] or 0, r["warm_ttft"] or 0, r["agg_decode_tps"] or 0, r["prefill_tps"] or 0, r["turns_done"], r["turns_planned"]))


if __name__ == "__main__":
    main()

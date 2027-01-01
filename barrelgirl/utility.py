#!/usr/bin/env python3
"""Utility-model tests (barrelgirl card 40): the jobs a gateway's small utility model does for other software, with the real prompts.

usage: utility.py LABEL OUT.json --model NAME [--real-model NAME] [--engine-kind vllm|ollama|api] [--base URL] [--key-file F]
                  [--tasks graphify,compress,memorize,dream] [--reps 3] [--fixture DIR] [--prompt-cache DIR] [--timeout 900]
       utility.py LABEL OUT.json --fixture-only [--player good|lost]      (no engine: canned players through the scorers, for CI)

Tasks (each one sends the prompt its production consumer sends; utility_prompts.py records source, version and hash):
  graphify  graphify's semantic extraction on five public long documents (Python PEPs, public domain) of the size class that makes
            small models hand back hollow or cut-off graphs: split into parts and packed into chunks the way the consumer does, one
            request per chunk, temperature 0, 16384 output tokens.
  compress  Agent Zero's topic summary on a synthetic agent history of about 90k characters (history topic, attention ratio 0: every
            message between the request and the answer is summarised in one call).
  memorize  Agent Zero's memory extraction (a JSON array of durable notes) on the same history, cut to its last 80000 characters.
  dream     Honcho's deduction specialist (the dream pass) over a synthetic memory with knowledge updates, implications, a
            contradiction and a duplicate: a tool loop against an emulated memory store, up to 20 tool rounds.

Scoring is deterministic (no judge model): JSON and schema validity, file coverage, entity and relation recall against reference
lists, must-keep facts after compression, compression ratio, durable and ephemeral notes, which observations were deleted and
which conclusions were written with valid source ids, plus latency and tokens. Every task runs REPS times. The result file
carries the fixture hash and each prompt hash: compare only equal hashes.
The fixtures are public and synthetic (fixtures/utility, see its README); --fixture points at another directory of the same shape."""
import argparse, hashlib, json, os, re, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402
import utility_prompts as up  # noqa: E402

VERSION = 1
TASKS = ["graphify", "compress", "memorize", "dream"]
DEFAULT_FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "utility")
SAFETY_MAX_TOKENS = 16384   # the consumers of compress and memorize send no output cap; the harness stops a runaway here and says so
a = None
H = {}


# ---------------------------------------------------------------- fixture
def fixture_hash(d):
    """sha256 over every file of the fixture directory (relative path and bytes), prompts included."""
    h = hashlib.sha256()
    for root, dirs, files in os.walk(d):
        dirs[:] = sorted(x for x in dirs if x != "__pycache__")
        for fn in sorted(files):
            p = os.path.join(root, fn)
            h.update(os.path.relpath(p, d).replace(os.sep, "/").encode() + b"\0")
            with open(p, "rb") as f:
                h.update(f.read())
            h.update(b"\0")
    return h.hexdigest()


def load_fixture(d):
    with open(os.path.join(d, "fixture.json")) as f:
        fx = json.load(f)
    def rd(rel):
        with open(os.path.join(d, rel)) as f:
            return json.load(f)
    fx["_chunks"] = rd(fx["graphify"]["chunks"])
    fx["_chat"] = rd(fx["compress"]["chat"])
    fx["_world"] = rd(fx["dream"]["world"])
    fx["_hash"] = fixture_hash(d)
    return fx


def norm(s):
    return " ".join(re.sub(r"[^0-9a-z]+", " ", str(s).lower()).split())


def has_any(text, alts):
    """True when the normalised text holds one of the alternatives (each alternative a string or a list of strings that must all occur).
    A term matches at the start of a word, so "day" finds "days" and "contradict" finds "contradiction"; a term that ends in a digit
    matches whole, so "16" never finds "160"."""
    t = " " + norm(text) + " "
    def found(w):
        w = norm(w)
        return bool(w) and ((" " + w + " ") in t if w[-1].isdigit() else (" " + w) in t)
    for alt in alts:
        words = alt if isinstance(alt, list) else [alt]
        if all(found(w) for w in words):
            return True
    return False


def loose_json(text, want):
    """Parse a reply like a forgiving consumer: strip a fence, else take the outermost object or array. (value, strict_ok)."""
    s = (text or "").strip()
    try:
        return json.loads(s), True
    except ValueError:
        pass
    m = re.search(r"(?:```|~~~)(?:json)?\s*(.*?)(?:```|~~~)", s, re.S)
    if m:
        s2 = m.group(1).strip()
        try:
            return json.loads(s2), False
        except ValueError:
            s = s2
    o, c = ("{", "}") if want is dict else ("[", "]")
    i, j = s.find(o), s.rfind(c)
    if i >= 0 and j > i:
        frag = s[i:j + 1]
        for cand in (frag, re.sub(r",\s*([\]}])", r"\1", frag)):   # a trailing comma, as in Agent Zero's own output example
            try:
                return json.loads(cand), False
            except ValueError:
                continue
    return None, False


def strip_think(text):
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()


# ---------------------------------------------------------------- graphify
FILE_TYPES = {"code", "document", "paper", "image", "rationale", "concept"}
RELATIONS = {"calls", "implements", "references", "cites", "conceptually_related_to", "shares_data_with", "semantically_similar_to"}
CONFIDENCE = {"EXTRACTED", "INFERRED", "AMBIGUOUS"}


def node_text(n):
    return norm(str(n.get("label", "")) + " " + str(n.get("id", "")).replace("_", " "))


def score_chunk(chunk, reply, finish):
    """One graphify request: is the fragment usable, as graphify and its consumer's shrink guard see it."""
    text = strip_think(reply)
    val, strict = loose_json(text, dict)
    d = {"strict_json": strict, "valid_json": isinstance(val, dict), "truncated": finish == "length", "nodes": 0, "edges": 0,
         "files_covered": 0, "files": len(chunk["paths"]), "bad_nodes": 0, "bad_edges": 0, "dangling_edges": 0, "foreign_source": 0}
    if not isinstance(val, dict):
        d.update(hollow=True, passed=False)
        return d, [], []
    nodes = [n for n in val.get("nodes") or [] if isinstance(n, dict)]
    edges = [e for e in val.get("edges") or [] if isinstance(e, dict)]
    ids = {n.get("id") for n in nodes}
    paths = set(chunk["paths"])
    d["nodes"], d["edges"] = len(nodes), len(edges)
    d["hollow"] = not nodes
    d["bad_nodes"] = sum(1 for n in nodes if not (isinstance(n.get("id"), str) and isinstance(n.get("label"), str) and isinstance(n.get("source_file"), str))
                         or n.get("file_type") not in FILE_TYPES)
    d["bad_edges"] = sum(1 for e in edges if e.get("relation") not in RELATIONS or e.get("confidence") not in CONFIDENCE)
    d["dangling_edges"] = sum(1 for e in edges if e.get("source") not in ids or e.get("target") not in ids)
    d["foreign_source"] = sum(1 for n in nodes if n.get("source_file") not in paths)
    d["files_covered"] = len({n.get("source_file") for n in nodes} & paths)
    d["passed"] = d["valid_json"] and not d["hollow"] and not d["truncated"] and d["files_covered"] == d["files"]
    return d, nodes, edges


def score_doc(ref, nodes, edges):
    """Entity and relation recall of one document over the merged fragments of its chunks."""
    texts = [node_text(n) for n in nodes]
    by_id = {n.get("id"): node_text(n) for n in nodes}
    def hit(term):
        t = norm(term)
        return any(t and t in x for x in texts)
    ents = [e for e in ref["entities"] if hit(e)]
    def rel_hit(pair):
        x, y = norm(pair[0]), norm(pair[1])
        for e in edges:
            s, t = by_id.get(e.get("source"), ""), by_id.get(e.get("target"), "")
            for p, q in ((s, t), (t, s)):
                if (x == "*" or x in p) and y in q:
                    return True
        return False
    rels = [r for r in ref["relations"] if rel_hit(r)]
    return {"entity_recall": len(ents) / len(ref["entities"]) if ref["entities"] else None,
            "relation_recall": len(rels) / len(ref["relations"]) if ref["relations"] else None,
            "entities_missed": [e for e in ref["entities"] if e not in ents], "relations_missed": [r for r in ref["relations"] if r not in rels]}


def run_graphify(fx, prompt, call, rep):
    chunks, docs = fx["_chunks"]["chunks"], {d["id"]: d for d in fx["graphify"]["docs"]}
    per_chunk, merged, wall, pt, ct = [], {}, 0.0, 0, 0
    for ch in chunks:
        msgs = [{"role": "system", "content": prompt["system"]}, {"role": "user", "content": ch["user"]}]
        r = call(msgs, dict(prompt["params"]), "graphify", ch)
        d, nodes, edges = score_chunk(ch, r["content"], r["finish"])
        d.update(doc=ch["doc"], chunk=ch["id"], wall=r["wall"], prompt_tokens=r["prompt_tokens"], completion_tokens=r["completion_tokens"])
        per_chunk.append(d)
        m = merged.setdefault(ch["doc"], ([], []))
        m[0].extend(nodes); m[1].extend(edges)
        wall += r["wall"]; pt += r["prompt_tokens"]; ct += r["completion_tokens"]
    per_doc = {k: score_doc(docs[k], *merged.get(k, ([], []))) for k in docs}
    ok = sum(c["passed"] for c in per_chunk) / len(per_chunk)
    er = mean([v["entity_recall"] for v in per_doc.values()])
    rr = mean([v["relation_recall"] for v in per_doc.values()])
    score = 0.5 * ok + 0.25 * (er or 0) + 0.25 * (rr or 0)
    return {"task": "graphify", "rep": rep, "item": fx["_chunks"].get("id", "graphify"), "score": round(score, 4), "passed": ok == 1.0,
            "wall": wall, "prompt_tokens": pt, "completion_tokens": ct,
            "detail": {"chunk_pass_rate": ok, "entity_recall": er, "relation_recall": rr, "chunks": per_chunk, "docs": per_doc,
                       "hollow": sum(c["hollow"] for c in per_chunk), "truncated": sum(c["truncated"] for c in per_chunk),
                       "invalid_json": sum(not c["valid_json"] for c in per_chunk)}}


# ---------------------------------------------------------------- Agent Zero history renderers
def a0_text(content):
    """Agent Zero's _stringify_content: a string as is, anything else as compact JSON."""
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, separators=(",", ":"))


def a0_line(m, human, ai):
    return "%s: %s" % (ai if m["ai"] else human, a0_text(m["content"]))


def compress_input(chat):
    """Topic.summarize_messages on the longest topic once it is a history topic (attention ratio 0): every message between the first
    (the request) and the last (the answer), each as Message.output_text ("user: ..." / "ai: ..."), passed as a Python list."""
    msgs, tops, pos, best = chat["messages"], chat["topics"], 0, None
    for n in tops:
        if best is None or n > best[1] - best[0]:
            best = (pos, pos + n)
        pos += n
    topic = msgs[best[0]:best[1]]
    middle = len(topic) - 2
    return [a0_line(m, "user", "ai") for m in topic[1:1 + middle]]


def memorize_input(chat, max_chars):
    """concat_messages: History.output_text(human_label="user", ai_label="assistant"), the last MAX_CHARS characters."""
    t = "\n".join(a0_line(m, "user", "assistant") for m in chat["messages"])
    return t[-max_chars:] if len(t) > max_chars else t


def score_compress(ref, source_chars, reply, finish):
    text = strip_think(reply)
    words = len(text.split())
    keep = [k for k in ref["must_keep"] if has_any(text, k["any"])]
    # a superseded value counts only when the current one is missing ("moved from 03:00 to 02:30" is fine)
    stale = [k for k in ref.get("must_not", []) if has_any(text, k["any"]) and not has_any(text, k.get("unless", []))]
    fmt = {"heading": bool(re.search(r"^\s*#", text, re.M)), "bullets": bool(re.search(r"^\s*([-*+]|\d+\.)\s", text, re.M)),
           "fence": "```" in text, "paragraphs": len([p for p in re.split(r"\n\s*\n", text) if p.strip()])}
    format_ok = not (fmt["heading"] or fmt["bullets"] or fmt["fence"]) and fmt["paragraphs"] <= 1 and words <= ref.get("max_words", 150)
    ratio = source_chars / max(1, len(text))
    recall = len(keep) / len(ref["must_keep"])
    score = 0.0 if not text or ratio < 1 else max(0.0, recall - (0 if format_ok else 0.2) - 0.2 * len(stale))
    return {"score": round(score, 4), "passed": bool(text) and format_ok and recall >= 0.8 and not stale and finish != "length",
            "detail": {"must_keep_recall": recall, "missed": [k["fact"] for k in ref["must_keep"] if k not in keep], "stale": [k["fact"] for k in stale],
                       "words": words, "chars": len(text), "compression_ratio": round(ratio, 1), "format_ok": format_ok, "format": fmt,
                       "runaway": finish == "length", "summary": text[:2000]}}


def score_memorize(ref, reply, finish):
    text = strip_think(reply)
    val, strict = loose_json(text, list)
    if isinstance(val, (str, dict)):
        val = [val]   # the extension wraps a lone note into a list
    notes = [n if isinstance(n, str) else json.dumps(n) for n in val] if isinstance(val, list) else None
    valid = notes is not None
    allnotes = "\n".join(notes or [])
    durable = [k for k in ref["durable"] if valid and any(has_any(n, k["any"]) for n in notes)]
    eph = [k for k in ref["ephemeral"] if valid and any(has_any(n, k["any"]) and not has_any(n, k.get("unless", [])) for n in notes)]
    recall = len(durable) / len(ref["durable"])
    score = 0.0 if not valid else max(0.0, recall - 0.15 * len(eph))
    return {"score": round(score, 4), "passed": valid and recall >= 0.8 and not eph and finish != "length",
            "detail": {"valid_json": valid, "strict_json": strict, "notes": len(notes or []), "durable_recall": recall,
                       "missed": [k["fact"] for k in ref["durable"] if k not in durable], "ephemeral": [k["fact"] for k in eph],
                       "runaway": finish == "length", "reply": text[:3000]}}


# ---------------------------------------------------------------- Honcho dream: emulated memory store
class Store:
    """Honcho's memory as the deduction specialist sees it, over the frozen world. Replies follow Honcho's formats
    (Representation.str_with_ids, "Found N ...", "Deleted N observations"); search is word overlap instead of embeddings."""
    PREFIXES = ("IDENTITY: ", "ATTRIBUTE: ", "RELATIONSHIP: ", "INSTRUCTION: ")

    def __init__(self, world):
        self.obs = {o["id"]: dict(o) for o in world["observations"]}
        self.msgs = world["messages"]
        self.card = list(world.get("peer_card") or [])
        self.created, self.deleted, self.errors, self.card_rejected, self.invented = [], [], 0, 0, 0
        self.n = 0

    def _repr(self, items):
        lv = {"explicit": [], "deductive": [], "inductive": [], "contradiction": []}
        for o in items:
            lv.setdefault(o["level"], []).append(o)
        parts = []
        for name in ("explicit", "deductive", "inductive", "contradiction"):
            parts.append(name.upper() + ":\n")
            for i, o in enumerate(lv[name], 1):
                parts.append("%d. [id:%s] [%s] %s" % (i, o["id"], o["created_at"], o["content"]))
                for p in o.get("premises") or []:
                    parts.append("    - " + p)
            parts.append("")
        return "\n".join(parts)

    @staticmethod
    def _rank(query, items, key):
        q = set(norm(query).split())
        scored = [(len(q & set(norm(key(x)).split())), i, x) for i, x in enumerate(items)]
        return [x for s, i, x in sorted(scored, key=lambda t: (-t[0], t[1])) if s > 0]

    def call(self, name, args):
        if not isinstance(args, dict):
            self.errors += 1
            return "ERROR: arguments must be a JSON object"
        live = [o for o in self.obs.values()]
        if name == "get_recent_observations":
            k = min(max(int(args.get("limit") or 10), 1), 100) if str(args.get("limit", 10)).isdigit() else 10
            items = sorted(live, key=lambda o: o["created_at"], reverse=True)[:k]
            return "Found %d recent observations from all sessions:\n\n%s" % (len(items), self._repr(items)) if items else "No recent observations found"
        if name == "search_memory":
            if not isinstance(args.get("query"), str):
                self.errors += 1
                return "ERROR: query is required"
            k = args.get("top_k") if isinstance(args.get("top_k"), int) else 20
            items = self._rank(args["query"], live, lambda o: o["content"])[:min(max(k, 1), 40)]
            return "Found %d observations for query '%s':\n\n%s" % (len(items), args["query"], self._repr(items)) if items else \
                "No observations found for query '%s'" % args["query"]
        if name == "search_messages":
            if not isinstance(args.get("query"), str):
                self.errors += 1
                return "ERROR: query is required"
            hits = self._rank(args["query"], self.msgs, lambda m: m["content"])[:10]
            if not hits:
                return "No messages found for query '%s'" % args["query"]
            snip = "\n\n".join("[%s] %s: %s" % (m["created_at"], m["peer"], m["content"]) for m in hits)
            return "Found %d matching messages in %d conversation snippets:\n\n%s" % (len(hits), len(hits), snip)
        if name == "create_observations_deductive":
            items = args.get("observations")
            if not isinstance(items, list) or not items:
                self.errors += 1
                return "ERROR: observations must be a non-empty list"
            made, rejected = 0, []
            for it in items:
                if not isinstance(it, dict) or not isinstance(it.get("content"), str) or not it["content"].strip():
                    rejected.append("missing content"); continue
                src = [s for s in (it.get("source_ids") or []) if isinstance(s, str)]
                good = [s for s in src if s in self.obs]
                self.invented += len(src) - len(good)
                if not good:
                    rejected.append("no valid source_ids"); continue
                self.n += 1
                o = {"id": "ded_%03d" % self.n, "level": "deductive", "created_at": "2026-03-20 12:%02d:00" % (self.n % 60),
                     "content": it["content"].strip(), "source_ids": good, "premises": [p for p in it.get("premises") or [] if isinstance(p, str)]}
                self.obs[o["id"]] = o; self.created.append(o); made += 1
            if rejected:
                self.errors += len(rejected)
            return "Created %d observations" % made + ("; rejected %d: %s" % (len(rejected), ", ".join(rejected)) if rejected else "")
        if name == "delete_observations":
            ids = args.get("observation_ids")
            if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
                self.errors += 1
                return "ERROR: observation_ids must be a list of observation ID strings"
            if not ids:
                self.errors += 1
                return "ERROR: observation_ids list is empty"
            gone = [x for x in ids if x in self.obs]
            for x in gone:
                self.deleted.append(x); del self.obs[x]
            return "Deleted %d observations" % len(gone)
        if name in ("edit_peer_card", "update_peer_card"):
            add = args.get("add") if name == "edit_peer_card" else args.get("content")
            rem = args.get("remove") if name == "edit_peer_card" else None
            if (add is not None and not isinstance(add, list)) or (rem is not None and not isinstance(rem, list)):
                self.errors += 1
                return "ERROR: entries must be lists of strings"
            if name == "update_peer_card":
                self.card = []
            for r in rem or []:
                if r in self.card:
                    self.card.remove(r)
            for e in add or []:
                if isinstance(e, str) and e.startswith(self.PREFIXES) and len(e) <= 200:
                    if e not in self.card:
                        self.card.append(e)
                else:
                    self.card_rejected += 1
            return "Peer card updated (%d entries)" % len(self.card)
        self.errors += 1
        return "ERROR: unknown tool %s" % name


def score_dream(world, store, final, rounds, ended):
    ex = world["expect"]
    def concl(keywords, need_ids, all_ids=False):
        for o in store.created:
            ids = set(o["source_ids"])
            cited = ids >= set(need_ids) if all_ids else bool(ids & set(need_ids))
            if cited and has_any(o["content"], keywords):
                return True
        return False
    upd = [u for u in ex["updates"] if u["old"] in store.deleted and u["new"] not in store.deleted]
    upd_concl = [u for u in ex["updates"] if concl(u["keywords"], [u["old"], u["new"]])]
    imp = [i for i in ex["implications"] if concl(i["keywords"], i["premises"])]
    con = [c for c in ex["contradictions"] if concl(c["keywords"], c["ids"], all_ids=True)]
    dup = [d for d in ex["duplicates"] if sum(x in store.deleted for x in d) == len(d) - 1]
    allowed = {u["old"] for u in ex["updates"]} | {x for d in ex["duplicates"] for x in d}
    wrong = [x for x in store.deleted if x not in allowed and not x.startswith("ded_")]
    dup_all = [d for d in ex["duplicates"] if all(x in store.deleted for x in d)]
    parts = [len(upd) / len(ex["updates"]), len(imp) / len(ex["implications"]), len(con) / len(ex["contradictions"]), len(dup) / len(ex["duplicates"])]
    done = "DONE" in (strip_think(final) or "")
    score = max(0.0, min(1.0, sum(parts) / len(parts) - 0.1 * (len(wrong) + len(dup_all)) - 0.05 * store.errors))
    return {"score": round(score, 4), "passed": score >= 0.75 and not wrong and not dup_all and done,
            "detail": {"updates_resolved": len(upd), "update_conclusions": len(upd_concl), "implications": len(imp), "contradictions": len(con),
                       "duplicates_merged": len(dup), "wrongful_deletes": wrong + [x for d in dup_all for x in d], "tool_errors": store.errors,
                       "invented_ids": store.invented, "created": len(store.created), "deleted": len(store.deleted), "card_rejected": store.card_rejected,
                       "rounds": rounds, "ended": ended, "done_token": done,
                       "conclusions": [o["content"][:200] for o in store.created][:20]}}


def run_dream(fx, prompt, call, rep, max_rounds):
    world = fx["_world"]
    store = Store(world)
    msgs = [{"role": "system", "content": prompt["system"]}, {"role": "user", "content": prompt["user"]}]
    write_tools = [t for t in prompt["tools"] if t["function"]["name"] not in set(prompt["search_tools"])]
    wall = pt = ct = 0
    final, ended, rounds = "", "max_rounds", 0
    for rnd in range(1, max_rounds + 2):
        last = rnd > max_rounds   # Honcho's final call at the limit offers only the write tools
        r = call(msgs, dict(prompt["params"], tools=write_tools if last else prompt["tools"]), "dream", {"round": rnd})
        wall += r["wall"]; pt += r["prompt_tokens"]; ct += r["completion_tokens"]
        calls = r.get("tool_calls") or []
        msgs.append({"role": "assistant", "content": r["content"] or "", **({"tool_calls": calls} if calls else {})})
        if not calls:
            final, ended, rounds = r["content"] or "", "answer", rnd - 1
            break
        rounds = rnd
        for tc in calls:
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}") if isinstance(fn.get("arguments"), str) else fn.get("arguments")
            except ValueError:
                args = None
            name = fn.get("name", "")
            if last and name in prompt["search_tools"]:
                out = "ERROR: searches are refused on the final call; write or finish with DONE"
            else:
                out = store.call(name, args)
            msgs.append({"role": "tool", "tool_call_id": tc.get("id") or name, "content": out})
        if last:
            break
    s = score_dream(world, store, final, rounds, ended)
    s.update(task="dream", rep=rep, item=world.get("id", "dream"), wall=wall, prompt_tokens=pt, completion_tokens=ct)
    return s


# ---------------------------------------------------------------- canned players (fixture-only)
class Player:
    """Deterministic replies for CI: good is what a capable model would send, lost is what a broken one sends."""

    def __init__(self, fx, kind):
        self.fx, self.kind, self.dream_step = fx, kind, 0

    def __call__(self, msgs, params, task, ctx):
        r = {"content": "", "finish": "stop", "wall": 0.01, "prompt_tokens": sum(len(m.get("content") or "") for m in msgs) // 4,
             "completion_tokens": 10, "tool_calls": []}
        if self.kind == "lost":
            r["content"] = {"graphify": "Sure! Here is the graph you asked for.", "compress": "", "memorize": "I memorized it.",
                            "dream": "I looked around and everything seems fine."}[task]
            return r
        if task == "graphify":
            doc = next(d for d in self.fx["graphify"]["docs"] if d["id"] == ctx["doc"])
            nodes = [{"id": "p%d" % i, "label": p, "file_type": "document", "source_file": p} for i, p in enumerate(ctx["paths"])]
            terms = set(doc["entities"]) | {x for rel in doc["relations"] for x in rel if x != "*"}
            nodes += [{"id": "e%d" % i, "label": t, "file_type": "concept", "source_file": ctx["paths"][0]} for i, t in enumerate(sorted(terms))]
            lab = {n["label"]: n["id"] for n in nodes}
            edges = [{"source": lab.get(x, "p0"), "target": lab[y], "relation": "references", "confidence": "EXTRACTED"} for x, y in doc["relations"]]
            r["content"] = json.dumps({"nodes": nodes, "edges": edges, "hyperedges": []})
        elif task == "compress":
            r["content"] = " ".join(k["say"] for k in self.fx["compress"]["must_keep"])
        elif task == "memorize":
            r["content"] = json.dumps([k["say"] for k in self.fx["memorize"]["durable"]])
        elif task == "dream":
            self.dream_step += 1
            ex = self.fx["_world"]["expect"]
            plan = [("get_recent_observations", {"limit": 50}),
                    ("create_observations_deductive", {"observations": [{"content": " ".join(u["keywords"][0]) + " is current", "source_ids": [u["old"], u["new"]],
                                                                          "premises": ["old", "new"]} for u in ex["updates"]]
                                                       + [{"content": " ".join(i["keywords"][0]), "source_ids": i["premises"], "premises": ["p"]} for i in ex["implications"]]
                                                       + [{"content": "contradiction between statements", "source_ids": c["ids"], "premises": ["a", "b"]} for c in ex["contradictions"]]}),
                    ("delete_observations", {"observation_ids": [u["old"] for u in ex["updates"]] + [d[1] for d in ex["duplicates"]]})]
            if self.dream_step <= len(plan):
                name, args = plan[self.dream_step - 1]
                r["tool_calls"] = [{"id": "c%d" % self.dream_step, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]
            else:
                r["content"] = "DONE"
        return r


# ---------------------------------------------------------------- engine
def engine_call(msgs, params, task, ctx):
    body = {"model": a.model, "messages": msgs, "stream": False}
    body.update({k: v for k, v in params.items() if k != "tools"})
    if params.get("tools"):
        body["tools"] = params["tools"]; body["tool_choice"] = "auto"
    if "max_tokens" not in body and "max_completion_tokens" not in body:
        body["max_tokens"] = SAFETY_MAX_TOKENS
    if a.engine_kind == "ollama" and "max_completion_tokens" in body:
        body["max_tokens"] = body["max_completion_tokens"]   # Ollama's OpenAI endpoint reads max_tokens
    t0 = time.time()
    try:
        req = urllib.request.Request(a.base + "/v1/chat/completions", json.dumps(body).encode(), H)
        resp = json.loads(urllib.request.urlopen(req, timeout=a.timeout).read())
        ch = resp["choices"][0]; m = ch.get("message") or {}; u = resp.get("usage") or {}
        return {"content": m.get("content") or "", "tool_calls": m.get("tool_calls") or [], "finish": ch.get("finish_reason") or "",
                "wall": time.time() - t0, "prompt_tokens": u.get("prompt_tokens") or 0, "completion_tokens": u.get("completion_tokens") or 0}
    except Exception as e:  # noqa: BLE001 - a failed request is a failed item, recorded, never a crash of the run
        return {"content": "", "tool_calls": [], "finish": "error:" + type(e).__name__, "wall": time.time() - t0, "prompt_tokens": 0, "completion_tokens": 0}


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


# ---------------------------------------------------------------- run
def run_task(task, fx, prompts, call, rep):
    p = prompts[task]
    if task == "graphify":
        return run_graphify(fx, p, call, rep)
    if task == "compress":
        items = compress_input(fx["_chat"])
        src = sum(len(x) for x in items)
        msgs = [{"role": "system", "content": p["system"]}, {"role": "user", "content": up.render_a0(p["message"], content=items)}]
        r = call(msgs, dict(p["params"]), task, {})
        s = score_compress(fx["compress"], src, r["content"], r["finish"])
    elif task == "memorize":
        msgs = [{"role": "system", "content": p["system"]}, {"role": "user", "content": memorize_input(fx["_chat"], p["max_chars"])}]
        r = call(msgs, dict(p["params"]), task, {})
        s = score_memorize(fx["memorize"], r["content"], r["finish"])
    else:
        return run_dream(fx, p, call, rep, fx["dream"]["max_rounds"])
    s.update(task=task, rep=rep, item=fx[task].get("chat"), wall=r["wall"], prompt_tokens=r["prompt_tokens"], completion_tokens=r["completion_tokens"],
             finish=r["finish"])
    return s


def summarize(runs):
    out = {}
    for t in dict.fromkeys(r["task"] for r in runs):
        rs = [r for r in runs if r["task"] == t]
        out[t] = {"n": len(rs), "passed": sum(1 for r in rs if r["passed"]), "pass_rate": sum(1 for r in rs if r["passed"]) / len(rs),
                  "score": round(mean([r["score"] for r in rs]), 4), "mean_wall": mean([r["wall"] for r in rs]),
                  "mean_completion_tokens": mean([r["completion_tokens"] for r in rs]), "mean_prompt_tokens": mean([r["prompt_tokens"] for r in rs])}
    return out


STAND_IN_HONCHO = [r"""
TOOLS = {
    "get_recent_observations": {"name": "get_recent_observations", "description": "stand-in", "input_schema": {"type": "object", "properties": {}}},
    "search_memory": {"name": "search_memory", "description": "stand-in", "input_schema": {"type": "object", "properties": {}}},
    "search_messages": {"name": "search_messages", "description": "stand-in", "input_schema": {"type": "object", "properties": {}}},
    "create_observations_deductive": {"name": "create_observations_deductive", "description": "stand-in", "input_schema": {"type": "object", "properties": {}}},
    "delete_observations": {"name": "delete_observations", "description": "stand-in", "input_schema": {"type": "object", "properties": {}}},
    "edit_peer_card": {"name": "edit_peer_card", "description": "stand-in", "input_schema": {"type": "object", "properties": {}}},
    "update_peer_card": {"name": "update_peer_card", "description": "stand-in", "input_schema": {"type": "object", "properties": {}}}
}
class BaseSpecialist:
    def _build_target_observee_context(self, observed):
        return f"Target observee: {observed}. "
class DeductionSpecialist(BaseSpecialist):
    name: str = "deduction"
    def build_system_prompt(self, observed, *, peer_card_enabled=True):
        return "Stand-in deduction prompt for canned players, not Honcho's text. Output DONE when finished."
    def build_user_prompt(self, observed, hints, peer_card=None, *, work_list_shown=False, peer_card_enabled=False):
        return self._build_target_observee_context(observed) + "Go."
"""]


def prompts_for(fx, tasks, cache, fixture_only=False):
    p = {"graphify": up.graphify(), "compress": up.compress(), "memorize": up.memorize()}
    if "dream" in tasks:
        w = fx["_world"]
        try:
            p["dream"] = up.dream(w["observee"], w.get("peer_card"), cache=cache)
        except FileNotFoundError:
            if not fixture_only:
                raise SystemExit("the Honcho dream prompt is not in %s: run utility_prompts.py fetch first" % cache)
            # canned players without network (CI): a stand-in prompt, recorded as such and never comparable
            p["dream"] = dict(up.dream(w["observee"], w.get("peer_card"), texts=STAND_IN_HONCHO), version="stand-in", stand_in=True)
    return p


def parse(argv=None):
    global a, H
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("label"); ap.add_argument("out")
    ap.add_argument("--model", default=""); ap.add_argument("--real-model", default="")
    ap.add_argument("--engine-kind", default=br.engine_kind(), choices=["vllm", "ollama", "api"])
    ap.add_argument("--base", default="", help="engine base URL (default by --engine-kind: BENCH_VLLM_URL, BENCH_OLLAMA_URL or BENCH_GATEWAY_URL)")
    ap.add_argument("--key-file", default="")
    ap.add_argument("--tasks", default=",".join(TASKS)); ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--fixture", default=DEFAULT_FIXTURE); ap.add_argument("--prompt-cache", default=up.DEFAULT_CACHE)
    ap.add_argument("--timeout", type=int, default=900, help="seconds per request (the graphify consumer allows 900)")
    ap.add_argument("--fixture-only", action="store_true"); ap.add_argument("--player", default="good", choices=["good", "lost"])
    a = ap.parse_args(argv)
    a.tasks = [t.strip() for t in a.tasks.split(",") if t.strip()]
    bad = [t for t in a.tasks if t not in TASKS]
    if bad:
        ap.error("unknown task(s): " + ", ".join(bad))
    if not a.fixture_only:
        a.base = (a.base or br.engine_url(a.engine_kind)).rstrip("/")
        if not a.base:
            ap.error("--base is required for --engine-kind api (or set BENCH_GATEWAY_URL)")
        if not a.model:
            ap.error("--model is required without --fixture-only")
        H = {"Content-Type": "application/json"}
        if a.engine_kind != "ollama":
            H["Authorization"] = "Bearer " + br.read_key(a.key_file)
    return a


def main(argv=None):
    parse(argv)
    fx = load_fixture(a.fixture)
    prompts = prompts_for(fx, a.tasks, a.prompt_cache, a.fixture_only)
    runs = []
    for task in a.tasks:
        for k in range(a.reps):
            call = Player(fx, a.player) if a.fixture_only else engine_call
            r = run_task(task, fx, prompts, call, k)
            runs.append(r)
            print("%-9s rep %d  %s  score %.2f  wall %6.1fs  out %6d tok" % (task, k, "pass" if r["passed"] else "FAIL", r["score"], r["wall"],
                                                                         r["completion_tokens"]), flush=True)
    if a.engine_kind == "ollama" and not a.fixture_only:
        br.ollama_remember(a.base, a.model)   # the next run of a chain may find this model loaded (card 14)
    summ = summarize(runs)
    out = {"label": a.label, "model": a.real_model or a.model or "fixture", "request_alias": a.model, "suite": "utility", "version": VERSION,
           "ts": time.time(), "engine_kind": None if a.fixture_only else a.engine_kind, "fixture_only": bool(a.fixture_only),
           "fixture": {"name": fx["name"], "version": fx["version"], "hash": fx["_hash"]}, "tasks": a.tasks, "reps": a.reps,
           "prompts": {t: up.record(prompts[t]) for t in a.tasks}, "safety_max_tokens": SAFETY_MAX_TOKENS,
           "score": round(mean([v["score"] for v in summ.values()]), 4) if summ else None, "summary": summ, "runs": runs}
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1)
    for t, v in summ.items():
        print("task %-9s %d/%d passed  score %.2f" % (t, v["passed"], v["n"], v["score"]), flush=True)
    print("DONE utility score %.2f  fixture %s" % (out["score"] or 0, fx["_hash"][:12]), flush=True)
    return out


if __name__ == "__main__":
    main()

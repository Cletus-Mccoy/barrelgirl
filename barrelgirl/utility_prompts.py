#!/usr/bin/env python3
"""The production prompts of the utility test (barrelgirl card 40), pinned by version and hashed.

Each utility task sends the prompt its real consumer sends to a utility model; only the content it works on is synthetic.

  graphify   graphifyy 0.9.129, graphify/llm.py _EXTRACTION_SYSTEM (Apache-2.0): the semantic extraction system prompt. The user turn is
             the document parts wrapped the way graphify's _read_files wraps them. Vendored in fixtures/utility/prompts (see NOTICE).
  compress   Agent Zero v2.16, prompts/fw.topic_summary.sys.md and fw.topic_summary.msg.md (MIT): history compaction, sent by
             Topic.summarize_messages through call_utility_model. Vendored.
  memorize   Agent Zero v2.16, plugins/_memory/prompts/memory.memories_sum.sys.md (MIT): memory extraction that wants a JSON array,
             sent by the memorize_fragments extension at the end of a monologue. Vendored.
  dream      Honcho v3.8.0 (commit f7dafc6d), src/dreamer/specialists.py DeductionSpecialist and src/utils/agent_tools.py tools
             (AGPL-3.0). Honcho's licence does not allow copying its text into this repository, so the prompt is NOT vendored:
             `utility_prompts.py fetch` downloads the two source files at the pinned commit, checks their sha256 and renders the
             system prompt, the user prompt and the tool list into a cache directory. The renderer parses the source and evaluates
             only string building (constants, f-strings, concatenation, conditionals on known flags, calls of functions in the same
             files); it never executes the downloaded code.

Every prompt record carries source, version, url, licence and sha256 of the rendered text; the result file stores the hashes, and
the page compares only equal prompt hashes.

usage: utility_prompts.py fetch [--cache DIR]      download and render the Honcho dream prompt (needs network once)
       utility_prompts.py show [--cache DIR]       print the prompt records (sources and hashes) as JSON"""
import argparse, ast, hashlib, http.client, json, os, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PROMPT_DIR = os.path.join(HERE, "fixtures", "utility", "prompts")
DEFAULT_CACHE = os.environ.get("BENCH_PROMPT_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "barrelgirl", "prompts")

HONCHO = {"version": "v3.8.0", "commit": "f7dafc6d500beab434723a4d322f2fe72fec0409", "licence": "AGPL-3.0",
          "files": {"src/dreamer/specialists.py": "1c0dcad3337e26c0a1e62141e5c18ce78538e419532613173ddb8eb37f16ef68",
                    "src/utils/agent_tools.py": "2f796c1ab351987f0bb654233bc290660b94335c4a949bfa2237ae9950cff0c9"},
          "raw": "https://raw.githubusercontent.com/plastic-labs/honcho/{commit}/{path}"}
# Honcho's deduction specialist in a default deployment: peer card on (no workspace configuration that turns it off), working
# memory brief, budget and notes off (their defaults), no custom instructions. The tools the specialist gets with the peer card on.
DREAM_TOOLS = ["get_recent_observations", "search_memory", "search_messages", "create_observations_deductive", "delete_observations",
               "edit_peer_card", "update_peer_card"]
DREAM_SEARCH_TOOLS = {"get_recent_observations", "search_memory", "search_messages"}


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(name):
    with open(os.path.join(PROMPT_DIR, name), encoding="utf-8") as f:
        return f.read()


def graphify():
    s = _read("graphify.system.txt")
    return {"task": "graphify", "source": "graphifyy graphify/llm.py _EXTRACTION_SYSTEM", "version": "0.9.129", "licence": "Apache-2.0",
            "url": "https://pypi.org/project/graphifyy/0.9.129/", "system": s,
            # what graphify sends on its OpenAI-compatible path (_call_openai_compat): temperature 0, max_completion_tokens 16384
            "params": {"temperature": 0, "max_completion_tokens": 16384}, "sha256": sha(s)}


def compress():
    s, m = _read("a0.topic_summary.sys.md"), _read("a0.topic_summary.msg.md")
    return {"task": "compress", "source": "agent-zero prompts/fw.topic_summary.sys.md + fw.topic_summary.msg.md (helpers/history.py Topic.summarize_messages)",
            "version": "v2.16", "licence": "MIT", "url": "https://github.com/agent0ai/agent-zero/tree/v2.16/prompts", "system": s, "message": m,
            "params": {}, "sha256": sha(s + "\0" + m)}   # Agent Zero's utility preset sends no sampling parameters


def memorize():
    s = _read("a0.memories_sum.sys.md")
    return {"task": "memorize", "source": "agent-zero plugins/_memory/prompts/memory.memories_sum.sys.md (monologue_end/_50_memorize_fragments.py)",
            "version": "v2.16", "licence": "MIT", "url": "https://github.com/agent0ai/agent-zero/tree/v2.16/plugins/_memory/prompts", "system": s,
            "params": {}, "max_chars": 80000, "sha256": sha(s)}


def render_a0(template, **kw):
    """Agent Zero's replace_placeholders_text: {{name}} becomes str(value)."""
    for k, v in kw.items():
        template = template.replace("{{%s}}" % k, str(v))
    return template


# ---------------------------------------------------------------- the Honcho renderer (parses, never executes)
class Unsupported(Exception):
    pass


class Source:
    """Top-level functions, classes and constants of one or more parsed Python files."""

    def __init__(self, texts):
        self.funcs, self.consts, self.classes = {}, {}, {}
        for text in texts:
            for n in ast.parse(text).body:
                if isinstance(n, ast.FunctionDef):
                    self.funcs[n.name] = n
                elif isinstance(n, ast.ClassDef):
                    self.classes[n.name] = n
                elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                    self.consts[n.targets[0].id] = n.value
                elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
                    self.consts[n.target.id] = n.value
        self._cache = {}

    def const(self, name):
        if name not in self._cache:
            if name not in self.consts:
                raise Unsupported("unknown name " + name)
            self._cache[name] = self.ev(self.consts[name], {})
        return self._cache[name]

    def method(self, cls, name):
        for n in self.classes[cls].body:
            if isinstance(n, ast.FunctionDef) and n.name == name:
                return n
        base = self.classes[cls].bases[0].id if self.classes[cls].bases else None
        if base in self.classes:
            return self.method(base, name)
        raise Unsupported("no method %s.%s" % (cls, name))

    def class_attrs(self, cls):
        out = {}
        c = self.classes[cls]
        if c.bases and getattr(c.bases[0], "id", None) in self.classes:
            out.update(self.class_attrs(c.bases[0].id))
        for n in c.body:
            if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
                out[n.target.id] = self.ev(n.value, {})
            elif isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
                out[n.targets[0].id] = self.ev(n.value, {})
        out["__class__"] = cls
        return out

    def call(self, fn, args, kwargs, self_obj=None):
        env = {}
        params = [a.arg for a in fn.args.args]
        if params and params[0] == "self":
            env["self"] = self_obj; params = params[1:]
        defaults = fn.args.defaults
        for p, d in zip(params[len(params) - len(defaults):], defaults):
            env[p] = self.ev(d, {})
        for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults):
            if d is not None:
                env[a.arg] = self.ev(d, {})
        env.update(zip(params, args)); env.update(kwargs)
        return self.run(fn.body, env)

    def run(self, body, env):
        for st in body:
            if isinstance(st, ast.Expr):
                continue   # docstrings
            if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                env[st.targets[0].id] = self.ev(st.value, env); continue
            if isinstance(st, ast.If):
                r = self.run(st.body if self.ev(st.test, env) else st.orelse, env)
                if r is not _NONE:
                    return r
                continue
            if isinstance(st, ast.Return):
                return self.ev(st.value, env)
            raise Unsupported("statement " + type(st).__name__)
        return _NONE

    def ev(self, n, env):
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.JoinedStr):
            out = []
            for v in n.values:
                if isinstance(v, ast.Constant):
                    out.append(v.value)
                else:
                    if v.format_spec is not None or v.conversion not in (-1, None):
                        raise Unsupported("format spec")
                    out.append(str(self.ev(v.value, env)))
            return "".join(out)
        if isinstance(n, ast.Name):
            if n.id in env:
                return env[n.id]
            if n.id in ("True", "False", "None"):
                return {"True": True, "False": False, "None": None}[n.id]
            return self.const(n.id)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self":
            return env["self"][n.attr]
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            return self.ev(n.left, env) + self.ev(n.right, env)
        if isinstance(n, ast.IfExp):
            return self.ev(n.body, env) if self.ev(n.test, env) else self.ev(n.orelse, env)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return not self.ev(n.operand, env)
        if isinstance(n, ast.BoolOp):
            vals = [self.ev(v, env) for v in n.values]
            return all(vals) if isinstance(n.op, ast.And) else any(vals)
        if isinstance(n, ast.Dict):
            return {self.ev(k, env): self.ev(v, env) for k, v in zip(n.keys, n.values)}
        if isinstance(n, (ast.List, ast.Tuple)):
            vals = [self.ev(e, env) for e in n.elts]
            return vals if isinstance(n, ast.List) else tuple(vals)
        if isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant):
            return self.ev(n.value, env)[n.slice.value]
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Attribute) and f.attr == "join" and isinstance(f.value, ast.Constant) and len(n.args) == 1 \
                    and isinstance(n.args[0], ast.GeneratorExp):
                return f.value.value.join(self._gen(n.args[0], env))
            args = [self.ev(a, env) for a in n.args]
            kwargs = {k.arg: self.ev(k.value, env) for k in n.keywords}
            if isinstance(f, ast.Name) and f.id == "len":
                return len(args[0])
            if isinstance(f, ast.Name) and f.id in self.funcs:
                return self.call(self.funcs[f.id], args, kwargs)
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "self":
                return self.call(self.method(env["self"]["__class__"], f.attr), args, kwargs, env["self"])
            raise Unsupported("call " + ast.dump(f)[:80])
        raise Unsupported("expression " + type(n).__name__)

    def _gen(self, g, env):
        if len(g.generators) != 1 or g.generators[0].ifs or not isinstance(g.generators[0].target, ast.Name):
            raise Unsupported("generator")
        c = g.generators[0]
        return [str(self.ev(g.elt, dict(env, **{c.target.id: x}))) for x in self.ev(c.iter, env)]


_NONE = object()


def render_dream(texts, observed, peer_card=None):
    """System prompt, user prompt and OpenAI-style tools of Honcho's deduction specialist, from the parsed source texts."""
    src = Source(texts)
    me = src.class_attrs("DeductionSpecialist")
    system = src.call(src.method("DeductionSpecialist", "build_system_prompt"), [observed], {"peer_card_enabled": True}, me)
    user = src.call(src.method("DeductionSpecialist", "build_user_prompt"), [observed, None],
                    {"peer_card": peer_card, "work_list_shown": False, "peer_card_enabled": True}, me)
    tools_all = src.const("TOOLS")
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
             for t in (tools_all[k] for k in DREAM_TOOLS)]
    return system, user, tools


def _download(path, digest, local):
    """One pinned Honcho file into the cache. Checked before it is stored and moved in place whole, so a stopped download leaves nothing."""
    url = HONCHO["raw"].format(commit=HONCHO["commit"], path=path)
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
    except (OSError, http.client.HTTPException) as e:   # URLError and timeouts are OSError; a cut off answer is an HTTPException
        raise SystemExit("cannot download the Honcho dream prompt (%s at %s): %s" % (path, HONCHO["commit"][:8], e))
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit("sha256 mismatch for %s: refusing the download" % path)
    os.makedirs(os.path.dirname(local), exist_ok=True)
    with open(local + ".part", "wb") as f:
        f.write(data)
    os.replace(local + ".part", local)


def honcho_texts(cache=DEFAULT_CACHE, download=False):
    """The pinned Honcho source files from the cache. download=True fetches a missing file and replaces a damaged one."""
    texts = []
    for path, digest in HONCHO["files"].items():
        local = os.path.join(cache, "honcho-" + HONCHO["version"], path)
        for last in (not download, True):
            data = None
            if os.path.exists(local):
                with open(local, "rb") as f:
                    data = f.read()
            if data is not None and hashlib.sha256(data).hexdigest() == digest:
                break
            if last:
                if data is None:
                    raise FileNotFoundError(local)
                raise SystemExit("sha256 mismatch for cached %s: run utility_prompts.py fetch to replace it" % local)
            _download(path, digest, local)
        texts.append(data.decode("utf-8"))
    return texts


def dream(observed, peer_card=None, cache=DEFAULT_CACHE, texts=None):
    texts = texts if texts is not None else honcho_texts(cache)
    system, user, tools = render_dream(texts, observed, peer_card)
    h = sha(system + "\0" + json.dumps(tools, sort_keys=True))   # the user prompt carries the fixture's peer card: hashed with the fixture
    return {"task": "dream", "source": "honcho src/dreamer/specialists.py DeductionSpecialist + src/utils/agent_tools.py TOOLS",
            "version": HONCHO["version"] + " (" + HONCHO["commit"][:8] + ")", "licence": HONCHO["licence"],
            "url": "https://github.com/plastic-labs/honcho/tree/" + HONCHO["commit"], "system": system, "user": user, "tools": tools,
            "search_tools": sorted(DREAM_SEARCH_TOOLS), "params": {"max_tokens": 8192}, "sha256": h}


def record(p):
    return {k: p[k] for k in ("task", "source", "version", "licence", "url", "sha256", "params")}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["fetch", "show"])
    ap.add_argument("--cache", default=DEFAULT_CACHE)
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        honcho_texts(a.cache, download=True)
    recs = [record(graphify()), record(compress()), record(memorize())]
    try:
        recs.append(record(dream("observee", cache=a.cache)))
    except FileNotFoundError:
        recs.append({"task": "dream", "missing": "run utility_prompts.py fetch first"})
    print(json.dumps(recs, indent=1))


if __name__ == "__main__":
    main()

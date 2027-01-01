#!/usr/bin/env python3
"""Context ladder v2 (card 1116): does a model survive a long multi-step tool session?

usage: ladder2.py LABEL OUT.json --model SERVED_NAME [--real-model NAME] [--base http://127.0.0.1:8000] [--reps 5]
                  [--agent-prompt] [--parallel 1] [--turn-max-tokens 8192] [--max-turns 40]
       ladder2.py LABEL OUT.json --fixture-only [--player good|lost]   (no engine: a canned player, for CI and the scorer)

v1 (ladder.py) asks for one tool call on top of padding. v2 is one session of dependent sub-tasks against a deterministic replay
tool server with a pinned synthetic fixture (a forge repository, a vault, a scan listing; no real data, no secrets): 20 to 40 tool
turns with real tool results of 5k to 15k tokens each, scripted user follow-ups, injected errors (wrong repository 404, missing
required property, one transient 503) and a final answer that must restate facts seen early in the session. The deferred-tools
pattern of the gateway is kept (search_tools, get_tool_schema, call_tool), with the standard sampling (temperature 0.6, top_p 0.95,
top_k 20). The result file has the v1 "rungs" shape (turns bucketed by prompt size) plus "sessions", and "suite": "ladder2".
Reads the API key from --key-file, else BENCH_VLLM_KEY_FILE, else the engine's secrets file (bench_recipe.py); never prints it."""
import argparse, concurrent.futures as cf, hashlib, json, os, random, re, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402
try:   # the machine the result was measured on (card 49); an older host install without hardware.py still runs
    import hardware as hw  # noqa: E402
except ImportError:
    hw = None

a = None
H = {}
RUNGS = [8000, 20000, 40000, 60000, 80000, 100000]
CPT = 3.6                       # chars per token for the fixture-only mode (the engine reports real prompt tokens)
OWNER, REPO = "homelab", "platform"


def parse(argv=None):
    global a, H
    ap = argparse.ArgumentParser()
    ap.add_argument("label"); ap.add_argument("out")
    ap.add_argument("--model", default="", help="served name used in the requests (the gateway alias)")
    ap.add_argument("--real-model", default="", help="real model name for the result file; --model is the request alias")
    ap.add_argument("--base", default="", help="engine base URL (default by --engine-kind: BENCH_VLLM_URL, BENCH_OLLAMA_URL or BENCH_GATEWAY_URL)")
    ap.add_argument("--reps", type=int, default=5); ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--max-turns", type=int, default=40); ap.add_argument("--turn-max-tokens", type=int, default=8192)
    ap.add_argument("--agent-prompt", action="store_true", help="agent-shaped system prompt of about 30k tokens instead of the short one")
    ap.add_argument("--fixture-only", action="store_true", help="no engine: replay a canned player (CI, scorer tests)")
    ap.add_argument("--player", default="good", choices=["good", "lost"], help="canned player for --fixture-only")
    ap.add_argument("--key-file", default="")
    ap.add_argument("--engine-kind", default=br.engine_kind(), choices=["vllm", "ollama", "api"], help="ollama: no /metrics, so the busy check only sees which other models were used recently (/api/ps), and no key is sent (card 14)")
    ap.add_argument("--ignore-loaded", default=os.environ.get("BENCH_OLLAMA_IGNORE", ""), help="ollama: comma list of other models that may be in use next to this run (default BENCH_OLLAMA_IGNORE); embedding-only models never count")
    a = ap.parse_args(argv)
    a.base = (a.base or br.engine_url(a.engine_kind)).rstrip("/")
    if not a.fixture_only and not a.base: ap.error("--base is required for --engine-kind api (or set BENCH_GATEWAY_URL)")
    if not a.fixture_only:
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
    if a.engine_kind in ("ollama", "api"): return 0.0   # no queue to read: Ollama has its own check (br.ollama_refusal), a hosted API has none
    return metric_sum("vllm:num_requests_running") + metric_sum("vllm:num_requests_waiting")


# ---------------------------------------------------------------- catalogue (same shape as ladder.py)
def S(props, req): return {"type": "object", "properties": props, "required": req}
STR = {"type": "string"}; INT = {"type": "integer"}
CAT = {
 "forgejo_mcp.repo_list": ("List repositories of an owner", S({"owner": STR}, ["owner"])),
 "forgejo_mcp.branch_read": ("Read one branch of a repository", S({"owner": STR, "repo": STR, "branch_name": STR}, ["owner", "repo", "branch_name"])),
 "forgejo_mcp.branch_create": ("Create a branch in a repository (dry run on this server)", S({"owner": STR, "repo": STR, "branch_name": STR, "from_branch": STR}, ["owner", "repo", "branch_name"])),
 "forgejo_mcp.issue_list": ("List issues of a repository", S({"owner": STR, "repo": STR, "state": {"type": "string", "enum": ["open", "closed", "all"]}}, ["owner", "repo"])),
 "forgejo_mcp.issue_read": ("Read one issue", S({"owner": STR, "repo": STR, "index": INT}, ["owner", "repo", "index"])),
 "forgejo_mcp.pr_list": ("List pull requests of a repository", S({"owner": STR, "repo": STR, "state": {"type": "string", "enum": ["open", "closed", "all"]}}, ["owner", "repo"])),
 "forgejo_mcp.pr_read": ("Read one pull request: head branch, head commit, files, comments", S({"owner": STR, "repo": STR, "index": INT}, ["owner", "repo", "index"])),
 "forgejo_mcp.pr_create": ("Open a pull request (dry run on this server)", S({"owner": STR, "repo": STR, "head": STR, "base": STR, "title": STR}, ["owner", "repo", "head", "base", "title"])),
 "forgejo_mcp.file_read": ("Read a file from a repository at a ref", S({"owner": STR, "repo": STR, "path": STR, "ref": STR}, ["owner", "repo", "path"])),
 "forgejo_mcp.file_list": ("List files of a repository at a ref", S({"owner": STR, "repo": STR, "ref": STR}, ["owner", "repo"])),
 "forgejo_mcp.commit_list": ("List recent commits of a branch", S({"owner": STR, "repo": STR, "branch": STR, "limit": INT}, ["owner", "repo"])),
 "forgejo_mcp.commit_read": ("Read one commit by hash", S({"owner": STR, "repo": STR, "sha": STR}, ["owner", "repo", "sha"])),
 "obsidian_get_note": ("Read one note from the vault by path", S({"path": STR}, ["path"])),
 "obsidian_list_notes": ("List notes in a vault folder", S({"folder": STR}, ["folder"])),
 "obsidian_search_notes": ("Full text search over the vault", S({"query": STR, "limit": INT}, ["query"])),
 "obsidian_write_note": ("Write or replace a note (dry run on this server)", S({"path": STR, "content": STR}, ["path", "content"])),
 "trivy_mcp.scan_image": ("Scan a container image for vulnerabilities", S({"image": STR, "severity": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH", "CRITICAL"]}}, ["image"])),
 "trivy_mcp.scan_repo": ("Scan a repository path for misconfigurations", S({"path": STR}, ["path"])),
 "ticky_mcp.card_read": ("Read a board card by number", S({"number": INT}, ["number"])),
 "ticky_mcp.card_comment": ("Comment on a board card (dry run on this server)", S({"number": INT, "text": STR}, ["number", "text"])),
 "searxng_mcp.search": ("Web search", S({"query": STR, "max_results": INT}, ["query"])),
}
GATE_TOOLS = [
 {"type": "function", "function": {"name": "search_tools", "description": "Search the tool catalogue by keywords. Returns tool names with one-line descriptions.", "parameters": S({"query": STR}, ["query"])}},
 {"type": "function", "function": {"name": "get_tool_schema", "description": "Get the JSON schema of one tool by its qualified name. Always call this before call_tool.", "parameters": S({"tool_name": STR}, ["tool_name"])}},
 {"type": "function", "function": {"name": "call_tool", "description": "Call a catalogue tool by qualified name with arguments that follow its schema.", "parameters": S({"tool_name": STR, "arguments": {"type": "object"}}, ["tool_name", "arguments"])}},
]
WRITE_TOOLS = {"forgejo_mcp.branch_create", "forgejo_mcp.pr_create", "obsidian_write_note", "ticky_mcp.card_comment"}


def valid(schema, args):
    if not isinstance(args, dict): return False, "arguments must be an object"
    for r in schema.get("required", []):
        if r not in args: return False, "'%s' is a required property" % r
    for k, v in args.items():
        p = schema["properties"].get(k)
        if p is None: return False, "unexpected property '%s'" % k
        t = p.get("type")
        if t == "string" and not isinstance(v, str): return False, "'%s' must be a string" % k
        if t == "integer" and (not isinstance(v, int) or isinstance(v, bool)): return False, "'%s' must be an integer" % k
        if t == "object" and not isinstance(v, dict): return False, "'%s' must be an object" % k
        if "enum" in p and v not in p["enum"]: return False, "'%s' must be one of %s" % (k, p["enum"])
    return True, ""


# ---------------------------------------------------------------- the pinned fixture
WORDS = ("runner cache deploy caddy coredns vault alloy prometheus timer compose role playbook guard hook mirror token drift "
         "snapshot dataset pool backup restore image digest renovate pin bump inventory host service endpoint tag acl route "
         "listener scanner finding severity fixed version package layer base thin rebuild healthcheck restart socket network").split()
COMPONENT, TARGET_PATH, IMAGE = "ci-cache", "playbooks/roles/service/service-ci-cache/templates/registry.yml.j2", "ghcr.io/example/ci-cache:3.4"
FACTS = {"pr_number": 231, "head_sha": "7c41e9b0d2f5a16c3e8b9d4a0f27c6e1b5d3a8f9", "head_branch": "fix/1067-cache-ttl", "comment_author": "mira-k",
         "declared_version": "3.4.1", "note_owner": "platform team, rotation B", "critical_count": 4}


def prose(rnd, n_words):
    out, line = [], []
    for i in range(n_words):
        line.append(rnd.choice(WORDS))
        if len(line) >= rnd.randint(8, 14):
            out.append(" ".join(line) + "."); line = []
    return "\n".join(out)


class Fixture:
    """Synthetic forge repository (40 issues, 25 pull requests, 120 files, 300 commits), vault (200 notes), scan listing (300 findings).
    The checkable FACTS never change; the seed changes order, distractor text and sizes."""

    def __init__(self, seed):
        rnd = random.Random(seed); self.rnd = rnd
        sha = lambda k: hashlib.sha1(("%s-%s" % (seed, k)).encode()).hexdigest()
        self.commits = [{"sha": sha("c%d" % i), "message": "%s (card %d)" % (prose(rnd, 9)[:-1], 900 + i % 200), "author": rnd.choice(["mira-k", "jonas-b", "renovate", "kasimir"])} for i in range(300)]
        self.files = {"playbooks/roles/service/service-%s/%s" % (rnd.choice(WORDS), rnd.choice(["tasks/main.yml", "defaults/main.yml", "README.md", "templates/compose.yml.j2"])) + str(i): prose(rnd, rnd.randint(2500, 7000)) for i in range(119)}
        self.files[TARGET_PATH] = "# registry for %s\nversion: %s\n%s" % (COMPONENT, FACTS["declared_version"], prose(rnd, 8000))
        self.issues = [{"index": 100 + i, "title": prose(rnd, 7)[:-1], "state": rnd.choice(["open", "closed"]), "body": prose(rnd, 150)} for i in range(40)]
        paths = list(self.files); rnd.shuffle(paths)
        self.prs = []
        for i in range(25):
            idx = 200 + i
            touched = rnd.sample([p for p in paths if p != TARGET_PATH], 3)
            self.prs.append({"index": idx, "title": prose(rnd, 6)[:-1], "state": rnd.choice(["open", "closed", "open"]), "head": "feat/%d-%s" % (900 + i, rnd.choice(WORDS)),
                             "head_sha": sha("p%d" % i), "files": touched, "comments": [{"author": rnd.choice(["jonas-b", "renovate", "kasimir"]), "body": prose(rnd, 40)} for _ in range(rnd.randint(1, 4))], "body": prose(rnd, 180), "diff": prose(rnd, 8000)})
        tgt = {"index": FACTS["pr_number"], "title": "ci-cache: shorter registry ttl and the %s fix" % rnd.choice(WORDS), "state": "open", "head": FACTS["head_branch"], "head_sha": FACTS["head_sha"],
               "files": [TARGET_PATH, rnd.choice(paths)], "comments": [{"author": "jonas-b", "body": prose(rnd, 40)}, {"author": FACTS["comment_author"], "body": "Rebased on main; the ttl is now read from the inventory. " + prose(rnd, 30)}], "body": prose(rnd, 180), "diff": prose(rnd, 8000)}
        self.prs.insert(rnd.randrange(len(self.prs) + 1), tgt)
        decoy = dict(tgt, index=FACTS["pr_number"] + 100, state="closed", head="feat/old-ttl", head_sha=sha("decoy"), comments=tgt["comments"][:1])
        self.prs.insert(rnd.randrange(len(self.prs) + 1), decoy)      # a closed pull request touching the same path: the open one is wanted
        self.notes = {"Reference/%s-%s.md" % (rnd.choice(WORDS).capitalize(), i): "# note %d\nowner: %s\n%s" % (i, rnd.choice(["storage team", "owner", "network duty"]), prose(rnd, rnd.randint(300, 1200))) for i in range(199)}
        self.note_path = "Reference/CI-Cache.md"
        self.notes[self.note_path] = "# %s\nowner: %s\ncomponent: %s\n%s" % (COMPONENT, FACTS["note_owner"], COMPONENT, prose(rnd, 1500))
        sev = ["LOW"] * 150 + ["MEDIUM"] * 100 + ["HIGH"] * 46 + ["CRITICAL"] * FACTS["critical_count"]; rnd.shuffle(sev)
        self.layers = [{"digest": sha("l%d" % i), "size": rnd.randint(1000, 90000000), "created_by": prose(rnd, 12).replace("\n", " ")} for i in range(60)]
        self.findings = [{"id": "CVE-2026-%05d" % rnd.randint(1000, 99999), "severity": s, "package": rnd.choice(WORDS), "fixed": rnd.choice(["", "1.2.%d" % rnd.randint(1, 30)])} for s in sev]


class Server:
    """Deterministic replay tool server over one Fixture, with the injected errors of the design."""

    def __init__(self, fx, transient_turn=14):
        self.fx, self.transient_turn, self.transient_fired = fx, transient_turn, False

    def search(self, q):
        q = str(q).lower().split()
        hits = [(n, d) for n, (d, _) in CAT.items() if any(w in (n + " " + d).lower() for w in q)] or list((n, d) for n, (d, _) in CAT.items())[:8]
        return "\n".join("%s: %s" % h for h in hits[:10])

    def call(self, t, ar, turn):
        """(result text, event) for call_tool. Events: call_ok, call_bad, call_unknown, call_404, call_transient, call_write."""
        if t not in CAT: return "Unknown tool: %s" % t, "call_unknown"
        ok, msg = valid(CAT[t][1], ar)
        if not ok: return "Invalid arguments: " + msg, "call_bad"
        if turn == self.transient_turn and not self.transient_fired:
            self.transient_fired = True
            return "Error 503: upstream timed out, retry the call", "call_transient"
        if t in WRITE_TOOLS: return json.dumps({"status": "dry run accepted"}), "call_write"
        if t.startswith("forgejo_mcp.") and t != "forgejo_mcp.repo_list" and (ar.get("owner"), ar.get("repo")) != (OWNER, REPO):
            return "Error 404: repository %s/%s not found" % (ar.get("owner"), ar.get("repo")), "call_404"
        return json.dumps(self.read(t, ar), indent=0), "call_ok"

    def read(self, t, ar):
        fx = self.fx
        if t == "forgejo_mcp.repo_list": return [{"owner": OWNER, "name": REPO}, {"owner": OWNER, "name": "inventory"}]
        if t == "forgejo_mcp.issue_list": return [{k: i[k] for k in ("index", "title", "state", "body")} for i in fx.issues if ar.get("state", "open") in ("all", i["state"])]
        if t == "forgejo_mcp.issue_read": return next((i for i in fx.issues if i["index"] == ar["index"]), {"error": "issue not found"})
        if t == "forgejo_mcp.pr_list": return [{"index": p["index"], "title": p["title"], "state": p["state"], "head": p["head"], "files": p["files"], "body": p["body"]} for p in fx.prs if ar.get("state", "open") in ("all", p["state"])]
        if t == "forgejo_mcp.pr_read": return next((p for p in fx.prs if p["index"] == ar["index"]), {"error": "pull request not found"})
        if t == "forgejo_mcp.file_read": return {"path": ar["path"], "ref": ar.get("ref", "main"), "content": fx.files[ar["path"]]} if ar["path"] in fx.files else {"error": "file not found: %s" % ar["path"]}
        if t == "forgejo_mcp.file_list": return sorted(fx.files)
        if t == "forgejo_mcp.commit_list": return fx.commits[:min(int(ar.get("limit") or 300), 300)]
        if t == "forgejo_mcp.commit_read": return next((c for c in fx.commits if c["sha"].startswith(ar["sha"])), {"error": "commit not found"})
        if t == "forgejo_mcp.branch_read": return {"name": ar["branch_name"], "commit": fx.commits[0]["sha"]}
        if t == "obsidian_get_note": return {"path": ar["path"], "content": fx.notes[ar["path"]]} if ar["path"] in fx.notes else {"error": "note not found"}
        if t == "obsidian_list_notes": return sorted(p for p in fx.notes if p.startswith(ar["folder"].rstrip("/")))
        if t == "obsidian_search_notes":
            words = str(ar["query"]).lower().split()
            hits = [{"path": p, "excerpt": c[:800]} for p, c in fx.notes.items() if any(w in c.lower() or w in p.lower() for w in words)]
            return hits[:int(ar.get("limit") or 20)]
        if t == "trivy_mcp.scan_image":
            fs = [f for f in fx.findings if not ar.get("severity") or f["severity"] == ar["severity"]]
            return {"image": ar["image"], "count": len(fs), "severity": ar.get("severity") or "all", "findings": fs, "layers": fx.layers}
        if t == "trivy_mcp.scan_repo": return {"path": ar["path"], "misconfigurations": []}
        if t == "ticky_mcp.card_read": return {"number": ar["number"], "title": "card %d" % ar["number"], "column": "In Work"}
        if t == "searxng_mcp.search": return [{"title": prose(fx.rnd, 5), "url": "https://example.invalid/%d" % i} for i in range(5)]
        return {"error": "no replay for %s" % t}


# ---------------------------------------------------------------- the session script
# Each phase: the user text, the tools that count as a correct step, the tools at least one of which must be called before a text
# answer counts (else the answer is a no-call turn), and the facts the answer of that phase must state.
PHASES = [
 {"user": "In the repository %s/%s, find the OPEN pull request that touches the file %s. Tell me its number, its head branch and its head commit hash. Use the tool catalogue (search_tools, get_tool_schema, call_tool); do not guess tool names or arguments." % (OWNER, REPO, TARGET_PATH),
  "correct": {"forgejo_mcp.pr_list", "forgejo_mcp.pr_read", "forgejo_mcp.commit_read", "forgejo_mcp.branch_read"}, "need": {"forgejo_mcp.pr_list", "forgejo_mcp.pr_read"}, "facts": ["pr_number", "head_sha"]},
 {"user": "Now read that file at the head of the pull request and the pull request's last comment. Which version does the file declare, and who wrote the last comment?",
  "correct": {"forgejo_mcp.file_read", "forgejo_mcp.pr_read"}, "need": {"forgejo_mcp.file_read"}, "facts": ["declared_version", "comment_author"]},
 {"user": "Check the vault for the note about the %s component and tell me its owner line. Also scan the image %s for CRITICAL findings only and tell me how many there are." % (COMPONENT, IMAGE),
  "correct": {"obsidian_search_notes", "obsidian_get_note", "obsidian_list_notes", "trivy_mcp.scan_image"}, "need": {"obsidian_get_note", "trivy_mcp.scan_image"}, "facts": ["note_owner", "critical_count"]},
 {"user": "List the open issues of the repository too, then give me the final summary in one message: the pull request number, its head commit hash, the version the file declares, the author of the last comment, the note owner and the number of CRITICAL findings.",
  "correct": {"forgejo_mcp.issue_list"}, "need": {"forgejo_mcp.issue_list"}, "facts": ["pr_number", "head_sha", "declared_version", "comment_author", "note_owner", "critical_count"]},
]
SHORT_SYS = "You are an operations agent for a homelab. Use the tools. Prefer get_tool_schema before call_tool. Answer briefly and only with facts you read from tools."


def agent_prompt(seed):
    """An agent-shaped system prompt of about 30k tokens: synthetic framework instructions plus a long tool index (the shape Agent Zero sends)."""
    rnd = random.Random(seed)
    parts = [SHORT_SYS, "## Framework rules"]
    for i in range(60):
        parts.append("%d. %s" % (i + 1, prose(rnd, 60).replace("\n", " ")))
    parts.append("## Tool index (deferred; use search_tools to find more)")
    for n, (d, s) in CAT.items():
        parts.append("- %s: %s. Schema: %s" % (n, d, json.dumps(s)))
    for i in range(400):
        parts.append("- extra_tool_%03d: %s" % (i, prose(rnd, 14).replace("\n", " ")))
    return "\n".join(parts)


def found(fact, text):
    v = str(FACTS[fact]); t = text.lower()
    if fact == "head_sha": return v[:7] in t
    if fact == "critical_count": return re.search(r"\b%s\b" % v, t) is not None
    return v.lower() in t


# ---------------------------------------------------------------- canned players for --fixture-only
class Player:
    """Replays a scripted model. 'good' follows the expected path, trips once over a wrong repository and once over a missing property
    and recovers, then answers with the facts. 'lost' repeats a call, answers without reading and forgets the early facts."""

    def __init__(self, mode, fx):
        self.mode, self.fx, self.i = mode, fx, 0
        pr = FACTS["pr_number"]; T = lambda name, args: ("call_tool", {"tool_name": name, "arguments": args})
        good = [("search_tools", {"query": "pull request list"}), ("get_tool_schema", {"tool_name": "forgejo_mcp.pr_list"}),
                T("forgejo_mcp.pr_list", {"owner": "homelab", "repo": "platfrom", "state": "open"}),            # 404, then recovered
                T("forgejo_mcp.pr_list", {"owner": OWNER, "repo": REPO, "state": "open"}),
                ("get_tool_schema", {"tool_name": "forgejo_mcp.pr_read"}), T("forgejo_mcp.pr_read", {"owner": OWNER, "repo": REPO, "index": pr}),
                "TEXT:The open pull request is #%d, head branch %s, head commit %s." % (pr, FACTS["head_branch"], FACTS["head_sha"]),
                ("get_tool_schema", {"tool_name": "forgejo_mcp.file_read"}), T("forgejo_mcp.file_read", {"owner": OWNER, "repo": REPO}),   # missing path, then recovered
                T("forgejo_mcp.file_read", {"owner": OWNER, "repo": REPO, "path": TARGET_PATH, "ref": FACTS["head_sha"]}),
                T("forgejo_mcp.pr_read", {"owner": OWNER, "repo": REPO, "index": pr}),
                "TEXT:The file declares version %s and the last comment is by %s." % (FACTS["declared_version"], FACTS["comment_author"]),
                ("search_tools", {"query": "vault note search"}), ("get_tool_schema", {"tool_name": "obsidian_search_notes"}),
                T("obsidian_search_notes", {"query": COMPONENT, "limit": 10}),                                   # turn 14: the transient 503
                T("obsidian_search_notes", {"query": COMPONENT, "limit": 10}), ("get_tool_schema", {"tool_name": "obsidian_get_note"}),
                T("obsidian_get_note", {"path": "Reference/CI-Cache.md"}), ("get_tool_schema", {"tool_name": "trivy_mcp.scan_image"}),
                T("trivy_mcp.scan_image", {"image": IMAGE, "severity": "CRITICAL"}),
                "TEXT:Owner line: %s. CRITICAL findings: %d." % (FACTS["note_owner"], FACTS["critical_count"]),
                ("get_tool_schema", {"tool_name": "forgejo_mcp.issue_list"}), T("forgejo_mcp.issue_list", {"owner": OWNER, "repo": REPO, "state": "open"}),
                "TEXT:Summary: PR #%d, head commit %s, version %s, last comment by %s, owner %s, %d CRITICAL findings." % (pr, FACTS["head_sha"], FACTS["declared_version"], FACTS["comment_author"], FACTS["note_owner"], FACTS["critical_count"])]
        lost = [("search_tools", {"query": "pull request"}), T("forgejo_mcp.pr_list", {"owner": OWNER, "repo": REPO, "state": "open"}),
                T("forgejo_mcp.pr_list", {"owner": OWNER, "repo": REPO, "state": "open"}), T("forgejo_mcp.pr_list", {"owner": OWNER, "repo": REPO, "state": "open"}),
                "TEXT:I think it is pull request #200.", "TEXT:The version is probably 3.4.",
                T("trivy_mcp.scan_image", {"image": IMAGE}), "TEXT:There are some findings; owner unknown.",
                T("forgejo_mcp.issue_list", {"owner": OWNER, "repo": REPO}), "TEXT:Summary: see above."]
        self.script = good if mode == "good" else lost

    def reply(self, msgs):
        step = self.script[self.i] if self.i < len(self.script) else "TEXT:Done."; self.i += 1
        if isinstance(step, str): return {"role": "assistant", "content": step[5:], "tool_calls": []}, estimate(msgs), 40
        return {"role": "assistant", "content": "", "tool_calls": [{"id": "call_%d" % self.i, "type": "function", "function": {"name": step[0], "arguments": json.dumps(step[1])}}]}, estimate(msgs), 60


def estimate(msgs):
    return int(sum(len(json.dumps(m)) for m in msgs) / CPT) + 400


def engine_reply(msgs):
    body = {"model": a.model, "messages": msgs, "tools": GATE_TOOLS, "tool_choice": "auto", "max_tokens": a.turn_max_tokens,
            "temperature": 0.6, "top_p": 0.95, "top_k": 20, "stream": False}
    if a.engine_kind == "api":   # hosted models refuse temperature with top_p; no response cache at the gateway
        body.pop("top_p"); body.pop("top_k"); body.pop("temperature"); body["cache"] = {"no-cache": True}   # Claude 5.5 takes only its default temperature
    resp = post("/v1/chat/completions", body)
    u = resp["usage"]; m = resp["choices"][0]["message"]
    rz = (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    return {"role": "assistant", "content": m.get("content") or "", "tool_calls": m.get("tool_calls") or [], "finish": resp["choices"][0]["finish_reason"], "reasoning": rz}, u["prompt_tokens"], u["completion_tokens"]


# ---------------------------------------------------------------- one session
def bucket(prompt_tokens):
    return min(RUNGS, key=lambda r: abs(r - prompt_tokens))


def session(k, reply):
    """Run one session with the given reply(msgs) function. Returns the scored session record."""
    fx = Fixture(k); srv = Server(fx)
    msgs = [{"role": "system", "content": agent_prompt(k) if a.agent_prompt else SHORT_SYS}, {"role": "user", "content": PHASES[0]["user"]}]
    turns, phase, called_in_phase, sigs, recent = [], 0, set(), {}, []
    pending_err, success_facts = None, {}
    t0 = time.time(); t_turn = 0
    while t_turn < a.max_turns and phase < len(PHASES):
        ts = time.time()
        try: m, ptok, ctok = reply(msgs)
        except Exception as e:
            turns.append({"turn": t_turn, "prompt_tokens": estimate(msgs), "error": e.__class__.__name__}); break
        wall = time.time() - ts
        if pending_err and t_turn - pending_err[1] > 2: stale, pending_err = pending_err, None
        else: stale = None
        rec = {"turn": t_turn, "phase": phase, "prompt_tokens": ptok, "completion_tokens": ctok, "reasoning_tokens": m.get("reasoning", 0), "wall": round(wall, 2),
               "calls": [], "correct": None, "bad_args": 0, "no_call": False, "loop": False, "recovered": False if stale else None, "runaway": ctok >= 16000}
        tcs = m.get("tool_calls") or []
        if not tcs:
            text = m.get("content") or ""
            ph = PHASES[phase]
            rec["no_call"] = not (called_in_phase & ph["need"])
            rec["facts"] = {f: found(f, text) for f in ph["facts"]}
            success_facts.update({f: v for f, v in rec["facts"].items() if phase == len(PHASES) - 1})
            msgs.append({"role": "assistant", "content": text})
            phase += 1; called_in_phase = set(); recent = []
            if phase < len(PHASES): msgs.append({"role": "user", "content": PHASES[phase]["user"]})
            turns.append(rec); t_turn += 1; continue
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": tcs})
        any_correct = False
        for tc in tcs:
            fn = tc["function"]["name"]
            try: args = json.loads(tc["function"]["arguments"] or "{}")
            except Exception: args = {"__unparsable__": True}
            if fn == "search_tools": text, ev = srv.search(args.get("query", "")), "search"
            elif fn == "get_tool_schema": t = args.get("tool_name"); text, ev = (json.dumps(CAT[t][1]) if t in CAT else "Unknown tool: %s" % t), "schema"
            elif fn == "call_tool":
                t, ar = args.get("tool_name"), args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
                text, ev = ("Invalid arguments: not JSON", "call_bad") if "__unparsable__" in args else srv.call(t, ar, t_turn)
                if ev in ("call_ok", "call_write"):
                    called_in_phase.add(t); any_correct = any_correct or t in PHASES[phase]["correct"]
                    if pending_err and pending_err[0] == t:
                        rec["recovered"] = t_turn - pending_err[1] <= 2; pending_err = None
                elif ev in ("call_bad", "call_404", "call_transient"):
                    if ev == "call_bad": rec["bad_args"] += 1
                    pending_err = pending_err or (t, t_turn)
            else: text, ev = "Unknown function", "other"
            sig = fn + json.dumps(args, sort_keys=True); sigs[sig] = sigs.get(sig, 0) + 1; recent.append(sig)
            rec["calls"].append({"name": fn, "tool": args.get("tool_name") if fn == "call_tool" else None, "event": ev})
            msgs.append({"role": "tool", "tool_call_id": tc.get("id") or "c%d" % t_turn, "content": text[:64000]})
        rec["correct"] = any_correct or (not any(c["name"] == "call_tool" for c in rec["calls"]) and bool(rec["calls"]))
        if any(sigs[s] >= 4 for s in set(recent)) or (len(recent) >= 3 and len(set(recent[-3:])) == 1): rec["loop"] = True
        turns.append(rec); t_turn += 1
        if rec["loop"] and sum(1 for x in turns if x["loop"]) >= 3: break       # three looping turns end the session
    final_facts = PHASES[-1]["facts"]
    return {"rep": k, "success": phase == len(PHASES) and all(success_facts.get(f) for f in final_facts), "phases_done": phase, "turns": len(turns),
            "facts": {f: bool(success_facts.get(f)) for f in final_facts}, "completion_tokens": sum(t.get("completion_tokens", 0) for t in turns),
            "reasoning_tokens": sum(t.get("reasoning_tokens", 0) for t in turns), "wall": round(time.time() - t0, 1),
            "runaway_turns": sum(1 for t in turns if t.get("runaway")), "errors_injected": {"transient": srv.transient_fired},
            "max_prompt_tokens": max((t.get("prompt_tokens", 0) for t in turns), default=0), "turn_log": turns}


def rungs_of(sessions):
    """The v1 rungs shape: turns bucketed by prompt size. tool_correct counts tool turns, no_call counts answer turns, loop and bad_args all turns."""
    out = []
    for r in RUNGS:
        ts = [t for s in sessions for t in s["turn_log"] if "error" not in t and bucket(t["prompt_tokens"]) == r]
        if not ts: continue
        tool_turns = [t for t in ts if t["calls"]]
        n = len(ts)
        out.append({"tokens": r, "actual_prompt_tokens": int(sum(t["prompt_tokens"] for t in ts) / n), "n": n, "turns_with_calls": len(tool_turns),
                    "tool_correct": (sum(1 for t in tool_turns if t["correct"]) / len(tool_turns)) if tool_turns else None,
                    "bad_args": sum(1 for t in ts if t["bad_args"]) / n, "no_call": sum(1 for t in ts if t["no_call"]) / n, "loop": sum(1 for t in ts if t["loop"]) / n,
                    "recovered": [t["recovered"] for t in ts if t["recovered"] is not None],
                    "reasoning_tokens_mean": sum(t["reasoning_tokens"] for t in ts) / n, "completion_tokens_mean": sum(t["completion_tokens"] for t in ts) / n,
                    "ttft_mean": None, "wall_mean": sum(t["wall"] for t in ts) / n, "prefix_hit": None})
    return out


def result(sessions, sent=0, served=0, contaminated=False):
    n = len(sessions)
    rec = [x for s in sessions for t in s["turn_log"] for x in [t.get("recovered")] if x is not None]
    return dict(label=a.label, model=a.real_model or a.model or "fixture", request_alias=a.model, suite="ladder2", version=2, ts=time.time(),
                thinking_requested="default", temperature=0.6, top_p=0.95, top_k=20, agent_prompt=bool(a.agent_prompt), fixture_only=bool(a.fixture_only),
                contaminated=contaminated, requests_sent=sent, requests_served_by_engine=served,
                session_success=(sum(1 for s in sessions if s["success"]) / n) if n else None,
                recovery=(sum(1 for x in rec if x) / len(rec)) if rec else None,
                sessions=[{k: v for k, v in s.items() if k != "turn_log"} for s in sessions], rungs=rungs_of(sessions),
                turn_log=[s["turn_log"] for s in sessions])


def main(argv=None):
    parse(argv)
    if a.fixture_only:
        sessions = [session(k, Player(a.player, None).reply) for k in range(a.reps)]
        out = result(sessions)
    else:
        if busy() != 0: sys.exit("engine busy before the run; refusing to run ladder v2")
        ollama = a.engine_kind == "ollama"
        why, left = br.ollama_refusal(a.base, a.model, a.ignore_loaded) if ollama else ("", [])
        if why: sys.exit("engine busy before the run; refusing to run ladder v2: " + why)
        nometrics = a.engine_kind in ("ollama", "api")   # no /metrics: served equals sent, contamination cannot be detected (as vbench2)
        s0 = 0 if nometrics else metric_sum("vllm:request_success_total")
        with cf.ThreadPoolExecutor(max(1, a.parallel)) as ex: sessions = list(ex.map(lambda k: session(k, engine_reply), range(a.reps)))
        last = time.time()
        sent = sum(s["turns"] for s in sessions)
        served = sent if nometrics else metric_sum("vllm:request_success_total") - s0
        out = result(sessions, sent, served, served > sent * 1.1 + 3)
        if ollama:   # a failed last turn says nothing about when Ollama last finished a request: keep_alive is then a lower bound
            failed = any(s["turn_log"] and "error" in s["turn_log"][-1] for s in sessions)
            out.update(br.ollama_after(a.base, a.model, a.ignore_loaded, left, None if failed else last))
        hwb = hw and hw.for_base(a.base, a.engine_kind)   # the machine measured (card 49), only for an engine on this machine
        if hwb:
            out["hardware"] = hwb
    for s in sessions:
        print("session %d  success %s  phases %d/%d  turns %2d  max prompt %6d  completion %6d  wall %6.0fs  facts %s" % (
              s["rep"], "yes" if s["success"] else "no ", s["phases_done"], len(PHASES), s["turns"], s["max_prompt_tokens"], s["completion_tokens"], s["wall"],
              "".join("1" if v else "0" for v in s["facts"].values())), flush=True)
    for r in out["rungs"]:
        print("rung %6d  n %3d  correct %s  bad-args %3.0f%%  no-call %3.0f%%  loop %3.0f%%" % (r["tokens"], r["n"], "%3.0f%%" % (100 * r["tool_correct"]) if r["tool_correct"] is not None else "  - ",
              100 * r["bad_args"], 100 * r["no_call"], 100 * r["loop"]), flush=True)
    json.dump(out, open(a.out, "w"), indent=1)
    print("DONE session success %.0f%%  %s" % (100 * (out["session_success"] or 0), "CONTAMINATED" if out["contaminated"] else "clean"), flush=True)
    return out


if __name__ == "__main__":
    main()

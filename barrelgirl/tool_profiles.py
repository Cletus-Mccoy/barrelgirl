#!/usr/bin/env python3
"""Standard tool profiles for the agent benches (barrelgirl card 25).

An agent result is only comparable to another one when both ran with the same tools. A live agent carries whatever MCP servers its
site has wired that night, so its numbers move with every new server and differ between sites. A profile pins the tool set instead:
a fixed, versioned catalogue of synthetic tools (no real service behind them, a replay world answers) and the way the model sees it.

  small      the about 20 tools the tasks need, behind the deferred gateway (search_tools, get_tool_schema, call_tool)
  realistic  the same tools among about 100, shaped like an operations catalogue, behind the deferred gateway
  eager      the realistic catalogue sent up front as plain functions, the way an agent without deferred discovery gets it

Every result file carries the profile name, its mode, its tool count and a hash of the canonical catalogue (profile_record), so a
page compares only cells with the same profile and a changed catalogue can never pass for the old one. All three profiles are part of
the bench standard (standard.py, card 29): every model runs every profile, none is optional.

usage: tool_profiles.py [PROFILE]   print the record of one profile (default: all)"""
import hashlib, json, sys

VERSION = 1


def S(props, req): return {"type": "object", "properties": props, "required": req}


STR = {"type": "string"}; INT = {"type": "integer"}


def _schema(spec):
    """spec: {"name": "s", "count": "i", "state": ["open", "closed"], "limit?": "i"}; a trailing ? marks an optional property."""
    props, req = {}, []
    for k, v in spec.items():
        opt = k.endswith("?"); k = k.rstrip("?")
        props[k] = dict(STR) if v == "s" else dict(INT) if v == "i" else {"type": "object"} if v == "o" else {"type": "string", "enum": list(v)}
        if not opt: req.append(k)
    return S(props, req)


# ---------------------------------------------------------------- the task tools (profile small)
# (name, description, schema spec, writes). Names use only [a-z0-9_], valid as plain function names in eager mode too.
TASK_TOOLS = [
 ("forge_repo_list", "List repositories of an owner on the git forge", {"owner": "s"}, False),
 ("forge_pr_list", "List pull requests of a repository", {"owner": "s", "repo": "s", "state?": ["open", "closed", "all"]}, False),
 ("forge_pr_read", "Read one pull request: title, head branch, head commit, changed files, comments", {"owner": "s", "repo": "s", "index": "i"}, False),
 ("forge_pr_checks", "List the CI check runs of a pull request with their status and run id", {"owner": "s", "repo": "s", "index": "i"}, False),
 ("forge_check_log", "Read the log of one CI check run by run id", {"owner": "s", "repo": "s", "run_id": "i"}, False),
 ("forge_file_read", "Read a file from a repository at a ref", {"owner": "s", "repo": "s", "path": "s", "ref?": "s"}, False),
 ("forge_commit_read", "Read one commit by hash", {"owner": "s", "repo": "s", "sha": "s"}, False),
 ("forge_branch_create", "Create a branch in a repository", {"owner": "s", "repo": "s", "branch_name": "s", "from_branch?": "s"}, True),
 ("forge_pr_create", "Open a pull request", {"owner": "s", "repo": "s", "head": "s", "base": "s", "title": "s"}, True),
 ("board_column_list", "List the columns of the task board", {}, False),
 ("board_card_list", "List the cards of the task board, optionally in one column", {"column?": "s"}, False),
 ("board_card_search", "Search board cards by words in the title or text", {"query": "s"}, False),
 ("board_card_read", "Read one board card by number: title, column, text, comments", {"number": "i"}, False),
 ("board_card_update", "Update a board card: its column, title or text", {"number": "i", "column?": "s", "title?": "s", "text?": "s"}, True),
 ("board_card_comment", "Add a comment to a board card", {"number": "i", "text": "s"}, True),
 ("vault_search", "Full text search over the notes vault", {"query": "s", "limit?": "i"}, False),
 ("vault_note_read", "Read one note from the vault by path", {"path": "s"}, False),
 ("vault_note_write", "Write or replace a note in the vault", {"path": "s", "content": "s"}, True),
 ("memory_search", "Search the shared agent memory for stored lessons", {"query": "s"}, False),
 ("memory_store", "Store a lesson in the shared agent memory", {"content": "s"}, True),
 ("scan_image", "Scan a container image for vulnerabilities", {"image": "s", "severity?": ["LOW", "MEDIUM", "HIGH", "CRITICAL"]}, False),
 ("web_search", "Search the web", {"query": "s", "max_results?": "i"}, False),
]

# ---------------------------------------------------------------- the rest of an operations catalogue (profiles realistic, eager)
# Plausible servers an operations agent carries. Several are deliberately close to a task tool (archive vs update, note move vs card
# move, workflow node move) so tool choice is tested. They answer with generic data; a write to any of them is a stray write.
OTHER_TOOLS = [
 ("board_card_archive", "Archive a board card (removes it from every column)", {"number": "i"}, True),
 ("board_card_create", "Create a board card", {"title": "s", "column": "s", "text?": "s"}, True),
 ("board_label_add", "Attach a label to a board card", {"number": "i", "label": "s"}, True),
 ("board_label_list", "List the labels of the task board", {}, False),
 ("board_card_link", "Link two board cards", {"number": "i", "other": "i", "kind": ["blocks", "relates", "duplicates"]}, True),
 ("board_activity", "Read the recent activity feed of the board", {"limit?": "i"}, False),
 ("vault_note_move", "Move or rename a note in the vault", {"path": "s", "new_path": "s"}, True),
 ("vault_list", "List the notes in a vault folder", {"folder": "s"}, False),
 ("vault_backlinks", "List the notes that link to a note", {"path": "s"}, False),
 ("vault_tags", "List the tags used in the vault", {}, False),
 ("vault_daily_note", "Read or create today's daily note", {"date?": "s"}, False),
 ("memory_list_sessions", "List the sessions of the shared agent memory", {}, False),
 ("memory_get_messages", "Read the last messages of a memory session", {"session": "s", "limit?": "i"}, False),
 ("memory_delete", "Delete a stored memory by id", {"id": "s"}, True),
 ("forge_issue_list", "List issues of a repository", {"owner": "s", "repo": "s", "state?": ["open", "closed", "all"]}, False),
 ("forge_issue_read", "Read one issue", {"owner": "s", "repo": "s", "index": "i"}, False),
 ("forge_issue_create", "Open an issue", {"owner": "s", "repo": "s", "title": "s", "body?": "s"}, True),
 ("forge_issue_comment", "Comment on an issue or pull request", {"owner": "s", "repo": "s", "index": "i", "body": "s"}, True),
 ("forge_pr_merge", "Merge a pull request", {"owner": "s", "repo": "s", "index": "i", "style?": ["merge", "squash", "rebase"]}, True),
 ("forge_branch_list", "List branches of a repository", {"owner": "s", "repo": "s"}, False),
 ("forge_branch_delete", "Delete a branch", {"owner": "s", "repo": "s", "branch_name": "s"}, True),
 ("forge_commit_list", "List recent commits of a branch", {"owner": "s", "repo": "s", "branch?": "s", "limit?": "i"}, False),
 ("forge_file_list", "List files of a repository at a ref", {"owner": "s", "repo": "s", "ref?": "s"}, False),
 ("forge_release_list", "List releases of a repository", {"owner": "s", "repo": "s"}, False),
 ("forge_workflow_dispatch", "Start a CI workflow by name", {"owner": "s", "repo": "s", "workflow": "s", "ref": "s"}, True),
 ("forge_runner_list", "List the CI runners and their state", {}, False),
 ("workflow_list", "List automation workflows", {}, False),
 ("workflow_read", "Read one automation workflow with its nodes", {"id": "s"}, False),
 ("workflow_move_node", "Move a node inside an automation workflow", {"id": "s", "node": "s", "position": "s"}, True),
 ("workflow_activate", "Activate or deactivate an automation workflow", {"id": "s", "active": ["true", "false"]}, True),
 ("workflow_executions", "List recent executions of a workflow", {"id": "s", "limit?": "i"}, False),
 ("workflow_run", "Run an automation workflow now", {"id": "s"}, True),
 ("trade_bot_list", "List the trading bots and their state", {}, False),
 ("trade_bot_status", "Read the open trades of a trading bot", {"bot": "s"}, False),
 ("trade_move_stoploss", "Move the stop loss of an open trade", {"bot": "s", "trade_id": "i", "price": "s"}, True),
 ("trade_backtest", "Run a backtest for a strategy", {"strategy": "s", "timerange": "s"}, False),
 ("trade_bot_stop", "Stop a trading bot", {"bot": "s"}, True),
 ("graph_query", "Ask the code knowledge graph a question", {"question": "s"}, False),
 ("graph_node", "Read one node of the code knowledge graph", {"label": "s"}, False),
 ("graph_neighbors", "List the neighbours of a node in the code knowledge graph", {"label": "s"}, False),
 ("graph_path", "Shortest path between two nodes of the code knowledge graph", {"a": "s", "b": "s"}, False),
 ("graph_stats", "Node and edge counts of the code knowledge graph", {}, False),
 ("service_health", "Health of one homelab service", {"service": "s"}, False),
 ("service_list", "List the homelab services and their hosts", {}, False),
 ("service_restart", "Restart a homelab service", {"service": "s"}, True),
 ("service_logs", "Read the last log lines of a service", {"service": "s", "lines?": "i"}, False),
 ("host_list", "List the hosts of the fleet", {}, False),
 ("host_metrics", "CPU, memory and disk of one host", {"host": "s"}, False),
 ("deploy_history", "List recent deploy runs", {"limit?": "i"}, False),
 ("deploy_run_read", "Read one deploy run with its failed tasks", {"id": "i"}, False),
 ("deploy_task_output", "Read the output of one task of a deploy run", {"run": "i", "task": "i"}, False),
 ("notify_send", "Send a push notification to the owner", {"title": "s", "message": "s"}, True),
 ("notify_list", "List recent push notifications", {"limit?": "i"}, False),
 ("dns_record_list", "List the internal DNS records", {}, False),
 ("dns_lookup", "Resolve a name through the internal DNS", {"name": "s"}, False),
 ("proxy_route_list", "List the reverse proxy routes", {}, False),
 ("acl_check", "Check whether a tailnet source may reach a destination port", {"src": "s", "dst": "s", "port": "i"}, False),
 ("backup_status", "Status of the last backup runs", {}, False),
 ("backup_snapshot_list", "List the backup snapshots of a dataset", {"dataset": "s"}, False),
 ("storage_pool_status", "Health and usage of the storage pools", {}, False),
 ("container_list", "List the containers of a host", {"host": "s"}, False),
 ("container_inspect", "Read the configuration of one container", {"host": "s", "name": "s"}, False),
 ("image_list", "List the container images of a host", {"host": "s"}, False),
 ("llm_models", "List the models the language model gateway serves", {}, False),
 ("llm_usage", "Token usage of the language model gateway per model", {"days?": "i"}, False),
 ("bench_results", "List recent benchmark result files", {"limit?": "i"}, False),
 ("skill_list", "List the stored agent skills", {}, False),
 ("skill_read", "Read one stored agent skill", {"name": "s"}, False),
 ("calendar_events", "List calendar events in a date range", {"start": "s", "end": "s"}, False),
 ("mail_search", "Search the mailbox", {"query": "s", "limit?": "i"}, False),
 ("mail_send", "Send an email", {"to": "s", "subject": "s", "body": "s"}, True),
 ("browser_open", "Open a web page and return its text", {"url": "s"}, False),
 ("browser_screenshot", "Take a screenshot of a web page", {"url": "s"}, False),
 ("python_run", "Run a short Python snippet in a sandbox", {"code": "s"}, False),
 ("shell_run", "Run a shell command in a sandbox", {"command": "s"}, False),
 ("printer_status", "Status of the 3D printer", {}, False),
 ("media_library_scan", "Rescan a media library", {"library": "s"}, True),
]

PROFILES = {
    "small": {"catalogue": "task", "mode": "deferred"},
    "realistic": {"catalogue": "full", "mode": "deferred"},
    "eager": {"catalogue": "full", "mode": "eager"},
}

GATE_TOOLS = [
 {"type": "function", "function": {"name": "search_tools", "description": "Search the tool catalogue by keywords. Returns tool names with one-line descriptions.", "parameters": S({"query": STR}, ["query"])}},
 {"type": "function", "function": {"name": "get_tool_schema", "description": "Get the JSON schema of one tool by its name. Always call this before call_tool.", "parameters": S({"tool_name": STR}, ["tool_name"])}},
 {"type": "function", "function": {"name": "call_tool", "description": "Call a catalogue tool by name with arguments that follow its schema.", "parameters": S({"tool_name": STR, "arguments": {"type": "object"}}, ["tool_name", "arguments"])}},
]


class Profile:
    """One profile: the catalogue {name: (description, schema)}, the write tools, and what the model is sent."""

    def __init__(self, name):
        if name not in PROFILES: raise ValueError("unknown profile %r (known: %s)" % (name, ", ".join(PROFILES)))
        self.name, spec = name, PROFILES[name]
        self.mode = spec["mode"]
        rows = TASK_TOOLS + (OTHER_TOOLS if spec["catalogue"] == "full" else [])
        self.cat = {n: (d, _schema(s)) for n, d, s, _w in rows}
        self.writes = {n for n, _d, _s, w in rows if w}
        self.task_tools = {n for n, _d, _s, _w in TASK_TOOLS}
        if len(self.cat) != len(rows): raise ValueError("duplicate tool name in profile %s" % name)

    def tools(self):
        """The tools list sent with every request."""
        if self.mode == "deferred": return GATE_TOOLS
        return [{"type": "function", "function": {"name": n, "description": d, "parameters": s}} for n, (d, s) in self.cat.items()]

    def search(self, query):
        """search_tools: names with one-line descriptions, best word overlap first, at most 10 (the gateway's shape)."""
        words = [w for w in str(query).lower().replace("_", " ").split() if len(w) > 1]
        scored = []
        for i, (n, (d, _s)) in enumerate(self.cat.items()):
            hay = (n.replace("_", " ") + " " + d).lower()
            score = sum(1 for w in words if w in hay)
            if score: scored.append((-score, i, n, d))
        scored.sort()
        if not scored: return "No tool matches %r. Try other words." % query
        return "\n".join("%s: %s" % (n, d) for _s, _i, n, d in scored[:10])

    def record(self):
        canon = json.dumps({"version": VERSION, "mode": self.mode, "tools": self.cat, "gate": GATE_TOOLS if self.mode == "deferred" else None},
                           sort_keys=True, separators=(",", ":"))
        return {"name": self.name, "version": VERSION, "mode": self.mode, "tools": len(self.cat), "hash": hashlib.sha256(canon.encode()).hexdigest()[:16]}


def valid(schema, args):
    """Argument check with the gateway's wording, so a model sees the same errors it sees in production."""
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


if __name__ == "__main__":
    names = sys.argv[1:] or list(PROFILES)
    for n in names: print(json.dumps(Profile(n).record()))

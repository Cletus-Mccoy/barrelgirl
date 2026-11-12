#!/usr/bin/env python3
"""Does the gateway proxy search_tools put the right tool near the top? (card #929)

usage: search_ranking.py [--url http://localhost:4040/mcp/proxy] [--key-file env/gateway.key]

Twenty-four plain-language requests, each with the tool(s) that answer it. Prints top-1 and top-5
hit rates and every miss with what came back. Read-only (search_tools only, no tool is called).
Run it before and after a mcp_tool_search change (embedding_model, core_tools, top_k) and compare.
"""
import argparse
import json
import os
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

# (request, acceptable tool names)
CASES = [
    ("move validated cards to done", ["ticky-move_card"]),
    ("change the text of a kanban card", ["ticky-update_card"]),
    ("which columns does the board have", ["ticky-list_columns"]),
    ("show me one card in full", ["ticky-get_card"]),
    ("how many n8n workflows exist", ["n8n-n8n_list_workflows"]),
    ("did my n8n workflow run fail last night", ["n8n-n8n_executions"]),
    ("is n8n healthy", ["n8n-n8n_health_check"]),
    ("which freqtrade bots exist", ["freqtrade-list_bots"]),
    ("what is the profit of the trading bot", ["freqtrade-get_profit", "freqtrade-get_performance"]),
    ("stop the trading bot", ["freqtrade-stop_bot"]),
    ("how many nodes and edges does the code graph have", ["graphify-graph_stats"]),
    ("what is the shortest path between two functions", ["graphify-shortest_path"]),
    ("list the notes in my obsidian vault", ["obsidian-obsidian_list_notes"]),
    ("find notes that mention freqtrade", ["obsidian-obsidian_search_notes"]),
    ("add a paragraph to an existing note", ["obsidian-obsidian_append_to_note"]),
    ("remember this fact for later", ["honcho-store_memory"]),
    ("what did we decide about the vault earlier", ["honcho-search_memories"]),
    ("is the jellyfin container healthy", ["homelab-get_service_health"]),
    ("show the logs of a docker container", ["homelab-get_container_logs"]),
    ("which services have an update available", ["homelab-get_update_status"]),
    ("what failed in the last ansible deploy", ["ara-get_service_deploy_history", "ara-list_playbooks", "ara-search_tasks"]),
    ("look something up on the web", ["vane-web_search", "vane-search", "searxng-web_search", "searxng-search"]),
    ("run these jobs in a batch on the free models", ["batch_engine-batch_run"]),
    ("which skills exist", ["skills_catalog-list_skills", "skills_catalog-search_skills"]),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("BENCH_PROXY_URL", "http://localhost:4040/mcp/proxy"))
    ap.add_argument("--key-file", default=os.path.join(HERE, "env", "gateway.key"))
    args = ap.parse_args()
    key = open(args.key_file).read().strip()
    sid = [None]

    def rpc(method, params=None, i=1, notify=False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            body["id"] = i
        h = {"Authorization": "Bearer " + key, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if sid[0]:
            h["Mcp-Session-Id"] = sid[0]
        r = urllib.request.urlopen(urllib.request.Request(args.url, json.dumps(body).encode(), h), timeout=120)
        sid[0] = r.headers.get("Mcp-Session-Id") or sid[0]
        text = r.read().decode()
        if notify or not text.strip():
            return None
        for line in text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:])
        return json.loads(text)

    rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "search-ranking", "version": "1"}})
    rpc("notifications/initialized", notify=True)
    top1 = top5 = 0
    for n, (query, want) in enumerate(CASES, 2):
        res = rpc("tools/call", {"name": "search_tools", "arguments": {"query": query}}, i=n)["result"]
        got = [t["name"] for t in json.loads(res["content"][0]["text"])]
        hit1, hit5 = got[:1] and got[0] in want, any(g in want for g in got[:5])
        top1 += bool(hit1)
        top5 += bool(hit5)
        if not hit1:
            print("%s  %r want %s got %s" % ("MISS5" if not hit5 else "miss1", query, "/".join(want), ", ".join(got[:5])))
    print("top-1 %d/%d  top-5 %d/%d" % (top1, len(CASES), top5, len(CASES)))


if __name__ == "__main__":
    main()

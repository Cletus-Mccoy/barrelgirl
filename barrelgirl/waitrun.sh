#!/bin/bash
# waitrun.sh MAXMIN CMD...   (card 1114)
# Runs CMD once the local vLLM engine has been idle (0 running and 0 waiting requests) for 2 minutes; gives up after MAXMIN
# minutes. vbench2.py and ladder.py refuse a busy engine, and real users keep an engine busy: queue them through this.
# Reads the api key from BENCH_VLLM_KEY_FILE, else the engine's secrets file (<root>/services/vllm/secrets/api_key); never prints it.
MAX=${1:?minutes}; shift
[ $# -gt 0 ] || { echo "usage: waitrun.sh MAXMIN CMD..." >&2; exit 2; }
KEYFILE=${BENCH_VLLM_KEY_FILE:-$(ls /opt/docker/*/services/vllm/secrets/api_key 2>/dev/null | head -1)}
[ -r "$KEYFILE" ] || { echo "no engine api key file: set BENCH_VLLM_KEY_FILE" >&2; exit 2; }
KEY=$(head -1 "$KEYFILE")
BASE=${ENGINE_URL:-http://127.0.0.1:8000}
busy() { curl -s -m 5 -H "Authorization: Bearer $KEY" "$BASE/metrics" | awk '/^vllm:num_requests_(running|waiting)/ {s+=$NF} END {print s+0}'; }
quiet=0; t0=$(date +%s)
while [ $(( $(date +%s) - t0 )) -lt $(( MAX * 60 )) ]; do
  if [ "$(busy)" = "0" ]; then quiet=$((quiet+1)); else quiet=0; fi
  [ $quiet -ge 12 ] && { echo "$(date +%T) engine idle 2 min, starting: $*"; exec "$@"; }
  sleep 10
done
echo "$(date +%T) engine never idle for 2 minutes within $MAX minutes; not running: $*"; exit 3

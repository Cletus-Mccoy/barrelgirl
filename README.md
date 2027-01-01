![barrelgirl](assets/banner.jpg)

# barrelgirl

An LLM bench for OpenAI-compatible gateways. It measures what matters for agentic work on a self-hosted
engine and shows it on one static page:

- **speed**: single-stream decode and time to first token at several context sizes, plus a concurrency sweep (`vbench2.py`, GuideLLM wrapper in the host scripts);
- **agent load**: four concurrent multi-turn agent sessions with growing 44k to 77k contexts and a reused prefix, per-session first token and decode, aggregate output and prefill (`agent_load.py`, the `agents4-64k` row of `vbench2.py`);
- **agents**: scripted A2A episodes against real agent frameworks (control, empty search, blocked tool), pass rate per agent and episode, loop detection (`a2a_episodes.py`, `agent_episodes.py`, `a2a_discovery.py`);
- **context ladders**: one correct tool call after a schema lookup at rungs up to 130k tokens (`ladder.py`), and a scripted multi-step session with injected errors (`ladder2.py`);
- **agent tasks on standard tool profiles**: multi-step, tool discovery, error recovery, knowing when to stop, a long session, verifying a write and an ambiguous request, scored on the end state of a replay world, with a pinned tool set (`small`, `realistic`, `eager`) recorded by hash in every result so numbers repeat across sites (`agent_tasks.py`, `tool_profiles.py`);
- **utility tests**: the jobs a small utility model does for other software, each with its consumer's real prompt (graphify extraction, Agent Zero history compaction and memory notes, a Honcho dream pass) on a public synthetic fixture, scored mechanically (`utility.py`, `utility_prompts.py`);
- **production reliability**: failed and runaway percent per model from a LiteLLM usage database, with engine-down slots and benchmark windows left out (`usage_export.py`);
- **engines**: a local vLLM engine, a local Ollama server or a hosted model behind the gateway (`--engine-kind vllm|ollama|api` on `vbench2.py`, `ladder2.py`, `utility.py`, `stamp.py`; `ladder.py` takes `vllm|api`). Ollama and hosted runs have no `/metrics`: on Ollama `vbench2.py` and `ladder2.py` refuse to start when another loaded model was used recently (embedding-only models do not count), a hosted run has no busy check;
- **stack snapshots**: every run carries the effective gateway sampling, the engine's chat template defaults and the agent images (`stack_gateway.py`, `stamp.py`), so results from different stacks are never compared silently.

**The bench standard** (`standard.py`, docs/BENCH-PROTOCOL.md): every model runs the same full suite, nothing is optional; the page shows how much of it backs each score.

`history.py` reads the result folders and writes `index.html`: a verdict page, a compare view, one screen per model and an evidence drawer behind every number. The verdict chart plots speed against agent readiness (agent score times the weakest context rung), one dot per model sized by its weights in GB (`weights.json`), production reliability as the ring, and pills to show or hide local vLLM, local Ollama and hosted models. A Chat / Utility switch (`#verdict`, `#utility`) judges small models (16B parameters or less) apart: utility readiness = weighted utility score times the weakest context rung up to 64k (`docs/BENCH-PROTOCOL.md`, Lanes).

## Running it

Everything talks to an OpenAI-compatible endpoint (`--base-url`, key from a file) and writes one folder per run:

```
results/
  YYYYMMDD-HHMMSS-<label>/      # one run: speed suite, agent episodes or a ladder
    manifest.json               # what was swapped in (recipe id, hashes)
    stack.json                  # gateway sampling, engine defaults, agent images, stack_hash
    *.json, transcripts/        # the suite's own files
  reliability.json              # optional, from usage_export.py
  weights.json                  # optional, from weights.py: model size in GB for the chart (optional params, lane override)
  bench.sqlite                  # result tables (rebuilt on every render) and the recipe store (kept)
  index.html                    # rendered by history.py
  bench-latest.md               # the same results as one Markdown note with a changelog (state in bench-latest.json)
```

```
python3 barrelgirl/history.py results/                      # render the page
python3 barrelgirl/vbench2.py --help                        # speed suite
python3 barrelgirl/a2a_episodes.py --help                   # agent episodes over A2A
python3 barrelgirl/ladder.py --help                         # context ladder v1
python3 barrelgirl/ladder2.py --fixture-only ...            # ladder v2 against the canned fixture (no engine)
python3 barrelgirl/agent_tasks.py x out.json --fixture-only --profile realistic   # agent tasks, canned players (no engine)
python3 barrelgirl/tool_profiles.py                        # the standard tool profiles and their hashes
python3 barrelgirl/utility.py x out.json --fixture-only     # utility tests, canned players (no engine); utility_prompts.py fetch first for real runs
python3 barrelgirl/usage_export.py config.json results/reliability.json
python3 barrelgirl/weights.py results/ --ollama http://HOST:11434   # model sizes: Hub safetensors, Ollama tags
python3 barrelgirl/recipes.py list                          # the recipe store in bench.sqlite (import, add, show, docker-run, ...)
python3 barrelgirl/coverage.py results/                     # model x agent x episode coverage of the newest runs
python3 barrelgirl/search_ranking.py --help                 # gateway search_tools ranking check
```

Or with the image: `docker build -t barrelgirl .` then `docker run --rm -v "$PWD/results:/results" barrelgirl`.

Serving recipes (which engine flags make a model "the standard") are site data, not part of this repo. They are stored in
`bench.sqlite` next to the results (`recipes.py`, versioned, YAML files import once); `recipe_swap.py` also reads YAML from
`BENCH_RECIPES_DIR`. `docs/RECIPES.md` describes the format and `docs/BENCH-PROTOCOL.md` the measurement protocol and file formats.

The switcheroo (`switcheroo.py` HTTP API without docker access, `switcheroo_exec.py` the root side behind a systemd path unit,
`switcheroo_page.py` the page) serves a stored recipe for a fixed time and brings production back on its own, within a site
policy (`swap_policy.py`). It also keeps the bench calendar of the engine host (`bench_calendar.py`): agents request nights, the planner books them after the owner approved the week, and a swap into somebody else's booked night is refused.

The host helpers (`recipe_swap.py`, `vbench2.py`, `ladder.py`, `ladder2.py`, `stamp.py`, `waitrun.sh`, `stack_gateway.py`) find the
engine through flags, else these variables, else defaults (for vLLM, discovery of a compose layout `<root>/services/vllm`).
A plain Ollama install needs nothing: `--engine-kind ollama` (or `BENCH_ENGINE_KIND=ollama`) talks to `127.0.0.1:11434`.

| variable | meaning | default |
|---|---|---|
| `BENCH_ENGINE_KIND` | `vllm`, `ollama` or `api` when no `--engine-kind` is given | `vllm` |
| `BENCH_VLLM_URL` | the vLLM engine when no `--base` is given | `http://127.0.0.1:8000` |
| `BENCH_OLLAMA_URL` | the Ollama server for the suites, `stamp.py` (HTTP API, `docker exec` as fallback) and `weights.py` | `http://127.0.0.1:11434` |
| `BENCH_OLLAMA_IGNORE` | other Ollama models that may be in use next to a run, comma list (`--ignore-loaded`) | none |
| `BENCH_VLLM_SERVICE_DIR` | the engine's compose directory (serve.sh, secrets/) | first `/opt/docker/*/services/vllm` |
| `BENCH_VLLM_KEY_FILE` | the engine api key file | `<service dir>/secrets/api_key` |
| `BENCH_RECIPES_DIR` | serving recipes of the site | `/usr/local/share/llm-bench-recipes` |
| `BENCH_RESULTS_DIR` | where runs land | `~/bench-results` |
| `BENCH_GATEWAY_CONFIG` | the rendered LiteLLM config (gateway host) | first `/opt/docker/*/services/litellm/litellm-config.yaml` |
| `BENCH_STACK_GW_JSON` | the gateway half of the stack snapshot (engine host) | `~/stack-gw.json` |
| `BENCH_GATEWAY_URL`, `BENCH_GATEWAY_KEY_FILE` | the gateway for the A2A suites | required, next to the package |
| `BENCH_TZ` | time zone of the report page | `UTC` |
| `BENCH_RECIPES_DB` | the recipe store | `<results dir>/bench.sqlite` |
| `BENCH_PROXY_URL` | the gateway MCP proxy for `search_ranking.py` | `http://localhost:4040/mcp/proxy` |
| `BENCH_TICKY_CARD` | the board card the discovery episode looks up, `title\|column regex` | the site's test card |

## Tests

`for t in tests/test_*.py; do python3 "$t"; done`. The page helpers also run under node when it is installed.

## Layout

- `barrelgirl/`: the package (renderer, suites, exporters, the public utility fixture in `fixtures/utility`, recipe store, switcheroo, host helpers `recipe_swap.py`, `waitrun.sh`, `stamp.py`, the bench night executor `bench_night.py` and its engine-host side `bench_remote.py`)
- `tests/`: unit tests and fixtures
- `docs/`: protocol, recipe format, the deployment role's notes
- `assets/`: logo and banner

## Licence

Apache License 2.0, see `LICENSE`.

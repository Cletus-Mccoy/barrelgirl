![barrelgirl](assets/banner.jpg)

# barrelgirl

An LLM bench for OpenAI-compatible gateways. It measures what matters for agentic work on a self-hosted
engine and shows it on one static page:

- **speed**: single-stream decode and time to first token at several context sizes, plus a concurrency sweep (`vbench2.py`, GuideLLM wrapper in the host scripts);
- **agents**: scripted A2A episodes against real agent frameworks (control, empty search, blocked tool), pass rate per agent and episode, loop detection (`a2a_episodes.py`, `agent_episodes.py`, `a2a_discovery.py`);
- **context ladders**: one correct tool call after a schema lookup at rungs up to 130k tokens (`ladder.py`), and a scripted multi-step session with injected errors (`ladder2.py`);
- **production reliability**: failed and runaway percent per model from a LiteLLM usage database, with engine-down slots and benchmark windows left out (`usage_export.py`);
- **stack snapshots**: every run carries the effective gateway sampling, the engine's chat template defaults and the agent images (`stack_gateway.py`, `stamp.py`), so results from different stacks are never compared silently.

`history.py` reads the result folders and writes `index.html`: a verdict page (speed against agent quality, one dot per model, production reliability as the ring), a compare view, one screen per model and an evidence drawer behind every number.

## Running it

Everything talks to an OpenAI-compatible endpoint (`--base-url`, key from a file) and writes one folder per run:

```
results/
  YYYYMMDD-HHMMSS-<label>/      # one run: speed suite, agent episodes or a ladder
    manifest.json               # what was swapped in (recipe id, hashes)
    stack.json                  # gateway sampling, engine defaults, agent images, stack_hash
    *.json, transcripts/        # the suite's own files
  reliability.json              # optional, from usage_export.py
  index.html                    # rendered by history.py
```

```
python3 barrelgirl/history.py results/                      # render the page
python3 barrelgirl/vbench2.py --help                        # speed suite
python3 barrelgirl/a2a_episodes.py --help                   # agent episodes over A2A
python3 barrelgirl/ladder.py --help                         # context ladder v1
python3 barrelgirl/ladder2.py --fixture-only ...            # ladder v2 against the canned fixture (no engine)
python3 barrelgirl/usage_export.py config.json results/reliability.json
```

Or with the image: `docker build -t barrelgirl .` then `docker run --rm -v "$PWD/results:/results" barrelgirl`.

Serving recipes (which engine flags make a model "the standard") are site data and live next to the deployment, not here;
`docs/RECIPES.md` describes the format and `docs/BENCH-PROTOCOL.md` the measurement protocol and file formats.

The host helpers (`recipe_swap.py`, `vbench2.py`, `ladder.py`, `ladder2.py`, `stamp.py`, `waitrun.sh`, `stack_gateway.py`) run next to
the engine and find it through flags, else these variables, else discovery of a compose layout (`<root>/services/vllm`):

| variable | meaning | default |
|---|---|---|
| `BENCH_VLLM_SERVICE_DIR` | the engine's compose directory (serve.sh, secrets/) | first `/opt/docker/*/services/vllm` |
| `BENCH_VLLM_KEY_FILE` | the engine api key file | `<service dir>/secrets/api_key` |
| `BENCH_RECIPES_DIR` | serving recipes of the site | `/usr/local/share/llm-bench-recipes` |
| `BENCH_RESULTS_DIR` | where runs land | `~/bench-results` |
| `BENCH_GATEWAY_CONFIG` | the rendered LiteLLM config (gateway host) | first `/opt/docker/*/services/litellm/litellm-config.yaml` |
| `BENCH_STACK_GW_JSON` | the gateway half of the stack snapshot (engine host) | `~/stack-gw.json` |
| `BENCH_GATEWAY_URL`, `BENCH_GATEWAY_KEY_FILE` | the gateway for the A2A suites | required, next to the package |
| `BENCH_TZ` | time zone of the report page | `UTC` |

## Tests

`for t in tests/test_*.py; do python3 "$t"; done`. The page helpers also run under node when it is installed.

## Layout

- `barrelgirl/`: the package (renderer, suites, exporters, host helpers `recipe_swap.py`, `waitrun.sh`, `stamp.py`)
- `tests/`: unit tests and fixtures
- `docs/`: protocol, recipe format, the deployment role's notes
- `assets/`: logo and banner

## Licence

Apache License 2.0, see `LICENSE`.

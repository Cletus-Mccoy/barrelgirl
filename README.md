# service-llm-bench

Engine-neutral LLM benchmark, run as a **one-shot job** with
[GuideLLM](https://github.com/vllm-project/guidellm). Nothing stays running.

Every engine (vLLM, Ollama, ...) sits behind the LiteLLM gateway, so one
OpenAI-API client with one fixed prompt set compares them all. The role renders
a runner and a summariser on the host; you run it when you want a measurement.

## History page and schedule

The page is organised around models and stays in one tab (the URL hash routes every view, so back and forward work and links can be shared). Four tabs: Models (the overview), Compare, Runs and a "How to read this" page. The overview shows one row per model with its newest result, as a Speed table or an Agents table; tick two or more models and press Compare to open them side by side. Compare has a model picker and one table with every measure we have (GuideLLM sweep, speed suite by prompt size, agent pass and loop rates per agent, discovery), the best value of each row in green and "not measured" where a model has no result of that kind, plus the speed-against-agent chart, the heatmap and a setup diff of any two runs. A model page has tabs: Speed (latest and best numbers, the latest table per path, speed history), Scaling and speed suite, Agents and Runs. A run page has everything that run measured, the agent episodes with transcripts that open inside the page, the captured settings and `summary.md`. The Runs tab also shows what changed between the two newest runs. A model is resolved per run from the engine's reported model, the run's own alias map and, for old runs without one, the nearest alias map (marked inferred), so a gateway alias that later points elsewhere is not mixed in. The page is static with no external assets, light and dark, and usable on a phone; `bench_ui.py` renders it.



**Compare tab** (`#/compare`, `files/bench_charts.py`): speed against agent pass rate with the efficient frontier (a hollow marker means no agent runs yet), a heatmap of pass rates per model, agent and episode (plus discovery tasks passed), and a setup diff of any two runs. Model pages get scaling charts: throughput by concurrency (GuideLLM rows) and decode speed by prompt length. Everything is inline SVG or plain HTML in the one page, no libraries, light and dark.

Optional files in a run directory, read by `history.py`: `vbench*.json` (the speed suite: decode tok/s by prompt size and for 8 requests; rows named `single-<size>-cold|warm-<n>` and `conc8-<size>-...`), `*.meta.json` next to it (the setup of the run: model, weights hash, image, vLLM version, flags as a list, KV cache tokens, GPU share, thinking mode; the model it names is the model the speed-suite file belongs to), and `discovery-<agent>.json` (written by `a2a_discovery.py --out <run dir>`). A run directory with only such files is a valid run. Runs without a sidecar still diff on whatever their settings capture recorded. The context ladder (`ladder-<label>.json`, a Ladder tab with one curve per model and recipe variant), the stack snapshot (`stack.json`, a chip on every run and a "not comparable" badge when it differs from the standard stack), the total agent score on the Compare tab (best result per cell with the latest shown as a ring and arrow, missing cells shown as missing) and the Coverage tab are documented in `BENCH-PROTOCOL.md`; `bench_ladder.py` renders them.

A weekly systemd timer runs the sweep (skipped while the engine reports running or waiting
requests, `service_config.busy_url`), and an nginx container serves the results directory with
a generated history page: latest run, a trend per target and model (peak tok/s, TTFT p95),
and a run list. `history.json` holds the same data for other tools, and `bench.sqlite` holds every run (results, per-model time windows and, with `service_config.prometheus_url`, the vLLM load series captured right after each run), and `metrics.txt` holds the latest run per target, model and concurrency level as Prometheus text for the homelab-metrics dashboard. Set
`service_config.schedule` (systemd calendar) to change the cadence, empty to disable.

## Use

```bash
{{ service_composite_dir }}/run-bench.sh [label]
```

Results land in `results/<timestamp>[-label]/` (the timestamp is in `project_time_zone`; the history page shows the same zone, and each run's exact start time with its UTC offset is in `meta.json`): one JSON per target and model,
plus `summary.md` and `summary.csv` (TTFT, inter-token latency, request latency
p50/p95, per-stream tok/s, total output tok/s, per concurrency level).

## Targets

Default: one target `gateway` (the LiteLLM URL) benchmarking the chat roles in
`model_config.yml`, once per distinct primary model (roles sharing a model run once). Add a target for the same model straight from its backend
to measure gateway overhead:

```yaml
service_config:
  targets:
    - { name: gateway, url: "http://100.x.y.z:4040", key_var: litellm_master_key, models: [chat] }
    - { name: <gpu-host>,  url: "http://<gpu-host>:8000",    key_var: nemo42_vllm_api_key, models: ["<served model id>"] }
```

`models` is a list of ids, or the string `auto`: the runner then asks the
endpoint (`GET /v1/models`) which model it serves and benchmarks that, so
swapping the model on an engine needs no inventory edit and no redeploy. The
resolved id is recorded in the results, and run history is unaffected either way.
Use `auto` on direct engine targets; the gateway lists every alias it routes,
so keep explicit role names there.

## Settings capture (card #800)

Every run stores the settings it ran under, so results can be analysed and compared by setting:
`meta.json` gets a `settings` block, `bench.sqlite` a `run_settings` table (one row per flattened key)
and the history page a Settings section that lists what changed between the two newest runs
(counters and rates are left out). Sources, all best effort:

The engine's `model_id` is the real weights id (`root` from `/v1/models`), and `served_name` is the name it answers to. A trial that serves a different model under the production name (so the gateway keeps routing to it) is therefore recorded as the model that ran.

- Engine: `/version` and `/metrics` of `engine_url` (default: `busy_url` without `/metrics`). That gives
  the cache config (prefix caching, KV memory, block size, Mamba cache mode), uptime, whether speculative
  decoding is on, and the prefix-cache and acceptance counters. With `engine_target` set to a target
  whose key unlocks the engine, `max_model_len` and the model id too.
- Gateway: `/model/info` of the gateway target: the role to model map with every per-role parameter. Keys,
  tokens and secrets are dropped by name.
- Agents on this host (`agent_dirs`, defaults under the services directory): Agent Zero preset (context,
  kwargs, user plugins), OpenClaw (tool search, context windows, compaction, MCP url, disabled skills),
  Hermes (tool search, context and sampling lines).

Not captured: the exact vLLM launch arguments that `/metrics` does not expose (`max_num_seqs`, the
tool-call parser) and the git SHAs of the deploy; compare against the inventory commit by date.

## Agent episodes (card #799)

```bash
{{ service_composite_dir }}/run-agents.sh [label]
PROTOCOL=json REPEATS=5 GUARD=escalating THINKING=off ./run-agents.sh no-thinking
```

Scripted tool-use tasks against a simulated shell: a control task, a search that returns nothing, an error
that repeats until fixed, a terminal that stays busy until reset, and a task that cannot succeed. Each runs
in the two agent styles: native tool calling (Hermes, OpenClaw) and one JSON object per reply (Agent Zero).
Per run it records the outcome (solved, reported the blocker, gave up, fabricated, looped, exhausted, plan_only for an agent that asks for approval instead of running),
steps, the largest repeat count of one call, the longest streak of identical results, format errors and
tokens; a run counts as a loop at three identical calls or four identical results in a row. `GUARD` emulates
an agent's repeat guard (`stock` is Agent Zero's one fixed line, `escalating` the loop_breaker wording), so
wording can be compared; `THINKING`, `TEMPERATURE`, `TOP_P`, `TOP_K`, `PRESENCE` override what the gateway
role sends and are stored with the run. The runs go to the same history page and to `agent_results` in
`bench.sqlite`; transcripts are under `transcripts/` in the run directory. The shell is a simulation (compound commands, pipes, redirects, grep, find, ls, cat and a few more; other tools report
command not found), so a model that goes looking for exotic tools spends turns there. One stream at a time, so run it
with the engine otherwise idle. Because output is not deterministic, use `REPEATS` of 5 or more for a
comparison. To compare cold and warm state, run the same set right after an engine restart and again later;
the engine counters before and after each model are in the `.agents.json` file.

## Notes

- Prompts are synthetic and use one fixed tokenizer (`llm_bench_tokenizer`) so
  they are identical for every engine; token counts in results come from each
  server's own usage report.
- Benchmark through a dedicated LiteLLM virtual key (no cache, no fallbacks, no
  rate limit) so the gateway does not distort results. The role works with the
  master key until one exists.
- The API key is written into a throwaway 0600 scenario file per run, never
  onto a command line, and GuideLLM masks it in the report.
- GuideLLM is pinned by digest. Its CLI changed in 0.7 (`guidellm run`,
  `kind=...` arguments); re-check `run-bench.sh` when bumping.
- GuideLLM needs the tokenizer from HuggingFace on first run; it is cached in
  `hf-cache/`.

### Tier 2: the real Agent Zero over A2A (card 884)

`run-a2a.sh [label]` sends three harmless read-only tasks (a control command, a search with no result, an environment variable that is not set) to the running Agent Zero through its native A2A server, one at a time, and scores them like tier 1 (protocol `a2a`, columns A2A pass and A2A loop on the history page). It needs `a2a_server_enabled: true` on the agent-zero service. Agent Zero derives its own token (not the one in `settings.json`) from an id it keeps only in memory, so the runner logs in with the web credentials from `usr/.env`, reads the token from the settings API and sends it as a bearer header; it never prints or stores it. Agent Zero returns only the final text and deletes the temporary chat, so steps and loops come from `usr/loop_breaker_trace.jsonl`, which the loop_breaker plugin writes (call, result and notice events with timestamps).

```
REPEATS=5 EPISODES=control_ok,empty_search,blocked ./run-a2a.sh baseline
VIA=gateway REPEATS=5 ./run-a2a.sh via-litellm   # through the LiteLLM A2A gateway (card 801), gateway key
```
`VIA=gateway` calls `/a2a/agent_zero` on the gateway with the gateway key and needs `service_config.a2a_gateway.agents` on litellm; the target is then `agent-zero-a2a-litellm`, so direct and gateway runs sit side by side on the history page.

## Tool-discovery bench (card #929)

`a2a_discovery.py <agent> <label>` (installed next to `a2a_episodes.py`) sends seven read-only tasks that each need an MCP tool (Ticky, homelab, honcho, obsidian, graphify, n8n, freqtrade) to one agent through the LiteLLM A2A gateway, e.g. `python3 a2a_discovery.py openclaw baseline`. It prints PASS/FAIL, the state, the seconds and the first words of the reply.

- The gateway ends a send with HTTP 500 after 300 s and rejects non-blocking sends, while the agent keeps working and handles one task at a time. A task that does not complete therefore makes the bench wait `--settle` seconds (default 300) before the next one; before this, one slow task made every later task time out too.
- The Ticky task asks for the column of a card that stays in Done (titled Troubleshoot syncthing discovery, expected answer `done`; asked by title because Ticky tools take the internal Id, not the card number); override with `BENCH_TICKY_CARD="title|regex"`. The earlier fixture card was deleted from the board and the agent guessed its way to a pass.
- Scoring is lenient except for the Ticky answer: a pass means completed, non-empty and no give-up phrase. Read the printed text for the others. OpenClaw's key does not reach graphify, so that task is expected to say it has no such tool.

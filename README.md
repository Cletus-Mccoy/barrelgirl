# service-llm-bench

Engine-neutral LLM benchmark, run as a **one-shot job** with
[GuideLLM](https://github.com/vllm-project/guidellm). Nothing stays running.

Every engine (vLLM, Ollama, ...) sits behind the LiteLLM gateway, so one
OpenAI-API client with one fixed prompt set compares them all. The role renders
a runner and a summariser on the host; you run it when you want a measurement.

## History page and schedule

A weekly systemd timer runs the sweep (skipped while the engine reports running or waiting
requests, `service_config.busy_url`), and an nginx container serves the results directory with
a generated history page: latest run, a trend per target and model (peak tok/s, TTFT p95),
and a run list. `history.json` holds the same data for other tools, and `bench.sqlite` holds every run (results, per-model time windows and, with `service_config.prometheus_url`, the vLLM load series captured right after each run), and `metrics.txt` holds the latest run per target, model and concurrency level as Prometheus text for the inference-metrics dashboard. Set
`service_config.schedule` (systemd calendar) to change the cadence, empty to disable.

## Use

```bash
{{ service_composite_dir }}/run-bench.sh [label]
```

Results land in `results/<timestamp>[-label]/`: one JSON per target and model,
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
    - { name: nemo42,  url: "http://nemo42:8000",    key_var: nemo42_vllm_api_key, models: ["<served model id>"] }
```

`models` is a list of ids, or the string `auto`: the runner then asks the
endpoint (`GET /v1/models`) which model it serves and benchmarks that, so
swapping the model on an engine needs no inventory edit and no redeploy. The
resolved id is recorded in the results, and run history is unaffected either way.
Use `auto` on direct engine targets; the gateway lists every alias it routes,
so keep explicit role names there.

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

# Bench protocol: result files the page reads

The history page (`history.py` with `bench_ui.py`, `bench_atlas.py`, `bench_atlas_page.py`, `bench_ladder.py`) renders a results directory. Every run is a
directory named `<YYYYMMDD>-<HHMMSS>-<label>`. This file is the contract between the bench scripts that write results and the page.
Old runs stay readable: a file that is missing is shown as unknown, never as an error.

## Files in a run directory

| File | Written by | Read as |
|---|---|---|
| `meta.json` | run scripts | alias map, engine settings capture |
| `*.json` GuideLLM reports | `run-bench.sh` | speed sweep |
| `vbench2-*.json` | `vbench2.py` | speed suite by prompt size |
| `*.agents.json` + `transcripts/<target>__<agent>/<protocol>-<episode>-<n>.json` | `a2a_episodes.py`, `agent_episodes.py` | agent episodes |
| `discovery-*.json` | `a2a_discovery.py` | discovery tasks |
| `manifest.json` | `recipe_swap.py` | recipe, image, version, drift |
| `ladder-<label>.json` | `ladder.py` | context ladder |
| `stack.json` | `stamp.py` (engine host) with `stack_gateway.py` (gateway host) | stack snapshot |
| `STANDARD-STACK.json` in the results root (optional) | owner | which stack hash is the standard |

## ladder-<label>.json

```
{"label": str, "model": str (real model name), "suite": "ladder", "ts": epoch seconds,
 "thinking_requested": str, "temperature": number, "contaminated": bool,
 "rungs": [{"tokens": int (target prompt size), "actual_prompt_tokens": int, "n": int (repetitions),
            "tool_correct": 0..1, "bad_args": 0..1, "no_call": 0..1, "loop": 0..1,
            "reasoning_tokens_mean": number, "completion_tokens_mean": number,
            "ttft_mean": seconds, "wall_mean": seconds, "prefix_hit": 0..1}]}
```

* `tool_correct`: share of tasks where the right tool was chosen and the arguments were valid against its JSON schema.
* `bad_args`: share of calls with a missing required property or an invalid argument.
* `no_call`: share of tasks where the model made no tool call. `loop`: share of 6-turn rollouts that repeated an identical call.
* A rung that was not run (above the model context minus 8k, or skipped) is simply absent; the page draws a gap.
* The model of a ladder is `model`. Which recipe variant it ran on comes from `stack.json` (`engine.recipe_id`).

## stack.json

```
{"gateway": {"route": str, "model": str, "temperature": n, "top_p": n, "top_k": n, "max_tokens": n,
             "drop_params": [str], "config_sha256": str, "differs_from_git": bool},
 "engine": {"recipe_id": str, "recipe_sha256": str, "default_chat_template_kwargs": {}, "max_model_len": int},
 "agents": {"<agent>": {"image_digest": str, "settings": {}, "mcp_subset": [str]}},
 "guard": "loop_breaker" | "off",
 "stack_hash": str, "standard_hash": str}
```

No secrets in this file. `stack_hash` identifies the stack the run used. `standard_hash` is the hash the writer considers the standard.
The page picks the standard stack in this order: `STANDARD-STACK.json` (`{"stack_hash": "..."}`), the `standard_hash` most of the
newest runs declare, the most common `stack_hash` of the newest runs. A run whose hash differs shows a "not comparable" badge;
a run without `stack.json` shows "stack unknown".

Recipe variants: runs of one model with different `engine.recipe_id` values are separate entries on the charts. The shortest recipe id
is the standard; a longer id that starts with it is labelled by the difference (`...-low` shows as `low`).

## Agent run records (optional fields)

* `bad_args` (int, per run): tool calls with a missing or invalid argument. Shown as bad args per run, `n/a` when absent.
* `final_source` (str, per A2A run, card 1114): where the final text came from: `history`, `artifacts`, `message` (a plain Message reply),
  `status_message` (the answer sits in `status.message`), `status_message_placeholder` or `none`. `no_trace` (bool): no trace events were
  found for the episode (no trace file, as for OpenClaw), so `steps` is 0 because it was not measured, not because the agent did nothing.
  The page shows such runs as "no trace" instead of "0 steps".
* An A2A task that completes with no reply text: OpenClaw ends some turns with a completed task whose only text is the placeholder
  "Agent completed without reply text". The harness records it as `final_source: status_message_placeholder` and keeps it as the transcript
  `final`, but scores it as empty text. The page labels a `gave_up` run with that source (older runs: an empty `final` and 0 steps) as
  "no reply text (agent completed empty)". Scoring is not changed: it still counts as not passed.

## Running the context ladder and stamping a run (card 1114)

The ladder runs on the engine host against the engine directly, after a recipe swap. `ladder.py`, `stamp.py` and `waitrun.sh` are installed in
`/usr/local/sbin` by the vllm role; `stack_gateway.py` is installed in the llm-bench composite directory on the gateway host.

1. On the gateway host: `python3 stack_gateway.py --out /tmp/stack-gw.json`, copy the file to the engine host as `/root/stack-gw.json` (once per
   gateway config change; it holds the effective sampling of the `chat` route, a config hash and agent image ids).
2. Swap the model with `recipe_swap.py <recipe> --label <label> --hold` (add `--no-bench` when speed rows already exist).
3. Stamp: `stamp.py <label> /root/bench-results/<label>-ladder` copies manifest and recipe and writes `stack.json`; it prints whether the stack
   is comparable (same hash as the standard) or not (for example a low reasoning effort variant).
4. Run: `waitrun.sh 25 ladder.py <label> /root/bench-results/<label>-ladder/ladder-<label>.json --model <gateway alias> --real-model <real name>`.
   `--model` is the alias agents use (`Inferact/Qwen3.8-27B-NVFP4`, which the gateway recipes list in `served_names`); `--real-model` is what the
   result file and the page show. Rungs above the model context are skipped with `--max-ctx <max-model-len>`.
5. Copy the folder to the results root as `<YYYYMMDD>-<HHMMSS>-<label>-ladder` (`manifest.json`, `stack.json`, `ladder-<label>.json`).

`waitrun.sh` exists because `vbench2.py` and `ladder.py` refuse a busy engine and real users keep it busy; it starts the command after two
minutes of idle. A held swap (`--hold`) gives up after 3 hours and restores production by itself: start every measurement inside that time.

The ladder is one tool call after a schema lookup (the deferred-tools pattern of the gateway) on top of a padded multi-turn history; it does not
measure long multi-step sessions. Agent runs through the gateway (`a2a_episodes.py`) share the engine with real users: their outcomes count, their
timings are not exclusive.

## The standard stack

A run is comparable when its `stack_hash` equals the `standard_hash`: gateway sampling of the repo (temperature 0.6, top_p 0.95, top_k 20,
max_tokens 32768, `reasoning_effort` dropped), the `loop_breaker` guard, and no default chat template kwargs on the engine. `stamp.py` and
`stack_gateway.py` hold these constants; change them together with `vars/model_config.yml`.

## The agent score (Verdict, Compare and Model views)

A score is built from cells, the same cells for every model:

* `agent x episode` for Agent Zero, Hermes, OpenClaw and control, empty search, blocked: value = pass rate x (1 - loop rate).
* one cell per ladder rung: value = tool-correct rate x (1 - loop rate).

The agent score is the mean of the BEST value per cell; a small hollow dot on a dashed line under it shows the mean of the LATEST value per cell.
A cell nobody measured is missing: it is never counted as zero, and a model with fewer cells than the others says `n of N cells`. A partial run
(`params.partial` in its agent file) is flagged. The scripted chat test is not an agent product and is not part of the score. The x axis of the
Verdict chart is decode speed of one request. Agent runs use the `loop_breaker` guard, so loop rates are measured with it on.

The Still to run strip and the Agents pane list the missing and the latest result per cell: repetitions, pass, loop, date, stack hash, bad args and no-reply-text counts.

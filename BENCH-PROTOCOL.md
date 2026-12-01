# Bench protocol: result files the page reads

The history page (`history.py` with `bench_ui.py`, `bench_charts.py`, `bench_ladder.py`) renders a results directory. Every run is a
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
| `ladder-<label>.json` | `ladder.py` | context ladder (new) |
| `stack.json` | the bench pipeline (new) | stack snapshot (new) |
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
* An A2A task that completes with no reply text: the page reads `transcripts/<target>__<agent>/a2a-<episode>-<n>.json`; an empty `final`
  on a `gave_up` run with 0 steps is labelled "no reply text (agent completed empty)". Scoring is not changed: it still counts as not passed.

## The total agent score (Compare tab)

A score is built from cells, the same cells for every model:

* `agent x episode` for Agent Zero, Hermes, OpenClaw and control, empty search, blocked: value = pass rate x (1 - loop rate).
* one cell per ladder rung: value = tool-correct rate x (1 - loop rate).

The dot is the mean of the BEST value per cell, the ring is the mean of the LATEST value per cell, and the arrow between them is the change.
A cell nobody measured is missing: it is never counted as zero. A model with fewer cells than the others is drawn hollow with an
`n/N cells` badge. The scripted chat test is not an agent product and is not part of the score. The x axis is single-stream decode speed
(toggle: agent episodes per hour). Agent runs use the `loop_breaker` guard, so loop rates are measured with it on.

The Coverage tab lists the latest result per cell: repetitions, pass, loop, date, stack hash, bad args and no-reply-text counts.

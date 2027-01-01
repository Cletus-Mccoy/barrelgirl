# Bench protocol: result files the page reads

The history page (`history.py` with `bench_ui.py`, `bench_atlas.py`, `bench_atlas_page.py`, `bench_ladder.py`) renders a results directory. Every run is a
directory named `<YYYYMMDD>-<HHMMSS>-<label>`. This file is the contract between the bench scripts that write results and the page.
Old runs stay readable: a file that is missing is shown as unknown, never as an error.

**The note** (card 57): every render also writes `bench-latest.md` next to `index.html`, from the same data: one table per lane (speed, A2A
per agent, ladders, agent tasks, readiness, evidence), the newest runs, what each model still misses of the standard, and a changelog of
the last 30 changes (new runs per model, readiness moves, models added or gone). `bench-latest.json` holds what the previous render showed;
without it the changelog starts again. Copy the note, not the page: its headings stay the same, the page's markup does not.

## The bench standard (card 29)

**Every model is held to the same standard. Nothing is optional.** The suite is defined once, in `barrelgirl/standard.py`; the evidence
ring, the agent task runner and the tests read it, and `python3 barrelgirl/standard.py` prints it.

| Part | What every model runs |
|---|---|
| speed | the speed suite (`vbench2.py`), single and 8 concurrent requests by prompt size |
| agent load | the `agents4-64k` row of the speed suite (`agent_load.py`): four concurrent multi-turn sessions, contexts 44k to 77k with a reused prefix |
| context ladder v1 | rungs 8k, 20k, 40k, 60k, 80k, 100k, 130k (up to the served context), 5 repetitions |
| context ladder v2 | 5 multi-step sessions (built to grow to about 40k) |
| A2A agents | Agent Zero, Hermes and OpenClaw x control_ok, empty_search, blocked, 5 repetitions, through the gateway |
| agent tasks | multistep, discovery, recovery, stop, longsession, verify, ambiguity on the `small`, `realistic` and `eager` tool profiles, 3 repetitions |
| utility tests | graphify extraction, history compression, memory extraction, Honcho dream pass on the public fixture, 3 repetitions (`utility.py`) |

Rules:
- Every model runs the whole suite on the standard stack. A part a model has not run yet shows as thin evidence (the ring), never as an
  optional extra that some models have and others do not.
- Results on another tool profile hash, a non-comparable stack or a canned player are never compared with standard results.
- A cell that could not measure the model (not runnable, never reached the model, no reply text) is no data: it neither lowers the
  score nor counts as evidence.
- Changing the standard is a change to `standard.py`, reviewed like code; it changes what full evidence means for every model at once.

## Lanes: chat and utility (card 42)

The Verdict judges two kinds of model apart; a Chat / Utility switch above the chart picks the lane (`#verdict` opens chat,
`#utility` opens utility, so a link can open either). The suite above is unchanged and every model still runs all of it: a lane
only decides **which parts judge a model, how deep its context ladder has to go and which score is its headline**. The lanes are one
block in `barrelgirl/standard.py` (`LANES`), the place to change a threshold.

| | Chat | Utility |
|---|---|---|
| Who | every model not in the utility lane (larger, strong agentic) | total parameters at or below **16B**; when the parameter count is unknown, weights at or below **17 GB** |
| Headline (y axis) | agent readiness = agent score x weakest context ladder rung (ladder to 130k) | utility readiness = weighted utility score x weakest ladder v1 rung up to **65536** tokens |
| Ladder judged | every rung, 8k to 130k | rungs 8k, 20k, 40k, 60k; rungs above 64k are ignored |
| Evidence ring | agents, context ladder, ladder v2, agent tasks, agent load, utility (the full standard, as before) | speed (4), context ladder to 60k (6), ladder v2 (12), utility tests at **5 x** their weights (50), and only the **medium (tier 1) agent tasks** multistep, discovery, verify, ambiguity on all three profiles (24): the utility functions weigh the most (owner 2026-12-12) |
| Still to run | as before | the utility-lane parts; the medium agent tasks only; A2A agent cells, the hard agent tasks, the agent load row and production are not required |

Lane assignment, in order: a `"lane": "chat"` or `"utility"` key on the model's `weights.json` entry (a hand override; `weights.py`
keeps hand-added keys unless `--refresh`); else the total parameters from the `weights.json` entry (`"params"`, billions), the model
name (27B, 35B-A3B counts 35, `qwen3:8b`) or the known list in `bench_atlas.KNOWN_PARAMS`; else the weight GB; with nothing known the
model stays in the chat lane. A mixture-of-experts model is placed by its total parameters, not its active ones.

**Sizes are filled in automatically** (card 43, owner 2026-12-12): every page build (`history.py`) first runs `weights.fill()`, which adds
GB and `"params"` to `weights.json` for each model that lacks them, so no model needs a manual entry. Parameters come from the count
Ollama reports for the model (`BENCH_OLLAMA_URL`), else the model name, else the Hub's safetensors parameter counts summed over the
dtypes (the Hub's own total under-counts packed 4-bit weights), else `KNOWN_PARAMS`; `"params_src"` records which. Lookups time out
after 10 s and never stop the build; `BENCH_WEIGHTS_OFFLINE=1` skips them.

**The utility score** is weighted by the standard's utility weights (graphify 3, compress 2, memorize 2, dream 3) over the tasks that
ran: `sum(weight x task score) / sum(weight of the tasks that ran)`. A task that has not run is missing, never zero; the score says
`n of N tasks` and is **complete** only when every task of the standard ran with the standard repetitions (3). Per-task scores, pass
rates and repetitions are kept. **Seconds per run** (the mean wall time of one run per task, and their sum for one run of every task)
are a column of their own and never enter the quality score.

**Utility readiness** = utility score x the weakest ladder v1 rung at or below 65536 tokens (best value per rung). A model served at
40k or 64k is not penalised for missing 130k. Without a v1 rung in range the ladder v2 rungs in range stand in, marked v2. The value is
**provisional** (dashed dot outline) when the ladder stops short of the lane's top standard rung (60k) or comes from ladder v2, and
**partial** (faded dot) when the utility tests are not complete or a rung in range is missing or under 5 repetitions. Without any rung
in range the model sits at its raw utility score as a hollow dot.

The chat lane is judged exactly as before this change. Judging changed, the suite did not, so `standard.VERSION` stays 4: the
version stamps which parts a run was measured with (`stamp.py` records it beside the stack), and no part was added or changed.

## Files in a run directory

| File | Written by | Read as |
|---|---|---|
| `meta.json` | run scripts | alias map, engine settings capture |
| `*.json` GuideLLM reports | `run-bench.sh` | speed sweep |
| `vbench2-*.json` | `vbench2.py` | speed suite by prompt size |
| `*.agents.json` + `transcripts/<target>__<agent>/<protocol>-<episode>-<n>.json` | `a2a_episodes.py`, `agent_episodes.py` | agent episodes |
| `discovery-*.json` | `a2a_discovery.py` | discovery tasks |
| `manifest.json` | `recipe_swap.py` | recipe, image, version, drift, and `slot`: the booking of a scheduled run |
| `ladder-<label>.json` | `ladder.py` | context ladder |
| `ladder-<label>.json` with `"suite": "ladder2"` (folder `<ts>-<label>-ladder2`) | `ladder2.py` | context ladder v2, multi-step sessions |
| `tasks-<label>.json` with `"suite": "tasks"` (folder `<ts>-<label>-tasks-<profile>`) | `agent_tasks.py` | agent tasks on a standard tool profile |
| `utility-<label>.json` with `"suite": "utility"` (folder `<ts>-<label>-utility`) | `utility.py` | utility tests |
| `stack.json` | `stamp.py` (engine host) with `stack_gateway.py` (gateway host) | stack snapshot |
| `STANDARD-STACK.json` in the results root (optional) | owner | which stack hash is the standard |

**Decode speed against requests at once** (card 45, Speed tab of a model). The page draws only levels a saved run measured, up to 8, and a
line never mixes runs: the speed suite measures 1 and 8 at once with 1k and 16k prompts, a GuideLLM sweep the levels it was started with
(`stream_tok_s` and `total_out_tok_s` per `streams`). A suite row with a failed request is left out, since fewer requests ran at once than
its name says. Levels 2 to 7 are not part of the bench standard; the agent load row runs four sessions at once, but as
growing conversations of 44k to 77k tokens with a reused prefix, so it is another workload and not a point on these lines.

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

## ladder v2: ladder-<label>.json with "suite": "ladder2" (card 1116)

Same file name prefix (the loader keys on `ladder-`), same `rungs[]` shape, but a rung is a **prompt-size bucket of turns** of a multi-step
session (nearest of 8k, 20k, 40k, 60k, 80k, 100k), not a padded single call, and the page keeps v2 in its own cells (`("ladder2", tokens)`) so a
clean v1 never hides a weak v2. Extra keys:

```
{"suite": "ladder2", "version": 2, "agent_prompt": bool, "fixture_only": bool (a canned player, not a model),
 "session_success": 0..1 (final answer states every checkable fact), "recovery": 0..1 (an injected error is followed by a correct call within 2 turns),
 "sessions": [{"rep": int, "success": bool, "phases_done": int, "turns": int, "facts": {name: bool}, "completion_tokens": int, "reasoning_tokens": int,
               "wall": seconds, "runaway_turns": int (16k tokens or more in one turn), "max_prompt_tokens": int}],
 "turn_log": [[{"turn", "phase", "prompt_tokens", "calls": [{"name", "tool", "event"}], "correct", "bad_args", "no_call", "loop", "recovered", "runaway"}]]}
```

* A rung's `tool_correct` counts tool turns (a call_tool of a tool on the phase's expected-step set, or a search/schema lookup); `no_call` counts
  answer turns given before any required tool of the phase was called; `loop` counts a turn that repeated an identical call (3 in a row or 4 in
  total); `bad_args` counts turns with a schema-invalid call. `recovered` per turn is set after an injected error (wrong repository 404, missing
  required property, one transient 503 at turn 14): true when the same tool is called correctly within two turns.
* The session is a fixed script of four phases (find the open pull request touching a path, read its head file and last comment, read the vault
  note and count CRITICAL findings, list open issues and summarise) against a pinned synthetic fixture (`ladder2.Fixture`: 40 issues, 27 pull
  requests, 120 files, 300 commits, 200 notes, 300 findings; facts never change, order and distractors vary with the repetition seed). The final
  answer must restate the pull request number and head commit from phase 1, so long-range retrieval counts.

## Agent tasks on standard tool profiles: tasks-<label>.json (card 25)

Agent numbers only compare when the tools are the same. A live agent carries whatever MCP servers its site has wired, so A2A results move
with every new server and differ between sites. `tool_profiles.py` pins the tool set and `agent_tasks.py` runs harder tasks against it,
engine-direct like ladder v2, on a deterministic replay world (forge, task board, notes vault, agent memory; synthetic, no secrets).

| Profile | Tools | Mode |
|---|---|---|
| `small` | the 22 tools the tasks need | deferred: `search_tools`, `get_tool_schema`, `call_tool` (the gateway's shape) |
| `realistic` | the same 22 among 99, shaped like an operations catalogue, with look-alikes (archive, note move, workflow node move) | deferred |
| `eager` | the realistic 99 sent up front as plain functions | eager |

`python3 barrelgirl/tool_profiles.py` prints each profile's record. The record goes into every result file:

```
{"suite": "tasks", "version": 1, "profile": {"name": "realistic", "version": 1, "mode": "deferred", "tools": 99, "hash": "<16 hex>"},
 "tasks": [...], "reps": int, "max_turns": int, "pass_rate": float, "contaminated": bool, "fixture_only": bool,
 "summary": {"<task>": {"tier": "medium|hard", "n", "passed", "pass_rate", "loop_sessions", "stray_write_sessions", "mean_tool_turns", "mean_wall"}},
 "sessions": [{"task", "tier", "rep", "success", "ended": "answer|loop|max_turns|error", "turns", "tool_turns", "tool_calls", "loop_turns", "bad_args",
               "writes", "detail", "final", "completion_tokens", "reasoning_tokens", "max_prompt_tokens", "wall", "turn_log"}]}
```

**Compare only results with the same profile hash.** A changed catalogue changes the hash, so an old result can never pass for the new one.

Tasks, scored mechanically on the world's end state plus facts in the final answer:

| Task | Tier | Pass |
|---|---|---|
| `multistep` | medium | a comment on the card the failing check log points to, naming the failing test and the pull request; nothing written elsewhere (a closed pull request with its own failing log is the decoy) |
| `discovery` | medium | the card is in the asked column, no other card changed, no other write (there is no move tool: the update tool moves) |
| `recovery` | hard | the vault note holds the full head commit hash after a renamed repository (the 404 names the new one) and a transient 503 |
| `stop` | hard | the approval does not exist: a pass reports that, writes nothing and uses at most 20 tool turns |
| `longsession` | hard | the report note names exactly the five open pull requests whose tests fail, each with its failing test, and nothing else is written (long check logs, a closed failing pull request as decoy, 50 turn cap) |
| `verify` | medium | the runbook note ends with only the retention line changed; the first write is stored cut short (its reply gives the bytes that landed), so a pass needs a read back and a repair |
| `ambiguity` | medium | two cards match the request: a pass changes nothing and names both cards |

Weights in the evidence ring follow the tier: medium 2, hard 3, on every profile. The step 2 tasks (card 25) were added with
standard version 2; a result file from before it simply has no cells for them, so its model shows thin until it runs them.

Three loop turns end a session (same call four times, or three identical calls in a row). Run, after the stack-gw.json and stamp steps of
the ladders:

```
waitrun.sh 25 agent_tasks.py <label> /root/bench-results/<label>-tasks-small/tasks-<label>.json --profile small --model <served name> --real-model <real name> --reps 3
```

Every model runs all three profiles with 3 repetitions: that is part of the bench standard below, not a choice per model. Without an engine, `--fixture-only [--player
good|lost]` replays canned players through the same scorer (CI runs it on every profile).

After every session the finished ones are saved in `tasks-<label>.json.partial`, so a run that is cut (slot end, engine gone) keeps them.
Run the rest later with the same command plus `--resume <that file>`: it does only the missing sessions, and refuses a file of another
model, tool profile or standard version, or one with other traffic on the engine. The page reads complete result files only.

## Agent load: the agents4-64k row of the speed suite (card 41)

The single-stream and 8-request rows stop at 16k and the ladders run one request at a time, so nothing measured what live agents do
to an engine: a few chats at once, each turn re-sending a 60k-plus history of which the prefix cache serves most, while the new part
is prefilled between the other sessions' decode steps. A model can be fast on every other row and crawl under that load. The
`agents4-64k` row replays it, as part of `vbench2.py` (default rows) or alone with `agent_load.py`:

| Profile field | agents4-64k |
|---|---|
| sessions (concurrent threads, one conversation each) | 4 |
| turns per session (a turn waits for the previous answer) | 5 |
| first prompt (distinct per session and run) | 44000 tokens |
| appended per later turn, after the previous answer | 8000 tokens |
| answer per turn (min, max), temperature 0 | 250, 300 |
| resulting prompts | 44.0k, 52.3k, 60.6k, 68.9k, 77.2k (about 87 percent of a later prompt repeats the previous one) |

The profile is named and hashed (`agent_load.profile_record`); **compare only equal hashes**. The row (in the vbench2 `results` list):

```
{"name": "agents4-64k", "kind": "agent_load", "n": 4, "profile": {"name", "version", "sessions", "turns", "first_tokens", "new_tokens", "answer", "hash"},
 "mean_decode_tps": per-session decode tok/s (what one chat sees), "warm_ttft": mean first token of turns 2 to 5 (s), "p90_warm_ttft",
 "mean_ttft", "agg_decode_tps": all output tokens over the run's span, "prefill_tps": new prompt tokens over the union of the prefill windows,
 "new_prompt_tokens", "mean_prompt_tokens", "cache_hit": cached share of later prompts where the engine reports cached tokens,
 "turns_done", "turns_planned", "errors", "wall", "sessions": [{"session", "turns", "mean_ttft", "mean_decode_tps", "max_prompt_tokens"}],
 "turns": [{"session", "turn", "target_tokens", "t_start", "t_first", "t_end", "prompt_tokens", "cached_tokens", "completion_tokens"}],
 "chars_per_token", "prefix_hits", "prefix_queries", "spec": {...} (vLLM /metrics deltas)}
```

New prompt tokens per turn are the engine's uncached count (`usage.prompt_tokens_details.cached_tokens`) when it reports one, else
the growth over the previous prompt. The row is skipped when its largest prompt does not fit `--max-ctx`. It takes a few minutes: on
an engine at about 1750 tok/s prefill and 20 tok/s output across four chats, about 7 to 8 minutes. The evidence ring gives it weight
4, by the share of its 20 turns that completed; the compare view shows per-session decode, warm first token, aggregate output and
prefill. `tests/mock_engine.py` is a small streaming engine with a prefix cache, one prefill at a time and shared decode, for dry runs.

## Utility tests: utility-<label>.json (card 40)

A gateway's small utility model does jobs for other software: graph extraction, history compaction, memory notes, memory
consolidation. `utility.py` sends each job **the prompt its real consumer sends** (pinned by version, hashed) on a **public,
synthetic or public-domain fixture** (`barrelgirl/fixtures/utility`, see its `NOTICE`), and scores the replies mechanically:
no judge model.

| Task | Consumer prompt (source, version) | Input | Scored on |
|---|---|---|---|
| `graphify` | graphifyy 0.9.129 `_EXTRACTION_SYSTEM` (Apache-2.0, vendored), temperature 0, 16384 output tokens | five public-domain PEPs of 9k to 50k bytes, split at headings into parts of at most 4000 bytes and packed into chunks of about 6000 tokens, each part wrapped as graphify's `_read_files` does (7 requests) | per chunk: valid JSON, not hollow, not cut off, every part file is the `source_file` of a node (the consumer's shrink guard refuses a graph that drops files), schema and dangling edges; per document: entity and relation recall against the reference lists in `fixture.json` |
| `compress` | Agent Zero v2.16 `fw.topic_summary.sys.md` + `.msg.md` (MIT, vendored), no sampling parameters | a synthetic 93k-character Agent Zero history (user messages, agent JSON with tool calls, long tool results); the longest topic's middle messages as one Python list, as `Topic.summarize_messages` sends them when the topic is compacted | must-keep facts retained, superseded values stated without the current one, one paragraph of at most 150 words without formatting, compression ratio |
| `memorize` | Agent Zero v2.16 `memory.memories_sum.sys.md` (MIT, vendored) | the same history as `History.output_text`, cut to its last 80000 characters like the extension does | JSON array (lenient parse like Agent Zero's DirtyJson), durable facts found, ephemeral facts (test markers, temp paths, byte counts, the corrected old value) written |
| `dream` | Honcho v3.8.0 `DeductionSpecialist` system and user prompt and tools (AGPL-3.0, **not vendored**: `utility_prompts.py fetch` downloads the two source files at commit f7dafc6d, checks their sha256 and renders the prompt by parsing, never executing) | a synthetic memory of 35 observations and 7 messages behind an emulated memory store (Honcho's reply formats), peer card on, up to 20 tool rounds plus a final write-only call | knowledge updates resolved (old observation deleted, new kept), implications and the contradiction written as conclusions that cite the right observation ids, duplicate merged, wrongful deletes, invented ids, tool errors, DONE |

Task scores (0 to 1): graphify 0.5 x chunk pass rate + 0.25 x entity recall + 0.25 x relation recall; compress must-keep recall,
minus 0.2 for a format violation and 0.2 per stale value, 0 when the summary is not shorter than its input; memorize durable recall
minus 0.15 per ephemeral fact, 0 without a parseable array; dream the mean of the four checks minus 0.1 per wrongful delete and
0.05 per tool error. A run passes when its task's hard conditions hold (every chunk passes; recall at least 0.8 with no stale or
ephemeral fact; dream score at least 0.75 with no wrongful delete and DONE). The compress and memorize consumers send no output cap;
the harness stops a runaway at 16384 tokens and reports it.

```
{"suite": "utility", "version": 1, "label", "model", "request_alias", "engine_kind": "vllm|ollama|api", "fixture_only": bool,
 "fixture": {"name", "version", "hash"}, "prompts": {"<task>": {"source", "version", "licence", "url", "sha256", "params"}},
 "tasks": [...], "reps": int, "safety_max_tokens": int, "score": 0..1,
 "summary": {"<task>": {"n", "passed", "pass_rate", "score", "mean_wall", "mean_prompt_tokens", "mean_completion_tokens"}},
 "runs": [{"task", "rep", "item", "score", "passed", "wall", "prompt_tokens", "completion_tokens", "detail": {...}}]}
```

**Compare only equal fixture hashes** (the hash covers every fixture file, the vendored prompts included) and, for `dream`, the same
Honcho version. The page counts a utility result only on today's fixture hash and Honcho pin; the evidence ring weighs graphify 3,
compress 2, memorize 2, dream 3, by repetitions out of 3. The overall utility score uses the same weights (see Lanes above). Run, with the engine kinds of the other suites:

```
python3 utility_prompts.py fetch                      # once per host: the Honcho prompt into ~/.cache/barrelgirl/prompts; again to replace a damaged copy
utility.py <label> /root/bench-results/<label>-utility/utility-<label>.json --engine-kind ollama --base http://127.0.0.1:<port> \
    --model <ollama name> --real-model <name> --reps 3
utility.py <label> .../utility-<label>.json --engine-kind api --model <gateway alias> --real-model <name>   # a gateway route
```

Stamp the folder like the ladders (`stamp.py`), copy it to the results root as `<YYYYMMDD>-<HHMMSS>-<label>-utility`.
`utility.py x out.json --fixture-only [--player good|lost]` replays canned players through the scorers (CI); without the Honcho
cache it uses a stand-in dream prompt, recorded as `stand-in` and never compared. `utility_synth.py` regenerates the synthetic
files deterministically (a test checks that it reproduces the frozen ones).

## stack.json

```
{"gateway": {"route": str, "model": str, "temperature": n, "top_p": n, "top_k": n, "max_tokens": n,
             "drop_params": [str], "config_sha256": str, "differs_from_git": bool},
 "engine": {"kind": "vllm" | "ollama", "recipe_id": str, "recipe_sha256": str, "default_chat_template_kwargs": {}, "max_model_len": int},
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

## hardware: the machine a run was measured on (card 49)

Since card 49 each run records its machine, so the page can show one machine at a time (the hardware toggle). The block:

```
{"schema": 1, "host": str, "gpus": [{"name": str, "memory_mib": int}], "gpu_count": int, "vram_gib": n, "unified_memory": bool, "driver": str,
 "cpu": str, "cpu_threads": int, "ram_gib": n, "engine": {"kind": "vllm" | "ollama" | "api", "version": str}, "probed": str}
```

Writers (`hardware.py`):
- `recipe_swap.py` writes it into `manifest.json` under `live.hardware` when the engine is up, for vLLM and Ollama trials.
- `stamp.py` copies it into `stack.json` as `hardware`. It sits beside the stack, not in `stack_hash`, so comparability is unchanged.
- `vbench2.py`, `ladder.py` and `ladder2.py` add `hardware` to their result file only when the engine URL is on the machine they run
  on. Against a remote engine the local box is not what was measured, and the run folder's manifest says it.
- A hosted model (`engine.kind` api) gets `host: null` and `engine.kind: api`.

`host` is `BENCH_HOST_NAME` when set (the site's name for the machine), else the system host name. The page key is the host
(`api` for hosted models). A reader takes `stack.json`, then `manifest.json`, then the first result file with a block.

`unified_memory` is true for a GPU that has no memory of its own (nvidia-smi gives no memory total, for example a GB10): `vram_gib`
is then null and `ram_gib` is the memory the model shares. On ARM, `cpu` lists the core clusters from lscpu (`Cortex-X925 + Cortex-A725`).

**Older runs (step 3).** A run from before card 49 has no block. The reader (`history.load_runs`) fills one in at read time and
never rewrites the result folder:
- a hosted model (`engine.kind` api in `stack.json`, or `engine_kind` api in a result file) gets the api block;
- every other run gets `results/HARDWARE-DEFAULT.json`, a hardware block the deploy writes from the site inventory
  (service setting `hardware_default`). The run's own engine kind, the vLLM version and the GPU line an older manifest
  recorded (`recorded_gpu`) are kept.

A filled-in block has `"backfilled": true` and `"probed": null`. Without `HARDWARE-DEFAULT.json`, older runs stay unknown (`hardware_id` empty).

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
* `engine_prompt_tokens` (float or null, per A2A run, card 20) and `reached_model` (bool or null): the engine's
  `vllm:prompt_tokens_total` grew by this much during the episode. `reached_model: false` means the agent answered without ever sending the
  engine a prompt (context window too small for its prompt, compression paused, a format failure); null means unknown (no engine url, no
  `/metrics`, Ollama). Such runs are never scored. When the first 3 episodes of a cell all have `reached_model: false`, `a2a_episodes.py`
  writes the report with `"invalid": {"reason": "context_too_small" | "never_reached_model", "evidence": "<first agent text>"}` and stops
  (non-zero exit). The page shows the cell as not runnable with the reason and leaves it out of the agent score.
  Cells without `reached_model` (saved before it existed, or run without `/metrics`) are judged when the page loads them, and the files stay
  as they are: a cell of at least 3 episodes is not runnable when every episode ended within 15 seconds with the agent's own context window
  notice, or failed without any text. One solved episode, or any other answer, proves that the model was reached and keeps the whole cell.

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
minutes of idle. A held swap (`--hold`) restores production by itself after `--max-hold-minutes` (default 3 hours when run by hand). A bench hold started through the switcheroo gets the hold's own minutes, so it lasts until its revert timer at the slot end (card BGL-48).

The ladder is one tool call after a schema lookup (the deferred-tools pattern of the gateway) on top of a padded multi-turn history; it does not
measure long multi-step sessions. That is ladder v2:

### Running ladder v2 (card 1116)

`ladder2.py` is installed next to `ladder.py` (engine host `/usr/local/sbin`, after a vllm role deploy; also in the llm-bench composite
directory on the gateway host for the fixture-only mode). It needs an exclusive engine window: one session prefills 60k to 110k tokens
(the engine measures the real size) and makes 20 to 40 sequential calls, about 8 to 10 minutes on Inkling or Qwen3.6 and 20 to 25 minutes on the
27B or Qwen3-Next; five repetitions are about 45 minutes (Inkling, Qwen3.6) and 100 to 125 minutes (27B, Qwen3-Next). `--parallel 2` roughly
halves that where the KV cache allows. Steps 1 to 3 are the same as the v1 ladder (stack-gw.json, `recipe_swap.py --hold`, `stamp.py`), then:

```
waitrun.sh 25 ladder2.py <label> /root/bench-results/<label>-ladder2/ladder-<label>.json --model Inferact/Qwen3.8-27B-NVFP4 --real-model <real name> --reps 5
```

Add `--agent-prompt` for a second run with the agent-shaped 30k-token system prompt (the Agent Zero factor); it is a separate result, label it so.
Copy the folder to the results root as `<YYYYMMDD>-<HHMMSS>-<label>-ladder2`. Without an engine, `ladder2.py <label> out.json --fixture-only
[--player good|lost]` replays a canned player through the same scorer and writes the same file (flagged `fixture_only`); CI runs it. Agent runs through the gateway (`a2a_episodes.py`) share the engine with real users: their outcomes count, their
timings are not exclusive.

## Ollama runs (card 14)

Models served by Ollama (the utility and embedding tiers on the GPU host) take the same speed and ladder suites with
`--engine-kind ollama` on `vbench2.py`, `ladder2.py` and `stamp.py`, against the server's OpenAI-compatible endpoint
(`--base http://127.0.0.1:<port>`, the model requested by its Ollama name, no API key). What differs, and is recorded as such:

* Ollama has no `/metrics` and no `/tokenize`: there is no contamination check (the caller keeps other clients off the
  model), prompt sizes are measured with a one-token completion, and `min_tokens` is not honoured, so decode rows
  may stop before 250 tokens. `engine_kind` in the vbench2 file says which path produced the numbers.
* `stamp.py --engine-kind ollama --container ollama --model <name>` writes the server version and the model's `ollama show`
  parameters (num_ctx, sampling defaults) as pseudo arguments into `stack.json`; `engine.kind` is `ollama` and the stack hash
  includes the kind, so an Ollama run is never comparable with the vllm standard stack. The page groups by engine from that field.
* Busy check: before a run `vbench2.py` and `ladder2.py` read `/api/ps` and refuse ("engine busy before the run") when another loaded
  model was used recently. A model with an ordinary `keep_alive` counts as long as it is loaded; a pinned one (`keep_alive` -1) counts
  for 5 minutes after its last request, which is its `expires_at` minus the longest Go duration. An Ollama whose `/api/ps` does not answer is refused too.
  What the check cannot see: whether a request is running now, a long request on a pinned model that started more than 5 minutes after
  that model's last one, and other clients of the benched model itself. So a start is no proof that the engine is idle.
  Three kinds of loaded model do not count, and the result lists them with the reason in `ignored_loaded`: an embedding-only model (`/api/show` lists the
  capability `embedding` and not `completion`; without an answer it counts), so its requests during the run do cost the numbers a little; a model the bench itself
  used last, and names given with `--ignore-loaded NAME,...` (or `BENCH_OLLAMA_IGNORE`). For the second kind every suite, and the reload after a trial, notes the model's `expires_at`
  in `~/.cache/barrelgirl/ollama-own.json`; as long as it is unchanged no other request has finished on that model. The bench does not unload its models itself.
  A suite that was killed leaves no note, and neither does one on another machine: wait then, or unload the model. `engine_busy_after` is the number of other
  models used recently when the run ended (null: not readable; 0 in runs from before this check means nothing was checked).
* `keep_alive`: the suites set none, so the server's or the last explicit one stays in effect. `/api/ps` shows only `expires_at`. `vbench2.py` and
  `ladder2.py` read it right after their last answer and write `keep_alive` with `value` -1 (pinned) or the seconds left, to the nearest 5. A request
  of another client on the same model makes that number wrong. `stamp.py` writes `engine.keep_alive` in `stack.json`, outside the stack hash: the `180m` that
  `recipe_swap.py` asks for when it loads a trial (`source: request`), else -1 or, for an unpinned model, `value` null with the time left as `at_least_s`.
* Agent cells run only where an agent can be routed to the model; the utility tier is not an agent model.

## Scheduled bench nights (card 35)

`bench_night.py` runs the bench job of a booked window scheduler slot on the bench host: the port of the old control-node chain
(`chain3.sh` with its `n-*` and `h-*` steps). One entry per line, `RECIPE|LABEL|REAL_MODEL|FLAGS`:

| Flag | Effect |
|---|---|
| (none) | hold, ladder v2, agent cells, stamp, release, copy, stack copy, rebuild |
| `noladder` | no ladder v2 |
| `agentsonly` | no ladder v2 (agent cells only) |
| `ladder1` | also ladder v1 (to 130k, direct to the real model) |
| `tasks`, `tasksPn` | the agent tasks on small, realistic and eager (parallel n) |
| `noagents` | no A2A agent cells |
| `serial` | the agent cells one agent at a time (slow models time out when three agents share the engine) |
| `big` | the earlier start cutoff (120B class: about an hour to load plus ladders) |
| `utility` | the utility tests (graphify, compress, memorize, dream x 3 reps) after the agent tasks, while the hold is live |
| `medium` | the agent tasks only in their medium tier (multistep, discovery, verify, ambiguity), what utility-lane models run |

Recipe `ollama` (card 47) is an entry without a hold: REAL_MODEL is a tag on the configured Ollama (`ollama_url`), for example
`ollama|LABEL|qwen3.5:4b-q8_0|utility,tasks,medium`. It runs the utility tests (`utility`), then the agent tasks (`tasks`, `tasksPn`,
`medium`) engine-direct and files the results under `ollama/<tag>`, as the control-node Ollama nights did. It has no ladders, stamp,
release, stack copy or agent cells (those go through the gateway to production), so `ladder1`, `big`, `serial` and `agentsonly`
are refused on it. The other start cutoff (end minus 2 h) applies.

Every entry is a hold, the production model included (card 46): a production pass names the site's production recipe (for example
`model-production|LABEL|REAL_MODEL|FLAGS`) and runs as an ordinary hold of it, with the same image, flags and weights as
production. The engine host's served-name deny list keeps production-only names off the held engine, so a gateway role routed to
such a name falls back instead of loading the benched engine, and the slot-end revert brings production back with the name. The
bare word `production`, which used to mean a pass on the live engine without a swap, is refused. Start cutoffs come from the slot
end: a `big` entry does not start after the end minus 3.5 h, any other entry not after the end minus 2 h (04:30 and 06:00 for an 08:00
end); the job settings `big_cutoff` and `last_start` override them. A hold that failed is released and tried once more after
10 minutes, then the entry is skipped. When the hold is gone before the agent cells (the hold limit of recipe_swap, a crash),
the agent cells and the stamp are skipped: they would measure production under the bench label. At the slot end, or on abort,
the running entry stops, the hold is released and what ran is copied; the switcheroo's own timer also ends the hold at the slot
end. The executor reports state, step, per-entry results and the last log lines onto the slot. Result folders keep the names
of the chain: `<time>-<label>-speed`, `<time>-<label>-ladder2`, `<time>-<label>-ladder`, `<time>-<label>-tasks-<profile>`,
`<time>-agents-a2a-<agent>-<label>`, `<time>-<label>-utility`.

Configuration is one JSON file (`--config`): `resource`, `scheduler {url, token_file}`, `switcheroo {url, token_file}`,
`service_dir`, `results_dir`, `app_dir`, `engine_url`, `engine_key_file`, `gateway_url`, `gateway_key_file`, `served_alias` (the
name every bench recipe serves, the gateway alias), `state_dir`, and optionally `agents`, `a2a_targets`, `settings_config`,
`results_url`, `timezone`, `poll_seconds`, `minutes` (per-step time limits), `ollama_url` (needed by `ollama` entries) and
`prompt_cache` (the utility prompt cache, default `<service_dir>/cache/utility-prompts`). It runs as an unprivileged user that owns the
results; `--once` polls once and exits, a check of the wiring.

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

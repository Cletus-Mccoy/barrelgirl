# Serving recipes

The recipes of a site live in that site's inventory (`inventory/llm-bench-recipes/*.yml`), because they name hosts and paths. The role copies them to the service directory. This repo holds the tool (`files/bench_recipe.py`), this schema description and a neutral example (`fixtures/example-recipe.yml`). The inventory CI validates its recipes with `bench_recipe.py validate`.

One file per way a model is served for benchmarking. Recipes are the source of truth for "what ran"; results point to them.

- `id` equals the file name. `serve.served_names[0]` is the real model name (archival and bench labels use it); later names are gateway routing aliases.
- `provenance.state` is `captured` (a launcher wrote it from the live engine) or `reconstructed` (written down afterwards from scripts and logs).
- `engine.image_digest: null` means not pinned; the launcher records the resolved digest in the run manifest.
- `engine.kind`: `vllm` (default command line) or `tensorfold` (card 31): TensorFold's own CLI, `docker-run` launch only. The launcher sets
  `--entrypoint tensorfold-native` and runs `serve <model> --host 0.0.0.0 --port <port> --name <served_names[0]> --alias <each further name>`
  followed by `serve.args` (for example `--context`, `--parallel auto`, `--no-update-check`, `--api-key-file /run/secrets/api_key`).
  No `VLLM_API_KEY` is passed: mount the key file in `serve.mounts` and name it in `serve.args`. Set `serve.container_name`; the image
  runs as uid 1000 and writes its own state into `HF_HOME`, so mount a cache it may write or run it with `--user` in `serve.docker`.
- `extra:` is free-form, for information added later without a schema change.
- A change to a recipe is a new hash. Never edit a recipe to describe a different setup: add a new file.

`files/bench_recipe.py` validates recipes (`validate`), prints the launch command (`docker-run`) and writes `manifest.json` and `recipe.json` into a result directory (`stamp`).
The manifest records the recipe id and hash, the git commit, the live facts, and any drift between them. A run with drift is marked not clean.

## Ollama model trials (card 30)

`engine.kind` is `vllm` (launch `compose-serve` or `docker-run`) or `ollama` (launch `ollama-model`). An Ollama recipe is a model
trial inside the running production Ollama: no image, no docker, no args.

```yaml
schema: 1
id: qwen3-14b-ollama-32k
title: Qwen3 14B in Ollama, 32k context
host: gpu-host
model: { name: "qwen3:14b", source: ollama }   # already in the host's Ollama; a trial never pulls
engine: { kind: ollama, launch: ollama-model }
serve:
  served_names: ["qwen3:14b"]
  args: []
  parameters: { num_ctx: 32768, temperature: 0.6 }   # Ollama model parameters, as in a Modelfile PARAMETER line
thinking: {}
provenance: { state: reconstructed }
```

`recipe_swap.py` creates the trial name (`--trial-name`, default `bench-trial`) from the model with those parameters through
Ollama's create API, loads it, benches it with the `ollama` engine kind, holds it, and deletes the trial name on restore.
The trial shares GPU memory with whatever else is loaded. On a host that caps loaded models (`OLLAMA_MAX_LOADED_MODELS`) Ollama unloads production models to make room; a production request then loads its model back, which can unload the trial. Restore loads back every model that was loaded before the trial, pinned again when it was pinned (card 32).

`recipes.py from-ollama RESULTS` drafts a recipe for every Ollama model whose saved runs have a `stack.json`: the host, the model name and
the parameters the server reported (card 14). `--dry-run` only lists them. A draft is not offered for a trial until `recipes.py adopt ID`.
A model that already has a recipe on that host is left alone. A missing `num_ctx` means the run recorded none, so the server's default applies. `keep_alive` goes into the
recipe as `serve.keep_alive` when that same run recorded one, with the record it came from in `extra.keep_alive`; runs from before it was
recorded give none. `-1` is pinned, a number is seconds. It describes how the model was kept loaded; a trial does not apply it and keeps its own `180m`.

## Variants (card 1114)

A variant is a separate recipe file whose id extends the base id; the bench page shows it as its own line, labelled by the difference.

- `<base>-gw`: the base recipe plus the gateway alias `Inferact/Qwen3.8-27B-NVFP4` in `serve.served_names`. Agents and the gateway chat route ask the
  engine for that name, so a model that does not serve it fails every agent request (HTTP 404). Use it for any agent benchmark of a model other than the production one.
  Keep the real model name first: results and labels use `served_names[0]`.
- `<base>-gw65k`: a gateway variant with `--max-model-len=65536`. The gateway chat route asks for `max_tokens` 32768, so a 32k context rejects every agent request (HTTP 400 at 0 steps).
- `<base>-low`: the base recipe plus `--default-chat-template-kwargs={"reasoning_effort": "low"}` (a default only; a request can still set its own). Its stack hash differs from the standard,
  so it is shown as not comparable on purpose.

## Recipe store (database-first, owner decision 2026-12-04, Homelab card 1198, barrelgirl card 11)

Recipes move from files in the inventory to a store: the tables `recipes` and `recipe_versions` in `bench.sqlite`, written and
read by `barrelgirl/recipes.py`. `history.py` rebuilds the result tables of that file from the run folders on every page
render; it carries the two recipe tables over from the previous file (they are primary data, the results are derived) and
writes `run_recipes` (run, recipe id, recipe sha256, store version, clean) from each run's `manifest.json`, so a result joins
its recipe version by hash in one database. `bench.sqlite` is already in the scheduled database dumps of the site.

- `recipes`: id, state `draft` / `adopted` / `retired`, current version, host, model, title, timestamps. `recipe_versions`:
  id, version, hash, the recipe as canonical JSON, note, source, created. Every change is a new version; nothing is deleted.
  The hash is `bench_recipe.recipe_hash`, the validation `bench_recipe.validate`, the same as for files.
- `recipes.py import <dir>` brings the old YAML files in once (adopted, with their file path and git commit as source).
  `add FILE [--draft]` stores a new or changed recipe, `list`, `show ID [--version N]`, `versions ID`, `export ID OUT`,
  `adopt ID`, `retire ID`, `docker-run ID`. `--db PATH`, else `$BENCH_RECIPES_DB`, else `<results dir>/bench.sqlite`.
- Launching from the store: `recipes.py show ID > recipe.json` on the bench host, then on the engine host
  `recipe_swap.py ID --recipe-file recipe.json --recipe-version N ...`. The manifest's `recipe_git` then records the store
  and the version instead of a git commit; `recipe.json` next to the result keeps the run reproducible when the store is away.
  An API and the switcheroo UI replace the copy step later (the switcheroo card).
- The file-based path (`--recipes-dir`) keeps working for sites that still deploy recipe files; the inventory folder of this
  site is retired once the import has run.

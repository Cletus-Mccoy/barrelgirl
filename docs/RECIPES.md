# Serving recipes

The recipes of a site live in that site's inventory (`inventory/llm-bench-recipes/*.yml`), because they name hosts and paths. The role copies them to the service directory. This repo holds the tool (`files/bench_recipe.py`), this schema description and a neutral example (`fixtures/example-recipe.yml`). The inventory CI validates its recipes with `bench_recipe.py validate`.

One file per way a model is served for benchmarking. Recipes are the source of truth for "what ran"; results point to them.

- `id` equals the file name. `serve.served_names[0]` is the real model name (archival and bench labels use it); later names are gateway routing aliases.
- `provenance.state` is `captured` (a launcher wrote it from the live engine) or `reconstructed` (written down afterwards from scripts and logs).
- `engine.image_digest: null` means not pinned; the launcher records the resolved digest in the run manifest.
- `extra:` is free-form, for information added later without a schema change.
- A change to a recipe is a new hash. Never edit a recipe to describe a different setup: add a new file.

`files/bench_recipe.py` validates recipes (`validate`), prints the launch command (`docker-run`) and writes `manifest.json` and `recipe.json` into a result directory (`stamp`).
The manifest records the recipe id and hash, the git commit, the live facts, and any drift between them. A run with drift is marked not clean.

## Variants (card 1114)

A variant is a separate recipe file whose id extends the base id; the bench page shows it as its own line, labelled by the difference.

- `<base>-gw`: the base recipe plus the gateway alias `Inferact/Qwen3.8-27B-NVFP4` in `serve.served_names`. Agents and the gateway chat route ask the
  engine for that name, so a model that does not serve it fails every agent request (HTTP 404). Use it for any agent benchmark of a model other than the production one.
  Keep the real model name first: results and labels use `served_names[0]`.
- `<base>-gw65k`: a gateway variant with `--max-model-len=65536`. The gateway chat route asks for `max_tokens` 32768, so a 32k context rejects every agent request (HTTP 400 at 0 steps).
- `<base>-low`: the base recipe plus `--default-chat-template-kwargs={"reasoning_effort": "low"}` (a default only; a request can still set its own). Its stack hash differs from the standard,
  so it is shown as not comparable on purpose.

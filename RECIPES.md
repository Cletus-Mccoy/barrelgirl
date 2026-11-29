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

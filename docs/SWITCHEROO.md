# Switcheroo

Swap the engine to a stored recipe for a fixed time, watch it come up, and get production back automatically. It runs on the engine
host, next to `recipe_swap.py`, which does the actual swap.

## Two processes, one boundary

| | `switcheroo.py` | `switcheroo_exec.py` |
|---|---|---|
| runs as | its own unprivileged user | root, one shot per spool change (systemd path unit) |
| docker | none | through `recipe_swap.py` only |
| network | tailnet address, bearer token, listed CORS origins | none |
| does | status, policy pre-check, queues a request file | checks the request again, starts or stops the swap |

The network side can only write a JSON file into `STATE/spool`. The root side reads it without following links, deletes it and
checks it again from scratch against `swap_policy.py` and the site policy file (owned by root, not writable by anyone else). A broken
or hostile request is refused and costs nothing. Stealing the token gives you only a swap to an allowed recipe, at most
`max_minutes` long. It never gives you a shell, a mount, a docker flag or an image the site did not list.

## The site policy

`/etc/switcheroo/policy.json`, rendered by the deployment. Keys and their defaults are in `swap_policy.DEFAULTS`; an unknown key
is an error. A site lists its images (repository or repository:tag), exact docker flags, exact mounts, the forbidden production
container name, the HF cache and the folders local weights may live in. A recipe whose weights are not already on the host is
refused, so the switcheroo never downloads a model and never fetches new remote code. `swap_policy.py POLICY RECIPE...` checks recipes
by hand.

## Engine kinds (card 30)

`kinds` in the policy lists the engine kinds a recipe may use (default `["vllm"]`). With `ollama` (and the launch
`ollama-model` in `launches`) the switcheroo also starts Ollama model trials: the model must already be in the production Ollama
at `ollama_url` (checked against its `/api/tags`, never pulled), `serve.parameters` may only use `ollama_params` with numbers or
safe words, and the trial always gets the one name `ollama_trial_name` (default `bench-trial`), so a static gateway alias can route
to it and the engine host needs no gateway credentials. An Ollama trial skips the vLLM busy check, because production keeps running.

## A swap

1. `POST /api/swap` with the recipe (from the store), its version and store hash, minutes, and optionally bench, force and a note.
   The API checks it and queues it; the answer is a request id.
2. `switcheroo_exec.py` refuses in these cases:
   - another swap or a bench hold is running (a `recipe_swap.py` process or an active `switcheroo-*` unit);
   - the engine has running or waiting requests and `force` is not set.

   Otherwise it writes the recipe to `STATE/recipes/RID.json` and starts these units:
   - `switcheroo-RID`: `recipe_swap.py --recipe-file ... --recipe-version N --hold`, plus `--no-bench` unless bench is set; the log goes to `STATE/logs/RID.log`;
   - `switcheroo-RID-revert`: a timer that stops that unit after the minutes.
3. Stopping the unit, by the timer or by `POST /api/revert`, runs the restore handlers of `recipe_swap.py`, and production comes
   back. A revert only touches `switcheroo-*` units, never a bench chain hold.
4. `GET /api/status`, `GET /api/requests/RID` and `GET /api/log?rid=RID` follow it.

A trial serves the gateway alias of the recipe (the `-gw` variants), so agents keep working on the trial model. Their real traffic is
what later fills the production column of the bench page.

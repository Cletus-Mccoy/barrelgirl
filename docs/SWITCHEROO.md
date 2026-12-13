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

## Served-name deny list (card 46)

`served_name_denylist` in the policy lists served names no swap or hold may serve (default `[]`; an older policy without the key has
no deny list). A site fills it with the names its production engine reserves for roles that must never reach a model under test:
during a swap or hold the name is absent, the engine answers 404 for it and the gateway falls back. The deployment renders it from
the engines declared on the host; nothing else should declare it.

The rule is remove and log, refuse only when nothing is left:

- a denied name among a recipe's extra served names is removed from that recipe before the engine starts, and the removal is
  logged (the executor's journal, `served_names_removed` in the request result and `state.json`, the `recipe_swap.py` log and
  `live.served_names_removed` in the run manifest);
- a recipe whose primary served name (its model name, the archive identity of the run) is denied, or whose args name a denied name,
  is refused before anything starts.

Why remove rather than refuse: the production recipe itself must run in a hold (a production bench pass) with exactly the image,
flags and weights of production; refusing would force a second stored copy of it that drifts. Removing a name can only make the
gateway fall back, never route traffic to the model under test.

It holds in three places, so no hold serves a denied name whoever starts it: the executor strips swap requests and checks the stored
recipe of a bench hold before the hold starts; `recipe_swap.py`, the one tool that starts an engine (switcheroo swaps, bench holds,
the old SSH chains), reads the policy file itself (`--policy`, else `SWITCHEROO_POLICY`, else `/etc/switcheroo/policy.json`; no file
means no list, an unreadable file refuses every swap) and strips again; and once the engine is up `recipe_swap.py` tears it down,
restoring production, if `/v1/models` still lists a denied name. A compose-serve recipe rebuilds the `--served-model-name` line from
the recipe, so the production alias of the running serve.sh is gone during the hold and back after the restore. The fixed Ollama
trial name may not be on the list.

## Engine kinds (card 30)

`kinds` in the policy lists the engine kinds a recipe may use (default `["vllm"]`). With `ollama` (and the launch
`ollama-model` in `launches`) the switcheroo also starts Ollama model trials: the model must already be in the production Ollama
at `ollama_url` (checked against its `/api/tags`, never pulled), `serve.parameters` may only use `ollama_params` with numbers or
safe words, and the trial always gets the one name `ollama_trial_name` (default `bench-trial`), so a static gateway alias can route
to it and the engine host needs no gateway credentials. An Ollama trial skips the vLLM busy check, because the vLLM engine keeps running; production Ollama models may be unloaded for the trial and are loaded back on restore. The revert timer stops the unit with SIGTERM, which counts as a normal end (`SuccessExitStatus=143`), and a request whose unit is gone reads as `ended` (card 32).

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

## The bench calendar (card 34)

Owner rule (2026-12-09): the engine host's bench nights are booked here, not agreed in chat between sessions. An agent planner (a weekly
Agent Zero task) collects the wishes, proposes the week, the owner approves it in chat, and only then the planner books the nights.
`bench_calendar.py` keeps the calendar in `STATE/calendar/calendar.json` (that folder belongs to the API user, the rest of STATE to root); the API serves it.

Three tokens, three roles: the owner token (`--token-file`) may do everything, the planner token (`--planner-token-file`) books, cancels
and declines slots but cannot swap, and the agent token (`--agent-token-file`) reads, requests a slot and cancels its own requests. The
planner and agent tokens are optional; without them only the owner token works, as before.

| Call | Who | Does |
|---|---|---|
| `GET /api/calendar[?closed=1]` | every role | slots from a week ago on, and the rules |
| `GET /api/calendar/current` | every role | the booked slot running now |
| `GET /api/calendar.ics` | every role | booked slots as iCalendar |
| `POST /api/calendar/request` `{start, end, owner, purpose, card?}` | every role | a wish; the planner collects these |
| `POST /api/calendar/book` `{..., request?}` | planner, owner | a slot on the calendar; naming a request closes it |
| `POST /api/calendar/cancel` `{id, owner?}` | every role | an agent only its own request |
| `POST /api/calendar/decline` `{id}` | planner, owner | turns a request down |

Rules come from the policy key `calendar` (an unknown key stops the service): `window` (default 23:00 to 06:30, an end before the start
wraps past midnight), `min_minutes` (30) and `max_nights_per_owner_week` (3). Booked slots never overlap, and a request may not overlap a
booked slot. A swap that reaches into a booked slot is refused unless it names that slot (`slot` in the swap request) and ends by the
slot's end; `switcheroo_exec.py` checks this again before it starts anything. Run lists, so that a booked night runs its bench chain
without an agent, are card 35.

### A window scheduler as calendar (card 39)

A site that keeps one calendar for many resources (bench nights, deploy windows, reboots) can let a window scheduler hold the bench
calendar instead. Three policy keys under `calendar` switch it on, all three or none:

```json
"calendar": {"scheduler": "http://scheduler.example:8810", "resource": "gpu-host", "token_file": "/etc/switcheroo/scheduler-token"}
```

The scheduler must answer `POST /api/conflict {resource, start, end, slot?}` with `{allowed, reason}` and serve `GET /api/slots`,
`GET /api/current` and `GET /api/resources` with a bearer token (the homelab window scheduler does; its read-only role is enough).
Then:

- every swap asks the scheduler, on the API side and again in `switcheroo_exec.py`. No verdict (scheduler down, token unreadable,
  HTTP error, a malformed answer) refuses the swap: it fails closed.
- `GET /api/calendar` and `/api/calendar/current` show the scheduler's slots of that resource, read-only (`readonly: true`), with its
  window; the page hides the Cancel buttons.
- the calendar writes and `/api/calendar.ics` answer 410: requests, bookings and the feed belong to the scheduler (its API and MCP
  tools), so `switcheroo_mcp.py` is not needed there.
- `window`, `min_minutes` and `max_nights_per_owner_week` are the scheduler's rules for the resource and are not read here.

The token file is read on every call (a rotated token needs no restart) without following links; the API user and root must be able
to read it.

### MCP tools (card 37)

`switcheroo_mcp.py --mode agent|planner --token-file FILE [--listen HOST:PORT] [--api URL]` is a small MCP server (streamable HTTP
with JSON responses, stateless, standard library only) next to the API. It holds one role token and turns each tool call into an API
call, so the rules stay in `bench_calendar.py`. Mode `agent` offers `slots_list`, `slot_current`, `slot_request` and `slot_cancel`;
mode `planner` adds `slot_book` and `slot_decline`. Run one instance per mode, each with its own token, as the switcheroo user, bound
to the tailnet address. The gateway gives the agent instance to the agents and the planner instance to the planner only.
Checked with the official MCP Python client (2.3.0): initialize, tools/list and tools/call.

## Scheduled bench nights: the bench token (card 35)

A window scheduler slot of kind bench can carry a job (entries `RECIPE|LABEL|REAL_MODEL|FLAGS`, the format of the old chain
lists). The bench executor `bench_night.py` runs it from the bench host and drives this host only through the switcheroo, with its
own token (`--bench-token-file`, role `bench`). That token reaches the `/api/bench` calls, `/api/status` and the outcome of its
own bench requests; every swap, revert, calendar and log call answers 403 for it, and the planner and agent tokens cannot use the
bench calls. Like a swap, a bench request is only spooled; `switcheroo_exec.py` checks it again (`bench_remote.check_request`)
and does the work as root:

| Call | Root side |
|---|---|
| `POST /api/bench/hold {recipe, label, real, slot, minutes}` | refused unless the scheduler says the hold fits in the named booked slot, and no trial, swap or other hold runs; then `bench_remote.py hold` as unit `switcheroo-bench-hold` (waits for an idle engine, then `recipe_swap.py RECIPE --label LABEL --hold`) and a revert timer `switcheroo-bench-hold-revert` that stops it at the slot end |
| `POST /api/bench/release {label}` | stops the hold (recipe_swap restores production) and any running step |
| `POST /api/bench/step {step, label, real?, served?}` | `ladder2`, `ladder1` or `stamp` while the hold runs, `export` any time, as unit `switcheroo-bench-STEP` |
| `POST /api/bench/finish {}` | stops leftover steps and removes the reboot hold file |
| `GET /api/bench/status` | the hold (`starting`, `idle-wait`, `swapping`, `ready`, `released`, `failed`, `gone`) and step states with their unit states, the engine metrics, whether a trial runs |
| `GET /api/bench/log?what=hold` | the last lines of the hold or a step log, secret-looking lines dropped |
| `GET /api/bench/export/LABEL.json`, `.tgz` | the speed, ladder v2 and ladder v1 folders of LABEL; the executor unpacks them into the bench results |

A production pass is an ordinary hold too (card 46): it names the production recipe id (never the bare word `production`, which
is refused because no such recipe exists), and the deny list keeps production-only names off it. The recipe of a hold is a recipe id of the store on this host (the same files `recipe_swap.py` reads for the old chain), never a
recipe body from the caller, so the bench token cannot run an image, flag or mount the store does not already have. An owner
trial is refused while a bench hold runs, and the other way round. Status and log files live in `STATE/bench/` (group of the
folder, so the API reads them).

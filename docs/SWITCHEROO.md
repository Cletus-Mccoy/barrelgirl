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

### MCP tools (card 37)

`switcheroo_mcp.py --mode agent|planner --token-file FILE [--listen HOST:PORT] [--api URL]` is a small MCP server (streamable HTTP
with JSON responses, stateless, standard library only) next to the API. It holds one role token and turns each tool call into an API
call, so the rules stay in `bench_calendar.py`. Mode `agent` offers `slots_list`, `slot_current`, `slot_request` and `slot_cancel`;
mode `planner` adds `slot_book` and `slot_decline`. Run one instance per mode, each with its own token, as the switcheroo user, bound
to the tailnet address. The gateway gives the agent instance to the agents and the planner instance to the planner only.
Checked with the official MCP Python client (2.3.0): initialize, tools/list and tools/call.

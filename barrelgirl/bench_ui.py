"""The LLM bench page (called by history.py): model identity per run, then the barrelgirl page.

The views live in bench_atlas.py (data) and bench_atlas_page.py (page). This module keeps the part that decides WHICH model a result
belongs to. A model is identified per run, never by the alias alone: a gateway alias such as "chat" can point at a different model next
week, so each run resolves it through that run's own alias map (meta.json), then the served model of the engine, and only then falls back
to the newest alias map (marked as inferred).
"""
import re
from collections import OrderedDict

# ---- model identity -----------------------------------------------------------------------------

def clean_name(name):
    """Drop the engine marks around a model name: the suffix of an alias map entry ('Inferact/Qwen (vllm)' -> 'Inferact/Qwen') and
    the ollama/ prefix the Ollama ladder runs record ('ollama/qwen3:8b' -> 'qwen3:8b', so speed and ladder land on one model) and
    Ollama's default tag :latest (the gateway's usage export names the same model without it)."""
    name = re.sub(r"\s*\([^)]*\)\s*$", "", str(name or "")).strip()
    name = name[len("ollama/"):] if name.startswith("ollama/") else name
    return name[: -len(":latest")] if name.endswith(":latest") else name   # Ollama's default tag: qwen3-8b-64k:latest is qwen3-8b-64k


def slug(name):
    return re.sub(r"[^a-z0-9.]+", "-", str(name).lower().replace("/", "_")).strip("-") or "unknown"


def concrete(name):
    name = clean_name(name)
    return "" if name in ("", "auto") else name


def nearest_alias(runs, run, alias):
    """Concrete model an alias pointed at in the run closest in time that has an alias map (for runs without one)."""
    best = None
    for other in runs:
        name = concrete((other["meta"].get("model_names") or {}).get(alias, ""))
        if name and (best is None or abs(other["epoch"] - run["epoch"]) < abs(best[0] - run["epoch"])):
            best = (other["epoch"], name)
    return best[1] if best else ""


def _resolve_name(run, runs, alias, engine_model=""):
    """(name, inferred) for one model id of one run, before the served-id map (see resolve).

    Order: the model the engine reported at run time, the run's own alias map (an 'auto' entry then means
    the engine's served model), and for a run without a map the nearest-in-time map, marked inferred.
    A model id that is no alias is a real model id (a run straight at an engine).
    """
    if engine_model:
        return engine_model, False
    names = run["meta"].get("model_names") or {}
    if alias in names:
        real = concrete(names[alias])
        if real:
            return real, False
        served = run["meta"].get("settings", {}).get("engine", {}).get("served_model", "")
        return (served or f"{alias} (gateway alias)"), not served
    if names:
        return clean_name(alias), False
    near = nearest_alias(runs, run, alias)
    return (near, True) if near else (clean_name(alias), False)


def run_map(run):
    """The run's served id -> {model, engine} map (capture_settings.served_map), or {}."""
    m = ((run["meta"].get("settings") or {}).get("engine") or {}).get("model_map")
    return m if isinstance(m, dict) else {}


def mapped(run, runs, served):
    """({model, engine} declared for a served id, inferred).

    The run's own map decides when it has one. A run without a map (older runs, or a capture that reached no engine)
    uses the nearest-in-time run whose map knows the id, marked inferred. ({}, False) when no map knows it, which is
    the case for every plain engine: its served id already is the model."""
    if not served:
        return {}, False
    own = run_map(run)
    if own:
        d = own.get(served)
        return (d, False) if isinstance(d, dict) else ({}, False)
    best = None
    for other in runs:
        d = run_map(other).get(served)
        if isinstance(d, dict) and (best is None or abs(other["epoch"] - run["epoch"]) < abs(best[0] - run["epoch"])):
            best = (other["epoch"], d)
    return (best[1], True) if best else ({}, False)


def resolve(run, runs, alias, engine_model=""):
    """(real model name, inferred, engine) for one model id of one run.

    First the name as _resolve_name finds it; when that name is a served id a router declared (llama-swap's short
    request ids), the declared full model name and engine replace it. engine is '' when nothing declared one."""
    real, inferred = _resolve_name(run, runs, alias, engine_model)
    d, d_inferred = mapped(run, runs, real)
    if d.get("model"):
        return d["model"], inferred or d_inferred, str(d.get("engine") or "").lower()
    return real, inferred, str(d.get("engine") or "").lower()


def recorded_engine(run, alias, data=None):
    """The engine kind one result recorded itself, '' when it says nothing (card 14). In this order: the run's stack.json, the
    result file's engine_kind, the ollama/ prefix of its model id, and the mark in the run's own alias map ('hermes3:8b (ollama)')."""
    data = data or {}
    kind = ((run.get("stack") or {}).get("engine") or {}).get("kind") or data.get("engine_kind")
    if kind:
        return str(kind).lower()
    if str(data.get("model") or alias).startswith("ollama/"):
        return "ollama"
    names = run["meta"].get("model_names") or {}
    entry = names.get(alias) or next((v for v in names.values() if concrete(v) and concrete(v) == concrete(alias)), "")
    mark = re.search(r"\(([\w.-]+)\)\s*$", str(entry))
    return mark.group(1).lower() if mark else ""


def resolve_model(run, runs, alias, engine_model=""):
    """(real model name, inferred) for one model id of one run (resolve without the engine)."""
    real, inferred, _ = resolve(run, runs, alias, engine_model)
    return real, inferred


def engine_served(run, runs):
    """(model the engine had loaded, inferred) for an agent run that only knows the agent's own name (A2A runs).

    The run's own settings capture first; for a run without one, the nearest-in-time run that has one (marked inferred)."""
    def served(r):
        eng = (r["meta"].get("settings") or {}).get("engine") or {}
        return eng.get("served_model") or eng.get("served_name") or ""
    own = served(run)
    if own:
        return own, False
    best = None
    for other in runs:
        name = served(other)
        if name and (best is None or abs(other["epoch"] - run["epoch"]) < abs(best[0] - run["epoch"])):
            best = (other["epoch"], name)
    return (best[1], True) if best else ("", False)


def is_a2a(rep):
    return (rep.get("params") or {}).get("protocol") == "a2a" or "a2a" in str(rep.get("target", ""))


AGENT_KEYS = ("agent-zero", "hermes", "openclaw")


def agent_name(rep):
    """The agent of an A2A report. Its model field names the agent; a report that carries the engine model there instead
    (one rebuilt from transcripts did) is recognised by its target, for example agent-zero-a2a."""
    name, target = rep.get("model", ""), str(rep.get("target", ""))
    if name in AGENT_KEYS:
        return name
    return next((a for a in AGENT_KEYS if target.startswith(a + "-")), name)


class Model:
    def __init__(self, key):
        self.key = key
        self.display = None
        self.points = []   # one per (run, target): speed summary
        self.setups = []   # agent setups
        self.vbench = []   # speed-suite runs (vbench*.json in a run directory): decode speed by prompt size
        self.ladders = []  # context-ladder runs (ladder-*.json): tool choice and argument validity by context size
        self.tasks = []    # agent task runs on a standard tool profile (tasks-*.json, card 25)
        self.utility = []  # utility test runs (utility-*.json, card 40)
        self.runs = OrderedDict()
        self.engines = {}  # engine kind a router declared for this model -> how many results named it (resolve)

        self.recorded = []  # (epoch, engine kind) of every result that recorded its engine itself (recorded_engine)

    @property
    def last_recorded(self):
        """The engine kind the newest result recorded, '' when none did."""
        return max(self.recorded)[1] if self.recorded else ""

    def note_engine(self, engine):
        if engine:
            self.engines[engine] = self.engines.get(engine, 0) + 1

    @property
    def engine(self):
        """The engine kind declared most often for this model, '' when none was (plain engines: the stack decides)."""
        return max(sorted(self.engines), key=self.engines.get) if self.engines else ""

    def note_name(self, name):
        if "/" not in name and re.match(r"^[A-Za-z0-9.-]+_[^_]", name):  # a directory-safe id: org_model
            name = name.replace("_", "/", 1)
        if self.display is None or ("/" in name and "/" not in self.display):
            self.display = name

    @property
    def title(self):
        return self.display.rsplit("/", 1)[-1] if self.display else self.key

    @property
    def org(self):
        return self.display.rsplit("/", 1)[0] if self.display and "/" in self.display else ""

    @property
    def targets(self):
        return sorted({p["target"] for p in self.points} | {s["target"] for s in self.setups})


def build_models(runs, h):
    models = {}

    def get(real, engine, run, alias, data=None):
        real = clean_name(real)   # one key per model whatever path named it (an engine-reported ollama/<model> included)
        m = models.setdefault(slug(real), Model(slug(real)))
        m.note_name(real)
        m.note_engine(engine)
        own = recorded_engine(run, alias, data)
        if own:
            m.recorded.append((run["epoch"], own))
        return m

    for run in runs:
        groups = {}
        for r in run["rows"]:
            groups.setdefault((r["target"], r["model"]), []).append(r)
        for (target, alias), rows in groups.items():
            real, inferred, engine = resolve(run, runs, alias)
            rows = sorted(rows, key=lambda r: h.num(r["streams"]) or 0)
            low = rows[0]
            peak = max(rows, key=lambda r: h.num(r["total_out_tok_s"]) or 0)
            m = get(real, engine, run, alias)
            m.points.append({
                "run": run, "dir": run["dir"], "when": run["when"], "epoch": run["epoch"], "label": run["label"],
                "target": target, "alias": alias, "inferred": inferred, "rows": rows,
                "version": next((t.get("version") for t in run["meta"].get("targets", []) if t.get("name") == target), "") or "",
                "peak": h.num(peak["total_out_tok_s"]), "peak_streams": peak["streams"],
                "single": h.num(low["stream_tok_s"]), "ttft": h.num(low["ttft_p95_ms"]), "low_streams": low["streams"],
                "errors": sum(int(h.num(r["err"]) or 0) for r in rows)})
            m.runs[run["dir"]] = run
    for st in h.agent_setups(runs, {}):
        run = st["run"]
        eb = st["rep"].get("engine_before") or {}
        engine_model = eb.get("model_id", "")
        if not engine_model or engine_model.startswith("/"):
            # local weights: the engine reports the mount path as its model id (/models/Inkling-2-Mini); the served name is the model
            engine_model = eb.get("served_model") or engine_model
        engine_inferred = False
        if not engine_model and is_a2a(st["rep"]):
            # an A2A run names the agent (agent-zero, hermes, openclaw), not the model: the model is whatever the engine served
            engine_model, engine_inferred = engine_served(run, runs)
        real, inferred, engine = resolve(run, runs, st["rep"].get("model", ""), engine_model)
        m = get(real, engine, run, engine_model or st["rep"].get("model", ""))
        st["target"] = st["rep"].get("target", "")
        st["agent"] = agent_name(st["rep"]) if is_a2a(st["rep"]) else "chat"
        st["inferred"] = inferred or engine_inferred
        st["avg_pass"] = sum(v["pass"] for v in st["styles"].values()) / len(st["styles"]) if st["styles"] else None
        st["avg_loop"] = sum(v["loop"] for v in st["styles"].values()) / len(st["styles"]) if st["styles"] else None
        m.setups.append(st)
        m.runs[run["dir"]] = run
    for run in runs:
        side = (run.get("sidecars") or [{}])[0]
        for vb in run.get("vbench", []):
            name = side.get("model") or vb.get("model") or ""
            if not name:
                name, _ = engine_served(run, runs)
            if not name:
                continue
            real, _, engine = resolve(run, runs, name, name)
            m = get(real, engine, run, name, vb)
            m.vbench.append({"run": run, "dir": run["dir"], "when": run["when"], "epoch": run["epoch"], "label": run["label"],
                             "rows": {r["name"]: r for r in vb.get("results", []) if "name" in r}, "thinking": vb.get("thinking_requested", ""),
                             "sidecar": side})
            m.runs[run["dir"]] = run
    for run in runs:
        for ld in run.get("ladder", []):
            name = ld.get("model") or engine_served(run, runs)[0]
            if not name:
                continue
            real, _, engine = resolve(run, runs, name, name)
            m = get(real, engine, run, name, ld)
            m.ladders.append({"run": run, "dir": run["dir"], "when": run["when"], "epoch": run["epoch"], "label": run["label"], "data": ld})
            m.runs[run["dir"]] = run
        for td in run.get("tasks", []):
            if td.get("fixture_only"):
                continue   # a canned player, not a model
            name = td.get("model") or engine_served(run, runs)[0]
            if not name:
                continue
            real, _, engine = resolve(run, runs, name, name)
            m = get(real, engine, run, name, td)
            m.tasks.append({"run": run, "dir": run["dir"], "when": run["when"], "epoch": run["epoch"], "label": run["label"], "data": td})
            m.runs[run["dir"]] = run
        for ud in run.get("utility", []):
            if ud.get("fixture_only"):
                continue   # a canned player, not a model
            name = ud.get("model") or engine_served(run, runs)[0]
            if not name:
                continue
            real, _, engine = resolve(run, runs, name, name)
            m = get(real, engine, run, name, ud)
            m.utility.append({"run": run, "dir": run["dir"], "when": run["when"], "epoch": run["epoch"], "label": run["label"], "data": ud})
            m.runs[run["dir"]] = run
    for m in models.values():
        m.utility.sort(key=lambda v: v["epoch"])
        m.tasks.sort(key=lambda v: v["epoch"])
        m.ladders.sort(key=lambda v: v["epoch"])
        m.points.sort(key=lambda p: p["epoch"])
        m.setups.sort(key=lambda s: s["epoch"])
        m.vbench.sort(key=lambda v: v["epoch"])
    return models


# ---- speed suite --------------------------------------------------------------------------------

def vbench_decode(vb, size, conc=False):
    """Decode tok/s of one speed-suite run at a prompt size: the mean of the warm rows, else the cold row (None if not measured).
    conc=True gives the aggregate tok/s of the 8-request rows."""
    prefix = ("conc8-" if conc else "single-") + size
    rows = [r for n, r in vb["rows"].items() if n.startswith(prefix + "-warm")] or [r for n, r in vb["rows"].items() if n == prefix + "-cold"]
    key = "agg_decode_tps" if conc else "mean_decode_tps"
    vals = [r[key] for r in rows if r.get(key) is not None]
    return sum(vals) / len(vals) if vals else None


def vbench_level(vb, prefix):
    """(decode tok/s of each request, tok/s of all together) of one row group such as conc8-1k: the warm rows, else the cold row.
    None when it was not measured. A row with a failed request is left out: fewer requests ran at once than its name says."""
    rows = [r for n, r in vb["rows"].items() if n.startswith(prefix + "-warm")] or [r for n, r in vb["rows"].items() if n == prefix + "-cold"]
    rows = [r for r in rows if not r.get("failed") and r.get("mean_decode_tps") is not None and r.get("agg_decode_tps") is not None]
    return tuple(sum(r[k] for r in rows) / len(rows) for k in ("mean_decode_tps", "agg_decode_tps")) if rows else None


def vbench_ttft(vb, size):
    """Cold time to first token (seconds) of the single-stream row of one prompt size, or None."""
    r = vb["rows"].get("single-%s-cold" % size)
    return r.get("mean_ttft") if r else None


# ---- page ---------------------------------------------------------------------------------------

def render(runs, h, switcheroo=False, data=None):
    """The page. data: bench_atlas.build(runs, h) when the caller already has it."""
    import bench_atlas as atlas   # imported here: bench_atlas imports this module
    import bench_atlas_page as shell
    data = data or atlas.build(runs, h)
    sub = f"{len(data['modes']['all']['ents'])} models · {len(runs)} runs" + (f" · latest {data['latest'][:10]}" if data["latest"] else "")
    return shell.page(atlas.to_json(data), sub, switcheroo)

#!/usr/bin/env python3
"""Recipe store: serving recipes in bench.sqlite, versioned, with an importer for the old YAML files.

The store is the source of truth for recipes (owner decision 2026-12-04). It lives in the two tables recipes and
recipe_versions of bench.sqlite, next to the results: history.py rebuilds the result tables from the run folders on every
page render and carries these two tables over, and its run_recipes table joins every run to its recipe version by hash.
bench.sqlite is already in the scheduled database dumps.

usage:
  recipes.py [--db PATH] import PATH...            add every *.yml / *.json recipe under PATH (adopted, provenance from the file)
  recipes.py [--db PATH] add FILE [--draft] [--note TEXT]   validate FILE and store it; a changed recipe becomes a new version
  recipes.py [--db PATH] list [--all]               current recipes (--all includes retired ones)
  recipes.py [--db PATH] show ID [--version N]      the recipe as JSON (what recipe_swap.py --recipe-file takes)
  recipes.py [--db PATH] versions ID                every stored version with hash, note and source
  recipes.py [--db PATH] export ID OUT               write the current version to OUT (.yml needs PyYAML, else JSON)
  recipes.py [--db PATH] adopt ID | retire ID        change the state (draft -> adopted, any -> retired)
  recipes.py [--db PATH] from-ollama RESULTS [--dry-run]   draft a recipe for every Ollama model the saved runs describe (card 14)
  recipes.py [--db PATH] docker-run ID              the docker run command the current version stands for

--db defaults to $BENCH_RECIPES_DB, else <results dir>/bench.sqlite (results dir from $BENCH_RESULTS_DIR, else ~/bench-results).
A recipe is validated with bench_recipe.validate before it is stored; the hash is bench_recipe.recipe_hash (canonical JSON).
Every write is a new row in recipe_versions; recipes.current_version points at the latest. Nothing is ever deleted."""
import argparse, json, os, re, sqlite3, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_recipe as br  # noqa: E402

STATES = ("draft", "adopted", "retired")
SCHEMA = """
CREATE TABLE IF NOT EXISTS recipes (
  id TEXT PRIMARY KEY, state TEXT NOT NULL, current_version INTEGER NOT NULL,
  host TEXT, model TEXT, title TEXT, created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS recipe_versions (
  id TEXT NOT NULL, version INTEGER NOT NULL, hash TEXT NOT NULL, recipe TEXT NOT NULL,
  note TEXT, source TEXT, created TEXT NOT NULL, PRIMARY KEY (id, version));
"""


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def default_db():
    if os.environ.get("BENCH_RECIPES_DB"):
        return os.environ["BENCH_RECIPES_DB"]
    return os.path.join(br.results_dir(), "bench.sqlite")


def open_db(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def current(db, rid):
    row = db.execute("SELECT r.*, v.hash, v.recipe, v.note, v.source FROM recipes r JOIN recipe_versions v "
                     "ON v.id = r.id AND v.version = r.current_version WHERE r.id = ?", (rid,)).fetchone()
    return dict(row) if row else None


def store(db, recipe, state="adopted", note="", source=None):
    """Insert a validated recipe. Returns (version, changed). An identical recipe (same hash) adds no version."""
    errs = br.validate(recipe)
    if errs:
        raise ValueError("recipe invalid: " + "; ".join(errs))
    if state not in STATES:
        raise ValueError("state must be one of %s" % (STATES,))
    rid, h, t = recipe["id"], br.recipe_hash(recipe), now()
    cur = current(db, rid)
    if cur and cur["hash"] == h:
        return cur["current_version"], False
    version = (cur["current_version"] + 1) if cur else 1
    db.execute("INSERT INTO recipe_versions VALUES (?,?,?,?,?,?,?)",
               (rid, version, h, br.canonical(recipe), note or "", json.dumps(source or {}, sort_keys=True), t))
    if cur:
        db.execute("UPDATE recipes SET current_version = ?, host = ?, model = ?, title = ?, updated = ? WHERE id = ?",
                   (version, recipe.get("host"), recipe["model"].get("name"), recipe.get("title"), t, rid))
    else:
        db.execute("INSERT INTO recipes VALUES (?,?,?,?,?,?,?,?)",
                   (rid, state, version, recipe.get("host"), recipe["model"].get("name"), recipe.get("title"), t, t))
    db.commit()
    return version, True


def set_state(db, rid, state):
    if state not in STATES:
        raise ValueError("state must be one of %s" % (STATES,))
    if not current(db, rid):
        raise KeyError("no recipe %r" % rid)
    db.execute("UPDATE recipes SET state = ?, updated = ? WHERE id = ?", (state, now(), rid))
    db.commit()


def get(db, rid, version=None):
    """The recipe dict plus its store facts: {'recipe': ..., 'version': n, 'hash': h, 'state': s}."""
    if version is None:
        cur = current(db, rid)
        if not cur:
            raise KeyError("no recipe %r" % rid)
        return {"recipe": json.loads(cur["recipe"]), "version": cur["current_version"], "hash": cur["hash"], "state": cur["state"]}
    row = db.execute("SELECT v.*, r.state FROM recipe_versions v JOIN recipes r ON r.id = v.id WHERE v.id = ? AND v.version = ?",
                     (rid, version)).fetchone()
    if not row:
        raise KeyError("no version %s of recipe %r" % (version, rid))
    return {"recipe": json.loads(row["recipe"]), "version": row["version"], "hash": row["hash"], "state": row["state"]}


def recipe_files(paths):
    for p in paths:
        if os.path.isdir(p):
            for name in sorted(os.listdir(p)):
                if name.endswith((".yml", ".yaml", ".json")):
                    yield os.path.join(p, name)
        else:
            yield p


def cmd_import(db, paths, state):
    added = same = failed = 0
    for path in recipe_files(paths):
        try:
            recipe = br.load(path)
            git = br.git_commit(path)
            v, changed = store(db, recipe, state=state, note="imported from %s" % os.path.basename(path),
                               source={"file": os.path.abspath(path), "git": git})
        except Exception as exc:  # one bad file must not stop the import of the others
            failed += 1
            print("FAIL %s: %s" % (path, exc))
            continue
        added += changed; same += not changed
        print("%s %s v%d" % ("added" if changed else "same ", recipe["id"], v))
    print("imported: %d new version(s), %d unchanged, %d failed" % (added, same, failed))
    return 1 if failed else 0


def run_keep_alive(run, name, engine):
    """The keep_alive record of Ollama model NAME in one run, or None (card 14): what a suite saw right after its last answer, else
    what the stamp recorded. Only a record with a value counts; older runs have none."""
    seen = [f.get("keep_alive") for f in run.get("vbench", []) + run.get("ladder", []) if br.ollama_name(f.get("model")) == br.ollama_name(name)]
    return next((k for k in seen + [engine.get("keep_alive")] if isinstance(k, dict) and k.get("value") is not None), None)


def ollama_recipes(runs):
    """({model: recipe}, [models without recorded parameters]) from saved Ollama runs (card 14). stamp.py wrote the server version
    and the model's own parameters into stack.json; the newest such run of a model describes it. Nothing is guessed: a model that
    no stamped run covers gets no recipe, a missing num_ctx stays missing (the server's default), and so does a missing keep_alive."""
    import swap_policy
    out, seen = {}, set()
    for run in sorted(runs, key=lambda r: r["epoch"]):
        for f in run.get("vbench", []) + run.get("ladder", []) + run.get("tasks", []) + run.get("utility", []):
            if f.get("engine_kind") == "ollama" and f.get("model"):
                seen.add(f["model"].removeprefix("ollama/"))
        engine = (run.get("stack") or {}).get("engine") or {}
        host = (run.get("hardware") or {}).get("host")
        rec = dict(a[2:].split("=", 1) for a in engine.get("args") or [] if a.startswith("--") and "=" in a)
        name = rec.get("model")
        if engine.get("kind") != "ollama" or not name or not host:
            continue
        params = {}
        for k in swap_policy.DEFAULTS["ollama_params"]:   # what a trial may set; the model keeps its other parameters
            if k in rec:
                try:
                    params[k] = json.loads(rec[k])
                except ValueError:
                    params[k] = rec[k]
        ctx = params.get("num_ctx")
        size = "%dk" % (ctx // 1024) if isinstance(ctx, int) else ""
        rid = re.sub(r"[^a-z0-9._]+", "-", name.removesuffix(":latest").split("/")[-1].lower()) + "-ollama" + ("-" + size if size else "")
        out[name] = {"schema": 1, "id": rid, "title": "%s in Ollama, %s context" % (name, size or "default"), "host": host,
                     "model": {"name": name, "source": "ollama"}, "engine": {"kind": "ollama", "launch": "ollama-model"},
                     "serve": {"served_names": [name], "args": [], "parameters": params}, "thinking": {},
                     "provenance": {"state": "reconstructed"}, "extra": {"from_run": run["dir"], "ollama_version": rec.get("version")}}
        keep = run_keep_alive(run, name, engine)
        if keep:   # not a model parameter (a trial may not set it), so beside them
            out[name]["serve"]["keep_alive"] = keep["value"]
            out[name]["extra"]["keep_alive"] = keep
    return out, sorted(seen - set(out))


def cmd_from_ollama(db, results, dry_run):
    """Store the drafts. A model that already has a recipe on the same host is left alone, whatever its state."""
    from pathlib import Path
    import history   # imported here: history imports this module
    have = {(r["host"], r["model"]) for r in db.execute("SELECT host, model FROM recipes")}
    drafts, bare = ollama_recipes(history.load_runs(Path(results)))
    for name, r in sorted(drafts.items()):
        if (r["host"], name) in have:
            print("kept  %s: it already has a recipe" % name)
            continue
        if not dry_run:
            store(db, r, state="draft", note="from the saved run %s" % r["extra"]["from_run"], source={"run": r["extra"]["from_run"]})
        print("%s %s: %s" % ("would draft" if dry_run else "draft", r["id"], json.dumps(r["serve"]["parameters"], sort_keys=True))
              + (", keep_alive %s" % r["serve"]["keep_alive"] if "keep_alive" in r["serve"] else ""))
    for name in bare:
        if not any(m == name for _, m in have):
            print("skip  %s: no run recorded its parameters" % name)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("import"); s.add_argument("paths", nargs="+"); s.add_argument("--draft", action="store_true")
    s = sub.add_parser("add"); s.add_argument("file"); s.add_argument("--draft", action="store_true"); s.add_argument("--note", default="")
    s = sub.add_parser("list"); s.add_argument("--all", action="store_true")
    s = sub.add_parser("show"); s.add_argument("id"); s.add_argument("--version", type=int, default=None)
    s = sub.add_parser("versions"); s.add_argument("id")
    s = sub.add_parser("export"); s.add_argument("id"); s.add_argument("out")
    s = sub.add_parser("adopt"); s.add_argument("id")
    s = sub.add_parser("retire"); s.add_argument("id")
    s = sub.add_parser("docker-run"); s.add_argument("id")
    s = sub.add_parser("from-ollama"); s.add_argument("results"); s.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    db = open_db(a.db or default_db())
    if a.cmd == "import":
        return cmd_import(db, a.paths, "draft" if a.draft else "adopted")
    if a.cmd == "from-ollama":
        return cmd_from_ollama(db, a.results, a.dry_run)
    if a.cmd == "add":
        recipe = br.load(a.file)
        v, changed = store(db, recipe, state="draft" if a.draft else "adopted", note=a.note,
                           source={"file": os.path.abspath(a.file), "git": br.git_commit(a.file)})
        print(json.dumps({"id": recipe["id"], "version": v, "changed": changed, "hash": br.recipe_hash(recipe)}))
        return 0
    if a.cmd == "list":
        q = "SELECT id, state, current_version, host, model, updated FROM recipes" + ("" if a.all else " WHERE state != 'retired'") + " ORDER BY id"
        for r in db.execute(q):
            print("%-44s %-8s v%-3d %-10s %s  %s" % (r["id"], r["state"], r["current_version"], r["host"] or "", r["updated"], r["model"] or ""))
        return 0
    if a.cmd == "show":
        print(json.dumps(get(db, a.id, a.version)["recipe"], indent=1, sort_keys=True))
        return 0
    if a.cmd == "versions":
        for r in db.execute("SELECT version, hash, note, source, created FROM recipe_versions WHERE id = ? ORDER BY version", (a.id,)):
            print("v%-3d %s %s %s %s" % (r["version"], r["hash"][:12], r["created"], r["note"] or "", r["source"] or ""))
        return 0
    if a.cmd == "export":
        recipe = get(db, a.id)["recipe"]
        if a.out.endswith((".yml", ".yaml")):
            import yaml
            text = yaml.safe_dump(recipe, sort_keys=False)
        else:
            text = json.dumps(recipe, indent=1, sort_keys=True) + "\n"
        with open(a.out, "w") as f:
            f.write(text)
        print("wrote %s" % a.out)
        return 0
    if a.cmd in ("adopt", "retire"):
        set_state(db, a.id, "adopted" if a.cmd == "adopt" else "retired")
        print(json.dumps({"id": a.id, "state": "adopted" if a.cmd == "adopt" else "retired"}))
        return 0
    if a.cmd == "docker-run":
        print(br.docker_run(get(db, a.id)["recipe"]))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Tests for the recipe store (recipes.py): import of the YAML files, versions on change, states, export, stamp source."""
import copy, json, os, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path

ROLE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROLE / "barrelgirl"))
import bench_recipe as br  # noqa: E402
import recipes  # noqa: E402

FIXTURES = sorted((ROLE / "tests/fixtures").glob("*.yml"))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "recipes.sqlite")
        self.db = recipes.open_db(self.db_path)

    def tearDown(self):
        self.db.close(); self.tmp.cleanup()

    def test_import_fixtures_then_same_hash_adds_no_version(self):
        self.assertEqual(recipes.cmd_import(self.db, [str(ROLE / "tests/fixtures")], "adopted"), 0)
        ids = [r["id"] for r in self.db.execute("SELECT id FROM recipes")]
        self.assertEqual(sorted(ids), sorted(br.load(str(p))["id"] for p in FIXTURES))
        recipe = br.load(str(FIXTURES[0]))
        v, changed = recipes.store(self.db, recipe)
        self.assertEqual((v, changed), (1, False))

    def test_change_makes_new_version_and_keeps_old(self):
        recipe = br.load(str(FIXTURES[0]))
        recipes.store(self.db, recipe, note="first")
        r2 = copy.deepcopy(recipe); r2["serve"]["args"].append("--foo")
        v, changed = recipes.store(self.db, r2, note="second")
        self.assertEqual((v, changed), (2, True))
        self.assertIn("--foo", recipes.get(self.db, recipe["id"])["recipe"]["serve"]["args"])
        self.assertNotIn("--foo", recipes.get(self.db, recipe["id"], version=1)["recipe"]["serve"]["args"])
        self.assertEqual(recipes.get(self.db, recipe["id"])["hash"], br.recipe_hash(r2))

    def test_invalid_recipe_is_refused(self):
        recipe = br.load(str(FIXTURES[0])); recipe["serve"]["served_names"].reverse()
        with self.assertRaises(ValueError):
            recipes.store(self.db, recipe)
        self.assertIsNone(recipes.current(self.db, recipe["id"]))

    def test_states_and_list(self):
        recipe = br.load(str(FIXTURES[0]))
        recipes.store(self.db, recipe, state="draft")
        self.assertEqual(recipes.get(self.db, recipe["id"])["state"], "draft")
        recipes.set_state(self.db, recipe["id"], "adopted")
        recipes.set_state(self.db, recipe["id"], "retired")
        self.assertEqual(recipes.get(self.db, recipe["id"])["state"], "retired")
        with self.assertRaises(ValueError):
            recipes.set_state(self.db, recipe["id"], "gone")
        with self.assertRaises(KeyError):
            recipes.get(self.db, "no-such-recipe")

    def test_cli_show_export_and_docker_run(self):
        env = dict(os.environ, BENCH_RECIPES_DB=self.db_path)
        tool = str(ROLE / "barrelgirl/recipes.py")
        run = lambda *args: subprocess.run([sys.executable, tool, *args], capture_output=True, text=True, env=env)
        self.assertEqual(run("import", str(ROLE / "tests/fixtures")).returncode, 0)
        rid = br.load(str(FIXTURES[0]))["id"]
        shown = json.loads(run("show", rid).stdout)
        self.assertEqual(shown["id"], rid)
        out = os.path.join(self.tmp.name, "exported.json")
        self.assertEqual(run("export", rid, out).returncode, 0)
        self.assertEqual(br.validate(br.load(out)), [])
        cmd = run("docker-run", rid).stdout
        self.assertIn("--served-model-name", cmd); self.assertNotIn("VLLM_API_KEY=", cmd)
        listed = run("list").stdout
        self.assertIn(rid, listed)

    def test_rebuild_carries_recipes_over_and_joins_runs(self):
        import history
        root = Path(self.tmp.name) / "results"; root.mkdir()
        recipe = br.load(str(FIXTURES[0]))
        store_db = recipes.open_db(str(root / "bench.sqlite"))
        v, _ = recipes.store(store_db, recipe, note="before rebuild"); store_db.close()
        run = root / "20261204-210000-trial"; run.mkdir()
        (run / "vbench2-trial.json").write_text(json.dumps({"label": "trial", "rows": []}))
        br.stamp(str(FIXTURES[0]), str(run), live={"engine_idle": True}, source={"store": "bench.sqlite", "version": v})
        runs = history.load_runs(root)
        self.assertTrue(runs, "the run folder must count as a run")
        history.write_sqlite(root, runs)
        db = sqlite3.connect(root / "bench.sqlite")
        self.assertEqual(db.execute("SELECT count(*) FROM recipe_versions").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT state, current_version FROM recipes WHERE id = ?", (recipe["id"],)).fetchone(), ("adopted", 1))
        row = db.execute("SELECT recipe_id, recipe_sha256, recipe_version, clean FROM run_recipes").fetchone()
        self.assertEqual(row, (recipe["id"], br.recipe_hash(recipe), v, 1))
        joined = db.execute("SELECT count(*) FROM run_recipes r JOIN recipe_versions v ON v.hash = r.recipe_sha256").fetchone()[0]
        self.assertEqual(joined, 1)
        db.close()
        history.write_sqlite(root, runs)   # a second rebuild keeps the store
        db = sqlite3.connect(root / "bench.sqlite")
        self.assertEqual(db.execute("SELECT count(*) FROM recipes").fetchone()[0], 1); db.close()

    def test_stamp_records_store_source(self):
        with tempfile.TemporaryDirectory() as d:
            src = {"store": "recipes.sqlite", "version": 3, "source": "recipe store export"}
            m = br.stamp(str(FIXTURES[0]), d, live={"engine_idle": True}, source=src)
            self.assertEqual(m["recipe_git"], src)
            self.assertEqual(json.loads(Path(d, "manifest.json").read_text())["recipe_git"]["version"], 3)


class OllamaDrafts(unittest.TestCase):
    """from-ollama drafts recipes from what the saved runs recorded (card 14)."""
    ARGS = ["ollama", "--version=0.40.19"]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = recipes.open_db(str(self.root / "r.sqlite"))
        self.add("20261201-010000-a", "small:8b", ["--num_ctx=32768"])
        self.add("20261202-010000-a", "small:8b", ["--num_ctx=65536", "--temperature=0.6", "--num_batch=512"])
        self.add("20261202-020000-b", "hf.co/org/Tiny-3B-GGUF:Q8_0", [])
        self.add("20261202-030000-v", "Org/Big", [], kind="vllm")
        self.add("20261203-010000-u", "bare:4b", None)

    def tearDown(self):
        self.db.close(); self.tmp.cleanup()

    def add(self, d, model, params, kind="ollama"):
        p = self.root / d; p.mkdir()
        (p / "vbench2-x.json").write_text(json.dumps({"model": model, "engine_kind": kind, "results": []}))
        if params is not None:
            (p / "stack.json").write_text(json.dumps({"stack_hash": "x", "hardware": {"schema": 1, "host": "gpu-host", "gpus": []},
                "engine": {"kind": kind, "args": self.ARGS + ["--model=" + model] + params}}))

    def run_it(self, *more):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            recipes.main(["--db", str(self.root / "r.sqlite"), "from-ollama", str(self.root), *more])
        return out.getvalue()

    def stored(self):
        return {r["id"]: r["state"] for r in self.db.execute("SELECT id, state FROM recipes")}

    def test_drafts_carry_the_newest_recorded_parameters(self):
        self.run_it()
        self.assertEqual(self.stored(), {"small-8b-ollama-64k": "draft", "tiny-3b-gguf-q8_0-ollama": "draft"})   # no vLLM model
        r = recipes.get(self.db, "small-8b-ollama-64k")["recipe"]
        self.assertEqual((r["host"], r["model"]["name"], r["serve"]["parameters"]), ("gpu-host", "small:8b", {"num_ctx": 65536, "temperature": 0.6}))
        self.assertEqual(recipes.get(self.db, "tiny-3b-gguf-q8_0-ollama")["recipe"]["serve"]["parameters"], {})   # no num_ctx recorded, none invented

    def test_keep_alive_comes_from_the_described_run_only(self):
        def put(d, f, **more):
            p = self.root / d / f; data = json.loads(p.read_text())
            (data["engine"] if f == "stack.json" else data).update(more)
            p.write_text(json.dumps(data))
        put("20261201-010000-a", "vbench2-x.json", keep_alive={"value": 300, "source": "api_ps"})   # an older run of small:8b
        put("20261202-020000-b", "stack.json", keep_alive={"value": None, "source": "api_ps", "at_least_s": 170})
        self.run_it()
        for rid in ("small-8b-ollama-64k", "tiny-3b-gguf-q8_0-ollama"):
            r = recipes.get(self.db, rid)["recipe"]
            self.assertNotIn("keep_alive", r["serve"]); self.assertNotIn("keep_alive", r["extra"])   # not recorded, none invented
        self.db.execute("DELETE FROM recipes"); self.db.execute("DELETE FROM recipe_versions"); self.db.commit()
        put("20261202-010000-a", "stack.json", keep_alive={"value": None, "source": "api_ps", "at_least_s": 170})
        put("20261202-010000-a", "vbench2-x.json", keep_alive={"value": 600, "source": "api_ps"})
        put("20261202-020000-b", "stack.json", keep_alive={"value": -1, "source": "ollama ps"})
        self.run_it()
        r = recipes.get(self.db, "small-8b-ollama-64k")["recipe"]
        self.assertEqual((r["serve"]["keep_alive"], r["extra"]["keep_alive"]["source"]), (600, "api_ps"))
        self.assertNotIn("keep_alive", r["serve"]["parameters"])   # no model parameter: a trial would be refused
        self.assertEqual(recipes.get(self.db, "tiny-3b-gguf-q8_0-ollama")["recipe"]["serve"]["keep_alive"], -1)

    def test_a_model_without_recorded_parameters_is_named_not_guessed(self):
        self.assertIn("skip  bare:4b", self.run_it())

    def test_dry_run_stores_nothing_and_a_known_model_is_left_alone(self):
        self.assertIn("would draft small-8b-ollama-64k", self.run_it("--dry-run"))
        self.assertEqual(self.stored(), {})
        self.run_it()
        recipes.set_state(self.db, "small-8b-ollama-64k", "retired")
        self.assertIn("kept  small:8b", self.run_it())
        self.assertEqual(self.stored()["small-8b-ollama-64k"], "retired")


if __name__ == "__main__":
    unittest.main()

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


if __name__ == "__main__":
    unittest.main()

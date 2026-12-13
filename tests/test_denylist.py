#!/usr/bin/env python3
"""Tests for the served-name deny list (card 46): the policy key, the strip-or-refuse rule, the executor on swaps and bench holds,
recipe_swap.py in a dry run (the end-to-end path every swap, hold and old chain takes), and a production pass as a hold."""
import copy, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "barrelgirl"))
sys.path.insert(0, str(ROOT / "tests"))
import bench_calendar as bc  # noqa: E402
import bench_recipe as br  # noqa: E402
import bench_remote as bx  # noqa: E402
import swap_policy as sp  # noqa: E402
import switcheroo_exec as sx  # noqa: E402
from test_switcheroo import FakeRunner, site  # noqa: E402

ALIAS = "site-production"


def production_recipe():
    """A compose-serve recipe of the production model (the shape of a site's production recipe), with a gateway alias."""
    return {"schema": 1, "id": "p-production", "title": "production", "host": "example-host",
            "model": {"name": "org/Prod-27B", "source": "hf"},
            "engine": {"kind": "vllm", "launch": "compose-serve", "image": "vllm/vllm-openai:v1"},
            "serve": {"container_name": "vllm", "served_names": ["org/Prod-27B", "Gateway/Alias"], "args": ["--max-num-seqs=8"],
                      "env": {}, "docker": [], "mounts": [], "port": 8000},
            "thinking": {"mode": "default-on"}, "provenance": {"state": "reconstructed"}}


class Strip(unittest.TestCase):
    def test_no_list_changes_nothing(self):
        r = production_recipe()
        self.assertEqual(br.strip_denied(r, []), (r, [], []))
        self.assertEqual(br.strip_denied(r, None), (r, [], []))

    def test_extra_name_removed_on_a_copy(self):
        r = production_recipe()
        r["serve"]["served_names"].append(ALIAS)
        out, removed, errs = br.strip_denied(r, [ALIAS])
        self.assertEqual((removed, errs), ([ALIAS], []))
        self.assertEqual(out["serve"]["served_names"], ["org/Prod-27B", "Gateway/Alias"])
        self.assertIn(ALIAS, r["serve"]["served_names"], "the caller's recipe is not changed")
        # only the served names differ: same image, flags and weights (speed stays comparable)
        self.assertEqual({k: v for k, v in out["serve"].items() if k != "served_names"},
                         {k: v for k, v in r["serve"].items() if k != "served_names"})
        self.assertEqual((out["engine"], out["model"]), (r["engine"], r["model"]))

    def test_refusals(self):
        r = production_recipe()
        r["serve"]["served_names"] = [ALIAS]
        r["model"]["name"] = ALIAS
        _, _, errs = br.strip_denied(r, [ALIAS])
        self.assertTrue(any("primary served name" in e for e in errs), errs)
        r = production_recipe()
        r["serve"]["args"].append("--served-model-name=org/Prod-27B,%s" % ALIAS)
        _, _, errs = br.strip_denied(r, [ALIAS])
        self.assertTrue(any("serve arg --served-model-name" in e for e in errs), errs)

    def test_live_check(self):
        self.assertEqual(br.denied_live(["org/Prod-27B", ALIAS], [ALIAS]), [ALIAS])
        self.assertEqual(br.denied_live(["org/Prod-27B"], [ALIAS]), [])


class PolicySchema(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data):
        p = os.path.join(self.tmp.name, "policy.json")
        Path(p).write_text(json.dumps(data))
        return p

    def test_older_policy_without_the_key_is_an_empty_list(self):
        self.assertEqual(sp.load(self.write({"images": ["x"]}))["served_name_denylist"], [])
        self.assertEqual(br.policy_denylist(self.write({"images": ["x"]})), [])
        self.assertEqual(br.policy_denylist(os.path.join(self.tmp.name, "absent.json")), [], "no policy file: no switcheroo, no list")

    def test_the_key_loads_and_is_checked(self):
        self.assertEqual(sp.load(self.write({"served_name_denylist": [ALIAS]}))["served_name_denylist"], [ALIAS])
        for bad in ("site-production", [""], [" x"], [1], ["a b"], ["bench-trial"]):
            with self.assertRaises(ValueError, msg=bad):
                sp.load(self.write({"served_name_denylist": bad}))

    def test_unreadable_policy_fails_closed_for_the_swap_tool(self):
        p = os.path.join(self.tmp.name, "policy.json")
        open(p, "w").write("{not json")
        with self.assertRaises(ValueError):
            br.policy_denylist(p)
        with self.assertRaises(ValueError):
            br.policy_denylist(self.write({"served_name_denylist": "x"}))

    def test_policy_check_refuses_what_cannot_be_stripped(self):
        pol, r = site(self.tmp.name)
        pol = dict(pol, served_name_denylist=[ALIAS])
        r["serve"]["served_names"].append(ALIAS)
        self.assertEqual(sp.check(r, pol), [], "a removable name is not an error: the executor strips it")
        r["serve"]["args"].append("--foo=%s" % ALIAS)
        self.assertTrue(any("denied served name" in e for e in sp.check(r, pol)))


class ExecSwap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pol, self.r = site(self.tmp.name)
        self.pol = dict(pol, served_name_denylist=[ALIAS])
        self.state = os.path.join(self.tmp.name, "state")
        self._load = sx.engine_load
        sx.engine_load = lambda engine: 0.0

    def tearDown(self):
        sx.engine_load = self._load
        self.tmp.cleanup()

    def swap(self, recipe, rid):
        run = FakeRunner()
        req = {"action": "swap", "recipe": recipe, "version": 2, "hash": br.recipe_hash(recipe), "minutes": 30}
        return run, sx.Exec(self.state, self.pol, "/x/recipe_swap.py", "http://127.0.0.1:1", run).handle(rid, req)

    def test_swap_strips_the_denied_name_and_logs_it(self):
        r = copy.deepcopy(self.r)
        r["serve"]["served_names"].append(ALIAS)
        run, res = self.swap(r, "20261213-100000-000001")
        self.assertEqual(res["state"], "started", res)
        self.assertEqual(res["served_names_removed"], [ALIAS])
        saved = json.load(open(os.path.join(self.state, "recipes", "20261213-100000-000001.json")))
        self.assertNotIn(ALIAS, saved["serve"]["served_names"])
        self.assertEqual(saved["serve"]["served_names"], self.r["serve"]["served_names"])
        st = json.load(open(os.path.join(self.state, "state.json")))
        self.assertEqual(st["served_names_removed"], [ALIAS])
        self.assertEqual(st["hash"], br.recipe_hash(r), "the store hash of the requested version is kept")

    def test_clean_recipe_untouched(self):
        run, res = self.swap(self.r, "20261213-100000-000002")
        self.assertEqual(res["state"], "started")
        self.assertNotIn("served_names_removed", res)
        saved = json.load(open(os.path.join(self.state, "recipes", "20261213-100000-000002.json")))
        self.assertEqual(br.recipe_hash(saved), br.recipe_hash(self.r))

    def test_swap_refused_when_the_primary_is_denied(self):
        pol = dict(self.pol, served_name_denylist=[self.r["serve"]["served_names"][0]])
        self.pol = pol
        run, res = self.swap(self.r, "20261213-100000-000003")
        self.assertEqual(res["state"], "refused")
        self.assertTrue(any("primary served name" in e for e in res["errors"]), res)
        self.assertFalse([c for c in run.calls if c[0] == "systemd-run"])


class ExecHold(unittest.TestCase):
    """A production pass is an ordinary bench hold of the production recipe: refused when the recipe is not stored, checked against
    the deny list, then the same hold unit and slot-end revert timer as any recipe."""
    HOLD = {"action": "bench-hold", "recipe": "p-production", "label": "prod-20261216", "real": "org/Prod-27B", "slot": "w1234abcd",
            "minutes": 300}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pol, _ = site(self.tmp.name)
        self.pol = dict(pol, served_name_denylist=[ALIAS])
        self.state = os.path.join(self.tmp.name, "state")
        self.rd = os.path.join(self.tmp.name, "recipes")
        os.makedirs(self.rd)
        self._env = os.environ.get("BENCH_RECIPES_DIR")
        os.environ["BENCH_RECIPES_DIR"] = self.rd
        self._cal = bc.open_calendar
        bc.open_calendar = lambda *a: SimpleNamespace(nowdt=self._cal(self.state, self.pol).nowdt, slot_conflict=lambda *a: None)

    def tearDown(self):
        bc.open_calendar = self._cal
        if self._env is None:
            os.environ.pop("BENCH_RECIPES_DIR", None)
        else:
            os.environ["BENCH_RECIPES_DIR"] = self._env
        self.tmp.cleanup()

    def store(self, recipe):
        json.dump(recipe, open(os.path.join(self.rd, recipe["id"] + ".yml"), "w"))   # JSON is YAML

    def hold(self, req, rid):
        run = FakeRunner()
        return run, sx.Exec(self.state, self.pol, "/x/recipe_swap.py", "http://127.0.0.1:1", run,
                            reboot_hold=os.path.join(self.tmp.name, "rh")).handle(rid, req)

    def test_production_pass_goes_through_a_hold(self):
        r = production_recipe()
        r["serve"]["served_names"].append(ALIAS)   # even a stored copy that serves the alias: the hold strips it
        self.store(r)
        run, res = self.hold(self.HOLD, "20261216-230000-000001")
        self.assertEqual(res["state"], "started", res)
        self.assertEqual(res["served_names_removed"], [ALIAS])
        sr = [c for c in run.calls if c[0] == "systemd-run"]
        self.assertEqual(sr[0][2], bx.HOLD_UNIT)
        self.assertEqual(sr[0][sr[0].index("--recipe") + 1], "p-production")
        self.assertIn("--on-active=300min", sr[1])   # the revert timer at the slot end brings production back with its alias

    def test_the_word_production_is_not_a_recipe(self):
        run, res = self.hold(dict(self.HOLD, recipe="production"), "20261216-230000-000002")
        self.assertEqual(res["state"], "refused")
        self.assertIn("not the word production", res["errors"][0])
        self.assertFalse([c for c in run.calls if c[0] == "systemd-run"])

    def test_hold_refused_when_nothing_is_left_to_serve(self):
        r = production_recipe()
        self.store(r)
        self.pol = dict(self.pol, served_name_denylist=["org/Prod-27B"])
        run, res = self.hold(self.HOLD, "20261216-230000-000003")
        self.assertEqual(res["state"], "refused")
        self.assertFalse([c for c in run.calls if c[0] == "systemd-run"])


class SwapToolDryRun(unittest.TestCase):
    """recipe_swap.py end to end in --dry-run: it reads the site policy itself, so a hold started by any caller (switcheroo,
    bench hold, the old chain over SSH) never serves a denied name."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.rd = os.path.join(d, "recipes"); os.makedirs(self.rd)
        self.svc = os.path.join(d, "svc"); os.makedirs(self.svc)
        # the production serve.sh as the site renders it: the production alias is one of its served names
        open(os.path.join(self.svc, "serve.sh"), "w").write(
            '#!/usr/bin/env bash\nset -euo pipefail\nexec vllm serve "org/Prod-27B" \\\n  --host 0.0.0.0 \\\n  --port 8000 \\\n'
            '  --max-num-seqs 8 \\\n  --served-model-name org/Prod-27B Gateway/Alias %s\n' % ALIAS)
        self.policy = os.path.join(d, "policy.json")
        Path(self.policy).write_text(json.dumps({"served_name_denylist": [ALIAS]}))

    def tearDown(self):
        self.tmp.cleanup()

    def swap(self, recipe, policy):
        Path(os.path.join(self.rd, recipe["id"] + ".yml")).write_text(json.dumps(recipe))
        env = dict(os.environ, SWITCHEROO_POLICY=policy)
        return subprocess.run([sys.executable, str(ROOT / "barrelgirl/recipe_swap.py"), recipe["id"], "--label", "t", "--dry-run",
                               "--recipes-dir", self.rd, "--service-dir", self.svc, "--results", os.path.join(self.tmp.name, "out")],
                              capture_output=True, text=True, env=env)

    def test_production_recipe_hold_drops_only_the_alias(self):
        r = production_recipe()
        r["serve"]["served_names"].append(ALIAS)
        p = self.swap(r, self.policy)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("served-name deny list: %s will not be served" % ALIAS, p.stdout)
        rendered = open(os.path.join(self.tmp.name, "out", "t", "serve.sh.rendered")).read()
        self.assertIn("--served-model-name org/Prod-27B Gateway/Alias\n", rendered)
        self.assertNotIn(ALIAS, rendered)
        # the only difference from the running production serve.sh is the alias
        diff = p.stdout.split("difference from the current serve.sh (order ignored):\n", 1)[1]
        changed = [l for l in diff.splitlines() if l[:1] in "+-" and not l.startswith(("+++ from", "--- current", "@@"))]
        self.assertEqual(changed, ["-%s" % ("--served-model-name org/Prod-27B Gateway/Alias " + ALIAS),
                                   "+--served-model-name org/Prod-27B Gateway/Alias"], p.stdout)

    def test_clean_recipe_also_drops_the_alias_of_the_running_serve_sh(self):
        # a stored production recipe never lists the alias; compose-serve builds the served names from the recipe, so the hold
        # still answers 404 for it and the gateway falls back
        p = self.swap(production_recipe(), self.policy)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("will not be served", p.stdout)
        self.assertNotIn(ALIAS, open(os.path.join(self.tmp.name, "out", "t", "serve.sh.rendered")).read())

    def test_refusals(self):
        r = production_recipe()
        r["serve"]["args"].append("--alias=%s" % ALIAS)
        p = self.swap(r, self.policy)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("refused by the served-name deny list", p.stderr)
        bad = os.path.join(self.tmp.name, "bad.json")
        open(bad, "w").write("{")
        p = self.swap(production_recipe(), bad)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("refused: site policy", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "out", "t")), "nothing written before the refusal")

    def test_no_policy_file_no_list(self):
        r = production_recipe()
        r["serve"]["served_names"].append(ALIAS)
        p = self.swap(r, os.path.join(self.tmp.name, "absent.json"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(ALIAS, open(os.path.join(self.tmp.name, "out", "t", "serve.sh.rendered")).read())


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Tests for llm-bench recipes: the example recipe validates, hashing is stable, the manifest records drift."""
import copy, json, os, sys, tempfile, unittest
from pathlib import Path

ROLE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROLE / "barrelgirl"))
import bench_recipe as br  # noqa: E402

RECIPES = sorted((ROLE / "tests/fixtures").glob("*.yml"))


class RecipeTests(unittest.TestCase):
    def test_committed_recipes_validate(self):
        self.assertTrue(RECIPES)
        for p in RECIPES:
            self.assertEqual(br.validate(br.load(str(p))), [], p.name)

    def test_ids_match_file_names_and_are_unique(self):
        ids = [br.load(str(p))["id"] for p in RECIPES]
        self.assertEqual(len(ids), len(set(ids)))
        for p in RECIPES:
            self.assertEqual(p.stem, br.load(str(p))["id"])

    def test_primary_name_must_be_real_model(self):
        r = br.load(str(RECIPES[0])); r["serve"]["served_names"].reverse()
        self.assertTrue(any("primary name" in e for e in br.validate(r)))

    def test_hash_ignores_key_order_but_sees_changes(self):
        r = br.load(str(RECIPES[0])); a = br.recipe_hash(r)
        self.assertEqual(a, br.recipe_hash(dict(reversed(list(r.items())))))
        r2 = copy.deepcopy(r); r2["serve"]["args"].append("--foo")
        self.assertNotEqual(a, br.recipe_hash(r2))

    def test_docker_run_has_name_aliases_and_spec_config(self):
        cmd = br.docker_run(br.load(str(RECIPES[0])))
        self.assertIn("--served-model-name thinkingmachines/Inkling-2-Mini inkling-2-mini", cmd)
        self.assertIn("--speculative-config", cmd)
        self.assertNotIn("secret", cmd.lower())

    def test_stamp_records_drift(self):
        with tempfile.TemporaryDirectory() as d:
            m = br.stamp(str(RECIPES[0]), d, live={"vllm_version": "0.0.1", "engine_idle": False}, bench={"suite": "vbench2"})
            self.assertFalse(m["clean"]); self.assertEqual(len(m["drift"]), 2)
            self.assertEqual(json.loads(Path(d, "manifest.json").read_text())["recipe_sha256"], br.recipe_hash(br.load(str(RECIPES[0]))))
            self.assertTrue(Path(d, "recipe.json").exists())
            self.assertNotIn("slot", m)
            os.environ["BENCH_SLOT"] = "w1234abcd"   # card 35: the booking of a scheduled run
            try:
                br.stamp(str(RECIPES[0]), d)
            finally:
                del os.environ["BENCH_SLOT"]
            with open(os.path.join(d, "manifest.json")) as f:
                self.assertEqual(json.load(f)["slot"], "w1234abcd")
            ok = br.stamp(str(RECIPES[0]), d, live={"vllm_version": "0.34.1rc1.dev337", "engine_idle": True})
            self.assertTrue(ok["clean"])

    def test_launch_and_source_are_validated(self):
        r = br.load(str(RECIPES[0])); r["engine"]["launch"] = "ssh"
        self.assertTrue(any("engine.launch" in e for e in br.validate(r)))
        r = br.load(str(RECIPES[0])); r["model"].pop("weights_path_on_host")
        self.assertTrue(any("weights_path_on_host" in e for e in br.validate(r)))

    def test_docker_run_command_prefix_for_images_without_a_serve_entrypoint(self):
        r = br.load(str(RECIPES[0])); r["model"]["source"] = "hf"
        self.assertNotIn(" vllm serve ", br.docker_run(r))
        r["serve"]["command_prefix"] = ["vllm", "serve"]
        self.assertEqual(br.validate(r), [])
        self.assertIn(" vllm serve %s --host 0.0.0.0" % r["model"]["name"], br.docker_run(r))
        r["serve"]["command_prefix"] = "vllm serve"
        self.assertTrue(any("command_prefix" in e for e in br.validate(r)))

    def test_tensorfold_kind_has_its_own_cli(self):
        import copy
        r = copy.deepcopy(br.load(str(RECIPES[0])))
        r["engine"].update({"kind": "tensorfold", "image": "ghcr.io/example/tensorfold", "launch": "docker-run"})
        r["model"]["source"] = "hf"
        r["serve"]["served_names"] = [r["model"]["name"], "Org/Gateway-Alias"]
        r["serve"]["args"] = ["--context", "131072", "--parallel", "auto", "--no-update-check", "--api-key-file", "/run/secrets/api_key"]
        r["serve"].pop("speculative_config", None)
        cmd = br.docker_run(r)
        self.assertIn("--entrypoint tensorfold-native ghcr.io/example/tensorfold serve %s --host 0.0.0.0" % r["model"]["name"], cmd)
        self.assertIn("--name %s --alias Org/Gateway-Alias" % r["model"]["name"], cmd)
        self.assertNotIn("VLLM_API_KEY", cmd)
        self.assertNotIn("--served-model-name", cmd)
        self.assertEqual(br.validate(r), [])
        r["engine"]["launch"] = "compose-serve"
        self.assertTrue(any("tensorfold needs engine.launch docker-run" in e for e in br.validate(r)))

    def test_docker_run_never_carries_the_key_value(self):
        cmd = br.docker_run(br.load(str(RECIPES[0])))
        self.assertIn("-e VLLM_API_KEY ", cmd + " ")
        self.assertNotIn("VLLM_API_KEY=", cmd)

    def test_serve_sh_keeps_the_secret_export_and_builds_the_exec_line(self):
        r = br.load(str(RECIPES[0])); r["model"]["source"] = "hf"
        cur = '#!/usr/bin/env bash\nset -euo pipefail\n\nexport VLLM_API_KEY="$(cat /run/secrets/vllm_api_key)"\nexec vllm serve "old" \\\n  --port 8000\n'
        text = br.render_serve_sh(r, cur)
        self.assertIn('export VLLM_API_KEY="$(cat /run/secrets/vllm_api_key)"', text)
        self.assertIn('exec vllm serve "thinkingmachines/Inkling-2-Mini"', text)
        self.assertIn("--served-model-name thinkingmachines/Inkling-2-Mini inkling-2-mini", text)
        self.assertIn("--max-model-len 262144", text)
        self.assertIn("--speculative-config", text); self.assertNotIn('"old"', text)
        with self.assertRaises(ValueError):
            br.render_serve_sh(r, "#!/bin/bash\necho nothing\n")

    def test_restore_runs_once_on_sigterm(self):
        import os, signal, subprocess, time
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d, "restored")
            code = ("import sys, time; sys.path.insert(0, %r); import bench_recipe as br\n"
                    "br.install_restore_handlers(lambda: open(%r, 'a').write('x'))\n"
                    "print('ready', flush=True); time.sleep(30)\n") % (str(ROLE / "barrelgirl"), str(marker))
            p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
            self.assertEqual(p.stdout.readline().strip(), "ready")
            p.send_signal(signal.SIGTERM)
            rc = p.wait(timeout=10)
            self.assertEqual(rc, 128 + signal.SIGTERM)
            self.assertEqual(marker.read_text(), "x")   # the atexit hook did not run it a second time

    def test_restore_runs_when_the_signal_lands_in_a_print(self):
        import signal, subprocess, time
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d, "restored")
            code = ("import sys; sys.path.insert(0, %r); import bench_recipe as br\n"
                    "br.install_restore_handlers(lambda: (print('restoring', flush=True), open(%r, 'a').write('x')))\n"
                    "print('ready', flush=True); print('y' * 10**6, flush=True); import time; time.sleep(30)\n") % (str(ROLE / "barrelgirl"), str(marker))
            p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.assertEqual(os.read(p.stdout.fileno(), 6), b"ready\n")
            time.sleep(0.5)   # the long print now waits on the full pipe
            p.send_signal(signal.SIGTERM); time.sleep(0.2)
            p.communicate(timeout=10)
            self.assertEqual(p.returncode, 128 + signal.SIGTERM)
            self.assertEqual(marker.read_text(), "x")

    def test_restore_handlers_wait_for_started(self):
        calls = []
        once = br.install_restore_handlers(lambda: calls.append(1), started=lambda: False, _signal=type("S", (), {})())
        once("test"); self.assertEqual(calls, [])

    def test_git_commit_falls_back_to_the_deploy_file(self):
        with tempfile.TemporaryDirectory() as d:
            rp = Path(d, "r.yml"); rp.write_text(RECIPES[0].read_text())
            self.assertIsNone(br.git_commit(str(rp))["commit"])
            Path(d, "GIT_COMMIT").write_text("0123456789abcdef0123456789abcdef01234567 dirty\n")
            g = br.git_commit(str(rp))
            self.assertEqual((g["commit"], g["modified_since_commit"]), ("0123456789abcdef0123456789abcdef01234567", True))
            self.assertIn("GIT_COMMIT", g["source"])

    def test_swap_dry_run_touches_nothing_but_the_results_dir(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            rd = Path(d, "recipes"); rd.mkdir(); (rd / "example-recipe.yml").write_text(RECIPES[0].read_text())
            p = subprocess.run([sys.executable, str(ROLE / "barrelgirl/recipe_swap.py"), "example-recipe", "--label", "t", "--dry-run", "--recipes-dir", str(rd),
                                "--service-dir", d, "--results", d + "/out"], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("docker run", p.stdout); self.assertIn("launch=docker-run", p.stdout)


if __name__ == "__main__":
    unittest.main()

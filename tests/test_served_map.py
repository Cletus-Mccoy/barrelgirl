#!/usr/bin/env python3
"""Served ids that a router declares (meta.model / meta.engine in /v1/models): capture, model identity, engine kind.

Three paths: a plain engine (unchanged), a router whose entries declare model and engine (llama-swap with metadata,
or any server that publishes the two fields), and a router without them (today's behaviour: the short id is the model)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[1] / "barrelgirl"
sys.path.insert(0, str(FILES))
import bench_atlas  # noqa: E402
import bench_atlas_page  # noqa: E402
import bench_ui  # noqa: E402
import capture_settings  # noqa: E402
import history  # noqa: E402

FULL = "tensorfold/Qwen3.8-Flash-Next-MLX-4bit-MTP"

PLAIN_VLLM = {"data": [{"id": "Org/Ink", "root": "Org/Ink", "max_model_len": 131072}]}
# llama-swap v282 nests every configured metadata key under meta.llamaswap and adds its own (type)
SWAP_DECLARED = {"data": [
    {"id": "qwen3.8-flash-next", "owned_by": "llama-swap", "meta": {"llamaswap": {"type": "model", "model": FULL, "engine": "tensorfold"}}},
    {"id": "gemma-4-31b", "owned_by": "llama-swap", "meta": {"llamaswap": {"type": "model", "model": "google/gemma-4-31b-it", "engine": "vllm"}}},
    {"id": "no-metadata", "owned_by": "llama-swap", "meta": {"llamaswap": {"type": "model"}}}]}
SWAP_BARE = {"data": [{"id": "qwen3.8-flash-next", "owned_by": "llama-swap", "meta": {"llamaswap": {"type": "model"}}}]}
# a server that publishes the two fields at the top of meta (the switcheroo's planned on_demand mode)
TOP_LEVEL = {"data": [{"id": "chat-big", "meta": {"model": "Org/Big", "engine": "sglang"}}]}


def run(dirname, epoch, model, model_map=None):
    """A speed-suite run straight at the router (no alias map), as the loader hands it over."""
    meta = {"model_names": {}}
    if model_map is not None:
        meta["settings"] = {"engine": {"url": "http://router", "model_map": model_map}}
    rows = [{"name": f"single-16k-{k}", "mean_decode_tps": 50.0, "agg_decode_tps": 50.0} for k in ("cold", "warm-0")]
    rows += [{"name": f"conc8-16k-{k}", "mean_decode_tps": 25.0, "agg_decode_tps": 200.0} for k in ("cold", "warm-0")]
    return {"dir": dirname, "when": dirname[:8], "epoch": epoch, "label": "", "meta": meta, "rows": [], "agents": [],
            "vbench": [{"label": "speed", "model": model, "thinking_requested": "default", "results": rows}]}


SWAP_MAP = capture_settings.served_map(json.dumps(SWAP_DECLARED))


class Capture(unittest.TestCase):
    def test_plain_engine_has_no_map(self):
        self.assertEqual(capture_settings.served_map(json.dumps(PLAIN_VLLM)), {})

    def test_llama_swap_metadata_is_read_under_meta_llamaswap(self):
        self.assertEqual(SWAP_MAP, {"gemma-4-31b": {"model": "google/gemma-4-31b-it", "engine": "vllm"},
                                    "qwen3.8-flash-next": {"model": FULL, "engine": "tensorfold"}})

    def test_router_without_metadata_has_no_map(self):
        self.assertEqual(capture_settings.served_map(json.dumps(SWAP_BARE)), {})

    def test_top_level_meta_needs_no_llamaswap_block(self):
        self.assertEqual(capture_settings.served_map(json.dumps(TOP_LEVEL)), {"chat-big": {"model": "Org/Big", "engine": "sglang"}})

    def test_unreadable_list_is_no_map(self):
        for text in (None, "", "not json", "[]", '{"data": "x"}'):
            self.assertEqual(capture_settings.served_map(text), {})

    def test_snapshot_without_key_keeps_its_old_fields_and_adds_the_map(self):
        pages = {"/v1/models": json.dumps(SWAP_DECLARED)}
        orig = capture_settings.http_get
        capture_settings.http_get = lambda url, key="", timeout=8: next((v for k, v in pages.items() if url.endswith(k)), None)
        try:
            snap = capture_settings.engine_snapshot("http://router")
        finally:
            capture_settings.http_get = orig
        self.assertEqual(snap["model_map"], SWAP_MAP)
        self.assertNotIn("model_id", snap)     # the first entry is not the loaded model behind a router: never recorded without a key, as before


class Identity(unittest.TestCase):
    def test_plain_engine_is_unchanged(self):
        r = run("20261210-010000-plain", 10, "Org/Ink")
        self.assertEqual(bench_ui.resolve(r, [r], "Org/Ink", "Org/Ink"), ("Org/Ink", False, ""))

    def test_declared_short_id_resolves_to_the_full_name_and_engine(self):
        r = run("20261214-010000-swap", 40, "qwen3.8-flash-next", SWAP_MAP)
        self.assertEqual(bench_ui.resolve(r, [r], "qwen3.8-flash-next", "qwen3.8-flash-next"), (FULL, False, "tensorfold"))
        self.assertEqual(bench_ui.resolve_model(r, [r], "qwen3.8-flash-next", "qwen3.8-flash-next"), (FULL, False))

    def test_router_without_metadata_keeps_the_short_id(self):
        r = run("20261214-010000-swap", 40, "qwen3.8-flash-next", {})
        self.assertEqual(bench_ui.resolve(r, [r], "qwen3.8-flash-next", "qwen3.8-flash-next"), ("qwen3.8-flash-next", False, ""))

    def test_run_without_map_uses_the_nearest_map_marked_inferred(self):
        old = run("20261213-010000-old", 30, "qwen3.8-flash-next")
        far = run("20261201-010000-far", 1, "qwen3.8-flash-next", {"qwen3.8-flash-next": {"model": "Org/Other", "engine": "vllm"}})
        near = run("20261214-010000-near", 40, "qwen3.8-flash-next", SWAP_MAP)
        self.assertEqual(bench_ui.resolve(old, [far, old, near], "qwen3.8-flash-next", "qwen3.8-flash-next"), (FULL, True, "tensorfold"))

    def test_own_map_decides_even_without_the_id(self):
        # the run's router declared nothing for this id: a neighbour's map must not rename it
        own = run("20261214-010000-own", 40, "gemma-4-31b", {"other": {"model": "Org/X"}})
        near = run("20261214-020000-near", 41, "gemma-4-31b", SWAP_MAP)
        self.assertEqual(bench_ui.resolve(own, [own, near], "gemma-4-31b", "gemma-4-31b"), ("gemma-4-31b", False, ""))

    def test_old_direct_card_and_router_runs_merge_into_one_model(self):
        runs = [run("20261208-010000-direct", 5, FULL), run("20261214-010000-swap", 40, "qwen3.8-flash-next", SWAP_MAP)]
        models = bench_ui.build_models(runs, history)
        self.assertEqual(list(models), [bench_ui.slug(FULL)])
        m = models[bench_ui.slug(FULL)]
        self.assertEqual(len(m.vbench), 2)
        self.assertEqual(m.engine, "tensorfold")


class EngineKind(unittest.TestCase):
    def build(self, runs):
        with tempfile.TemporaryDirectory() as t:
            for r in runs:
                r["path"] = str(Path(t) / r["dir"])
            return bench_atlas.build(runs, history)

    def test_declared_engine_is_the_kind_and_on_the_label(self):
        data = self.build([run("20261214-010000-swap", 40, "qwen3.8-flash-next", SWAP_MAP)])
        (rec,) = data["modes"]["std"]["ents"]
        self.assertEqual(rec["kind"], "tensorfold")
        self.assertTrue(rec["short"].endswith(" · TensorFold"), rec["short"])

    def test_plain_engine_stays_vllm(self):
        (rec,) = self.build([run("20261210-010000-plain", 10, "Org/Ink")])["modes"]["std"]["ents"]
        self.assertEqual(rec["kind"], "vllm")

    def test_unknown_engine_is_shown_as_it_is(self):
        self.assertEqual(bench_atlas.engine_label("sglang"), "sglang")
        self.assertEqual(bench_atlas.engine_label("tensorfold"), "TensorFold")
        self.assertEqual(bench_atlas.engine_label("vllm"), "")
        self.assertEqual(bench_atlas.engine_label(None), "")

    def test_page_groups_unknown_kinds_under_their_own_name(self):
        src = bench_atlas_page.JS
        self.assertIn("['tensorfold','Local · TensorFold']", src)
        self.assertIn("function allKinds()", src)
        self.assertNotIn("KINDS[kindOrder(r)][1]", src)   # a lookup that turned every unknown kind into the vLLM group


if __name__ == "__main__":
    unittest.main()

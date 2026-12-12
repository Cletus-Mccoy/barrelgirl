#!/usr/bin/env python3
"""weights.py (card 14): weight GB per model from the Hub file sizes or Ollama's model list, without network in the test."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "barrelgirl"))
import weights  # noqa: E402


class Weights(unittest.TestCase):
    def setUp(self):
        self.orig = weights.get_json

    def tearDown(self):
        weights.get_json = self.orig

    def test_hub_sums_safetensors_only(self):
        weights.get_json = lambda url, timeout=30: {"sha": "abcdef1234", "siblings": [
            {"rfilename": "model-00001.safetensors", "size": 10_000_000_000}, {"rfilename": "model-00002.safetensors", "size": 8_000_000_000},
            {"rfilename": "tokenizer.json", "size": 11_000_000}, {"rfilename": "x.gguf", "size": 5_000_000_000}]}
        self.assertEqual(weights.hf_weights("Org/Model"), (18.0, "hf Org/Model@abcdef12"))

    def test_hub_without_safetensors_or_unreachable(self):
        weights.get_json = lambda url, timeout=30: {"siblings": [{"rfilename": "README.md", "size": 10}]}
        self.assertIsNone(weights.hf_weights("Org/Model"))
        def boom(url, timeout=30):
            raise OSError("offline")
        weights.get_json = boom
        self.assertIsNone(weights.hf_weights("Org/Model"))

    def test_ollama_names_are_cleaned(self):
        weights.get_json = lambda url, timeout=30: {"models": [{"name": "qwen3-8b-64k:latest", "size": 5_225_000_000}, {"name": "qwen3:8b", "size": 5_225_000_000}]}
        s = weights.ollama_sizes("http://ollama:11434")
        self.assertEqual(s["qwen3-8b-64k"], 5.2)   # :latest dropped like the page keys
        self.assertEqual(s["qwen3:8b"], 5.2)

    def test_hub_params_sum_the_dtypes_not_the_hub_total(self):
        # the Hub's total under-counts packed 4-bit weights (Gemma 4 31B NVFP4: total 20.9B, BF16 + U8 = 31.3B)
        weights.get_json = lambda url, timeout=30: {"sha": "abc", "siblings": [{"rfilename": "m.safetensors", "size": 20_000_000_000}],
                                                    "safetensors": {"parameters": {"BF16": 10_464_098_156, "U8": 20_808_990_720}, "total": 20_868_591_152}}
        self.assertEqual(weights.hf_info("nvidia/Gemma-4-31B-IT-NVFP4")["params"], 31.3)

    def test_parse_param_size(self):
        self.assertEqual(weights.parse_param_size("8.2B"), 8.2)
        self.assertEqual(weights.parse_param_size("999.89M"), 1.0)
        self.assertEqual(weights.parse_param_size("30.5B"), 30.5)
        self.assertIsNone(weights.parse_param_size(""))
        self.assertIsNone(weights.parse_param_size("big"))

    def _fill(self, models, api, known=None, ollama="http://o"):
        import tempfile, json
        d = Path(tempfile.mkdtemp())
        if known is not None:
            (d / "weights.json").write_text(json.dumps(known))
        class M:
            def __init__(self, key, display):
                self.key, self.display = key, display
        orig_bm = weights.ui.build_models
        weights.ui.build_models = lambda runs, h: {k: M(k, v) for k, v in models.items()}
        weights.get_json = api
        try:
            return weights.fill(d, ollama, runs=[], quiet=True), json.loads((d / "weights.json").read_text())
        finally:
            weights.ui.build_models = orig_bm

    def test_fill_sizes_every_model_automatically(self):
        def api(url, timeout=30):
            if url.endswith("/api/tags"):
                return {"models": [{"name": "MiniCPM5:latest", "size": 6_000_000_000, "details": {"parameter_size": "8.3B"}},
                                   {"name": "qwen3:8b", "size": 5_225_000_000, "details": {"parameter_size": "8.2B"}}]}
            return {"sha": "abc", "siblings": [{"rfilename": "m.safetensors", "size": 20_000_000_000}],
                    "safetensors": {"parameters": {"BF16": 10_000_000_000, "U8": 21_000_000_000}}}
        got, disk = self._fill({"minicpm5": "MiniCPM5", "qwen3:8b": "qwen3:8b", "g": "Org/Mystery-NVFP4", "q": "Org/Thing-27B-NVFP4",
                                "claude-x": "claude-x"}, api)
        self.assertEqual(got["minicpm5"]["params"], 8.3); self.assertEqual(got["minicpm5"]["params_src"], "ollama")   # no size in the name
        self.assertEqual(got["qwen3:8b"]["params"], 8.2)                                                             # Ollama's count beats the name
        self.assertEqual((got["g"]["params"], got["g"]["params_src"]), (31.0, "hf safetensors"))                    # no size in the name
        self.assertEqual((got["q"]["params"], got["q"]["params_src"]), (27.0, "name"))                              # the name beats the Hub sum
        self.assertNotIn("claude-x", got)
        self.assertEqual(disk, got)

    def test_fill_keeps_hand_values_and_adds_missing_params(self):
        api = lambda url, timeout=30: {"models": [{"name": "nanbeige:3b", "size": 4_000_000_000, "details": {"parameter_size": "3.9B"}}]}
        got, _ = self._fill({"nanbeige:3b": "nanbeige:3b", "z": "zeta"}, api,
                            known={"nanbeige:3b": {"gb": 4.4, "src": "hand", "lane": "utility"}, "z": {"gb": 1.0, "params": 99.0}})
        self.assertEqual(got["nanbeige:3b"], {"gb": 4.4, "src": "hand", "lane": "utility", "params": 3.9, "params_src": "ollama"})
        self.assertEqual(got["z"], {"gb": 1.0, "params": 99.0})   # complete entries are not touched

    def test_fill_offline_still_writes_name_sizes(self):
        def boom(url, timeout=30):
            raise OSError("offline")
        got, _ = self._fill({"q": "Org/Qwen3-8B"}, boom)
        self.assertEqual((got["q"]["params"], got["q"]["params_src"]), (8.0, "name"))


if __name__ == "__main__":
    unittest.main()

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


if __name__ == "__main__":
    unittest.main()

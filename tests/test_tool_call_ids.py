#!/usr/bin/env python3
"""Tool call ids in synthetic histories (card 38): Mistral's tokenizer accepts only exactly 9 characters of a-z, A-Z, 0-9."""
import re
import sys
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[1] / "barrelgirl"
sys.path.insert(0, str(FILES))
import ladder  # noqa: E402

MISTRAL_ID = re.compile(r"^[a-zA-Z0-9]{9}$")


class ToolCallIds(unittest.TestCase):
    def test_ladder_ids_match_the_mistral_rule(self):
        for seed in (0, 1, 7, 42, 123456, 99999999):
            for n in range(1, 400):
                self.assertRegex(ladder.call_id(seed, n), MISTRAL_ID)

    def test_ladder_ids_are_unique_within_a_history(self):
        for seed in (0, 3, 123456):
            ids = [ladder.call_id(seed, n) for n in range(1, 1000)]
            self.assertEqual(len(ids), len(set(ids)))

    def test_agent_tasks_fallback_ids_match_the_mistral_rule(self):
        src = (FILES / "agent_tasks.py").read_text()
        self.assertIn('tc["id"] = "c%08d" % (t_turn * 10 + i)', src)
        for t_turn in range(60):
            for i in range(10):
                self.assertRegex("c%08d" % (t_turn * 10 + i), MISTRAL_ID)


if __name__ == "__main__":
    unittest.main()

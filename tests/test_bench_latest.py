#!/usr/bin/env python3
"""Tests for bench-latest.md (barrelgirl card 57): the note of the current results and its changelog."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "barrelgirl")]
import bench_atlas  # noqa: E402
import bench_latest as bl  # noqa: E402
import history  # noqa: E402
from test_bench_ui import a2a_run2, reliability, two_models, vbench_run  # noqa: E402


class Latest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)

    def render(self, runs, day):
        bl.write(self.root, bench_atlas.build(sorted(runs, key=lambda r: r["epoch"]), history), f"2026-12-{day:02d} 07:00")
        return (self.root / bl.NOTE).read_text()

    def log(self):
        return json.loads((self.root / bl.STATE).read_text())["log"]

    def rows(self, md):
        return {l.split("|")[1].strip(): [c.strip() for c in l.split("|")[2:-1]] for l in md.splitlines() if l.startswith("| ")}

    def test_the_table_shows_what_the_page_shows(self):
        rows = self.rows(self.render(two_models(self.root), 1))
        head = rows["Model"]
        self.assertEqual(len({len(r) for r in rows.values()}), 1)
        ink = dict(zip(head, rows["Ink"]))
        self.assertEqual((ink["Speed (tok/s)"], ink["Hermes"], ink["Agent Zero"], ink["Ladder v1 best"], ink["Ladder v2"], ink["Agent tasks"]),
                         ("80 at 16k", "100%", "–", "100%", "–", "–"))
        self.assertEqual(ink["Weakest rung"], "100% at 8k")
        self.assertEqual(ink["Readiness"], "100 (provisional)")   # a short ladder and one agent of three
        self.assertRegex(ink["Evidence"], r"^\d+%$")

    def test_production_model_newest_runs_and_gaps(self):
        md = self.render(two_models(self.root, rel=reliability()), 1)
        self.assertIn("| Base (production) |", md)
        self.assertIn("ladder-base: Base", md.split("## Newest runs")[1].splitlines()[2])
        gaps = [l for l in md.split("## Still to run")[1].splitlines() if l.startswith("- Ink:")][0]
        self.assertIn("ladder v2 (multi-step), agent tasks", gaps)
        self.assertNotIn("production", gaps)

    def test_changelog_has_one_line_per_change_and_none_without(self):
        runs = two_models(self.root)
        self.render(runs, 1)
        self.assertEqual(self.log(), ["2026-12-01: first table, 2 models"])
        self.render(runs, 2)
        self.assertEqual(len(self.log()), 1)   # nothing changed: no line
        runs += [a2a_run2("20261203-010000-a2a-ink", 40, "Org/Ink", "openclaw", False), vbench_run("20261203-020000-new", 41, "Org/New", 30.0, 90.0)]
        md = self.render(runs, 3)
        self.assertEqual(self.log()[1:], ["2026-12-03: Ink 1 new run; New added (1 new run); Ink readiness from 100 (provisional) to 50 (provisional)"])
        self.assertLess(md.index("2026-12-03: Ink"), md.index("2026-12-01: first"))   # newest first

    def test_changelog_keeps_the_last_thirty(self):
        runs = two_models(self.root)
        self.render(runs, 1)
        s = json.loads((self.root / bl.STATE).read_text())
        s["log"] = [f"line {i}" for i in range(bl.KEEP)]
        (self.root / bl.STATE).write_text(json.dumps(s))
        self.render(runs + [vbench_run("20261203-020000-new", 41, "Org/New", 30.0, 90.0)], 3)
        self.assertEqual((len(self.log()), self.log()[0]), (bl.KEEP, "line 1"))
        self.assertIn("New added", self.log()[-1])

    def test_a_damaged_state_starts_again(self):
        for bad in ("{", "[]", '{"table": null, "log": []}', '{"table": {"runs": []}, "log": []}'):
            (self.root / bl.STATE).write_text(bad)
            self.render(two_models(self.root), 4)
            self.assertEqual(self.log(), ["2026-12-04: first table, 2 models"])

    def test_names_cannot_break_the_note(self):
        md = self.render([vbench_run("20261203-020000-x", 41, "Org/A|B<b>[[x]]", 30.0, 90.0)], 1)
        self.assertIn(r"| A\|B\<b\>\[\[x\]\] |", md)

    def test_the_page_build_writes_it_and_survives_its_failure(self):
        with mock.patch.dict("os.environ", {"BENCH_WEIGHTS_OFFLINE": "1"}), mock.patch.object(sys, "argv", ["history.py", str(self.root)]), \
                mock.patch("builtins.print") as out:
            history.main()
            self.assertIn("# Bench latest", (self.root / bl.NOTE).read_text())
            self.assertIn("None yet.", (self.root / bl.NOTE).read_text())
            with mock.patch.object(bl, "write", side_effect=OSError("disk full")):
                history.main()
            self.assertTrue(any("disk full" in str(c) for c in out.call_args_list))
            self.assertTrue((self.root / "history.json").exists())


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Tests for the production reliability export of the llm-bench role (card 1115)."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[1] / "barrelgirl"
sys.path.insert(0, str(FILES))
import usage_export as ux  # noqa: E402

CFG = {
    "default_model": "main-model",
    "windows": [{"from": "2026-12-01T20:00:00Z", "to": "2026-12-01T22:00:00Z", "model": "other-model"}],
    "exclude": [{"from": "2026-12-01T21:00:00Z", "to": "2026-12-01T21:30:00Z"}],
    "runaway_tokens": 32000,
}


def row(when, status="success", prompt=1000, completion=100, ms=2000, alias="hermes", code=""):
    return (when, "chat", status, prompt, completion, ms, alias, code)


class UsageExport(unittest.TestCase):
    def test_attribution_by_window_and_default(self):
        out = ux.aggregate([row("2026-12-01T20:30:00Z"), row("2026-12-01T23:00:00Z")], CFG)
        self.assertEqual(out["other-model"]["requests"], 1)
        self.assertEqual(out["main-model"]["requests"], 1)

    def test_master_key_and_exclude_windows_are_left_out(self):
        out = ux.aggregate([row("2026-12-01T20:30:00Z", alias="-"), row("2026-12-01T21:10:00Z")], CFG)
        self.assertEqual(out, {})

    def test_failures_split_5xx_from_other(self):
        rows = [row("2026-12-02T10:00:00Z", "failure", code="500"), row("2026-12-02T10:01:00Z", "failure", code="401"),
                row("2026-12-02T10:02:00Z"), row("2026-12-02T10:03:00Z")]
        m = ux.aggregate(rows, CFG)["main-model"]
        self.assertEqual((m["requests"], m["failed_5xx"], m["failed_other"], m["ok"]), (4, 1, 1, 2))
        self.assertEqual(m["failed_pct"], 25.0)

    def test_runaway_counts_successful_calls_by_prompt_bucket(self):
        rows = [row("2026-12-02T10:00:00Z", prompt=90000, completion=32768), row("2026-12-02T10:01:00Z", prompt=90000),
                row("2026-12-02T10:02:00Z", prompt=5000, completion=100)]
        m = ux.aggregate(rows, CFG)["main-model"]
        by = {b["label"]: (b["ok"], b["runaway"]) for b in m["buckets"]}
        self.assertEqual(by, {"<20k": (1, 0), "20-80k": (0, 0), "80k+": (2, 1)})
        self.assertEqual(m["runaway_pct"], 33.33)

    def test_production_is_the_open_window_or_the_default(self):
        from datetime import datetime, timezone
        inside = datetime(2026, 12, 1, 20, 30, tzinfo=timezone.utc)
        outside = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
        self.assertEqual(ux.attribute(inside, CFG), "other-model")
        self.assertEqual(ux.attribute(outside, CFG), "main-model")

    def test_headline_is_the_trailing_window_and_all_time_keeps_everything(self):
        rows = [row("2026-10-01T10:00:00Z", "failure", code="500"), row("2026-10-01T11:00:00Z", "failure", code="500"),
                row("2026-11-20T10:00:00Z"), row("2026-12-02T10:00:00Z")]
        m = ux.aggregate(rows, dict(CFG, recent_days=21))["main-model"]
        self.assertEqual((m["requests"], m["failed_5xx"], m["since"]), (2, 0, "2026-11-20T10:00:00Z"))
        self.assertEqual((m["all_time"]["requests"], m["all_time"]["failed_5xx"], m["all_time"]["failed_pct"]), (4, 2, 50.0))
        self.assertEqual(m["recent_days"], 21)

    def test_auto_exclude_spans_folder_stamp_to_last_file_plus_settle(self):
        with tempfile.TemporaryDirectory() as d:
            run = Path(d) / "20261202-210400-agents-a2a-hermes-x"
            (run / "transcripts").mkdir(parents=True)
            (run / "meta.json").write_text("{}")
            (run / "transcripts" / "ep1.json").write_text("{}")
            (Path(d) / "notes").mkdir()
            (Path(d) / "20261201-000000-empty").mkdir()
            start = time.mktime((2026, 12, 2, 21, 4, 0, 0, 0, -1))
            end = time.mktime((2026, 12, 2, 21, 37, 5, 0, 0, -1))
            os.utime(run / "meta.json", (start, start))
            os.utime(run / "transcripts" / "ep1.json", (end, end))
            wins = ux.auto_exclude(d)
            self.assertEqual(len(wins), 1)
            start = ux.parse_time(wins[0]["from"])
            stop = ux.parse_time(wins[0]["to"])
            self.assertEqual(start.astimezone().strftime("%Y-%m-%d %H:%M:%S"), "2026-12-02 21:04:00")
            self.assertEqual(stop.astimezone().strftime("%Y-%m-%d %H:%M:%S"), "2026-12-02 21:39:05")
            self.assertIn("bench run 20261202-210400", wins[0]["note"])

    def test_late_rescoring_does_not_stretch_the_bench_window(self):
        with tempfile.TemporaryDirectory() as d:
            run = Path(d) / "20261027-020134-agents-a2a-openclaw-x"
            run.mkdir()
            for name, when in (("meta.json", (2026, 10, 27, 2, 1, 40)), ("ep1.json", (2026, 10, 27, 2, 11, 0)),
                               ("x.agents.json.orig", (2026, 12, 5, 1, 29, 0)), ("x.agents.json", (2026, 12, 5, 1, 29, 0))):
                (run / name).write_text("{}")
                t = time.mktime(when + (0, 0, -1))
                os.utime(run / name, (t, t))
            stop = ux.parse_time(ux.auto_exclude(d)[0]["to"])
            self.assertEqual(stop.astimezone().strftime("%Y-%m-%d %H:%M:%S"), "2026-10-27 02:13:00")
            stop = ux.parse_time(ux.auto_exclude(d, max_run_hours=24 * 60)[0]["to"])
            self.assertEqual(stop.astimezone().strftime("%Y-%m-%d"), "2026-12-05")

    def test_calls_go_to_the_served_model_outside_windows(self):
        rows = [row("2026-12-11T10:00:00Z") + ("hosted_vllm/primitive-ai/Qwen4-35B-A3B-NVFP4",),
                row("2026-12-10T10:00:00Z") + ("hosted_vllm/Inferact/Qwen3.8-27B-NVFP4",),
                row("2026-12-12T10:00:00Z") + ("ollama/qwen3:8b",)]
        out = ux.aggregate(rows, CFG)
        self.assertEqual(sorted(out), ["inferact-qwen3.8-27b-nvfp4", "primitive-ai-qwen4-35b-a3b-nvfp4", "qwen3-8b"])

    def test_a_window_wins_over_the_served_model(self):
        out = ux.aggregate([row("2026-12-01T20:30:00Z") + ("hosted_vllm/thinkingmachines/Inkling-2-Mini",)], CFG)
        self.assertEqual(list(out), ["other-model"])

    def test_router_failures_inherit_the_model_served_before_them(self):
        rows = [row("2026-12-12T10:00:00Z") + ("hosted_vllm/primitive-ai/Qwen4-35B-A3B-NVFP4",),
                row("2026-12-12T10:05:00Z", "failure", code="500") + ("chat",),
                row("2026-12-12T10:06:00Z", "failure", code="500") + ("",)]
        out = ux.aggregate(rows, dict(CFG, route="chat"))
        self.assertEqual(out["primitive-ai-qwen4-35b-a3b-nvfp4"]["requests"], 3)
        self.assertEqual(ux.aggregate([row("2026-12-12T10:05:00Z") + ("chat",)], dict(CFG, route="chat")).keys(), {"main-model"})

    def test_production_is_the_open_window_else_the_newest_call(self):
        from datetime import datetime, timezone
        calls = ux.attributed([row("2026-12-10T10:00:00Z") + ("hosted_vllm/Inferact/Qwen3.8-27B-NVFP4",),
                               row("2026-12-18T10:00:00Z") + ("hosted_vllm/primitive-ai/Qwen4-35B-A3B-NVFP4",)], CFG)
        self.assertEqual(ux.production(calls, CFG, datetime(2026, 12, 18, 12, tzinfo=timezone.utc)), "primitive-ai-qwen4-35b-a3b-nvfp4")
        self.assertEqual(ux.production(calls, CFG, datetime(2026, 12, 1, 20, 30, tzinfo=timezone.utc)), "other-model")
        self.assertEqual(ux.production([], CFG, datetime(2026, 12, 18, tzinfo=timezone.utc)), "main-model")

    def test_served_keys_match_the_page_slug(self):
        sys.path.insert(0, str(FILES))
        import bench_ui
        for model in ("hosted_vllm/Inferact/Qwen3.8-27B-NVFP4", "lm_studio/qwen4-35b-a3b", "thinkingmachines/Inkling-2-Mini"):
            bare = model.split("/", 1)[1] if model.split("/", 1)[0] in ux.PROVIDERS else model
            self.assertEqual(ux.served_key(model), bench_ui.slug(bare))

    def test_engine_down_slots_are_reported_not_scored(self):
        down = [row("2026-12-02T07:0%d:00Z" % i, "failure", code="500") for i in range(6)]
        up = [row("2026-12-02T09:00:00Z"), row("2026-12-02T09:01:00Z"), row("2026-12-02T09:02:00Z", "failure", code="500")]
        m = ux.aggregate(down + up, CFG)["main-model"]
        self.assertEqual((m["requests"], m["failed_5xx"], m["failed_pct"]), (3, 1, 33.33))
        self.assertEqual(m["outage"], {"minutes": 10, "requests": 6})
        self.assertEqual(m["all_time"]["outage"]["requests"], 6)

    def test_a_lone_failure_is_not_an_outage(self):
        rows = [row("2026-12-02T09:00:00Z", "failure", code="500"), row("2026-12-02T09:01:00Z")]
        m = ux.aggregate(rows, CFG)["main-model"]
        self.assertEqual((m["requests"], m["outage"]["minutes"]), (2, 0))

    def test_failed_rows_do_not_count_as_runaway_or_latency(self):
        m = ux.aggregate([row("2026-12-02T10:00:00Z", "failure", completion=99999, code="500")], CFG)["main-model"]
        self.assertEqual((m["runaway"], m["p95_s"]), (0, None))


if __name__ == "__main__":
    unittest.main()

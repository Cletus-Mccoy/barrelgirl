"""card 49 step 1: every result records the machine it was measured on."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "barrelgirl"))
import hardware as hw  # noqa: E402
import history  # noqa: E402
import stamp  # noqa: E402

SMI = "NVIDIA RTX PRO 6000 Blackwell, 97887, 580.95.05\nNVIDIA RTX PRO 6000 Blackwell, 97887, 580.95.05"
CPUINFO = "processor\t: 0\nmodel name\t: AMD Ryzen 9 9950X\nprocessor\t: 1\nmodel name\t: AMD Ryzen 9 9950X\n"
MEMINFO = "MemTotal:       131072000 kB\nMemFree:  1 kB\n"


class Probe(unittest.TestCase):
    def test_probe_reads_gpus_cpu_ram_and_engine(self):
        h = hw.probe("vllm", "0.14.1", host="nemo42", runner=lambda cmd: SMI, cpuinfo=CPUINFO, meminfo=MEMINFO)
        self.assertEqual((h["host"], h["gpu_count"], h["driver"], h["cpu"], h["cpu_threads"]),
                         ("nemo42", 2, "580.95.05", "AMD Ryzen 9 9950X", 2))
        self.assertEqual(h["gpus"][0], {"name": "NVIDIA RTX PRO 6000 Blackwell", "memory_mib": 97887})
        self.assertEqual(h["vram_gib"], 191.2)
        self.assertEqual(h["ram_gib"], 125.0)
        self.assertEqual(h["engine"], {"kind": "vllm", "version": "0.14.1"})

    def test_no_gpu_tool_leaves_the_gpu_fields_empty(self):
        h = hw.probe("ollama", None, host="box", runner=lambda cmd: "", cpuinfo="", meminfo="")
        self.assertEqual((h["gpus"], h["gpu_count"], h["vram_gib"], h["driver"], h["ram_gib"]), ([], 0, None, None, None))
        self.assertEqual(h["engine"], {"kind": "ollama", "version": None})


    def test_the_site_name_wins_over_the_system_name(self):
        os.environ["BENCH_HOST_NAME"] = "gamestation"
        self.addCleanup(os.environ.pop, "BENCH_HOST_NAME", None)
        self.assertEqual(hw.probe("vllm", runner=lambda cmd: "", cpuinfo="", meminfo="")["host"], "gamestation")


    def test_arm_cpu_name_comes_from_lscpu(self):
        model, _ = hw.cpu("processor\t: 0\nprocessor\t: 1\n", "Architecture: aarch64\nModel name:  Cortex-X925\nModel name:  Cortex-A725\n")
        self.assertEqual(model, "Cortex-X925 + Cortex-A725")

    def test_a_gpu_without_its_own_memory_is_unified(self):
        h = hw.probe("vllm", host="nemo42", runner=lambda cmd: "NVIDIA GB10, [N/A], 580.196.07", cpuinfo="", meminfo="", lscpu="")
        self.assertEqual((h["unified_memory"], h["vram_gib"], h["gpus"][0]["memory_mib"]), (True, None, None))
        self.assertFalse(hw.probe("vllm", host="x", runner=lambda cmd: SMI, cpuinfo="", meminfo="")["unified_memory"])
        self.assertFalse(hw.probe("vllm", host="x", runner=lambda cmd: "", cpuinfo="", meminfo="")["unified_memory"])


class ForBase(unittest.TestCase):
    def test_loopback_and_own_addresses_are_local(self):
        self.assertTrue(hw.is_local("http://127.0.0.1:8000", local=set()))
        self.assertTrue(hw.is_local("http://[::1]:8000", local=set()))
        self.assertTrue(hw.is_local("http://100.74.233.37:8000", local={"100.74.233.37"}))

    def test_a_remote_engine_records_nothing(self):
        self.assertFalse(hw.is_local("http://gpu-box:8000", local={"127.0.0.1"}))
        self.assertIsNone(hw.for_base("http://gpu-box:8000", "vllm", local={"127.0.0.1"}))

    def test_api_is_marked_api(self):
        h = hw.for_base("http://gateway:4000", "api", local=set())
        self.assertEqual((h["engine"]["kind"], h["host"], hw.hardware_id(h)), ("api", None, "api"))


class Resolve(unittest.TestCase):
    A, B, C = {"host": "a"}, {"host": "b"}, {"host": "c"}

    def test_order_stack_manifest_files(self):
        self.assertEqual(hw.resolve({"hardware": self.A}, {"live": {"hardware": self.B}}, [{"hardware": self.C}]), self.A)
        self.assertEqual(hw.resolve({}, {"live": {"hardware": self.B}}, [{"hardware": self.C}]), self.B)
        self.assertEqual(hw.resolve(None, None, [{"x": 1}, {"hardware": self.C}]), self.C)
        self.assertIsNone(hw.resolve(None, {"live": {"gpu": "old field"}}, []))

    def test_id(self):
        self.assertEqual((hw.hardware_id({"host": "nemo42"}), hw.hardware_id(None), hw.hardware_id({})), ("nemo42", "", ""))


class History(unittest.TestCase):
    def test_load_runs_gives_each_folder_its_hardware(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            a = root / "20261218-230000-new"; a.mkdir()
            (a / "vbench2-new.json").write_text(json.dumps({"suite": "vbench2", "results": []}))
            (a / "manifest.json").write_text(json.dumps({"live": {"hardware": {"host": "gamestation", "engine": {"kind": "lmstudio"}}}}))
            b = root / "20261201-230000-old"; b.mkdir()
            (b / "vbench2-old.json").write_text(json.dumps({"suite": "vbench2", "results": []}))
            runs = {r["dir"]: r for r in history.load_runs(root)}
        self.assertEqual(runs["20261218-230000-new"]["hardware_id"], "gamestation")
        self.assertEqual((runs["20261201-230000-old"]["hardware"], runs["20261201-230000-old"]["hardware_id"]), (None, ""))


class Backfill(unittest.TestCase):
    """step 3: runs from before card 49 read as the site default (nemo42), without touching their folders."""
    DEFAULT = {"schema": 1, "host": "nemo42", "gpus": [{"name": "NVIDIA GB10", "memory_mib": None}], "gpu_count": 1, "unified_memory": True}

    def make(self, root):
        old = root / "20261101-033000-old"; old.mkdir()
        (old / "vbench2-old.json").write_text(json.dumps({"suite": "vbench2", "engine_kind": "vllm", "results": []}))
        (old / "manifest.json").write_text(json.dumps({"live": {"gpu": "NVIDIA GB10, 580.95.05", "vllm_version": "0.11.0"}}))
        api = root / "20261120-010000-claude"; api.mkdir()
        (api / "ladder-claude.json").write_text(json.dumps({"suite": "ladder", "rungs": []}))
        (api / "stack.json").write_text(json.dumps({"engine": {"kind": "api"}}))
        new = root / "20261218-230000-new"; new.mkdir()
        (new / "vbench2-new.json").write_text(json.dumps({"suite": "vbench2", "results": [], "hardware": {"host": "gamestation"}}))
        return [p / f for p in (old, api, new) for f in sorted(os.listdir(p))]

    def test_old_runs_read_as_the_default_and_folders_stay_unchanged(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            files = self.make(root)
            before = {str(f): f.read_bytes() for f in files}
            (root / "HARDWARE-DEFAULT.json").write_text(json.dumps(self.DEFAULT))
            runs = {r["dir"]: r for r in history.load_runs(root)}
            self.assertEqual(before, {str(f): f.read_bytes() for f in files})   # nothing rewritten
        old = runs["20261101-033000-old"]["hardware"]
        self.assertEqual((runs["20261101-033000-old"]["hardware_id"], old["backfilled"], old["engine"], old["recorded_gpu"]),
                         ("nemo42", True, {"kind": "vllm", "version": "0.11.0"}, "NVIDIA GB10, 580.95.05"))
        self.assertEqual(runs["20261120-010000-claude"]["hardware_id"], "api")
        self.assertTrue(runs["20261120-010000-claude"]["hardware"]["backfilled"])
        self.assertEqual(runs["20261218-230000-new"]["hardware"], {"host": "gamestation"})   # a recorded block is never replaced

    def test_without_the_file_old_runs_stay_unknown(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.make(root)
            runs = {r["dir"]: r for r in history.load_runs(root)}
        self.assertEqual((runs["20261101-033000-old"]["hardware"], runs["20261101-033000-old"]["hardware_id"]), (None, ""))

    def test_a_broken_default_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "HARDWARE-DEFAULT.json").write_text("not json")
            self.assertIsNone(history.hardware_default(root))
            (root / "HARDWARE-DEFAULT.json").write_text(json.dumps({"gpus": []}))   # no host: not a machine
            self.assertIsNone(history.hardware_default(root))

    def test_each_run_gets_its_own_copy(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.make(root)
            (root / "HARDWARE-DEFAULT.json").write_text(json.dumps(self.DEFAULT))
            a = history.run_hardware(root / "20261101-033000-old", None, {"vbench": [{"engine_kind": "vllm"}]}, history.hardware_default(root))
            b = history.run_hardware(root / "20261101-033000-old", None, {"vbench": [{"engine_kind": "ollama"}]}, history.hardware_default(root))
        a["gpus"].append("x")
        self.assertEqual((len(b["gpus"]), b["engine"]["kind"]), (1, "ollama"))


class Stamp(unittest.TestCase):
    def test_stack_takes_the_manifest_hardware(self):
        m = {"live": {"hardware": {"host": "nemo42"}}}
        self.assertEqual(stamp.stack_hardware(m, "vllm"), {"host": "nemo42"})

    def test_api_without_a_manifest_is_api(self):
        self.assertEqual(stamp.stack_hardware({}, "api")["engine"]["kind"], "api")


class Writers(unittest.TestCase):
    def test_every_engine_side_writer_records_hardware(self):
        src = Path(__file__).resolve().parent.parent / "barrelgirl"
        for f in ("recipe_swap.py", "stamp.py", "vbench2.py", "ladder.py", "ladder2.py"):
            text = (src / f).read_text()
            self.assertIn("import hardware as hw", text, f)
            self.assertIn("except ImportError", text, f)   # an older host install without hardware.py keeps working
        self.assertEqual((src / "recipe_swap.py").read_text().count('live["hardware"] = hw.probe('), 2)   # vllm and ollama


if __name__ == "__main__":
    unittest.main()

"""card 48 bug 2: stamp takes the run's engine arguments from the manifest, not from whatever container runs now."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "barrelgirl"))
import stamp  # noqa: E402

ARGS = ["--model", "/models/apodex", "--max-model-len=131072", '--default-chat-template-kwargs={"enable_thinking": false}']


class Recorded(unittest.TestCase):
    def test_json_string_as_recipe_swap_writes_it(self):
        m = {"live": {"container": "bench-apodex", "container_args": '["--model", "/models/apodex"]'}}
        self.assertEqual(stamp.recorded_args(m), ("bench-apodex", ["--model", "/models/apodex"]))

    def test_missing_or_broken_record(self):
        self.assertEqual(stamp.recorded_args({}), ("", None))
        self.assertEqual(stamp.recorded_args({"live": {"container": "x", "container_args": ""}}), ("x", None))
        self.assertEqual(stamp.recorded_args({"live": {"container_args": "[not json"}}), ("", None))


class EngineArgs(unittest.TestCase):
    def test_manifest_record_wins_and_docker_is_not_asked(self):
        import json
        m = {"live": {"container": "bench-apodex", "container_args": json.dumps(ARGS)}}
        with mock.patch.object(stamp.subprocess, "check_output", side_effect=AssertionError("docker asked")):
            name, args = stamp.engine_args("vllm", "", "", m)
        self.assertEqual((name, args), ("bench-apodex", ARGS))
        self.assertEqual(stamp.default_kwargs(args), {"enable_thinking": False})

    def test_explicit_container_still_inspects_it(self):
        calls = []

        def co(cmd, **kw):
            calls.append(cmd)
            return '["--live"]'
        with mock.patch.object(stamp.subprocess, "check_output", side_effect=co):
            self.assertEqual(stamp.engine_args("vllm", "vllm", "", {"live": {"container_args": '["--old"]'}}), ("vllm", ["--live"]))
        self.assertEqual(calls[0][:3], ["docker", "inspect", "vllm"])

    def test_no_record_and_no_container_fails_clearly(self):
        with mock.patch.object(stamp.subprocess, "check_output", return_value="\n"):
            with self.assertRaises(SystemExit) as cm:
                stamp.engine_args("vllm", "", "", {})
        self.assertIn("no engine container", str(cm.exception))


if __name__ == "__main__":
    unittest.main()

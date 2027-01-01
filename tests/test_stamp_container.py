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


class KeepAlive(unittest.TestCase):
    """card 14: the keep_alive of an Ollama model, beside the arguments and outside the stack hash."""
    PS = "NAME        ID    SIZE    PROCESSOR    CONTEXT    UNTIL\nbig:8b      a1    9 GB    100% GPU     40960      Forever\nsmall:latest    b2    1 GB    100% GPU     512        4 minutes from now\n"

    def test_the_benchs_own_request_wins(self):
        asked = {"value": "180m", "source": "request"}
        with mock.patch.object(stamp.br, "ollama_ps", side_effect=AssertionError("server asked")):
            self.assertEqual(stamp.keep_alive("", "m", {"live": {"keep_alive": asked}}), asked)

    def test_from_the_server_or_the_container(self):
        with mock.patch.object(stamp.br, "ollama_ps", return_value=[{"name": "m:latest", "expires_at": "x", "pinned": True, "left_s": 9e9, "idle_s": 1.0}]):
            self.assertEqual(stamp.keep_alive("", "m", {})["value"], -1)
            self.assertIsNone(stamp.keep_alive("", "gone", {}))
        with mock.patch.object(stamp.subprocess, "check_output", return_value=self.PS):
            self.assertEqual(stamp.keep_alive("ollama", "big:8b"), {"value": -1, "source": "ollama ps", "until": "Forever"})
            self.assertEqual(stamp.keep_alive("ollama", "small"), {"value": None, "source": "ollama ps", "until": "4 minutes from now"})
        with mock.patch.object(stamp.br, "ollama_ps", side_effect=OSError("down")):
            self.assertIsNone(stamp.keep_alive("", "m", {}))

    def test_stamp_writes_it_and_the_hash_stays(self):
        import json, tempfile
        gw = {"gateway": dict(stamp.STANDARD_SAMPLING), "guard": stamp.STANDARD_GUARD, "agents": {}}
        with tempfile.TemporaryDirectory() as t:
            json.dump(gw, open(os.path.join(t, "gw.json"), "w"))
            got = []
            for keep in (None, {"value": -1, "source": "api_ps"}):
                with mock.patch.object(stamp, "engine_args", return_value=("o", ["ollama", "--model=m"])), \
                        mock.patch.object(stamp, "keep_alive", return_value=keep), mock.patch.object(stamp, "hw", None), \
                        mock.patch.object(sys, "argv", ["stamp.py", "src", os.path.join(t, "out"), "--gw-json", os.path.join(t, "gw.json"),
                                                        "--results", t, "--engine-kind", "ollama", "--model", "m"]):
                    stamp.main()
                got.append(json.load(open(os.path.join(t, "out", "stack.json"))))
        self.assertEqual(got[0]["stack_hash"], got[1]["stack_hash"])
        self.assertNotIn("keep_alive", got[0]["engine"])
        self.assertEqual(got[1]["engine"]["keep_alive"]["value"], -1)


if __name__ == "__main__":
    unittest.main()

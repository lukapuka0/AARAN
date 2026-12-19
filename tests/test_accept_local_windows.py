from contextlib import redirect_stderr, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import io
import json
import unittest


spec = spec_from_file_location(
    "accept_local_windows", Path(__file__).resolve().parents[1] / "scripts" / "accept_local_windows.py"
)
runner = module_from_spec(spec)
spec.loader.exec_module(runner)


class PythonAcceptanceRunnerTests(unittest.TestCase):
    SHA = "a" * 40
    MODEL = "hf.co/example/Qwen-test:Q4_K_M"

    def test_wrong_commit_stops_before_python_or_preflight(self):
        err = io.StringIO()
        with patch.object(runner, "invoke", return_value=b"wrong\n") as invoke, redirect_stderr(err):
            self.assertEqual(runner.main(["--expected-commit", self.SHA]), 1)
        self.assertIn("does not match", err.getvalue())
        invoke.assert_called_once()

    def test_reopen_requires_ready_receipt_and_unchanged_fixture(self):
        for reopened, changed, expected in [(True, False, 0), (False, False, 1), (True, True, 1)]:
            with self.subTest(reopened=reopened, changed=changed), TemporaryDirectory() as location:
                def invoke(args, label, **kwargs):
                    if label == "Read checkout commit":
                        return self.SHA.encode() + b"\n"
                    if label == "Check tracked checkout files":
                        return b""
                    if label == "Real local Ollama pilot":
                        self.assertTrue(kwargs["interactive"])
                        self.assertIn(self.MODEL, args)
                        run = Path(args[-1])
                        (run / "project").mkdir(parents=True)
                        (run / "pilot.txt").write_bytes(b"AARAN offline development pilot v1:paired\r\n")
                        (run / "project" / "message.txt").write_bytes(b"changed" if changed else b"original\n")
                        (run / "project" / "status.txt").write_bytes(b"pending\n")
                    if label == "Reopen plan history":
                        return b'[{"plan_id":"paired-plan"}]'
                    if label == "Reopen saved plan":
                        self.assertEqual(args[-1], "--json")
                        return json.dumps({
                            "plan_id": "paired-plan", "ready_for_human_approval": reopened,
                            "verification": "passed" if reopened else "stale",
                        }).encode()

                out, err = io.StringIO(), io.StringIO()
                with patch.object(runner, "invoke", side_effect=invoke), patch.object(
                    runner.tempfile, "mkdtemp", return_value=location,
                ), redirect_stdout(out), redirect_stderr(err):
                    result = runner.main(["--expected-commit", self.SHA, "--model", self.MODEL])
                self.assertEqual(result, expected)
                self.assertEqual("PASS:" in out.getvalue(), expected == 0)

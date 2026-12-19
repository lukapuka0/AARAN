import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
COMMAND = [sys.executable, "-B", "-m", "aaran.agents.research_demo"]


class OfflineResearchDemoTests(unittest.TestCase):
    def run_demo(self, answers, *arguments):
        return subprocess.run(
            [*COMMAND, *arguments],
            cwd=PROJECT_ROOT,
            input=answers,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )

    @staticmethod
    def output_json(stdout):
        decoder = json.JSONDecoder()
        for start, character in enumerate(stdout):
            if character != "{":
                continue
            try:
                value, _ = decoder.raw_decode(stdout, start)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict) and "status" in value and "fixture_only" in value:
                return value
        raise AssertionError("Demo did not print its JSON report.")

    def cleanup_fixture_store(self, path):
        root = Path(tempfile.gettempdir()).resolve()
        target = Path(path).resolve()
        if target.parent == root and target.name.startswith("aaran-research-fixture-"):
            shutil.rmtree(target)

    def test_command_runs_fake_registered_agent_and_prints_citations_and_log(self):
        result = self.run_demo("y\ny\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.output_json(result.stdout)
        self.assertEqual(report["status"], "completed")
        self.assertTrue(report["fixture_only"])
        self.assertEqual(report["citations"][0]["source_id"], "demo-source-1")
        self.assertEqual(
            [entry["operation"] for entry in report["access_log"]],
            ["search", "fetch"],
        )
        self.assertEqual(report["backend_calls"], ["search", "fetch"])

    def test_denial_is_visible_and_backend_is_not_called(self):
        result = self.run_demo("n\n")
        self.assertEqual(result.returncode, 2)
        report = self.output_json(result.stdout)
        self.assertEqual(report["status"], "denied")
        self.assertEqual(report["backend_calls"], [])
        self.assertEqual(report["access_log"][0]["outcome"], "denied")

    def test_opt_in_persists_actual_fixture_report_in_temporary_task_store(self):
        result = self.run_demo("y\ny\ny\n", "--persist-fixture")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.output_json(result.stdout)
        self.assertTrue(report["task_state_directory"])
        self.addCleanup(self.cleanup_fixture_store, report["task_state_directory"])
        self.assertEqual(report["saved_history"]["task_id"], report["task_id"])
        self.assertEqual(report["saved_history"]["status"], "completed")
        self.assertEqual(
            report["saved_history"]["result"]["evidence"][0]["source_id"],
            "demo-source-1",
        )
        self.assertEqual(
            report["saved_history"]["result_metadata"]["access_log"][-1]["operation"],
            "fetch",
        )

    def test_opt_in_dispatch_denial_persists_no_success_and_skips_backend(self):
        result = self.run_demo("n\n", "--persist-fixture")
        self.assertEqual(result.returncode, 2)
        report = self.output_json(result.stdout)
        self.addCleanup(self.cleanup_fixture_store, report["task_state_directory"])
        self.assertEqual(report["status"], "denied")
        self.assertEqual(report["backend_calls"], [])
        self.assertEqual(report["saved_task_status"], "awaiting_approval")
        self.assertEqual(report["saved_result_status"], "awaiting_approval")


if __name__ == "__main__":
    unittest.main()

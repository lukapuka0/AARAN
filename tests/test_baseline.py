"""Characterization checks for AARAN's pre-migration behavior."""

import unittest
from unittest.mock import patch

from agent import AARANAgent


class AgentBaselineTests(unittest.TestCase):
    def setUp(self):
        self.agent = AARANAgent()

    def test_default_mode_and_model_are_current_defaults(self):
        self.assertEqual(self.agent.mode, "assist")
        self.assertEqual(self.agent.model, "qwen3.5:9b")

    def test_observe_mode_denies_writes_and_execution(self):
        self.agent.mode = "observe"
        self.assertFalse(self.agent._may_write())
        self.assertTrue(self.agent.run_python("run_tests.py").startswith("Blocked:"))
        self.assertTrue(self.agent.launch_python("main.py").startswith("Blocked:"))

    def test_assist_mode_prompts_for_writes(self):
        self.agent.mode = "assist"
        with patch("builtins.input", return_value="n") as prompt:
            self.assertFalse(self.agent._may_write())
        prompt.assert_called_once()

    def test_approved_task_allows_writes_in_assist_mode(self):
        self.agent.mode = "assist"
        self.agent.approved_task = True
        self.assertTrue(self.agent._may_write())

    def test_autonomous_mode_allows_writes_without_prompt(self):
        self.agent.mode = "autonomous"
        with patch("builtins.input") as prompt:
            self.assertTrue(self.agent._may_write())
        prompt.assert_not_called()

    def test_safe_path_rejects_paths_outside_workspace(self):
        with self.assertRaises(PermissionError):
            self.agent.safe_path("../outside.txt")

    def test_existing_plan_can_be_loaded_without_execution(self):
        plan = self.agent.load_plan()
        self.assertIsNotNone(plan)
        self.assertTrue(plan.get("goal"))
        self.assertTrue(plan.get("steps"))
        self.assertTrue(all("description" in step for step in plan["steps"]))


if __name__ == "__main__":
    unittest.main()

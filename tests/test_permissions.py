"""Behavioral tests for the shared AARAN permission policy."""

import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from agent import AARANAgent
from security import PermissionManager, serialized_input


class PermissionManagerTests(unittest.TestCase):
    def test_task_path_approval_is_exact_and_does_not_grant_sibling_paths(self):
        manager = PermissionManager(mode="assist")
        events = []
        targets = []

        def answer(prompt):
            targets.append(prompt)
            return "y" if "first.txt" in prompt else "n"

        with tempfile.TemporaryDirectory() as directory, patch("builtins.input", side_effect=answer):
            root = Path(directory)
            first = root / "first.txt"
            second = root / "second.txt"
            self.assertTrue(manager.authorize_task_path(first, root, "write", task_id="task-one", on_permission_event=lambda kind, value: events.append((kind, value))))
            self.assertFalse(manager.authorize_task_path(second, root, "write", task_id="task-one", on_permission_event=lambda kind, value: events.append((kind, value))))

        requests = [value for kind, value in events if kind == "permission_request"]
        decisions = [value for kind, value in events if kind == "permission_decision"]
        self.assertEqual(len(requests), 2)
        self.assertNotEqual(requests[0]["request_id"], requests[1]["request_id"])
        self.assertEqual([item["approval_status"] for item in requests], ["pending", "pending"])
        self.assertEqual([item["approval_status"] for item in decisions], ["approved", "denied"])
        self.assertEqual([item["task_id"] for item in requests], ["task-one", "task-one"])
        self.assertEqual([item["operation_type"] for item in requests], ["write", "write"])
        self.assertEqual([item["target_path"] for item in requests], [str(first.resolve()), str(second.resolve())])
        self.assertEqual(len(targets), 2)

    def test_interactive_prompts_are_serialized_across_threads(self):
        manager = PermissionManager(mode="assist")
        active = 0
        maximum_active = 0
        state_lock = threading.Lock()

        def answer(_prompt):
            nonlocal active, maximum_active
            with state_lock:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.03)
            with state_lock:
                active -= 1
            return "y"

        with tempfile.TemporaryDirectory() as directory, patch("builtins.input", side_effect=answer):
            root = Path(directory)
            with ThreadPoolExecutor(max_workers=8) as pool:
                outcomes = list(pool.map(
                    lambda index: manager.authorize_task_path(root / f"{index}.txt", root, "write"),
                    range(8),
                ))
        self.assertEqual(outcomes, [True] * 8)
        self.assertEqual(maximum_active, 1)

    def test_application_input_and_permission_prompts_share_one_lock(self):
        manager = PermissionManager(mode="assist")
        active = 0
        maximum_active = 0
        guard = threading.Lock()

        def answer(_prompt=""):
            nonlocal active, maximum_active
            with guard:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.02)
            with guard:
                active -= 1
            return "y"

        with tempfile.TemporaryDirectory() as directory, patch("builtins.input", side_effect=answer):
            root = Path(directory)
            with ThreadPoolExecutor(max_workers=2) as pool:
                permission = pool.submit(manager.authorize_task_path, root / "target.txt", root, "write")
                cli_input = pool.submit(serialized_input, "You: ")
                self.assertTrue(permission.result())
                self.assertEqual(cli_input.result(), "y")
        self.assertEqual(maximum_active, 1)

    def test_modes_are_consistent_for_workspace_writes(self):
        for mode, expected in (("observe", False), ("assist", None), ("autonomous", True)):
            manager = PermissionManager(mode=mode)
            with self.subTest(mode=mode):
                if mode == "assist":
                    with patch("builtins.input", return_value="y") as prompt:
                        self.assertTrue(manager.authorize("workspace_write", "file.txt"))
                    prompt.assert_called_once()
                else:
                    with patch("builtins.input") as prompt:
                        self.assertEqual(manager.authorize("workspace_write", "file.txt"), expected)
                    prompt.assert_not_called()

    def test_external_file_access_always_requires_approval(self):
        for mode in PermissionManager.MODES:
            manager = PermissionManager(mode=mode, approved_task=True)
            with self.subTest(mode=mode), patch("builtins.input", return_value="n") as prompt:
                self.assertFalse(manager.authorize("external_read", "C:/private.txt"))
                prompt.assert_called_once()

    def test_deletion_always_requires_approval_and_observe_denies(self):
        for mode in ("assist", "autonomous"):
            manager = PermissionManager(mode=mode, approved_task=True)
            with self.subTest(mode=mode), patch("builtins.input", return_value="n") as prompt:
                self.assertFalse(manager.authorize("delete", "file.txt"))
                prompt.assert_called_once()
        manager = PermissionManager(mode="observe")
        with patch("builtins.input") as prompt:
            self.assertFalse(manager.authorize("delete", "file.txt"))
        prompt.assert_not_called()

    def test_codex_file_diff_requires_explicit_approval_in_every_mutating_mode(self):
        for mode in ("assist", "autonomous"):
            manager = PermissionManager(mode=mode, approved_task=True)
            with self.subTest(mode=mode), patch("builtins.input", return_value="n") as prompt:
                self.assertFalse(manager.authorize("codex_file_change", "Codex diff"))
                prompt.assert_called_once()
        manager = PermissionManager(mode="observe")
        with patch("builtins.input") as prompt:
            self.assertFalse(manager.authorize("codex_file_change", "Codex diff"))
        prompt.assert_not_called()

    def test_risky_operations_always_require_approval(self):
        manager = PermissionManager(mode="autonomous", approved_task=True)
        for action in ("install", "windows_settings", "shell", "cloud_sensitive"):
            with self.subTest(action=action), patch("builtins.input", return_value="n") as prompt:
                self.assertFalse(manager.authorize(action, "requested action", sensitive=True))
                prompt.assert_called_once()

    def test_cloud_data_requires_approval_regardless_of_sensitive_flag(self):
        manager = PermissionManager(mode="autonomous")
        with patch("builtins.input", return_value="y") as prompt:
            self.assertTrue(manager.authorize("cloud_sensitive", "cloud", sensitive=True))
        prompt.assert_called_once()
        with patch("builtins.input", return_value="n") as prompt:
            self.assertFalse(manager.authorize("cloud_sensitive", "openai/model", sensitive=False))
        prompt.assert_called_once()
        self.assertIn("cloud model for openai/model", prompt.call_args.args[0])
        self.assertIn("private information", prompt.call_args.args[0])


class AgentPermissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.agent = AARANAgent()
        self.agent.workspace = Path(self.temp.name).resolve()

    def tearDown(self):
        self.temp.cleanup()

    def test_observe_can_inspect_but_cannot_change_or_execute(self):
        self.agent.mode = "observe"
        (self.agent.workspace / "visible.txt").write_text("visible")
        target = self.agent.workspace / "new.txt"
        self.assertIn("Blocked:", self.agent.write_file("new.txt", "x"))
        self.assertFalse(target.exists())
        self.assertTrue(self.agent.run_python("anything.py").startswith("Blocked:"))
        self.assertTrue(self.agent.launch_python("anything.py").startswith("Blocked:"))
        self.assertIn("visible.txt", self.agent.list_files("."))

    def test_assist_write_requires_and_obeys_approval(self):
        self.agent.mode = "assist"
        with patch("builtins.input", return_value="n"):
            self.assertIn("Blocked:", self.agent.write_file("no.txt", "x"))
        self.assertFalse((self.agent.workspace / "no.txt").exists())
        with patch("builtins.input", return_value="y"):
            self.assertIn("verified", self.agent.write_file("yes.txt", "x"))
        self.assertEqual((self.agent.workspace / "yes.txt").read_text(), "x")

    def test_autonomous_workspace_write_needs_no_prompt(self):
        self.agent.mode = "autonomous"
        with patch("builtins.input") as prompt:
            self.assertIn("verified", self.agent.write_file("auto.txt", "x"))
        prompt.assert_not_called()

    def test_external_file_read_and_write_are_gated_even_in_autonomous(self):
        external = Path(self.temp.name).parent / (Path(self.temp.name).name + "_private.txt")
        external.write_text("private")
        try:
            self.agent.mode = "autonomous"
            with patch("builtins.input", return_value="n") as prompt:
                self.assertTrue(self.agent.read_file(str(external)).startswith("Blocked:"))
            prompt.assert_called_once()
            with patch("builtins.input", return_value="y"):
                self.assertEqual(self.agent.read_file(str(external)), "private")
            with patch("builtins.input", return_value="n"):
                self.assertTrue(self.agent.write_file(str(external), "changed").startswith("Blocked:"))
            self.assertEqual(external.read_text(), "private")
        finally:
            external.unlink(missing_ok=True)

    def test_deletion_never_uses_task_approval_as_a_bypass(self):
        target = self.agent.workspace / "keep.txt"
        target.write_text("keep")
        self.agent.mode = "autonomous"
        self.agent.approved_task = True
        with patch("builtins.input", return_value="n") as prompt:
            self.assertTrue(self.agent.delete_file("keep.txt").startswith("Blocked:"))
        prompt.assert_called_once()
        self.assertTrue(target.exists())
        with patch("builtins.input", return_value="y"):
            self.assertTrue(self.agent.delete_file("keep.txt").startswith("Deleted:"))
        self.assertFalse(target.exists())

    def test_observe_cannot_save_task_state(self):
        self.agent.mode = "observe"
        self.assertFalse(self.agent.save_plan({"goal": "test", "steps": []}))
        self.assertFalse((self.agent.workspace / "task_plan.json").exists())

    def test_execution_requires_mode_permission_and_is_workspace_limited(self):
        script = self.agent.workspace / "safe.py"
        script.write_text("print('ok')")
        self.agent.mode = "assist"
        with patch("builtins.input", return_value="n"), patch("agent.subprocess.run") as run:
            self.assertTrue(self.agent.run_python("safe.py").startswith("Blocked:"))
            run.assert_not_called()
        completed = type("Result", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()
        with patch("builtins.input", return_value="y"), patch("agent.subprocess.run", return_value=completed) as run:
            self.assertIn("Exit code: 0", self.agent.run_python("safe.py"))
            run.assert_called_once()
        self.agent.mode = "autonomous"
        self.agent.approved_task = False
        with patch("builtins.input", return_value="n"), patch("agent.subprocess.run") as run:
            self.assertTrue(self.agent.run_python("safe.py").startswith("Blocked:"))
            run.assert_not_called()
        self.agent.approved_task = True
        with patch("agent.subprocess.run", return_value=completed) as run:
            self.assertIn("Exit code: 0", self.agent.run_python("safe.py"))
            run.assert_called_once()
        outside_script = Path(self.temp.name).parent / "outside.py"
        outside_script.write_text("pass")
        try:
            with patch("builtins.input", return_value="y"), patch("agent.subprocess.run") as run:
                self.assertIn("limited to the workspace", self.agent.run_python(str(outside_script)))
                run.assert_not_called()
        finally:
            outside_script.unlink(missing_ok=True)

    def test_launch_requires_approval_unless_task_is_approved(self):
        script = self.agent.workspace / "gui.py"
        script.write_text("pass")
        self.agent.mode = "assist"
        with patch("builtins.input", return_value="n"), patch("agent.subprocess.Popen") as launch:
            self.assertTrue(self.agent.launch_python("gui.py").startswith("Blocked:"))
            launch.assert_not_called()
        process = type("Process", (), {"pid": 1234})()
        with patch("builtins.input", return_value="y"), patch("agent.subprocess.Popen", return_value=process) as launch:
            self.assertIn("process ID 1234", self.agent.launch_python("gui.py"))
            launch.assert_called_once()
        self.agent.mode = "autonomous"
        self.agent.approved_task = True
        with patch("builtins.input") as prompt, patch("agent.subprocess.Popen", return_value=process):
            self.assertIn("process ID 1234", self.agent.launch_python("gui.py"))
        prompt.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""Persistence, legacy migration, and restart recovery tests."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout
import io

from aaran.domain.models import (
    Approval,
    Task,
    TaskResult,
    TaskStatus,
    TaskStep,
    TaskStepStatus,
)
from aaran.tasks import TaskManager, TaskRepository
from agent import AARANAgent
from security import PermissionManager


class TaskPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name).resolve()
        self.permissions = PermissionManager(mode="autonomous")
        self.repository = TaskRepository(self.workspace)
        self.manager = TaskManager(
            self.repository, permission_manager=self.permissions,
            authorization_root=self.workspace,
        )

    def tearDown(self):
        self.temp.cleanup()

    def make_task(self, task_id, status=TaskStatus.PENDING):
        return Task(
            task_id=task_id,
            goal=f"goal {task_id}",
            steps=[TaskStep(1, "first step")],
            status=status,
            approvals=[Approval("test", f"task:{task_id}", True)],
            result=TaskResult(status, "saved result"),
        )

    def test_domain_models_round_trip_all_status_and_result_fields(self):
        task = self.make_task("domain_1", TaskStatus.PAUSED)
        task.steps[0].status = TaskStepStatus.NEEDS_ATTENTION
        loaded = Task.from_dict(task.to_dict())
        self.assertEqual(loaded.task_id, "domain_1")
        self.assertEqual(loaded.status, TaskStatus.PAUSED)
        self.assertEqual(loaded.steps[0].status, TaskStepStatus.NEEDS_ATTENTION)
        self.assertEqual(loaded.approvals[0].scope, "task:domain_1")
        self.assertEqual(loaded.result.summary, "saved result")

    def test_repository_saves_loads_and_updates_task(self):
        task = self.make_task("persist_1")
        self.repository.save(task, project_legacy=False)
        loaded = self.repository.load("persist_1")
        self.assertEqual(loaded.goal, task.goal)
        self.assertEqual(loaded.result.summary, "saved result")
        updated = self.repository.update("persist_1", status=TaskStatus.RUNNING)
        self.assertEqual(updated.status, TaskStatus.RUNNING)
        self.assertEqual(self.repository.load("persist_1").status, TaskStatus.RUNNING)
        saved_json = json.loads(self.repository.record_path("persist_1").read_text(encoding="utf-8"))
        self.assertEqual(saved_json["status"], "running")

    def test_repository_uses_central_permissions_for_task_files(self):
        task = self.make_task("denied_1")
        self.permissions.mode = "observe"
        manager = TaskManager(
            self.repository, permission_manager=self.permissions,
            authorization_root=self.workspace, legacy_projection=False,
        )
        with self.assertRaises(PermissionError):
            manager.save_managed_task(task)
        self.assertFalse(self.repository.record_path("denied_1").exists())
        self.permissions.mode = "assist"
        with patch("builtins.input", return_value="n") as prompt:
            with self.assertRaises(PermissionError):
                manager.save_managed_task(task)
        prompt.assert_called_once()
        self.assertFalse(self.repository.record_path("denied_1").exists())
        with patch("builtins.input", return_value="y") as prompt:
            saved = manager.save_managed_task(task)
        prompt.assert_called_once()
        self.assertIn(str(self.repository.record_path("denied_1").resolve()), prompt.call_args.args[0])
        self.assertEqual(saved.revision, 1)
        self.assertTrue(self.repository.record_path("denied_1").is_file())

    def test_legacy_migration_preserves_source_and_unknown_fields(self):
        legacy = {
            "goal": "legacy calculator task",
            "status": "awaiting_test_execution",
            "steps": [
                {"number": 1, "description": "finished", "status": "complete", "notes": "ok"},
                "pending legacy string step",
            ],
            "ast_evaluator": {"supported_operations": ["+", "-"]},
            "custom_metadata": {"keep": True},
        }
        legacy_bytes = json.dumps(legacy, indent=4).encode("utf-8")
        self.repository.legacy_path.write_bytes(legacy_bytes)

        migrated = self.repository.load()

        self.assertEqual(self.repository.legacy_path.read_bytes(), legacy_bytes)
        self.assertEqual(migrated.status, TaskStatus.AWAITING_APPROVAL)
        self.assertEqual(migrated.metadata["legacy_status"], "awaiting_test_execution")
        self.assertEqual(migrated.metadata["ast_evaluator"], legacy["ast_evaluator"])
        self.assertEqual(migrated.metadata["custom_metadata"], legacy["custom_metadata"])
        self.assertEqual(migrated.steps[0].status, TaskStepStatus.COMPLETED)
        self.assertEqual(migrated.steps[1].description, "pending legacy string step")

        replacement = self.make_task("new_plan_1", TaskStatus.AWAITING_APPROVAL)
        self.repository.save(replacement)
        archived_path = self.repository.record_path(migrated.task_id)
        self.assertTrue(archived_path.is_file())
        archived = Task.from_dict(json.loads(archived_path.read_text(encoding="utf-8")))
        self.assertEqual(archived.metadata["ast_evaluator"], legacy["ast_evaluator"])
        self.assertEqual(archived.legacy_original, legacy)
        self.assertEqual(json.loads(self.repository.legacy_path.read_text(encoding="utf-8"))["goal"], "goal new_plan_1")

    def test_recovery_finds_all_unfinished_statuses_but_not_completed(self):
        statuses = [
            TaskStatus.PENDING,
            TaskStatus.AWAITING_APPROVAL,
            TaskStatus.RUNNING,
            TaskStatus.PAUSED,
            TaskStatus.FAILED,
            TaskStatus.COMPLETED,
        ]
        for index, status in enumerate(statuses):
            self.repository.save(self.make_task(f"recover_{index}", status), project_legacy=False)
        recovered = self.repository.recover_unfinished()
        self.assertEqual({task.status for task in recovered}, set(statuses[:-1]))
        self.assertEqual(len(recovered), 5)

    def test_resume_prepares_interrupted_task_for_fresh_approval(self):
        interrupted = self.make_task("resume_1", TaskStatus.RUNNING)
        self.repository.save(interrupted, project_legacy=False)
        manager = self.manager
        message = manager.resume_task("resume_1")
        self.assertIn("type approve", message.lower())
        prepared = self.repository.load("resume_1")
        self.assertEqual(prepared.status, TaskStatus.AWAITING_APPROVAL)
        self.assertFalse(prepared.approvals[-1].approved)
        self.assertEqual(prepared.approvals[-1].action, "resume_requested")

    def test_task_manager_creates_and_loads_legacy_compatible_plan(self):
        manager = self.manager
        response = json.dumps({"goal": "new goal", "steps": ["one", "two"]})
        with patch("builtins.input", return_value="y"):
            message = manager.create_from_response("fallback", response)
        self.assertIn("Plan saved", message)
        plan = manager.load_plan()
        self.assertEqual(plan["goal"], "new goal")
        self.assertEqual(len(plan["steps"]), 2)
        self.assertEqual(plan["status"], "awaiting_approval")
        self.assertTrue(plan["task_id"])

    def test_fresh_repository_recovers_persisted_task_after_restart(self):
        self.repository.save(self.make_task("restart_1", TaskStatus.PAUSED), project_legacy=False)
        restarted = TaskRepository(self.workspace)
        recovered = restarted.recover_unfinished()
        self.assertEqual([(task.task_id, task.status) for task in recovered], [("restart_1", TaskStatus.PAUSED)])


class AgentTaskCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name).resolve()
        self.agent = AARANAgent()
        self.agent.workspace = self.workspace
        self.agent.permissions = PermissionManager(mode="autonomous")
        self.agent.task_repository = TaskRepository(self.workspace)
        self.agent.task_manager = TaskManager(
            self.agent.task_repository, agent=self.agent,
            permission_manager=self.agent.permissions,
            authorization_root=self.workspace,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_existing_agent_plan_execution_review_flow_is_preserved(self):
        self.agent.mode = "autonomous"
        plan = {
            "goal": "verify compatibility",
            "steps": [
                {"number": 1, "description": "first", "status": "pending", "notes": ""},
                {"number": 2, "description": "second", "status": "pending", "notes": ""},
            ],
            "status": "awaiting_approval",
        }
        self.assertTrue(self.agent.save_plan(plan))
        responses = [
            ("step one attempted", []),
            ("step two attempted", []),
            ("VERIFIED_COMPLETE review passed", [("run_python", "Exit code: 0\nTests passed")]),
        ]
        with patch("builtins.input", return_value="APPROVE"), \
             patch.object(self.agent, "_call_model_with_tools", side_effect=responses), \
             redirect_stdout(io.StringIO()):
            self.agent.execute_plan()
        stored = self.agent.task_repository.load()
        self.assertEqual(stored.status, TaskStatus.COMPLETED)
        self.assertEqual([step.status for step in stored.steps], [TaskStepStatus.COMPLETED] * 2)
        self.assertEqual(stored.result.status, TaskStatus.COMPLETED)
        self.assertTrue(stored.approvals[-1].approved)

    def test_agent_persists_failure_status_when_execution_raises(self):
        self.agent.mode = "autonomous"
        self.assertTrue(self.agent.save_plan({
            "goal": "fail safely",
            "steps": [{"number": 1, "description": "crash", "status": "pending", "notes": ""}],
            "status": "awaiting_approval",
        }))
        with patch("builtins.input", return_value="APPROVE"), \
             patch.object(self.agent, "_call_model_with_tools", side_effect=RuntimeError("simulated")), \
             redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "simulated"):
                self.agent.execute_plan()
        stored = self.agent.task_repository.load()
        self.assertEqual(stored.status, TaskStatus.FAILED)
        self.assertIn("simulated", stored.result.summary)
        self.assertFalse(self.agent.approved_task)


if __name__ == "__main__":
    unittest.main()

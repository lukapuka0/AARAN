"""Compose the real stores and staging adapter in a fixture-only review flow."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aaran.agents.local import LocalModelAgent
from aaran.agents.registry import AgentAdapterRegistry
from aaran.agents.workspace import TaskWorkspace
from aaran.models.contracts import ModelResponse
from aaran.tasks import AgentTaskOrchestrator, PlanCoordinator, PlanningService, TaskManager, TaskRepository
from aaran.tasks.staged_verification import StagedPatchVerifier, StagedVerificationError
from security import PermissionManager
from test_local_agent import FakeLocalRouter, final, tool


class VerifiedReviewHandoffTests(unittest.TestCase):
    check_id = "message-v1"
    binding_key = "fixture_review_binding"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.source = self.project / "message.txt"
        self.source.write_text("original\n", encoding="utf-8")
        self.workspace_parent = self.root / "staging"
        self.permissions = PermissionManager(mode="autonomous")
        self.registry = AgentAdapterRegistry()

    def manager(self):
        state = self.root / "tasks"
        return TaskManager(
            TaskRepository(state), permission_manager=self.permissions,
            authorization_root=state, legacy_projection=False,
        )

    @staticmethod
    def response(payload):
        return ModelResponse(json.dumps(payload), "fixture", "scripted")

    def stage(self, candidate):
        model = FakeLocalRouter([
            tool("write_file", {"path": "message.txt", "content": candidate}),
            final(),
        ])
        self.adapter = LocalModelAgent(model, self.permissions, self.project, self.workspace_parent)
        self.registry.register("local", lambda: self.adapter)
        manager = self.manager()
        orchestrator = AgentTaskOrchestrator(manager, self.registry, self.permissions)
        self.addCleanup(orchestrator.close)
        objective = "Stage an updated fixture message"
        review_model = FakeLocalRouter([self.response({
            "objective": objective,
            "tasks": [{"task_id": "edit", "description": "Update message.txt",
                       "required_agent_capabilities": ["coding"]}],
        }), self.response({"overall_status": "complete", "findings": ["Fixture review only."]})])
        coordinator = PlanCoordinator(orchestrator, PlanningService(review_model))
        plan = coordinator.create_plan(objective)
        coordinator.approve_plan(plan.task_id, True)
        with patch("builtins.input", return_value="y"):
            dispatch = asyncio.run(coordinator.dispatch_plan(plan.task_id, timeout_seconds=5))
        self.assertEqual(dispatch["state"], "completed")
        return coordinator, review_model, plan.task_id, dispatch["tasks"]["edit"]["task_id"]

    def verifier(self, manager):
        def read_patch(task_id, agent_id, dispatch_id):
            # This fixture permits only a single dispatch per task. Local
            # read_artifact is task-scoped, not a historical dispatch reader.
            task = manager.load_managed_task(task_id)
            runs = task.agent_runs if task is not None else []
            if len(runs) != 1 or agent_id != self.adapter.agent_id or (
                runs[0].get("agent_id"), runs[0].get("dispatch_id")
            ) != (agent_id, dispatch_id):
                raise StagedVerificationError("Fixture dispatch does not match the staged patch.")
            return self.adapter.read_artifact(task_id).encode("utf-8")

        return StagedPatchVerifier(
            manager, read_patch,
            {self.check_id: lambda data: b"\n+ready\n" in data},
        )

    def review(self, coordinator, plan_id, task_id):
        manager = coordinator.task_manager
        verifier = self.verifier(manager)
        receipt = verifier.verify(task_id, self.check_id)
        if verifier.status(task_id, self.check_id, expected_receipt=receipt) != "passed":
            return
        decision = coordinator.review_plan(plan_id)
        if decision["overall_status"] != "complete" or verifier.status(
            task_id, self.check_id, expected_receipt=receipt
        ) != "passed":
            return
        plan = manager.load_managed_task(plan_id)
        plan.metadata[self.binding_key] = {
            "task_id": task_id, "receipt": receipt,
            "review_count": len(plan.metadata["review_history"]),
        }
        manager.save_managed_task(plan)

    def inspect(self, plan_id, task_id):
        manager = self.manager()
        plan = manager.load_managed_task(plan_id)
        binding = plan.metadata.get(self.binding_key, {})
        status = self.verifier(manager).status(
            task_id, self.check_id, expected_receipt=binding.get("receipt"),
        )
        history = plan.metadata["review_history"]
        ready = (
            status == "passed" and binding.get("task_id") == task_id
            and bool(history) and binding.get("review_count") == len(history)
            and history[-1].get("review", {}).get("overall_status") == "complete"
        )
        return status, ready

    def test_pass_and_review_survive_readback_but_not_patch_replacement(self):
        coordinator, router, plan_id, task_id = self.stage("ready\n")
        self.assertEqual(self.inspect(plan_id, task_id), ("missing", False))
        self.review(coordinator, plan_id, task_id)
        self.assertEqual(self.inspect(plan_id, task_id), ("passed", True))
        self.assertEqual(len(router.requests), 2)

        staged = TaskWorkspace.create_or_open(
            task_id, self.project, self.workspace_parent, self.permissions
        )
        staged.write_file("message.txt", "ready\nanother line\n")
        staged.create_change_set()
        self.assertEqual(self.inspect(plan_id, task_id), ("stale", False))
        # Even a new passing check on the changed bytes cannot revive the old review.
        self.assertEqual(self.verifier(self.manager()).verify(task_id, self.check_id)["outcome"], "passed")
        self.assertEqual(self.inspect(plan_id, task_id), ("stale", False))
        self.assertEqual(self.source.read_text(encoding="utf-8"), "original\n")

    def test_failure_never_invokes_a_reviewer_that_would_say_complete(self):
        coordinator, router, plan_id, task_id = self.stage("not ready\n")
        self.review(coordinator, plan_id, task_id)
        self.assertEqual(self.inspect(plan_id, task_id), ("failed", False))
        self.assertEqual(len(router.requests), 1)

    def test_denied_read_suppresses_an_existing_pass_and_review(self):
        coordinator, _, plan_id, task_id = self.stage("ready\n")
        self.review(coordinator, plan_id, task_id)
        self.assertEqual(self.inspect(plan_id, task_id), ("passed", True))
        authorize = self.permissions.authorize_path

        def deny_patch(path, root, operation):
            return False if Path(path).name == "changes.patch" else authorize(path, root, operation)

        with patch.object(self.permissions, "authorize_path", side_effect=deny_patch):
            self.assertEqual(self.inspect(plan_id, task_id), ("denied", False))

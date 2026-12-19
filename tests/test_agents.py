import unittest
from unittest.mock import patch
import tempfile
import json
from types import SimpleNamespace

from aaran.agents import (
    AgentAdapterRegistry,
    AgentCapabilities,
    AgentRegistrationError,
    AgentResult,
    AgentTaskRequest,
    UnsupportedAgentOperationError,
)
from aaran.agents.codex import CodexAgentAdapter
from aaran.agents.fake import FakeAgentAdapter
from aaran.codex.executor import CodexTaskExecutor
from aaran.domain.models import Approval, Task, TaskResult, TaskStatus
from security import PermissionManager


class EntryPoint:
    def __init__(self, name, factory):
        self.name = name
        self.factory = factory

    def load(self):
        return self.factory


class FakeCodexExecutor:
    def __init__(self, task=None, cancel_result=True):
        self.task_manager = SimpleNamespace(load_managed_task=lambda task_id: task)
        self.active = {}
        self.cancel_result = cancel_result
        self.calls = []

    def submit_task(self, goal, **kwargs):
        self.calls.append((goal, kwargs))
        task_id = kwargs.get("task_id") or "aaran-generated-id"
        task = Task(
            task_id=task_id,
            goal=goal,
            steps=[],
            status=TaskStatus.PAUSED,
            result=TaskResult(TaskStatus.PAUSED, "Review required", [{"kind": "turn"}]),
            metadata={"executor": "codex_app_server"},
        )
        callback = kwargs.get("on_task_created")
        if callback:
            callback(task)
        if kwargs.get("on_event"):
            kwargs["on_event"]({"method": "turn/progress", "params": {"status": "working"}})
        self.last_goal = goal
        self.last_task_prompt = kwargs.get("task_prompt")
        return task

    def cancel(self, task_id):
        return self.cancel_result


class AgentArchitectureTests(unittest.TestCase):
    def _application(self, app_data):
        with patch.dict("os.environ", {"LOCALAPPDATA": str(app_data)}):
            from agent import AARANAgent
            return AARANAgent()

    def test_application_exposes_orchestrator_with_codex_behind_universal_registry(self):
        with tempfile.TemporaryDirectory() as app_data:
            with patch.dict("os.environ", {"LOCALAPPDATA": app_data}):
                from agent import AARANAgent
                application = AARANAgent()
                self.addCleanup(application.task_orchestrator.close)

        self.assertEqual(application.agent_registry.agent_ids, ("codex", "local"))
        self.assertIs(application.task_orchestrator.task_manager, application.managed_task_manager)
        self.assertIs(application.planning_service.model_router, application.model_router)
        self.assertIs(application.plan_coordinator.orchestrator, application.task_orchestrator)
        self.assertIs(application.codex_executor.task_manager, application.managed_task_manager)
        self.assertFalse(application.codex_executor.patch_workflow_enabled)
        self.assertFalse(application.codex_executor.sandbox_verified)
        local_agent = application.agent_registry.create("local")
        self.assertEqual(local_agent.agent_id, "local")
        self.assertEqual(local_agent.capabilities.data_boundary, "local")

    def test_registry_disables_unregisters_and_explains_agent_capabilities(self):
        registry = AgentAdapterRegistry()
        registry.register("fake", FakeAgentAdapter)
        info = registry.describe_agents()[0]
        self.assertTrue(info["available"])
        self.assertIn("submit", info["operations"])
        registry.set_enabled("fake", False)
        self.assertEqual(registry.describe_agents()[0]["reason"], "disabled")
        with self.assertRaisesRegex(AgentRegistrationError, "disabled"):
            registry.create("fake")
        registry.set_enabled("fake", True)
        registry.select("fake")
        registry.unregister("fake")
        self.assertEqual(registry.agent_ids, ())
        self.assertIsNone(registry.selected_id)

    def test_fake_agent_submission_progress_result_and_artifacts(self):
        registry = AgentAdapterRegistry()
        registry.register("fake", FakeAgentAdapter)
        registry.select("fake")
        adapter = registry.create_selected()
        progress = []
        result = adapter.submit_task(
            AgentTaskRequest("Summarize the project", task_id="aaran-task-1"),
            on_progress=progress.append,
        )

        self.assertEqual(result.task_id, "aaran-task-1")
        self.assertEqual(adapter.get_result(result.task_id), result)
        self.assertEqual(adapter.get_artifacts(result.task_id), ())
        self.assertEqual(progress[0].task_id, result.task_id)
        self.assertEqual(progress[0].event_type, "completed")
        self.assertEqual(adapter.resume(result.task_id), result)
        with self.assertRaises(UnsupportedAgentOperationError):
            adapter.cancel(result.task_id)

    def test_task_summary_distinguishes_staged_applied_and_unknown_changes(self):
        from agent import AARANAgent

        staged = Task(
            task_id="staged-review",
            goal="Create a reviewable change",
            steps=[],
            status=TaskStatus.COMPLETED,
            artifacts=[{
                "agent_id": "local",
                "kind": "unified_diff",
                "name": "changes.patch",
            }],
        )
        summary = AARANAgent._task_summary(staged)
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["change_status"]["state"], "staged_for_review")
        self.assertEqual(summary["change_status"]["applied_paths"], [])

        applied = Task(
            task_id="applied-review",
            goal="Explicit applied metadata",
            steps=[],
            status=TaskStatus.PAUSED,
            metadata={"patch_applied_paths": ["src/example.py"]},
        )
        applied_summary = AARANAgent._task_summary(applied)
        self.assertEqual(applied_summary["change_status"]["state"], "applied_paths_recorded")
        self.assertEqual(applied_summary["change_status"]["applied_paths"], ["src/example.py"])

        unknown = Task(
            task_id="unknown-review",
            goal="No application record",
            steps=[],
            status=TaskStatus.COMPLETED,
        )
        self.assertEqual(
            AARANAgent._task_summary(unknown)["change_status"]["state"],
            "application_status_unknown",
        )

    def test_cli_inspection_reports_persisted_denial_and_resume_approval_state(self):
        from agent import AARANAgent

        task = Task(
            task_id="approval-review",
            goal="Inspect persisted approval state",
            steps=[],
            status=TaskStatus.AWAITING_APPROVAL,
            approvals=[
                Approval("agent_task", "task:approval-review", False),
                Approval(
                    "resume_requested", "task:approval-review", False,
                    details={"previous_status": "paused"},
                ),
            ],
        )
        application = object.__new__(AARANAgent)
        application.task_orchestrator = type(
            "ReadOnlyOrchestrator", (),
            {"get_task": lambda self, task_id: task if task_id == task.task_id else (_ for _ in ()).throw(KeyError(task_id))},
        )()
        inspected = json.loads(application.agent_task_inspect(task.task_id))
        self.assertEqual(inspected["approval_status"]["agent_task"], "denied")
        self.assertEqual(
            inspected["approval_status"]["resume"],
            "prepared_pending_fresh_approval",
        )
        self.assertEqual(inspected["status"], "awaiting_approval")

    def test_application_user_tools_create_dispatch_inspect_and_show_history(self):
        with tempfile.TemporaryDirectory() as app_data:
            application = self._application(app_data)
            self.addCleanup(application.task_orchestrator.close)
            application.set_mode("autonomous")
            adapter = FakeAgentAdapter()
            application.agent_registry.register("fake", lambda: adapter)
            application.agent_registry.select("fake")

            created = application.agent_task_create("Summarize safely", '{"scope":"tests"}')
            task_id = created.split("saved as ", 1)[1].split(";", 1)[0]
            with patch("builtins.input", return_value="y"):
                dispatched = application.agent_task_dispatch(task_id)
            self.assertIn('"status": "completed"', dispatched)
            self.assertEqual(json.loads(application.agent_task_inspect(task_id))["task_id"], task_id)
            history = json.loads(application.agent_task_history(task_id))
            self.assertEqual(history["agent_runs"][0]["agent_id"], "fake")
            self.assertIn(task_id, application.agent_task_list())

    def test_user_dispatch_reports_disabled_codex_without_claiming_success(self):
        with tempfile.TemporaryDirectory() as app_data:
            application = self._application(app_data)
            self.addCleanup(application.task_orchestrator.close)
            application.set_mode("autonomous")
            application.agent_registry.select("codex")
            created = application.agent_task_create("Do not execute")
            task_id = created.split("saved as ", 1)[1].split(";", 1)[0]
            message = application.agent_task_dispatch(task_id)
            self.assertIn("was not dispatched", message)
            self.assertIn("disabled", message)
            self.assertEqual(application.task_orchestrator.get_task(task_id).status, TaskStatus.PENDING)

    def test_user_dispatch_permission_denial_prevents_fake_agent_call(self):
        with tempfile.TemporaryDirectory() as app_data:
            application = self._application(app_data)
            self.addCleanup(application.task_orchestrator.close)
            application.set_mode("autonomous")
            adapter = FakeAgentAdapter()
            application.agent_registry.register("fake", lambda: adapter)
            application.agent_registry.select("fake")
            created = application.agent_task_create("Require approval")
            task_id = created.split("saved as ", 1)[1].split(";", 1)[0]
            application.set_mode("assist")
            # Keep approval-audit persistence permitted while denying execution.
            application.approved_task = True
            application.permissions.approved_task = False
            with patch("builtins.input", return_value="n"):
                response = application.agent_task_dispatch(task_id)
            self.assertIn('"status": "awaiting_approval"', response)
            self.assertEqual(application.task_orchestrator.get_task(task_id).status, TaskStatus.AWAITING_APPROVAL)
            with self.assertRaises(KeyError):
                adapter.get_result(task_id)

    def test_application_restart_recovers_interrupted_task_idempotently(self):
        with tempfile.TemporaryDirectory() as app_data:
            application = self._application(app_data)
            application.set_mode("autonomous")
            self.addCleanup(application.task_orchestrator.close)
            task = application.task_orchestrator.create_task("Interrupted", context={"keep": True})
            saved = application.task_orchestrator.get_task(task.task_id)
            saved.status = TaskStatus.RUNNING
            saved.metadata["orchestration_state"] = "running"
            saved.result = TaskResult(TaskStatus.PAUSED, "previous agent note")
            saved.progress.append({"event_type": "before_restart", "payload": {}})
            saved.artifacts.append({"name": "earlier", "kind": "report"})
            application.managed_task_manager.save_managed_task(saved)

            restarted = self._application(app_data)
            self.addCleanup(restarted.task_orchestrator.close)
            restarted.set_mode("autonomous")
            recovered = restarted.startup_recovery()
            record = restarted.task_orchestrator.get_task(task.task_id)
            progress_count = len(record.progress)
            restarted.startup_recovery()

            self.assertEqual(next(item.task_id for item in recovered if item.task_id == task.task_id), task.task_id)
            self.assertEqual(record.status, TaskStatus.PAUSED)
            self.assertEqual(record.metadata["interrupted_previous_result"]["summary"], "previous agent note")
            self.assertTrue(any(item["name"] == "earlier" for item in record.artifacts))
            self.assertTrue(any(item["event_type"] == "before_restart" for item in record.progress))
            self.assertEqual(len(restarted.task_orchestrator.get_task(task.task_id).progress), progress_count)
            self.assertIn(task.task_id, restarted.agent_task_recovered())

    def test_duplicate_agent_ids_are_rejected(self):
        registry = AgentAdapterRegistry()
        registry.register("fake", FakeAgentAdapter)
        with self.assertRaises(AgentRegistrationError):
            registry.register("fake", FakeAgentAdapter)

    def test_invalid_registration_and_adapter_configuration_fail_clearly(self):
        registry = AgentAdapterRegistry()
        with self.assertRaises(AgentRegistrationError):
            registry.register("Not Valid", FakeAgentAdapter)
        with self.assertRaises(AgentRegistrationError):
            registry.register("bad", object())
        registry.register("bad", lambda: SimpleNamespace(
            agent_id="bad",
            capabilities=AgentCapabilities(frozenset({"submit"})),
            submit_task=lambda request: None,
            get_result=lambda task_id: None,
            get_artifacts=lambda task_id: (),
            cancel=lambda task_id: False,
            resume=lambda task_id: False,
        ))
        with self.assertRaisesRegex(AgentRegistrationError, "missing required operations"):
            registry.create("bad")

    def test_unknown_declared_operations_are_rejected(self):
        registry = AgentAdapterRegistry()
        registry.register("future", lambda: SimpleNamespace(
            agent_id="future",
            capabilities=AgentCapabilities(frozenset({"submit", "progress", "result", "artifacts", "teleport"})),
            submit_task=lambda request: None,
            get_result=lambda task_id: None,
            get_artifacts=lambda task_id: (),
            cancel=lambda task_id: False,
            resume=lambda task_id: False,
        ))
        with self.assertRaisesRegex(AgentRegistrationError, "unsupported operation names"):
            registry.create("future")

    def test_unknown_selection_and_entry_point_registration(self):
        registry = AgentAdapterRegistry()
        with self.assertRaisesRegex(AgentRegistrationError, "Unknown agent"):
            registry.select("missing")
        loaded = registry.load_entry_points([EntryPoint("fake", FakeAgentAdapter)])
        self.assertEqual(loaded, ("fake",))
        self.assertEqual(registry.create("fake").agent_id, "fake")

    def test_codex_adapter_uses_aaraan_task_id_and_normalizes_progress(self):
        executor = FakeCodexExecutor()
        adapter = CodexAgentAdapter(executor)
        progress = []
        result = adapter.submit_task(
            AgentTaskRequest("Implement a feature", task_id="owned-by-aaran"),
            on_progress=progress.append,
        )

        self.assertEqual(result.task_id, "owned-by-aaran")
        self.assertEqual(executor.calls[0][1]["task_id"], "owned-by-aaran")
        self.assertEqual(progress[0].task_id, "owned-by-aaran")
        self.assertEqual(progress[0].event_type, "turn/progress")
        self.assertEqual(result.status, "paused")
        self.assertTrue(adapter.capabilities.supports("cancel"))
        self.assertFalse(adapter.capabilities.supports("resume"))

    def test_codex_adapter_reads_aaraan_result_and_patch_artifact_metadata(self):
        task = Task(
            task_id="task-2",
            goal="change",
            steps=[],
            status=TaskStatus.PAUSED,
            result=TaskResult(TaskStatus.PAUSED, "Review required"),
            metadata={
                "patch_proposal_id": "proposal-1",
                "patch_proposal_digest": "digest-1",
                "patch_applied_paths": ["src/a.py"],
                "patch_declined_paths": [],
            },
        )
        adapter = CodexAgentAdapter(FakeCodexExecutor(task=task))
        result = adapter.get_result("task-2")
        artifacts = adapter.get_artifacts("task-2")

        self.assertEqual(result.summary, "Review required")
        self.assertEqual(artifacts[0].metadata["digest"], "digest-1")
        self.assertEqual(artifacts[0].metadata["applied_paths"], ("src/a.py",))

    def test_codex_resume_is_unsupported_and_context_is_structured(self):
        adapter = CodexAgentAdapter(FakeCodexExecutor())
        with self.assertRaises(UnsupportedAgentOperationError):
            adapter.resume("task-3")
        adapter.submit_task(AgentTaskRequest(
            "goal", task_id="task-context", context={"handoff": {"instruction": "review"}}, timeout_seconds=12
        ))
        self.assertIn('"instruction": "review"', adapter.executor.last_task_prompt)
        self.assertEqual(adapter.executor.last_goal, "goal")
        self.assertEqual(adapter.executor.calls[0][1]["timeout"], 12)

    def test_codex_cancellation_uses_existing_executor_permission_result(self):
        adapter = CodexAgentAdapter(FakeCodexExecutor(cancel_result=True))
        self.assertTrue(adapter.cancel("task-4"))
        denied = CodexAgentAdapter(FakeCodexExecutor(cancel_result=False))
        with self.assertRaises(UnsupportedAgentOperationError):
            denied.cancel("task-4")

    def test_codex_adapter_preserves_disabled_execution_gates(self):
        executor = CodexTaskExecutor(
            client=SimpleNamespace(),
            task_manager=SimpleNamespace(repository=SimpleNamespace()),
            permission_manager=PermissionManager(mode="assist"),
            workspace=".",
        )
        adapter = CodexAgentAdapter(executor)
        self.assertFalse(executor.patch_workflow_enabled)
        self.assertFalse(executor.sandbox_verified)
        self.assertFalse(executor.authentication_approved)
        with self.assertRaisesRegex(PermissionError, "disabled"):
            adapter.submit_task(AgentTaskRequest("must stay blocked"))

    def test_entry_point_factory_errors_are_sanitized(self):
        registry = AgentAdapterRegistry()
        registry.register("broken", lambda: (_ for _ in ()).throw(RuntimeError("sensitive detail")))
        with self.assertRaisesRegex(AgentRegistrationError, "RuntimeError") as raised:
            registry.create("broken")
        self.assertNotIn("sensitive detail", str(raised.exception))


if __name__ == "__main__":
    unittest.main()

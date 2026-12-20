import asyncio
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from aaran.agents.contracts import AgentTaskRequest
from aaran.agents.local import LocalModelAgent
from aaran.agents.workspace import AgentWorkspaceError, TaskWorkspace
from aaran.models.contracts import ModelProviderError, ModelResponse, ModelToolCall
from aaran.agents.registry import AgentAdapterRegistry
from aaran.domain.models import TaskStatus
from aaran.tasks import AgentTaskOrchestrator, ImplementationPlan, PlannedTask, PlanCoordinator, PlanningService, TaskManager, TaskRepository
from aaran.tasks.orchestrator import TaskOrchestrationError
from security import PermissionManager


class FakeLocalRouter:
    def __init__(self, responses=(), available=True, block_event=None, release_event=None):
        self.responses = list(responses)
        self.available = available
        self.requests = []
        self.block_event = block_event
        self.release_event = release_event

    def select_candidates(self, request):
        self.availability_request = request
        return [object()] if self.available else []

    def complete(self, request):
        self.requests.append(request)
        if self.block_event:
            self.block_event.set()
            self.release_event.wait(3)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class DenyWrites:
    def authorize_path(self, path, workspace, operation):
        return operation != "write"


def tool(name, arguments):
    return ModelResponse(
        "", "fake-local", "fake-model",
        tool_calls=[ModelToolCall(name, arguments)],
    )


def final(status="completed"):
    return ModelResponse(
        json.dumps({
            "status": status,
            "summary": "Reviewed and updated the staged project.",
            "needs_approval": [],
            "unsupported_operations": [],
        }),
        "fake-local",
        "fake-model",
    )


class LocalAgentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "project"
        self.source.mkdir()
        (self.source / "readme.txt").write_text("original\n", encoding="utf-8")
        (self.source / "security.py").write_text("permission rules\n", encoding="utf-8")
        (self.source / ".env").write_text("API_KEY=not-for-model\n", encoding="utf-8")
        (self.source / "api_key.txt").write_text("not-for-model\n", encoding="utf-8")
        self.workspaces = self.root / "agent-workspaces"
        self.permissions = PermissionManager(mode="autonomous")

    def make_agent(self, responses=(), available=True, permissions=None, **router_options):
        router = FakeLocalRouter(responses, available=available, **router_options)
        agent = LocalModelAgent(
            router,
            permissions or self.permissions,
            self.source,
            self.workspaces,
        )
        return agent, router

    def test_local_adapter_uses_local_tool_router_and_returns_persisted_deliverables(self):
        agent, router = self.make_agent([
            tool("list_files", {}),
            tool("read_file", {"path": "readme.txt"}),
            tool("write_file", {"path": "result.txt", "content": "created locally\n"}),
            final(),
        ])
        progress = []
        result = agent.submit_task(
            AgentTaskRequest(
                "Create the requested deliverable",
                task_id="local-task-1",
                context={
                    "workspace": str(self.source),
                    "expected_deliverables": ["result.txt"],
                    "completion_criteria": ["result.txt exists"],
                },
            ),
            progress.append,
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.task_id, "local-task-1")
        self.assertEqual(result.metadata["changed_files"], ["result.txt"])
        self.assertEqual((self.source / "readme.txt").read_text(encoding="utf-8"), "original\n")
        self.assertFalse((self.source / "result.txt").exists())
        self.assertEqual((Path(result.metadata["workspace"]) / "result.txt").read_text(encoding="utf-8"), "created locally\n")
        self.assertTrue(any(event.event_type == "file_written" for event in progress))
        self.assertTrue(all(request.required_data_boundary == "local" for request in router.requests))
        self.assertTrue(all(request.tools for request in router.requests))
        self.assertTrue(all(request.json_mode for request in router.requests))
        self.assertIn("json_output", router.availability_request.required_capabilities)
        self.assertIn('must be exactly one of these three distinct strings', router.requests[0].messages[0]["content"])
        self.assertIn('Never return the pipe-separated list as the field value', router.requests[0].messages[0]["content"])
        self.assertEqual(set(router.requests[-1].tools[0]["function"]["name"] for _ in [0]), {"list_files"})
        artifacts = agent.get_artifacts("local-task-1")
        patch_artifact = next(item for item in artifacts if item.kind == "unified_diff")
        self.assertIn("+created locally", Path(patch_artifact.path).read_text(encoding="utf-8"))
        self.assertIn("+created locally", agent.read_artifact("local-task-1"))
        reopened = LocalModelAgent(router, self.permissions, self.source, self.workspaces)
        self.assertEqual(reopened.get_result("local-task-1").summary, result.summary)
        self.assertEqual([item.metadata.get("relative_path") for item in reopened.get_artifacts("local-task-1") if item.kind == "file"], ["result.txt"])

    def test_workspace_excludes_credentials_protects_security_and_blocks_traversal(self):
        workspace = TaskWorkspace.create_or_open(
            "workspace-test", self.source, self.workspaces, self.permissions
        )
        files = workspace.list_files()
        self.assertIn("readme.txt", files)
        self.assertNotIn("security.py", files)
        self.assertNotIn(".env", files)
        self.assertNotIn("api_key.txt", files)
        for path in ("../outside.txt", str(self.root / "outside.txt"), "security.py"):
            with self.assertRaises(AgentWorkspaceError):
                workspace.write_file(path, "blocked")
        self.assertFalse((self.root / "outside.txt").exists())
        self.assertFalse((self.source / "security.py").read_text(encoding="utf-8") == "blocked")

    def test_listing_relative_directory_requests_permission_once(self):
        permissions = PermissionManager(mode="assist")
        workspace = TaskWorkspace.create_or_open(
            "single-list-approval", self.source, self.workspaces, permissions
        )
        (workspace.root / "nested").mkdir()
        events = []
        workspace.on_permission_event = lambda kind, payload: events.append((kind, payload))
        with patch("builtins.input", return_value="y") as prompt:
            workspace.list_files("nested")
        listing_requests = [
            payload for kind, payload in events
            if kind == "permission_request" and payload["operation_type"] == "list"
        ]
        self.assertEqual(len(listing_requests), 1)
        self.assertEqual(prompt.call_count, 0)

    def test_permission_denial_is_reported_and_does_not_write_staging_file(self):
        agent, _ = self.make_agent(
            [
                tool("write_file", {"path": "denied.txt", "content": "no"}),
                final(),
            ],
            permissions=DenyWrites(),
        )
        result = agent.submit_task(AgentTaskRequest("Write a file", task_id="denied-task"))
        self.assertEqual(result.status, "paused")
        self.assertTrue(result.metadata["needs_approval"])
        self.assertFalse((Path(result.metadata["workspace"]) / "denied.txt").exists())

    def test_model_approval_metadata_does_not_count_as_permission_decision(self):
        agent, _ = self.make_agent([
            ModelResponse(json.dumps({
                "status": "completed", "summary": "Reported by the model.",
                "needs_approval": ["workspace write"], "unsupported_operations": [],
            }), "fake-local", "fake-model"),
        ])
        result = agent.submit_task(AgentTaskRequest("No file operation", task_id="model-approval-claim"))
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.metadata["needs_approval"], [])

    def test_approved_staging_write_records_task_bound_request_and_outcome(self):
        permissions = PermissionManager(mode="assist")
        router = FakeLocalRouter([
            tool("write_file", {"path": "approved.txt", "content": "approved\n"}),
            final(),
        ])
        agent = LocalModelAgent(router, permissions, self.source, self.workspaces)
        observed = []
        with patch("builtins.input", return_value="y") as prompt:
            result = agent.submit_task(AgentTaskRequest("Write a staging file", task_id="scoped-approval"), observed.append)

        self.assertEqual(result.status, "completed")
        write_requests = [event for event in observed if event.event_type == "permission_request" and event.payload.get("operation_type") == "write"]
        self.assertEqual(len(write_requests), 1)
        request = write_requests[0].payload
        self.assertEqual(request["task_id"], "scoped-approval")
        self.assertEqual(request["target_path"], str((self.workspaces / "scoped-approval" / "workspace" / "approved.txt").resolve()))
        self.assertTrue(request["request_id"])
        decision = next(event.payload for event in observed if event.event_type == "permission_decision" and event.payload["request_id"] == request["request_id"])
        outcome = next(event.payload for event in observed if event.event_type == "permission_outcome" and event.payload["request_id"] == request["request_id"])
        self.assertEqual(decision["approval_status"], "approved")
        self.assertEqual(outcome["outcome"], "authorized")
        self.assertTrue(any("workspace_write" in call.args[0] for call in prompt.call_args_list))

    def test_denied_staging_write_records_denial_and_preserves_paused_status(self):
        permissions = PermissionManager(mode="assist")
        router = FakeLocalRouter([
            tool("write_file", {"path": "denied-by-user.txt", "content": "must not exist"}),
            final(),
        ])
        agent = LocalModelAgent(router, permissions, self.source, self.workspaces)
        observed = []
        with patch("builtins.input", return_value="n"):
            result = agent.submit_task(AgentTaskRequest("Write a staging file", task_id="denied-by-user"), observed.append)
        self.assertEqual(result.status, "paused")
        self.assertEqual(len(result.metadata["needs_approval"]), 1)
        self.assertEqual(result.metadata["needs_approval"][0]["approval_status"], "denied")
        self.assertFalse((self.workspaces / "denied-by-user" / "workspace" / "denied-by-user.txt").exists())
        self.assertTrue(any(event.event_type == "permission_outcome" and event.payload["outcome"] == "denied" for event in observed))

    def test_approved_task_does_not_bypass_per_target_staging_write_approval(self):
        permissions = PermissionManager(mode="assist", approved_task=True)
        router = FakeLocalRouter([
            tool("write_file", {"path": "allowed.txt", "content": "allowed\n"}),
            tool("write_file", {"path": "other-target.txt", "content": "denied\n"}),
            final(),
        ])
        agent = LocalModelAgent(router, permissions, self.source, self.workspaces)
        observed = []
        answers = iter(("y", "n"))
        with patch("builtins.input", side_effect=lambda _prompt: next(answers)) as prompt:
            result = agent.submit_task(AgentTaskRequest("Write exact targets", task_id="approved-task-scope"), observed.append)
        workspace = self.workspaces / "approved-task-scope" / "workspace"
        self.assertEqual(result.status, "paused")
        self.assertTrue((workspace / "allowed.txt").is_file())
        self.assertFalse((workspace / "other-target.txt").exists())
        requests = [event.payload for event in observed if event.event_type == "permission_request" and event.payload.get("operation_type") == "write"]
        self.assertEqual([Path(item["target_path"]).name for item in requests], ["allowed.txt", "other-target.txt"])
        self.assertNotEqual(requests[0]["request_id"], requests[1]["request_id"])
        self.assertEqual(prompt.call_count, 2)

    def test_prompt_failures_are_correlated_and_override_false_completion(self):
        for prompt_error in (
            EOFError("stdin closed"),
            KeyboardInterrupt("user interrupted"),
            RuntimeError("input unavailable"),
        ):
            with self.subTest(error=type(prompt_error).__name__):
                permissions = PermissionManager(mode="assist")
                router = FakeLocalRouter([
                    tool("write_file", {"path": "approval-failed.txt", "content": "no write"}),
                    final("completed"),
                ])
                agent = LocalModelAgent(router, permissions, self.source, self.workspaces)
                observed = []
                with patch("builtins.input", side_effect=prompt_error):
                    result = agent.submit_task(
                        AgentTaskRequest("Write only after approval", task_id=f"prompt-error-{type(prompt_error).__name__}"),
                        observed.append,
                    )
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.metadata["operation_failures"][0]["error_type"], type(prompt_error).__name__)
                request = next(event.payload for event in observed if event.event_type == "permission_request")
                decision = next(event.payload for event in observed if event.event_type == "permission_decision")
                permission_outcome = next(event.payload for event in observed if event.event_type == "permission_outcome")
                operation_outcome = next(event.payload for event in observed if event.event_type == "operation_outcome")
                self.assertEqual(request["approval_status"], "pending")
                self.assertEqual(decision["approval_status"], "error")
                self.assertEqual(permission_outcome["outcome"], "error")
                self.assertEqual(operation_outcome["operation_outcome"], "failed")
                self.assertEqual({item["request_id"] for item in (request, decision, permission_outcome, operation_outcome)}, {request["request_id"]})
                self.assertFalse((self.workspaces / f"prompt-error-{type(prompt_error).__name__}" / "workspace" / "approval-failed.txt").exists())

    def test_approved_but_failed_file_write_is_not_completed(self):
        permissions = PermissionManager(mode="assist")
        router = FakeLocalRouter([
            tool("write_file", {"path": "disk-failure.txt", "content": "not committed"}),
            final("completed"),
        ])
        agent = LocalModelAgent(router, permissions, self.source, self.workspaces)
        observed = []
        replace = __import__("os").replace

        def fail_target(source, destination):
            if Path(destination).name == "disk-failure.txt":
                raise OSError("simulated file commit failure")
            return replace(source, destination)

        with patch("builtins.input", return_value="y"), patch("aaran.agents.workspace.os.replace", side_effect=fail_target):
            result = agent.submit_task(AgentTaskRequest("Write a file", task_id="write-failure"), observed.append)
        self.assertEqual(result.status, "failed")
        self.assertFalse((self.workspaces / "write-failure" / "workspace" / "disk-failure.txt").exists())
        decision = next(event.payload for event in observed if event.event_type == "permission_decision" and event.payload["operation_type"] == "write")
        operation = next(event.payload for event in observed if event.event_type == "operation_outcome" and event.payload["operation_type"] == "write")
        self.assertEqual(decision["approval_status"], "approved")
        self.assertEqual(operation["operation_outcome"], "failed")
        self.assertEqual(decision["request_id"], operation["request_id"])

    def test_orchestrator_persists_permission_decision_and_dispatch_approval_separately(self):
        permissions = PermissionManager(mode="assist")
        router = FakeLocalRouter([
            tool("write_file", {"path": "history.txt", "content": "history\n"}),
            final(),
        ])
        adapter = LocalModelAgent(router, permissions, self.source, self.workspaces)
        registry = AgentAdapterRegistry()
        registry.register("local", lambda: adapter)
        manager = TaskManager(
            TaskRepository(self.root / "task-state"), permission_manager=permissions,
            authorization_root=self.root / "task-state", legacy_projection=False,
        )
        orchestrator = AgentTaskOrchestrator(manager, registry, permissions)
        try:
            with patch("builtins.input", return_value="y"):
                task = orchestrator.create_task("Write with explicit approvals", "local", task_id="permission-history")
                completed = asyncio.run(orchestrator.dispatch(task.task_id))
                reopened = TaskRepository(self.root / "task-state").load(task.task_id)
            self.assertEqual(completed.status, TaskStatus.COMPLETED)
            self.assertTrue(any(item.action == "agent_task" and item.approved for item in reopened.approvals))
            request = next(item["payload"] for item in reopened.progress if item["event_type"] == "permission_request" and item["payload"].get("operation_type") == "write")
            decision = next(item["payload"] for item in reopened.progress if item["event_type"] == "permission_decision" and item["payload"].get("request_id") == request["request_id"])
            outcome = next(item["payload"] for item in reopened.progress if item["event_type"] == "permission_outcome" and item["payload"].get("request_id") == request["request_id"])
            self.assertEqual(request["task_id"], task.task_id)
            self.assertEqual(request["approval_status"], "pending")
            self.assertEqual(decision["approval_status"], "approved")
            self.assertEqual(outcome["outcome"], "authorized")
            self.assertIn(str((self.workspaces / task.task_id / "workspace" / "history.txt").resolve()), request["target_path"])
            operation = next(item["payload"] for item in reopened.progress if item["event_type"] == "operation_outcome" and item["payload"].get("request_id") == request["request_id"])
            file_event = next(item["payload"] for item in reopened.progress if item["event_type"] == "file_written" and item["payload"].get("request_id") == request["request_id"])
            self.assertEqual(operation["operation_outcome"], "succeeded")
            self.assertEqual(file_event["request_id"], request["request_id"])
        finally:
            orchestrator.close(wait=True)

    def test_prompt_error_and_operation_failure_persist_with_same_request_id(self):
        permissions = PermissionManager(mode="assist")
        router = FakeLocalRouter([
            tool("write_file", {"path": "trigger-prompt-error.txt", "content": "must not write"}),
            final("completed"),
        ])
        adapter = LocalModelAgent(router, permissions, self.source, self.workspaces)
        registry = AgentAdapterRegistry()
        registry.register("local", lambda: adapter)
        manager = TaskManager(
            TaskRepository(self.root / "task-state-error"), permission_manager=permissions,
            authorization_root=self.root / "task-state-error", legacy_projection=False,
        )
        orchestrator = AgentTaskOrchestrator(manager, registry, permissions)
        try:
            def answer(prompt):
                if "trigger-prompt-error.txt" in prompt:
                    raise EOFError("stdin closed")
                return "y"

            with patch("builtins.input", side_effect=answer):
                task = orchestrator.create_task("Exercise failed permission prompt", "local", task_id="persisted-prompt-error")
                result = asyncio.run(orchestrator.dispatch(task.task_id))
                reopened = TaskRepository(self.root / "task-state-error").load(task.task_id)
            self.assertEqual(result.status, TaskStatus.FAILED)
            self.assertEqual(reopened.status, TaskStatus.FAILED)
            request = next(item["payload"] for item in reopened.progress if item["event_type"] == "permission_request" and item["payload"].get("operation_type") == "write")
            decision = next(item["payload"] for item in reopened.progress if item["event_type"] == "permission_decision" and item["payload"].get("request_id") == request["request_id"])
            permission_outcome = next(item["payload"] for item in reopened.progress if item["event_type"] == "permission_outcome" and item["payload"].get("request_id") == request["request_id"])
            operation_outcome = next(item["payload"] for item in reopened.progress if item["event_type"] == "operation_outcome" and item["payload"].get("request_id") == request["request_id"])
            self.assertEqual(decision["approval_status"], "error")
            self.assertEqual(permission_outcome["outcome"], "error")
            self.assertEqual(operation_outcome["operation_outcome"], "failed")
        finally:
            orchestrator.close(wait=True)

    def test_execution_and_network_tools_are_not_exposed_or_invoked(self):
        agent, router = self.make_agent([
            ModelResponse(
                "", "fake-local", "fake-model",
                tool_calls=[ModelToolCall("run_python", {"code": "raise RuntimeError()"})],
            ),
            final(),
        ])
        result = agent.submit_task(AgentTaskRequest("Try a validation", task_id="no-shell"))
        self.assertEqual(result.status, "paused")
        self.assertTrue(result.metadata["unsupported_operations"])
        names = {
            item["function"]["name"]
            for item in router.requests[0].tools
        }
        self.assertEqual(names, {"list_files", "read_file", "write_file"})

    def test_missing_local_model_is_reported_without_workspace_creation(self):
        agent, _ = self.make_agent(available=False)
        self.assertFalse(agent.is_available())
        with self.assertRaisesRegex(Exception, "No available local model"):
            agent.submit_task(AgentTaskRequest("Do not run", task_id="missing-model"))
        self.assertFalse((self.workspaces / "missing-model").exists())

    def test_failed_model_request_returns_structured_failed_result(self):
        agent, _ = self.make_agent([ModelProviderError("ollama", "local request failed")])
        result = agent.submit_task(AgentTaskRequest("Inspect project", task_id="model-error"))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.metadata["model_error_type"], "ModelProviderError")
        self.assertNotIn("local request failed", result.summary)

    def test_malformed_final_after_write_preserves_failed_result_and_deliverable(self):
        agent, _ = self.make_agent([
            tool("write_file", {"path": "kept.txt", "content": "preserved output\n"}),
            ModelResponse("The file is ready.", "fake-local", "fake-model"),
        ])
        progress = []
        result = agent.submit_task(
            AgentTaskRequest("Write and report", task_id="malformed-final"),
            progress.append,
        )

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.metadata["failure_diagnostic"]["phase"], "final_response_validation")
        self.assertEqual(result.metadata["failure_diagnostic"]["error_type"], "AgentError")
        self.assertIn("Final response is not valid JSON", result.metadata["failure_diagnostic"]["message"])
        self.assertIn("JSONDecodeError", result.metadata["failure_diagnostic"]["traceback"])
        workspace = Path(result.metadata["workspace"])
        self.assertEqual((workspace / "kept.txt").read_text(encoding="utf-8"), "preserved output\n")
        self.assertEqual(agent.get_result("malformed-final").status, "failed")
        artifacts = agent.get_artifacts("malformed-final")
        self.assertIn("kept.txt", [item.metadata.get("relative_path") for item in artifacts])
        self.assertTrue(any(item.event_type == "file_written" for item in progress))

    def test_unexpected_model_response_is_recorded_as_failed_result(self):
        agent, _ = self.make_agent([
            tool("write_file", {"path": "kept.txt", "content": "preserved output\n"}),
            None,
        ])
        result = agent.submit_task(AgentTaskRequest("Write and report", task_id="unexpected-response"))

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.metadata["failure_diagnostic"]["phase"], "model_response_validation")
        self.assertIn("unexpected response object", result.metadata["failure_diagnostic"]["message"])
        self.assertTrue((Path(result.metadata["workspace"]) / "kept.txt").is_file())
        self.assertEqual(agent.get_result("unexpected-response").status, "failed")
        self.assertTrue(any(item.name == "changes.patch" for item in agent.get_artifacts("unexpected-response")))

    def test_final_response_schema_categories_fail_without_persisting_raw_text(self):
        cases = (
            ("not json", "Final response is not valid JSON."),
            ("[]", "top-level JSON object"),
            ('{"result":{"status":"completed","summary":"done"}}', "Wrapper objects are not accepted"),
            ('{"summary":"done"}', "missing required field 'status'"),
            ('{"status":"completed"}', "missing required field 'summary'"),
            ('{"status":"completed|paused|failed","summary":"done"}', "must be exactly 'completed', 'paused', or 'failed'"),
            ('{"status":1,"summary":"done"}', "field 'status' must be a string"),
            ('{"status":"completed","summary":1}', "field 'summary' must be non-empty text"),
            ('{"status":"completed","summary":"done","needs_approval":"none"}', "field 'needs_approval' must be an array of strings"),
            ('{"status":"completed","summary":"done","unsupported_operations":[1]}', "field 'unsupported_operations' must be an array of strings"),
            ('{"status":"completed","summary":"done","unexpected":"private-value"}', "fields outside the declared response contract"),
        )
        for index, (text, expected_message) in enumerate(cases):
            with self.subTest(category=expected_message):
                agent, router = self.make_agent([ModelResponse(text, "fake-local", "fake-model")])
                task_id = f"invalid-schema-{index}"
                result = agent.submit_task(AgentTaskRequest("Return a structured result", task_id=task_id))
                diagnostic = result.metadata["failure_diagnostic"]

                self.assertEqual(result.status, "failed")
                self.assertEqual(diagnostic["phase"], "final_response_validation")
                self.assertIn(expected_message, diagnostic["message"])
                self.assertNotIn("private-value", json.dumps(result.metadata))
                self.assertEqual(len(router.requests), 1)

    def test_final_response_contract_allows_omitted_optional_arrays(self):
        parsed = LocalModelAgent._parse_final('{"status":"completed","summary":"Verified."}')
        self.assertEqual(parsed["needs_approval"], [])
        self.assertEqual(parsed["unsupported_operations"], [])

    def test_result_sidecar_failure_keeps_deliverables_and_returns_failed_result(self):
        agent, _ = self.make_agent([
            tool("write_file", {"path": "kept.txt", "content": "preserved output\n"}),
            final(),
        ])
        with patch.object(agent, "_store_result", side_effect=OSError("access token=do-not-persist")):
            result = agent.submit_task(AgentTaskRequest("Write and report", task_id="sidecar-failure"))

        self.assertEqual(result.status, "failed")
        diagnostic = result.metadata["failure_diagnostic"]
        self.assertEqual(diagnostic["phase"], "result_sidecar_persistence")
        self.assertEqual(diagnostic["error_type"], "OSError")
        self.assertNotIn("do-not-persist", diagnostic["message"])
        self.assertTrue((Path(result.metadata["workspace"]) / "kept.txt").is_file())
        self.assertTrue(any(item.name == "changes.patch" for item in agent.get_artifacts("sidecar-failure")))
        self.assertEqual(agent.get_result("sidecar-failure").status, "failed")

    def test_successful_execution_persists_in_temporary_and_appdata_layouts(self):
        for label, root in (
            ("temporary", self.root / "temporary-store"),
            ("appdata", self.root / "AppData" / "AARAN"),
        ):
            with self.subTest(store=label):
                permissions = PermissionManager(mode="autonomous", approved_task=True)
                task_root = root / "TaskState"
                workspace_root = root / "AgentWorkspaces"
                router = FakeLocalRouter([
                    tool("write_file", {"path": f"{label}.txt", "content": f"{label} persisted\n"}),
                    final(),
                ])
                adapter = LocalModelAgent(router, permissions, self.source, workspace_root)
                registry = AgentAdapterRegistry()
                registry.register("local", lambda: adapter)
                manager = TaskManager(
                    TaskRepository(task_root), permission_manager=permissions,
                    authorization_root=task_root, legacy_projection=False,
                )
                orchestrator = AgentTaskOrchestrator(manager, registry, permissions)
                task_id = f"{label}-persistent"
                try:
                    orchestrator.create_task("Write a persistent test deliverable", "local", task_id=task_id)
                    completed = asyncio.run(orchestrator.dispatch(task_id))
                    reopened_repository = TaskRepository(task_root)
                    persisted = reopened_repository.load(task_id)

                    self.assertEqual(completed.status, TaskStatus.COMPLETED)
                    self.assertEqual(persisted.status, TaskStatus.COMPLETED)
                    self.assertTrue(any(item["name"] == "changes.patch" for item in persisted.artifacts))
                    self.assertEqual([item["event_type"] for item in persisted.progress][0], "task_created")
                    reopened_adapter = LocalModelAgent(router, permissions, self.source, workspace_root)
                    self.assertEqual(reopened_adapter.get_result(task_id).status, "completed")
                    self.assertTrue((workspace_root / task_id / "workspace" / f"{label}.txt").is_file())
                finally:
                    orchestrator.close(wait=True)

    def test_opt_in_summary_repair_never_repeats_staged_writes(self):
        for repair_reply, outcome in (
            (final(), "completed"),
            (tool("write_file", {"path": "extra.txt", "content": "should not run"}), "failed"),
            (ModelResponse("still invalid", "fake-local", "fake-model"), "failed"),
        ):
            with self.subTest(outcome=outcome, repair=repair_reply.text):
                router = FakeLocalRouter([
                    tool("write_file", {"path": "summary.txt", "content": "staged once\n"}),
                    ModelResponse("private invalid response", "fake-local", "fake-model"),
                    repair_reply,
                ])
                agent = LocalModelAgent(
                    router, self.permissions, self.source, self.workspaces,
                    repair_final_summary=True,
                )
                progress = []
                result = agent.submit_task(AgentTaskRequest("Write and report"), progress.append)
                self.assertEqual(result.status, outcome)
                self.assertEqual(result.metadata["changed_files"], ["summary.txt"])
                self.assertEqual(sum(e.event_type == "file_written" for e in progress), 1)
                self.assertEqual(sum(e.event_type == "final_summary_retry" for e in progress), 1)
                self.assertEqual(len(router.requests), 3)
                self.assertEqual(router.requests[-1].tools, [])
                self.assertEqual(router.requests[-1].required_data_boundary, "local")
                self.assertEqual(router.requests[-1].response_schema["required"], ["status", "summary"])
                self.assertNotIn("private invalid response", str(router.requests[-1].messages))
                self.assertFalse((self.source / "summary.txt").exists())
                self.assertFalse((Path(result.metadata["workspace"]) / "extra.txt").exists())

    def test_malformed_final_after_write_is_saved_in_aaran_task_history(self):
        permissions = PermissionManager(mode="autonomous", approved_task=True)
        task_root = self.root / "AppData" / "AARAN" / "TaskState"
        workspace_root = self.root / "AppData" / "AARAN" / "AgentWorkspaces"
        router = FakeLocalRouter([
            tool("write_file", {"path": "preserved.txt", "content": "written before malformed result\n"}),
            ModelResponse("Finished the work.", "fake-local", "fake-model"),
        ])
        adapter = LocalModelAgent(router, permissions, self.source, workspace_root)
        registry = AgentAdapterRegistry()
        registry.register("local", lambda: adapter)
        manager = TaskManager(
            TaskRepository(task_root), permission_manager=permissions,
            authorization_root=task_root, legacy_projection=False,
        )
        orchestrator = AgentTaskOrchestrator(manager, registry, permissions)
        task_id = "persist-malformed-final"
        try:
            orchestrator.create_task("Write, then return a structured result", "local", task_id=task_id)
            failed = asyncio.run(orchestrator.dispatch(task_id))
            reopened = TaskRepository(task_root).load(task_id)

            self.assertEqual(failed.status, TaskStatus.FAILED)
            self.assertEqual(reopened.status, TaskStatus.FAILED)
            self.assertEqual(reopened.result.status, TaskStatus.FAILED)
            self.assertEqual(reopened.metadata["agent_result_metadata"]["failure_diagnostic"]["phase"], "final_response_validation")
            self.assertEqual([item["name"] for item in reopened.artifacts][-1], "preserved.txt")
            self.assertTrue(any(item["event_type"] == "file_written" for item in reopened.progress))
            self.assertTrue((workspace_root / task_id / "workspace" / "preserved.txt").is_file())
        finally:
            orchestrator.close(wait=True)

    def test_interrupted_recovery_preserves_local_workspace_and_task_history(self):
        permissions = PermissionManager(mode="autonomous", approved_task=True)
        task_root = self.root / "AppData" / "AARAN" / "TaskState"
        workspace_root = self.root / "AppData" / "AARAN" / "AgentWorkspaces"
        task_id = "interrupted-local"
        workspace = TaskWorkspace.create_or_open(task_id, self.source, workspace_root, permissions)
        workspace.write_file("partial.txt", "keep for inspection\n")
        manager = TaskManager(
            TaskRepository(task_root), permission_manager=permissions,
            authorization_root=task_root, legacy_projection=False,
        )
        registry = AgentAdapterRegistry()
        registry.register("local", lambda: object())
        orchestrator = AgentTaskOrchestrator(manager, registry, permissions)
        try:
            task = orchestrator.create_task("Interrupted local task", "local", task_id=task_id)
            task.status = TaskStatus.RUNNING
            task.agent_runs.append({"agent_id": "local", "status": "running"})
            manager.save_managed_task(task)

            recovered = orchestrator.recover_after_restart()
            saved = manager.load_managed_task(task_id)

            self.assertEqual(recovered[0].status, TaskStatus.PAUSED)
            self.assertEqual(saved.metadata["orchestration_state"], "interrupted_restart")
            self.assertTrue(any(item["event_type"] == "task_created" for item in saved.progress))
            self.assertTrue((workspace_root / task_id / "workspace" / "partial.txt").is_file())
        finally:
            orchestrator.close(wait=True)

    def test_cancellation_during_model_call_prevents_late_tool_write(self):
        started = threading.Event()
        release = threading.Event()
        agent, _ = self.make_agent(
            [tool("write_file", {"path": "late.txt", "content": "late"}), final()],
            block_event=started,
            release_event=release,
        )
        pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(lambda: pool.shutdown(wait=True))
        future = pool.submit(agent.submit_task, AgentTaskRequest("Write a file", task_id="cancel-task"))
        self.assertTrue(started.wait(1))
        self.assertTrue(agent.cancel("cancel-task"))
        release.set()
        result = future.result(timeout=3)
        self.assertEqual(result.status, "cancelled")
        workspace = Path(result.metadata["workspace"])
        self.assertFalse((workspace / "late.txt").exists())

    def test_explicit_source_selection_checks_only_selected_reads(self):
        nested = self.source / "docs"
        nested.mkdir()
        (nested / "guide.txt").write_bytes(b"guide")
        (self.source / "unrelated.txt").write_bytes(b"not selected")
        with patch.object(self.permissions, "authorize_path", wraps=self.permissions.authorize_path) as authorize:
            selected = TaskWorkspace.create_or_open(
                "selected", self.source, self.workspaces, self.permissions,
                source_paths=("readme.txt", "docs/guide.txt"),
            )
        self.assertEqual(selected.baseline, {"readme.txt": (self.source / "readme.txt").read_bytes(),
                                             "docs/guide.txt": b"guide"})
        self.assertTrue(all(call.args[1] == self.source.resolve() for call in authorize.call_args_list))
        self.assertEqual({call.args[0].relative_to(call.args[1]).as_posix() for call in authorize.call_args_list},
                         {"readme.txt", "docs/guide.txt"})
        self.assertTrue(all(call.args[2] == "read" for call in authorize.call_args_list))
        self.assertFalse((selected.root / "unrelated.txt").exists())
        self.assertFalse((selected.root / "security.py").exists())
        with self.assertRaisesRegex(AgentWorkspaceError, "new task workspace"):
            TaskWorkspace.create_or_open("selected", self.source, self.workspaces, self.permissions,
                                         source_paths=("unrelated.txt",))
        reopened = TaskWorkspace.create_or_open("selected", self.source, self.workspaces, self.permissions)
        self.assertEqual(reopened.baseline, selected.baseline)

    def test_selection_rejects_unsupported_paths_before_permission_checks(self):
        for paths in ((), ("security.py",), ("readme.txt", "README.txt"), ("./readme.txt",)):
            with self.subTest(paths=paths), patch.object(self.permissions, "authorize_path") as authorize:
                with self.assertRaises(AgentWorkspaceError):
                    TaskWorkspace.create_or_open("unsupported-selected", self.source, self.workspaces,
                                                 self.permissions, source_paths=paths)
                authorize.assert_not_called()
        self.assertFalse(self.workspaces.exists())

    def test_selected_import_is_all_or_nothing_and_does_not_grant_read_permission(self):
        with self.assertRaisesRegex(AgentWorkspaceError, "Every selected path"):
            TaskWorkspace.create_or_open("missing-selected", self.source, self.workspaces, self.permissions,
                                         source_paths=("readme.txt", "missing.txt"))
        with patch.object(self.permissions, "authorize_path", return_value=False):
            with self.assertRaises(PermissionError):
                TaskWorkspace.create_or_open("denied-selected", self.source, self.workspaces, self.permissions,
                                             source_paths=("readme.txt",))
        self.assertFalse((self.workspaces / "missing-selected").exists())
        self.assertFalse((self.workspaces / "denied-selected").exists())
        self.assertEqual((self.source / "readme.txt").read_text(), "original\n")

    def test_reopen_preserves_a_baseline_at_current_limits(self):
        data = (self.source / "readme.txt").read_bytes()
        TaskWorkspace.create_or_open("reopen-limit", self.source, self.workspaces, self.permissions)
        with patch("aaran.agents.workspace._MAX_FILES", 1), patch(
            "aaran.agents.workspace._MAX_FILE_BYTES", len(data)
        ), patch("aaran.agents.workspace._MAX_TREE_BYTES", len(data)):
            reopened = TaskWorkspace.create_or_open(
                "reopen-limit", self.source, self.workspaces, self.permissions,
            )
        self.assertEqual(reopened.baseline, {"readme.txt": data})

    def test_reopen_respects_updated_snapshot_budgets_and_preserves_history(self):
        (self.source / "notes.txt").write_bytes(b"notes")
        task = "saved-budget"
        original = TaskWorkspace.create_or_open(task, self.source, self.workspaces, self.permissions)
        expected = dict(original.baseline)
        for setting, limit, message in (
            ("_MAX_FILES", 1, "file limit"),
            ("_MAX_FILE_BYTES", 4, "byte limit"),
            ("_MAX_TREE_BYTES", len(expected["readme.txt"]), "byte limit"),
        ):
            with self.subTest(setting=setting), patch(f"aaran.agents.workspace.{setting}", limit):
                with self.assertRaisesRegex(AgentWorkspaceError, message):
                    TaskWorkspace.create_or_open(task, self.source, self.workspaces, self.permissions)
        reopened = TaskWorkspace.create_or_open(task, self.source, self.workspaces, self.permissions)
        self.assertEqual(reopened.baseline, expected)

    def test_workspace_creation_rejects_parent_inside_live_project_without_side_effect(self):
        nested = self.source / "should-not-be-created"
        with self.assertRaises(AgentWorkspaceError):
            TaskWorkspace.create_or_open("bad-parent", self.source, nested, self.permissions)
        self.assertFalse(nested.exists())

    def test_approved_plan_dispatches_to_local_agent_and_review_sees_persisted_result(self):
        fake_router = FakeLocalRouter([
            tool("write_file", {"path": "planned.txt", "content": "plan output\n"}),
            final(),
            ModelResponse(
                json.dumps({
                    "overall_status": "complete", "findings": ["deliverable exists"],
                    "missing_deliverables": [], "potential_problems": [],
                    "recommended_corrections": [], "recommended_handoff": None,
                    "uncertainties": [],
                }),
                "fake-local", "fake-model",
            ),
        ])
        local_agent = LocalModelAgent(fake_router, self.permissions, self.source, self.workspaces)
        registry = AgentAdapterRegistry()
        registry.register("local", lambda: local_agent)
        task_permissions = PermissionManager(mode="autonomous")
        task_root = self.root / "task-state"
        manager = TaskManager(
            TaskRepository(task_root), permission_manager=task_permissions,
            authorization_root=task_root, legacy_projection=False,
        )
        orchestrator = AgentTaskOrchestrator(manager, registry, task_permissions)
        self.addCleanup(orchestrator.close)
        coordinator = PlanCoordinator(
            orchestrator, PlanningService(fake_router), max_review_iterations=2
        )
        plan = ImplementationPlan(
            objective="Create a staged deliverable",
            tasks=(PlannedTask(
                task_id="create",
                description="Create planned.txt",
                required_agent_capabilities=("coding",),
                expected_deliverables=("planned.txt",),
                completion_criteria=("planned.txt exists in staging",),
            ),),
            relevant_context={"workspace": str(self.source)},
        )
        saved = coordinator.save_plan(plan)
        coordinator.approve_plan(saved.task_id, True)
        with patch("builtins.input", return_value="y"):
            outcome = asyncio.run(coordinator.dispatch_plan(saved.task_id))
        child_id = outcome["tasks"]["create"]["task_id"]
        child = orchestrator.get_task(child_id)
        self.assertEqual(child.status, TaskStatus.COMPLETED)
        self.assertTrue(any(item["kind"] == "unified_diff" for item in child.artifacts))
        review = coordinator.review_plan(saved.task_id)
        self.assertEqual(review["overall_status"], "complete")
        persisted_plan = manager.load_managed_task(saved.task_id)
        self.assertEqual(persisted_plan.metadata["review_history"][0]["review"]["overall_status"], "complete")
        self.assertFalse((self.source / "planned.txt").exists())


class OfflineDevelopmentAcceptanceTests(unittest.TestCase):
    """Fixed fixtures, real plan dispatch and staging, no live model or shell."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.fixture = "message.txt"
        (self.source / self.fixture).write_text("original\n", encoding="utf-8")
        self.workspaces = self.root / "staging"
        self.state = self.root / "task-state"
        self.permissions = PermissionManager(mode="autonomous")
        self.registry = AgentAdapterRegistry()

    def coordinator(self, responses=()):
        router = FakeLocalRouter(responses)
        manager = TaskManager(
            TaskRepository(self.state), permission_manager=self.permissions,
            authorization_root=self.state, legacy_projection=False,
        )
        orchestrator = AgentTaskOrchestrator(manager, self.registry, self.permissions)
        self.addCleanup(orchestrator.close)
        return PlanCoordinator(orchestrator, PlanningService(router)), router

    @staticmethod
    def response(data):
        return ModelResponse(json.dumps(data), "fixture-model", "fixture")

    def plan_response(self, objective):
        return self.response({
            "objective": objective,
            "tasks": [{
                "task_id": "edit", "description": "Update the fixture message",
                "required_agent_capabilities": ["coding"],
                "expected_deliverables": [self.fixture],
                "completion_criteria": ["The staged message is exactly 'ready' plus a newline."],
            }],
        })

    def register_agent(self, adapter_type, content):
        router = FakeLocalRouter([
            tool("write_file", {"path": self.fixture, "content": content}),
            final(),
        ])
        agent = adapter_type(router, self.permissions, self.source, self.workspaces)
        self.registry.register(agent.agent_id, lambda: agent)
        return agent, router

    def test_rejected_candidate_can_be_corrected_by_an_alternate_agent(self):
        class FirstAgent(LocalModelAgent):
            agent_id = "fixture-first"

        class SecondAgent(LocalModelAgent):
            agent_id = "fixture-second"

        first, _ = self.register_agent(FirstAgent, "not ready\n")
        second, _ = self.register_agent(SecondAgent, "ready\n")
        prior = None
        for agent, expected in ((first, False), (second, True)):
            with self.subTest(agent=agent.agent_id):
                objective = "Make the staged message ready" if prior is None else "Correct the rejected message"
                coordinator, review_router = self.coordinator([self.plan_response(objective)])
                saved = coordinator.create_plan(objective, {"corrects_plan": prior} if prior else None)
                with self.assertRaises(TaskOrchestrationError):
                    asyncio.run(coordinator.dispatch_plan(saved.task_id, timeout_seconds=5))
                coordinator.approve_plan(saved.task_id, True)
                with patch("builtins.input", return_value="y"):
                    dispatch = asyncio.run(coordinator.dispatch_plan(saved.task_id, timeout_seconds=5))
                self.assertEqual(dispatch["state"], "completed")
                task_id = dispatch["tasks"]["edit"]["task_id"]
                task = coordinator.orchestrator.get_task(task_id)
                self.assertEqual(task.agent_runs[-1]["agent_id"], agent.agent_id)
                staged = TaskWorkspace.create_or_open(task_id, self.source, self.workspaces, self.permissions)
                passed = staged.list_files() == [self.fixture] and staged.read_file(self.fixture) == "ready\n"
                self.assertEqual(passed, expected)
                review = {
                    "overall_status": "complete" if passed else "incomplete",
                    "findings": ["Fixture check passed." if passed else "Fixture check failed."],
                    "recommended_corrections": [] if passed else ["Write exactly ready plus a newline."],
                }
                review_router.responses.append(self.response(review))
                diff = agent.read_artifact(task_id)
                self.assertIn("+++ b/message.txt", diff)
                self.assertIn("+ready\n" if expected else "+not ready\n", diff)
                self.assertEqual(coordinator.review_plan(saved.task_id)["overall_status"], review["overall_status"])

                # Reload via a fresh coordinator and disk-backed task store.
                reader, _ = self.coordinator()
                reopened = reader.inspect_plan(saved.task_id)
                self.assertEqual(reopened["review_history"][-1]["review"]["overall_status"], review["overall_status"])
                if prior is not None:
                    self.assertEqual(reopened["plan"]["relevant_context"]["corrects_plan"], prior)
                    self.assertEqual(first.read_artifact(first_task_id), first_diff)
                else:
                    first_task_id, first_diff = task_id, diff
                self.registry.set_enabled(agent.agent_id, False)
                prior = saved.task_id
        self.assertEqual((self.source / self.fixture).read_text(encoding="utf-8"), "original\n")

    def test_declined_plan_never_invokes_the_coding_agent(self):
        _, router = self.register_agent(LocalModelAgent, "ready\n")
        objective = "Stage a fixture edit only if approved"
        coordinator, _ = self.coordinator([self.plan_response(objective)])
        saved = coordinator.create_plan(objective)
        coordinator.approve_plan(saved.task_id, False)
        with self.assertRaises(TaskOrchestrationError):
            asyncio.run(coordinator.dispatch_plan(saved.task_id, timeout_seconds=5))
        reader, _ = self.coordinator()
        reopened = reader.inspect_plan(saved.task_id)
        self.assertEqual(reopened["state"], "declined")
        self.assertEqual(reopened["task_ids"], {})
        self.assertEqual(router.requests, [])
        self.assertFalse(self.workspaces.exists())


if __name__ == "__main__":
    unittest.main()

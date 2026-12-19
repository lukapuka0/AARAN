"""Mock-only tests for the Codex App Server bridge and task integration."""

import json
import os
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from aaran.codex import AppServerClient, CodexTaskExecutor, PermissionManagerBridge
from aaran.domain.models import TaskStatus
from aaran.tasks import TaskManager, TaskRepository
from security import PermissionManager


class FakeInput:
    def __init__(self, output):
        self.output = output
        self.closed = False
        self.writes = []

    def write(self, text):
        request = json.loads(text)
        self.writes.append(request)
        method = request.get("method")
        if method == "initialize":
            self.output.put(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"serverInfo": {"name": "mock-codex"}}}) + "\n")
        elif method == "thread/start":
            params = request.get("params", {})
            self.output.put(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {
                "thread": {"id": "thread-1"},
                "cwd": params["cwd"],
                "sandbox": (
                    {"type": "readOnly", "networkAccess": False}
                    if params.get("sandbox") == "read-only"
                    else {
                        "type": "workspaceWrite",
                        "writableRoots": [str(Path(params["cwd"]).resolve())],
                        "networkAccess": False,
                        "excludeTmpdirEnvVar": True,
                        "excludeSlashTmp": True,
                    }
                ),
                "approvalPolicy": params.get("approvalPolicy"),
                "approvalsReviewer": params.get("approvalsReviewer"),
            }}) + "\n")
        elif method == "turn/start":
            self.output.put(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"turn": {"id": "turn-1"}}}) + "\n")
            self.output.put(json.dumps({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {"threadId": "thread-1", "turnId": "turn-1", "delta": "mock progress"}}) + "\n")
            self.output.put(json.dumps({"jsonrpc": "2.0", "method": "turn/completed", "params": {"threadId": "thread-1", "turn": {"id": "turn-1", "status": "completed"}}}) + "\n")
        return len(text)

    def flush(self):
        pass

    def close(self):
        self.closed = True
        self.output.put(None)


class FakeOutput:
    def __init__(self):
        self.lines = queue.Queue()

    def __iter__(self):
        while True:
            line = self.lines.get()
            if line is None:
                return
            yield line


class FakeProcess:
    def __init__(self):
        self.stdout = FakeOutput()
        self.stdin = FakeInput(self.stdout.lines)
        self.stderr = iter(())
        self.return_code = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.return_code

    def wait(self, timeout=None):
        self.return_code = 0
        return 0

    def terminate(self):
        self.terminated = True
        self.return_code = 1

    def kill(self):
        self.killed = True
        self.return_code = 1


class FakeTaskClient:
    def __init__(self):
        self.approval_handler = None
        self.started = False
        self.interrupts = []
        self.events = []

    def start(self):
        self.started = True
        return {"name": "mock"}

    def start_thread(self, cwd, sandbox, approval_policy, forbidden_workspace=None):
        self.thread_args = (cwd, sandbox, approval_policy)
        self.forbidden_workspace = forbidden_workspace
        return "thread-2"

    def start_turn(self, thread_id, prompt):
        self.turn_args = (thread_id, prompt)
        return "turn-2"

    def wait_for_turn(self, thread_id, turn_id, on_event=None, timeout=None):
        event = {"method": "item/agentMessage/delta", "params": {"delta": "working"}}
        self.events.append(event)
        if on_event:
            on_event(event)
        return {"status": "completed", "event": {"method": "turn/completed"}, "text": "working"}

    def interrupt(self, thread_id, turn_id):
        self.interrupts.append((thread_id, turn_id))
        return {}


class CodexProtocolTests(unittest.TestCase):
    def test_default_codex_home_is_persistent_local_app_data_and_required(self):
        with tempfile.TemporaryDirectory() as local_app_data:
            process = FakeProcess()
            captured = {}

            def factory(args, **kwargs):
                captured["args"] = args
                captured.update(kwargs)
                return process

            with patch.dict(os.environ, {"LOCALAPPDATA": local_app_data}, clear=False):
                client = AppServerClient(executable="codex", process_factory=factory)
                client.start()
                expected = Path(local_app_data) / "AARAN" / "CodexHome"
                self.assertEqual(Path(captured["env"]["CODEX_HOME"]), expected.resolve())
                client.close()
                self.assertTrue(expected.is_dir())

    def test_missing_local_app_data_fails_closed(self):
        client = AppServerClient(executable="codex")
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "LOCALAPPDATA"):
                client.start()

    def test_handshake_task_submission_stream_and_clean_shutdown_are_mocked(self):
        process = FakeProcess()
        captured = {}
        temp_home = tempfile.TemporaryDirectory()
        self.addCleanup(temp_home.cleanup)
        home = Path(temp_home.name) / "AARAN" / "CodexHome"
        def factory(*args, **kwargs):
            captured["args"] = args[0]
            captured.update(kwargs)
            return process
        client = AppServerClient(
            executable="codex",
            process_factory=factory,
            request_timeout=1,
            codex_home=home,
        )
        info = client.start()
        self.assertEqual(info["name"], "mock-codex")
        self.assertEqual(captured["cwd"], captured["env"]["CODEX_HOME"])
        self.assertEqual(Path(captured["cwd"]), home.resolve())
        self.assertIn('windows.sandbox="elevated"', captured["args"])
        self.assertIn("features.prefer_mxc=false", captured["args"])
        self.assertNotIn("OPENAI_API_KEY", captured["env"])
        self.assertNotIn("CODEX_API_KEY", captured["env"])
        self.assertEqual(client.start_thread("C:/workspace"), "thread-1")
        self.assertEqual(client.start_turn("thread-1", "fake prompt"), "turn-1")
        seen = []
        done = client.wait_for_turn("thread-1", "turn-1", on_event=seen.append, timeout=1)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["text"], "mock progress")
        self.assertTrue(any(event.get("method") == "item/agentMessage/delta" for event in seen))
        client.close()
        self.assertTrue(process.stdin.closed)
        self.assertEqual(process.return_code, 0)
        self.assertTrue(Path(captured["env"]["CODEX_HOME"]).is_dir())
        self.assertEqual(client.codex_home, home.resolve())

    def test_authentication_server_request_is_not_answered(self):
        process = FakeProcess()
        temp_home = tempfile.TemporaryDirectory()
        self.addCleanup(temp_home.cleanup)
        client = AppServerClient(
            executable="codex", process_factory=lambda *args, **kwargs: process,
            codex_home=Path(temp_home.name) / "CodexHome",
        )
        client.start()
        before = len(process.stdin.writes)
        client._handle_server_request({"id": 99, "method": "account/login/start", "params": {}})
        self.assertTrue(client.authentication_required.is_set())
        self.assertEqual(len(process.stdin.writes), before)
        client.close()

    def test_effective_read_only_profile_and_reviewer_must_match(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve() / "workspace"
            home = Path(temp_dir).resolve() / "codex-home"
            root.mkdir()
            client = AppServerClient(executable="codex", codex_home=home)
            client.request = lambda method, params: {
                "thread": {"id": "thread-verified"},
                "cwd": str(root),
                "sandbox": {"type": "readOnly", "networkAccess": False},
                "approvalPolicy": "on-request",
                "approvalsReviewer": "user",
            }
            self.assertEqual(client.start_thread(root), "thread-verified")
            client.request = lambda method, params: {
                "thread": {"id": "unsafe-thread"},
                "cwd": str(root),
                "sandbox": {"type": "readOnly", "networkAccess": True},
                "approvalPolicy": "on-request",
                "approvalsReviewer": "user",
            }
            with self.assertRaisesRegex(RuntimeError, "read-only"):
                client.start_thread(root)

    def test_write_sandbox_and_overlapping_home_are_rejected(self):
        root = Path(tempfile.mkdtemp()).resolve()
        client = AppServerClient(executable="codex", codex_home=root / "home")
        with self.assertRaisesRegex(RuntimeError, "read-only"):
            client.start_thread(root, sandbox="workspace-write")
        client.codex_home = root
        with self.assertRaisesRegex(RuntimeError, "separate directories"):
            client.start_thread(root / "workspace")


class PermissionBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name).resolve()
        self.permissions = PermissionManager(mode="assist")
        self.bridge = PermissionManagerBridge(self.permissions, self.workspace)

    def tearDown(self):
        self.temp.cleanup()

    def test_command_execution_is_disabled_without_prompt(self):
        request = {"cwd": str(self.workspace), "command": ["python", "test.py"]}
        with patch("builtins.input") as prompt:
            self.assertEqual(self.bridge.approve("item/commandExecution/requestApproval", request), {"decision": "decline"})
        prompt.assert_not_called()

    def test_command_outside_workspace_is_denied_without_a_prompt(self):
        request = {"cwd": str(self.workspace.parent), "command": "python test.py"}
        with patch("builtins.input", side_effect=["n"]) as prompt:
            self.assertEqual(self.bridge.approve("item/commandExecution/requestApproval", request), {"decision": "decline"})
        prompt.assert_not_called()

    def test_file_write_uses_central_permission_manager(self):
        request = {"changes": [{"path": "new.py", "kind": "update", "diff": "@@ -0,0 +1 @@\n+hello"}]}
        with patch("builtins.input", return_value="n") as prompt:
            self.assertEqual(self.bridge.approve("item/fileChange/requestApproval", request), {"decision": "decline"})
        prompt.assert_called_once()
        with patch("builtins.input", return_value="y") as prompt:
            self.assertEqual(self.bridge.approve("item/fileChange/requestApproval", request), {"decision": "accept"})
        prompt.assert_called_once()

    def test_file_change_approval_uses_the_preceding_diff_item(self):
        self.bridge.observe({
            "method": "item/started",
            "params": {"item": {"type": "fileChange", "id": "change-1", "changes": [{"path": "new.py", "kind": "add", "diff": "+hello"}]}},
        })
        request = {"itemId": "change-1", "reason": "Apply proposed changes"}
        with patch("builtins.input", return_value="y") as prompt:
            response = self.bridge.approve("item/fileChange/requestApproval", request)
        self.assertEqual(response, {"decision": "accept"})
        prompt.assert_called_once()

    def test_each_file_diff_gets_its_own_central_approval(self):
        self.permissions.mode = "autonomous"
        self.permissions.approved_task = True
        request = {"changes": [
            {"path": "one.py", "kind": "add", "diff": "+one"},
            {"path": "two.py", "kind": "update", "diff": "+two"},
        ]}
        with patch("builtins.input", side_effect=["y", "n"]) as prompt:
            result = self.bridge.approve("item/fileChange/requestApproval", request)
        self.assertEqual(result, {"decision": "decline"})
        self.assertEqual(prompt.call_count, 2)
        self.assertIn("+one", prompt.call_args_list[0].args[0])
        self.assertIn("+two", prompt.call_args_list[1].args[0])

    def test_deletion_is_always_confirmed_and_external_file_changes_denied(self):
        self.permissions.mode = "autonomous"
        self.permissions.approved_task = True
        deletion = {"changes": [{"path": "old.py", "kind": "deleted", "diff": "-old"}]}
        with patch("builtins.input", return_value="n") as prompt:
            self.assertEqual(self.bridge.approve("item/fileChange/requestApproval", deletion), {"decision": "decline"})
        prompt.assert_called_once()
        outside = {"changes": [{"path": str(self.workspace.parent / "private.txt"), "kind": "update", "diff": "+secret"}]}
        with patch("builtins.input", return_value="n") as prompt:
            self.assertEqual(self.bridge.approve("item/fileChange/requestApproval", outside), {"decision": "decline"})
        prompt.assert_not_called()

    def test_unknown_or_malformed_approval_is_denied(self):
        self.assertEqual(self.bridge.approve("item/permissions/requestApproval", {}), {"permissions": {}, "scope": "turn"})
        self.assertEqual(self.bridge.approve("other/requestApproval", {}), {"decision": "decline"})

    def test_missing_or_oversized_diff_is_denied(self):
        self.assertEqual(self.bridge.approve(
            "item/fileChange/requestApproval", {"changes": [{"path": "x.py", "kind": "add"}]}
        ), {"decision": "decline"})
        self.assertEqual(self.bridge.approve(
            "item/fileChange/requestApproval", {"changes": [{"path": "x.py", "kind": "add", "diff": "x" * 16001}]}
        ), {"decision": "decline"})

    def test_permission_write_escalation_is_denied(self):
        request = {"cwd": str(self.workspace), "permissions": {"fileSystem": {"write": ["new.py"]}}}
        with patch("builtins.input") as prompt:
            self.assertEqual(self.bridge.approve("item/permissions/requestApproval", request),
                             {"permissions": {}, "scope": "turn"})
        prompt.assert_not_called()

    def test_permission_escalations_return_only_centrally_authorized_paths(self):
        request = {
            "cwd": str(self.workspace),
            "permissions": {"fileSystem": {"read": ["new.py", str(self.workspace.parent / "private.txt")] }},
        }
        with patch("builtins.input", return_value="n") as prompt:
            response = self.bridge.approve("item/permissions/requestApproval", request)
        self.assertEqual(prompt.call_count, 1)
        self.assertEqual(response["scope"], "turn")
        self.assertNotIn("write", response["permissions"].get("fileSystem", {}))


class CodexTaskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name).resolve() / "live"
        self.workspace.mkdir()
        self.state = Path(self.temp.name).resolve() / "task-state"
        self.permissions = PermissionManager(mode="assist")
        self.repository = TaskRepository(self.state)
        self.manager = TaskManager(
            self.repository, permission_manager=self.permissions,
            authorization_root=self.state, legacy_projection=False,
        )
        self.client = FakeTaskClient()
        self.executor = CodexTaskExecutor(
            self.client, self.manager, self.permissions, self.workspace,
            sandbox_verified=True, authentication_approved=True,
            workspace_parent=Path(self.temp.name) / "workers",
            patch_backup_root=Path(self.temp.name) / "rollback",
            patch_workflow_enabled=True,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_observe_mode_blocks_task_before_client_start(self):
        self.permissions.mode = "observe"
        with self.assertRaises(PermissionError):
            self.executor.submit_task("make a change")
        self.assertFalse(self.client.started)

    def test_patch_workflow_disabled_by_default_before_any_task_record(self):
        blocked = CodexTaskExecutor(
            self.client, self.manager, self.permissions, self.workspace,
            workspace_parent=Path(self.temp.name) / "workers-default",
            patch_backup_root=Path(self.temp.name) / "rollback-default",
        )
        with self.assertRaisesRegex(PermissionError, "disabled"):
            blocked.submit_task("must remain blocked")
        self.assertFalse(self.client.started)
        self.assertFalse((self.state / "data" / "tasks").exists())

    def test_storage_overlap_is_rejected_before_task_record_or_workspace(self):
        normal_parent = self.executor.workspace_parent
        normal_rollback = self.executor.patch_backup_root
        normal_state = self.repository.workspace
        normal_state_root = self.manager.authorization_root
        cases = (
            ("workspace", lambda: setattr(self.executor, "workspace_parent", self.workspace / "CodexWorkspaces")),
            ("rollback", lambda: setattr(self.executor, "patch_backup_root", self.workspace / "PatchRollback")),
            ("task state", lambda: setattr(self.manager, "authorization_root", self.workspace / "TaskState")),
        )
        for label, configure in cases:
            with self.subTest(label=label):
                self.executor.workspace_parent = normal_parent
                self.executor.patch_backup_root = normal_rollback
                self.repository.workspace = normal_state
                self.manager.authorization_root = normal_state_root
                configure()
                with patch("builtins.input", return_value="y"):
                    with self.assertRaisesRegex(PermissionError, "overlaps the live project"):
                        self.executor.submit_task("must not create project-local state")
                self.assertFalse(self.client.started)
                self.assertFalse((self.state / "data" / "tasks").exists())
        self.assertFalse((self.workspace / "CodexWorkspaces").exists())
        self.assertFalse((self.workspace / "PatchRollback").exists())
        self.assertFalse((self.workspace / "TaskState").exists())

    def test_missing_auth_or_sandbox_verification_blocks_execution(self):
        self.executor.authentication_approved = False
        with self.assertRaisesRegex(PermissionError, "authentication"):
            self.executor.submit_task("make a change")
        self.executor.authentication_approved = True
        self.executor.sandbox_verified = False
        with self.assertRaisesRegex(PermissionError, "restrictions"):
            self.executor.submit_task("make a change")
        self.assertFalse(self.client.started)

    def test_denied_task_or_cloud_approval_never_starts_codex(self):
        with patch("builtins.input", return_value="n"):
            with self.assertRaises(PermissionError):
                self.executor.submit_task("make a change")
        self.assertFalse(self.client.started)
        self.permissions.mode = "autonomous"
        with patch("builtins.input", side_effect=["y", "n"]) as prompt:
            with self.assertRaises(PermissionError):
                self.executor.submit_task("private coding task")
        self.assertEqual(prompt.call_count, 2)
        self.assertFalse(self.client.started)

    def test_task_is_saved_and_streamed_but_waits_for_independent_verification(self):
        events = []
        with patch("builtins.input", return_value="y"):
            task = self.executor.submit_task("add a feature", on_event=events.append)
        self.assertEqual(task.status, TaskStatus.PAUSED)
        self.assertIn("working", task.result.summary)
        self.assertIn("independent verification is still required", task.result.summary)
        self.assertEqual(task.status, TaskStatus.PAUSED)
        self.assertEqual(self.repository.load(task.task_id).metadata["codex_thread_id"], "thread-2")
        self.assertEqual(self.client.thread_args[1:], ("read-only", "on-request"))
        self.assertNotEqual(Path(self.client.thread_args[0]).resolve(), self.workspace.resolve())
        self.assertEqual(Path(self.client.thread_args[0]).resolve().parent.parent, (Path(self.temp.name) / "workers").resolve())
        self.assertEqual(Path(self.client.forbidden_workspace).resolve(), self.workspace.resolve())
        self.assertTrue(self.state.exists())
        self.assertEqual(self.client.turn_args, ("thread-2", "add a feature"))
        self.assertIs(self.client.approval_handler, self.executor.approvals)
        self.assertTrue(events)

    def test_positive_independent_verifier_is_required_for_completed_status(self):
        with patch("builtins.input", return_value="y"):
            task = self.executor.submit_task("verified change", independently_verify=lambda saved: True)
        self.assertEqual(task.status, TaskStatus.COMPLETED)
        self.assertTrue(task.verification[-1]["passed"])

    def test_cancel_uses_permission_manager_and_interrupt_rpc(self):
        self.executor.active["task-1"] = ("thread-1", "turn-1")
        self.permissions.mode = "observe"
        with patch("builtins.input") as prompt:
            self.assertTrue(self.executor.cancel("task-1"))
        prompt.assert_not_called()
        self.assertEqual(self.client.interrupts, [("thread-1", "turn-1")])
        self.assertFalse(self.executor.cancel("missing"))
        self.assertEqual(self.client.interrupts, [("thread-1", "turn-1")])


if __name__ == "__main__":
    unittest.main()

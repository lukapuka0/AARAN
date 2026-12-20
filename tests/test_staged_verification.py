import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from aaran.agents.local import LocalModelAgent
from aaran.agents.workspace import TaskWorkspace
from aaran.domain.models import Task, TaskStatus
from aaran.tasks import TaskManager, TaskRepository, TaskRevisionConflictError
from aaran.tasks.staged_verification import StagedPatchVerifier, StagedVerificationError
from security import PermissionManager


class StagedPatchVerificationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.manager = self.new_manager()
        task = Task(goal="Change a fixture", steps=[], status=TaskStatus.COMPLETED)
        task.agent_runs.append(self.run_record("first"))
        task.artifacts.append(self.patch_record("first"))
        self.task_id = self.manager.save_managed_task(task).task_id
        self.reader = Mock(return_value=b"--- a/message.txt\n+++ b/message.txt\n+ready\n")
        self.check = Mock(side_effect=lambda data: data.endswith(b"+ready\n"))
        self.verifier = self.new_verifier(self.manager)

    @staticmethod
    def run_record(dispatch_id):
        return {"agent_id": "fixture", "dispatch_id": dispatch_id, "status": "completed"}

    @staticmethod
    def patch_record(dispatch_id):
        return {"agent_id": "fixture", "dispatch_id": dispatch_id, "kind": "unified_diff"}

    def new_manager(self):
        return TaskManager(
            TaskRepository(self.root), permission_manager=PermissionManager(mode="autonomous"),
            authorization_root=self.root, legacy_projection=False,
        )

    def new_verifier(self, manager):
        return StagedPatchVerifier(manager, self.reader, {"fixture-v1": self.check})

    def verify(self):
        return self.verifier.verify(self.task_id, "fixture-v1")

    def status(self):
        return self.verifier.status(self.task_id, "fixture-v1")

    def test_receipt_is_durable_and_matches_exact_bytes(self):
        self.assertEqual(self.status(), "missing")
        receipt = self.verify()
        self.assertEqual(receipt["outcome"], "passed")
        self.reader.assert_called_once_with(self.task_id, "fixture", "first")
        self.check.assert_called_once_with(self.reader.return_value)
        self.assertEqual(self.new_verifier(self.new_manager()).status(self.task_id, "fixture-v1"), "passed")
        self.reader.return_value += b" "
        self.assertEqual(self.status(), "stale")

    def test_failure_replaces_previous_pass(self):
        self.verify()
        self.reader.return_value = b"+incorrect\n"
        self.assertEqual(self.verify()["outcome"], "failed")
        self.assertEqual(self.status(), "failed")

    def test_empty_patch_is_a_durable_failed_candidate(self):
        self.reader.return_value = b""
        self.check.side_effect = None
        self.check.return_value = True
        receipt = self.verify()
        self.assertEqual(receipt["outcome"], "failed")
        self.assertEqual(receipt["patch_sha256"], "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
        self.check.assert_not_called()
        self.assertEqual(self.new_verifier(self.new_manager()).status(self.task_id, "fixture-v1"), "failed")
        self.reader.return_value = b"+ready\n"
        self.assertEqual(self.status(), "stale")

    def test_read_denial_and_timeout_cannot_reuse_pass(self):
        for error, outcome in ((PermissionError("private"), "denied"),
                               (TimeoutError("private"), "timed_out")):
            with self.subTest(outcome=outcome):
                self.reader.side_effect = None
                self.verify()
                self.check.reset_mock()
                self.reader.side_effect = error
                self.assertEqual(self.status(), outcome)
                receipt = self.verify()
                self.assertEqual(receipt["outcome"], outcome)
                self.assertIsNone(receipt["patch_sha256"])
                self.assertNotIn("private", str(receipt))
                self.assertEqual(self.status(), outcome)
                self.check.assert_not_called()

    def test_agent_output_cannot_supply_trusted_receipt(self):
        task = self.manager.load_managed_task(self.task_id)
        task.metadata["agent_result_metadata"] = {"staged_patch_verification_v1": {"outcome": "passed"}}
        self.manager.save_managed_task(task)
        self.assertEqual(self.status(), "missing")
        with self.assertRaises(KeyError):
            self.verifier.verify(self.task_id, "shell")
        self.reader.assert_not_called()

    def test_later_dispatch_invalidates_pass_even_for_identical_patch(self):
        self.verify()
        task = self.manager.load_managed_task(self.task_id)
        task.agent_runs.append(self.run_record("second"))
        task.artifacts.append(self.patch_record("second"))
        self.manager.save_managed_task(task)
        self.assertEqual(self.status(), "stale")
        self.assertEqual(self.verify()["dispatch_id"], "second")

    def test_ambiguous_or_noncompleted_candidate_is_unavailable(self):
        task = self.manager.load_managed_task(self.task_id)
        task.artifacts.append(self.patch_record("first"))
        self.manager.save_managed_task(task)
        self.assertEqual(self.status(), "unavailable")
        with self.assertRaises(StagedVerificationError):
            self.verify()
        self.reader.assert_not_called()

    def test_over_limit_and_invalid_check_return_fail_closed(self):
        initial = self.reader.return_value
        self.reader.return_value = b"x" * (self.verifier.MAX_PATCH_BYTES + 1)
        self.assertEqual(self.verify()["outcome"], "error")
        self.check.assert_not_called()
        self.reader.return_value = initial
        self.check.side_effect = None
        self.check.return_value = "passed"
        self.assertEqual(self.verify()["outcome"], "error")

    def test_store_conflict_does_not_accept_a_late_receipt(self):
        def change_task(_data):
            task = self.manager.load_managed_task(self.task_id)
            task.status = TaskStatus.PAUSED
            self.manager.save_managed_task(task)
            return True

        self.check.side_effect = change_task
        with self.assertRaises(TaskRevisionConflictError):
            self.verify()
        self.assertEqual(self.status(), "unavailable")

    def test_denied_persistence_is_not_reported_as_verified(self):
        with patch.object(self.manager, "save_managed_task", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.verify()
        self.assertEqual(self.status(), "missing")

    def test_reads_real_staged_patch_through_adapter_permissions(self):
        project = self.root / "project"
        project.mkdir()
        source = project / "message.txt"
        source.write_text("original\n", encoding="utf-8")
        staging = self.root / "staging"
        permissions = PermissionManager(mode="autonomous")
        workspace = TaskWorkspace.create_or_open(self.task_id, project, staging, permissions)
        workspace.write_file("message.txt", "ready\n")
        workspace.create_change_set()
        local = LocalModelAgent(object(), permissions, project, staging)

        def read_patch(task_id, agent_id, dispatch_id):
            self.assertEqual((agent_id, dispatch_id), ("local", "first"))
            return local.read_artifact_bytes(task_id)

        task = self.manager.load_managed_task(self.task_id)
        task.agent_runs[-1]["agent_id"] = "local"
        task.artifacts[-1]["agent_id"] = "local"
        self.manager.save_managed_task(task)
        verifier = StagedPatchVerifier(self.manager, read_patch, {"fixture-v1": self.check})
        self.assertEqual(verifier.verify(self.task_id, "fixture-v1")["outcome"], "passed")
        self.assertEqual(verifier.status(self.task_id, "fixture-v1"), "passed")
        with patch.object(permissions, "authorize_path", return_value=False):
            self.assertEqual(verifier.status(self.task_id, "fixture-v1"), "denied")
        self.assertEqual(source.read_text(encoding="utf-8"), "original\n")

    def test_workspace_and_patch_preserve_literal_newlines(self):
        project = self.root / "source"
        project.mkdir()
        (project / "message.txt").write_bytes(b"old\r\n")
        staging = self.root / "staging"
        permissions = PermissionManager(mode="autonomous")
        workspace = TaskWorkspace.create_or_open(self.task_id, project, staging, permissions)
        workspace.write_file("message.txt", "ready\n")
        self.assertEqual((workspace.root / "message.txt").read_bytes(), b"ready\n")
        workspace.create_change_set()
        local = LocalModelAgent(object(), permissions, project, staging)
        self.assertTrue(local.read_artifact_bytes(self.task_id).endswith(b"-old\r\n+ready\n"))
        self.assertTrue(local.read_artifact(self.task_id).endswith("-old\n+ready\n"))

    def test_unterminated_lines_do_not_join_hunks_or_other_files(self):
        project = self.root / "source"
        project.mkdir()
        (project / "a.txt").write_bytes(b"old")
        (project / "b.txt").write_bytes(b"before\n")
        (project / "c.txt").write_bytes("old\u2028line\n".encode("utf-8"))
        staging = self.root / "staging"
        permissions = PermissionManager(mode="autonomous")
        workspace = TaskWorkspace.create_or_open(self.task_id, project, staging, permissions)
        workspace.write_file("a.txt", "new")
        workspace.write_file("b.txt", "after")
        workspace.write_file("c.txt", "new\u2028line\n")
        _, files = workspace.create_change_set()
        adapter = LocalModelAgent(object(), permissions, project, staging)
        diff = adapter.read_artifact_bytes(self.task_id)
        self.assertEqual(files, ("a.txt", "b.txt", "c.txt"))
        self.assertIn(b"-old\n\\ No newline at end of file\n+new\n\\ No newline at end of file\n--- a/b.txt\n", diff)
        self.assertIn(b"-before\n+after\n\\ No newline at end of file\n--- a/c.txt\n", diff)
        self.assertIn("@@ -1 +1 @@\n-old\u2028line\n+new\u2028line\n".encode("utf-8"), diff)
        self.assertEqual((project / "a.txt").read_bytes(), b"old")
        self.assertEqual((workspace.root / "a.txt").read_bytes(), b"new")

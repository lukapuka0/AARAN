import asyncio
import tempfile
import threading
import unittest
from pathlib import Path

from aaran.agents.contracts import (
    AgentAdapter,
    AgentArtifact,
    AgentCapabilities,
    AgentProgress,
    AgentResult,
)
from aaran.agents.registry import AgentAdapterRegistry
from aaran.domain.models import Approval, TaskStatus
from aaran.tasks import AgentTaskOrchestrator, TaskManager, TaskRepository
from aaran.tasks.repository import ConcurrentTaskUpdateError
from security import PermissionManager


class RecordingAgent(AgentAdapter):
    agent_id = "recorder"
    capabilities = AgentCapabilities(
        frozenset({"submit", "progress", "result", "artifacts", "cancel", "resume"}),
        data_boundary="local",
    )

    def __init__(self, behavior="complete", artifacts=()):
        self.behavior = behavior
        self.artifacts = tuple(artifacts)
        self.started = threading.Event()
        self.cancelled = threading.Event()
        self.requests = []
        self._result = None

    def submit_task(self, request, on_progress=None):
        self.requests.append(request)
        self.started.set()
        if on_progress:
            on_progress(AgentProgress(request.task_id, "phase", {"status": "working", "message": "not persisted"}))
        if self.behavior == "failure":
            raise RuntimeError("private failure detail")
        if self.behavior == "block":
            self.cancelled.wait(3)
        if self.behavior == "timeout":
            self.cancelled.wait(2)
        self._result = AgentResult(
            request.task_id,
            "completed",
            "Agent completed the task",
            evidence=({"kind": "test"},),
            metadata={"adapter": "recorder"},
        )
        return self._result

    def get_result(self, task_id):
        return self._result

    def get_artifacts(self, task_id):
        return self.artifacts

    def cancel(self, task_id):
        self.cancelled.set()
        return True

    def resume(self, task_id):
        return AgentResult(task_id, "completed", "Resumed by recorder")


class RemoteAgent(RecordingAgent):
    agent_id = "remote"
    capabilities = AgentCapabilities(
        frozenset({"submit", "progress", "result", "artifacts"}),
        data_boundary="remote",
    )


class NonCooperativeAgent(RecordingAgent):
    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.finished = threading.Event()

    def submit_task(self, request, on_progress=None):
        self.requests.append(request)
        self.started.set()
        self.release.wait(2)
        self.finished.set()
        self._result = AgentResult(request.task_id, "completed", "Late result")
        return self._result

    def cancel(self, task_id):
        return False


class TimeoutRaisingAgent(RecordingAgent):
    def submit_task(self, request, on_progress=None):
        raise TimeoutError("adapter detail")


class ApprovalStub:
    def __init__(self, decisions):
        self.decisions = decisions
        self.calls = []

    def authorize(self, action, target=None, **kwargs):
        self.calls.append((action, target))
        return self.decisions.get(action, False)


class TaskOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.permissions = PermissionManager(mode="assist", approved_task=True)
        self.repository = TaskRepository(Path(self.tempdir.name))
        self.manager = TaskManager(
            self.repository, permission_manager=self.permissions,
            authorization_root=Path(self.tempdir.name), legacy_projection=False,
        )
        self.registry = AgentAdapterRegistry()
        self.adapters = {}
        self.registry.register("recorder", lambda: self.adapters["recorder"])
        self.registry.register("remote", lambda: self.adapters["remote"])
        self.orchestrator = AgentTaskOrchestrator(
            self.manager,
            self.registry,
            self.permissions,
            default_timeout_seconds=1,
            cancellation_grace_seconds=0.5,
        )
        self.addCleanup(self.orchestrator.close)

    def test_task_creation_persists_identity_context_and_recovery_state(self):
        task = self.orchestrator.create_task("Build a feature", "recorder", {"requirements": ["one"]})
        self.assertEqual(self.manager.load_managed_task(task.task_id).context["requirements"], ["one"])

        task.status = TaskStatus.RUNNING
        self.manager.save_managed_task(task)
        restarted = AgentTaskOrchestrator(self.manager, self.registry, self.permissions)
        self.addCleanup(restarted.close)
        recovered = restarted.recover_after_restart()
        restored = next(item for item in recovered if item.task_id == task.task_id)

        self.assertEqual(restored.status, TaskStatus.PAUSED)
        self.assertEqual(restored.metadata["orchestration_state"], "interrupted_restart")
        self.assertEqual(restored.context["requirements"], ["one"])

    def test_recovered_task_does_not_reuse_prior_dispatch_approval(self):
        class ResumeRecorder(RecordingAgent):
            def __init__(self):
                super().__init__()
                self.resumes = []

            def resume(self, task_id):
                self.resumes.append(task_id)
                return super().resume(task_id)

        agent = ResumeRecorder()
        self.adapters["recorder"] = agent
        task = self.orchestrator.create_task("Recover an interrupted development task", "recorder")
        task.status = TaskStatus.RUNNING
        task.approvals.append(Approval("agent_task", "recorder", True))
        task.agent_runs.append({
            "dispatch_id": "before-restart", "agent_id": "recorder", "status": "running",
        })
        self.manager.save_managed_task(task)

        root = Path(self.tempdir.name)
        manager = TaskManager(
            TaskRepository(root), permission_manager=self.permissions,
            authorization_root=root, legacy_projection=False,
        )
        decision = ApprovalStub({"agent_task": False})
        restarted = AgentTaskOrchestrator(manager, self.registry, decision)
        self.addCleanup(restarted.close)
        restored = restarted.recover_after_restart()
        self.assertEqual([entry.task_id for entry in restored], [task.task_id])
        self.assertEqual(restored[0].status, TaskStatus.PAUSED)
        self.assertEqual(decision.calls, [])
        self.assertEqual(agent.resumes, [])
        self.assertEqual(agent.requests, [])

        denied = asyncio.run(restarted.resume_task(task.task_id, timeout_seconds=5))
        self.assertEqual(denied.status, TaskStatus.AWAITING_APPROVAL)
        self.assertEqual(agent.resumes, [])
        self.assertEqual(len(denied.agent_runs), 1)
        self.assertEqual(denied.agent_runs[0]["status"], "interrupted_restart")

        decision.decisions["agent_task"] = True
        asyncio.run(restarted.resume_task(task.task_id, timeout_seconds=5))
        saved = manager.load_managed_task(task.task_id)
        self.assertEqual(saved.status, TaskStatus.COMPLETED)
        self.assertEqual(agent.resumes, [task.task_id])
        self.assertEqual(agent.requests, [])
        self.assertEqual([run["status"] for run in saved.agent_runs], ["interrupted_restart", "completed"])
        self.assertEqual([a.approved for a in saved.approvals if a.action == "agent_task"],
                         [True, False, True])

    def test_async_dispatch_persists_progress_result_and_artifacts(self):
        artifact = AgentArtifact("report", "text", metadata={"section": "summary"})
        adapter = RecordingAgent(artifacts=(artifact,))
        self.adapters["recorder"] = adapter
        task = self.orchestrator.create_task("Prepare report", "recorder")
        observed = []
        completed = asyncio.run(self.orchestrator.dispatch(task.task_id, on_progress=observed.append))

        self.assertEqual(completed.status, TaskStatus.COMPLETED)
        self.assertEqual(completed.task_id, task.task_id)
        self.assertEqual(completed.result.summary, "Agent completed the task")
        self.assertEqual(completed.artifacts[0]["name"], "report")
        self.assertTrue(any(item["event_type"] == "phase" for item in completed.progress))
        self.assertEqual(observed[0].event_type, "phase")
        self.assertTrue(any(item.action == "agent_task" and item.approved for item in completed.approvals))

    def test_artifact_registration_failure_persists_failed_result_and_prior_history(self):
        adapter = RecordingAgent()
        adapter.get_artifacts = lambda _task_id: (_ for _ in ()).throw(OSError("private artifact detail"))
        self.adapters["recorder"] = adapter
        task = self.orchestrator.create_task("Keep a failed result inspectable", "recorder")

        failed = asyncio.run(self.orchestrator.dispatch(task.task_id))
        reopened = self.repository.load(task.task_id)

        self.assertEqual(failed.status, TaskStatus.FAILED)
        self.assertEqual(failed.result.status, TaskStatus.FAILED)
        self.assertEqual(failed.result.summary, "Agent output was not accepted as complete because artifact collection failed (OSError). Inspect the preserved task history and workspace.")
        self.assertEqual(failed.metadata["agent_result_metadata"]["orchestration_failure"]["phase"], "artifact_collection")
        self.assertEqual(failed.agent_runs[-1]["status"], "failed")
        self.assertEqual(failed.agent_runs[-1]["artifacts"], [])
        self.assertEqual(failed.artifacts, [])
        self.assertTrue(any(item["event_type"] == "task_created" for item in failed.progress))
        self.assertTrue(any(item["event_type"] == "agent_artifact_collection_failed" for item in failed.progress))
        self.assertEqual(reopened.revision, failed.revision)
        self.assertEqual(reopened.result.summary, failed.result.summary)
        self.assertNotIn("private artifact detail", reopened.result.summary)

    def test_agent_failure_is_persisted_without_exception_text(self):
        self.adapters["recorder"] = RecordingAgent(behavior="failure")
        task = self.orchestrator.create_task("Fail safely", "recorder")
        failed = asyncio.run(self.orchestrator.dispatch(task.task_id))

        self.assertEqual(failed.status, TaskStatus.FAILED)
        self.assertEqual(failed.metadata["failure_type"], "RuntimeError")
        self.assertNotIn("private failure detail", failed.result.summary)

    def test_timeout_requests_adapter_cancel_and_persists_timeout(self):
        adapter = RecordingAgent(behavior="timeout")
        self.adapters["recorder"] = adapter
        task = self.orchestrator.create_task("Time limited", "recorder")
        timed_out = asyncio.run(self.orchestrator.dispatch(task.task_id, timeout_seconds=0.05))

        self.assertEqual(timed_out.status, TaskStatus.TIMED_OUT)
        self.assertTrue(adapter.cancelled.is_set())
        self.assertTrue(any(item.action == "agent_cancel" for item in timed_out.approvals))

    def test_agent_timeout_exception_is_failure_but_orchestrator_deadline_is_timeout(self):
        self.adapters["recorder"] = TimeoutRaisingAgent()
        task = self.orchestrator.create_task("Adapter timeout exception", "recorder")
        result = asyncio.run(self.orchestrator.dispatch(task.task_id))
        self.assertEqual(result.status, TaskStatus.FAILED)

    def test_non_cooperative_worker_is_recorded_and_late_result_cannot_win(self):
        adapter = NonCooperativeAgent()
        self.adapters["recorder"] = adapter
        task = self.orchestrator.create_task("Non cooperative", "recorder")
        timed_out = asyncio.run(self.orchestrator.dispatch(task.task_id, timeout_seconds=0.05))
        self.assertEqual(timed_out.status, TaskStatus.TIMED_OUT)
        self.assertTrue(timed_out.metadata["worker_may_still_be_running"])
        adapter.release.set()
        self.assertTrue(adapter.finished.wait(1))
        import time
        deadline = time.monotonic() + 1
        while self.orchestrator.get_task(task.task_id).metadata.get("worker_may_still_be_running") and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.orchestrator.get_task(task.task_id).status, TaskStatus.TIMED_OUT)

    def test_shutdown_requests_cancel_records_noncooperative_work_and_blocks_dispatch(self):
        adapter = NonCooperativeAgent()
        self.adapters["recorder"] = adapter
        task = self.orchestrator.create_task("Shutdown active", "recorder")

        async def run_shutdown():
            dispatch = asyncio.create_task(self.orchestrator.dispatch(task.task_id, timeout_seconds=5))
            await asyncio.to_thread(adapter.started.wait, 1)
            await self.orchestrator.shutdown()
            with self.assertRaisesRegex(Exception, "shutting down"):
                await self.orchestrator.dispatch(task.task_id)
            dispatch.cancel()
            try:
                await dispatch
            except asyncio.CancelledError:
                pass

        asyncio.run(run_shutdown())
        saved = self.orchestrator.get_task(task.task_id)
        self.assertTrue(saved.metadata["shutdown_requested"])
        self.assertTrue(saved.metadata["worker_may_still_be_running"])
        adapter.release.set()
        self.assertTrue(adapter.finished.wait(1))

    def test_external_cancellation_is_permission_gated_and_persisted(self):
        adapter = RecordingAgent(behavior="block")
        self.adapters["recorder"] = adapter
        task = self.orchestrator.create_task("Cancel me", "recorder")

        async def run_and_cancel():
            dispatch = asyncio.create_task(self.orchestrator.dispatch(task.task_id, timeout_seconds=2))
            await asyncio.to_thread(adapter.started.wait, 1)
            accepted = await self.orchestrator.cancel(task.task_id)
            return accepted, await dispatch

        accepted, cancelled = asyncio.run(run_and_cancel())
        self.assertTrue(accepted)
        self.assertEqual(cancelled.status, TaskStatus.CANCELLED)
        self.assertTrue(any(item.action == "agent_cancel" and item.approved for item in cancelled.approvals))

    def test_task_handoff_preserves_history_context_and_identity(self):
        first = RecordingAgent()

        class HandoffReceiver(RecordingAgent):
            agent_id = "reviewer"

        second = HandoffReceiver()
        self.adapters["recorder"] = first
        self.registry.register("reviewer", lambda: second)
        task = self.orchestrator.create_task("Implement and review", "recorder", {"ticket": "A-12"})
        first_result = asyncio.run(self.orchestrator.dispatch(task.task_id))
        self.assertEqual(first_result.status, TaskStatus.COMPLETED)

        handed = self.orchestrator.handoff(
            task.task_id,
            "reviewer",
            "Review the implementation and report gaps.",
            {"focus": ["security", "tests"]},
        )
        final = asyncio.run(self.orchestrator.dispatch(task.task_id))

        self.assertEqual(final.task_id, task.task_id)
        self.assertEqual(second.requests[0].context["requirements"] if "requirements" in second.requests[0].context else second.requests[0].context["ticket"], "A-12")
        self.assertEqual(second.requests[0].context["handoff"]["instruction"], "Review the implementation and report gaps.")
        self.assertEqual(final.handoffs[0]["status"], "completed")
        self.assertEqual(len(final.progress), len(handed.progress) + 3)

    def test_repository_mutations_serialize_progress_and_approval_history(self):
        task = self.orchestrator.create_task("Concurrent writes", "recorder")
        barrier = threading.Barrier(9)

        def update(index):
            barrier.wait()
            def append(current):
                current.progress.append({"event_type": f"thread-{index}", "payload": {}})
                current.approvals.append(Approval("thread", f"task:{current.task_id}", True,
                                                  details={"writer": index}))
            self.repository.mutate(task.task_id, append)

        writers = [threading.Thread(target=update, args=(index,)) for index in range(8)]
        for writer in writers:
            writer.start()
        barrier.wait()
        for writer in writers:
            writer.join()
        saved = self.orchestrator.get_task(task.task_id)
        self.assertEqual(sum(item["event_type"].startswith("thread-") for item in saved.progress), 8)
        self.assertEqual(sum(item.action == "thread" for item in saved.approvals), 8)

    def test_stale_task_snapshot_is_rejected_instead_of_overwriting(self):
        task = self.orchestrator.create_task("Stale update", "recorder")
        stale = self.repository.load(task.task_id)
        self.repository.update(task.task_id, status=TaskStatus.PAUSED)
        stale.goal = "stale overwrite"
        with self.assertRaises(ConcurrentTaskUpdateError):
            self.repository.save(stale, project_legacy=False)
        self.assertNotEqual(self.repository.load(task.task_id).goal, "stale overwrite")

    def test_duplicate_dispatch_and_active_handoff_are_rejected(self):
        adapter = RecordingAgent(behavior="block")
        self.adapters["recorder"] = adapter
        task = self.orchestrator.create_task("Only one worker", "recorder")

        async def exercise():
            first = asyncio.create_task(self.orchestrator.dispatch(task.task_id, timeout_seconds=2))
            await asyncio.to_thread(adapter.started.wait, 1)
            with self.assertRaisesRegex(Exception, "active or starting"):
                await self.orchestrator.dispatch(task.task_id)
            with self.assertRaisesRegex(Exception, "handoff cannot be created"):
                self.orchestrator.handoff(task.task_id, "remote", "must wait")
            await self.orchestrator.cancel(task.task_id)
            return await first

        final = asyncio.run(exercise())
        self.assertEqual(final.status, TaskStatus.CANCELLED)
        self.assertEqual(len(adapter.requests), 1)

    def test_handoff_cycles_are_rejected_and_artifacts_accumulate(self):
        first = RecordingAgent(artifacts=(AgentArtifact("first", "text"),))

        class Reviewer(RecordingAgent):
            agent_id = "reviewer"

        second = Reviewer(artifacts=(AgentArtifact("second", "text"),))
        self.adapters["recorder"] = first
        self.registry.register("reviewer", lambda: second)
        task = self.orchestrator.create_task("Review twice", "recorder")
        asyncio.run(self.orchestrator.dispatch(task.task_id))
        self.orchestrator.handoff(task.task_id, "reviewer", "review")
        with self.assertRaisesRegex(Exception, "Circular"):
            self.orchestrator.handoff(task.task_id, "recorder", "cycle")
        finished = asyncio.run(self.orchestrator.dispatch(task.task_id))
        self.assertEqual([item["name"] for item in finished.artifacts], ["first", "second"])
        self.assertEqual({item["agent_id"] for item in finished.artifacts}, {"recorder", "reviewer"})
        self.assertEqual(finished.agent_runs[0]["agent_id"], "recorder")
        self.assertEqual(finished.agent_runs[1]["agent_id"], "reviewer")

    def test_handoff_limit_is_enforced(self):
        limited = AgentTaskOrchestrator(self.manager, self.registry, self.permissions, max_handoffs=1)
        self.addCleanup(limited.close)
        task = limited.create_task("Bounded", "recorder")
        limited.handoff(task.task_id, "remote", "one handoff")
        with self.assertRaisesRegex(Exception, "limit"):
            limited.handoff(task.task_id, "recorder", "second handoff")

    def test_remote_disclosure_denial_blocks_agent_call(self):
        adapter = RemoteAgent()
        self.adapters["remote"] = adapter
        denied_cloud = ApprovalStub({"agent_task": True, "cloud_sensitive": False})
        orchestrator = AgentTaskOrchestrator(self.manager, self.registry, denied_cloud)
        self.addCleanup(orchestrator.close)
        task = orchestrator.create_task("Remote review", "remote")
        result = asyncio.run(orchestrator.dispatch(task.task_id))

        self.assertEqual(result.status, TaskStatus.AWAITING_APPROVAL)
        self.assertFalse(adapter.requests)
        self.assertEqual([call[0] for call in denied_cloud.calls], ["agent_task", "cloud_sensitive"])
        self.assertTrue(any(item.action == "cloud_sensitive" and not item.approved for item in result.approvals))

    def test_execution_permission_denial_prevents_dispatch(self):
        adapter = RecordingAgent()
        self.adapters["recorder"] = adapter
        denied = ApprovalStub({"agent_task": False})
        orchestrator = AgentTaskOrchestrator(self.manager, self.registry, denied)
        self.addCleanup(orchestrator.close)
        task = orchestrator.create_task("Permission denied", "recorder")
        result = asyncio.run(orchestrator.dispatch(task.task_id))
        self.assertEqual(result.status, TaskStatus.AWAITING_APPROVAL)
        self.assertFalse(adapter.requests)

    def test_supported_resume_uses_adapter_and_persists_result(self):
        adapter = RecordingAgent()
        self.adapters["recorder"] = adapter
        task = self.orchestrator.create_task("Resume me", "recorder")
        task.status = TaskStatus.PAUSED
        self.manager.save_managed_task(task)
        resumed = asyncio.run(self.orchestrator.resume_task(task.task_id))
        self.assertEqual(resumed.status, TaskStatus.COMPLETED)
        self.assertEqual(resumed.result.summary, "Resumed by recorder")


if __name__ == "__main__":
    unittest.main()

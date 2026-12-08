"""Permission-gated Codex task delegation using AARAN's persistent task manager."""

from pathlib import Path

from aaran.domain.models import Task, TaskResult, TaskStatus, TaskStep
from .approvals import PermissionManagerBridge


class CodexTaskExecutor:
    def __init__(self, client, task_manager, permission_manager, workspace,
                 sandbox_verified=False, authentication_approved=False):
        self.client = client
        self.task_manager = task_manager
        self.permissions = permission_manager
        self.workspace = Path(workspace).resolve()
        self.approvals = PermissionManagerBridge(permission_manager, workspace)
        self.sandbox_verified = bool(sandbox_verified)
        self.authentication_approved = bool(authentication_approved)
        self.active = {}
        self.starting = set()
        self.cancel_requested = set()

    def submit_task(self, goal, on_event=None, timeout=None, independently_verify=None,
                    on_task_created=None):
        """Submit a coding task and persist its progress/results.

        Execution remains disabled until a separate review has verified both
        the Codex authentication path and actual Windows sandbox restrictions.
        No temporary directory is treated as a sandbox.
        """
        if self.permissions.mode == "observe":
            raise PermissionError("Observe mode cannot submit Codex coding tasks.")
        if not self.authentication_approved:
            raise PermissionError("Codex authentication has not been explicitly approved.")
        if not self.sandbox_verified:
            raise PermissionError("Codex write and execution restrictions have not been verified.")
        if not self.permissions.authorize("codex_task", target="Codex coding task"):
            raise PermissionError("AARAN denied the Codex task.")
        if not self.permissions.authorize("cloud_sensitive", target="Codex App Server (OpenAI)"):
            raise PermissionError("AARAN denied sending task content to Codex.")

        task = Task(
            goal=str(goal),
            steps=[TaskStep(1, "Codex implementation and independent verification")],
            status=TaskStatus.RUNNING,
            metadata={"executor": "codex_app_server", "codex_status": "starting"},
        )
        self.task_manager.repository.save(task)
        self.starting.add(task.task_id)
        if on_task_created:
            on_task_created(task)
        thread_id = None
        turn_id = None
        try:
            self.client.approval_handler = self.approvals
            self.client.start()
            thread_id = self.client.start_thread(
                self.workspace, sandbox="read-only", approval_policy="on-request"
            )
            turn_id = self.client.start_turn(thread_id, str(goal))
            self.active[task.task_id] = (thread_id, turn_id)
            self.starting.discard(task.task_id)
            task.metadata.update({"codex_thread_id": thread_id, "codex_turn_id": turn_id, "codex_status": "running"})
            self.task_manager.repository.save(task)
            if task.task_id in self.cancel_requested:
                self.cancel_requested.discard(task.task_id)
                self.client.interrupt(thread_id, turn_id)
            completion = self.client.wait_for_turn(thread_id, turn_id, on_event=on_event, timeout=timeout)
            if completion["status"] == "interrupted":
                task.status = TaskStatus.PAUSED
                summary = "Codex task interrupted; resume only after reviewing the saved task."
            else:
                task.status = TaskStatus.PAUSED
                response_text = completion.get("text", "")[:11500]
                summary = (
                    response_text + "\n\n" if response_text else ""
                ) + "Codex reported completion; independent verification is still required."
            task.metadata["codex_status"] = completion["status"]
            task.result = TaskResult(
                task.status,
                summary,
                evidence=[{"kind": "codex_turn", "thread_id": thread_id, "turn_id": turn_id}],
            )
            if completion["status"] == "completed" and independently_verify is not None:
                verification = independently_verify(task)
                task.verification.append({"passed": bool(verification), "source": "independent_verifier"})
                if verification:
                    task.status = TaskStatus.COMPLETED
                    task.result.status = TaskStatus.COMPLETED
                    task.result.summary = "Codex task completed and independent verification passed."
            self.task_manager.repository.save(task)
            return task
        except Exception as error:
            task.status = TaskStatus.FAILED
            task.metadata["codex_status"] = "failed"
            task.result = TaskResult(TaskStatus.FAILED, f"Codex task failed: {type(error).__name__}")
            self.task_manager.repository.save(task)
            raise
        finally:
            self.starting.discard(task.task_id)
            self.cancel_requested.discard(task.task_id)
            self.active.pop(task.task_id, None)

    def cancel(self, task_id):
        active = self.active.get(task_id)
        if active is None:
            if task_id in getattr(self, "starting", set()):
                self.cancel_requested.add(task_id)
                return True
            return False
        thread_id, turn_id = active
        if not self.permissions.authorize("codex_cancel", target="Interrupt Codex task"):
            return False
        self.client.interrupt(thread_id, turn_id)
        return True

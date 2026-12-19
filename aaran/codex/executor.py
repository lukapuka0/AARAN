"""Permission-gated Codex task delegation using AARAN's persistent task manager."""

import os
from pathlib import Path
from uuid import uuid4

from aaran.domain.models import Task, TaskResult, TaskStatus, TaskStep
from .approvals import PermissionManagerBridge
from .patches import PatchApplicationService, build_patch_proposal
from .workspace import DisposableWorkspace
from aaran.tasks.repository import ConcurrentTaskUpdateError
from aaran.tasks.store import TaskRevisionConflictError


class CodexTaskExecutor:
    def __init__(self, client, task_manager, permission_manager, workspace,
                 sandbox_verified=False, authentication_approved=False,
                 workspace_parent=None, patch_backup_root=None,
                 patch_workflow_enabled=False):
        self.client = client
        self.task_manager = task_manager
        self.permissions = permission_manager
        self.workspace = Path(workspace).resolve()
        self.workspace_parent = Path(workspace_parent).resolve() if workspace_parent is not None else None
        self.patch_backup_root = Path(patch_backup_root).resolve() if patch_backup_root is not None else None
        self.patch_workflow_enabled = bool(patch_workflow_enabled)
        self.approvals = None
        self.sandbox_verified = bool(sandbox_verified)
        self.authentication_approved = bool(authentication_approved)
        self.active = {}
        self.starting = set()
        self.cancel_requested = set()

    def submit_task(self, goal, on_event=None, timeout=None, independently_verify=None,
                    on_task_created=None, task_id=None, task_prompt=None):
        """Submit a coding task and persist its progress/results.

        Execution remains disabled until a separate review has verified both
        the Codex authentication path and actual Windows sandbox restrictions.
        No temporary directory is treated as a sandbox.
        """
        if not self.patch_workflow_enabled:
            raise PermissionError(
                "Codex task execution and live patch application are disabled pending "
                "Windows handle-safe patch operations and independent isolation verification."
            )
        if self.permissions.mode == "observe":
            raise PermissionError("Observe mode cannot submit Codex coding tasks.")
        if self.task_manager is None:
            raise PermissionError("Codex task state storage is unavailable outside the live project.")
        if not self.authentication_approved:
            raise PermissionError("Codex authentication has not been explicitly approved.")
        if not self.sandbox_verified:
            raise PermissionError("Codex write and execution restrictions have not been verified.")
        if not self.permissions.authorize("codex_task", target="Codex coding task"):
            raise PermissionError("AARAN denied the Codex task.")
        if not self.permissions.authorize("cloud_sensitive", target="Codex App Server (OpenAI)"):
            raise PermissionError("AARAN denied sending task content to Codex.")

        storage_paths = self._validate_storage_paths()

        task = self.task_manager.load_managed_task(task_id) if task_id else None
        if task is None:
            task = Task(
                goal=str(goal),
                steps=[TaskStep(1, "Codex implementation and independent verification")],
                status=TaskStatus.RUNNING,
                task_id=task_id or str(uuid4()),
                metadata={"executor": "codex_app_server", "codex_status": "starting"},
            )
        else:
            task.goal = str(goal)
            task.status = TaskStatus.RUNNING
            task.result = None
            task.metadata.update({"executor": "codex_app_server", "codex_status": "starting"})
        self._save_task(task)
        self.starting.add(task.task_id)
        if on_task_created:
            on_task_created(task)
        thread_id = None
        turn_id = None
        task_workspace = None
        try:
            task_workspace = DisposableWorkspace.create(
                self.workspace, task.task_id, workspace_parent=storage_paths["workspace_parent"]
            )
            task.metadata["workspace_excluded_paths"] = list(task_workspace.excluded_paths)
            task.metadata["workspace_unscanned_paths"] = list(task_workspace.unscanned_paths)
            self._save_task(task)
            patch_service = PatchApplicationService(
                self.workspace, backup_root=storage_paths["rollback_root"]
            )
            self.approvals = PermissionManagerBridge(
                self.permissions, task_workspace.path, live_workspace=self.workspace
            )
            self.client.approval_handler = self.approvals
            self.client.start()
            thread_id = self.client.start_thread(
                task_workspace.path, sandbox="read-only", approval_policy="on-request",
                forbidden_workspace=self.workspace,
            )
            turn_id = self.client.start_turn(thread_id, str(task_prompt if task_prompt is not None else goal))
            self.active[task.task_id] = (thread_id, turn_id)
            self.starting.discard(task.task_id)
            task.metadata.update({"codex_thread_id": thread_id, "codex_turn_id": turn_id, "codex_status": "running"})
            self._save_task(task)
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
            if completion["status"] == "completed":
                proposal = build_patch_proposal(
                    self.workspace, task_workspace.snapshot, task_workspace.path
                )
                if proposal.changes:
                    task.metadata["patch_proposal_id"] = proposal.proposal_id
                    task.metadata["patch_proposal_digest"] = proposal.digest
                    approval = patch_service.review(proposal, self.permissions)
                    patch_result = patch_service.apply(proposal, approval)
                    task.metadata["patch_applied_paths"] = list(patch_result.applied_paths)
                    task.metadata["patch_declined_paths"] = list(patch_result.declined_paths)
                    task.metadata["patch_rollback_directory"] = patch_result.rollback_directory
                    if patch_result.applied_paths:
                        summary += (
                            f"\n\nAARAN applied {len(patch_result.applied_paths)} individually approved change(s)."
                        )
                    if patch_result.declined_paths:
                        summary += (
                            f"\n\nAARAN left {len(patch_result.declined_paths)} declined change(s) unapplied."
                        )
                else:
                    task.metadata["patch_proposal_id"] = None
                    summary += "\n\nNo live-project changes were proposed."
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
            self._save_task(task)
            return task
        except Exception as error:
            task.status = TaskStatus.FAILED
            task.metadata["codex_status"] = "failed"
            task.result = TaskResult(TaskStatus.FAILED, f"Codex task failed: {type(error).__name__}")
            self._save_task(task)
            raise
        finally:
            if task_workspace is not None:
                try:
                    task_workspace.cleanup()
                except Exception:
                    # Leave an unremovable disposable directory for manual cleanup;
                    # never broaden cleanup to the live project.
                    task.metadata["workspace_cleanup"] = "failed; manual review required"
                    try:
                        self._save_task(task)
                    except Exception:
                        pass
            self.starting.discard(task.task_id)
            self.cancel_requested.discard(task.task_id)
            self.active.pop(task.task_id, None)

    def _save_task(self, task):
        """Retry a stale Codex snapshot while retaining newer AARAN history."""
        for _ in range(8):
            try:
                self.task_manager.save_managed_task(task)
                return task
            except (ConcurrentTaskUpdateError, TaskRevisionConflictError):
                latest = self.task_manager.load_managed_task(task.task_id)
                if latest is None:
                    raise
                intended_status, intended_result = task.status, task.result
                local_metadata = dict(task.metadata)
                latest_metadata = dict(latest.metadata)
                latest_metadata.update(local_metadata)
                # Orchestration owns these fields; an older Codex snapshot must
                # not overwrite a later cancellation, timeout, or agent choice.
                for key in (
                    "orchestration_state", "dispatch_id", "orchestration_terminal_override",
                    "worker_may_still_be_running", "agent_id", "shutdown_requested",
                ):
                    if key in latest.metadata:
                        latest_metadata[key] = latest.metadata[key]
                terminal_override = latest.metadata.get("orchestration_terminal_override")
                latest.metadata = latest_metadata
                task.approvals = latest.approvals
                task.progress = latest.progress
                task.handoffs = latest.handoffs
                task.agent_runs = latest.agent_runs
                task.artifacts = latest.artifacts
                task.context = latest.context
                task.revision = latest.revision
                if terminal_override in {"cancelled", "timed_out"}:
                    task.status, task.result = latest.status, latest.result
                else:
                    task.status, task.result = intended_status, intended_result
        raise ConcurrentTaskUpdateError("Codex could not save task state after repeated concurrent updates.")

    def _validate_storage_paths(self):
        local_app_data = os.environ.get("LOCALAPPDATA")
        if self.workspace_parent is not None:
            workspace_parent = self.workspace_parent
        elif local_app_data:
            workspace_parent = Path(local_app_data) / "AARAN" / "CodexWorkspaces"
        else:
            raise PermissionError("LOCALAPPDATA is unavailable; task storage paths cannot be verified.")
        if self.patch_backup_root is not None:
            rollback_root = self.patch_backup_root
        elif local_app_data:
            rollback_root = Path(local_app_data) / "AARAN" / "PatchRollback"
        else:
            raise PermissionError("LOCALAPPDATA is unavailable; rollback storage cannot be verified.")
        if self.task_manager is None or not getattr(self.task_manager, "task_store", None):
            raise PermissionError("Codex task state storage cannot be verified.")
        task_state_root = Path(self.task_manager.authorization_root)
        canonical_live = self.workspace.resolve(strict=True)
        candidates = {
            "task_state_root": task_state_root,
            "workspace_parent": workspace_parent,
            "rollback_root": rollback_root,
            "temporary_root": rollback_root / "temporary",
        }
        canonical = {}
        for name, raw_path in candidates.items():
            path = Path(raw_path).expanduser().resolve(strict=False)
            if path == canonical_live or path.is_relative_to(canonical_live) or canonical_live.is_relative_to(path):
                raise PermissionError(f"{name} overlaps the live project; refusing before task persistence.")
            canonical[name] = path
        # The three independent storage roots must not contain one another. The
        # temporary root is intentionally nested inside rollback storage.
        roots = [canonical["task_state_root"], canonical["workspace_parent"], canonical["rollback_root"]]
        for index, first in enumerate(roots):
            for second in roots[index + 1:]:
                if first == second or first.is_relative_to(second) or second.is_relative_to(first):
                    raise PermissionError("Codex task, workspace, and rollback storage roots overlap.")
        return canonical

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

"""Persistent asynchronous orchestration across registered agent adapters."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import re
import threading
from typing import Any
from uuid import uuid4

from aaran.agents.contracts import (
    AgentTimeoutError,
    AgentArtifact,
    AgentProgress,
    AgentResult,
    AgentTaskRequest,
    UnsupportedAgentOperationError,
)
from aaran.domain.models import Approval, Task, TaskResult, TaskStatus, TaskStep, utc_now


class TaskOrchestrationError(RuntimeError):
    """An orchestration request could not be safely completed."""


class AgentTaskOrchestrator:
    """AARAN-owned task identity, approvals, history, and agent dispatch."""

    MAX_CONTEXT_BYTES = 256_000
    MAX_RESULT_BYTES = 128_000
    MAX_PROGRESS_ITEMS = 500
    MAX_PROGRESS_TEXT = 500
    _SENSITIVE_ASSIGNMENT = re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)\b\s*[:=]\s*[^\s,;]+"
    )

    def __init__(self, task_manager, agent_registry, permission_manager=None,
                 default_timeout_seconds=600, cancellation_grace_seconds=3,
                 max_workers=4, max_handoffs=8):
        if task_manager is None or getattr(task_manager, "task_store", None) is None:
            raise ValueError("Orchestration requires AARAN's persistent TaskManager.")
        if agent_registry is None:
            raise ValueError("Orchestration requires an AgentAdapterRegistry.")
        self.task_manager = task_manager
        self.task_store = task_manager.task_store
        self.agent_registry = agent_registry
        self.permissions = permission_manager or task_manager.permission_manager
        if self.permissions is None:
            raise ValueError("Orchestration requires an explicitly injected PermissionManager.")
        if default_timeout_seconds <= 0 or cancellation_grace_seconds < 0 or max_workers < 1 or max_handoffs < 1:
            raise ValueError("Timeouts and worker count must be positive and valid.")
        self.default_timeout_seconds = float(default_timeout_seconds)
        self.cancellation_grace_seconds = float(cancellation_grace_seconds)
        self.max_handoffs = int(max_handoffs)
        self._workers = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="aaran-agent")
        self._active = {}
        self._reservations = set()
        self._active_lock = threading.RLock()
        self._closing = False

    def create_task(self, goal, agent_id=None, context=None, metadata=None, task_id=None):
        """Create and persist an AARAN task without dispatching it."""
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("Task goal must be a non-empty string.")
        selected = agent_id or self.agent_registry.selected_id
        if not selected or selected not in self.agent_registry.agent_ids:
            raise TaskOrchestrationError("Select a registered agent before creating this task.")
        context = dict(context or {})
        metadata = dict(metadata or {})
        self._validate_json(context, self.MAX_CONTEXT_BYTES, "Task context")
        self._validate_json(metadata, self.MAX_CONTEXT_BYTES, "Task metadata")
        task = Task(
            goal=str(goal),
            steps=[TaskStep(1, f"Assigned to {selected}")],
            task_id=task_id or str(uuid4()),
            status=TaskStatus.PENDING,
            context=context,
            metadata={**metadata, "agent_id": selected, "orchestration_state": "pending"},
        )
        self._append_progress(task, "task_created", {"agent_id": selected})
        self.task_manager.save_managed_task(task)
        return task

    def get_task(self, task_id):
        task = self.task_manager.load_managed_task(task_id)
        if task is None:
            raise KeyError(f"AARAN task {task_id!r} was not found.")
        return task

    def recover_after_restart(self):
        """Mark interrupted RUNNING records paused; never resubmit automatically."""
        tasks = self.task_manager.recover_unfinished()
        recovered = []
        for task in tasks:
            if task.status == TaskStatus.RUNNING:
                previous_result = task.result.to_dict() if task.result else None
                task.status = TaskStatus.PAUSED
                task.metadata["orchestration_state"] = "interrupted_restart"
                task.metadata["interrupted_previous_result"] = previous_result
                task.metadata["worker_may_still_be_running"] = False
                if task.agent_runs and task.agent_runs[-1].get("status") == "running":
                    task.agent_runs[-1].update({"status": "interrupted_restart", "ended_at": utc_now()})
                task.result = TaskResult(
                    TaskStatus.PAUSED,
                    "AARAN restarted while this task was running. Review its history before resuming.",
                )
                self._append_progress(task, "interrupted_restart", {})
                self.task_manager.save_managed_task(task)
            recovered.append(task)
        return recovered

    def list_tasks(self, include_completed=True):
        return self.task_manager.list_tasks(include_completed=include_completed)

    def list_recovered_tasks(self):
        return [
            task for task in self.list_tasks()
            if task.metadata.get("orchestration_state") == "interrupted_restart"
        ]

    def handoff(self, task_id, to_agent_id, instruction, context=None):
        """Persist a structured handoff. The destination still needs fresh approval."""
        with self._active_lock:
            self._ensure_accepting()
            if task_id in self._active or task_id in self._reservations:
                raise TaskOrchestrationError("A handoff cannot be created while this task is dispatching.")
            self._reservations.add(task_id)
        try:
            return self._save_handoff(task_id, to_agent_id, instruction, context)
        finally:
            with self._active_lock:
                self._reservations.discard(task_id)

    def _save_handoff(self, task_id, to_agent_id, instruction, context):
        if to_agent_id not in self.agent_registry.agent_ids:
            raise TaskOrchestrationError(f"Unknown destination agent {to_agent_id!r}.")
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("A handoff instruction must be non-empty.")
        handoff_context = dict(context or {})
        self._validate_json(handoff_context, self.MAX_CONTEXT_BYTES, "Handoff context")
        task = self.get_task(task_id)
        if len(task.handoffs) >= self.max_handoffs:
            raise TaskOrchestrationError(f"Task handoff limit ({self.max_handoffs}) has been reached.")
        visited = {task.metadata.get("agent_id")}
        for previous in task.handoffs:
            visited.update((previous.get("from_agent"), previous.get("to_agent")))
        if to_agent_id in visited:
            raise TaskOrchestrationError("Circular agent handoff is not allowed for this task.")
        previous_result = task.result.to_dict() if task.result else None
        record = {
            "handoff_id": str(uuid4()),
            "from_agent": task.metadata.get("agent_id"),
            "to_agent": to_agent_id,
            "instruction": instruction,
            "context": handoff_context,
            "previous_result": previous_result,
            "previous_artifacts": list(task.artifacts),
            "created_at": utc_now(),
            "status": "pending",
        }
        task.handoffs.append(record)
        task.metadata["agent_id"] = to_agent_id
        task.metadata["orchestration_state"] = "handoff_pending"
        task.status = TaskStatus.PENDING
        task.result = None
        self.task_manager.save_managed_task(task)
        return task

    async def dispatch(self, task_id, agent_id=None, timeout_seconds=None, on_progress=None):
        """Dispatch one task asynchronously while persisting progress and outcome."""
        with self._active_lock:
            self._ensure_accepting()
            if task_id in self._active or task_id in self._reservations:
                raise TaskOrchestrationError("This AARAN task already has an active or starting agent operation.")
            self._reservations.add(task_id)
        try:
            return await self._dispatch_reserved(task_id, agent_id, timeout_seconds, on_progress)
        except Exception as error:
            try:
                task = self.get_task(task_id)
                pending = next((item for item in reversed(task.handoffs) if item.get("status") == "pending"), None)
                if task.status not in {TaskStatus.CANCELLED, TaskStatus.TIMED_OUT, TaskStatus.COMPLETED}:
                    return self._mark_failed(task_id, error, pending)
            except Exception:
                pass
            raise
        finally:
            with self._active_lock:
                self._reservations.discard(task_id)

    async def _dispatch_reserved(self, task_id, agent_id, timeout_seconds, on_progress):
        task = self.get_task(task_id)
        if task.status in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}:
            raise TaskOrchestrationError(f"Task in {task.status.value!r} state cannot be dispatched.")
        plan_id = task.metadata.get("implementation_plan_id")
        if plan_id:
            approval_scope = f"plan:{plan_id}"
            if not any(
                approval.action == "implementation_plan_dispatch"
                and approval.scope == approval_scope
                and approval.approved
                for approval in task.approvals
            ):
                task.status = TaskStatus.AWAITING_APPROVAL
                task.metadata["orchestration_state"] = "plan_approval_required"
                task.result = TaskResult(
                    TaskStatus.AWAITING_APPROVAL,
                    "The implementation plan must be explicitly approved before dispatch.",
                )
                self.task_manager.save_managed_task(task)
                return task
            dependency_ids = task.metadata.get("plan_dependencies") or ()
            blocked = []
            for dependency_id in dependency_ids:
                dependency = self.task_manager.load_managed_task(dependency_id)
                if dependency is None or dependency.status != TaskStatus.COMPLETED:
                    blocked.append(dependency_id)
            if blocked:
                task.status = TaskStatus.PAUSED
                task.metadata["orchestration_state"] = "blocked_dependency"
                task.metadata["blocked_dependencies"] = blocked
                task.result = TaskResult(
                    TaskStatus.PAUSED,
                    "This planned task is waiting for completed dependencies.",
                    evidence=[{"dependency_task_id": item} for item in blocked],
                )
                self.task_manager.save_managed_task(task)
                return task
        selected = agent_id or task.metadata.get("agent_id") or self.agent_registry.selected_id
        adapter = self.agent_registry.create(selected)
        availability_reason = getattr(adapter, "availability_reason", None)
        if callable(availability_reason):
            reason = availability_reason()
            if reason:
                raise UnsupportedAgentOperationError(f"Agent {selected!r} is unavailable: {reason}.")
        else:
            is_available = getattr(adapter, "is_available", None)
            if callable(is_available) and not is_available():
                raise UnsupportedAgentOperationError(f"Agent {selected!r} reports that it is unavailable.")
        capabilities = adapter.report_capabilities()
        if not capabilities.supports("submit"):
            raise UnsupportedAgentOperationError(f"Agent {selected!r} does not support task submission.")
        task.metadata["agent_id"] = selected
        self.task_manager.save_managed_task(task)
        if not self._approve_dispatch(task, selected, capabilities.data_boundary):
            return self.get_task(task_id)

        timeout = float(self.default_timeout_seconds if timeout_seconds is None else timeout_seconds)
        if timeout <= 0:
            raise ValueError("Task timeout must be positive.")
        task = self.get_task(task_id)
        task.status = TaskStatus.RUNNING
        task.result = None
        task.metadata["orchestration_state"] = "running"
        task.metadata["timeout_seconds"] = timeout
        dispatch_id = str(uuid4())
        run = {
            "dispatch_id": dispatch_id,
            "agent_id": selected,
            "started_at": utc_now(),
            "status": "running",
            "artifacts": [],
        }
        task.agent_runs.append(run)
        task.metadata["dispatch_id"] = dispatch_id
        self._append_progress(task, "dispatch_started", {"agent_id": selected, "dispatch_id": dispatch_id})
        handoff = next((item for item in reversed(task.handoffs) if item.get("status") == "pending"), None)
        request_context = dict(task.context)
        if handoff is not None:
            request_context["handoff"] = {
                "instruction": handoff["instruction"],
                "context": handoff.get("context", {}),
                "previous_result": handoff.get("previous_result"),
                "previous_artifacts": handoff.get("previous_artifacts", []),
            }
            handoff["status"] = "running"
        request = AgentTaskRequest(
            goal=task.goal,
            task_id=task.task_id,
            context=request_context,
            timeout_seconds=timeout,
        )
        self.task_manager.save_managed_task(task)
        return await self._run_submit(task, adapter, request, timeout, on_progress, handoff, dispatch_id)

    async def resume_task(self, task_id, timeout_seconds=None):
        """Resume through the selected adapter only when it explicitly supports it."""
        with self._active_lock:
            self._ensure_accepting()
            if task_id in self._active or task_id in self._reservations:
                raise TaskOrchestrationError("This AARAN task already has an active or starting agent operation.")
            self._reservations.add(task_id)
        try:
            return await self._resume_reserved(task_id, timeout_seconds)
        finally:
            with self._active_lock:
                self._reservations.discard(task_id)

    async def _resume_reserved(self, task_id, timeout_seconds):
        task = self.get_task(task_id)
        if task.status == TaskStatus.COMPLETED:
            raise TaskOrchestrationError("Completed tasks cannot be resumed.")
        selected = task.metadata.get("agent_id")
        adapter = self.agent_registry.create(selected)
        capabilities = adapter.report_capabilities()
        if not capabilities.supports("resume"):
            raise UnsupportedAgentOperationError(f"Agent {selected!r} does not support task resume.")
        if not self._approve_dispatch(task, selected, capabilities.data_boundary):
            return self.get_task(task_id)
        task = self.get_task(task_id)
        timeout = float(self.default_timeout_seconds if timeout_seconds is None else timeout_seconds)
        if timeout <= 0:
            raise ValueError("Task timeout must be positive.")
        loop = asyncio.get_running_loop()
        task.status = TaskStatus.RUNNING
        task.metadata["orchestration_state"] = "resuming"
        dispatch_id = str(uuid4())
        task.agent_runs.append({
            "dispatch_id": dispatch_id,
            "agent_id": selected,
            "started_at": utc_now(),
            "status": "running",
            "artifacts": [],
        })
        task.metadata["dispatch_id"] = dispatch_id
        self.task_manager.save_managed_task(task)
        future = loop.run_in_executor(self._workers, adapter.resume, task_id)
        event = threading.Event()
        with self._active_lock:
            self._active[task_id] = {"adapter": adapter, "event": event, "future": future}
        try:
            deadline = loop.time() + timeout
            while not future.done() and not event.is_set() and loop.time() < deadline:
                await asyncio.sleep(min(0.05, max(0.0, deadline - loop.time())))
            if event.is_set():
                await asyncio.wait({future}, timeout=self.cancellation_grace_seconds)
                task = self.get_task(task_id)
                task.status = TaskStatus.CANCELLED
                task.metadata["orchestration_state"] = "cancelled"
                task.metadata["orchestration_terminal_override"] = "cancelled"
                task.metadata["worker_may_still_be_running"] = not future.done()
                task.result = TaskResult(TaskStatus.CANCELLED, "Cancellation was requested through AARAN.")
                self._finish_run(task, dispatch_id, "cancelled")
                self.task_manager.save_managed_task(task)
                return task
            if not future.done():
                raise asyncio.TimeoutError
            result = future.result()
            return self._store_agent_result(task_id, adapter, result, None, dispatch_id)
        except AgentTimeoutError:
            task = self.get_task(task_id)
            task.status = TaskStatus.TIMED_OUT
            task.metadata["orchestration_state"] = "timed_out"
            task.metadata["orchestration_terminal_override"] = "timed_out"
            task.metadata["worker_may_still_be_running"] = not future.done()
            task.result = TaskResult(TaskStatus.TIMED_OUT, "Agent resume exceeded its own timeout.")
            self._finish_run(task, dispatch_id, "timed_out")
            self.task_manager.save_managed_task(task)
            return task
        except asyncio.TimeoutError:
            cancel_accepted = await self._request_adapter_cancel(task_id, adapter)
            await asyncio.wait({future}, timeout=self.cancellation_grace_seconds)
            task = self.get_task(task_id)
            task.status = TaskStatus.TIMED_OUT
            task.metadata["orchestration_state"] = "timed_out"
            task.metadata["orchestration_terminal_override"] = "timed_out"
            task.metadata["worker_may_still_be_running"] = not future.done()
            task.metadata["timeout_cancel_request"] = "accepted" if cancel_accepted else "declined_or_unsupported"
            task.result = TaskResult(TaskStatus.TIMED_OUT, "Agent resume exceeded AARAN's timeout.")
            self._finish_run(task, dispatch_id, "timed_out")
            self.task_manager.save_managed_task(task)
            return task
        except Exception as error:
            return self._mark_failed(task_id, error, dispatch_id=dispatch_id)
        finally:
            if future.done():
                with self._active_lock:
                    self._active.pop(task_id, None)
            else:
                def settle_late_resume(_):
                    try:
                        loop.call_soon_threadsafe(self._settle_late_worker, task_id)
                    except RuntimeError:
                        self._settle_late_worker(task_id)
                future.add_done_callback(settle_late_resume)

    async def cancel(self, task_id):
        """Request cancellation through AARAN policy and the adapter capability."""
        with self._active_lock:
            active = self._active.get(task_id)
        if active is None:
            return False
        adapter = active["adapter"]
        if not adapter.report_capabilities().supports("cancel"):
            raise UnsupportedAgentOperationError(f"Agent {adapter.agent_id!r} does not support cancellation.")
        self.task_manager._sync_policy()
        try:
            allowed = self.permissions.authorize("agent_cancel", target=f"Cancel AARAN task {task_id}")
        except Exception:
            allowed = False
        self._record_approval(task_id, "agent_cancel", allowed, {"agent_id": adapter.agent_id})
        if not allowed:
            return False
        try:
            cancelled = await asyncio.to_thread(adapter.cancel, task_id)
        except UnsupportedAgentOperationError:
            raise
        if cancelled:
            active["event"].set()
        task = self.get_task(task_id)
        task.metadata["cancellation_request"] = "accepted" if cancelled else "declined"
        self._append_progress(task, "cancellation_request", {
            "agent_id": adapter.agent_id,
            "accepted": bool(cancelled),
            "dispatch_id": task.metadata.get("dispatch_id"),
        })
        self.task_manager.save_managed_task(task)
        return bool(cancelled)

    async def shutdown(self):
        """Stop accepting work, request adapter cancellation, and record live workers."""
        with self._active_lock:
            self._closing = True
            active = list(self._active.items())
        for task_id, _ in active:
            try:
                await self.cancel(task_id)
            except Exception:
                pass
        futures = [item.get("future") for _, item in active if item.get("future") is not None]
        if futures:
            await asyncio.wait(futures, timeout=self.cancellation_grace_seconds)
        for task_id, item in active:
            future = item.get("future")
            if future is None or future.done():
                continue
            try:
                task = self.get_task(task_id)
                task.metadata["shutdown_requested"] = True
                task.metadata["worker_may_still_be_running"] = True
                self._append_progress(task, "shutdown_worker_may_still_be_running", {
                    "agent_id": item["adapter"].agent_id,
                    "dispatch_id": task.metadata.get("dispatch_id"),
                })
                self.task_manager.save_managed_task(task)
            except Exception:
                pass
        self._workers.shutdown(wait=False, cancel_futures=True)

    def close(self, wait=False):
        """Compatibility close; active threads are not forcibly terminated."""
        with self._active_lock:
            self._closing = True
        self._workers.shutdown(wait=wait, cancel_futures=True)

    def _ensure_accepting(self):
        if self._closing:
            raise TaskOrchestrationError("AARAN is shutting down and will not start another agent operation.")

    async def _run_submit(self, task, adapter, request, timeout, on_progress, handoff, dispatch_id):
        loop = asyncio.get_running_loop()
        updates = asyncio.Queue()
        cancel_event = threading.Event()

        def report(progress):
            if not isinstance(progress, AgentProgress) or progress.task_id != task.task_id:
                loop.call_soon_threadsafe(updates.put_nowait, TaskOrchestrationError("Agent emitted invalid task progress."))
                return
            try:
                loop.call_soon_threadsafe(updates.put_nowait, progress)
            except RuntimeError:
                pass

        with self._active_lock:
            if task.task_id in self._active:
                raise TaskOrchestrationError("This AARAN task already has an active agent operation.")
            self._active[task.task_id] = {"adapter": adapter, "event": cancel_event, "future": None}
        future = loop.run_in_executor(self._workers, adapter.submit_task, request, report)
        with self._active_lock:
            self._active[task.task_id]["future"] = future
        # Consume progress while the synchronous adapter call runs in a worker.
        deadline = loop.time() + timeout
        timed_out = False
        try:
            while not future.done():
                if cancel_event.is_set():
                    break
                remaining = deadline - loop.time()
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    update = await asyncio.wait_for(updates.get(), timeout=min(0.1, remaining))
                    self._handle_progress(task.task_id, update, on_progress, dispatch_id, adapter.agent_id)
                except asyncio.TimeoutError:
                    continue
            while not updates.empty():
                self._handle_progress(task.task_id, updates.get_nowait(), on_progress, dispatch_id, adapter.agent_id)

            if cancel_event.is_set():
                await asyncio.wait({future}, timeout=self.cancellation_grace_seconds)
                task = self.get_task(task.task_id)
                task.status = TaskStatus.CANCELLED
                task.metadata["orchestration_state"] = "cancelled"
                task.metadata["orchestration_terminal_override"] = "cancelled"
                task.metadata["worker_may_still_be_running"] = not future.done()
                task.result = TaskResult(TaskStatus.CANCELLED, "Cancellation was requested through AARAN.")
                self._finish_run(task, dispatch_id, "cancelled")
                self._finish_handoff(task, handoff, "cancelled")
                self.task_manager.save_managed_task(task)
                return task

            if timed_out:
                cancel_accepted = await self._request_adapter_cancel(task.task_id, adapter)
                await asyncio.wait({future}, timeout=self.cancellation_grace_seconds)
                task = self.get_task(task.task_id)
                task.status = TaskStatus.TIMED_OUT
                task.metadata["orchestration_state"] = "timed_out"
                task.metadata["orchestration_terminal_override"] = "timed_out"
                task.metadata["worker_may_still_be_running"] = not future.done()
                task.metadata["timeout_cancel_request"] = "accepted" if cancel_accepted else "declined_or_unsupported"
                task.result = TaskResult(TaskStatus.TIMED_OUT, "Agent task exceeded AARAN's timeout.")
                self._finish_run(task, dispatch_id, "timed_out")
                self._finish_handoff(task, handoff, "timed_out")
                self.task_manager.save_managed_task(task)
                return task

            try:
                result = future.result()
            except AgentTimeoutError:
                cancel_accepted = await self._request_adapter_cancel(task.task_id, adapter)
                await asyncio.wait({future}, timeout=self.cancellation_grace_seconds)
                task = self.get_task(task.task_id)
                task.status = TaskStatus.TIMED_OUT
                task.metadata["orchestration_state"] = "timed_out"
                task.metadata["orchestration_terminal_override"] = "timed_out"
                task.metadata["worker_may_still_be_running"] = not future.done()
                task.metadata["timeout_cancel_request"] = "accepted" if cancel_accepted else "declined_or_unsupported"
                task.result = TaskResult(TaskStatus.TIMED_OUT, "Agent task exceeded AARAN's timeout.")
                self._finish_run(task, dispatch_id, "timed_out")
                self._finish_handoff(task, handoff, "timed_out")
                self.task_manager.save_managed_task(task)
                return task
            except Exception as error:
                return self._mark_failed(task.task_id, error, handoff, dispatch_id)
            completed = self._store_agent_result(task.task_id, adapter, result, handoff, dispatch_id)
            return completed
        except Exception as error:
            return self._mark_failed(task.task_id, error, handoff, dispatch_id)
        finally:
            if future.done():
                with self._active_lock:
                    self._active.pop(task.task_id, None)
            else:
                # A timed-out thread cannot be killed safely. Keep it addressable
                # for cancellation and block a second dispatch until it exits.
                def settle_late_worker(_):
                    try:
                        loop.call_soon_threadsafe(self._settle_late_worker, task.task_id)
                    except RuntimeError:
                        # Sync app tools may close their short-lived event loop
                        # while a non-cooperative worker is still running.
                        self._settle_late_worker(task.task_id)

                future.add_done_callback(settle_late_worker)

    def _handle_progress(self, task_id, update, callback, dispatch_id=None, agent_id=None):
        if isinstance(update, TaskOrchestrationError):
            task = self.get_task(task_id)
            self._append_progress(task, "invalid_agent_progress", {"error": "invalid event"})
            self.task_manager.save_managed_task(task)
            return
        task = self.get_task(task_id)
        if task.status != TaskStatus.RUNNING:
            return
        payload = update.payload if isinstance(update.payload, dict) else {}
        safe = {"dispatch_id": dispatch_id, "agent_id": agent_id}
        if update.event_type in {
            "permission_request", "permission_decision", "permission_outcome",
            "operation_outcome", "workspace_listed", "file_read", "file_written",
            "tool_failed", "permission_failed", "approval_required",
        }:
            for key in (
                "task_id", "operation_type", "target_path", "request_id",
                "approval_status", "outcome", "operation_outcome", "error_type",
            ):
                value = payload.get(key)
                if isinstance(value, str):
                    safe[key] = self._redact(value)[:self.MAX_PROGRESS_TEXT]
        for key in ("status", "phase", "kind", "percent"):
            if key in payload and isinstance(payload[key], (str, int, float, bool)):
                safe[key] = self._redact(str(payload[key]))[:self.MAX_PROGRESS_TEXT]
        self._append_progress(task, update.event_type[:100], safe)
        self.task_manager.save_managed_task(task)
        if callback is not None:
            try:
                callback(update)
            except Exception:
                # UI observers cannot alter task execution or persistence.
                pass

    def _approve_dispatch(self, task, agent_id, data_boundary):
        self.task_manager._sync_policy()
        approval_target = f"Run {agent_id} task {task.task_id}: {task.goal}"
        sensitive_operations = task.metadata.get("sensitive_operations") or ()
        approval_requirements = task.metadata.get("approval_requirements") or ()
        if sensitive_operations:
            approval_target += "\nSensitive operations proposed: " + "; ".join(map(str, sensitive_operations))
        if approval_requirements:
            approval_target += "\nAdditional plan approval requirements: " + "; ".join(map(str, approval_requirements))
        try:
            approved = self.permissions.authorize(
                "agent_task", target=approval_target
            )
        except Exception:
            approved = False
        self._record_approval(task.task_id, "agent_task", approved, {"agent_id": agent_id})
        if not approved:
            task = self.get_task(task.task_id)
            task.status = TaskStatus.AWAITING_APPROVAL
            task.metadata["orchestration_state"] = "approval_denied"
            task.result = TaskResult(TaskStatus.AWAITING_APPROVAL, "AARAN did not approve agent task execution.")
            self.task_manager.save_managed_task(task)
            return False
        if data_boundary != "local":
            pending_handoff = next(
                (item for item in reversed(task.handoffs) if item.get("status") == "pending"), None
            )
            disclosed = {
                "goal": task.goal,
                "context": task.context,
                "handoff": pending_handoff,
            }
            try:
                encoded = json.dumps(disclosed, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                encoded = ""
            if not encoded or len(encoded) > 12000:
                disclosure = False
            else:
                target = f"{agent_id} task {task.task_id}; exact task payload follows:\n{encoded}"
                try:
                    disclosure = self.permissions.authorize("cloud_sensitive", target=target, sensitive=True)
                except Exception:
                    disclosure = False
            self._record_approval(task.task_id, "cloud_sensitive", disclosure, {"agent_id": agent_id})
            if not disclosure:
                task = self.get_task(task.task_id)
                task.status = TaskStatus.AWAITING_APPROVAL
                task.metadata["orchestration_state"] = "disclosure_denied"
                task.result = TaskResult(TaskStatus.AWAITING_APPROVAL, "AARAN did not approve remote task disclosure.")
                self.task_manager.save_managed_task(task)
                return False
        return True

    def _record_approval(self, task_id, action, approved, details):
        task = self.get_task(task_id)
        task.approvals.append(Approval(action, f"task:{task_id}", bool(approved), details=details))
        self.task_manager.save_managed_task(task)

    async def _request_adapter_cancel(self, task_id, adapter):
        if not adapter.report_capabilities().supports("cancel"):
            return False
        self.task_manager._sync_policy()
        try:
            allowed = self.permissions.authorize("agent_cancel", target=f"Cancel timed-out task {task_id}")
        except Exception:
            allowed = False
        self._record_approval(task_id, "agent_cancel", allowed, {"agent_id": adapter.agent_id, "reason": "timeout"})
        if not allowed:
            return False
        try:
            return bool(await asyncio.to_thread(adapter.cancel, task_id))
        except Exception:
            return False

    def _store_agent_result(self, task_id, adapter, result, handoff, dispatch_id=None):
        if not isinstance(result, AgentResult):
            raise TaskOrchestrationError("Agent returned an invalid result object.")
        if result.task_id != task_id:
            raise TaskOrchestrationError("Agent result task id does not match the AARAN task.")
        if not isinstance(result.summary, str):
            raise TaskOrchestrationError("Agent result summary must be text.")
        if not isinstance(result.evidence, (list, tuple)) or any(not isinstance(item, dict) for item in result.evidence):
            raise TaskOrchestrationError("Agent result evidence must contain JSON object records.")
        artifact_error = None
        try:
            artifacts = adapter.get_artifacts(task_id)
            if not isinstance(artifacts, (list, tuple)) or any(not isinstance(item, AgentArtifact) for item in artifacts):
                raise TaskOrchestrationError("Agent returned malformed artifact descriptors.")
            serialized_artifacts = [
                {"name": item.name, "kind": item.kind, "path": item.path, "metadata": dict(item.metadata)}
                for item in artifacts
            ]
            self._validate_json(serialized_artifacts, self.MAX_RESULT_BYTES, "Agent artifacts")
        except Exception as error:
            # Keep the agent's result and task identity inspectable while
            # refusing to mark a task complete when its artifacts are missing.
            artifact_error = error
            serialized_artifacts = []
        self._validate_json(dict(result.metadata), self.MAX_RESULT_BYTES, "Agent result metadata")
        evidence = [dict(item) for item in result.evidence]
        self._validate_json(evidence, self.MAX_RESULT_BYTES, "Agent result evidence")
        state = result.status.value if isinstance(result.status, TaskStatus) else str(result.status)
        status_map = {
            "completed": TaskStatus.COMPLETED,
            "paused": TaskStatus.PAUSED,
            "failed": TaskStatus.FAILED,
            "cancelled": TaskStatus.CANCELLED,
            "timed_out": TaskStatus.TIMED_OUT,
        }
        if state not in status_map:
            raise TaskOrchestrationError(f"Agent returned unsupported terminal status {state!r}.")
        task = self.get_task(task_id)
        # A cancellation or timeout recorded by AARAN always wins over a late result.
        if task.status in {TaskStatus.CANCELLED, TaskStatus.TIMED_OUT}:
            return task
        status = TaskStatus.FAILED if artifact_error is not None else status_map[state]
        if artifact_error is not None:
            summary = (
                "Agent output was not accepted as complete because artifact collection failed "
                f"({type(artifact_error).__name__}). Inspect the preserved task history and workspace."
            )
        else:
            summary = self._redact(str(result.summary))[:20000]
        task.status = status
        task.result = TaskResult(status, summary, evidence=evidence)
        for artifact in serialized_artifacts:
            artifact.update({"agent_id": adapter.agent_id, "dispatch_id": dispatch_id})
        task.artifacts.extend(serialized_artifacts)
        result_metadata = dict(result.metadata)
        if artifact_error is not None:
            result_metadata["orchestration_failure"] = {
                "phase": "artifact_collection",
                "error_type": type(artifact_error).__name__,
            }
            self._append_progress(task, "agent_artifact_collection_failed", {
                "error_type": type(artifact_error).__name__,
                "dispatch_id": dispatch_id,
            })
        task.metadata["agent_result_metadata"] = result_metadata
        task.metadata["orchestration_state"] = status.value
        task.metadata.pop("orchestration_terminal_override", None)
        self._finish_run(
            task, dispatch_id, status.value, summary, evidence, serialized_artifacts,
            error_type=type(artifact_error).__name__ if artifact_error is not None else None,
        )
        if handoff is not None:
            current_handoff = self._find_handoff(task, handoff)
            if current_handoff is not None:
                current_handoff["status"] = status.value
                current_handoff["result_summary"] = summary
        self._append_progress(task, "agent_result", {
            "status": status.value, "agent_id": adapter.agent_id, "dispatch_id": dispatch_id,
        })
        self.task_manager.save_managed_task(task)
        return task

    def _mark_failed(self, task_id, error, handoff=None, dispatch_id=None):
        task = self.get_task(task_id)
        if task.status in {TaskStatus.CANCELLED, TaskStatus.TIMED_OUT}:
            return task
        task.status = TaskStatus.FAILED
        task.metadata["orchestration_state"] = "failed"
        task.metadata["failure_type"] = type(error).__name__
        self._finish_run(task, dispatch_id, "failed", error_type=type(error).__name__)
        task.result = TaskResult(TaskStatus.FAILED, f"Agent operation failed ({type(error).__name__}).")
        self._finish_handoff(task, handoff, "failed")
        self._append_progress(task, "agent_failed", {"error_type": type(error).__name__})
        self.task_manager.save_managed_task(task)
        return task

    @staticmethod
    def _find_handoff(task, handoff):
        if handoff is None:
            return None
        handoff_id = handoff.get("handoff_id")
        return next((item for item in reversed(task.handoffs) if item.get("handoff_id") == handoff_id), None)

    def _finish_handoff(self, task, handoff, status):
        if handoff is not None:
            current = self._find_handoff(task, handoff)
            if current is not None:
                current["status"] = status

    @staticmethod
    def _finish_run(task, dispatch_id, status, summary=None, evidence=None, artifacts=None, error_type=None):
        if dispatch_id is None:
            return
        run = next((item for item in reversed(task.agent_runs) if item.get("dispatch_id") == dispatch_id), None)
        if run is None:
            return
        run.update({"status": status, "ended_at": utc_now()})
        if summary is not None:
            run["summary"] = summary
        if evidence is not None:
            run["evidence"] = evidence
        if artifacts is not None:
            run["artifacts"] = artifacts
        if error_type is not None:
            run["error_type"] = error_type

    @staticmethod
    def _append_progress(task, event_type, payload):
        task.progress.append({
            "at": datetime.now(timezone.utc).isoformat(),
            "event_type": str(event_type)[:100],
            "payload": payload,
        })
        if len(task.progress) > AgentTaskOrchestrator.MAX_PROGRESS_ITEMS:
            del task.progress[:-AgentTaskOrchestrator.MAX_PROGRESS_ITEMS]

    @staticmethod
    def _validate_json(value: Any, maximum, label):
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as error:
            raise ValueError(f"{label} must contain JSON-compatible values.") from error
        if len(encoded) > maximum:
            raise ValueError(f"{label} exceeds the {maximum}-byte limit.")

    @classmethod
    def _redact(cls, value):
        return cls._SENSITIVE_ASSIGNMENT.sub(lambda match: match.group(1) + "=[redacted]", value)

    def _remove_active(self, task_id):
        with self._active_lock:
            self._active.pop(task_id, None)

    def _settle_late_worker(self, task_id):
        self._remove_active(task_id)
        self._restore_terminal_override(task_id)

    def _restore_terminal_override(self, task_id):
        """Restore AARAN's cancellation/timeout outcome after a late adapter write."""
        try:
            task = self.get_task(task_id)
            expected = task.metadata.get("orchestration_terminal_override")
            if expected not in {"cancelled", "timed_out"}:
                return
            status = TaskStatus.CANCELLED if expected == "cancelled" else TaskStatus.TIMED_OUT
            task.status = status
            task.metadata["orchestration_state"] = expected
            if task.result is None or task.result.status != status:
                summary = (
                    "Cancellation was requested through AARAN."
                    if expected == "cancelled"
                    else "Agent task exceeded AARAN's timeout."
                )
                task.result = TaskResult(status, summary)
            self.task_manager.save_managed_task(task)
        except Exception:
            # The durable task remains available for a later recovery attempt.
            pass


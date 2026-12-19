"""Task lifecycle and application authorization over the TaskStore contract."""

import json
from pathlib import Path
import re
from uuid import uuid4

from aaran.domain.models import Approval, Task, TaskResult, TaskStatus
from aaran.tasks.store import LegacyTaskProjectionStore, TaskStore


class TaskManager:
    def __init__(self, repository: TaskStore, agent=None, *, permission_manager=None,
                 authorization_root=None, legacy_projection=None):
        if repository is None:
            raise ValueError("TaskManager requires a TaskStore.")
        if permission_manager is None:
            raise ValueError("TaskManager requires an explicitly injected PermissionManager.")
        root = authorization_root or getattr(repository, "workspace", None)
        if root is None:
            raise ValueError("Remote TaskStores require an explicit authorization root.")
        self.repository = repository  # compatibility name used by existing AARAN integrations
        self.task_store = repository
        self.agent = agent
        self.permission_manager = permission_manager
        self.authorization_root = Path(root).resolve()
        self.legacy_projection = (
            isinstance(repository, LegacyTaskProjectionStore)
            if legacy_projection is None else bool(legacy_projection)
        )
        if self.legacy_projection and not isinstance(repository, LegacyTaskProjectionStore):
            raise ValueError("Legacy projection requires a local compatibility store.")
        self.selected_task_id = None

    def _sync_policy(self):
        if self.agent is not None and self.permission_manager is not None:
            self.permission_manager.mode = self.agent.mode
            self.permission_manager.approved_task = self.agent.approved_task

    def _target(self, task_id):
        safe_id = str(task_id)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", safe_id):
            raise ValueError("Invalid task id.")
        return self.authorization_root / "data" / "tasks" / f"{safe_id}.json"

    def _authorize(self, path, operation, task_id=None):
        if self.permission_manager is None:
            return True
        authorize = getattr(self.permission_manager, "authorize_task_path", None)
        if authorize is not None:
            allowed = authorize(
                path, self.authorization_root, operation,
                task_id=task_id,
            )
        else:
            allowed = self.permission_manager.authorize_path(
                path, self.authorization_root, operation
            )
        if not allowed:
            raise PermissionError(f"Permission denied for task {operation}.")
        return True

    def _authorize_write(self, task, project_legacy):
        target = self._target(task.task_id)
        self._authorize(target, "write", task.task_id)
        if project_legacy:
            legacy = self.authorization_root / "task_plan.json"
            self._authorize(legacy, "read", task.task_id)
            self._authorize(legacy, "write", task.task_id)
            prior = self.task_store.read_legacy_projection()
            if prior is not None and prior.task_id != task.task_id:
                archived = self._target(prior.task_id)
                if self.task_store.read(prior.task_id) is None:
                    self._authorize(archived, "write", prior.task_id)

    def _save_task(self, task, *, project_legacy=False, request_id=None):
        self._sync_policy()
        self._authorize_write(task, project_legacy)
        request_id = request_id or str(uuid4())
        if project_legacy:
            receipt = self.task_store.save_legacy_projection(task, request_id=request_id)
        elif task.revision == 0:
            receipt = self.task_store.create(task, request_id=request_id)
        else:
            receipt = self.task_store.update(
                task, expected_revision=task.revision, request_id=request_id
            )
        return receipt.task

    def create_from_response(self, goal, response_text):
        self._sync_policy()
        try:
            plan = json.loads(response_text)
            if not isinstance(plan, dict):
                return "Could not process the task plan: expected a JSON object."
            steps = plan.get("steps")
            if not isinstance(steps, list) or not 2 <= len(steps) <= 12:
                return "I couldn't create a valid plan with 2 to 12 steps."
            cleaned = []
            for index, step in enumerate(steps, 1):
                description = str(step).strip()
                if not description:
                    return "The plan contained an empty step."
                cleaned.append({
                    "number": index,
                    "description": description,
                    "status": "pending",
                    "notes": "",
                })
            task = Task.from_legacy({
                "goal": str(plan.get("goal") or goal),
                "steps": cleaned,
                "status": "awaiting_approval",
            })
            self._save_task(task, project_legacy=self.legacy_projection)
            self.selected_task_id = task.task_id
            self.show_plan(task.to_legacy())
            return "Plan saved. Nothing has been executed yet. Type approve when you are ready."
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            return f"Could not process the task plan: {error}"
        except PermissionError as error:
            return f"Plan created, but saving it was blocked: {error}"

    def save_plan(self, plan):
        self._sync_policy()
        try:
            current = self.load_task()
            task = Task.from_legacy(
                plan,
                task_id=current.task_id if current else None,
                existing=current,
            )
            if current:
                task.created_at = current.created_at
                if not task.approvals:
                    task.approvals = current.approvals
                if task.result is None:
                    task.result = current.result
                task.revision = current.revision
            self._save_task(task, project_legacy=self.legacy_projection)
            self.selected_task_id = task.task_id
            return True
        except (PermissionError, ValueError, TypeError):
            return False

    def select_current_task(self, task_id=None):
        """Select a task explicitly; fallback selection uses task updated_at, not file mtime."""
        self._sync_policy()
        if task_id is not None:
            task = self.read_task(task_id)
            if task is None:
                raise KeyError(f"Task not found: {task_id}")
            self.selected_task_id = task.task_id
            return task
        if self.selected_task_id:
            task = self.read_task(self.selected_task_id)
            if task is not None:
                return task
        if self.legacy_projection:
            legacy_path = self.authorization_root / "task_plan.json"
            self._authorize(legacy_path, "read")
            legacy = self.task_store.read_legacy_projection()
            if legacy is not None:
                self.selected_task_id = legacy.task_id
                return legacy
        tasks = self.list_tasks(include_completed=True)
        task = max(tasks, key=lambda item: item.updated_at, default=None)
        self.selected_task_id = task.task_id if task else None
        return task

    def read_task(self, task_id):
        self._sync_policy()
        self._authorize(self._target(task_id), "read", task_id)
        return self.task_store.read(task_id)

    def load_task(self, task_id=None):
        if task_id is not None:
            return self.read_task(task_id)
        return self.select_current_task()

    def load_plan(self):
        try:
            task = self.load_task()
            return task.to_legacy() if task else None
        except (OSError, ValueError, TypeError, AttributeError, json.JSONDecodeError, PermissionError):
            return None

    @staticmethod
    def show_plan(plan):
        print("\nTASK PLAN")
        print("=" * 55)
        print("Goal:", plan.get("goal", "(No goal recorded)"))
        for step in plan.get("steps", []):
            print(
                f"{step.get('number', '?')}. [{step.get('status', 'pending')}] "
                f"{step.get('description', '')}"
            )
        print("Plan status:", plan.get("status", "unknown"))
        print("Saved in: task_plan.json (compatibility projection) and data/tasks/")

    def list_tasks(self, include_completed=True):
        self._sync_policy()
        records = self.authorization_root / "data" / "tasks"
        self._authorize(records, "list")
        tasks = self.task_store.list_tasks(include_completed=True)
        for task in tasks:
            self._authorize(self._target(task.task_id), "read", task.task_id)
        if not include_completed:
            tasks = [task for task in tasks if task.status != TaskStatus.COMPLETED]
        return tasks

    def recover_unfinished(self):
        self._sync_policy()
        records = self.authorization_root / "data" / "tasks"
        self._authorize(records, "list")
        tasks = self.task_store.recover_unfinished()
        for task in tasks:
            self._authorize(self._target(task.task_id), "read", task.task_id)
        if self.legacy_projection:
            legacy_path = self.authorization_root / "task_plan.json"
            self._authorize(legacy_path, "read")
            legacy = self.task_store.read_legacy_projection()
            if legacy is not None and legacy.status != TaskStatus.COMPLETED:
                tasks = [item for item in tasks if item.task_id != legacy.task_id]
                tasks.append(legacy)
        return sorted(tasks, key=lambda task: task.updated_at, reverse=True)

    def resume_task(self, task_id):
        self._sync_policy()
        try:
            task = self.read_task(task_id)
            if task is None and self.legacy_projection:
                legacy_path = self.authorization_root / "task_plan.json"
                self._authorize(legacy_path, "read", task_id)
                legacy = self.task_store.read_legacy_projection()
                if legacy is not None and legacy.task_id == task_id:
                    task = legacy
            if task is None:
                return "No saved task found with that id."
            if task.status == TaskStatus.COMPLETED:
                return "That task is already completed and cannot be resumed."
            previous_status = task.status.value
            task.status = TaskStatus.AWAITING_APPROVAL
            task.approvals.append(Approval(
                action="resume_requested",
                scope=f"task:{task.task_id}",
                approved=False,
                details={"previous_status": previous_status},
            ))
            self._save_task(task, project_legacy=self.legacy_projection)
            self.selected_task_id = task.task_id
            self.show_plan(task.to_legacy())
            return "Task prepared for resume. Review the plan, then type approve to run it."
        except (PermissionError, ValueError) as error:
            return f"Task could not be prepared for resume: {error}"

    def record_approval(self, approved=True):
        self._sync_policy()
        task = self.load_task()
        if task is None:
            return False
        task.approvals.append(Approval(
            action="execute_task",
            scope=f"task:{task.task_id}",
            approved=approved,
        ))
        self._save_task(task, project_legacy=self.legacy_projection)
        return True

    def record_result(self, status, summary, evidence=None):
        self._sync_policy()
        task = self.load_task()
        if task is None:
            return False
        task.status = status if isinstance(status, TaskStatus) else TaskStatus(status)
        task.result = TaskResult(
            status=task.status,
            summary=summary,
            evidence=list(evidence or []),
        )
        self._save_task(task, project_legacy=self.legacy_projection)
        return True

    def save_managed_task(self, task, *, request_id=None):
        """Persist orchestration state without touching the legacy projection."""
        return self._save_task(task, project_legacy=False, request_id=request_id)

    def load_managed_task(self, task_id):
        return self.read_task(task_id)

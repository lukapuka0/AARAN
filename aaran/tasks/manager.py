"""Task lifecycle services; the agent supplies model and tool execution."""

import json

from aaran.domain.models import Approval, Task, TaskResult, TaskStatus


class TaskManager:
    def __init__(self, repository, agent=None):
        self.repository = repository
        self.agent = agent
        self.selected_task_id = None

    def _sync_policy(self):
        if self.agent is not None:
            self.repository.permission_manager.mode = self.agent.mode
            self.repository.permission_manager.approved_task = self.agent.approved_task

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
            self.repository.save(task)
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
            self.repository.save(task)
            self.selected_task_id = task.task_id
            return True
        except (PermissionError, ValueError, TypeError):
            return False

    def load_task(self, task_id=None):
        self._sync_policy()
        task_id = task_id or self.selected_task_id
        return self.repository.load(task_id)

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

    def recover_unfinished(self):
        self._sync_policy()
        return self.repository.recover_unfinished()

    def resume_task(self, task_id):
        self._sync_policy()
        try:
            task = self.repository.load(task_id)
            if task is None:
                legacy = self.repository.load()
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
            self.repository.save(task)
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
        self.repository.save(task)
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
        self.repository.save(task)
        return True

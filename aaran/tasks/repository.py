"""Permission-gated JSON persistence with legacy task_plan.json support."""

import json
import os
from pathlib import Path
import re
import tempfile
from datetime import datetime, timezone

from aaran.domain.models import Task, TaskStatus


class TaskRepository:
    def __init__(self, workspace, permission_manager, legacy_filename="task_plan.json"):
        self.workspace = Path(workspace).resolve()
        self.permission_manager = permission_manager
        self.legacy_path = self.workspace / legacy_filename
        self.records_path = self.workspace / "data" / "tasks"

    def _authorize(self, path, operation):
        resolved = Path(path).resolve()
        if not self.permission_manager.is_within(resolved, self.workspace):
            raise PermissionError("Task data paths must remain inside the AARAN workspace.")
        if not self.permission_manager.authorize_path(resolved, self.workspace, operation):
            raise PermissionError(f"Permission denied for task {operation}: {resolved}")

    @staticmethod
    def _safe_id(task_id):
        task_id = str(task_id)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", task_id):
            raise ValueError("Invalid task id.")
        return task_id

    def record_path(self, task_id):
        return self.records_path / (self._safe_id(task_id) + ".json")

    @staticmethod
    def _atomic_write(path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix="." + path.name + ".", suffix=".tmp", delete=False
        )
        temp_path = Path(handle.name)
        try:
            with handle:
                json.dump(payload, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        except Exception:
            # Preserve a failed temporary write for diagnosis/recovery rather
            # than deleting data without passing through deletion approval.
            raise

    def _read_json(self, path):
        self._authorize(path, "read")
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def _load_record(self, path):
        data = self._read_json(path)
        task = Task.from_dict(data)
        if task.task_id != Path(path).stem:
            raise ValueError(f"Task id does not match record filename: {path.name}")
        return task

    def load(self, task_id=None):
        if task_id is not None:
            path = self.record_path(task_id)
            self._authorize(path, "read")
            if not path.is_file():
                return None
            return self._load_record(path)

        self._authorize(self.legacy_path, "read")
        if self.legacy_path.is_file():
            return Task.from_legacy(self._read_json(self.legacy_path))

        self._authorize(self.records_path, "list")
        if not self.records_path.is_dir():
            return None
        candidates = sorted(
            self.records_path.glob("*.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        return self._load_record(candidates[0]) if candidates else None

    def _preserve_legacy(self, replacing_task_id):
        self._authorize(self.legacy_path, "read")
        if not self.legacy_path.is_file():
            return None
        legacy = Task.from_legacy(self._read_json(self.legacy_path))
        if legacy.task_id == replacing_task_id:
            return None
        archive_path = self.record_path(legacy.task_id)
        if archive_path.is_file():
            return None
        return legacy

    def save(self, task, project_legacy=True):
        if not isinstance(task, Task):
            raise TypeError("TaskRepository.save expects a Task.")
        record_path = self.record_path(task.task_id)
        self._authorize(record_path, "write")

        preserved_legacy = self._preserve_legacy(task.task_id) if project_legacy else None
        legacy_needs_write = project_legacy
        if legacy_needs_write:
            self._authorize(self.legacy_path, "write")
        if preserved_legacy is not None:
            self._authorize(self.record_path(preserved_legacy.task_id), "write")

        # Archive the old single-plan contents before replacing its compatibility
        # projection, so a newly created plan cannot discard the previous task.
        if preserved_legacy is not None:
            old_path = self.record_path(preserved_legacy.task_id)
            self._atomic_write(old_path, preserved_legacy.to_dict())
        task.updated_at = datetime.now(timezone.utc).isoformat()
        self._atomic_write(record_path, task.to_dict())
        if project_legacy:
            self._atomic_write(self.legacy_path, task.to_legacy())
        return task

    def update(self, task_id, **changes):
        task = self.load(task_id)
        if task is None:
            raise KeyError(f"Task not found: {task_id}")
        allowed = {"goal", "steps", "status", "approvals", "result", "verification", "metadata"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError("Unsupported task fields: " + ", ".join(sorted(unknown)))
        for key, value in changes.items():
            setattr(task, key, value)
        task.updated_at = datetime.now(timezone.utc).isoformat()
        return self.save(task, project_legacy=True)

    def recover_unfinished(self):
        tasks = {}
        self._authorize(self.records_path, "list")
        if self.records_path.is_dir():
            for path in sorted(self.records_path.glob("*.json")):
                task = self._load_record(path)
                if task.status != TaskStatus.COMPLETED:
                    tasks[task.task_id] = task
        self._authorize(self.legacy_path, "read")
        if self.legacy_path.is_file():
            task = Task.from_legacy(self._read_json(self.legacy_path))
            if task.status != TaskStatus.COMPLETED:
                tasks.setdefault(task.task_id, task)
        return sorted(tasks.values(), key=lambda task: task.updated_at, reverse=True)

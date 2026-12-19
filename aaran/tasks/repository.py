"""Filesystem TaskStore implementation with legacy task_plan.json support."""

import json
import os
from pathlib import Path
import re
import tempfile
from datetime import datetime, timezone
import threading
from contextlib import contextmanager
from hashlib import sha256
from uuid import uuid4

from aaran.domain.models import Task, TaskStatus
from aaran.tasks.store import (
    TaskAlreadyExistsError,
    TaskNotFoundError,
    TaskOutcomeUncertainError,
    TaskPersistenceError,
    TaskRequestConflictError,
    TaskRevisionConflictError,
    TaskWriteReceipt,
)


class ConcurrentTaskUpdateError(RuntimeError):
    """A stale task snapshot was rejected to prevent a lost update."""


class TaskRepository:
    # Locks cover concurrent threads, repository instances, and application processes.
    _locks_guard = threading.Lock()
    _record_locks = {}
    _held_locks = threading.local()

    RECEIPT_LIMIT = 32
    RECEIPT_BYTES_LIMIT = 4_000_000

    def __init__(self, workspace, legacy_filename="task_plan.json"):
        self.workspace = Path(workspace).resolve()
        self.legacy_path = self.workspace / legacy_filename
        self.records_path = self.workspace / "data" / "tasks"
        self.receipts_path = self.workspace / "data" / ".aaran-task-receipts"

    @staticmethod
    def _safe_id(task_id):
        task_id = str(task_id)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", task_id):
            raise ValueError("Invalid task id.")
        return task_id

    def record_path(self, task_id):
        return self.records_path / (self._safe_id(task_id) + ".json")

    def receipt_path(self, task_id):
        return self.receipts_path / (self._safe_id(task_id) + ".json")

    @classmethod
    @contextmanager
    def _lock_for(cls, path):
        key = os.path.normcase(str(Path(path).resolve()))
        with cls._locks_guard:
            thread_lock = cls._record_locks.setdefault(key, threading.RLock())
        with thread_lock:
            held = getattr(cls._held_locks, "keys", set())
            if key in held:
                # save() is called from inside update()/mutate(); the OS byte
                # lock is not re-entrant even though the thread lock is.
                yield
                return
            cls._held_locks.keys = held | {key}
            try:
                # The app normally has one process, but a second CLI instance
                # may share Local App Data. An OS lock closes cross-process races.
                task_path = Path(path)
                lock_root = task_path.parent.parent / ".aaran-task-locks"
                lock_root.mkdir(parents=True, exist_ok=True)
                lock_path = lock_root / (task_path.stem + ".lock")
                workspace_root = task_path.parent.parent.parent.resolve()
                if not lock_root.resolve().is_relative_to(workspace_root):
                    raise PermissionError("Task lock storage escaped the AARAN workspace.")
                if lock_path.is_symlink():
                    raise PermissionError("Task lock file cannot be a symbolic link.")
                with lock_path.open("a+b") as lock_file:
                    lock_file.seek(0, os.SEEK_END)
                    if lock_file.tell() == 0:
                        lock_file.write(b"\0")
                        lock_file.flush()
                    lock_file.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                    try:
                        yield
                    finally:
                        lock_file.seek(0)
                        if os.name == "nt":
                            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                cls._held_locks.keys = held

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
            if not path.is_file():
                return None
            return self._load_record(path)

        if self.legacy_path.is_file():
            return Task.from_legacy(self._read_json(self.legacy_path))

        if not self.records_path.is_dir():
            return None
        candidates = sorted(
            self.records_path.glob("*.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        return self._load_record(candidates[0]) if candidates else None

    def _preserve_legacy(self, replacing_task_id):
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
        request_id = str(uuid4())
        operation = "create" if not self.record_path(task.task_id).is_file() else "update"
        expected = task.revision
        try:
            receipt = self._write_task(
                task, operation=operation, expected_revision=expected,
                request_id=request_id, project_legacy=project_legacy,
            )
        except TaskRevisionConflictError as error:
            raise ConcurrentTaskUpdateError(str(error)) from error
        return receipt.task

    @staticmethod
    def _request_fingerprint(task, operation, expected_revision, project_legacy):
        envelope = {
            "operation": operation,
            "task_id": task.task_id,
            "expected_revision": expected_revision,
            "project_legacy": bool(project_legacy),
            "task": task.to_dict(),
        }
        encoded = json.dumps(envelope, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return sha256(encoded.encode("utf-8")).hexdigest()

    @classmethod
    def _validate_request_id(cls, request_id):
        value = str(request_id)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
            raise ValueError("Invalid task-store request id.")
        return value

    def _read_receipts(self, task_id):
        path = self.receipt_path(task_id)
        if not path.is_file():
            return []
        try:
            receipts = self._read_json(path)
            if not isinstance(receipts, list) or any(not isinstance(item, dict) for item in receipts):
                raise ValueError("Receipt file must contain a list of objects.")
            return receipts
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
            raise TaskPersistenceError("Task request receipts could not be read.") from error

    def _prior_receipt(self, task_id, request_id, fingerprint):
        for receipt in self._read_receipts(task_id):
            if receipt.get("request_id") != request_id:
                continue
            if receipt.get("fingerprint") != fingerprint:
                raise TaskRequestConflictError(
                    "A retained request ID was reused with a different operation or payload."
                )
            try:
                task = Task.from_dict(receipt["outcome_task"])
                return TaskWriteReceipt(
                    request_id=request_id,
                    task_id=task_id,
                    operation=receipt["operation"],
                    revision=int(receipt["revision"]),
                    task=task,
                )
            except (KeyError, TypeError, ValueError) as error:
                raise TaskPersistenceError("A retained task request receipt is malformed.") from error
        return None

    def _write_task(self, task, *, operation, expected_revision, request_id,
                    project_legacy=False, fingerprint=None):
        if not isinstance(task, Task):
            raise TypeError("Task store writes require a Task.")
        self._safe_id(task.task_id)
        request_id = self._validate_request_id(request_id)
        record_path = self.record_path(task.task_id)
        fingerprint = fingerprint or self._request_fingerprint(
            task, operation, expected_revision, project_legacy
        )
        with self._lock_for(record_path):
            prior = self._prior_receipt(task.task_id, request_id, fingerprint)
            if prior is not None:
                return prior

            try:
                current = self._load_record(record_path) if record_path.is_file() else None
            except (OSError, ValueError, TypeError, KeyError) as error:
                raise TaskPersistenceError("The current task record could not be read.") from error

            if operation == "create":
                if current is not None:
                    raise TaskAlreadyExistsError(f"Task {task.task_id!r} already exists.")
                if expected_revision not in (None, 0):
                    raise TaskRevisionConflictError(task.task_id, expected_revision, 0)
            else:
                if current is None:
                    raise TaskNotFoundError(f"Task not found: {task.task_id}")
                if current.revision != expected_revision:
                    if current.revision == expected_revision + 1:
                        raise TaskOutcomeUncertainError(
                            task.task_id, expected_revision, current.revision
                        )
                    raise TaskRevisionConflictError(
                        task.task_id, expected_revision, current.revision
                    )

            try:
                preserved_legacy = self._preserve_legacy(task.task_id) if project_legacy else None
                receipts = self._read_receipts(task.task_id)
            except Exception as error:
                raise TaskPersistenceError("Task compatibility or receipt data could not be read.") from error

            task.revision = (current.revision + 1) if current is not None else 1
            task.updated_at = datetime.now(timezone.utc).isoformat()
            receipt_entry = {
                "request_id": request_id,
                "fingerprint": fingerprint,
                "operation": operation,
                "revision": task.revision,
                "outcome_task": task.to_dict(),
            }
            receipts = [item for item in receipts if item.get("request_id") != request_id]
            receipts.append(receipt_entry)
            while len(receipts) > self.RECEIPT_LIMIT:
                receipts.pop(0)
            while len(json.dumps(receipts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > self.RECEIPT_BYTES_LIMIT:
                if len(receipts) <= 1:
                    raise TaskPersistenceError("The task request receipt exceeds the configured size limit.")
                receipts.pop(0)

            try:
                if preserved_legacy is not None:
                    old_path = self.record_path(preserved_legacy.task_id)
                    if not old_path.is_file():
                        self._atomic_write(old_path, preserved_legacy.to_dict())
                self._atomic_write(record_path, task.to_dict())
                if project_legacy:
                    self._atomic_write(self.legacy_path, task.to_legacy())
            except Exception as error:
                # A record may have reached disk before a later projection or
                # receipt operation fails. Callers must not blindly replay it.
                raise TaskPersistenceError(
                    "Task persistence failed; inspect the stored revision before retrying.",
                    outcome_uncertain=record_path.is_file(),
                ) from error

            try:
                self._atomic_write(self.receipt_path(task.task_id), receipts)
            except Exception as error:
                raise TaskPersistenceError(
                    "The task record committed, but its request receipt could not be persisted.",
                    outcome_uncertain=True,
                ) from error

            return TaskWriteReceipt(
                request_id=request_id,
                task_id=task.task_id,
                operation=operation,
                revision=task.revision,
                task=Task.from_dict(task.to_dict()),
            )

    def create(self, task, *, request_id):
        return self._write_task(
            task, operation="create", expected_revision=0,
            request_id=request_id, project_legacy=False,
        )

    def update(self, task_or_id, *, expected_revision=None, request_id=None, **changes):
        if isinstance(task_or_id, Task):
            if changes:
                raise TypeError("TaskStore.update does not accept field changes.")
            return self._write_task(
                task_or_id, operation="update", expected_revision=expected_revision,
                request_id=request_id, project_legacy=False,
            )
        return self.update_fields(
            task_or_id, expected_revision=expected_revision,
            request_id=request_id, **changes,
        )

    def read(self, task_id):
        self._safe_id(task_id)
        try:
            return self.load(task_id)
        except (OSError, json.JSONDecodeError, TypeError, KeyError, ValueError) as error:
            raise TaskPersistenceError("Task record could not be read or decoded.") from error

    def save_legacy_projection(self, task, *, request_id):
        exists = self.record_path(task.task_id).is_file()
        operation = "update" if exists else "create"
        return self._write_task(
            task, operation=operation,
            expected_revision=task.revision if exists else 0,
            request_id=request_id, project_legacy=True,
        )

    def read_legacy_projection(self):
        if not self.legacy_path.is_file():
            return None
        return Task.from_legacy(self._read_json(self.legacy_path))

    def update_fields(self, task_id, *, expected_revision=None, request_id=None, **changes):
        path = self.record_path(task_id)
        request_id = request_id or str(uuid4())
        with self._lock_for(path):
            task = self.load(task_id)
            if task is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            expected_revision = task.revision if expected_revision is None else expected_revision
            if task.revision != expected_revision:
                raise TaskRevisionConflictError(task_id, expected_revision, task.revision)
            allowed = {
                "goal", "steps", "status", "approvals", "result", "verification",
                "metadata", "context", "progress", "artifacts", "handoffs", "agent_runs",
            }
            unknown = set(changes) - allowed
            if unknown:
                raise ValueError("Unsupported task fields: " + ", ".join(sorted(unknown)))
            for key, value in changes.items():
                setattr(task, key, value)
            return self._write_task(
                task, operation="update", expected_revision=expected_revision,
                request_id=request_id, project_legacy=True,
            ).task

    def mutate(self, task_id, mutator, project_legacy=False):
        """Apply one read/modify/write transaction under the task's lock."""
        if not callable(mutator):
            raise TypeError("Task mutation must be callable.")
        path = self.record_path(task_id)
        with self._lock_for(path):
            task = self.load(task_id)
            if task is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            replacement = mutator(task)
            if replacement is not None:
                task = replacement
            return self._write_task(
                task, operation="update", expected_revision=task.revision,
                request_id=str(uuid4()), project_legacy=project_legacy,
            ).task

    def list_tasks(self, include_completed=True):
        """List AARAN records ordered by their domain update timestamps."""
        try:
            tasks = []
            if self.records_path.is_dir():
                for path in sorted(self.records_path.glob("*.json")):
                    task = self._load_record(path)
                    if include_completed or task.status != TaskStatus.COMPLETED:
                        tasks.append(task)
            return sorted(tasks, key=lambda task: task.updated_at, reverse=True)
        except (OSError, json.JSONDecodeError, TypeError, KeyError, ValueError) as error:
            raise TaskPersistenceError("Task records could not be listed or decoded.") from error

    def recover_unfinished(self):
        try:
            tasks = {}
            if self.records_path.is_dir():
                for path in sorted(self.records_path.glob("*.json")):
                    task = self._load_record(path)
                    if task.status != TaskStatus.COMPLETED:
                        tasks[task.task_id] = task
            if self.legacy_path.is_file():
                task = Task.from_legacy(self._read_json(self.legacy_path))
                if task.status != TaskStatus.COMPLETED:
                    tasks.setdefault(task.task_id, task)
            return sorted(tasks.values(), key=lambda task: task.updated_at, reverse=True)
        except (OSError, json.JSONDecodeError, TypeError, KeyError, ValueError) as error:
            raise TaskPersistenceError("Unfinished tasks could not be recovered.") from error

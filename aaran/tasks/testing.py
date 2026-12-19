"""Test-only TaskStore implementation for backend conformance suites."""

from copy import deepcopy
from hashlib import sha256
import json
import threading

from aaran.domain.models import Task, TaskStatus
from aaran.tasks.store import (
    TaskAlreadyExistsError,
    TaskOutcomeUncertainError,
    TaskOutcomeUncertainError,
    TaskRequestConflictError,
    TaskRevisionConflictError,
    TaskNotFoundError,
    TaskPersistenceError,
    TaskStoreUnavailableError,
    TaskWriteReceipt,
)
from aaran.tasks.broker_protocol import (
    BrokerOperation, BrokerRequest, BrokerResponse,
)


class FakeTaskStore:
    """In-memory store with revisions and bounded idempotency receipts."""

    RECEIPT_LIMIT = 32

    def __init__(self):
        self._records = {}
        self._receipts = {}
        self._lock = threading.RLock()

    @staticmethod
    def _fingerprint(task, operation, expected_revision):
        payload = json.dumps(
            task.to_dict(), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        return sha256(
            f"{operation}:{task.task_id}:{expected_revision}:{payload}".encode("utf-8")
        ).hexdigest()

    def _write(self, task, operation, expected_revision, request_id):
        fingerprint = self._fingerprint(task, operation, expected_revision)
        key = (task.task_id, str(request_id))
        with self._lock:
            receipt = self._receipts.get(task.task_id, {}).get(str(request_id))
            if receipt:
                if receipt["fingerprint"] != fingerprint:
                    raise TaskRequestConflictError("Request ID was reused with a different payload.")
                outcome = Task.from_dict(deepcopy(receipt["task"]))
                return TaskWriteReceipt(str(request_id), task.task_id, operation, outcome.revision, outcome)
            current = self._records.get(task.task_id)
            if operation == "create":
                if current is not None:
                    raise TaskAlreadyExistsError(f"Task {task.task_id!r} already exists.")
                if expected_revision not in (0, None):
                    raise TaskRevisionConflictError(task.task_id, expected_revision, 0)
            else:
                if current is None:
                    raise KeyError(task.task_id)
                if current.revision != expected_revision:
                    if current.revision == expected_revision + 1:
                        raise TaskOutcomeUncertainError(task.task_id, expected_revision, current.revision)
                    raise TaskRevisionConflictError(task.task_id, expected_revision, current.revision)
            result = Task.from_dict(task.to_dict())
            result.revision = (current.revision + 1) if current else 1
            self._records[task.task_id] = Task.from_dict(result.to_dict())
            task.revision = result.revision
            self._receipts.setdefault(task.task_id, {})[str(request_id)] = {
                "fingerprint": fingerprint, "task": deepcopy(result.to_dict())
            }
            entries = self._receipts[task.task_id]
            while len(entries) > self.RECEIPT_LIMIT:
                entries.pop(next(iter(entries)))
            return TaskWriteReceipt(str(request_id), task.task_id, operation, result.revision, result)

    def create(self, task, *, request_id):
        return self._write(task, "create", 0, request_id)

    def update(self, task, *, expected_revision, request_id):
        return self._write(task, "update", expected_revision, request_id)

    def update_task(self, task, *, expected_revision, request_id):
        """Alias retained for early conformance-test fixtures."""
        return self.update(task, expected_revision=expected_revision, request_id=request_id)

    def read(self, task_id):
        with self._lock:
            task = self._records.get(str(task_id))
            return Task.from_dict(deepcopy(task.to_dict())) if task else None

    def list_tasks(self, include_completed=True):
        with self._lock:
            tasks = [Task.from_dict(deepcopy(item.to_dict())) for item in self._records.values()]
        if not include_completed:
            tasks = [task for task in tasks if task.status != TaskStatus.COMPLETED]
        return sorted(tasks, key=lambda item: item.updated_at, reverse=True)

    def recover_unfinished(self):
        return [task for task in self.list_tasks() if task.status != TaskStatus.COMPLETED]


class FakeBrokerTransport:
    """In-process fake protocol peer; never creates a pipe or touches disk."""

    def __init__(self, store=None, *, authenticated=True):
        self.store = store or FakeTaskStore()
        self.authenticated = authenticated
        self.calls = []

    def exchange(self, payload, *, timeout):
        self.calls.append((payload, timeout))
        request = BrokerRequest.from_bytes(payload)
        if not self.authenticated:
            return BrokerResponse(
                request.request_id,
                error={"code": "AUTHENTICATION_FAILED", "message": "Rejected client."},
            ).to_bytes()
        details = {}
        try:
            operation = request.operation
            if operation == BrokerOperation.CREATE:
                receipt = self.store.create(request.task, request_id=request.request_id)
                result = {"task": receipt.task.to_dict()}
            elif operation == BrokerOperation.READ:
                task = self.store.read(request.task_id)
                result = task.to_dict() if task else None
            elif operation == BrokerOperation.UPDATE:
                receipt = self.store.update(
                    request.task,
                    expected_revision=request.expected_revision,
                    request_id=request.request_id,
                )
                result = {"task": receipt.task.to_dict()}
            elif operation == BrokerOperation.LIST:
                tasks = self.store.list_tasks(include_completed=request.include_completed)
                result = [task.to_dict() for task in tasks]
            else:  # Defensive: BrokerRequest validation rejects this first.
                return BrokerResponse(
                    request.request_id,
                    error={"code": "MALFORMED_REQUEST", "message": "Unsupported operation."},
                ).to_bytes()
            return BrokerResponse(request.request_id, result=result).to_bytes()
        except TaskRequestConflictError as error:
            code = "REQUEST_CONFLICT"
            failure = error
        except TaskOutcomeUncertainError as error:
            code = "OUTCOME_UNCERTAIN"
            failure = error
            details = {
                "expected_revision": error.expected_revision,
                "current_revision": error.current_revision,
            }
        except TaskRevisionConflictError as error:
            code = "REVISION_CONFLICT"
            failure = error
            details = {
                "expected_revision": error.expected_revision,
                "current_revision": error.current_revision,
            }
        except (TaskNotFoundError, KeyError) as error:
            code = "NOT_FOUND"
            failure = error
        except TaskAlreadyExistsError as error:
            code = "ALREADY_EXISTS"
            failure = error
        except TaskStoreUnavailableError as error:
            code = "UNAVAILABLE"
            failure = error
        except TaskPersistenceError as error:
            code = "OUTCOME_UNCERTAIN" if error.outcome_uncertain else "PERSISTENCE"
            failure = error
        except Exception as error:
            code = "PERSISTENCE"
            failure = error
        # Error text is bounded and excludes exception reprs/tracebacks.
        message = str(failure)[:500]
        return BrokerResponse(
            request.request_id,
            error={"code": code, "message": message or code, **details},
        ).to_bytes()


"""Domain-level task storage contract and typed storage failures."""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from aaran.domain.models import Task


class TaskStoreError(RuntimeError):
    """Base class for task-store failures."""


class TaskNotFoundError(TaskStoreError, KeyError):
    """A requested persisted task does not exist."""


class TaskAlreadyExistsError(TaskStoreError):
    """A create operation conflicts with an existing task identity."""


class TaskRevisionConflictError(TaskStoreError):
    """A task update used a stale revision and was not committed."""

    def __init__(self, task_id, expected_revision, current_revision, *, outcome_uncertain=False):
        self.task_id = task_id
        self.expected_revision = expected_revision
        self.current_revision = current_revision
        self.outcome_uncertain = bool(outcome_uncertain)
        suffix = " The prior operation outcome is uncertain." if outcome_uncertain else ""
        super().__init__(
            f"Task {task_id!r} has revision {current_revision}; "
            f"the update expected revision {expected_revision}.{suffix}"
        )


class TaskRequestConflictError(TaskStoreError):
    """A request ID was reused for a different operation or payload."""


class TaskOutcomeUncertainError(TaskRevisionConflictError):
    """A prior operation may have committed, but its receipt is unavailable."""

    def __init__(self, task_id, expected_revision, current_revision):
        super().__init__(
            task_id, expected_revision, current_revision,
            outcome_uncertain=True,
        )


class TaskPersistenceError(TaskStoreError):
    """A task-store operation failed while reading or persisting data."""

    def __init__(self, message, *, outcome_uncertain=False):
        super().__init__(message)
        self.outcome_uncertain = bool(outcome_uncertain)


class TaskStoreUnavailableError(TaskStoreError):
    """The configured store could not be reached (used by remote backends)."""


@dataclass(frozen=True)
class TaskWriteReceipt:
    """The durable result of one create/update request."""

    request_id: str
    task_id: str
    operation: str
    revision: int
    task: Task


@runtime_checkable
class TaskStore(Protocol):
    """Task-domain operations required by AARAN's trusted task services.

    PermissionManager is intentionally absent. Implementations store data;
    trusted application services authorize operations before calling the store.
    """

    def create(self, task: Task, *, request_id: str) -> TaskWriteReceipt: ...

    def read(self, task_id: str) -> Task | None: ...

    def update(
        self, task: Task, *, expected_revision: int, request_id: str
    ) -> TaskWriteReceipt: ...

    def list_tasks(self, include_completed: bool = True) -> list[Task]: ...

    def recover_unfinished(self) -> list[Task]: ...


@runtime_checkable
class LegacyTaskProjectionStore(Protocol):
    """Optional project-workspace compatibility surface; never used remotely."""

    def save_legacy_projection(self, task: Task, *, request_id: str) -> TaskWriteReceipt: ...

    def read_legacy_projection(self) -> Task | None: ...

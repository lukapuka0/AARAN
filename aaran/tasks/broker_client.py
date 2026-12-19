"""TaskStore-compatible client for the future authenticated broker transport.

The transport is injected. This module intentionally contains no named-pipe
creation, Windows identity manipulation, filesystem path API, or approvals.
"""

from typing import Protocol
from uuid import uuid4

from aaran.domain.models import Task, TaskStatus
from aaran.tasks.broker_protocol import (
    BrokerOperation, BrokerProtocolError, BrokerRequest, BrokerResponse,
    UnsupportedBrokerVersionError, task_from_wire, validate_request_id,
    validate_task_id,
)
from aaran.tasks.store import (
    TaskAlreadyExistsError, TaskNotFoundError, TaskPersistenceError,
    TaskRequestConflictError, TaskRevisionConflictError,
    TaskStoreError, TaskStoreUnavailableError, TaskWriteReceipt,
)


class BrokerTransport(Protocol):
    """One bounded request/response exchange; implementations authenticate peers."""

    def exchange(self, payload: bytes, *, timeout: float) -> bytes: ...


class BrokerAuthenticationError(TaskStoreError):
    """The broker rejected the authenticated client identity."""


class BrokerMalformedRequestError(TaskStoreError):
    """The local request cannot be represented by the broker protocol."""


class BrokerTimeoutError(TaskStoreUnavailableError):
    """A read-only request timed out before a response arrived."""


class BrokerOutcomeUncertainError(TaskPersistenceError):
    """A mutation may have committed, but its response was not received."""

    def __init__(self, request_id, task_id, message):
        self.request_id = request_id
        self.task_id = task_id
        super().__init__(message, outcome_uncertain=True)


class BrokerProtocolResponseError(TaskStoreError):
    """The broker response was malformed or did not correlate to the request."""


class TaskStoreBrokerClient:
    """Remote TaskStore adapter. Mutations are never automatically retried."""

    def __init__(self, transport: BrokerTransport, *, timeout=10.0):
        if transport is None:
            raise ValueError("A broker transport is required.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("timeout must be positive.")
        self._transport = transport
        self._timeout = float(timeout)

    def _call(self, request, *, mutation=False, task_id=None):
        try:
            payload = request.to_bytes()
        except UnsupportedBrokerVersionError:
            raise
        except BrokerProtocolError as error:
            raise BrokerMalformedRequestError(str(error)) from error
        try:
            raw_response = self._transport.exchange(payload, timeout=self._timeout)
        except TimeoutError:
            if mutation:
                raise BrokerOutcomeUncertainError(
                    request.request_id, task_id,
                    "Broker timed out after a mutation was sent; inspect by request ID before deciding what to do.",
                ) from None
            raise BrokerTimeoutError("Broker request timed out.") from None
        except (ConnectionError, OSError, EOFError) as error:
            if mutation:
                raise BrokerOutcomeUncertainError(
                    request.request_id, task_id,
                    "Broker disconnected after a mutation was sent; inspect by request ID before deciding what to do.",
                ) from error
            raise TaskStoreUnavailableError("TaskState broker is unavailable.") from error
        try:
            response = BrokerResponse.from_bytes(
                raw_response, expected_request_id=request.request_id
            )
        except BrokerProtocolError as error:
            if mutation:
                raise BrokerOutcomeUncertainError(
                    request.request_id, task_id,
                    "Broker returned an invalid or uncorrelated response after a mutation; outcome is uncertain.",
                ) from error
            raise BrokerProtocolResponseError(str(error)) from error
        if response.error:
            self._raise_remote_error(response.error, request, task_id)
        return response.result

    @staticmethod
    def _raise_remote_error(error, request, task_id):
        code, message = error["code"], error["message"]
        if code == "AUTHENTICATION_FAILED":
            raise BrokerAuthenticationError("Broker authentication failed.")
        if code == "MALFORMED_REQUEST":
            raise BrokerMalformedRequestError("Broker rejected a malformed request.")
        if code == "UNSUPPORTED_VERSION":
            raise UnsupportedBrokerVersionError("Broker protocol versions are incompatible.")
        if code == "UNAVAILABLE":
            raise TaskStoreUnavailableError("TaskState broker is unavailable.")
        if code == "NOT_FOUND":
            raise TaskNotFoundError(message)
        if code == "ALREADY_EXISTS":
            raise TaskAlreadyExistsError(message)
        if code == "REQUEST_CONFLICT":
            raise TaskRequestConflictError(message)
        if code == "REVISION_CONFLICT":
            raise TaskRevisionConflictError(
                task_id, request.expected_revision, error.get("current_revision")
            )
        if code == "OUTCOME_UNCERTAIN":
            raise BrokerOutcomeUncertainError(request.request_id, task_id, message)
        if code == "PERSISTENCE":
            raise TaskPersistenceError(message)
        raise TaskStoreError("Broker returned an unrecognised error.")

    def create(self, task: Task, *, request_id: str) -> TaskWriteReceipt:
        try:
            request_id = validate_request_id(request_id)
            task_id = validate_task_id(task.task_id)
        except BrokerProtocolError as error:
            raise BrokerMalformedRequestError(str(error)) from error
        result = self._call(
            BrokerRequest(request_id, BrokerOperation.CREATE, task=task),
            mutation=True, task_id=task_id,
        )
        try:
            return self._receipt(result, request_id, task_id, "create")
        except (BrokerProtocolResponseError, BrokerProtocolError) as error:
            raise BrokerOutcomeUncertainError(
                request_id, task_id,
                "Broker returned an invalid create receipt after the mutation; outcome is uncertain.",
            ) from error

    def read(self, task_id: str) -> Task | None:
        try:
            task_id = validate_task_id(task_id)
        except BrokerProtocolError as error:
            raise BrokerMalformedRequestError(str(error)) from error
        # Reads are idempotent; deriving the correlation ID avoids hidden state.
        request_id = "read-" + uuid4().hex
        result = self._call(BrokerRequest(request_id, BrokerOperation.READ, task_id=task_id))
        if result is None:
            return None
        task = task_from_wire(result)
        if task.task_id != task_id:
            raise BrokerProtocolResponseError("Broker returned a different task identity.")
        return task

    def update(self, task: Task, *, expected_revision: int, request_id: str) -> TaskWriteReceipt:
        try:
            request_id = validate_request_id(request_id)
            task_id = validate_task_id(task.task_id)
        except BrokerProtocolError as error:
            raise BrokerMalformedRequestError(str(error)) from error
        result = self._call(
            BrokerRequest(
                request_id, BrokerOperation.UPDATE, task=task,
                expected_revision=expected_revision,
            ),
            mutation=True, task_id=task_id,
        )
        try:
            return self._receipt(result, request_id, task_id, "update")
        except (BrokerProtocolResponseError, BrokerProtocolError) as error:
            raise BrokerOutcomeUncertainError(
                request_id, task_id,
                "Broker returned an invalid update receipt after the mutation; outcome is uncertain.",
            ) from error

    def list_tasks(self, include_completed=True) -> list[Task]:
        if type(include_completed) is not bool:
            raise BrokerMalformedRequestError("include_completed must be a boolean.")
        result = self._call(BrokerRequest(
            "list-" + uuid4().hex,
            BrokerOperation.LIST,
            include_completed=include_completed,
        ))
        if not isinstance(result, list):
            raise BrokerProtocolResponseError("Broker list response must be an array.")
        tasks = [task_from_wire(item) for item in result]
        ids = [task.task_id for task in tasks]
        if len(ids) != len(set(ids)):
            raise BrokerProtocolResponseError("Broker returned duplicate task identities.")
        if not include_completed:
            tasks = [task for task in tasks if task.status != TaskStatus.COMPLETED]
        return sorted(tasks, key=lambda item: item.updated_at, reverse=True)

    def recover_unfinished(self) -> list[Task]:
        return [task for task in self.list_tasks() if task.status != TaskStatus.COMPLETED]

    @staticmethod
    def _receipt(result, request_id, task_id, operation):
        if not isinstance(result, dict) or set(result) != {"task"}:
            raise BrokerProtocolResponseError("Broker mutation response has an invalid shape.")
        try:
            task = task_from_wire(result["task"])
        except BrokerProtocolError as error:
            raise BrokerProtocolResponseError("Broker mutation returned an invalid task payload.") from error
        if task.task_id != task_id or type(task.revision) is not int or task.revision < 1:
            raise BrokerProtocolResponseError("Broker mutation response has invalid task identity or revision.")
        return TaskWriteReceipt(request_id, task_id, operation, task.revision, task)

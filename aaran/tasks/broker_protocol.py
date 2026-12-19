"""Versioned, path-free wire protocol for a future TaskState broker.

This module only encodes and validates messages. It does not open pipes,
authenticate Windows identities, or perform filesystem operations.
"""

from dataclasses import dataclass
from enum import Enum
import json
import re
from typing import Any

from aaran.domain.models import Task


PROTOCOL_MAJOR = 1
PROTOCOL_MINOR = 0
MAX_MESSAGE_BYTES = 1_048_576
MAX_TASK_BYTES = 900_000
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


class BrokerProtocolError(ValueError):
    """A message is malformed or violates the protocol schema."""


class UnsupportedBrokerVersionError(BrokerProtocolError):
    """The peer speaks an unsupported protocol version."""


class BrokerOperation(str, Enum):
    CREATE = "create_task"
    READ = "read_task"
    UPDATE = "update_task"
    LIST = "list_tasks"


def validate_task_id(value: Any) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise BrokerProtocolError("Invalid task ID.")
    return value


def validate_request_id(value: Any) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise BrokerProtocolError("Invalid request ID.")
    return value


def _strict_loads(data: bytes | str, *, maximum=MAX_MESSAGE_BYTES):
    if isinstance(data, bytes):
        if len(data) > maximum:
            raise BrokerProtocolError("Message exceeds the configured size limit.")
        try:
            text = data.decode("utf-8", errors="strict")
        except UnicodeDecodeError as error:
            raise BrokerProtocolError("Message is not valid UTF-8.") from error
    elif isinstance(data, str):
        try:
            encoded = data.encode("utf-8", errors="strict")
        except UnicodeEncodeError as error:
            raise BrokerProtocolError("Message contains invalid Unicode.") from error
        if len(encoded) > maximum:
            raise BrokerProtocolError("Message exceeds the configured size limit.")
        text = data
    else:
        raise BrokerProtocolError("Message must be UTF-8 JSON bytes or text.")

    def reject_constant(value):
        raise BrokerProtocolError(f"Non-finite JSON number is not allowed: {value}.")

    try:
        value = json.loads(text, parse_constant=reject_constant)
    except (json.JSONDecodeError, RecursionError) as error:
        raise BrokerProtocolError("Message contains malformed JSON.") from error
    if not isinstance(value, dict):
        raise BrokerProtocolError("Message must be a JSON object.")
    return value


def _encode(value):
    try:
        raw = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8", errors="strict")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as error:
        raise BrokerProtocolError("Message cannot be encoded as protocol JSON.") from error
    if len(raw) > MAX_MESSAGE_BYTES:
        raise BrokerProtocolError("Message exceeds the configured size limit.")
    return raw


@dataclass(frozen=True)
class BrokerRequest:
    request_id: str
    operation: BrokerOperation
    task_id: str | None = None
    task: Task | None = None
    expected_revision: int | None = None
    include_completed: bool | None = None
    major: int = PROTOCOL_MAJOR
    minor: int = PROTOCOL_MINOR

    def validate(self):
        if (
            type(self.major) is not int or self.major != PROTOCOL_MAJOR
            or type(self.minor) is not int
            or not 0 <= self.minor <= PROTOCOL_MINOR
        ):
            raise UnsupportedBrokerVersionError(
                f"Unsupported protocol version {self.major}.{self.minor}."
            )
        validate_request_id(self.request_id)
        try:
            operation = BrokerOperation(self.operation)
        except (TypeError, ValueError) as error:
            raise BrokerProtocolError("Unsupported broker operation.") from error
        fields = (self.task_id, self.task, self.expected_revision, self.include_completed)
        if operation == BrokerOperation.CREATE:
            if self.task_id is not None or self.task is None or self.expected_revision is not None or self.include_completed is not None:
                raise BrokerProtocolError("Create request has an invalid field set.")
            task = self.task
            task_id = validate_task_id(task.task_id)
            if type(task.revision) is not int or task.revision not in (0, 1):
                raise BrokerProtocolError("Create task revision must be zero or one.")
            _validate_task_payload(task)
        elif operation == BrokerOperation.READ:
            if self.task is not None or self.expected_revision is not None or self.include_completed is not None:
                raise BrokerProtocolError("Read request has an invalid field set.")
            validate_task_id(self.task_id)
        elif operation == BrokerOperation.UPDATE:
            if self.task_id is not None or self.task is None or self.include_completed is not None:
                raise BrokerProtocolError("Update request has an invalid field set.")
            validate_task_id(self.task.task_id)
            if type(self.expected_revision) is not int or self.expected_revision < 1:
                raise BrokerProtocolError("Expected revision must be a positive integer.")
            if type(self.task.revision) is not int or self.task.revision != self.expected_revision:
                raise BrokerProtocolError("Task revision must match expected revision.")
            _validate_task_payload(self.task)
        elif operation == BrokerOperation.LIST:
            if any(item is not None for item in fields[:3]) or type(self.include_completed) is not bool:
                raise BrokerProtocolError("List request has an invalid field set.")
        return self

    def to_bytes(self):
        self.validate()
        body = {
            "version": {"major": self.major, "minor": self.minor},
            "request_id": self.request_id,
            "operation": BrokerOperation(self.operation).value,
        }
        operation = BrokerOperation(self.operation)
        if operation == BrokerOperation.CREATE:
            body["task"] = self.task.to_dict()
        elif operation == BrokerOperation.READ:
            body["task_id"] = self.task_id
        elif operation == BrokerOperation.UPDATE:
            body["task"] = self.task.to_dict()
            body["expected_revision"] = self.expected_revision
        elif operation == BrokerOperation.LIST:
            body["include_completed"] = self.include_completed
        payload = _encode(body)
        if operation in (BrokerOperation.CREATE, BrokerOperation.UPDATE):
            task_bytes = _encode(self.task.to_dict())
            if len(task_bytes) > MAX_TASK_BYTES:
                raise BrokerProtocolError("Task payload exceeds the configured size limit.")
        return payload

    @classmethod
    def from_bytes(cls, payload):
        body = _strict_loads(payload)
        if not {"version", "request_id", "operation"}.issubset(body):
            raise BrokerProtocolError("Request is missing required fields.")
        version = body.get("version")
        if not isinstance(version, dict) or set(version) != {"major", "minor"}:
            raise BrokerProtocolError("Invalid protocol version field.")
        major, minor = version["major"], version["minor"]
        if type(major) is not int or type(minor) is not int or major != PROTOCOL_MAJOR or minor < 0 or minor > PROTOCOL_MINOR:
            raise UnsupportedBrokerVersionError("Unsupported protocol version.")
        try:
            operation = BrokerOperation(body["operation"])
        except (KeyError, TypeError, ValueError) as error:
            raise BrokerProtocolError("Unsupported broker operation.") from error
        required = {
            BrokerOperation.CREATE: {"version", "request_id", "operation", "task"},
            BrokerOperation.READ: {"version", "request_id", "operation", "task_id"},
            BrokerOperation.UPDATE: {"version", "request_id", "operation", "task", "expected_revision"},
            BrokerOperation.LIST: {"version", "request_id", "operation", "include_completed"},
        }[operation]
        if set(body) != required:
            raise BrokerProtocolError("Request has missing or unsupported fields.")
        task = None
        if operation in (BrokerOperation.CREATE, BrokerOperation.UPDATE):
            if not isinstance(body["task"], dict):
                raise BrokerProtocolError("Task payload must be an object.")
            if len(_encode(body["task"])) > MAX_TASK_BYTES:
                raise BrokerProtocolError("Task payload exceeds the configured size limit.")
            task = _task_from_payload(body["task"])
        request = cls(
            request_id=body["request_id"], operation=operation,
            task_id=body.get("task_id"), task=task,
            expected_revision=body.get("expected_revision"),
            include_completed=body.get("include_completed"),
            major=major, minor=minor,
        )
        return request.validate()


@dataclass(frozen=True)
class BrokerResponse:
    request_id: str
    result: Any = None
    error: dict[str, Any] | None = None
    major: int = PROTOCOL_MAJOR
    minor: int = PROTOCOL_MINOR

    def to_bytes(self):
        if self.major != PROTOCOL_MAJOR or type(self.minor) is not int or self.minor < 0:
            raise UnsupportedBrokerVersionError("Unsupported response version.")
        validate_request_id(self.request_id)
        if self.error is not None and self.result is not None:
            raise BrokerProtocolError("Error response cannot also carry a result.")
        body = {"version": {"major": self.major, "minor": self.minor}, "request_id": self.request_id}
        if self.error is not None:
            allowed = {"code", "message", "expected_revision", "current_revision"}
            if not {"code", "message"}.issubset(self.error) or not set(self.error).issubset(allowed):
                raise BrokerProtocolError("Invalid error response.")
            if not isinstance(self.error["code"], str) or not isinstance(self.error["message"], str):
                raise BrokerProtocolError("Invalid error response values.")
            for key in ("expected_revision", "current_revision"):
                if key in self.error and (type(self.error[key]) is not int or self.error[key] < 0):
                    raise BrokerProtocolError("Invalid revision conflict details.")
            if len(self.error["message"]) > 2000:
                raise BrokerProtocolError("Error message exceeds the configured limit.")
            body["error"] = self.error
        else:
            body["result"] = self.result
        return _encode(body)

    @classmethod
    def from_bytes(cls, payload, *, expected_request_id=None):
        body = _strict_loads(payload)
        if set(body) not in (
            {"version", "request_id", "result"},
            {"version", "request_id", "error"},
        ):
            raise BrokerProtocolError("Response has missing or unsupported fields.")
        version = body["version"]
        if not isinstance(version, dict) or set(version) != {"major", "minor"}:
            raise BrokerProtocolError("Invalid response version.")
        major, minor = version["major"], version["minor"]
        if type(major) is not int or type(minor) is not int or major != PROTOCOL_MAJOR or not 0 <= minor <= PROTOCOL_MINOR:
            raise UnsupportedBrokerVersionError("Unsupported response version.")
        request_id = validate_request_id(body["request_id"])
        if expected_request_id is not None and request_id != expected_request_id:
            raise BrokerProtocolError("Response request ID does not match the request.")
        error = body.get("error")
        if error is not None:
            allowed = {"code", "message", "expected_revision", "current_revision"}
            if not isinstance(error, dict) or not {"code", "message"}.issubset(error) or not set(error).issubset(allowed):
                raise BrokerProtocolError("Invalid error response.")
            if not all(isinstance(error[key], str) for key in ("code", "message")) or len(error["message"]) > 2000:
                raise BrokerProtocolError("Invalid error response values.")
            for key in ("expected_revision", "current_revision"):
                if key in error and (type(error[key]) is not int or error[key] < 0):
                    raise BrokerProtocolError("Invalid revision conflict details.")
        return cls(request_id, body.get("result"), error, major, minor)


def _validate_task_payload(task):
    try:
        encoded = _encode(task.to_dict())
    except AttributeError as error:
        raise BrokerProtocolError("Task payload is invalid.") from error
    if len(encoded) > MAX_TASK_BYTES:
        raise BrokerProtocolError("Task payload exceeds the configured size limit.")


def _task_from_payload(data):
    try:
        task = Task.from_dict(data)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BrokerProtocolError("Task payload does not match the task schema.") from error
    if validate_task_id(task.task_id) != data.get("task_id"):
        raise BrokerProtocolError("Task ID is invalid.")
    _validate_task_payload(task)
    return task


def task_to_wire(task):
    return task.to_dict()


def task_from_wire(data):
    if not isinstance(data, dict):
        raise BrokerProtocolError("Task response must be an object.")
    return _task_from_payload(data)

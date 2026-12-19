"""Provider-independent contracts for coding and autonomous agents."""

from dataclasses import dataclass, field
from typing import Any, Mapping


class AgentError(RuntimeError):
    """Base error for agent adapter operations."""


class UnsupportedAgentOperationError(AgentError):
    """Raised when an adapter does not support a requested operation."""


class AgentTimeoutError(AgentError):
    """Raised when an adapter reports that its own operation timed out."""


class AgentRegistrationError(AgentError):
    """Raised when an agent adapter cannot be registered or created."""


@dataclass(frozen=True)
class AgentCapabilities:
    """Operations supported by an adapter and namespaced native extensions."""

    operations: frozenset[str]
    extensions: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    data_boundary: str = "remote"
    task_capabilities: frozenset[str] = frozenset()

    def __post_init__(self):
        operations = frozenset(self.operations)
        task_capabilities = frozenset(self.task_capabilities)
        if any(not isinstance(item, str) or not item.strip() for item in operations):
            raise ValueError("Agent operation names must be non-empty strings.")
        if not isinstance(self.extensions, Mapping):
            raise ValueError("Agent extensions must be a namespace mapping.")
        if self.data_boundary not in {"local", "remote"}:
            raise ValueError("Agent data boundary must be 'local' or 'remote'.")
        if any(not isinstance(item, str) or not item.strip() for item in task_capabilities):
            raise ValueError("Task capability names must be non-empty strings.")
        for namespace, values in self.extensions.items():
            if not isinstance(namespace, str) or not namespace.strip() or "." in namespace:
                raise ValueError("Agent extension namespaces must be non-empty names.")
            if not isinstance(values, Mapping):
                raise ValueError("Each agent extension must be a mapping.")
        object.__setattr__(self, "operations", operations)
        object.__setattr__(self, "task_capabilities", task_capabilities)

    def supports(self, operation):
        return operation in self.operations


@dataclass(frozen=True)
class AgentTaskRequest:
    """AARAN-owned task input passed to an agent adapter."""

    goal: str
    task_id: str | None = None
    context: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    timeout_seconds: float | None = None

    def __post_init__(self):
        if not isinstance(self.goal, str) or not self.goal.strip():
            raise ValueError("Agent task goal must be a non-empty string.")
        if self.task_id is not None and (not isinstance(self.task_id, str) or not self.task_id.strip()):
            raise ValueError("AARAN task id must be a non-empty string when provided.")
        if not isinstance(self.context, Mapping) or not isinstance(self.metadata, Mapping):
            raise ValueError("Agent task context and metadata must be mappings.")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise ValueError("Agent task timeout must be a positive number of seconds.")


@dataclass(frozen=True)
class AgentProgress:
    """A normalized progress notification; native payload remains available."""

    task_id: str
    event_type: str
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentArtifact:
    """A result artifact descriptor; it does not grant file access."""

    name: str
    kind: str
    path: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentResult:
    """Provider-neutral summary of an AARAN-persisted agent task."""

    task_id: str
    status: str
    summary: str
    evidence: tuple[Mapping[str, Any], ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


class AgentAdapter:
    """Base contract implemented by each separately registered agent."""

    agent_id = None
    capabilities = AgentCapabilities(frozenset())

    def submit_task(self, request: AgentTaskRequest, on_progress=None):
        raise NotImplementedError

    def get_result(self, task_id: str) -> AgentResult:
        raise NotImplementedError

    def get_artifacts(self, task_id: str) -> tuple[AgentArtifact, ...]:
        raise NotImplementedError

    def cancel(self, task_id: str):
        raise UnsupportedAgentOperationError(f"Agent {self.agent_id!r} does not support cancellation.")

    def resume(self, task_id: str):
        raise UnsupportedAgentOperationError(f"Agent {self.agent_id!r} does not support task resume.")

    def report_capabilities(self):
        return self.capabilities


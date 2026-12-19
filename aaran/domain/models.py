"""Persistent domain models for AARAN tasks."""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
from typing import Any
from uuid import uuid4


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class TaskStatus(str, Enum):
    PENDING = "pending"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    PAUSED = "paused"
    FAILED = "failed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class TaskStepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    ATTEMPTED = "attempted"
    NEEDS_ATTENTION = "needs_attention"
    FAILED = "failed"
    COMPLETED = "completed"


@dataclass
class TaskStep:
    number: int
    description: str
    status: TaskStepStatus = TaskStepStatus.PENDING
    notes: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self):
        result = asdict(self)
        result["status"] = self.status.value
        return result

    @classmethod
    def from_dict(cls, data):
        known = {"number", "description", "status", "notes", "metadata"}
        status = _step_status(data.get("status", "pending"))
        metadata = dict(data.get("metadata") or {})
        metadata.update({key: value for key, value in data.items() if key not in known})
        return cls(
            number=int(data.get("number", 1)),
            description=str(data.get("description", "")),
            status=status,
            notes=str(data.get("notes", "")),
            metadata=metadata,
        )


@dataclass
class Approval:
    action: str
    scope: str
    approved: bool
    decided_at: str = field(default_factory=utc_now)
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class TaskResult:
    status: TaskStatus
    summary: str
    evidence: list[dict[str, Any]] = field(default_factory=list)
    completed_at: str = field(default_factory=utc_now)

    def to_dict(self):
        return {
            "status": self.status.value,
            "summary": self.summary,
            "evidence": self.evidence,
            "completed_at": self.completed_at,
        }

    @classmethod
    def from_dict(cls, data):
        if data is None:
            return None
        return cls(
            status=_task_status(data.get("status", "pending")),
            summary=str(data.get("summary", "")),
            evidence=list(data.get("evidence", [])),
            completed_at=str(data.get("completed_at") or utc_now()),
        )


def _task_status(value):
    try:
        return TaskStatus(value)
    except ValueError:
        return TaskStatus.PENDING


def _step_status(value):
    aliases = {"complete": "completed", "in_progress": "running"}
    normalized = aliases.get(str(value), str(value))
    try:
        return TaskStepStatus(normalized)
    except ValueError:
        return TaskStepStatus.PENDING


def legacy_status_to_domain(value):
    mapping = {
        "pending": TaskStatus.PENDING,
        "awaiting_approval": TaskStatus.AWAITING_APPROVAL,
        "awaiting_test_execution": TaskStatus.AWAITING_APPROVAL,
        "in_progress": TaskStatus.RUNNING,
        "running": TaskStatus.RUNNING,
        "paused": TaskStatus.PAUSED,
        "awaiting_review": TaskStatus.PAUSED,
        "failed": TaskStatus.FAILED,
        "completed": TaskStatus.COMPLETED,
        "cancelled": TaskStatus.CANCELLED,
        "timed_out": TaskStatus.TIMED_OUT,
    }
    return mapping.get(str(value), TaskStatus.PENDING)


@dataclass
class Task:
    goal: str
    steps: list[TaskStep]
    status: TaskStatus = TaskStatus.PENDING
    task_id: str = field(default_factory=lambda: str(uuid4()))
    approvals: list[Approval] = field(default_factory=list)
    result: TaskResult | None = None
    verification: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    metadata: dict[str, Any] = field(default_factory=dict)
    legacy_original: dict[str, Any] | None = None
    context: dict[str, Any] = field(default_factory=dict)
    progress: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    handoffs: list[dict[str, Any]] = field(default_factory=list)
    agent_runs: list[dict[str, Any]] = field(default_factory=list)
    revision: int = 0

    def to_dict(self):
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "steps": [step.to_dict() for step in self.steps],
            "status": self.status.value,
            "approvals": [asdict(item) for item in self.approvals],
            "result": self.result.to_dict() if self.result else None,
            "verification": self.verification,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": self.metadata,
            "legacy_original": self.legacy_original,
            "context": self.context,
            "progress": self.progress,
            "artifacts": self.artifacts,
            "handoffs": self.handoffs,
            "agent_runs": self.agent_runs,
            "revision": self.revision,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            task_id=str(data["task_id"]),
            goal=str(data.get("goal", "")),
            steps=[TaskStep.from_dict(item) for item in data.get("steps", [])],
            status=_task_status(data.get("status", "pending")),
            approvals=[Approval(**item) for item in data.get("approvals", [])],
            result=TaskResult.from_dict(data.get("result")),
            verification=list(data.get("verification", [])),
            created_at=str(data.get("created_at") or utc_now()),
            updated_at=str(data.get("updated_at") or utc_now()),
            metadata=dict(data.get("metadata") or {}),
            legacy_original=data.get("legacy_original"),
            context=dict(data.get("context") or {}),
            progress=list(data.get("progress") or []),
            artifacts=list(data.get("artifacts") or []),
            handoffs=list(data.get("handoffs") or []),
            agent_runs=list(data.get("agent_runs") or []),
            revision=int(data.get("revision") or 0),
        )

    @classmethod
    def from_legacy(cls, data, task_id=None, existing=None):
        raw_status = str(data.get("status", "awaiting_approval"))
        metadata = dict(existing.metadata) if existing else {}
        known = {"task_id", "id", "goal", "steps", "status", "verification", "approvals", "result", "created_at", "updated_at", "metadata", "context", "progress", "artifacts", "handoffs", "agent_runs", "revision"}
        metadata.update(data.get("metadata") or {})
        metadata.update({key: value for key, value in data.items() if key not in known})
        if legacy_status_to_domain(raw_status).value != raw_status:
            metadata["legacy_status"] = raw_status
        steps = []
        for index, item in enumerate(data.get("steps", []), 1):
            if isinstance(item, str):
                item = {"number": index, "description": item}
            steps.append(TaskStep.from_dict({"number": index, **item}))
        if task_id is None:
            task_id = data.get("task_id") or data.get("id")
        if task_id is None:
            fingerprint = json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
            task_id = "legacy-" + hashlib.sha256(fingerprint).hexdigest()[:16]
        return cls(
            task_id=str(task_id),
            goal=str(data.get("goal", "")),
            steps=steps,
            status=legacy_status_to_domain(raw_status),
            approvals=[Approval(**item) for item in data.get("approvals", [])],
            result=TaskResult.from_dict(data.get("result")),
            verification=list(data.get("verification", [])),
            created_at=str(data.get("created_at") or utc_now()),
            updated_at=utc_now(),
            metadata=metadata,
            legacy_original=(existing.legacy_original if existing else dict(data)),
            context=dict(data.get("context") or (existing.context if existing else {})),
            progress=list(data.get("progress") or (existing.progress if existing else [])),
            artifacts=list(data.get("artifacts") or (existing.artifacts if existing else [])),
            handoffs=list(data.get("handoffs") or (existing.handoffs if existing else [])),
            agent_runs=list(data.get("agent_runs") or (existing.agent_runs if existing else [])),
            revision=(existing.revision if existing else int(data.get("revision") or 0)),
        )

    def to_legacy(self):
        output = dict(self.metadata)
        output.update({
            "task_id": self.task_id,
            "revision": self.revision,
            "goal": self.goal,
            "steps": [
                {
                    **step.metadata,
                    "number": step.number,
                    "description": step.description,
                    "status": step.status.value,
                    "notes": step.notes,
                }
                for step in self.steps
            ],
            "status": self.status.value,
        })
        if self.verification:
            output["verification"] = self.verification
        if self.approvals:
            output["approvals"] = [asdict(item) for item in self.approvals]
        if self.result:
            output["result"] = self.result.to_dict()
        if self.context:
            output["context"] = self.context
        if self.progress:
            output["progress"] = self.progress
        if self.artifacts:
            output["artifacts"] = self.artifacts
        if self.handoffs:
            output["handoffs"] = self.handoffs
        if self.agent_runs:
            output["agent_runs"] = self.agent_runs
        return output

"""Deterministic in-memory adapter for contract and integration tests."""

from uuid import uuid4

from .contracts import (
    AgentAdapter,
    AgentArtifact,
    AgentCapabilities,
    AgentProgress,
    AgentResult,
    AgentTaskRequest,
    UnsupportedAgentOperationError,
)


class FakeAgentAdapter(AgentAdapter):
    agent_id = "fake"
    capabilities = AgentCapabilities(
        frozenset({"submit", "progress", "result", "artifacts", "cancel", "resume"}),
        data_boundary="local",
    )

    def __init__(self):
        self._results = {}

    def submit_task(self, request: AgentTaskRequest, on_progress=None):
        if not isinstance(request, AgentTaskRequest):
            raise TypeError("submit_task expects an AgentTaskRequest.")
        task_id = request.task_id or str(uuid4())
        result = AgentResult(task_id, "completed", f"Fake agent completed: {request.goal}")
        self._results[task_id] = result
        if on_progress:
            on_progress(AgentProgress(task_id, "completed", {"summary": result.summary}))
        return result

    def get_result(self, task_id):
        try:
            return self._results[task_id]
        except KeyError as error:
            raise KeyError(f"Fake agent task {task_id!r} was not found.") from error

    def get_artifacts(self, task_id):
        self.get_result(task_id)
        return ()

    def cancel(self, task_id):
        if task_id not in self._results:
            raise KeyError(f"Fake agent task {task_id!r} was not found.")
        raise UnsupportedAgentOperationError("Fake adapter cannot cancel completed tasks.")

    def resume(self, task_id):
        if task_id not in self._results:
            raise KeyError(f"Fake agent task {task_id!r} was not found.")
        return self._results[task_id]


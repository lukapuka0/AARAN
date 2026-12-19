"""Codex App Server adapter over AARAN's existing permission-gated executor."""

import json

from .contracts import (
    AgentAdapter,
    AgentArtifact,
    AgentCapabilities,
    AgentProgress,
    AgentResult,
    AgentTaskRequest,
    AgentTimeoutError,
    UnsupportedAgentOperationError,
)


class CodexAgentAdapter(AgentAdapter):
    agent_id = "codex"
    capabilities = AgentCapabilities(
        frozenset({"submit", "progress", "result", "artifacts", "cancel"}),
        extensions={"codex": {
            "protocol": "app-server",
            "workspace_mode": "disposable",
            "resume_supported": False,
            "task_execution_requires_existing_gates": True,
        }},
        data_boundary="remote",
    )

    def __init__(self, executor):
        if executor is None or getattr(executor, "task_manager", None) is None:
            raise ValueError("Codex adapter requires the AARAN Codex task executor and task store.")
        self.executor = executor

    def is_available(self):
        """Expose current executor gates to capability-based agent selection."""
        return bool(
            self.executor.task_manager is not None
            and self.executor.patch_workflow_enabled
            and self.executor.authentication_approved
            and self.executor.sandbox_verified
        )

    def submit_task(self, request: AgentTaskRequest, on_progress=None):
        if not isinstance(request, AgentTaskRequest):
            raise TypeError("submit_task expects an AgentTaskRequest.")
        if request.metadata:
            raise UnsupportedAgentOperationError(
                "This Codex adapter does not forward internal agent metadata to Codex."
            )
        prompt = request.goal
        if request.context:
            try:
                encoded_context = json.dumps(request.context, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError) as error:
                raise UnsupportedAgentOperationError("Codex handoff context must contain JSON-compatible values.") from error
            if len(encoded_context) > 64000:
                raise UnsupportedAgentOperationError("Codex handoff context exceeds the 64 KB limit.")
            prompt += "\n\nAARAN handoff context (JSON):\n" + encoded_context

        resolved_task_id = request.task_id

        def remember_task(task):
            nonlocal resolved_task_id
            resolved_task_id = task.task_id

        def forward(event):
            if on_progress is not None:
                on_progress(AgentProgress(
                    task_id=resolved_task_id or "pending",
                    event_type=str(event.get("method", "event")),
                    payload=event.get("params") if isinstance(event.get("params"), dict) else {},
                ))

        # CodexTaskExecutor owns AARAN task persistence, approval checks, workspace
        # creation, patch validation, and the still-disabled execution gates.
        try:
            task = self.executor.submit_task(
                request.goal,
                on_event=forward if on_progress else None,
                on_task_created=remember_task,
                task_id=request.task_id,
                task_prompt=prompt,
                timeout=request.timeout_seconds,
            )
        except TimeoutError as error:
            raise AgentTimeoutError("Codex agent operation timed out.") from error
        return _result_from_task(task)

    def get_result(self, task_id):
        task = self._load_task(task_id)
        if task is None:
            raise KeyError(f"AARAN task {task_id!r} was not found.")
        return _result_from_task(task)

    def get_artifacts(self, task_id):
        task = self._load_task(task_id)
        if task is None:
            raise KeyError(f"AARAN task {task_id!r} was not found.")
        metadata = task.metadata
        artifacts = []
        proposal_id = metadata.get("patch_proposal_id")
        if proposal_id:
            artifacts.append(AgentArtifact(
                name="approved-patch-summary",
                kind="patch_summary",
                metadata={
                    "proposal_id": proposal_id,
                    "digest": metadata.get("patch_proposal_digest"),
                    "applied_paths": tuple(metadata.get("patch_applied_paths", ())),
                    "declined_paths": tuple(metadata.get("patch_declined_paths", ())),
                },
            ))
        return tuple(artifacts)

    def cancel(self, task_id):
        if not self.executor.cancel(task_id):
            raise UnsupportedAgentOperationError(
                f"Codex task {task_id!r} is not active or cancellation was denied by AARAN permissions."
            )
        return True

    def resume(self, task_id):
        raise UnsupportedAgentOperationError(
            "Codex task resume is not implemented; review and submit a new AARAN task instead."
        )

    def _load_task(self, task_id):
        return self.executor.task_manager.load_managed_task(task_id)

def _result_from_task(task):
    result = task.result
    return AgentResult(
        task_id=task.task_id,
        status=task.status.value,
        summary=result.summary if result else "",
        evidence=tuple(result.evidence if result else ()),
        metadata=dict(task.metadata),
    )


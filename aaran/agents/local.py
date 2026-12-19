"""Controlled local model agent using AARAN's ModelRouter and task workspace."""

import json
import os
import re
import tempfile
import threading
import time
import traceback
from pathlib import Path
from uuid import uuid4

from aaran.models.contracts import ModelError, ModelRequest, ModelResponse, ModelToolCall
from security import PermissionRequestError

from .contracts import (
    AgentAdapter,
    AgentArtifact,
    AgentCapabilities,
    AgentError,
    AgentProgress,
    AgentResult,
    AgentTaskRequest,
    AgentTimeoutError,
    UnsupportedAgentOperationError,
)
from .workspace import AgentWorkspaceError, TaskWorkspace


_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and directories in the assigned staging workspace.",
            "parameters": {
                "type": "object",
                "properties": {"relative": {"type": "string", "description": "Optional workspace-relative directory."}},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file inside the assigned staging workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or replace a UTF-8 text file inside the assigned staging workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        },
    },
]

_SYSTEM_PROMPT = """You are AARAN's controlled local work agent.
Perform the assigned task only inside the isolated staging workspace using the listed file tools.
The workspace is a copy of the explicitly assigned project with credential-like files and AARAN security controls excluded.
Do not request, infer, or claim shell commands, Python execution, deletion, network access, browser control, or changes outside this workspace. These operations are unavailable.
Write changes only when the task and AARAN permissions allow it. A denial means stop that operation and report that approval is required.
The task context includes expected deliverables and completion criteria. Inspect relevant files first, make targeted changes, and report only work supported by tool results.
When finished, return exactly one top-level JSON object, with no markdown or surrounding text.
The required field "status" must be exactly one of these three distinct strings: "completed", "paused", or "failed". Never return the pipe-separated list as the field value.
The required field "summary" must be a non-empty string describing only work supported by tool results.
The optional fields "needs_approval" and "unsupported_operations" must each be arrays of strings when present; omit them or use an empty array when there are no entries.
Do not include wrapper objects or other fields. Examples:
{"status":"completed","summary":"Created and read the requested staging file.","needs_approval":[],"unsupported_operations":[]}
{"status":"paused","summary":"AARAN permission is required before this operation.","needs_approval":["workspace write"],"unsupported_operations":[]}
{"status":"failed","summary":"The required file could not be created.","needs_approval":[],"unsupported_operations":[]}
Use paused when more permission or user action is needed. Never claim that staging changes were applied to the assigned project."""


def _final_summary_schema():
    string_list = {"type": "array", "items": {"type": "string"}, "maxItems": 20}
    return {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["completed", "paused", "failed"]},
            "summary": {"type": "string", "minLength": 1, "maxLength": 4000},
            "needs_approval": string_list,
            "unsupported_operations": string_list,
        },
        "required": ["status", "summary"],
        "additionalProperties": False,
    }


class LocalModelAgent(AgentAdapter):
    """A local-only tool-using worker. It never executes generated code or commands."""

    agent_id = "local"
    capabilities = AgentCapabilities(
        frozenset({"submit", "progress", "result", "artifacts", "cancel"}),
        extensions={"aaran_local": {
            "execution": "in-process-model-tool-loop",
            "workspace": "isolated-staging-copy",
            "shell": False,
            "network_tools": False,
            "project_changes": "reviewable-change-set-only",
        }},
        data_boundary="local",
        task_capabilities=frozenset({"coding", "implementation", "workspace_files"}),
    )
    max_turns = 16
    max_tool_calls_per_turn = 8
    max_context_bytes = 256_000

    def __init__(self, model_router, permissions, source_workspace, workspace_parent=None, *, repair_final_summary=False):
        if model_router is None or permissions is None:
            raise ValueError("LocalModelAgent requires AARAN's ModelRouter and PermissionManager.")
        self.model_router = model_router
        self.permissions = permissions
        self.source_workspace = source_workspace
        self.workspace_parent = workspace_parent
        self.repair_final_summary = repair_final_summary
        self._active = {}
        self._results = {}
        self._artifacts = {}
        self._lock = threading.RLock()

    def is_available(self):
        return self.availability_reason() is None

    def availability_reason(self):
        if self.workspace_parent is None:
            return "no separate local agent workspace location is configured"
        try:
            request = ModelRequest(
                messages=[{"role": "user", "content": "Capability check only; do not generate a response."}],
                task_type="agent_tool_use",
                required_capabilities=frozenset({"chat", "tool_calling", "json_output"}),
                required_data_boundary="local",
                sensitive=True,
                json_mode=True,
                tools=_TOOLS,
            )
            if self.model_router.select_candidates(request):
                return None
            return "no enabled local model currently supports chat and tool calling"
        except Exception as error:
            return f"local model routing check failed ({type(error).__name__})"

    def submit_task(self, request: AgentTaskRequest, on_progress=None):
        if not isinstance(request, AgentTaskRequest):
            raise TypeError("submit_task expects an AgentTaskRequest.")
        task_id = request.task_id or str(uuid4())
        assigned = request.context.get("workspace")
        if assigned is not None:
            try:
                expected = os.path.normcase(os.path.abspath(os.fspath(self.source_workspace)))
                requested = os.path.normcase(os.path.abspath(os.fspath(assigned)))
                if expected != requested:
                    raise UnsupportedAgentOperationError("The requested project is outside this adapter's explicitly assigned workspace.")
            except UnsupportedAgentOperationError:
                raise
            except Exception as error:
                raise UnsupportedAgentOperationError("The requested project is not an available assigned workspace.") from error
        if self.workspace_parent is None:
            raise UnsupportedAgentOperationError("No separate local agent workspace location is configured.")
        cancellation = threading.Event()
        with self._lock:
            if task_id in self._active:
                raise AgentError("A local operation for this task is already active.")
            self._active[task_id] = cancellation
        try:
            if not self.is_available():
                raise UnsupportedAgentOperationError("No available local model supports chat and tool calling.")
            if cancellation.is_set():
                return AgentResult(task_id, "cancelled", "Cancellation was requested.")
            permission_events = []
            operation_failures = []

            def record_permission_event(event_type, request):
                permission_events.append({"event_type": event_type, **dict(request)})
                self._progress(on_progress, task_id, event_type, request)

            workspace = TaskWorkspace.create_or_open(
                task_id, self.source_workspace, self.workspace_parent, self.permissions,
                on_permission_event=record_permission_event,
            )
            self._progress(on_progress, task_id, "workspace_ready", {"file_count": len(workspace.baseline)})
            context = dict(request.context)
            self._validate_context(context)
            messages = [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps({
                        "task_id": task_id,
                        "goal": request.goal,
                        "context": context,
                        "assigned_workspace": "isolated staging copy; use relative file paths only",
                    }, ensure_ascii=False),
                },
            ]
            operations = []
            needs_approval = []
            permission_denials = []
            unsupported = []
            started = time.monotonic()
            final = None
            model_error_type = None
            failure_diagnostic = None
            summary_repair = False
            for turn in range(self.max_turns):
                if cancellation.is_set():
                    final = {"status": "cancelled", "summary": "Cancellation was requested.", "needs_approval": [], "unsupported_operations": []}
                    break
                if request.timeout_seconds and time.monotonic() - started >= request.timeout_seconds:
                    raise AgentTimeoutError("Local agent exceeded its assigned timeout.")
                try:
                    response = self.model_router.complete(ModelRequest(
                        messages=messages,
                        task_type="agent_tool_use",
                        required_capabilities=frozenset({"chat", "tool_calling", "json_output"}),
                        required_data_boundary="local",
                        sensitive=True,
                        json_mode=True,
                        timeout_seconds=min(float(request.timeout_seconds or 60), 60.0),
                        max_output_tokens=3000,
                        tools=[] if summary_repair else _TOOLS,
                        response_schema=_final_summary_schema() if summary_repair else None,
                    ))
                except ModelError as error:
                    model_error_type = type(error).__name__
                    failure_diagnostic = {
                        "phase": "model_request",
                        "error_type": type(error).__name__,
                        "message": "The configured local model request failed.",
                    }
                    final = {
                        "status": "failed",
                        "summary": "The configured local model request failed.",
                        "needs_approval": [],
                        "unsupported_operations": [],
                    }
                    break
                try:
                    calls = self._validate_model_response(response)
                except AgentError as error:
                    failure_diagnostic = self._diagnostic("model_response_validation", error)
                    final = {
                        "status": "failed",
                        "summary": "The local model returned an invalid response. Staged changes were preserved for review.",
                        "needs_approval": [],
                        "unsupported_operations": [],
                    }
                    break
                if request.timeout_seconds and time.monotonic() - started >= request.timeout_seconds:
                    raise AgentTimeoutError("Local agent exceeded its assigned timeout.")
                if cancellation.is_set():
                    final = {"status": "cancelled", "summary": "Cancellation was requested.", "needs_approval": [], "unsupported_operations": []}
                    break
                assistant = {"role": "assistant", "content": response.text or ""}
                if summary_repair and calls:
                    error = AgentError("A final-summary repair attempted to request a tool.")
                    failure_diagnostic = self._diagnostic("final_response_validation", error)
                    final = {
                        "status": "failed",
                        "summary": "The summary retry requested an unsupported action. No retry tools ran.",
                        "needs_approval": [],
                        "unsupported_operations": [],
                    }
                    break
                if calls:
                    if len(calls) > self.max_tool_calls_per_turn:
                        error = AgentError("Local model returned too many tool calls in one response.")
                        failure_diagnostic = self._diagnostic("model_response_validation", error)
                        final = {
                            "status": "failed",
                            "summary": "The local model returned too many tool calls. Staged changes were preserved for review.",
                            "needs_approval": [],
                            "unsupported_operations": [],
                        }
                        break
                    assistant["tool_calls"] = [
                        {
                            "type": "function",
                            "id": call.call_id or f"aaran-call-{turn}-{index}",
                            "function": {"name": call.name, "arguments": call.arguments},
                        }
                        for index, call in enumerate(calls)
                    ]
                messages.append(assistant)
                if not calls:
                    try:
                        final = self._parse_final(response.text)
                    except AgentError as error:
                        if (self.repair_final_summary and not summary_repair
                                and turn + 1 < self.max_turns and not permission_denials
                                and not operation_failures and not unsupported):
                            # Drop invalid model text. The next turn only describes completed work.
                            messages.pop()
                            messages.append({
                                "role": "user",
                                "content": "Return only the final result JSON using recorded tool results. "
                                           "Do not call tools or claim any new actions.",
                            })
                            summary_repair = True
                            self._progress(on_progress, task_id, "final_summary_retry", {})
                            continue
                        failure_diagnostic = self._diagnostic("final_response_validation", error)
                        final = {
                            "status": "failed",
                            "summary": "The local model did not return a valid structured result. Staged changes were preserved for review.",
                            "needs_approval": [],
                            "unsupported_operations": [],
                        }
                    break
                for call in calls:
                    if cancellation.is_set():
                        break
                    result, event, detail = self._execute_tool(workspace, call.name, call.arguments)
                    operations.append({"tool": call.name, **detail})
                    if event == "approval_required":
                        permission_denials.append(detail)
                    elif event == "unsupported":
                        unsupported.append(detail)
                    elif event in {"tool_failed", "permission_failed"}:
                        operation_failures.append(detail)
                    self._progress(on_progress, task_id, event, {"tool": call.name, **detail})
                    messages.append({
                        "role": "tool",
                        "tool_name": call.name,
                        "content": json.dumps(result, ensure_ascii=False),
                    })
            if final is None:
                final = {
                    "status": "paused",
                    "summary": "Local agent reached its bounded interaction limit.",
                    "needs_approval": [],
                    "unsupported_operations": [],
                }
            if cancellation.is_set():
                final["status"] = "cancelled"
                final["summary"] = "Cancellation was requested."
            # The model may describe a concern, but only AARAN's permission
            # manager decisions are authority. Ignore model approval claims.
            needs_approval = [
                item for item in permission_events
                if item.get("event_type") == "permission_decision"
                and item.get("approval_status") == "denied"
            ]
            if not needs_approval:
                needs_approval = permission_denials
            unsupported.extend(final["unsupported_operations"])
            patch_path, changed = workspace.create_change_set()
            status = final["status"]
            if operation_failures:
                status = "failed"
                final["summary"] = "A required workspace operation failed. Staged changes were preserved for inspection."
            elif status == "completed" and needs_approval:
                status = "paused"
            if status == "completed" and (needs_approval or unsupported):
                status = "paused"
            artifacts = [
                AgentArtifact(
                    "workspace", "workspace", str(workspace.root),
                    {"changed_files": list(changed), "staging_only": True},
                ),
                AgentArtifact(
                    "changes.patch", "unified_diff", str(patch_path),
                    {"changed_files": list(changed), "requires_project_apply_approval": bool(changed)},
                ),
            ]
            artifacts.extend(
                AgentArtifact(relative.rsplit("/", 1)[-1], "file", str(workspace.root.joinpath(*relative.split("/"))), {"relative_path": relative})
                for relative in changed
            )
            result = AgentResult(
                task_id=task_id,
                status=status,
                summary=final["summary"][:4000],
                evidence=tuple(operations[-100:]),
                metadata={
                    "workspace": str(workspace.root),
                    "staging_only": True,
                    "changed_files": list(changed),
                    "completion_criteria": context.get("completion_criteria", []),
                    "needs_approval": needs_approval[:50],
                    "operation_failures": operation_failures[:50],
                    "unsupported_operations": unsupported[:50],
                    "provider_id": getattr(response, "provider_id", None) if "response" in locals() else None,
                    "model_id": getattr(response, "model_id", None) if "response" in locals() else None,
                    "model_error_type": model_error_type,
                    "failure_diagnostic": failure_diagnostic,
                },
            )
            with self._lock:
                self._artifacts[task_id] = tuple(artifacts)
            try:
                self._store_result(task_id, result)
            except Exception as error:
                failure_diagnostic = self._diagnostic("result_sidecar_persistence", error)
                status = "failed"
                result = AgentResult(
                    task_id=task_id,
                    status="failed",
                    summary="Staged changes were preserved, but the local result sidecar could not be saved.",
                    evidence=tuple(operations[-100:]),
                    metadata={
                        **dict(result.metadata),
                        "failure_diagnostic": failure_diagnostic,
                    },
                )
                with self._lock:
                    self._results[task_id] = result
            self._progress(on_progress, task_id, "local_result_ready", {"status": status, "changed_file_count": len(changed)})
            return result
        finally:
            with self._lock:
                self._active.pop(task_id, None)

    def get_result(self, task_id):
        with self._lock:
            result = self._results.get(task_id)
        if result is not None:
            return result
        task_directory = self._validated_task_directory(task_id)
        path = task_directory / "result.json"
        if not path.exists() and not path.is_symlink():
            raise KeyError(f"Local agent result for task {task_id!r} was not found.")
        info = path.lstat()
        if path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & 0x400) or info.st_nlink > 1 or info.st_size > 512_000 or not path.is_file():
            raise AgentWorkspaceError("Saved local agent result is redirected or exceeds its size limit.")
        data = json.loads(path.read_text(encoding="utf-8"))
        result = AgentResult(
            data["task_id"], data["status"], data["summary"],
            tuple(data.get("evidence", ())), data.get("metadata", {}),
        )
        with self._lock:
            self._results[task_id] = result
        return result

    def get_artifacts(self, task_id):
        with self._lock:
            artifacts = self._artifacts.get(task_id)
        if artifacts is not None:
            return artifacts
        self._validated_task_directory(task_id)
        workspace = TaskWorkspace.create_or_open(
            task_id, self.source_workspace, self.workspace_parent, self.permissions
        )
        patch_path, changed = workspace.create_change_set()
        output = [
            AgentArtifact("workspace", "workspace", str(workspace.root), {"changed_files": list(changed), "staging_only": True}),
            AgentArtifact("changes.patch", "unified_diff", str(patch_path), {"changed_files": list(changed), "requires_project_apply_approval": bool(changed)}),
        ]
        output.extend(
            AgentArtifact(relative.rsplit("/", 1)[-1], "file", str(workspace.root.joinpath(*relative.split("/"))), {"relative_path": relative})
            for relative in changed
        )
        return tuple(output)

    def read_artifact(self, task_id, name="changes.patch"):
        """Read the generated unified diff for display with universal newlines."""
        return self.read_artifact_bytes(task_id, name).decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")

    def read_artifact_bytes(self, task_id, name="changes.patch"):
        """Read exact generated patch bytes under the existing artifact permission."""
        if name != "changes.patch":
            raise UnsupportedAgentOperationError("The local adapter exposes only its reviewable changes.patch artifact.")
        task_directory = self._validated_task_directory(task_id)
        path = task_directory / "changes.patch"
        info = path.lstat() if path.exists() or path.is_symlink() else None
        if (
            path.parent != task_directory
            or path.is_symlink()
            or (info is not None and bool(getattr(info, "st_file_attributes", 0) & 0x400))
            or not path.is_file()
        ):
            raise AgentWorkspaceError("The saved change-set artifact is missing or redirected.")
        if info.st_nlink > 1 or info.st_size > 128_000:
            raise AgentWorkspaceError("The change set exceeds the console inspection limit; inspect it from its saved artifact path.")
        if not self.permissions.authorize_path(path, task_directory, "read"):
            raise PermissionError("Permission denied while reading the saved change set.")
        return path.read_bytes()

    def cancel(self, task_id):
        with self._lock:
            event = self._active.get(task_id)
        if event is None:
            return False
        event.set()
        return True

    def resume(self, task_id):
        raise UnsupportedAgentOperationError(
            "Local model turns are not resumable; review the preserved staging workspace and submit or hand off explicitly."
        )

    @staticmethod
    def _validate_context(context):
        try:
            size = len(json.dumps(context, ensure_ascii=False).encode("utf-8"))
        except (TypeError, ValueError) as error:
            raise AgentError("Task context must contain JSON-compatible data.") from error
        if size > LocalModelAgent.max_context_bytes:
            raise AgentError("Task context exceeds the local agent size limit.")

    @staticmethod
    def _parse_final(text):
        if not isinstance(text, str) or len(text) > 64_000:
            raise AgentError("Final response must be text no larger than 64 KB.")
        try:
            value = json.loads(text)
        except (TypeError, json.JSONDecodeError, RecursionError) as error:
            raise AgentError("Final response is not valid JSON.") from error
        if not isinstance(value, dict):
            raise AgentError("Final response must be a top-level JSON object; wrapper values are not accepted.")
        if len(value) == 1 and next(iter(value)) in {"result", "response", "output"} and isinstance(next(iter(value.values())), dict):
            raise AgentError("Wrapper objects are not accepted; response fields must be at the top level.")
        if set(value) - {"status", "summary", "needs_approval", "unsupported_operations"}:
            raise AgentError("Final response contains fields outside the declared response contract.")
        if "status" not in value:
            raise AgentError("Final response is missing required field 'status'.")
        if not isinstance(value["status"], str):
            raise AgentError("Final response field 'status' must be a string.")
        if value["status"] not in {"completed", "paused", "failed"}:
            raise AgentError("Final response field 'status' must be exactly 'completed', 'paused', or 'failed'.")
        if "summary" not in value:
            raise AgentError("Final response is missing required field 'summary'.")
        if not isinstance(value["summary"], str) or not value["summary"].strip() or len(value["summary"]) > 4000:
            raise AgentError("Final response field 'summary' must be non-empty text no longer than 4,000 characters.")
        for key in ("needs_approval", "unsupported_operations"):
            entries = value.get(key, [])
            if not isinstance(entries, list) or any(not isinstance(item, str) for item in entries):
                raise AgentError(f"Final response field '{key}' must be an array of strings.")
            value[key] = [item[:500] for item in entries[:20]]
        return value

    @staticmethod
    def _validate_model_response(response):
        if not isinstance(response, ModelResponse):
            raise AgentError("Local model router returned an unexpected response object.")
        if not isinstance(response.text, str):
            raise AgentError("Local model response text must be a string.")
        if not isinstance(response.provider_id, str) or not response.provider_id:
            raise AgentError("Local model response is missing its provider id.")
        if not isinstance(response.model_id, str) or not response.model_id:
            raise AgentError("Local model response is missing its model id.")
        if not isinstance(response.tool_calls, (list, tuple)):
            raise AgentError("Local model tool calls must be a list.")
        for call in response.tool_calls:
            if (
                not isinstance(call, ModelToolCall)
                or not isinstance(call.name, str)
                or not call.name.strip()
                or not isinstance(call.arguments, dict)
            ):
                raise AgentError("Local model returned a malformed tool call.")
        return list(response.tool_calls)

    @staticmethod
    def _diagnostic(phase, error):
        """Keep diagnostics useful without persisting arbitrary model output."""
        message = str(error)
        message = re.sub(
            r"(?i)\b(api[\s_-]?key|access[\s_-]?token|refresh[\s_-]?token|password|secret)\b\s*[:=]\s*[^\s,;]+",
            r"\1=[redacted]",
            message,
        )
        diagnostic = {
            "phase": str(phase)[:80],
            "error_type": type(error).__name__[:100],
            "message": message[:500],
        }
        if isinstance(error, AgentError):
            trace = "".join(traceback.format_exception(type(error), error, error.__traceback__))
            trace = re.sub(
                r"(?i)\b(api[\s_-]?key|access[\s_-]?token|refresh[\s_-]?token|password|secret)\b\s*[:=]\s*[^\s,;]+",
                r"\1=[redacted]",
                trace,
            )
            diagnostic["traceback"] = trace[-8000:]
        return diagnostic

    def _execute_tool(self, workspace, name, arguments):
        if not isinstance(arguments, dict):
            return {"error": "invalid_arguments"}, "tool_rejected", {"reason": "arguments must be an object"}
        try:
            if name == "list_files":
                relative = arguments.get("relative", "")
                if set(arguments) - {"relative"}:
                    raise AgentWorkspaceError("Unexpected arguments.")
                result = workspace.list_files(relative)
                request_id = workspace.consume_permission_request_id()
                return result, "workspace_listed", {"count": len(result), "request_id": request_id}
            if name == "read_file":
                if set(arguments) != {"path"}:
                    raise AgentWorkspaceError("read_file requires only a relative path.")
                content = workspace.read_file(arguments["path"])
                request_id = workspace.consume_permission_request_id()
                if len(content) > 32_000:
                    content = content[:32_000] + "\n[truncated by AARAN]"
                return {"content": content}, "file_read", {"path": arguments["path"], "request_id": request_id}
            if name == "write_file":
                if set(arguments) != {"path", "content"}:
                    raise AgentWorkspaceError("write_file requires a relative path and text content.")
                result = workspace.write_file(arguments["path"], arguments["content"])
                request_id = workspace.consume_permission_request_id()
                return result, "file_written", {"path": arguments["path"], "bytes_written": result["bytes_written"], "request_id": request_id}
            detail = {"requested_tool": str(name)[:100]}
            return {"error": "unsupported_operation", "requires_user_approval": True}, "unsupported", detail
        except PermissionRequestError as error:
            detail = {
                "path": error.target_path[:500], "request_id": error.request_id,
                "error_type": error.error_type,
                "reason": "AARAN could not obtain an interactive permission decision.",
            }
            return {"error": "permission_prompt_failed", "requires_user_attention": True}, "permission_failed", detail
        except PermissionError as error:
            detail = {
                "path": str(arguments.get("path", ""))[:500],
                "request_id": getattr(error, "request_id", None) or workspace.consume_permission_request_id(),
                "reason": "AARAN permission was denied; ask the user to approve the operation.",
            }
            return {"error": "permission_denied", "requires_user_approval": True}, "approval_required", detail
        except AgentWorkspaceError as error:
            detail = {"reason": str(error)[:300]}
            return {"error": "workspace_operation_rejected", "reason": detail["reason"]}, "tool_rejected", detail
        except Exception as error:
            request_id = workspace.consume_permission_request_id()
            detail = {
                "error_type": type(error).__name__,
                "request_id": request_id,
                "reason": LocalModelAgent._diagnostic("workspace_tool", error)["message"],
            }
            return {"error": "workspace_operation_failed", "reason": detail["reason"]}, "tool_failed", detail

    @staticmethod
    def _progress(callback, task_id, event_type, payload):
        if callback is None:
            return
        try:
            callback(AgentProgress(task_id, event_type, payload))
        except Exception:
            pass

    def _task_directory(self, task_id):
        if self.workspace_parent is None:
            raise AgentWorkspaceError("Local agent workspace is not configured.")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(task_id)):
            raise AgentWorkspaceError("Invalid AARAN task id.")
        return Path(self.workspace_parent) / str(task_id)

    def _validated_task_directory(self, task_id):
        raw_directory = self._task_directory(task_id)
        parent = Path(self.workspace_parent).expanduser().absolute()
        if os.name == "nt" and str(parent).startswith("\\\\"):
            raise AgentWorkspaceError("Network-share task artifacts are not allowed.")
        for ancestor in (parent, *parent.parents):
            if not ancestor.exists():
                continue
            info = ancestor.lstat()
            if ancestor.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & 0x400):
                raise AgentWorkspaceError("The saved task workspace is redirected.")
        if raw_directory.parent.resolve(strict=True) != parent.resolve(strict=True):
            raise AgentWorkspaceError("The saved task workspace escaped its configured parent.")
        if not raw_directory.is_dir():
            raise KeyError(f"Local task workspace {task_id!r} was not found.")
        info = raw_directory.lstat()
        if raw_directory.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & 0x400):
            raise AgentWorkspaceError("The saved task workspace is redirected.")
        return raw_directory.resolve(strict=True)

    def _store_result(self, task_id, result):
        data = {
            "task_id": result.task_id,
            "status": result.status,
            "summary": result.summary,
            "evidence": list(result.evidence),
            "metadata": dict(result.metadata),
        }
        task_dir = self._validated_task_directory(task_id)
        result_path = task_dir / "result.json"
        if result_path.exists() and (result_path.is_symlink() or result_path.stat().st_nlink > 1):
            raise AgentWorkspaceError("Saved result storage is redirected or hard-linked.")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=task_dir, prefix=".result-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(json.dumps(data, ensure_ascii=False, indent=2))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.replace(temporary, result_path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        with self._lock:
            self._results[task_id] = result

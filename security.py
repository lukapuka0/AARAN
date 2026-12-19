"""Central policy decisions for AARAN actions.

This layer controls AARAN's tool behavior. It is not an operating-system
sandbox: child Python processes still inherit the current user's permissions.
"""

from pathlib import Path
import unicodedata
import threading
from uuid import uuid4


class PermissionRequestError(PermissionError):
    """A permission prompt could not produce a valid user decision."""

    def __init__(self, request_id, operation_type, target_path, cause):
        super().__init__(f"Permission prompt failed ({type(cause).__name__}).")
        self.request_id = request_id
        self.operation_type = operation_type
        self.target_path = str(target_path)
        self.error_type = type(cause).__name__


_interactive_input_lock = threading.RLock()


def serialized_input(prompt=""):
    """Read one CLI prompt at a time across application and worker threads.

    This prevents competing stdin reads but does not marshal prompts to the
    main/UI thread; a GUI frontend should replace this with an owner-thread
    request queue.
    """
    with _interactive_input_lock:
        return input(prompt)


class PermissionManager:
    # Every PermissionManager instance shares one prompt lock: repository I/O
    # and agent workers must never read from stdin concurrently.
    MODES = ("observe", "assist", "autonomous")
    MUTATING_ACTIONS = {"workspace_write", "external_write", "delete", "codex_file_change"}
    ALWAYS_CONFIRM = {
        "external_read",
        "external_write",
        "delete",
        "install",
        "windows_settings",
        "shell",
        "cloud_sensitive",
        "codex_file_change",
    }
    EXECUTION_ACTIONS = {"execute_python", "launch_python", "codex_task", "agent_task"}
    CONTROL_ACTIONS = {"codex_cancel", "agent_cancel"}

    def __init__(self, mode="assist", approved_task=False):
        self.mode = mode
        self.approved_task = approved_task

    @staticmethod
    def is_within(path, workspace):
        """Return whether a resolved path is within the resolved workspace."""
        path = Path(path).resolve()
        workspace = Path(workspace).resolve()
        return path == workspace or path.is_relative_to(workspace)

    def authorize(self, action, target=None, workspace=None, sensitive=False):
        """Authorize an action, asking the user when policy requires it.

        ``target`` is included in approval prompts for review. A caller must
        classify paths before calling this method and pass external_* actions
        for paths outside the workspace.
        """
        if self.mode not in self.MODES:
            return False

        # Stopping an active Codex task is a safety control, not permission to
        # execute code; keep it available in every valid mode.
        if action in self.CONTROL_ACTIONS:
            return True

        if action in self.MUTATING_ACTIONS and self.mode == "observe":
            return False
        if action in self.EXECUTION_ACTIONS and self.mode == "observe":
            return False

        if action in {"workspace_read", "workspace_list", "plan"}:
            return True

        if action == "workspace_write":
            if self.approved_task or self.mode == "autonomous":
                return True
            return self._confirm(action, target)

        if action in self.EXECUTION_ACTIONS:
            if self.approved_task:
                return True
            return self._confirm(action, target)

        if action in self.ALWAYS_CONFIRM:
            return self._confirm(action, target)

        return False

    @staticmethod
    def _escape_prompt_line(line):
        escaped = []
        for char in line:
            category = unicodedata.category(char)
            if category in {"Cc", "Cf", "Cs", "Zl", "Zp", "Cn"}:
                escaped.append(f"\\u{ord(char):04x}" if ord(char) <= 0xFFFF else f"\\U{ord(char):08x}")
            else:
                escaped.append(char)
        return "".join(escaped)

    @staticmethod
    def _safe_prompt_target(target):
        """Render untrusted target/diff text without terminal control effects."""
        return "\n".join(
            "  | " + PermissionManager._escape_prompt_line(line)
            for line in str(target).split("\n")
        )

    @staticmethod
    def _confirm(action, target=None):
        if action == "cloud_sensitive":
            prefix = "AARAN wants to send this request's content to cloud model"
        else:
            prefix = f"\nAARAN requests approval for {action}."
        if target is not None:
            if action == "cloud_sensitive" and "\n" not in str(target):
                prefix += " for " + PermissionManager._escape_prompt_line(str(target))
            else:
                prefix += "\nExact target or proposal text (control characters are escaped):\n"
                prefix += PermissionManager._safe_prompt_target(target)
        if action == "cloud_sensitive":
            prefix += ". It may contain private information."
        answer = serialized_input(prefix + "\nAllow this action? (y/n): ").strip().lower()
        return answer == "y"

    def authorize_path(self, path, workspace, operation):
        return self.authorize_task_path(path, workspace, operation)

    def authorize_task_path(self, path, workspace, operation, *, task_id=None, on_permission_event=None, require_explicit=False):
        """Classify a path operation and request permission consistently."""
        resolved = Path(path).resolve()
        inside = self.is_within(resolved, workspace)
        if operation in {"read", "list"}:
            action = "workspace_read" if inside else "external_read"
        elif operation == "write":
            action = "workspace_write" if inside else "external_write"
        elif operation == "delete":
            action = "delete"
        else:
            return False
        request = {
            "task_id": str(task_id) if task_id is not None else None,
            "operation_type": operation,
            "target_path": str(resolved),
            "request_id": str(uuid4()),
            "approval_status": "pending",
        }
        self._emit_permission_event(on_permission_event, "permission_request", request)
        try:
            if require_explicit and action == "workspace_write":
                # Autonomous mode intentionally permits writes; in assist mode,
                # neither plan approval nor approved_task grants staging writes.
                if self.mode == "autonomous":
                    approved = True
                elif self.mode == "observe":
                    approved = False
                elif self.mode == "assist":
                    approved = self._confirm(action, resolved)
                else:
                    approved = False
            else:
                approved = self.authorize(action, target=resolved, workspace=workspace)
        except (Exception, KeyboardInterrupt) as error:
            request["approval_status"] = "error"
            request["error_type"] = type(error).__name__
            self._emit_permission_event(on_permission_event, "permission_decision", request)
            request["outcome"] = "error"
            self._emit_permission_event(on_permission_event, "permission_outcome", request)
            raise PermissionRequestError(
                request["request_id"], operation, resolved, error
            ) from error
        request["approval_status"] = "approved" if approved else "denied"
        self._emit_permission_event(on_permission_event, "permission_decision", request)
        request["outcome"] = "authorized" if approved else "denied"
        self._emit_permission_event(on_permission_event, "permission_outcome", request)
        return approved

    @staticmethod
    def _emit_permission_event(callback, event_type, request):
        if callback is not None:
            callback(event_type, dict(request))


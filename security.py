"""Central policy decisions for AARAN actions.

This layer controls AARAN's tool behavior. It is not an operating-system
sandbox: child Python processes still inherit the current user's permissions.
"""

from pathlib import Path


class PermissionManager:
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
    EXECUTION_ACTIONS = {"execute_python", "launch_python", "codex_task"}
    CONTROL_ACTIONS = {"codex_cancel"}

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
    def _confirm(action, target=None):
        scope = f" for {target}" if target is not None else ""
        if action == "cloud_sensitive":
            prompt = (
                "AARAN wants to send this request's content to cloud model"
                f"{scope}. It may contain private information. Allow sending? (y/n): "
            )
        else:
            prompt = (
                f"\nAARAN requests approval for {action}{scope}. "
                "Allow this action? (y/n): "
            )
        answer = input(
            prompt
        ).strip().lower()
        return answer == "y"

    def authorize_path(self, path, workspace, operation):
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
        return self.authorize(action, target=resolved, workspace=workspace)


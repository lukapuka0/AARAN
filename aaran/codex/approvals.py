"""Translate Codex App Server approval requests into central AARAN policy."""

from pathlib import Path

from .patches import PatchError, _safe_relative_from_event


_MAX_DIFF_CHARS = 16000


class PermissionManagerBridge:
    def __init__(self, permission_manager, workspace, live_workspace=None):
        self.permissions = permission_manager
        self.workspace = Path(workspace).resolve()
        self.live_workspace = Path(live_workspace).resolve() if live_workspace is not None else None
        if self.live_workspace is not None and (
            self.workspace == self.live_workspace
            or self.workspace.is_relative_to(self.live_workspace)
            or self.live_workspace.is_relative_to(self.workspace)
        ):
            raise ValueError("Codex workspace must be separate from the live project.")
        self._pending_changes = {}

    def observe(self, event):
        """Cache the proposed diff emitted before a file-change approval RPC."""
        if event.get("method") not in {"item/started", "item/updated"}:
            return
        params = event.get("params") or {}
        item = params.get("item") or {}
        if item.get("type") != "fileChange" or not item.get("id"):
            return
        changes = item.get("changes")
        if isinstance(changes, list) and changes:
            self._pending_changes[str(item["id"])] = [dict(change) if isinstance(change, dict) else change for change in changes]

    def approve(self, method, params):
        """Return an App Server decision; malformed/unknown requests are denied."""
        if method == "item/commandExecution/requestApproval":
            return self._command(params)
        if method == "item/fileChange/requestApproval":
            return self._file_changes(params)
        if method == "item/permissions/requestApproval":
            return self._permission_request(params)
        return {"decision": "decline"}

    def __call__(self, method, params):
        return self.approve(method, params)

    def _command(self, params):
        # A command can name files outside cwd and spawn arbitrary descendants.
        # The patch approval boundary cannot mediate those writes, so command
        # execution stays disabled until a separately verified OS boundary and
        # a constrained command policy exist.
        return {"decision": "decline"}

    def _file_changes(self, params):
        item_id = params.get("itemId")
        pending = self._pending_changes.pop(str(item_id), None) if item_id is not None else None
        changes = params.get("changes")
        if pending is not None and isinstance(changes, list) and changes != pending:
            return {"decision": "decline"}
        if not isinstance(changes, list):
            changes = pending
        if not isinstance(changes, list) or not changes:
            return {"decision": "decline"}
        for change in changes:
            if not isinstance(change, dict):
                return {"decision": "decline"}
            raw_path = change.get("path") or change.get("filePath")
            if not raw_path:
                return {"decision": "decline"}
            try:
                relative_path = _safe_relative_from_event(raw_path, self.workspace)
            except (PatchError, OSError, TypeError, ValueError):
                return {"decision": "decline"}
            diff = change.get("diff")
            if not isinstance(diff, str) or not diff.strip() or "\x00" in diff or len(diff) > _MAX_DIFF_CHARS:
                return {"decision": "decline"}
            kind = str(change.get("kind") or change.get("type") or change.get("status") or "").lower()
            if kind not in {"add", "added", "update", "updated", "delete", "deleted", "remove", "removed"}:
                return {"decision": "decline"}
            target = self.workspace / relative_path
            operation = "delete" if kind in {"delete", "deleted", "remove", "removed"} else "write"
            if operation == "delete":
                # Codex deletions remain explicitly approved through the central policy.
                permitted = self.permissions.authorize(
                    "delete", target=f"Codex deletion {target}\n\nProposed diff:\n{diff}"
                )
            else:
                # Always-confirm action, including Autonomous/approved-task mode.
                permitted = self.permissions.authorize(
                    "codex_file_change",
                    target=f"Codex {kind} {target}\n\nProposed diff:\n{diff}",
                )
            if not permitted:
                return {"decision": "decline"}
        return {"decision": "accept"}

    def _permission_request(self, params):
        denied = {"permissions": {}, "scope": "turn"}
        requested = params.get("permissions")
        if not isinstance(requested, dict):
            return denied
        filesystem = requested.get("fileSystem")
        if not isinstance(filesystem, dict):
            return denied
        # This integration grants no write capability. Diffs are mediated one at a time.
        if filesystem.get("write"):
            return denied
        approved = {}
        cwd = params.get("cwd") or str(self.workspace)
        for key, operation in (("read", "read"),):
            paths = filesystem.get(key, [])
            if not isinstance(paths, list):
                return denied
            approved_paths = []
            for raw_path in paths:
                try:
                    candidate = Path(raw_path)
                    target = (candidate if candidate.is_absolute() else Path(cwd) / candidate).resolve()
                except (OSError, TypeError, ValueError):
                    continue
                if self.permissions.authorize_path(target, self.workspace, operation):
                    approved_paths.append(str(target))
            if approved_paths:
                approved[key] = approved_paths
        if not approved:
            return {"permissions": {}, "scope": "turn"}
        # Limit grant lifetime to this operation; never accept a persistent session grant.
        return {"permissions": {"fileSystem": approved}, "scope": "turn"}

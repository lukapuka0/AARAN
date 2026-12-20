"""Permission-checked per-task staging workspaces for local agent adapters."""

from __future__ import annotations

import difflib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import unicodedata


class AgentWorkspaceError(RuntimeError):
    """A local agent workspace request was unsafe or could not be completed."""


_SKIP_DIRS = {
    ".git", ".codex", ".agents", ".aws", ".ssh", ".gnupg", ".kube", ".azure", ".docker", ".venv", "venv", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "taskstate",
    "agentworkspaces", "codexworkspaces", "patchrollback", "backups",
}
_SKIP_FILES = {
    "task_plan.json", "auth.json", "secrets.json", ".netrc", ".npmrc", ".pypirc",
    "id_rsa", "id_ed25519", "known_hosts",
}
_SECRET_ASSIGNMENT = re.compile(
    r"(?im)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|passwd|secret[_-]?key|private[_-]?key)\b\s*[:=]\s*['\"]?"
    r"([^\s'\",;]{16,})"
)
_SECRET_TOKEN = re.compile(r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{24,})\b")
_PLACEHOLDER = re.compile(r"(?i)(example|sample|placeholder|dummy|changeme|never-log|not-a-real|your[_-]|replace[_-]?me|test[_-]?key)")
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_TREE_BYTES = 128 * 1024 * 1024
_MAX_FILES = 10000
_MAX_TOOL_FILE_BYTES = 1 * 1024 * 1024
_MAX_LIST_ENTRIES = 2000


def _reparse(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _skip_name(name, is_dir):
    lowered = name.casefold()
    if lowered in {item.casefold() for item in _SKIP_DIRS}:
        return True
    if lowered in {item.casefold() for item in _SKIP_FILES}:
        return True
    if lowered.startswith(".env") or lowered.endswith((".pem", ".p12", ".pfx", ".key", ".token", ".credentials", ".sqlite", ".db")):
        return True
    if lowered.endswith((".p8", ".jks")) or lowered.startswith(("token.", "tokens.", "access_token.", "refresh_token.", "client_secret.", "credentials.", "secret.")):
        return True
    if any(marker in lowered for marker in ("credential", "private_key", "api_key", "api-key", "apikey", "access_token", "refresh_token", "client_secret")):
        return True
    if lowered in {"secret", "secrets", "token", "tokens", "private_key"}:
        return True
    return bool(is_dir and lowered in {"env", "environment"})


def _safe_relative(relative, allow_protected=False):
    if not isinstance(relative, str) or not relative or "\\" in relative or ":" in relative:
        raise AgentWorkspaceError("File path must be a non-empty workspace-relative POSIX path.")
    if any(unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for ch in relative):
        raise AgentWorkspaceError("Control characters are not allowed in workspace paths.")
    path = PurePosixPath(relative)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise AgentWorkspaceError("Absolute and traversal paths are not allowed.")
    for part in path.parts:
        device_name = part.split(".", 1)[0].rstrip(" .").upper()
        if part.endswith((".", " ")) or any(char in part for char in '<>"|?*') or device_name in _WINDOWS_DEVICES:
            raise AgentWorkspaceError("Windows-reserved and ambiguous path components are not allowed.")
    if path.parts[0].casefold() in {".git", ".codex", ".agents", "agentworkspaces", "codexworkspaces"}:
        raise AgentWorkspaceError("This workspace path is protected.")
    lowered = {part.casefold() for part in path.parts}
    if not allow_protected and lowered.intersection({"security", "permissions", "permission_manager", "permissionmanager"}):
        raise AgentWorkspaceError("Security and permission files are protected from agent changes.")
    if not allow_protected and path.name.casefold() == "security.py":
        raise AgentWorkspaceError("Security files are protected from agent changes.")
    return path


def _lf_lines(text):
    """Match Git's LF boundaries, even for CR or Unicode inside a line."""
    pieces = text.split("\n")
    lines = [piece + "\n" for piece in pieces[:-1]]
    if pieces[-1]:
        lines.append(pieces[-1])
    return lines


def _selected_source_paths(source_paths):
    if not isinstance(source_paths, (list, tuple)) or not 1 <= len(source_paths) <= 16:
        raise AgentWorkspaceError("Select between 1 and 16 project files.")
    selected = set()
    seen = set()
    for raw in source_paths:
        path = _safe_relative(raw)
        if (path.as_posix() != raw or _protected(raw)
                or any(_skip_name(part, index < len(path.parts) - 1)
                       for index, part in enumerate(path.parts))):
            raise AgentWorkspaceError("Select only canonical, supported project file paths.")
        key = raw.casefold()
        if key in seen:
            raise AgentWorkspaceError("Selected project paths must be unique.")
        seen.add(key)
        selected.add(raw)
    return frozenset(selected)


class TaskWorkspace:
    """An isolated project snapshot with confined, permission-checked file tools."""

    def __init__(self, task_directory, source_root, root, baseline, permissions, task_id=None, on_permission_event=None):
        self.task_directory = Path(task_directory).resolve()
        self.source_root = Path(source_root).resolve()
        self.root = Path(root).resolve()
        self.baseline = dict(baseline)
        self.permissions = permissions
        self.task_id = str(task_id) if task_id is not None else self.task_directory.name
        self.on_permission_event = on_permission_event
        self._last_permission_request_id = None

    def _authorize_path(self, path, workspace, operation):
        self._captured_request_id = None
        self._last_permission_request_id = None
        task_authorizer = getattr(self.permissions, "authorize_task_path", None)
        if callable(task_authorizer):
            request = {}

            def capture(event_type, payload):
                if event_type == "permission_request":
                    request["request_id"] = payload.get("request_id")
                    self._captured_request_id = request["request_id"]
                if self.on_permission_event is not None:
                    self.on_permission_event(event_type, payload)

            return task_authorizer(
                path, workspace, operation, task_id=self.task_id,
                on_permission_event=capture,
                require_explicit=(operation == "write"),
            )
        return self.permissions.authorize_path(path, workspace, operation)

    def _emit_operation_outcome(self, request_id, operation, target, outcome, error=None):
        if not request_id or self.on_permission_event is None:
            return
        payload = {
            "task_id": self.task_id,
            "operation_type": operation,
            "target_path": str(target),
            "request_id": request_id,
            "operation_outcome": outcome,
        }
        if error is not None:
            payload["error_type"] = type(error).__name__
        self.on_permission_event("operation_outcome", payload)

    def consume_permission_request_id(self):
        request_id = self._last_permission_request_id
        self._last_permission_request_id = None
        return request_id

    @classmethod
    def create_or_open(cls, task_id, source_root, workspace_parent, permissions, on_permission_event=None,
                       *, source_paths=None):
        """Open a task, or import a trusted caller's explicit file selection once.

        Selection narrows source imports only. It does not authorize file
        reads, grant tool permissions, or allow changes to the live source.
        """
        selected = _selected_source_paths(source_paths) if source_paths is not None else None
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(task_id)):
            raise AgentWorkspaceError("Invalid AARAN task id for workspace assignment.")
        source = Path(source_root).absolute()
        if os.name == "nt" and str(source).startswith("\\\\"):
            raise AgentWorkspaceError("Network-share project roots are not allowed for local agent staging.")
        if any(_reparse(item) for item in (source, *source.parents) if item.exists()):
            raise AgentWorkspaceError("Assigned source workspace cannot traverse a symlink or reparse point.")
        source = source.resolve(strict=True)
        if not source.is_dir():
            raise AgentWorkspaceError("Assigned source workspace must be a directory.")
        parent = Path(workspace_parent).expanduser().absolute()
        if os.name == "nt" and str(parent).startswith("\\\\"):
            raise AgentWorkspaceError("Network-share storage is not allowed for local agent workspaces.")
        if any(_reparse(item) for item in (parent, *parent.parents) if item.exists()):
            raise AgentWorkspaceError("Agent workspace parent cannot traverse a symlink or reparse point.")
        resolved_parent = parent.resolve(strict=False)
        if resolved_parent == source or resolved_parent.is_relative_to(source) or source.is_relative_to(resolved_parent):
            raise AgentWorkspaceError("Staging workspaces must be separate from the assigned project.")
        parent.mkdir(parents=True, exist_ok=True)
        if _reparse(parent):
            raise AgentWorkspaceError("Agent workspace parent cannot be a symlink or reparse point.")
        parent = parent.resolve(strict=True)
        if parent == source or parent.is_relative_to(source) or source.is_relative_to(parent):
            raise AgentWorkspaceError("Staging workspaces must be separate from the assigned project.")
        task_directory = parent / str(task_id)
        if task_directory.exists():
            if selected is not None:
                raise AgentWorkspaceError("An explicit source selection requires a new task workspace.")
            return cls._open(task_directory, source, permissions, on_permission_event)
        task_directory.mkdir()
        try:
            baseline = cls._copy_source(source, task_directory / "baseline", permissions, selected)
            working_root = task_directory / "workspace"
            working_root.mkdir()
            for relative, content in baseline.items():
                target = working_root.joinpath(*PurePosixPath(relative).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            return cls(task_directory, source, working_root, baseline, permissions, task_id, on_permission_event)
        except Exception as error:
            shutil.rmtree(task_directory, ignore_errors=True)
            raise

    @classmethod
    def _copy_source(cls, source, target_root, permissions, selected=None):
        target_root.mkdir(parents=True, exist_ok=False)
        baseline = {}
        total = 0
        selected_parents = ({parent.as_posix() for path in selected
                             for parent in PurePosixPath(path).parents} if selected is not None else None)
        for current, dirnames, filenames in os.walk(source, topdown=True, followlinks=False):
            current_path = Path(current)
            retained = []
            for name in dirnames:
                item = current_path / name
                if selected_parents is not None and item.relative_to(source).as_posix() not in selected_parents:
                    continue
                if _skip_name(name, True):
                    continue
                if _reparse(item):
                    raise AgentWorkspaceError(f"Assigned project contains an unsupported linked directory: {item.relative_to(source)}")
                retained.append(name)
            dirnames[:] = retained
            for name in filenames:
                item = current_path / name
                relative = item.relative_to(source).as_posix()
                if selected is not None and relative not in selected:
                    continue
                if _skip_name(name, False):
                    continue
                if _reparse(item):
                    raise AgentWorkspaceError(f"Assigned project contains an unsupported linked file: {item.relative_to(source)}")
                try:
                    info = item.stat(follow_symlinks=False)
                    if not item.is_file() or info.st_nlink > 1:
                        raise AgentWorkspaceError(f"Assigned project contains an unsupported file type: {item.relative_to(source)}")
                    if info.st_size > _MAX_FILE_BYTES:
                        raise AgentWorkspaceError(f"Assigned project file exceeds the snapshot limit: {item.relative_to(source)}")
                    if not permissions.authorize_path(item, source, "read"):
                        raise PermissionError("Permission denied while reading the assigned workspace.")
                    content = item.read_bytes()
                except (OSError, PermissionError) as error:
                    if isinstance(error, PermissionError):
                        raise
                    raise AgentWorkspaceError(f"Could not snapshot assigned file: {type(error).__name__}") from error
                try:
                    text = content.decode("utf-8")
                    if "\x00" in text:
                        continue
                except UnicodeDecodeError:
                    # Binary assets are omitted from both the model context and patch set.
                    continue
                if _has_credential(text):
                    raise AgentWorkspaceError(f"Potential credential material was found in assigned file {item.relative_to(source)}; values were suppressed.")
                _safe_relative(relative, allow_protected=True)
                if _protected(relative):
                    # Keep AARAN's controls out of the agent's copy entirely.
                    continue
                total += len(content)
                if total > _MAX_TREE_BYTES or len(baseline) >= _MAX_FILES:
                    raise AgentWorkspaceError("Assigned project exceeds the workspace snapshot limits.")
                baseline[relative] = content
                destination = target_root.joinpath(*PurePosixPath(relative).parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
        if selected is not None and baseline.keys() != selected:
            raise AgentWorkspaceError("Every selected path must be an available supported text file.")
        return baseline

    @classmethod
    def _open(cls, task_directory, source, permissions, on_permission_event=None):
        if _reparse(task_directory) or not task_directory.is_dir():
            raise AgentWorkspaceError("Existing task workspace was replaced or redirected.")
        baseline_root = task_directory / "baseline"
        working_root = task_directory / "workspace"
        if _reparse(baseline_root) or _reparse(working_root) or not baseline_root.is_dir() or not working_root.is_dir():
            raise AgentWorkspaceError("Existing task workspace is incomplete or redirected.")
        baseline = {}
        total = 0
        for current, dirnames, filenames in os.walk(baseline_root, topdown=True, followlinks=False):
            current_path = Path(current)
            for dirname in dirnames:
                if _reparse(current_path / dirname):
                    raise AgentWorkspaceError("Task baseline contains a linked directory.")
            for filename in filenames:
                item = current_path / filename
                if _reparse(item) or not item.is_file():
                    raise AgentWorkspaceError("Task baseline contains an unsupported file.")
                relative = item.relative_to(baseline_root).as_posix()
                if len(baseline) >= _MAX_FILES:
                    raise AgentWorkspaceError("Saved baseline exceeds the workspace snapshot file limit.")
                budget = min(_MAX_FILE_BYTES, _MAX_TREE_BYTES - total)
                with item.open("rb") as handle:
                    content = handle.read(budget + 1)
                if len(content) > budget:
                    raise AgentWorkspaceError("Saved baseline exceeds the workspace snapshot byte limit.")
                total += len(content)
                baseline[relative] = content
        return cls(task_directory, source, working_root, baseline, permissions, task_directory.name, on_permission_event)

    def resolve(self, relative, operation, authorize=True):
        safe = _safe_relative(relative)
        target = self.root.joinpath(*safe.parts)
        try:
            resolved = target.resolve(strict=False)
            if not resolved.is_relative_to(self.root):
                raise AgentWorkspaceError("Workspace path escaped its assigned root.")
            current = self.root
            for part in safe.parts:
                current = current / part
                if _reparse(current):
                    raise AgentWorkspaceError("Symlink and reparse-point paths are not allowed.")
        except OSError as error:
            raise AgentWorkspaceError("Workspace path could not be resolved safely.") from error
        if operation == "write" and _protected(safe.as_posix()):
            raise AgentWorkspaceError("Security and AARAN agent-control files are protected from changes.")
        if authorize:
            try:
                approved = self._authorize_path(resolved, self.root, operation)
                self._last_permission_request_id = getattr(self, "_captured_request_id", None)
                self._captured_request_id = None
            except PermissionError as error:
                request_id = getattr(error, "request_id", None) or getattr(self, "_captured_request_id", None)
                self._last_permission_request_id = request_id
                self._captured_request_id = None
                self._emit_operation_outcome(request_id, operation, resolved, "failed", error)
                raise
            if not approved:
                request_id = self._last_permission_request_id
                error = PermissionError(f"Permission denied for workspace {operation}.")
                error.request_id = request_id
                self._emit_operation_outcome(request_id, operation, resolved, "failed", error)
                raise error
        return resolved

    def list_files(self, relative=""):
        if relative == "":
            directory = self.root
            try:
                approved = self._authorize_path(directory, self.root, "list")
                self._last_permission_request_id = getattr(self, "_captured_request_id", None)
                self._captured_request_id = None
            except PermissionError as error:
                request_id = getattr(error, "request_id", None) or getattr(self, "_captured_request_id", None)
                self._last_permission_request_id = request_id
                self._captured_request_id = None
                self._emit_operation_outcome(request_id, "list", directory, "failed", error)
                raise
            if not approved:
                error = PermissionError("Permission denied for workspace list.")
                error.request_id = self._last_permission_request_id
                self._emit_operation_outcome(self._last_permission_request_id, "list", directory, "failed", error)
                raise error
        else:
            directory = self.resolve(relative, "list")
        request_id = self._last_permission_request_id
        try:
            if not directory.is_dir():
                raise AgentWorkspaceError("Requested workspace path is not a directory.")
            output = []

            def append_entry(entry):
                if len(output) >= _MAX_LIST_ENTRIES:
                    raise AgentWorkspaceError("Workspace listing exceeds the supported limit.")
                output.append(entry)

            for current, dirnames, filenames in os.walk(directory, topdown=True, followlinks=False):
                base = Path(current)
                retained = []
                for name in dirnames:
                    item = base / name
                    if _reparse(item):
                        raise AgentWorkspaceError("Workspace contains a linked directory.")
                    retained.append(name)
                    append_entry(item.relative_to(self.root).as_posix() + "/")
                dirnames[:] = retained
                for name in filenames:
                    item = base / name
                    if _reparse(item):
                        raise AgentWorkspaceError("Workspace contains a linked file.")
                    append_entry(item.relative_to(self.root).as_posix())
            result = sorted(output)
        except Exception as error:
            self._emit_operation_outcome(request_id, "list", directory, "failed", error)
            raise
        self._emit_operation_outcome(request_id, "list", directory, "succeeded")
        return result

    def read_file(self, relative):
        target = self.resolve(relative, "read")
        request_id = self._last_permission_request_id
        try:
            if not target.is_file() or target.stat().st_size > _MAX_TOOL_FILE_BYTES:
                raise AgentWorkspaceError("Only regular workspace files up to 1 MB can be read.")
            result = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            failure = AgentWorkspaceError("Only UTF-8 text workspace files can be read.")
            self._emit_operation_outcome(request_id, "read", target, "failed", failure)
            raise failure from error
        except Exception as error:
            self._emit_operation_outcome(request_id, "read", target, "failed", error)
            raise
        self._emit_operation_outcome(request_id, "read", target, "succeeded")
        return result

    def write_file(self, relative, content):
        if not isinstance(content, str) or len(content.encode("utf-8")) > _MAX_TOOL_FILE_BYTES:
            raise AgentWorkspaceError("Workspace writes must be UTF-8 text no larger than 1 MB.")
        target = self.resolve(relative, "write")
        request_id = self._last_permission_request_id
        try:
            if target.exists() and not target.is_file():
                raise AgentWorkspaceError("Workspace writes may only target regular files.")
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.parent.resolve().is_relative_to(self.root):
                raise AgentWorkspaceError("Workspace parent escaped its assigned root.")
            if any(_reparse(parent) for parent in (target.parent, *target.parent.parents) if parent != self.root.parent):
                raise AgentWorkspaceError("Workspace write traversed a linked path.")
            target = self.resolve(relative, "write", authorize=False)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=target.parent, prefix=".aaran-", suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            if _reparse(target) or (target.exists() and not target.is_file()):
                raise AgentWorkspaceError("Workspace target changed to an unsupported path.")
            os.replace(temporary, target)
        except Exception as error:
            if "temporary" in locals():
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            self._emit_operation_outcome(request_id, "write", target, "failed", error)
            raise
        self._emit_operation_outcome(request_id, "write", target, "succeeded")
        return {"path": relative, "bytes_written": len(content.encode("utf-8"))}

    def create_change_set(self):
        current = {}
        for relative in self.list_files():
            if relative.endswith("/"):
                continue
            path = self.resolve(relative, "read")
            content = path.read_bytes()
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError as error:
                raise AgentWorkspaceError(f"Changed deliverable is not UTF-8 text: {relative}") from error
            if _has_credential(text):
                raise AgentWorkspaceError(f"Potential credential material detected in generated file {relative}; values were suppressed.")
            current[relative] = content
        patch_lines = []
        changed = []
        for relative in sorted(set(self.baseline) | set(current)):
            before = self.baseline.get(relative)
            after = current.get(relative)
            if before == after:
                continue
            changed.append(relative)
            old_lines = _lf_lines((before or b"").decode("utf-8"))
            new_lines = _lf_lines((after or b"").decode("utf-8"))
            for line in difflib.unified_diff(
                old_lines, new_lines,
                fromfile=f"a/{relative}" if before is not None else "/dev/null",
                tofile=f"b/{relative}" if after is not None else "/dev/null",
            ):
                if line.endswith("\n"):
                    patch_lines.append(line)
                else:
                    # Separate adjacent hunk lines without changing file bytes.
                    patch_lines.extend((line, "\n\\ No newline at end of file\n"))
        patch_path = self.task_directory / "changes.patch"
        if _reparse(self.task_directory) or _reparse(patch_path):
            raise AgentWorkspaceError("Change-set storage was redirected.")
        if patch_path.exists() and patch_path.stat().st_nlink > 1:
            raise AgentWorkspaceError("Change-set storage is unexpectedly hard-linked.")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=self.task_directory, prefix=".change-set-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write("".join(patch_lines))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.replace(temporary, patch_path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return patch_path, tuple(changed)


def _protected(relative):
    path = PurePosixPath(relative)
    parts = {part.casefold() for part in path.parts}
    normalized = path.as_posix().casefold()
    if path.name.casefold() == "security.py":
        return True
    if parts.intersection({"security", "permissions", "permission_manager", "permissionmanager"}):
        return True
    return bool(
        normalized == "agent.py"
        or normalized.startswith("aaran/agents/")
        or normalized.startswith("aaran/codex/")
        or normalized in {"aaran/tasks/orchestrator.py", "aaran/tasks/planning.py"}
    )


def _has_credential(text):
    return bool(
        _SECRET_TOKEN.search(text)
        or any(len(match.group(1)) >= 20 and not _PLACEHOLDER.search(match.group(1)) for match in _SECRET_ASSIGNMENT.finditer(text))
        or _PRIVATE_KEY.search(text)
    )

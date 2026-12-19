"""Disposable per-task copies of the AARAN tree (not an OS sandbox)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tempfile
from dataclasses import dataclass
import re


_SKIP_DIRS = {
    ".git", ".codex", ".sandbox", ".sandbox-secrets", "backups",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", "venv", "env", "ENV", "node_modules", "CodexHome",
    ".codex-home", "sandboxes", "sandbox", "taskstate", "codexworkspaces",
    "patchrollback", "patchtemp",
}
_SKIP_FILES = {
    "task_plan.json", "main_backup.py", "secrets.json", "auth.json",
    ".npmrc", ".pypirc", ".netrc", "id_rsa", "id_ed25519",
}
_SENSITIVE_NAMES = {
    "secret", "secrets", ".secrets", "credential", "credentials",
    "token", "tokens", "api_key", "apikey", "private_key",
}
_SKIP_SUFFIXES = {
    ".log", ".bak", ".backup", ".credentials", ".token", ".pyc", ".pyo",
    ".tmp", ".aaran-tmp", ".sqlite", ".sqlite3", ".db",
}
_MAX_SNAPSHOT_FILE_BYTES = 8 * 1024 * 1024
_SECRET_ASSIGNMENT = re.compile(
    r"(?im)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|passwd|secret[_-]?key|private[_-]?key)\b\s*[:=]\s*['\"]?"
    r"([^\s'\",;]{12,})"
)
_SECRET_TOKEN = re.compile(
    r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|"
    r"sk-(?:proj-)?[A-Za-z0-9_-]{24,})\b"
)
_PRIVATE_KEY_HEADER = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PLACEHOLDER = re.compile(r"(?i)(example|sample|placeholder|dummy|changeme|your[_-]|replace[_-]?me|test[_-]?key)")


class WorkspaceError(RuntimeError):
    """Workspace creation or inspection failed closed."""


def is_reparse_point(path: Path) -> bool:
    """Detect symlinks and Windows reparse points without following them."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if path.is_symlink():
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & 0x400)


def _is_skipped_name(name: str, is_directory: bool) -> bool:
    lowered = name.lower()
    if lowered in {item.lower() for item in _SKIP_DIRS} or lowered in {item.lower() for item in _SKIP_FILES}:
        return True
    if (
        lowered in _SENSITIVE_NAMES
        or any(marker in lowered for marker in ("api_key", "api-key", "apikey", "credential", "private_key"))
        or lowered.startswith(("private_key.", "credentials.", "token.", "secret.", "access_token.", "client_secret."))
        or lowered.endswith((".pem", ".p12", ".pfx", ".key"))
    ):
        return True
    if lowered.startswith(".env"):
        return True
    if lowered == "credentials" or lowered.endswith(tuple(_SKIP_SUFFIXES)):
        return True
    return bool(is_directory and lowered == "codexhome")


@dataclass(frozen=True)
class SnapshotEntry:
    sha256: str
    content: bytes
    mode: int


@dataclass(frozen=True)
class DisposableWorkspace:
    live_root: Path
    path: Path
    task_directory: Path
    workspace_parent: Path
    snapshot: dict[str, SnapshotEntry]
    excluded_paths: tuple[str, ...] = ()
    unscanned_paths: tuple[str, ...] = ()

    @classmethod
    def create(cls, live_root, task_id, workspace_parent=None):
        live_input = Path(live_root).absolute()
        if is_reparse_point(live_input):
            raise WorkspaceError("Live project root cannot be a reparse point.")
        live_root = live_input.resolve(strict=True)
        if not live_root.is_dir():
            raise WorkspaceError("Live project root must be a normal directory.")
        if workspace_parent is None:
            local_app_data = os.environ.get("LOCALAPPDATA")
            if not local_app_data:
                raise WorkspaceError("LOCALAPPDATA is unavailable; refusing an in-project task workspace.")
            workspace_parent = Path(local_app_data) / "AARAN" / "CodexWorkspaces"
        workspace_parent = Path(workspace_parent).expanduser().resolve()
        if workspace_parent == live_root or workspace_parent.is_relative_to(live_root) or live_root.is_relative_to(workspace_parent):
            raise WorkspaceError("Disposable workspace storage must be separate from the live project.")
        workspace_parent.mkdir(parents=True, exist_ok=True)
        if is_reparse_point(workspace_parent):
            raise WorkspaceError("Disposable workspace parent cannot be a reparse point.")

        snapshot = _capture_tree(live_root, reject_links=True)
        excluded_paths = set(_list_excluded_paths(live_root))
        suspected = []
        unscanned = []
        for relative, entry in tuple(snapshot.items()):
            try:
                text = entry.content.decode("utf-8")
                if "\x00" in text:
                    raise UnicodeDecodeError("utf-8", entry.content, 0, 1, "binary NUL")
            except UnicodeDecodeError:
                # Do not silently give unscannable binary content to the worker.
                unscanned.append(relative)
                excluded_paths.add(relative)
                snapshot.pop(relative)
                continue
            if (
                _PRIVATE_KEY_HEADER.search(text)
                or _SECRET_TOKEN.search(text)
                or any(
                    len(match.group(1)) >= 16 and not _PLACEHOLDER.search(match.group(1))
                    for match in _SECRET_ASSIGNMENT.finditer(text)
                )
            ):
                suspected.append(relative)
        if suspected:
            names = ", ".join(suspected[:20])
            raise WorkspaceError(
                "Potential credential material was found in project file(s): "
                f"{names}. Values were suppressed. Review/exclude these files before workspace creation."
            )
        task_dir = Path(tempfile.mkdtemp(prefix=f"aaran-{_safe_task_id(task_id)}-", dir=workspace_parent))
        work_root = task_dir / "workspace"
        try:
            work_root.mkdir()
            for relative, entry in snapshot.items():
                target = work_root.joinpath(*relative.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(entry.content)
            if work_root.resolve().is_relative_to(live_root):
                raise WorkspaceError("Disposable workspace unexpectedly overlaps the live project.")
            return cls(
                live_root=live_root,
                path=work_root.resolve(),
                task_directory=task_dir.resolve(),
                workspace_parent=workspace_parent.resolve(),
                snapshot=snapshot,
                excluded_paths=tuple(sorted(excluded_paths)),
                unscanned_paths=tuple(sorted(unscanned)),
            )
        except Exception:
            shutil.rmtree(task_dir, ignore_errors=True)
            raise

    def cleanup(self):
        """Remove only this task's newly created workspace directory."""
        task_dir = self.task_directory
        if is_reparse_point(task_dir) or task_dir.parent != self.workspace_parent:
            raise WorkspaceError("Refusing to clean a replaced or redirected task workspace.")
        if task_dir == self.live_root or task_dir.is_relative_to(self.live_root):
            raise WorkspaceError("Refusing to clean a workspace inside the live project.")
        if not task_dir.name.startswith("aaran-"):
            raise WorkspaceError("Refusing to clean an unrecognized task workspace.")
        shutil.rmtree(task_dir)


def _safe_task_id(task_id):
    import re
    clean = re.sub(r"[^A-Za-z0-9_-]", "", str(task_id))[:64]
    return clean or "task"


def _list_excluded_paths(root: Path):
    excluded = []
    for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        retained = []
        for name in dirnames:
            path = current_path / name
            if _is_skipped_name(name, True) or is_reparse_point(path):
                excluded.append(path.relative_to(root).as_posix())
            else:
                retained.append(name)
        dirnames[:] = retained
        for name in filenames:
            path = current_path / name
            if _is_skipped_name(name, False) or is_reparse_point(path):
                excluded.append(path.relative_to(root).as_posix())
    return tuple(sorted(excluded))


def _capture_tree(root: Path, reject_links: bool):
    entries = {}
    for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        kept_dirs = []
        for name in dirnames:
            path = current_path / name
            if _is_skipped_name(name, True):
                continue
            if is_reparse_point(path):
                if reject_links:
                    raise WorkspaceError(f"Project contains a symlink/reparse directory: {path.relative_to(root)}")
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in filenames:
            path = current_path / name
            if _is_skipped_name(name, False):
                continue
            if is_reparse_point(path):
                if reject_links:
                    raise WorkspaceError(f"Project contains a symlink/reparse file: {path.relative_to(root)}")
                continue
            try:
                info = path.stat(follow_symlinks=False)
                if not path.is_file() or info.st_nlink > 1:
                    if reject_links:
                        raise WorkspaceError(f"Project contains an unsupported file type or hard link: {path.relative_to(root)}")
                    continue
                if info.st_size > _MAX_SNAPSHOT_FILE_BYTES:
                    raise WorkspaceError(f"Project file exceeds the snapshot limit: {path.relative_to(root)}")
                content = path.read_bytes()
            except OSError as error:
                raise WorkspaceError(f"Could not snapshot {path.relative_to(root)}: {type(error).__name__}") from error
            relative = path.relative_to(root).as_posix()
            entries[relative] = SnapshotEntry(
                hashlib.sha256(content).hexdigest(), content, info.st_mode
            )
    return entries


def capture_workspace(root: Path):
    """Strict snapshot of a task workspace; links/special files are rejected."""
    return _capture_tree(Path(root).resolve(strict=True), reject_links=True)

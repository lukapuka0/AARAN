"""Immutable diff proposals and host-controlled, transactional patch application."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import tempfile
import threading
import unicodedata
import uuid
import re

from .workspace import SnapshotEntry, capture_workspace, is_reparse_point


MAX_PATCH_FILE_BYTES = 8 * 1024 * 1024
MAX_PATCH_DISPLAY_CHARS = 16_000
MAX_PATCH_FILES = 100
_APPLY_LOCK = threading.RLock()


class PatchError(RuntimeError):
    """Patch validation, approval, application, or rollback failed closed."""


@dataclass(frozen=True)
class FileChange:
    relative_path: str
    operation: str
    before: bytes | None
    after: bytes | None
    before_sha256: str | None
    after_sha256: str | None
    change_id: str
    display: str


@dataclass(frozen=True)
class PatchProposal:
    proposal_id: str
    live_root: str
    changes: tuple[FileChange, ...]
    digest: str


@dataclass(frozen=True)
class PatchApproval:
    proposal_id: str
    proposal_digest: str
    approved_change_ids: frozenset[str]


@dataclass(frozen=True)
class PatchApplyResult:
    proposal_id: str
    applied_paths: tuple[str, ...]
    declined_paths: tuple[str, ...]
    rollback_directory: str | None


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode_text(content: bytes | None, relative_path: str) -> str:
    if content is None:
        return ""
    if len(content) > MAX_PATCH_FILE_BYTES or b"\x00" in content:
        raise PatchError(f"Unsupported or oversized file change: {relative_path}")
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PatchError(f"Non-UTF-8 file changes are not supported: {relative_path}") from error


def _render_diff(relative_path: str, operation: str, before: bytes | None, after: bytes | None) -> str:
    before_text = _decode_text(before, relative_path).splitlines(keepends=True)
    after_text = _decode_text(after, relative_path).splitlines(keepends=True)
    if before_text and not before_text[-1].endswith(("\n", "\r")):
        before_text[-1] += "\n"
    if after_text and not after_text[-1].endswith(("\n", "\r")):
        after_text[-1] += "\n"
    diff = "".join(difflib.unified_diff(
        before_text,
        after_text,
        fromfile=f"before/{relative_path}" if before is not None else "/dev/null",
        tofile=f"after/{relative_path}" if after is not None else "/dev/null",
        lineterm="\n",
    ))
    rendered = (
        f"Proposal operation: {operation.upper()}\n"
        f"Path: {relative_path}\n"
        f"Proposal path: {('/dev/null' if before is None else 'before/' + relative_path)}"
        f" -> {('/dev/null' if after is None else 'after/' + relative_path)}\n"
        f"Change ID: {{change_id}}\n"
        f"{diff}"
    )
    if len(rendered) > MAX_PATCH_DISPLAY_CHARS:
        raise PatchError(f"Change is too large to review safely: {relative_path}")
    return rendered


def _proposal_digest(proposal_id: str, live_root: str, changes: tuple[FileChange, ...]) -> str:
    body = {
        "proposal_id": proposal_id,
        "live_root": live_root,
        "changes": [
            {
                "path": change.relative_path,
                "operation": change.operation,
                "before_sha256": change.before_sha256,
                "after_sha256": change.after_sha256,
                "change_id": change.change_id,
                "display": change.display.replace("{change_id}", change.change_id),
            }
            for change in changes
        ],
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return sha256(encoded)


def build_patch_proposal(live_root, original_snapshot: dict[str, SnapshotEntry], task_workspace) -> PatchProposal:
    """Derive reviewed changes from a disposable workspace against a live snapshot."""
    root = Path(live_root).resolve(strict=True)
    work = Path(task_workspace).resolve(strict=True)
    if root == work or root.is_relative_to(work) or work.is_relative_to(root):
        raise PatchError("Task workspace and live project must be separate trees.")
    current_workspace = capture_workspace(work)
    proposal_id = uuid.uuid4().hex
    changes = []
    all_paths = sorted(set(original_snapshot) | set(current_workspace), key=str.casefold)
    if len(all_paths) > MAX_PATCH_FILES:
        raise PatchError("Task workspace contains too many files for one reviewed proposal.")
    for relative in all_paths:
        before_entry = original_snapshot.get(relative)
        after_entry = current_workspace.get(relative)
        before = before_entry.content if before_entry else None
        after = after_entry.content if after_entry else None
        before_hash = before_entry.sha256 if before_entry else None
        after_hash = after_entry.sha256 if after_entry else None
        if before_hash == after_hash:
            continue
        if before is None and after is None:
            raise PatchError(f"Change cannot be represented safely: {relative}")
        operation = "add" if before is None else "delete" if after is None else "modify"
        if before is not None:
            _decode_text(before, relative)
        if after is not None:
            _decode_text(after, relative)
        change_id = sha256(
            f"{proposal_id}\0{relative}\0{operation}\0{before_hash or '-'}\0{after_hash or '-'}".encode("utf-8")
        )[:24]
        display = _render_diff(relative, operation, before, after)
        changes.append(FileChange(
            relative_path=relative,
            operation=operation,
            before=before,
            after=after,
            before_sha256=before_hash,
            after_sha256=after_hash,
            change_id=change_id,
            display=display.replace("{change_id}", change_id),
        ))
    changes_tuple = tuple(changes)
    return PatchProposal(
        proposal_id=proposal_id,
        live_root=str(root),
        changes=changes_tuple,
        digest=_proposal_digest(proposal_id, str(root), changes_tuple),
    )


def _safe_target(root: Path, relative_path: str, *, allow_missing: bool) -> Path:
    if not isinstance(relative_path, str) or not relative_path or "\x00" in relative_path:
        raise PatchError("Invalid patch path.")
    if ":" in relative_path or relative_path.startswith(("/", "\\")):
        raise PatchError("Absolute, drive-qualified, and alternate-stream paths are not allowed.")
    windows_path = PureWindowsPath(relative_path)
    normalized_text = relative_path.replace("\\", "/")
    raw_parts = normalized_text.split("/")
    posix_path = PurePosixPath(normalized_text)
    if windows_path.is_absolute() or windows_path.drive or any(part in ("", ".", "..") for part in raw_parts):
        raise PatchError("Absolute paths and traversal components are not allowed.")
    if not posix_path.parts:
        raise PatchError("A patch must target a file below the project root.")
    reserved = {"CON", "PRN", "AUX", "NUL"} | {
        f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
    }
    protected = {
        ".git", "backups", "codexhome", ".sandbox-secrets", "credentials",
        "taskstate", "codexworkspaces", "patchrollback", "patchtemp",
    }
    for part in posix_path.parts:
        if part.endswith((".", " ")):
            raise PatchError("Windows paths ending in dots or spaces are ambiguous.")
        if unicodedata.normalize("NFC", part) != part or any(
            unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
            for char in part
        ):
            raise PatchError("Control and non-normalized Unicode path components are not supported.")
        if any(char in '<>:"|?*' for char in part):
            raise PatchError("Windows-invalid and alternate-stream path characters are not allowed.")
        base_name = part.split(".", 1)[0].upper()
        if base_name in reserved:
            raise PatchError("Reserved Windows device names are not allowed.")
        if re.search(r"~[1-9][0-9]*$", base_name):
            raise PatchError("8.3-style short-name aliases are not supported.")
    if any(part.casefold() in protected for part in posix_path.parts):
        raise PatchError("Patch target is in a protected local-only directory.")
    if posix_path.parts[-1].casefold() in {"task_plan.json", "main_backup.py"} or posix_path.parts[-1].lower().startswith(".env"):
        raise PatchError("Patch target is a protected local-only file.")
    cursor = root
    for part in posix_path.parts:
        cursor = cursor / part
        if is_reparse_point(cursor):
            raise PatchError("Symlink and reparse-point paths are not allowed.")
        if cursor.exists() and cursor.is_dir() and cursor != root.joinpath(*posix_path.parts):
            continue
        if cursor.exists() and cursor.is_dir():
            raise PatchError("Patch target must be a regular file, not a directory.")
    resolved = cursor.resolve(strict=False)
    if not resolved.is_relative_to(root) or resolved == root:
        raise PatchError("Patch target escapes the live project root.")
    if resolved.exists():
        if is_reparse_point(resolved) or not resolved.is_file():
            raise PatchError("Patch target is not a normal file.")
        if resolved.stat().st_nlink > 1:
            raise PatchError("Hard-linked patch targets are not supported.")
    elif not allow_missing:
        raise PatchError("Patch target no longer exists.")
    return resolved


def _atomic_replace(path: Path, content: bytes, temp_dir: Path):
    if not path.parent.is_dir():
        raise PatchError("Patch parent directory disappeared before replacement.")
    temp_dir.mkdir(parents=True, exist_ok=True)
    if temp_dir.stat().st_dev != path.parent.stat().st_dev:
        raise PatchError("Atomic replacement storage must be on the live project's volume.")
    handle = tempfile.NamedTemporaryFile(
        mode="wb", dir=temp_dir, prefix="aaran-patch-", suffix=".aaran-tmp", delete=False
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "nt":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            replace = kernel32.ReplaceFileW
            replace.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
            replace.restype = ctypes.c_int
            if not replace(str(path), str(temporary), None, 0, None, None):
                error = ctypes.get_last_error()
                raise OSError(error, "ReplaceFileW failed while preserving the existing file security descriptor.")
        else:
            os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _atomic_create(path: Path, content: bytes, temp_dir: Path):
    if not path.parent.is_dir():
        raise PatchError("Patch parent directory disappeared before creation.")
    temp_dir.mkdir(parents=True, exist_ok=True)
    if temp_dir.stat().st_dev != path.parent.stat().st_dev:
        raise PatchError("Atomic creation storage must be on the live project's volume.")
    handle = tempfile.NamedTemporaryFile(
        mode="wb", dir=temp_dir, prefix="aaran-patch-", suffix=".aaran-tmp", delete=False
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        # Hard-link creation is atomic and fails if another process created the target.
        os.link(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _move_same_volume(source: Path, target: Path):
    if not target.parent.is_dir():
        raise PatchError("Deletion parent directory disappeared before archival.")
    if source.stat().st_dev != target.parent.stat().st_dev:
        raise PatchError("Deletion rollback storage must be on the same volume as the live project.")
    os.replace(source, target)


class PatchApplicationService:
    """Validate, preview, authorize, and transactionally apply one immutable proposal."""

    def __init__(self, live_root, backup_root=None):
        self.live_root = Path(live_root).resolve(strict=True)
        if backup_root is None:
            local_app_data = os.environ.get("LOCALAPPDATA")
            if not local_app_data:
                raise PatchError("LOCALAPPDATA is required for patch rollback storage.")
            backup_root = Path(local_app_data) / "AARAN" / "PatchRollback"
        self.backup_root = Path(backup_root).expanduser().resolve()
        if self.backup_root == self.live_root or self.backup_root.is_relative_to(self.live_root):
            raise PatchError("Patch rollback storage must be outside the live project.")
        if self.live_root.is_relative_to(self.backup_root):
            raise PatchError("Patch rollback storage cannot contain the live project.")

    def _require_safe_platform_backend(self):
        if os.name == "nt":
            raise PatchError(
                "Live patch application is disabled on Windows until handle-based, "
                "reparse-safe replacement and file-identity checks are implemented and tested."
            )

    def _write_journal(self, rollback_dir, manifest):
        journal_tmp = rollback_dir / f"aaran-journal-{uuid.uuid4().hex}.aaran-tmp"
        try:
            with journal_tmp.open("x", encoding="utf-8") as stream:
                json.dump(manifest, stream, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(journal_tmp, rollback_dir / "manifest.json")
        finally:
            if journal_tmp.exists():
                journal_tmp.unlink()

    def _ensure_no_incomplete_transactions(self):
        self.backup_root.mkdir(parents=True, exist_ok=True)
        leftovers = list(self.backup_root.rglob("*.aaran-tmp"))
        if leftovers:
            names = ", ".join(str(path) for path in leftovers[:8])
            raise PatchError(
                "Unresolved AARAN patch temporary file(s) require manual review; "
                f"nothing was changed: {names}"
            )
        for child in self.backup_root.iterdir():
            if not child.is_dir():
                continue
            manifest_path = child / "manifest.json"
            if not manifest_path.is_file():
                raise PatchError(
                    f"Unrecognized rollback directory requires manual review: {child}"
                )
            try:
                status = json.loads(manifest_path.read_text(encoding="utf-8")).get("status")
            except (OSError, ValueError, AttributeError):
                status = None
            if status not in {"complete", "rolled_back"}:
                raise PatchError(
                    f"An earlier patch transaction is unresolved ({child}); "
                    "inspect its manifest and files manually before applying another patch."
                )

    def review(self, proposal: PatchProposal, permissions) -> PatchApproval:
        self._validate_proposal(proposal)
        approved = set()
        for change in proposal.changes:
            action = "delete" if change.operation == "delete" else "codex_file_change"
            target = (
                f"Immutable proposal {proposal.proposal_id} ({proposal.digest})\n"
                f"{change.display}"
            )
            if permissions.authorize(action, target=target):
                approved.add(change.change_id)
        return PatchApproval(proposal.proposal_id, proposal.digest, frozenset(approved))

    def apply(self, proposal: PatchProposal, approval: PatchApproval) -> PatchApplyResult:
        self._validate_proposal(proposal)
        if not isinstance(approval, PatchApproval):
            raise PatchError("AARAN approval record is required.")
        if approval.proposal_id != proposal.proposal_id or approval.proposal_digest != proposal.digest:
            raise PatchError("Approval does not match this immutable proposal.")
        known = {change.change_id for change in proposal.changes}
        if not approval.approved_change_ids <= known:
            raise PatchError("Approval references an unknown proposal change.")
        approved = tuple(change for change in proposal.changes if change.change_id in approval.approved_change_ids)
        declined = tuple(change.relative_path for change in proposal.changes if change.change_id not in approval.approved_change_ids)
        if not approved:
            return PatchApplyResult(proposal.proposal_id, (), declined, None)

        self._require_safe_platform_backend()

        with _APPLY_LOCK:
            self._ensure_no_incomplete_transactions()
            targets = self._validate_live_state(approved)
            rollback_dir = self._write_rollback_data(proposal, approved)
            manifest_path = rollback_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["status"] = "applying"
            manifest["in_flight"] = None
            manifest["applied_change_ids"] = []
            self._write_journal(rollback_dir, manifest)
            applied = []
            change = None
            target = None
            ordered = sorted(approved, key=lambda item: item.operation == "delete")
            try:
                # Re-check each base immediately before its operation. Deletes are last.
                for change in ordered:
                    target = targets[change.change_id]
                    self._validate_one_live_state(change, target)
                    manifest["in_flight"] = change.change_id
                    self._write_journal(rollback_dir, manifest)
                    created_dirs = self._apply_one(change, target, rollback_dir)
                    applied.append((change, target, created_dirs))
                    manifest["applied_change_ids"].append(change.change_id)
                    manifest["in_flight"] = None
                    self._write_journal(rollback_dir, manifest)
                manifest["status"] = "complete"
                self._write_journal(rollback_dir, manifest)
            except Exception as error:
                if change is not None and target is not None and not any(item[0] is change for item in applied):
                    if self._operation_took_effect(change, target, rollback_dir):
                        applied.append((change, target, ()))
                rollback_errors = self._rollback(applied, rollback_dir)
                manifest["status"] = "incomplete" if rollback_errors else "rolled_back"
                manifest["in_flight"] = None
                manifest["rollback_errors"] = rollback_errors
                try:
                    self._write_journal(rollback_dir, manifest)
                except OSError:
                    # An older "applying" journal still blocks future writes.
                    pass
                if rollback_errors:
                    raise PatchError(
                        f"Patch failed and rollback was incomplete; recovery data is at {rollback_dir}."
                    ) from error
                raise PatchError(f"Patch failed; applied changes were rolled back. Recovery data is at {rollback_dir}.") from error
        return PatchApplyResult(
            proposal.proposal_id,
            tuple(change.relative_path for change in approved),
            declined,
            str(rollback_dir),
        )

    def _validate_proposal(self, proposal):
        if not isinstance(proposal, PatchProposal) or not isinstance(proposal.changes, tuple):
            raise PatchError("Malformed or oversized patch proposal.")
        if len(proposal.changes) > MAX_PATCH_FILES:
            raise PatchError("Malformed or oversized patch proposal.")
        if not isinstance(proposal.proposal_id, str) or not re.fullmatch(r"[0-9a-f]{32}", proposal.proposal_id):
            raise PatchError("Malformed proposal identity.")
        if proposal.live_root != str(self.live_root):
            raise PatchError("Patch proposal targets a different live project.")
        if proposal.digest != _proposal_digest(proposal.proposal_id, proposal.live_root, proposal.changes):
            raise PatchError("Patch proposal changed after it was created.")
        seen = set()
        for change in proposal.changes:
            if not isinstance(change, FileChange):
                raise PatchError("Malformed patch change record.")
            if change.operation not in {"add", "modify", "delete"}:
                raise PatchError("Unsupported patch operation.")
            _safe_target(
                self.live_root,
                change.relative_path,
                allow_missing=change.operation == "add",
            )
            key = change.relative_path.casefold()
            if key in seen:
                raise PatchError("Duplicate or case-colliding patch paths are not allowed.")
            seen.add(key)
            expected_id = sha256(
                f"{proposal.proposal_id}\0{change.relative_path}\0{change.operation}\0{change.before_sha256 or '-'}\0{change.after_sha256 or '-'}".encode("utf-8")
            )[:24]
            if expected_id != change.change_id:
                raise PatchError("Patch change identity does not match its contents.")
            if change.before is None:
                if change.operation != "add" or change.before_sha256 is not None:
                    raise PatchError("Malformed addition proposal.")
            elif sha256(change.before) != change.before_sha256:
                raise PatchError("Patch before-image hash does not match.")
            if change.after is None:
                if change.operation != "delete" or change.after_sha256 is not None:
                    raise PatchError("Malformed deletion proposal.")
            elif sha256(change.after) != change.after_sha256:
                raise PatchError("Patch after-image hash does not match.")
            if change.operation == "modify" and (change.before is None or change.after is None):
                raise PatchError("Malformed modification proposal.")
            _decode_text(change.before, change.relative_path)
            _decode_text(change.after, change.relative_path)
            expected_display = _render_diff(change.relative_path, change.operation, change.before, change.after).replace("{change_id}", change.change_id)
            if change.display != expected_display:
                raise PatchError("Displayed patch differs from the immutable content.")

    def _validate_live_state(self, changes):
        targets = {}
        for change in changes:
            target = _safe_target(self.live_root, change.relative_path, allow_missing=change.operation == "add")
            self._validate_one_live_state(change, target)
            targets[change.change_id] = target
        return targets

    @staticmethod
    def _validate_one_live_state(change, target):
        if change.operation == "add":
            if target.exists():
                raise PatchError(f"Addition target already exists: {change.relative_path}")
            return
        if not target.is_file() or is_reparse_point(target):
            raise PatchError(f"Patch target is no longer a regular file: {change.relative_path}")
        current = target.read_bytes()
        if sha256(current) != change.before_sha256:
            raise PatchError(f"Live file changed after proposal creation: {change.relative_path}")

    def _write_rollback_data(self, proposal, changes):
        self.backup_root.mkdir(parents=True, exist_ok=True)
        if self.backup_root.is_relative_to(self.live_root) or is_reparse_point(self.backup_root):
            raise PatchError("Rollback storage is unsafe or overlaps the live project.")
        backup_dir = self.backup_root / proposal.proposal_id
        backup_dir.mkdir(parents=True, exist_ok=False)
        manifest = {
            "proposal_id": proposal.proposal_id,
            "proposal_digest": proposal.digest,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "files": [],
        }
        try:
            originals = backup_dir / "originals"
            originals.mkdir()
            deleted = backup_dir / "deleted"
            deleted.mkdir()
            for index, change in enumerate(changes):
                old_name = f"{index:04d}.bin"
                if change.before is not None:
                    path = originals / old_name
                    with path.open("xb") as stream:
                        stream.write(change.before)
                        stream.flush()
                        os.fsync(stream.fileno())
                manifest["files"].append({
                    "path": change.relative_path,
                    "operation": change.operation,
                    "before_sha256": change.before_sha256,
                    "after_sha256": change.after_sha256,
                    "original_blob": old_name if change.before is not None else None,
                })
            manifest["status"] = "prepared"
            manifest["applied_change_ids"] = []
            manifest["in_flight"] = None
            self._write_journal(backup_dir, manifest)
            # All external transaction/temporary storage is same-volume so moves
            # and atomic replacement do not silently degrade into copy/delete.
            if backup_dir.stat().st_dev != self.live_root.stat().st_dev:
                raise PatchError("Patch rollback/temp storage must be on the live project's volume.")
            (backup_dir / "temporary").mkdir()
            return backup_dir
        except Exception:
            shutil.rmtree(backup_dir, ignore_errors=True)
            raise

    def _apply_one(self, change, target, rollback_dir):
        created_dirs = []
        if change.operation == "add":
            missing = []
            cursor = target.parent
            while cursor != self.live_root and not cursor.exists():
                missing.append(cursor)
                cursor = cursor.parent
            if not cursor.is_dir() or is_reparse_point(cursor):
                raise PatchError(f"Addition parent is not a normal directory: {change.relative_path}")
            for directory in reversed(missing):
                try:
                    directory.mkdir()
                    created_dirs.append(directory)
                except FileExistsError:
                    if not directory.is_dir() or is_reparse_point(directory):
                        raise PatchError(f"Unsafe concurrent directory creation: {directory}")
            try:
                _atomic_create(target, change.after, rollback_dir / "temporary")
            except Exception:
                for directory in reversed(created_dirs):
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
                raise
        elif change.operation == "modify":
            _atomic_replace(target, change.after, rollback_dir / "temporary")
        elif change.operation == "delete":
            entry = self._manifest_entry(rollback_dir, change.relative_path)
            archive = rollback_dir / "deleted" / entry["original_blob"]
            _move_same_volume(target, archive)
        else:
            raise PatchError("Unsupported patch operation.")
        return tuple(created_dirs)

    @staticmethod
    def _manifest_entry(rollback_dir, relative_path):
        manifest = json.loads((rollback_dir / "manifest.json").read_text(encoding="utf-8"))
        for entry in manifest["files"]:
            if entry["path"] == relative_path:
                return entry
        raise PatchError("Rollback manifest is missing the approved path.")

    @staticmethod
    def _operation_took_effect(change, target, rollback_dir):
        try:
            if change.operation == "add":
                return target.is_file() and sha256(target.read_bytes()) == change.after_sha256
            if change.operation == "modify":
                return target.is_file() and sha256(target.read_bytes()) == change.after_sha256
            if change.operation == "delete":
                entry = PatchApplicationService._manifest_entry(rollback_dir, change.relative_path)
                return not target.exists() and (rollback_dir / "deleted" / entry["original_blob"]).exists()
        except OSError:
            return False
        return False

    def _rollback(self, applied, rollback_dir):
        failures = []
        manifest = json.loads((rollback_dir / "manifest.json").read_text(encoding="utf-8"))
        indexes = {entry["path"]: entry for entry in manifest["files"]}
        for change, target, created_dirs in reversed(applied):
            try:
                if change.operation == "add":
                    if target.exists() and sha256(target.read_bytes()) == change.after_sha256:
                        target.unlink()
                    else:
                        raise PatchError(f"Added file changed before rollback: {change.relative_path}")
                elif change.operation == "modify":
                    entry = indexes[change.relative_path]
                    old = (rollback_dir / "originals" / entry["original_blob"]).read_bytes()
                    if target.exists():
                        if sha256(target.read_bytes()) != change.after_sha256:
                            raise PatchError(
                                f"Modified file changed before rollback: {change.relative_path}"
                            )
                        _atomic_replace(target, old, rollback_dir / "temporary")
                    else:
                        _atomic_create(target, old, rollback_dir / "temporary")
                elif change.operation == "delete":
                    entry = indexes[change.relative_path]
                    archive = rollback_dir / "deleted" / entry["original_blob"]
                    if target.exists():
                        raise PatchError(f"Deleted path was recreated before rollback: {change.relative_path}")
                    _move_same_volume(archive, target)
                for directory in reversed(created_dirs):
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
            except Exception as error:
                failures.append(f"{change.relative_path}: {type(error).__name__}")
        return failures


def _safe_relative_from_event(raw_path: str, workspace_root: Path) -> str:
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path or ":" in raw_path:
        raise PatchError("Malformed file-change path.")
    candidate = Path(raw_path)
    if candidate.is_absolute():
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(workspace_root):
            raise PatchError("App Server file-change path is outside the disposable workspace.")
        target = candidate
    else:
        target = workspace_root / raw_path
    normalized = target.resolve(strict=False)
    if normalized == workspace_root or not normalized.is_relative_to(workspace_root):
        raise PatchError("App Server file-change path escapes the disposable workspace.")
    relative = normalized.relative_to(workspace_root).as_posix()
    _safe_target(workspace_root, relative, allow_missing=True)
    return relative

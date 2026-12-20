"""Opt-in, static verification of an exact staged patch; no execution or apply."""

from hashlib import sha256
import re

from aaran.domain.models import TaskStatus


class StagedVerificationError(RuntimeError):
    """The current task does not expose one usable staged patch."""


class StagedPatchVerifier:
    """Use only trusted, injected readers and fixed, in-process checks.

    The trusted reader must honor the adapter's artifact read permissions and
    return the patch for the supplied task, agent and dispatch. Neither model
    evidence nor an agent-provided filesystem path is used as a receipt.
    """

    MAX_PATCH_BYTES = 128_000
    _KEY = "staged_patch_verification_v1"

    def __init__(self, manager, read_patch, checks):
        self._manager = manager
        self._read_patch = read_patch
        self._checks = dict(checks)
        if not callable(read_patch) or not self._checks or any(
            not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name)
            or not callable(check)
            for name, check in self._checks.items()
        ):
            raise ValueError("Configure a trusted artifact reader and named static checks.")

    def verify(self, task_id, check_id):
        """Persist the latest outcome for a single fixed check, never raw output."""
        check = self._checks[check_id]
        task, agent_id, dispatch_id = self._candidate(task_id)
        digest = None
        try:
            data = self._read_candidate(task_id, agent_id, dispatch_id)
            digest = sha256(data).hexdigest()
            # An existing empty artifact is evidence of a failed change, not an I/O error.
            passed = bool(data) and check(data)
            if type(passed) is not bool:
                raise TypeError("Static checks must return a boolean.")
            outcome = "passed" if passed else "failed"
        except PermissionError:
            outcome = "denied"
        except TimeoutError:
            outcome = "timed_out"
        except Exception:
            outcome = "error"
        receipt = {
            "agent_id": agent_id,
            "dispatch_id": dispatch_id,
            "patch_sha256": digest,
            "check_id": check_id,
            "outcome": outcome,
        }
        task.metadata[self._KEY] = receipt
        self._manager.save_managed_task(task)
        return dict(receipt)

    def status(self, task_id, check_id, *, expected_receipt=None):
        """Check current bytes and optionally the exact saved review receipt."""
        if check_id not in self._checks:
            raise KeyError(check_id)
        try:
            task, agent_id, dispatch_id = self._candidate(task_id)
            saved = task.metadata.get(self._KEY)
            if not isinstance(saved, dict) or saved.get("check_id") != check_id:
                return "missing"
            if saved.get("agent_id") != agent_id or saved.get("dispatch_id") != dispatch_id:
                return "stale"
            outcome = saved.get("outcome")
            if outcome not in ("passed", "failed"):
                return outcome if outcome in ("denied", "timed_out", "error") else "missing"
            if expected_receipt is not None and expected_receipt != saved:
                return "stale"
            data = self._read_candidate(task_id, agent_id, dispatch_id)
            if outcome == "passed" and not data:
                return "stale"
            # Fail closed if the trusted task store changed during the reread.
            latest = self._manager.load_managed_task(task_id)
            if latest is None or latest.revision != task.revision:
                return "stale"
            return outcome if sha256(data).hexdigest() == saved.get("patch_sha256") else "stale"
        except PermissionError:
            return "denied"
        except TimeoutError:
            return "timed_out"
        except StagedVerificationError:
            return "unavailable"
        except Exception:
            return "error"

    def _candidate(self, task_id):
        task = self._manager.load_managed_task(task_id)
        if task is None or task.status != TaskStatus.COMPLETED or not task.agent_runs:
            raise StagedVerificationError("A completed agent dispatch is required.")
        run = task.agent_runs[-1]
        agent_id, dispatch_id = run.get("agent_id"), run.get("dispatch_id")
        if not agent_id or not dispatch_id or run.get("status") != "completed":
            raise StagedVerificationError("A completed agent dispatch is required.")
        patches = [item for item in task.artifacts if (
            item.get("agent_id") == agent_id and item.get("dispatch_id") == dispatch_id
            and item.get("kind") == "unified_diff"
        )]
        if len(patches) != 1:
            raise StagedVerificationError("Expected exactly one patch for the latest dispatch.")
        return task, agent_id, dispatch_id

    def _read_candidate(self, task_id, agent_id, dispatch_id):
        data = self._read_patch(task_id, agent_id, dispatch_id)
        if not isinstance(data, bytes) or len(data) > self.MAX_PATCH_BYTES:
            raise StagedVerificationError("Candidate must be a bounded byte snapshot.")
        return data

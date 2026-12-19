"""Read-only checks for owner-endorsed coordination proposals, not a trust source."""

from dataclasses import dataclass
import json
import re

from development.coordination.validate_queue import ID, QueueError, _unique_dict

KINDS = {"objective", "guidance", "review", "correction"}
FIELDS = {"schema_version", "instruction_id", "task_id", "kind", "target", "request", "acceptance"}
TARGET_FIELDS = {"pull_request", "head"}
COMMIT = re.compile(r"[a-f0-9]{40}")


@dataclass(frozen=True)
class OwnerEndorsement:
    """Core input populated by the caller from a verified private owner message only."""

    proposal_commit: str
    instruction_id: str


def _commit(value):
    return isinstance(value, str) and COMMIT.fullmatch(value) is not None


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 2000 and bool(value.strip())


def inspect(data, *, proposal_commit, path, target_pr, target_head, processed_ids, endorsement=None):
    """Return a scoped proposal only after exact pinning; never grant permissions."""
    if not isinstance(data, bytes) or len(data) > 16384 or not _commit(proposal_commit):
        raise QueueError("Invalid source bytes or commit.")
    proposal = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_dict)
    if not isinstance(proposal, dict) or set(proposal) != FIELDS:
        raise QueueError("Unknown or missing proposal fields.")
    if type(proposal["schema_version"]) is not int or proposal["schema_version"] != 1:
        raise QueueError("Unsupported proposal version.")
    key, task = proposal["instruction_id"], proposal["task_id"]
    if any(not isinstance(value, str) or not ID.fullmatch(value) for value in (key, task)):
        raise QueueError("Invalid instruction or task ID.")
    if path != f"development/coordination/inbox/{key}.json":
        raise QueueError("Proposal path does not match its instruction ID.")
    if key in processed_ids:
        raise QueueError("Instruction was already processed.")
    if proposal["kind"] not in sorted(KINDS) or not _text(proposal["request"]):
        raise QueueError("Unrecognized proposal kind or request.")
    acceptance = proposal["acceptance"]
    if not isinstance(acceptance, list) or not 0 < len(acceptance) <= 12 or not all(map(_text, acceptance)):
        raise QueueError("Acceptance checks are required.")
    target = proposal["target"]
    if not isinstance(target, dict) or set(target) != TARGET_FIELDS or not _commit(target["head"]):
        raise QueueError("Target must bind a PR or main to an exact head.")
    pr = target["pull_request"]
    if pr is not None and (type(pr) is not int or pr <= 0):
        raise QueueError("Invalid PR number.")
    if proposal["kind"] in {"review", "correction"} and pr is None:
        raise QueueError("Review and correction require a matching PR.")
    if (pr, target["head"]) != (target_pr, target_head):
        raise QueueError("Target moved or was not independently verified.")
    if endorsement != OwnerEndorsement(proposal_commit, key):
        raise QueueError("No matching private owner endorsement.")
    return proposal

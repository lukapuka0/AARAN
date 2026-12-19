"""Validate AARAN coordination records as inert JSON; no network or writes."""

import argparse
import json
from pathlib import Path
import re
import sys

STATES = {
    "pending", "in_progress", "blocked", "awaiting_review",
    "changes_requested", "approved", "completed",
}
ROLES = {"owner", "architect", "developer", "coding_agent", "aaran"}
FIELDS = {
    "id", "objective", "priority", "dependencies", "assigned_role", "acceptance_criteria",
    "authorized_scope", "required_approvals", "status", "branches", "pull_requests",
    "verification_evidence", "review_findings", "blockers", "next_actions",
    "processed_instruction_ids",
}
LISTS = FIELDS - {"id", "objective", "priority", "assigned_role", "status", "pull_requests"}
ID = re.compile(r"[a-z][a-z0-9-]{0,63}")
BRANCH = re.compile(r"(?:dev|validation)/[A-Za-z0-9][A-Za-z0-9_/-]{0,126}")


class QueueError(ValueError):
    pass


def _unique_dict(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise QueueError("Duplicate JSON object key.")
        result[key] = value
    return result


def read(path):
    with path.open("rb") as source:
        raw = source.read(262145)
    if len(raw) > 262144:
        raise QueueError("Queue exceeds the version 1 size limit.")
    return json.loads(raw, object_pairs_hook=_unique_dict)


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 2000 and bool(value.strip())


def validate(queue):
    if (not isinstance(queue, dict) or set(queue) != {"schema_version", "tasks"}
            or type(queue["schema_version"]) is not int or queue["schema_version"] != 1):
        raise QueueError("Expected a version 1 queue.")
    tasks = queue["tasks"]
    if not isinstance(tasks, list) or len(tasks) > 256:
        raise QueueError("Expected a task list of at most 256 records.")
    by_id, writers, instructions = {}, set(), set()
    for task in tasks:
        if not isinstance(task, dict) or set(task) != FIELDS:
            raise QueueError("Task fields do not match version 1.")
        key = task["id"]
        if not isinstance(key, str) or not ID.fullmatch(key) or key in by_id:
            raise QueueError("Invalid or duplicate task ID.")
        by_id[key] = task
        if (not _text(task["objective"]) or type(task["priority"]) is not int
                or not 0 <= task["priority"] <= 9):
            raise QueueError(f"{key}: invalid objective or priority.")
        if (task["assigned_role"] not in sorted(ROLES) or task["status"] not in sorted(STATES)):
            raise QueueError(f"{key}: unknown role or state.")
        for field in LISTS:
            value = task[field]
            if (not isinstance(value, list) or len(value) > 64
                    or not all(_text(item) for item in value) or len(set(value)) != len(value)):
                raise QueueError(f"{key}: invalid values in {field}.")
        for required in ("acceptance_criteria", "authorized_scope"):
            if not task[required]:
                raise QueueError(f"{key}: empty {required}.")
        prs = task["pull_requests"]
        if (not isinstance(prs, list) or len(prs) > 64
                or any(type(n) is not int or n < 1 for n in prs) or len(set(prs)) != len(prs)):
            raise QueueError(f"{key}: invalid PR list.")
        for branch in task["branches"]:
            if not BRANCH.fullmatch(branch) or "//" in branch or branch.endswith("/"):
                raise QueueError(f"{key}: branches must be dedicated development refs.")
            if task["status"] != "completed":
                if branch in writers:
                    raise QueueError(f"{key}: branch already belongs to another active task.")
                writers.add(branch)
        for instruction in task["processed_instruction_ids"]:
            if not ID.fullmatch(instruction) or instruction in instructions:
                raise QueueError(f"{key}: repeated or invalid processed instruction ID.")
            instructions.add(instruction)
        if task["status"] == "blocked" and not task["blockers"]:
            raise QueueError(f"{key}: blocked task needs a blocker.")
        if task["status"] in {"awaiting_review", "changes_requested", "approved", "completed"}:
            if not prs or not task["verification_evidence"]:
                raise QueueError(f"{key}: review and completion need PR and evidence.")
    done, visiting = set(), set()

    def visit(key):
        if key in done:
            return
        if key in visiting:
            raise QueueError(f"{key}: dependency cycle.")
        visiting.add(key)
        for dependency in by_id[key]["dependencies"]:
            if dependency not in by_id:
                raise QueueError(f"{key}: unknown dependency.")
            visit(dependency)
        visiting.remove(key)
        done.add(key)

    for key in by_id:
        visit(key)
    return by_id


def validate_history(queue, previous):
    current, prior = validate(queue), validate(previous)
    for key, task in prior.items():
        now = current.get(key)
        if now is None or (task["status"] == "completed" and now != task):
            raise QueueError(f"{key}: historical or completed record was altered.")
        if not set(task["processed_instruction_ids"]).issubset(now["processed_instruction_ids"]):
            raise QueueError(f"{key}: processed instructions cannot be forgotten.")


def eligible(queue, role):
    tasks = validate(queue)
    return sorted(
        (key for key, task in tasks.items()
         if task["assigned_role"] == role and task["status"] == "pending"
         and not task["blockers"] and not task["required_approvals"]
         and all(tasks[dep]["status"] == "completed" for dep in task["dependencies"])),
        key=lambda key: (tasks[key]["priority"], key),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("queue", nargs="?", type=Path, default=Path(__file__).with_name("TASK_QUEUE.json"))
    parser.add_argument("--previous", type=Path, help="check non-replay against an accepted prior version")
    parser.add_argument("--eligible", choices=sorted(ROLES), help="list candidates; does not authorize or claim work")
    args = parser.parse_args(argv)
    try:
        queue = read(args.queue)
        tasks = validate(queue)
        if args.previous:
            validate_history(queue, read(args.previous))
        print(json.dumps(eligible(queue, args.eligible)) if args.eligible else f"Valid v1 queue: {len(tasks)} tasks.")
        return 0
    except (ValueError, OSError) as error:
        print(f"Queue rejected: {type(error).__name__}.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

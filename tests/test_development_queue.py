"""Coordination tests are offline and must not mutate GitHub or the repository."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from development.coordination import validate_queue as protocol

QUEUE = Path(__file__).resolve().parents[1] / "development/coordination/TASK_QUEUE.json"


class CoordinationQueueTests(unittest.TestCase):
    def setUp(self):
        self.queue = protocol.read(QUEUE)
        self.records = protocol.validate(self.queue)

    def test_checked_in_queue_is_valid_and_waiting_tasks_are_not_replayed(self):
        self.assertEqual(len(self.records), 8)
        self.assertEqual(protocol.eligible(self.queue, "developer"), [])

    def test_wrong_version_and_cycle_rejected(self):
        self.queue["schema_version"] = True
        with self.assertRaises(protocol.QueueError):
            protocol.validate(self.queue)
        self.queue["schema_version"] = 1
        self.records["patch-evidence"]["dependencies"] = ["development-cli"]
        with self.assertRaisesRegex(protocol.QueueError, "cycle"):
            protocol.validate(self.queue)

    def test_duplicate_branch_and_forbidden_branch_rejected(self):
        self.records["offline-correction"]["branches"] = self.records["portable-ci"]["branches"]
        with self.assertRaisesRegex(protocol.QueueError, "another active task"):
            protocol.validate(self.queue)
        self.records["offline-correction"]["branches"] = ["main"]
        with self.assertRaisesRegex(protocol.QueueError, "dedicated"):
            protocol.validate(self.queue)

    def test_dependency_and_approval_gate_eligibility(self):
        task = self.records["verified-handoff"]
        task["status"] = "pending"
        self.assertNotIn(task["id"], protocol.eligible(self.queue, "developer"))
        self.records["patch-evidence"]["status"] = "completed"
        self.assertNotIn(task["id"], protocol.eligible(self.queue, "developer"))
        task["required_approvals"] = []
        self.assertEqual(protocol.eligible(self.queue, "developer"), [task["id"]])

    def test_completed_records_and_instruction_ids_are_not_replayed(self):
        self.records["portable-ci"]["status"] = "completed"
        record = self.records["verified-handoff"]
        record["processed_instruction_ids"] = ["review-one"]
        earlier = deepcopy(self.queue)
        protocol.validate_history(self.queue, earlier)
        record["processed_instruction_ids"] = []
        with self.assertRaisesRegex(protocol.QueueError, "forgotten"):
            protocol.validate_history(self.queue, earlier)
        record["processed_instruction_ids"] = ["review-one"]
        self.records["portable-ci"]["status"] = "pending"
        with self.assertRaisesRegex(protocol.QueueError, "completed"):
            protocol.validate_history(self.queue, earlier)

    def test_duplicate_json_keys_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "queue.json"
            path.write_text('{"schema_version":1,"schema_version":1,"tasks":[]}', encoding="utf-8")
            with self.assertRaisesRegex(protocol.QueueError, "Duplicate JSON"):
                protocol.read(path)

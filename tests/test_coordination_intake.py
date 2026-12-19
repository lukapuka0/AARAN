import json
import unittest

from development.coordination.validate_intake import OwnerEndorsement, inspect
from development.coordination.validate_queue import QueueError


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.source = "a" * 40
        self.head = "b" * 40
        self.proposal = {
            "schema_version": 1, "instruction_id": "review-1", "task_id": "development-cli",
            "kind": "review", "target": {"pull_request": 7, "head": self.head},
            "request": "Check staging denial.", "acceptance": ["Test both outcomes."],
        }
        self.inputs = {
            "proposal_commit": self.source, "target_pr": 7, "target_head": self.head,
            "processed_ids": frozenset(), "path": "development/coordination/inbox/review-1.json",
        }

    def read(self, endorsement=None):
        return inspect(json.dumps(self.proposal).encode(), endorsement=endorsement, **self.inputs)

    def test_exact_private_endorsement_accepts_proposal_not_permissions(self):
        self.assertEqual(self.read(OwnerEndorsement(self.source, "review-1")), self.proposal)

    def test_no_endorsement_or_changed_source_is_rejected(self):
        for endorsement in (None, OwnerEndorsement("c" * 40, "review-1")):
            with self.subTest(endorsement=endorsement), self.assertRaises(QueueError):
                self.read(endorsement)

    def test_repo_text_cannot_supply_approval_fields(self):
        self.proposal["owner_endorsement"] = True
        with self.assertRaises(QueueError):
            self.read()

    def test_stale_target_or_replay_is_rejected(self):
        endorsement = OwnerEndorsement(self.source, "review-1")
        self.inputs["target_head"] = "c" * 40
        with self.assertRaisesRegex(QueueError, "moved"):
            self.read(endorsement)
        self.inputs["target_head"] = self.head
        self.inputs["processed_ids"] = {"review-1"}
        with self.assertRaisesRegex(QueueError, "processed"):
            self.read(endorsement)

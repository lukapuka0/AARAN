"""Isolation and immutable patch-application tests for the Codex integration."""

import hashlib
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from aaran.codex import (
    DisposableWorkspace,
    PatchApproval,
    PatchApplicationService,
    PatchError,
    PermissionManagerBridge,
    build_patch_proposal,
)
from aaran.codex.workspace import WorkspaceError
from security import PermissionManager


class PatchHarness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "live"
        self.work = Path(self.temp.name) / "worker"
        self.backups = Path(self.temp.name) / "rollback"
        self.root.mkdir()
        self.work.mkdir()
        self.service = PatchApplicationService(self.root, self.backups)
        self.permissions = PermissionManager(mode="assist")

    def tearDown(self):
        self.temp.cleanup()

    def proposal(self):
        snapshot = {}
        from aaran.codex.workspace import capture_workspace
        snapshot = capture_workspace(self.root)
        return build_patch_proposal(self.root, snapshot, self.work)

    @staticmethod
    def approve_all(proposal):
        return PatchApproval(
            proposal.proposal_id,
            proposal.digest,
            frozenset(change.change_id for change in proposal.changes),
        )

    @unittest.skipIf(os.name == "nt", "Windows live-path backend intentionally fails closed")
    def test_valid_modification_addition_and_deletion_apply_exactly(self):
        (self.root / "modify.txt").write_text("old\n", encoding="utf-8")
        (self.root / "delete.txt").write_text("remove me\n", encoding="utf-8")
        (self.work / "modify.txt").write_text("new\n", encoding="utf-8")
        (self.work / "delete.txt").unlink(missing_ok=True)
        (self.work / "add.txt").write_text("added\n", encoding="utf-8")
        proposal = self.proposal()
        self.assertEqual({c.operation for c in proposal.changes}, {"modify", "add", "delete"})
        result = self.service.apply(proposal, self.approve_all(proposal))
        self.assertEqual((self.root / "modify.txt").read_text(encoding="utf-8"), "new\n")
        self.assertEqual((self.root / "add.txt").read_text(encoding="utf-8"), "added\n")
        self.assertFalse((self.root / "delete.txt").exists())
        self.assertEqual(len(result.applied_paths), 3)
        self.assertTrue((Path(result.rollback_directory) / "manifest.json").is_file())

    def test_unapproved_and_declined_changes_are_not_applied(self):
        (self.root / "x.txt").write_text("base", encoding="utf-8")
        (self.work / "x.txt").write_text("candidate", encoding="utf-8")
        proposal = self.proposal()
        result = self.service.apply(
            proposal,
            PatchApproval(proposal.proposal_id, proposal.digest, frozenset()),
        )
        self.assertEqual((self.root / "x.txt").read_text(encoding="utf-8"), "base")
        self.assertEqual(result.declined_paths, ("x.txt",))

    def test_path_traversal_and_absolute_outside_paths_are_rejected(self):
        from aaran.codex.patches import _safe_target
        with self.assertRaises(PatchError):
            _safe_target(self.root, "../outside.txt", allow_missing=True)
        with self.assertRaises(PatchError):
            _safe_target(self.root, str(Path(self.temp.name) / "outside.txt"), allow_missing=True)
        with self.assertRaises(PatchError):
            _safe_target(self.root, "C:/outside.txt", allow_missing=True)
        with self.assertRaises(PatchError):
            _safe_target(self.root, "folder/file.txt:stream", allow_missing=True)
        for ambiguous in (
            "trailing.", "trailing ", "CON.txt", "NUL", "folder/PROGRA~1/file",
            "bidirectional\u202efile", "decomposed-e\u0301.txt",
        ):
            with self.subTest(path=ambiguous), self.assertRaises(PatchError):
                _safe_target(self.root, ambiguous, allow_missing=True)

    def test_casefold_colliding_proposal_paths_are_rejected(self):
        (self.root / "alpha.txt").write_text("old", encoding="utf-8")
        (self.work / "alpha.txt").write_text("new", encoding="utf-8")
        proposal = self.proposal()
        change = proposal.changes[0]
        from aaran.codex.patches import _proposal_digest
        duplicate = replace(change, relative_path=change.relative_path.upper())
        changes = (change, duplicate)
        tampered = replace(
            proposal,
            changes=changes,
            digest=_proposal_digest(proposal.proposal_id, proposal.live_root, changes),
        )
        with self.assertRaisesRegex(PatchError, "case-colliding"):
            self.service._validate_proposal(tampered)

    def test_malformed_proposal_id_cannot_escape_rollback_root(self):
        (self.root / "alpha.txt").write_text("old", encoding="utf-8")
        (self.work / "alpha.txt").write_text("new", encoding="utf-8")
        proposal = self.proposal()
        from aaran.codex.patches import _proposal_digest
        bad_id = "..\\..\\outside"
        tampered = replace(proposal, proposal_id=bad_id, digest="")
        tampered = replace(
            tampered,
            digest=_proposal_digest(bad_id, tampered.live_root, tampered.changes),
        )
        with self.assertRaisesRegex(PatchError, "proposal identity"):
            self.service._validate_proposal(tampered)

    def test_symlink_escape_is_rejected(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        try:
            (self.root / "junction").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("This Windows account cannot create a test symlink.")
        from aaran.codex.patches import _safe_target
        with self.assertRaises(PatchError):
            _safe_target(self.root, "junction/evil.txt", allow_missing=True)

    def test_reparse_point_escape_is_rejected_even_if_resolved_path_looks_inside(self):
        from aaran.codex import patches
        with patch.object(patches, "is_reparse_point", side_effect=lambda path: Path(path).name == "link"):
            with self.assertRaises(PatchError):
                patches._safe_target(self.root, "link/file.txt", allow_missing=True)

    @unittest.skipIf(os.name == "nt", "Windows live-path backend intentionally fails closed")
    def test_stale_original_hash_prevents_application(self):
        (self.root / "x.txt").write_text("base", encoding="utf-8")
        (self.work / "x.txt").write_text("approved", encoding="utf-8")
        proposal = self.proposal()
        (self.root / "x.txt").write_text("concurrent edit", encoding="utf-8")
        with self.assertRaisesRegex(PatchError, "changed after proposal"):
            self.service.apply(proposal, self.approve_all(proposal))
        self.assertEqual((self.root / "x.txt").read_text(encoding="utf-8"), "concurrent edit")

    def test_changed_proposal_after_approval_is_rejected(self):
        (self.root / "x.txt").write_text("base", encoding="utf-8")
        (self.work / "x.txt").write_text("candidate", encoding="utf-8")
        proposal = self.proposal()
        approval = self.approve_all(proposal)
        changed_file_change = replace(proposal.changes[0], after=b"different")
        changed_proposal = replace(proposal, changes=(changed_file_change,))
        with self.assertRaisesRegex(PatchError, "changed after it was created|before-image|after-image"):
            self.service.apply(changed_proposal, approval)
        self.assertEqual((self.root / "x.txt").read_text(encoding="utf-8"), "base")

    def test_approval_is_bound_to_proposal_id_and_digest(self):
        (self.root / "x.txt").write_text("base", encoding="utf-8")
        (self.work / "x.txt").write_text("candidate", encoding="utf-8")
        proposal = self.proposal()
        wrong = PatchApproval("other", proposal.digest, frozenset({proposal.changes[0].change_id}))
        with self.assertRaisesRegex(PatchError, "does not match"):
            self.service.apply(proposal, wrong)

    @unittest.skipIf(os.name == "nt", "Windows live-path backend intentionally fails closed")
    def test_deletion_uses_separate_delete_approval(self):
        (self.root / "x.txt").write_text("remove", encoding="utf-8")
        (self.work / "x.txt").write_text("remove", encoding="utf-8")
        (self.work / "x.txt").unlink()
        proposal = self.proposal()
        seen = []

        class FakePermissions:
            def authorize(self, action, target=None):
                seen.append((action, target))
                return True

        approval = self.service.review(proposal, FakePermissions())
        self.assertEqual(seen[0][0], "delete")
        self.assertIn(proposal.proposal_id, seen[0][1])
        self.assertIn("remove", seen[0][1])
        self.service.apply(proposal, approval)
        self.assertFalse((self.root / "x.txt").exists())

    def test_review_binds_digest_and_terminal_controls_are_visible(self):
        (self.root / "x.txt").write_text("before", encoding="utf-8")
        (self.work / "x.txt").write_text("after\n\x1b[2J\u202e", encoding="utf-8")
        proposal = self.proposal()
        observed = []

        class CapturePermissions:
            def authorize(inner_self, action, target=None):
                observed.append((action, target))
                return True

        approval = self.service.review(proposal, CapturePermissions())
        self.assertEqual(approval.proposal_digest, proposal.digest)
        self.assertIn(proposal.digest, observed[0][1])
        with patch("builtins.input", return_value="y") as prompt:
            self.assertTrue(self.permissions.authorize("codex_file_change", target=observed[0][1]))
        shown = prompt.call_args.args[0]
        self.assertNotIn("\x1b", shown)
        self.assertIn("\\u001b[2J", shown)
        self.assertIn("\\u202e", shown)
        self.assertIn("  | ", shown)

    def test_malformed_oversized_and_binary_patches_are_rejected(self):
        (self.work / "bad.txt").write_bytes(b"\x00binary")
        with self.assertRaises((PatchError, WorkspaceError)):
            self.proposal()
        self.work.joinpath("bad.txt").unlink()
        (self.work / "large.txt").write_text("x" * 9_000_000, encoding="utf-8")
        with self.assertRaises((PatchError, WorkspaceError)):
            self.proposal()

    def test_patch_display_over_limit_fails_closed(self):
        (self.root / "large.txt").write_text("old\n", encoding="utf-8")
        (self.work / "large.txt").write_text("new\n" * 9000, encoding="utf-8")
        with self.assertRaisesRegex(PatchError, "too large to review"):
            self.proposal()

    @unittest.skipIf(os.name == "nt", "Windows live-path backend intentionally fails closed")
    def test_partial_application_failure_rolls_back_prior_files(self):
        (self.root / "a.txt").write_text("old-a", encoding="utf-8")
        (self.root / "b.txt").write_text("old-b", encoding="utf-8")
        (self.work / "a.txt").write_text("new-a", encoding="utf-8")
        (self.work / "b.txt").write_text("new-b", encoding="utf-8")
        proposal = self.proposal()
        from aaran.codex import patches
        original_replace = patches._atomic_replace
        calls = {"count": 0}

        def fail_second(path, content):
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("injected application failure")
            return original_replace(path, content)

        with patch.object(patches, "_atomic_replace", side_effect=fail_second):
            with self.assertRaisesRegex(PatchError, "rolled back"):
                self.service.apply(proposal, self.approve_all(proposal))
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "old-a")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "old-b")

    @unittest.skipIf(os.name == "nt", "Windows live-path backend intentionally fails closed")
    def test_concurrent_edit_during_transaction_aborts_and_rolls_back_other_files(self):
        (self.root / "a.txt").write_text("old-a", encoding="utf-8")
        (self.root / "b.txt").write_text("old-b", encoding="utf-8")
        (self.work / "a.txt").write_text("new-a", encoding="utf-8")
        (self.work / "b.txt").write_text("new-b", encoding="utf-8")
        proposal = self.proposal()
        from aaran.codex import patches
        original_apply = self.service._apply_one

        def mutate_between_files(change, target, rollback_dir):
            result = original_apply(change, target, rollback_dir)
            if change.relative_path == "a.txt":
                (self.root / "b.txt").write_text("external concurrent edit", encoding="utf-8")
            return result

        with patch.object(self.service, "_apply_one", side_effect=mutate_between_files):
            with self.assertRaisesRegex(PatchError, "rolled back"):
                self.service.apply(proposal, self.approve_all(proposal))
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "old-a")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "external concurrent edit")

    def test_workspace_is_separate_disposable_and_skips_local_state(self):
        (self.root / "source.py").write_text("print('ok')", encoding="utf-8")
        (self.root / "task_plan.json").write_text("{}", encoding="utf-8")
        (self.root / "openai_api_key.txt").write_text("excluded", encoding="utf-8")
        (self.root / "auth.json").write_text("excluded", encoding="utf-8")
        (self.root / "api_key.txt").write_text("not copied", encoding="utf-8")
        (self.root / "private.pem").write_text("not copied", encoding="utf-8")
        (self.root / "credentials").mkdir()
        (self.root / "credentials" / "token.txt").write_text("never copy", encoding="utf-8")
        (self.root / "backups").mkdir()
        (self.root / "backups" / "old.py").write_text("backup", encoding="utf-8")
        manager = DisposableWorkspace.create(self.root, "task-1", Path(self.temp.name) / "workspaces")
        self.assertNotEqual(manager.path, self.root)
        self.assertEqual((manager.path / "source.py").read_text(encoding="utf-8"), "print('ok')")
        self.assertFalse((manager.path / "task_plan.json").exists())
        self.assertFalse((manager.path / "openai_api_key.txt").exists())
        self.assertFalse((manager.path / "auth.json").exists())
        self.assertFalse((manager.path / "api_key.txt").exists())
        self.assertFalse((manager.path / "private.pem").exists())
        self.assertFalse((manager.path / "credentials").exists())
        self.assertFalse((manager.path / "backups").exists())
        self.assertIn("credentials", manager.excluded_paths)
        self.assertIn("task_plan.json", manager.excluded_paths)
        manager.cleanup()
        self.assertTrue(self.root.exists())
        self.assertTrue((self.root / "source.py").exists())

    def test_secret_scanner_blocks_candidate_without_echoing_value(self):
        secret = "sk-proj-" + "A" * 32
        (self.root / "settings.py").write_text(f'api_key = "{secret}"\n', encoding="utf-8")
        with self.assertRaises(WorkspaceError) as error:
            DisposableWorkspace.create(self.root, "scan-test", Path(self.temp.name) / "workspaces")
        self.assertIn("settings.py", str(error.exception))
        self.assertNotIn(secret, str(error.exception))
        self.assertEqual(list((Path(self.temp.name) / "workspaces").iterdir()), [])

    def test_non_utf8_files_are_excluded_and_reported(self):
        (self.root / "asset.bin").write_bytes(b"\xff\x00\xfe")
        manager = DisposableWorkspace.create(self.root, "binary-test", Path(self.temp.name) / "workspaces")
        try:
            self.assertIn("asset.bin", manager.unscanned_paths)
            self.assertFalse((manager.path / "asset.bin").exists())
            self.assertIn("asset.bin", manager.excluded_paths)
        finally:
            manager.cleanup()

    @unittest.skipUnless(os.name == "nt", "Windows-only fail-closed backend check")
    def test_windows_path_based_patch_application_fails_closed(self):
        (self.root / "x.txt").write_text("before", encoding="utf-8")
        (self.work / "x.txt").write_text("after", encoding="utf-8")
        proposal = self.proposal()
        with self.assertRaisesRegex(PatchError, "handle-based"):
            self.service.apply(proposal, self.approve_all(proposal))

    def test_incomplete_transaction_and_temporary_file_block_future_apply(self):
        self.backups.mkdir(exist_ok=True)
        prior = self.backups / "prior"
        prior.mkdir()
        (prior / "manifest.json").write_text('{"status":"applying"}', encoding="utf-8")
        with self.assertRaisesRegex(PatchError, "unresolved"):
            self.service._ensure_no_incomplete_transactions()
        (prior / "manifest.json").write_text('{"status":"complete"}', encoding="utf-8")
        (prior / "orphan.aaran-tmp").write_text("partial", encoding="utf-8")
        with self.assertRaisesRegex(PatchError, "temporary file"):
            self.service._ensure_no_incomplete_transactions()

    def test_rollback_journal_is_durable_and_temporary_storage_is_outside_live_root(self):
        (self.root / "x.txt").write_text("before", encoding="utf-8")
        (self.work / "x.txt").write_text("after", encoding="utf-8")
        proposal = self.proposal()
        rollback_dir = self.service._write_rollback_data(proposal, proposal.changes)
        manifest = __import__("json").loads((rollback_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "prepared")
        self.assertFalse((rollback_dir / "temporary").resolve().is_relative_to(self.root.resolve()))
        with self.assertRaisesRegex(PatchError, "unresolved"):
            self.service._ensure_no_incomplete_transactions()

    def test_approval_bridge_accepts_scratch_but_never_live_targets(self):
        (self.root / "live.txt").write_text("untouched", encoding="utf-8")
        bridge = PermissionManagerBridge(self.permissions, self.work, live_workspace=self.root)
        live_request = {"changes": [{
            "path": str(self.root / "live.txt"), "kind": "update", "diff": "--- a\n+++ b\n",
        }]}
        with patch("builtins.input") as prompt:
            self.assertEqual(bridge.approve("item/fileChange/requestApproval", live_request), {"decision": "decline"})
        prompt.assert_not_called()
        scratch_request = {"changes": [{
            "path": "scratch.txt", "kind": "add", "diff": "+scratch\n",
        }]}
        with patch("builtins.input", return_value="y"):
            self.assertEqual(bridge.approve("item/fileChange/requestApproval", scratch_request), {"decision": "accept"})
        self.assertEqual((self.root / "live.txt").read_text(encoding="utf-8"), "untouched")

    def test_bridge_declines_malformed_oversized_and_mismatched_item_changes(self):
        bridge = PermissionManagerBridge(self.permissions, self.work, live_workspace=self.root)
        requests = [
            {"changes": [{"path": "../live.txt", "kind": "update", "diff": "+bad"}]},
            {"changes": [{"path": "x", "kind": "unknown", "diff": "+bad"}]},
            {"changes": [{"path": "x", "kind": "add", "diff": "x" * 16001}]},
        ]
        for request in requests:
            with self.subTest(request=request):
                self.assertEqual(bridge.approve("item/fileChange/requestApproval", request), {"decision": "decline"})
        bridge.observe({"method": "item/started", "params": {"item": {
            "type": "fileChange", "id": "id-1", "changes": [{"path": "x", "kind": "add", "diff": "+original"}],
        }}})
        tampered = {"itemId": "id-1", "changes": [{"path": "x", "kind": "add", "diff": "+changed"}]}
        self.assertEqual(bridge.approve("item/fileChange/requestApproval", tampered), {"decision": "decline"})


if __name__ == "__main__":
    unittest.main()

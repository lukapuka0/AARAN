"""Offline regressions for bounded staging workspace listings."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aaran.agents.workspace import AgentWorkspaceError, TaskWorkspace


class ListingPermissions:
    def authorize_path(self, path, root, operation):
        return operation == "list"


class WorkspaceListingTests(unittest.TestCase):
    def setUp(self):
        sandbox = self.enterContext(tempfile.TemporaryDirectory())
        parent = Path(sandbox)
        root = parent / "workspace"
        root.mkdir()
        self.workspace = TaskWorkspace(
            parent, parent / "source", root, {}, ListingPermissions()
        )
        self.root = root

    def test_listing_accepts_exact_limit_and_counts_directories_with_files(self):
        (self.root / "docs").mkdir()
        (self.root / "readme.txt").write_text("sample", encoding="utf-8")
        with patch("aaran.agents.workspace._MAX_LIST_ENTRIES", 2):
            self.assertEqual(self.workspace.list_files(), ["docs/", "readme.txt"])
            (self.root / "docs" / "guide.txt").write_text("sample", encoding="utf-8")
            with self.assertRaisesRegex(AgentWorkspaceError, "listing exceeds"):
                self.workspace.list_files()

    def test_directory_only_tree_is_bounded_even_without_files(self):
        for name in ("notes/a", "notes/b", "notes/c"):
            (self.root / name).mkdir(parents=True)
        with patch("aaran.agents.workspace._MAX_LIST_ENTRIES", 2):
            with self.assertRaisesRegex(AgentWorkspaceError, "listing exceeds"):
                self.workspace.list_files("notes")

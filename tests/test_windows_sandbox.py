"""Regression tests for the Windows Codex launcher environment boundary."""

import os
import unittest
from unittest.mock import patch

from aaran.codex.app_server import AppServerClient


class WindowsSandboxEnvironmentTests(unittest.TestCase):
    def test_required_systemdrive_is_forwarded_without_inheriting_secrets(self):
        with patch.dict(os.environ, {
            "SYSTEMDRIVE": "Z:",
            "LOCALAPPDATA": r"C:\Users\fixture\AppData\Local",
            "OPENAI_API_KEY": "do-not-forward",
            "CODEX_API_KEY": "do-not-forward",
            "UNRELATED_PRIVATE_VALUE": "do-not-forward",
        }, clear=True):
            environment = AppServerClient._safe_environment(r"C:\scratch\codex-home")

        self.assertEqual(environment["SYSTEMDRIVE"], "Z:")
        self.assertEqual(environment["LOCALAPPDATA"], r"C:\Users\fixture\AppData\Local")
        self.assertEqual(environment["CODEX_HOME"], r"C:\scratch\codex-home")
        self.assertNotIn("OPENAI_API_KEY", environment)
        self.assertNotIn("CODEX_API_KEY", environment)
        self.assertNotIn("UNRELATED_PRIVATE_VALUE", environment)


if __name__ == "__main__":
    unittest.main()

"""Test bounded offline acceptance without applying a patch."""

import unittest

from aaran.tasks.trusted_checks import ExactTextPatchCheck


class ExactTextPatchTests(unittest.TestCase):
    def test_two_files_accept_exact_bytes_only(self):
        check = ExactTextPatchCheck([
            ("notes/status.txt", b"waiting\r\n", b"ready\r\n"),
            ("README.txt", b"before", b"after\n"),
        ])
        first = (b"--- a/README.txt\n+++ b/README.txt\n@@ -1 +1 @@\n"
                 b"-before\n\\ No newline at end of file\n+after\n")
        second = (b"--- a/notes/status.txt\n+++ b/notes/status.txt\n@@ -1 +1 @@\n"
                  b"-waiting\r\n+ready\r\n")
        self.assertEqual(check.expected_bytes, first + second)
        self.assertTrue(check(first + second))
        for candidate in (first, second + first, first + second + b"\n",
                          (first + second).replace(b"\r\n", b"\n"), bytearray(first + second)):
            self.assertFalse(check(candidate))

    def test_invalid_profiles_fail_before_creating_any_check(self):
        change = ("message.txt", b"before\n", b"after\n")
        invalid = [
            [], [change, ("MESSAGE.txt", b"a", b"b")],
            [("notes//status.txt", b"a", b"b")],
            [("notes/./status.txt", b"a", b"b")],
            [("notes/aux.txt", b"a", b"b")],
            [("notes/status.txt", b"same", b"same")],
            [("notes/status.txt", b"invalid\x00", b"good")],
            [("notes/status.txt", b"invalid\xff", b"good")],
            [("notes/status.txt", b"a" * 64_000, b"b")],
            [("notes/status.txt", b"a\n" * 513, b"b")],
        ]
        for index, profile in enumerate(invalid):
            with self.subTest(index=index), self.assertRaises(ValueError):
                ExactTextPatchCheck(profile)

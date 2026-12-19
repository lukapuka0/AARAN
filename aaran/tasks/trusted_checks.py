"""Small, in-process acceptance checks for trusted text-change profiles."""

from difflib import unified_diff
import re


class ExactTextPatchCheck:
    """Compile a bounded, trusted before/after profile into one exact patch.

    Profile authors supply canonical repository-relative paths and UTF-8
    bytes. The observed patch is compared as opaque bytes, never executed,
    parsed for authority, or applied. This check does not confer permission
    to access files or establish the correctness of arbitrary code.
    """

    MAX_FILES = 16
    MAX_PROFILE_BYTES = 64_000
    MAX_LINES_PER_FILE = 512
    MAX_PATCH_BYTES = 128_000
    _PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
    _RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                 *(f"LPT{i}" for i in range(1, 10))}

    def __init__(self, changes):
        if not isinstance(changes, (list, tuple)) or not 0 < len(changes) <= self.MAX_FILES:
            raise ValueError("Supply a bounded list of trusted text changes.")
        validated = []
        seen = set()
        total = 0
        for row in changes:
            if not isinstance(row, (list, tuple)) or len(row) != 3:
                raise ValueError("Expected a path and before/after bytes.")
            path, before, after = row
            if (not isinstance(path, str) or len(path) > 240
                    or any(not self._PART.fullmatch(part) or part.endswith(".")
                           or part.split(".", 1)[0].upper() in self._RESERVED
                           for part in path.split("/"))):
                raise ValueError("Use a canonical portable relative path.")
            if path.casefold() in seen:
                raise ValueError("Trusted change paths must be unique.")
            seen.add(path.casefold())
            if type(before) is not bytes or type(after) is not bytes or before == after:
                raise ValueError("Expected different before/after byte snapshots of an existing file.")
            total += len(before) + len(after)
            if total > self.MAX_PROFILE_BYTES:
                raise ValueError("Trusted text change profile exceeds the byte limit.")
            validated.append((path, self._lines(before), self._lines(after)))

        output = []
        for path, before, after in sorted(validated):
            for line in unified_diff(before, after, fromfile=f"a/{path}", tofile=f"b/{path}"):
                output.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
        self._expected = "".join(output).encode("utf-8")
        if len(self._expected) > self.MAX_PATCH_BYTES:
            raise ValueError("Expected patch exceeds the verification limit.")

    @classmethod
    def _lines(cls, data):
        if b"\x00" in data or data.count(b"\n") > cls.MAX_LINES_PER_FILE:
            raise ValueError("Expected bounded UTF-8 text.")
        text = data.decode("utf-8")
        lines = re.findall(r"[^\n]*\n|[^\n]+\Z", text)
        if len(lines) > cls.MAX_LINES_PER_FILE:
            raise ValueError("Expected bounded UTF-8 text.")
        return lines

    @property
    def expected_bytes(self):
        return self._expected

    def __call__(self, candidate):
        return type(candidate) is bytes and candidate == self._expected

"""Run real two-file Ollama acceptance from a reviewed, disposable checkout."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, "-B", "-m", "aaran.development_cli"]
OBJECTIVE = (
    "Change the text in the staging copy of message.txt from original to ready, "
    "and status.txt from pending to checked. Preserve each final newline. "
    "Use only the staging file tools; do not create or run a script."
)


class Blocked(RuntimeError):
    """Fixed operator-facing failure; do not echo raw subprocess output."""


def invoke(args, label, *, timeout=20, interactive=False, show_output=False):
    try:
        result = subprocess.run(
            args, cwd=ROOT, timeout=timeout, check=False,
            capture_output=not (interactive or show_output),
            stdin=None if interactive else subprocess.DEVNULL,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    except subprocess.TimeoutExpired:
        raise Blocked(f"{label} timed out.") from None
    except OSError:
        raise Blocked(f"{label} could not start.") from None
    if result.returncode:
        raise Blocked(f"{label} failed (exit {result.returncode}).")
    return result.stdout


def read_json(args, label):
    try:
        return json.loads(invoke(args, label))
    except (TypeError, ValueError, UnicodeError):
        raise Blocked(f"{label} did not return valid JSON.") from None


def assert_fixture(run):
    fields = {
        "pilot.txt": b"AARAN offline development pilot v1:paired\n",
        "project/message.txt": b"original\n",
        "project/status.txt": b"pending\n",
    }
    for name, expected in fields.items():
        try:
            actual = (run / name).read_bytes()
        except OSError:
            raise Blocked("A paired fixture file could not be read.") from None
        if name == "pilot.txt":
            actual = actual.replace(b"\r\n", b"\n")
        if actual != expected:
            raise Blocked("The paired fixture marker or original bytes changed.")


def accept(commit, model):
    head = invoke(["git", "rev-parse", "HEAD"], "Read checkout commit")
    if head.strip() != commit.lower().encode("ascii"):
        raise Blocked("This checkout does not match the reviewed commit.")
    status = invoke(["git", "status", "--porcelain", "--untracked-files=no"], "Check tracked checkout files")
    if status.strip():
        raise Blocked("Use a clean, separate checkout of the reviewed draft.")

    invoke(
        [sys.executable, "-I", "-B", "-c", "import asyncio; asyncio.run(asyncio.sleep(0))"],
        "Plain Python asyncio startup", timeout=10,
    )
    invoke(
        [sys.executable, "-B", "-c", "import ollama, httpx"],
        "Import the installed Ollama client",
    )
    invoke([*CLI, "preflight", "--ollama-model", model], "Local Ollama preflight", show_output=True)

    # Keep each run for review; the CLI requires its target not to exist.
    run = Path(tempfile.mkdtemp(prefix="aaran-live-")) / "pilot"
    print(f"Acceptance run directory: {run}", flush=True)
    print("Review each prompt. Only approve staging for the two fixture files.", flush=True)
    invoke(
        [*CLI, "run", OBJECTIVE, "--fixture-profile", "paired", "--guided-fixture-plan", "--ollama-model", model,
         "--run-dir", str(run)],
        "Real local Ollama pilot", timeout=None, interactive=True,
    )
    assert_fixture(run)

    history = read_json([*CLI, "history", str(run)], "Reopen plan history")
    if not isinstance(history, list) or not 1 <= len(history) <= 2:
        raise Blocked("Expected one or two saved development plans.")
    ready = []
    seen = set()
    for row in history:
        plan = row.get("plan_id") if isinstance(row, dict) else None
        if not isinstance(plan, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", plan):
            raise Blocked("Saved history did not contain a valid plan ID.")
        if plan in seen:
            raise Blocked("Saved history contains a duplicate plan.")
        seen.add(plan)
        result = read_json([*CLI, "inspect", str(run), plan, "--json"], "Reopen saved plan")
        if not isinstance(result, dict) or result.get("plan_id") != plan:
            raise Blocked("Reopened plan did not match its saved ID.")
        if result.get("ready_for_human_approval") is True and result.get("verification") == "passed":
            ready.append(plan)
    if len(ready) != 1:
        raise Blocked("Exactly one verified two-file proposal must reopen.")
    assert_fixture(run)
    print(f"PASS: {model}, verified plan {ready[0]}, original bytes unchanged; commit {commit.lower()}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--model", default="qwen3.5:9b")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-fA-F]{40}", args.expected_commit):
        parser.error("--expected-commit must be the full 40-digit reviewed Git commit")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", args.model):
        parser.error("--model must be an exact installed Ollama model tag")
    try:
        accept(args.expected_commit, args.model)
    except (Blocked, OSError) as exc:
        print(f"STOP: {exc if isinstance(exc, Blocked) else 'Local acceptance storage was unavailable.'}",
              file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("STOP: acceptance interrupted; nothing was applied.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

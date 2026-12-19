# Staged patch verification

`StagedPatchVerifier` is an opt-in task service for static checks of the
latest completed dispatch's single staged unified diff. It does not change
normal task dispatch, review, approvals, or apply behavior.

Trusted composition supplies the permission-checked patch reader and a
mapping of versioned check IDs to fixed, deterministic, bounded callables.
The reader receives task, agent, and dispatch identity, verifies that
binding, and returns a bounded byte snapshot. It must use the adapter's
authorized read path rather than paths from agent metadata. Adapters that
cannot provide a dispatch-bound snapshot should not be exposed through
the reader. Checks receive bytes, not a path or a model-supplied command.
Use a new check ID when the check or its configuration changes.

The managed task store saves the latest receipt: check, dispatch, agent,
content fingerprint, and outcome. It stores neither patch text nor
exception details. A read-back status only reports a current pass if
the same check and dispatch still have identical readable bytes.
Denials, reported timeouts, a failed check, and store conflicts never
produce a new successful receipt. Reads and writes still run through
the existing task permission checks.

This is static evidence about one patch, not about the full workspace,
the project base, or executable behavior. The verifier does not run
subprocesses, launch a sandbox, enforce its own execution deadline, or
approve/apply/publish a patch. Do not treat a pass as authorization or as
a final security review. Production integration is a separate step.

```sh
python -B -m unittest discover -s tests -p test_staged_verification.py -v
```

## Fixture review handoff

The opt-in `status(..., expected_receipt=receipt)` comparison lets a
review presenter require the receipt that accompanied that review. A
new successful check on different bytes does not revive an older review.

The offline acceptance test uses the real planner, local staging adapter,
permission checks and task store with scripted model responses. It
persists a review-to-receipt link, reopens it from a fresh store, and
demonstrates that failed checks, changed or re-verified bytes, and read
denial cannot show a ready review. It enforces exactly one dispatch per
fixture task because the local reader cannot retrieve historical bytes
for individual dispatches. That restriction has not been generalized to
live integration. The fixture can report “ready for human inspection,”
not approval or permission to apply or publish. It never runs the
candidate.

```sh
python -B -m unittest discover -s tests -p test_verified_review_handoff.py -v
```

Staged text diffs use LF as the line delimiter and explicitly mark a
missing final newline. A CR or Unicode separator inside a line is not a
separate Git line. The byte-level artifact and receipt retain these
details; no patch is applied by the verifier.

## Trusted profiles for known text edits

`ExactTextPatchCheck` is a reusable, in-process check for a caller that
already knows the expected before/after bytes of each existing text file.
It supports a small, bounded set of distinct paths and preserves LF, CRLF
and missing final newlines. The paired CLI fixture uses this check via
the same receipt-bound verifier. A partial patch or any extra bytes fail.

Keep profiles in trusted application configuration, separate from model
output. This is not permission to read paths, run tests selected by a
model, or apply any proposal. It does not yet support arbitrary project
discovery, new-file or deletion semantics, or a general correctness test.

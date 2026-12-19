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

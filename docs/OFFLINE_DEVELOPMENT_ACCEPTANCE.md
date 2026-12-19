# Offline development acceptance

The first acceptance scenario reuses the existing PlanningService,
PlanCoordinator, adapter registry, LocalModelAgent, TaskWorkspace, and
disk-backed TaskStore. It changes no runtime permissions or default behavior.

Run from the repository root using the test environment:

```sh
python -B -m unittest discover -s tests -p test_local_agent.py -k OfflineDevelopmentAcceptanceTests -v
```

The scenarios verify:

1. A plain-language fixture objective produces a plan via a scripted model.
   Dispatch cannot start until the plan is approved; a declined plan creates
   no child task or staging workspace.
2. The coordinator selects a coding-capable adapter through its registry.
   The real local adapter writes to a temporary, permission-checked workspace.
3. A trusted fixture check reads the staged output and rejects the first
   candidate. The fixture review records that result in the existing plan.
4. A separately approved correction plan references the original plan and
   uses a second adapter registration. The staged result passes the check.
   Both diffs are retained and the source remains unchanged.
5. A fresh coordinator and task store reopen the persisted review history.

The models and review decisions are scripted; the fixture check, permission
paths, staged artifacts, and persistence are real. The two registrations
exercise provider-neutral selection, not interoperability with two live
coding systems. The scenario does not execute agent-authored code or shell
commands, apply a patch, roll back a live change, publish a PR from AARAN, or
automatically approve or retry a plan. The fixtures and history live only
inside the test's temporary directory.

Next: add a bounded, trusted verification handoff that ties check evidence
to an exact staged candidate. Keep test command authority outside the model;
a failed, denied, timed-out, or stale result must not become review-ready.
Prove those transitions offline before adding a live test-execution adapter,
automatic correction, or publishing.

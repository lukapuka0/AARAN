# Integrated development pilot

Run from the repository root:

```text
python -B -m aaran.development_cli run "Make the staged message ready" --run-dir my-pilot-run
```

Choose a run directory that does not exist, or omit it for a new temporary
directory. The pilot creates a synthetic text project, not a copy of the
current repository. The default provider is scripted and uses no network.
It intentionally produces a failed first patch. Answer `y` to the plan,
dispatch and individual staging-write prompts to try each candidate. The
correction is a new plan with fresh approvals, its own staging workspace,
and a link to the failed plan. The exact passing diff is presented for
human approval; the CLI has no command to apply it.

```text
python -B -m aaran.development_cli history my-pilot-run
python -B -m aaran.development_cli inspect my-pilot-run PLAN_ID
python -B -m aaran.development_cli recover my-pilot-run
```

Use the initial or correction plan ID printed by the run or recovered with
`history`. History lists saved plan states and correction links without model
calls or writes. It does not revalidate the proposed change; use `inspect` for
that. Inspection makes no model call and rechecks whether the review still
matches the exact patch. Only use recovery after the original process
stops. It marks interrupted tasks paused, keeps history and staged output,
and never retries or reuses a prior approval. This pilot does not yet resume a partially
finished candidate; start a fresh run if one was interrupted.

## Real local model, same workflow

With an already installed local model that supports JSON and tool calls,
add `--ollama-model INSTALLED_TAG` to the same run command. The CLI uses the
existing adapter with a fixed loopback endpoint, no redirects or proxies,
and no cloud fallback. The Ollama server must report cloud disabled before
each inference; older servers without that status fail closed. Configure
the server using [Ollama's local-only settings](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features)
and do not supply an Ollama API key. The pilot neither downloads a model
nor uses a paid API. The
adapter boundary is tested with a fake Ollama transport; live inference and
GPU performance are not verified by these tests. Start with an existing
small tool-capable model rather than selecting a larger model for this
single-file task.

The workflow service itself imports no inference provider or coding agent.
Composition injects a ModelRouter, existing plan/agent orchestration,
fixed static verifier and permission-checked artifact reader. The CLI
authorizes agent execution and workspace writes separately in assist
mode. Only the dedicated task-state store uses automatic bookkeeping.
No generated code is run, and no existing project, execution gate,
source file, branch, or patch is modified or applied by this pilot.
The fixed check covers one text fixture, not arbitrary code correctness
or a full security review.

## Integration and approval order

- [#2](https://github.com/lukapuka0/AARAN/pull/2) validates portable
  regression tests and independent read-only CI. Review it first to
  establish Linux/Windows checks. No functional dependency.
- [#3](https://github.com/lukapuka0/AARAN/pull/3) and
  [#6](https://github.com/lukapuka0/AARAN/pull/6) are independent offline
  acceptance and restart tests. Review them in either order.
- [#4](https://github.com/lukapuka0/AARAN/pull/4) introduces exact-patch
  verification. [#5](https://github.com/lukapuka0/AARAN/pull/5) depends
  on #4 and adds receipt-bound review. This CLI is stacked on #5.
  Retarget each dependent draft to main only after its prerequisite lands,
  and check the resulting diff and tests before approval.

The actual heads of #2–#6 were merged into a disposable local worktree
without conflicts (241 passed, one expected Windows-only skip under Linux).
No remote branch was changed for that consolidation. The hosted Windows
passes from #2 cover only #2, not these later drafts. The pilot adds tests
for correction and restart readback, permission denial, stale evidence,
unmodified source, refusing an existing project, and the optional local
adapter wiring.

## Multiple-file acceptance

Choose `--fixture-profile paired` to require both a message and a status
edit. The profile is selected by the operator, not the model, and follows
the run across readback. The static verifier rejects any partial or
unexpected patch. Each staged write still has its own permission prompt.
This is a curated fixture profile, not a general-purpose arbitrary project
or test runner. See the [local acceptance checklist](LOCAL_DEVELOPMENT_ACCEPTANCE.md).

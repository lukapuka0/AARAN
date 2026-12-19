# Integrated validation checkpoint

This is validation evidence, not a release-readiness claim. Only a real
local Windows two-file run with fresh permission prompts, exact patch
verification, restart readback and byte-identical source meets the live
acceptance milestone. No generated patch is run or applied.

## Exact integration baseline

The detached validation tree
`0a6bd8a645460864c47ca0c9cc1d006c5fd4222d` combines the published heads
of #2, #3, #4, #5, #6, #7, #9, #10, #11, #12, #13, #14 and #15 without
merge conflicts. The standalone validation draft must never be merged.
Local Linux regression: **272 passed, one expected skip**. Earlier hosted
Windows evidence through #7 is not evidence for this newer stack,
and hosted Windows cannot validate a user's Ollama service or GPU. The newer
[hosted matrix](https://github.com/lukapuka0/AARAN/actions/runs/50485098847)
was queued from [validation-only #16](https://github.com/lukapuka0/AARAN/pull/16).
Review #2 first; #3, #6, #9 and #12 are independent; review the functional
stack #4 → #5 → #7 → #10 → #11 → #13 → #14 → #15 before this follow-up.

## Component evidence

| Component and expected behavior | Classification | Actual result and limitations |
| --- | --- | --- |
| Linux runtime starts and runs the complete offline suite | Verified through real-world execution | The exact integrated tree completed in a Linux cloud session. Live inference is not part of the suite. |
| Model routing chooses an eligible provider; agent registry selects a compatible adapter | Verified through automated integration testing | Real application routing and registry with controlled providers, including selection and failure paths. |
| Ollama, OpenAI, Anthropic and Google transport response contracts | Verified through simulated testing only | Injected transports; no paid calls. An installed local tag and cloud-disabled status do not prove inference works. |
| Plan, approval, dispatch, correction and review stay linked | Verified through automated integration testing | The paired CLI uses real orchestration and permission prompts with scripted or transport-fixture responses. Denial and incomplete candidates cannot show readiness. |
| Workspace separation, read/write scoping and patch generation | Verified through automated integration testing | Filesystem tests use disposable sources; expected edits are staged separately. Case behavior, Windows line endings and missing final newline have distinct regression cases. |
| Exact verification and bounded trusted profiles | Verified through automated integration testing | Static, receipt-bound checks reject incomplete and stale patches; no arbitrary tests or code execution. |
| Persistent task history and restart | Verified through automated integration testing | A fresh CLI invocation finds linked plans and checks the exact current proposed patch. Recovery pauses unfinished tasks and does not redispatch. |
| Error handling, timeouts and resource ownership | Verified through automated integration testing | Fake connection/timeout paths, bounded metadata calls, cancellation/error tests and CLI cleanup. Non-cooperative in-process adapter termination is not guaranteed. |
| Windows local runtime, installed Ollama, actual two-file inference | Implemented but unverified | Managed Windows Python started, but plain asyncio did not complete before the external deadline and managed access to Ollama loopback was denied. This did not establish a failure in the normal Windows terminal or Ollama itself. No live inference was attempted. |
| General project development and broader artifact history | Partially implemented | Pilot uses predetermined existing text fixtures and one candidate artifact per dispatch. Arbitrary project discovery, file creation/deletion acceptance and general executable verification are not proven. |
| Windows TaskStore broker | Partially implemented | Protocol and fake transport exist; production Windows service and broker transport are not implemented. |
| Live internet research and standalone desktop/voice assistant | Not implemented | Research evidence is fixture-backed. Advanced UI and voice are deferred. |

## Defect corrected in this follow-up

The Windows guide previously printed the live run exit code and then
asked the operator to pick a plan manually. A standalone inspect process
returns success when it can inspect a declined, failed or stale record.
That exit code alone could be mistaken for live acceptance. The validation
runner now requires a pinned clean checkout, a successful live paired run,
exactly one reopened verified proposal and a byte-for-byte source check.
The JSON inspection regression covers failed, passing and stale candidates.
With this follow-up, the combined Linux tree passed **273 tests, one skipped**.
The PowerShell wrapper needs validation on Windows; the Linux checks do
not claim to have executed it.

## Remaining owner action

After reviewing this draft, follow
[Windows local acceptance](LOCAL_DEVELOPMENT_ACCEPTANCE.md#one-command-acceptance-after-setup)
in normal PowerShell. Report the exact commit and the final PASS line, or
the first failing stage. Do not change security settings to get a pass.

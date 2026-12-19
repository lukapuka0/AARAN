# Current status

Snapshot: 2026-12-19, UTC. `main` verified at `950110b`.
The following changes are **not merged**.

| PR | Status and dependency |
| --- | --- |
| [#2](https://github.com/lukapuka0/AARAN/pull/2) | Ready for owner review; independent Linux/Windows CI baseline. |
| [#3](https://github.com/lukapuka0/AARAN/pull/3) and [#6](https://github.com/lukapuka0/AARAN/pull/6) | Independent drafts for offline correction and restart approval coverage. |
| [#4](https://github.com/lukapuka0/AARAN/pull/4) | Draft exact-byte static patch verification and portability fix. |
| [#5](https://github.com/lukapuka0/AARAN/pull/5) | Draft stacked on #4; binds offline review to its verification receipt. |
| [#7](https://github.com/lukapuka0/AARAN/pull/7) | Draft stacked on #5; interactive synthetic development CLI and opt-in local model wiring. |
| [#9](https://github.com/lukapuka0/AARAN/pull/9) | Draft coordination hub; shared-account proposals need private immutable endorsement. |
| [#10](https://github.com/lukapuka0/AARAN/pull/10) | Draft stacked on #7; curated two-file staging, exact verification and local acceptance checklist. |

Additional verified evidence: the combined Linux tree including #9 and
#10 passed 261 tests with one expected skip. These additions have not
been tested on hosted Windows. See [owner review checkpoint](coordination/APPROVAL_ORDER.md).

Verified: the [exact combined hosted tree](https://github.com/lukapuka0/AARAN/actions/runs/50458944392)
passed 249 tests on Linux (1 expected skip) and 245 tests each on Windows
Python 3.12 and 3.14 (5 expected skips each). The validation-only PR #8
was closed without merging. These are not local PC acceptance results.

Simulated: planning and correction on a synthetic project, the peer
reviewer, the Ollama transport in tests, and public-web research sources.
Staging, permission prompts, patch verification and persistent readback
on the tested paths are real.

Not verified or not present: live Ollama inference/GPU on the owner's PC,
production Windows broker transport, live web research, modern desktop UI
and AARAN publishing or applying its own changes. The described GitHub
workflow is not a direct bridge into separate AI chat sessions.

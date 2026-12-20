# Local acceptance: AARAN development CLI

The pilot uses a fresh synthetic project and never stages against your
existing checkout. Run it from a separately reviewed checkout of the
CLI draft, not by merging to main. The original one-file CLI is in #7;
this follow-up adds the two-file `paired` profile.

## Offline first

From the reviewed checkout in PowerShell, with a functioning Python 3.12:

```powershell
py -3.12 -B -m aaran.development_cli run "Synchronize the message and status" --fixture-profile paired
```

Read each prompt. The simulated first attempt writes only one file, which
must fail verification. The correction asks separately for permission on
both files. It can only show a proposal if both known edits appear in the
exact patch. A denied second write must not show a ready proposal. Use
the printed run directory and IDs:

```powershell
py -3.12 -B -m aaran.development_cli inspect "<run directory>" "<plan ID>"
```

Check that `project/message.txt` and `project/status.txt` still contain
`original` and `pending`. Preview the correction without applying it.
Recovery is for a stopped process only; it marks interrupted records paused.

## Real two-file inference on Windows

Use a **fresh PowerShell window** and an already installed Ollama service
and model. Do not modify Windows security, run elevated, or download a model
for this pilot. Use any already installed Python 3.12+ that passes the
event-loop check; the commands below use Python 3.12 as an example.
If your normal terminal only has a different compatible version, replace
`-3.12` consistently. The managed session and your normal terminal may
behave differently; a stalled runtime is not a passing acceptance result.

```powershell
py -0p
py -3.12 -B -u -c "import asyncio,faulthandler; faulthandler.dump_traceback_later(6,exit=True); asyncio.run(asyncio.sleep(0)); faulthandler.cancel_dump_traceback_later(); print('asyncio passed')"
```

Stop if this does not print `asyncio passed`. Once you have reviewed this
draft, use a separate disposable checkout; the commands do not touch
your existing AARAN folder. The Python Ollama client is a free dependency;
skip the install if it is already available in the interpreter you use.

```powershell
$Checkout = Join-Path $env:TEMP ("aaran-local-review-" + [guid]::NewGuid().ToString("N"))
git clone --single-branch --branch dev/real-local-acceptance https://github.com/lukapuka0/AARAN.git $Checkout
if ($LASTEXITCODE -ne 0) { throw "Could not clone the reviewed draft" }
Set-Location $Checkout
git rev-parse HEAD
py -3.12 -m venv .venv
if ($LASTEXITCODE -ne 0) { throw "Could not create the pilot environment" }
$Python = Join-Path $Checkout ".venv\Scripts\python.exe"
& $Python -m pip install --only-binary=:all: ollama==0.6.5
if ($LASTEXITCODE -ne 0) { throw "Could not install the Python client" }
$Model = "qwen3.5:9b"
& $Python -B -m aaran.development_cli preflight --ollama-model $Model
if ($LASTEXITCODE -ne 0) { throw "Local Ollama preflight did not pass" }
```

Check that the printed commit matches the exact draft head you reviewed.
Replace `$Model` only with an exact, already installed tag supporting JSON
and tool calls. The preflight makes read-only loopback requests, not an
inference request; it confirms cloud-disabled status and the installed tag.
If cloud status cannot be confirmed, stop. See the
[Ollama local-only documentation](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features).
Do not supply credentials or route through another service.

```powershell
$Run = Join-Path $env:TEMP ("aaran-local-run-" + [guid]::NewGuid().ToString("N"))
& $Python -B -m aaran.development_cli run "Change the staged message to ready and status to checked. Keep a final newline in both files." --fixture-profile paired --ollama-model $Model --run-dir $Run
$PilotExit = $LASTEXITCODE
Write-Host "Pilot exit code: $PilotExit"
```

Read the plan, dispatch and per-file write prompts. Approve only the
synthetic two-file scope. No correction is necessary if the first
candidate passes. A failed verification may offer a new plan with fresh
approvals; a denied write must not yield a ready proposal. A passing run
shows both paths in the preview and reports no application of the patch.

After the original process exits, launch a **separate CLI process** to
discover and reopen saved plans, even if you did not keep the IDs:

```powershell
$Plans = & $Python -B -m aaran.development_cli history $Run | ConvertFrom-Json
$Plans | Format-Table plan_id, plan_state, corrects, correction_plan_id
# Choose the plan ID from the successful proposal (the correction if one was used):
$Plan = Read-Host "Plan ID to inspect"
& $Python -B -m aaran.development_cli inspect $Run $Plan
$Message = [BitConverter]::ToString([IO.File]::ReadAllBytes((Join-Path $Run "project\message.txt"))).Replace("-", "")
$Status = [BitConverter]::ToString([IO.File]::ReadAllBytes((Join-Path $Run "project\status.txt"))).Replace("-", "")
if ($Message -ne "6F726967696E616C0A" -or $Status -ne "70656E64696E670A") { throw "Baseline bytes changed" }
Write-Host "Both source fixtures remained byte-identical."
```

Only after an interrupted process
has stopped, use `& $Python -B -m aaran.development_cli recover $Run`;
it may pause records but will never redispatch. Report the exact reviewed
commit, Python version, model tag, whether both staged edits verified and
reopened, and whether baseline bytes stayed unchanged. No private logs needed.

Cloud tests use simulated inference and exercise failure, denial, history,
and workspace behavior. They do not confirm this PC's loopback access,
real model output, GPU utilization, or Windows end-to-end success.

## One-command acceptance after setup

The validation draft also provides [a reviewable PowerShell runner](../scripts/accept-local-windows.ps1).
It does not change settings, install packages, apply patches, or answer
permission prompts. Use a **clean, separate checkout** of
`dev/windows-live-acceptance-check` and copy the full commit from the
reviewed draft. Supply an already prepared Python with Ollama's Python
client installed. For example, from that checkout:

```powershell
$Reviewed = Read-Host "Paste the full reviewed validation-draft commit"
.\scripts\accept-local-windows.ps1 -ExpectedCommit $Reviewed -Python .\.venv\Scripts\python.exe -Model qwen3.5:9b
```

The runner requires a successful paired live run and exactly one verified
proposal reopened by a separate CLI process. It checks the unchanged source
bytes and prints one final PASS line with the selected model and commit.
A zero exit code from a standalone `inspect` command is not evidence that a
proposal verified. A metadata preflight pass is not evidence of inference.
If the script stops, preserve the run directory for diagnosis and report
the first failing step, without sharing private prompts, paths or logs.

## Python runner for the corrected local pilot

If the PowerShell script is blocked by execution policy, use the Python
runner. It does not change execution policy or run generated code.
Use a fresh checkout of the review branch and a Python environment with
the Ollama client already installed. Check the full reviewed commit from
the pull request before using its runner. From a PowerShell terminal:

```powershell
$Reviewed = Read-Host "Full reviewed commit from the pull request"
$Checkout = Join-Path $env:TEMP ("aaran-structured-" + [guid]::NewGuid().ToString("N"))
git clone --single-branch --branch dev/ollama-structured-recovery https://github.com/lukapuka0/AARAN.git $Checkout
if ($LASTEXITCODE -ne 0) { throw "Clone failed" }
if ((git -C $Checkout rev-parse HEAD) -ne $Reviewed) { throw "Commit did not match" }
Set-Location $Checkout
$Python = Read-Host "Full path to the Python executable that passed Ollama preflight"
& $Python -B .\scripts\accept_local_windows.py --expected-commit $Reviewed --model "<exact-installed-tag>"
```

Use the same exact installed tag you validated; a different installed
Qwen or Gemma tag can be passed without changing the runner. If a model
cannot satisfy structured planning or native tools, the pilot records
a failure rather than falling back to simulated inference. Review and
answer each approval interactively. Send the final PASS line or the first
stage/category error; a separate successful inference test alone does not
prove this workflow.

The original run ended before a saved plan or permission prompt. The
model's raw response was not captured, so invalid JSON, an incomplete plan,
an unavailable route, and other early request failures must be distinguished.
The corrected CLI prints bounded diagnostics without exposing model text
or reasoning. Ollama receives a [JSON schema](https://docs.ollama.com/capabilities/structured-outputs)
on plan and review turns, not on tool turns. The pilot retries an invalid
final response once on the local route using a fixed correction prompt.
The validator still checks plan semantics before any approval or dispatch.

The opt-in local pilot can also repair one malformed agent completion
summary, when the original turn and time budget permits. This recovery
turn is text-only: it requests a structured summary of recorded results,
does not grant tools, and fails if the model requests an action. It does
not repeat writes or dispatch, override a failed/denied operation, or
change the exact-patch review requirement.
### Guided plan for the paired local runner

The runner requests a structured staging-only proposal: one task ID and the
exact two file edits, including their known starting text and final newlines.
A plan with a wrong starting value or additional actions is rejected before
any permission prompt. The model still generates the plan and performs the
staged edits after approval. Rejections report a fixed code for each attempt,
not the model response. A live pass still requires verified reopen.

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

## Real inference on the owner’s PC

Use an already installed Ollama server and Python client, with a small
installed model that supports structured output and tool calls. Verify
that the server is in [local-only mode](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features).
The CLI refuses API keys, redirects and proxies and requires the local
server to report cloud disabled. If that status is unavailable, stop;
do not reroute to cloud or download a different model for this milestone.

```powershell
ollama list
py -3.12 -B -m aaran.development_cli run "Make the fixture message ready" --ollama-model "<installed local tag>"
```

Start with the default one-file fixture, then repeat with
`--fixture-profile paired` only after the first real run is verified.
A real model need not fail its first attempt. Record Python version,
model tag, successful/failed/denied states and whether readback confirmed
the exact unchanged source. Do not share private prompts or full machine logs.

If even plain asyncio stalls, verify Python separately with a fixed timeout.
This test does not load AARAN or change Windows protections:

```powershell
py -3.12 -B -u -c "import asyncio,faulthandler; faulthandler.dump_traceback_later(6,exit=True); asyncio.run(asyncio.sleep(0)); faulthandler.cancel_dump_traceback_later(); print('asyncio passed')"
```

The staged workflow and mock provider wiring are tested. Live inference,
GPU utilization and this exact PC’s Windows environment are not confirmed.

# Offline local workflow acceptance handoff

## Current architecture

AARAN owns tasks in the filesystem-backed TaskRepository by default. TaskManager enforces PermissionManager checks. PlanCoordinator persists a proposed plan and requires explicit plan approval before dispatch. AgentTaskOrchestrator selects a registered agent. The local agent uses a fakeable ModelRouter and an isolated staging workspace. Workspace output is recorded for review and is not applied to the project by this flow. The broker client remains an injected abstraction with an in-process fake transport. It is not configured as the default store.

Existing tests already cover the intended acceptance path. The planning/local-agent test produces a staging file, records task results and artifacts, reviews persisted output, and asserts that the source project file was not changed. Existing planning and CLI-facing tests cover approval before dispatch and denial preventing fake-agent invocation. No new test was justified by the inspected coverage.

## Review status improvement

Task inspection now reports read-only change and approval status. A local unified-diff artifact is reported as staged for review. Explicit nonempty Codex applied-path metadata is reported as applied paths recorded. Other tasks report application status unknown. The latest persisted agent-task decision is shown as approved or denied. A recorded resume request is shown as prepared but still needing fresh approval. Completion status by itself never implies application or approval.

Changed files for this handoff are agent.py, tests/test_agents.py, and this document.

## Verification from this session

Offline checks that avoid asyncio startup passed:

- python -B -m unittest tests.test_agents.AgentArchitectureTests.test_task_summary_distinguishes_staged_applied_and_unknown_changes -v — 1 passed.
- python -B -m unittest tests.test_agents.AgentArchitectureTests.test_task_summary_distinguishes_staged_applied_and_unknown_changes tests.test_agents.AgentArchitectureTests.test_cli_inspection_reports_persisted_denial_and_resume_approval_state -v — 2 passed.
- python -B -m unittest tests.test_task_broker_protocol tests.test_task_store tests.test_permissions -q — 45 passed.
- Combined synchronous focused checks — 47 passed.

The plain runtime probe was bounded to 12 seconds and exited with code 124:

- python -B -c "import asyncio, faulthandler, os, threading; faulthandler.dump_traceback_later(5); timer=threading.Timer(12, lambda: os._exit(124)); timer.daemon=True; timer.start(); asyncio.run(asyncio.sleep(0)); timer.cancel(); print('asyncio.run completed')"

At 5 seconds, the traceback showed Python 3.14 blocked in socket.accept() from socket._fallback_socketpair, called by asyncio.proactor_events._make_self_pipe during asyncio.new_event_loop. The test-specific bounded command also stalled before the test body at tests/test_local_agent.py:664, where asyncio.run(coordinator.dispatch_plan(...)) starts.

The planning/local-agent end-to-end result therefore remains unverified in this environment. The Dot reported a separate known-good 33-test focused baseline on Windows. That count was not reproduced here. A previous full-suite run in this checkout reported 215 passed and 6 skipped, but it does not remove the current event-loop limitation.

## Working-tree and safety notes

Git status could not be obtained because Git rejected the checkout ownership. No safe.directory setting was changed. The review-status addition does not apply artifacts or change permissions. No TaskState records, runtime routing, PermissionManager behavior, security settings, Codex gates, or broker configuration were changed. No model provider, network, or paid API was called.

## Bounded acceptance invocation

To make a future stall visible as TIMEOUT rather than an apparent pass, invoke the unittest in a subprocess with a deadline. This PowerShell command pattern runs the complete named acceptance test and does not skip or replace it:

    @'
    import subprocess, sys
    command = [sys.executable, "-B", "-m", "unittest", "-v",
               "tests.test_local_agent.LocalAgentTests.test_approved_plan_dispatches_to_local_agent_and_review_sees_persisted_result"]
    try:
        result = subprocess.run(command, timeout=20, check=False)
    except subprocess.TimeoutExpired:
        print("TIMEOUT: acceptance test exceeded 20 seconds", flush=True)
        raise SystemExit(124)
    raise SystemExit(result.returncode)
    '@ | python -B -

The timeout wrapper behavior was checked with a disposable child that sleeps for 30 seconds and a 2-second deadline. It printed TIMEOUT and terminated the child. This verifies deadline reporting, not the acceptance test result. On this Windows command runner, the reported native exit code was 1 despite SystemExit(124), so use the explicit TIMEOUT output as the distinction.

Environment inspection found only Python 3.14 at C:\Users\rodin\AppData\Local\Programs\Python\Python314\python.exe. The py launcher reported no installed Python interpreters, and neither .venv nor venv exists in the checkout. No alternate supported environment was found.

## Next product milestone

The current end-to-end planning/local-agent integration remains open because this runtime blocks Windows Python 3.14 asyncio self-pipe initialization. Separately, the next product milestone is an offline-first public research workflow. AARAN should dispatch a research objective to a replaceable agent, check PermissionManager at each search and fetch tool boundary, and collect a cited report with an access log. Begin with mocked providers and keep outbound networking disabled. First resolve the test-host event-loop restriction without changing AARAN's event-loop policy or sandbox controls, then rerun the existing integration test with a bounded timeout.

## Offline public research seam

Added a synchronous injected ResearchBackend and ResearchComposer seam in aaran/agents/research.py. PermissionCheckedResearchTools calls PermissionManager for each search and fetch before calling the backend. Each workflow invocation receives an isolated access-log scope. Denial and backend failures expose only that invocation's audit entries. The report includes citations tied to fetched fixture source IDs and a per-operation access log. Fetched source text is supplied as structured source data, including instruction-like text, and is never executed by the workflow. A fake adapter registers through AgentAdapterRegistry and returns citations and the access log through AgentResult.get_result. No network backend or default registry registration exists.

Verification command: python -B -m unittest tests.test_research_workflow -v — 4 passed. Coverage includes approved fixture search/fetch, citation and access records, instruction-like fixture content retained as data, denial preventing the search backend call, sequential workflow reuse, isolated denial and backend-error logs, and interchangeable registry/result behavior.

The fixture demo is directly runnable with python -B -m aaran.agents.research_demo. It uses only example.test fixture data and the interactive PermissionManager prompt. Approval for both fixture reads prints a cited result and per-operation log. Declining search prints a denial record and an empty backend-call list. The optional --persist-fixture flag creates a uniquely named TaskState directory under the system temporary directory, requires separate agent_task approval, saves the report through TaskManager and the existing orchestrator result conversion, then reopens and prints saved history. The output includes the exact task ID and directory for later inspection. The default command does not persist a task. Entry-point tests use and clean only their isolated temporary stores.

Verification command: python -B -m unittest tests.test_research_demo -v — 4 passed, including opt-in saved report readback and denied dispatch with no backend calls and no successful result.

Remaining work is production task orchestration integration and persistence of research access records through AARAN task history. The registry adapter test is synchronous and calls the contract directly. It does not prove asyncio orchestration dispatch. A real network backend needs separate review for public-address checks, DNS rebinding, redirects, response-size limits, and timeouts. HTTPS prefix validation in this fixture seam is not a network security boundary. Outbound networking remains disabled. The next narrow step is to pass research evidence and access-log metadata through the existing approved TaskStore result path using a synchronous store-level test, before any network backend work.

## Task history result round trip

The read-only agent_task_history response now includes persisted agent_result_metadata so a research access log can be inspected alongside result evidence. A synchronous test writes two isolated synthetic research Task records through TaskManager.save_managed_task, reopens them through a fresh TaskManager, and reads them through the existing history handler. It verifies citation and access-log task isolation.

Verification command: python -B -m unittest tests.test_research_persistence tests.test_research_demo -v — 3 passed.

This synchronous fixture path exercises AgentTaskOrchestrator's existing result conversion without entering its asynchronous dispatch method. It is a demo-only path and is not default agent registration. Normal async CLI dispatch remains unverified because the Windows Python 3.14 asyncio startup hang documented above.

import contextlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest

import httpx
from unittest.mock import Mock, patch

from aaran import development_cli as cli
from aaran.domain.models import TaskStatus


class DevelopmentCLITests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name) / "run"

    def invoke(self, args, answers=()):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("builtins.input", side_effect=answers) as prompt:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(args)
        return code, stdout.getvalue(), stderr.getvalue(), prompt

    def run_demo(self, answers):
        return self.invoke(["run", "Make the staged message ready", "--run-dir", str(self.root)], answers)

    def test_failed_attempt_correction_and_verified_preview_reopen(self):
        code, output, errors, prompt = self.run_demo("y" * 6)
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(prompt.call_count, 6)  # plan, dispatch and write for both attempts
        self.assertIn('"verification": "failed"', output)
        self.assertIn("Verified proposal for human approval (not applied):", output)
        first, second = re.findall(r"[Pp]lan ID: ([a-f0-9-]+)", output)
        self.assertEqual((self.root / "project" / "message.txt").read_bytes(), b"original\n")
        code, reopened, errors, prompt = self.invoke(["inspect", str(self.root), second])
        self.assertEqual((code, errors, prompt.call_count), (0, "", 0))
        self.assertIn(f'"corrects": "{first}"', reopened)
        self.assertIn("+ready", reopened)
        _, old, _, _ = self.invoke(["inspect", str(self.root), first])
        self.assertIn(f'"correction_plan_id": "{second}"', old)
        self.assertNotIn("Verified proposal for human approval", old)

        # A changed artifact cannot use the stored passing review.
        patch_file = next((self.root / "agent-workspaces").glob(f"plan_{second}*/changes.patch"))
        patch_file.write_bytes(b"changed\n")
        _, stale, _, _ = self.invoke(["inspect", str(self.root), second])
        self.assertIn('"verification": "stale"', stale)
        self.assertNotIn("Verified proposal for human approval", stale)

    def test_history_after_restart_lists_only_plans_and_correction_links(self):
        code, output, errors, _ = self.run_demo("y" * 6)
        self.assertEqual((code, errors), (0, ""))
        initial, correction = re.findall(r"[Pp]lan ID: ([a-f0-9-]+)", output)

        def snapshot():
            return {path.relative_to(self.root): path.read_bytes()
                    for path in self.root.rglob("*") if path.is_file()}

        before = snapshot()
        with patch.object(cli, "_compose", side_effect=AssertionError("history dispatched")):
            code, history, errors, prompt = self.invoke(["history", str(self.root)])
        self.assertEqual((code, errors, prompt.call_count), (0, "", 0))
        by_id = {row["plan_id"]: row for row in json.loads(history)}
        self.assertEqual(set(by_id), {initial, correction})
        self.assertEqual(by_id[initial]["correction_plan_id"], correction)
        self.assertEqual(by_id[correction]["corrects"], initial)
        self.assertNotIn("ready_for_human_approval", history)
        self.assertEqual(snapshot(), before)

    def test_history_refuses_unknown_directory_without_creating_it(self):
        code, output, _, prompt = self.invoke(["history", str(self.root)])
        self.assertEqual((code, output, prompt.call_count), (2, "", 0))
        self.assertFalse(self.root.exists())

    def test_json_inspect_reports_exact_paired_readiness_not_process_success(self):
        code, output, _, _ = self.invoke(
            ["run", "Synchronize both files", "--fixture-profile", "paired", "--run-dir", str(self.root)],
            "y" * 7,
        )
        self.assertEqual(code, 0)
        initial, correction = re.findall(r"[Pp]lan ID: ([a-f0-9-]+)", output)
        for plan, ready in ((initial, False), (correction, True)):
            code, reopened, errors, prompt = self.invoke(["inspect", str(self.root), plan, "--json"])
            self.assertEqual((code, errors, prompt.call_count), (0, "", 0))
            self.assertIs(json.loads(reopened)["ready_for_human_approval"], ready)
        patch_file = next((self.root / "agent-workspaces").glob(f"plan_{correction}*/changes.patch"))
        patch_file.write_bytes(b"changed\n")
        code, reopened, _, _ = self.invoke(["inspect", str(self.root), correction, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(reopened)["verification"], "stale")
        self.assertFalse(json.loads(reopened)["ready_for_human_approval"])

    def test_declining_plan_never_creates_staging_workspace(self):
        code, message, errors, prompt = self.run_demo("n")
        self.assertEqual((code, errors, prompt.call_count), (1, "", 1))
        self.assertIn('"plan_state": "declined"', message)
        self.assertFalse((self.root / "agent-workspaces").exists())

    def test_staging_write_denial_does_not_trigger_correction(self):
        code, message, errors, prompt = self.run_demo("yyn")
        self.assertEqual((code, errors, prompt.call_count), (1, "", 3))
        self.assertIn('"ready_for_human_approval": false', message)
        self.assertNotIn("Correction plan ID", message)
        self.assertEqual((self.root / "project" / "message.txt").read_bytes(), b"original\n")

    def test_existing_project_is_not_used_as_run_dir(self):
        self.root.mkdir()
        sentinel = self.root / "keep.txt"
        sentinel.write_text("safe", encoding="utf-8")
        code, _, _, prompt = self.run_demo([])
        self.assertEqual((code, prompt.call_count), (2, 0))
        self.assertEqual(list(self.root.iterdir()), [sentinel])

    def test_explicit_recovery_only_pauses_saved_work(self):
        self.run_demo("n")
        workflow, orchestrator = cli._compose(self.root, cli._ScriptedProvider(), "fixture")
        self.addCleanup(orchestrator.close)
        record = orchestrator.create_task("synthetic interruption", "local")
        record.status = TaskStatus.RUNNING
        workflow.manager.save_managed_task(record)
        code, output, _, prompt = self.invoke(["recover", str(self.root)], "y")
        self.assertEqual((code, prompt.call_count), (0, 1))
        self.assertEqual(json.loads(output)[record.task_id], "paused")
        self.assertEqual(workflow.manager.load_managed_task(record.task_id).agent_runs, [])
        self.assertFalse((self.root / "agent-workspaces").exists())

    def test_ollama_transport_reuses_the_workflow_without_a_live_call(self):
        provider_fixture = cli._ScriptedProvider(cli._PAIRED)
        provider_fixture.attempt = 2  # We supply the plan directly; stage a passing candidate.
        transport = Mock()
        transport.list.return_value = {"models": [{"model": "fixture-tag"}]}

        first_bad = True
        first_tool = True

        def chat(**kwargs):
            nonlocal first_bad, first_tool
            messages = kwargs["messages"]
            system = messages[0].get("content", "")
            phase = ("agent_tool_use" if kwargs["tools"] else "review"
                     if "Review the supplied" in system else "planning")
            if phase == "planning" and first_bad:
                first_bad = False
                return {"message": {"content": json.dumps({"objective": "Update files", "tasks": [{
                    "task_id": "wrong", "description": "Develop and execute a script to replace staged with ready."
                }]}), "thinking": "private reasoning"}}
            if phase in ("planning", "review"):
                self.assertIsInstance(kwargs["format"], dict)
                self.assertIn("num_predict", kwargs["options"])
            else:
                self.assertEqual(kwargs["format"], "")
            self.assertNotIn("private reasoning", str(messages))
            self.assertNotIn('{status:', str(messages))
            if phase == "planning":
                self.assertNotIn("execute a script to replace", str(messages))
                edits = json.loads(messages[-1]["content"])["authorised_edits"]
                self.assertEqual(edits, [{"path": "message.txt", "before": "original\n", "after": "ready\n"},
                                         {"path": "status.txt", "before": "pending\n", "after": "checked\n"}])
                return {"message": {"content": json.dumps({"task_id": "guided_stage", "edits": edits})}}
            if phase == "agent_tool_use" and first_tool:
                first_tool = False
                self.assertEqual(json.loads(messages[1]["content"])["approved_write_content"],
                                 {"message.txt": "ready\n", "status.txt": "checked\n"})
                return {"message": {"content": "", "tool_calls": [{
                    "function": {"name": "write_file",
                                 "arguments": {"path": "message.txt", "content": "ready\\n"}},
                }]}}
            response = provider_fixture.generate(
                SimpleNamespace(provider_id="pilot", model_id="pilot"),
                SimpleNamespace(task_type=phase, messages=messages),
            )
            return {"message": {"content": response.text, "tool_calls": [
                {"function": {"name": item.name, "arguments": item.arguments}}
                for item in response.tool_calls
            ]}}

        transport.chat.side_effect = chat
        client = Mock(return_value=transport)
        with patch.dict(sys.modules, {"ollama": SimpleNamespace(Client=client)}), patch.dict(
            "os.environ", {"OLLAMA_API_KEY": ""}
        ), patch.object(cli, "_require_offline_server") as offline, patch.object(
            cli, "_ollama_metadata", return_value={"models": [{"model": "fixture-tag"}]}
        ):
            code, output, errors, _ = self.invoke(
                ["run", "Make the staged message ready", "--run-dir", str(self.root),
                 "--fixture-profile", "paired", "--guided-fixture-plan", "--ollama-model", "fixture-tag"], "yyyy",
            )
        self.assertEqual((code, errors), (0, ""))
        client.assert_called_once_with(
            host="http://127.0.0.1:11434", timeout=60.0, trust_env=False, follow_redirects=False,
        )
        self.assertEqual(offline.call_count, 7)
        self.assertEqual(transport.chat.call_count, 6)
        self.assertIn('"ready_for_human_approval": true', output)
        self.assertIn("+++ b/status.txt", output)
        self.assertEqual((self.root / "project" / "message.txt").read_bytes(), b"original\n")
        self.assertEqual((self.root / "project" / "status.txt").read_bytes(), b"pending\n")

    def test_incomplete_local_planning_response_never_dispatches(self):
        client = Mock()
        client.list.return_value = {"models": [{"model": "fixture:9b"}]}
        client.chat.return_value = {"message": {"content": '{"tasks": []}'}}
        with patch.dict(sys.modules, {"ollama": SimpleNamespace(Client=Mock(return_value=client))}), patch.dict(
            "os.environ", {"OLLAMA_API_KEY": ""}
        ), patch.object(cli, "_ollama_metadata", side_effect=[
            {"cloud": {"disabled": True}}, {"models": [{"model": "fixture:9b"}]},
            {"cloud": {"disabled": True}}, {"cloud": {"disabled": True}},
        ]):
            code, _, errors, prompt = self.invoke(
                ["run", "Update files", "--fixture-profile", "paired",
                 "--run-dir", str(self.root), "--ollama-model", "fixture:9b"]
            )
        self.assertEqual((code, prompt.call_count), (2, 0))
        self.assertIn("[planning: invalid_contract; responses=2]", errors)
        self.assertIn("No changes were applied", errors)
        self.assertEqual(client.chat.call_count, 2)
        self.assertEqual(json.loads(self.invoke(["history", str(self.root)])[1]), [])
        self.assertFalse((self.root / "agent-workspaces").exists())
        self.assertEqual((self.root / "project" / "status.txt").read_bytes(), b"pending\n")

    def test_guided_plan_rejects_incorrect_baseline_and_reports_safe_codes(self):
        client = Mock()
        client.list.return_value = {"models": [{"model": "fixture:9b"}]}
        first = {"task_id": "guided", "edits": [
            {"path": "message.txt", "before": "staged\n", "after": "ready\n"},
            {"path": "status.txt", "before": "pending\n", "after": "checked\n"},
        ]}
        client.chat.side_effect = [
            {"message": {"content": json.dumps(first)}},
            {"message": {"content": json.dumps({**first, "commands": ["do not repeat this"]})}},
        ]
        with patch.dict(sys.modules, {"ollama": SimpleNamespace(Client=Mock(return_value=client))}), patch.dict(
            "os.environ", {"OLLAMA_API_KEY": ""}
        ), patch.object(cli, "_require_offline_server"), patch.object(
            cli, "_ollama_metadata", return_value={"models": [{"model": "fixture:9b"}]}
        ):
            code, output, errors, prompt = self.invoke(
                ["run", "Update files", "--fixture-profile", "paired", "--guided-fixture-plan",
                 "--run-dir", str(self.root), "--ollama-model", "fixture:9b"]
            )
        self.assertEqual((code, prompt.call_count), (2, 0))
        self.assertNotIn("Plan ID:", output)
        self.assertIn("planning: invalid_contract; responses=2", errors)
        self.assertIn("staged_edits_do_not_match_fixture, staged_edit_plan_fields_invalid", errors)
        self.assertNotIn("do not repeat this", errors)
        self.assertEqual(json.loads(self.invoke(["history", str(self.root)])[1]), [])
        self.assertFalse((self.root / "agent-workspaces").exists())

    def test_reasoning_is_not_used_as_final_json(self):
        client = Mock()
        client.list.return_value = {"models": [{"model": "fixture:9b"}]}
        client.chat.return_value = {"message": {"content": "", "thinking": "private reasoning"}}
        with patch.dict(sys.modules, {"ollama": SimpleNamespace(Client=Mock(return_value=client))}), patch.dict(
            "os.environ", {"OLLAMA_API_KEY": ""}
        ), patch.object(cli, "_ollama_metadata", side_effect=[
            {"cloud": {"disabled": True}}, {"models": [{"model": "fixture:9b"}]},
            {"cloud": {"disabled": True}}, {"cloud": {"disabled": True}},
        ]):
            code, output, errors, prompt = self.invoke(
                ["run", "Update files", "--fixture-profile", "paired",
                 "--run-dir", str(self.root), "--ollama-model", "fixture:9b"]
            )
        self.assertEqual((code, prompt.call_count), (2, 0))
        self.assertNotIn("Plan ID", output)
        self.assertIn("[planning: missing_final_json; responses=2]", errors)
        self.assertNotIn("private reasoning", errors)
        self.assertEqual(client.chat.call_count, 2)

    def test_preflight_checks_loopback_metadata_only(self):
        offline, tags = Mock(), Mock()
        offline.json.return_value = {"cloud": {"disabled": True}}
        tags.json.return_value = {"models": [{"model": "fixture:9b"}]}
        with patch.dict("os.environ", {"OLLAMA_API_KEY": ""}), patch(
            "httpx.get", side_effect=[offline, tags]
        ) as get, patch.object(cli, "_ollama_provider", side_effect=AssertionError("inference client")):
            code, output, errors, prompt = self.invoke(["preflight", "--ollama-model", "fixture:9b"])
        self.assertEqual((code, errors, prompt.call_count), (0, "", 0))
        self.assertIn("No inference ran", output)
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         ["http://127.0.0.1:11434/api/status", "http://127.0.0.1:11434/api/tags"])
        self.assertTrue(all(call.kwargs == dict(timeout=3.0, trust_env=False, follow_redirects=False)
                            for call in get.call_args_list))
        self.assertFalse(self.root.exists())

    def test_live_failure_before_run_creation_never_falls_back_to_scripted_model(self):
        with patch.dict("os.environ", {"OLLAMA_API_KEY": ""}):
            for error, diagnostic in (
                (httpx.ConnectError("private detail"), "Could not connect"),
                (httpx.ReadTimeout("private detail"), "timed out"),
            ):
                with self.subTest(kind=type(error)), patch("httpx.get", side_effect=error):
                    code, output, errors, prompt = self.invoke(
                        ["run", "Update files", "--fixture-profile", "paired",
                         "--run-dir", str(self.root), "--ollama-model", "fixture:9b"]
                    )
                self.assertEqual((code, output, prompt.call_count), (2, "", 0))
                self.assertIn(diagnostic, errors)
                self.assertNotIn("private detail", errors)
                self.assertFalse(self.root.exists())

    def test_ollama_rejects_absent_exact_tag_without_fallback(self):
        with patch.dict("os.environ", {"OLLAMA_API_KEY": ""}), patch.object(
            cli, "_ollama_metadata",
            side_effect=[{"cloud": {"disabled": True}}, {"models": [{"model": "fixture:latest"}]}],
        ):
            code, output, errors, prompt = self.invoke(["preflight", "--ollama-model", "fixture:9b"])
        self.assertEqual((code, output, prompt.call_count), (2, "", 0))
        self.assertIn("not installed", errors)

    def test_ollama_cloud_setting_unknown_or_enabled_fails_closed(self):
        response = Mock()
        args = {"timeout": 3.0, "trust_env": False, "follow_redirects": False}
        with patch("httpx.get", return_value=response) as probe:
            for body in ({}, {"cloud": {"disabled": False}}, {"cloud": {"disabled": "true"}}):
                response.json.return_value = body
                with self.assertRaises(ValueError):
                    cli._require_offline_server()
            response.json.return_value = {"cloud": {"disabled": True}}
            cli._require_offline_server()
            probe.assert_called_with("http://127.0.0.1:11434/api/status", **args)

    def test_paired_profile_requires_complete_patch_and_reopens_same_profile(self):
        code, output, errors, prompt = self.invoke(
            ["run", "Synchronize both fixture files", "--fixture-profile", "paired",
             "--run-dir", str(self.root)], "y" * 7,
        )
        self.assertEqual((code, errors, prompt.call_count), (0, "", 7))
        self.assertIn('"verification": "failed"', output)
        first, correction = re.findall(r"[Pp]lan ID: ([a-f0-9-]+)", output)
        self.assertNotEqual(first, correction)
        _, reopened, _, _ = self.invoke(["inspect", str(self.root), correction])
        self.assertIn('"ready_for_human_approval": true', reopened)
        self.assertIn("+++ b/message.txt", reopened)
        self.assertIn("+++ b/status.txt", reopened)
        self.assertEqual((self.root / "project" / "message.txt").read_bytes(), b"original\n")
        self.assertEqual((self.root / "project" / "status.txt").read_bytes(), b"pending\n")

    def test_empty_completed_candidate_requires_a_fresh_approved_correction(self):
        generate = cli._ScriptedProvider.generate

        def complete_without_tools_first(provider, model, request):
            if request.task_type == "agent_tool_use" and provider.attempt == 1:
                return cli.ModelResponse(json.dumps({
                    "status": "completed",
                    "summary": "Claimed both edits without any tool calls.",
                }), model.provider_id, model.model_id)
            return generate(provider, model, request)

        with patch.object(cli._ScriptedProvider, "generate", complete_without_tools_first):
            code, output, errors, prompt = self.invoke(
                ["run", "Synchronize both fixture files", "--fixture-profile", "paired",
                 "--run-dir", str(self.root)], "y" * 6,
            )
        self.assertEqual((code, errors, prompt.call_count), (0, "", 6))
        initial, correction = re.findall(r"[Pp]lan ID: ([a-f0-9-]+)", output)
        self.assertIn('"verification": "failed"', output)
        self.assertIn('"ready_for_human_approval": true', output)
        first = json.loads(self.invoke(["inspect", str(self.root), initial, "--json"])[1])
        reopened = json.loads(self.invoke(["inspect", str(self.root), correction, "--json"])[1])
        self.assertFalse(first["ready_for_human_approval"])
        self.assertEqual(first["correction_plan_id"], correction)
        self.assertTrue(reopened["ready_for_human_approval"])
        self.assertEqual((self.root / "project" / "message.txt").read_bytes(), b"original\n")
        self.assertEqual((self.root / "project" / "status.txt").read_bytes(), b"pending\n")

    def test_paired_profile_denial_of_second_write_keeps_correction_unready(self):
        code, output, errors, prompt = self.invoke(
            ["run", "Synchronize both fixture files", "--fixture-profile", "paired",
             "--run-dir", str(self.root)], "yyyyyyn",
        )
        self.assertEqual((code, errors, prompt.call_count), (1, "", 7))
        self.assertNotIn("Verified proposal for human approval", output)
        self.assertEqual(output.count("Correction plan ID:"), 1)
        self.assertEqual((self.root / "project" / "status.txt").read_bytes(), b"pending\n")

"""Dry-run the actual Ollama Python SDK against an in-process fake server."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from ollama import Client

from aaran import development_cli as cli


class OllamaPilotWireTests(unittest.TestCase):
    def test_schema_repair_and_tools_on_real_client_wire(self):
        tag = "fixture:9b"
        reasoning = "private reasoning marker"
        plan = {
            "objective": "Synchronize both fixture texts",
            "tasks": [{
                "task_id": "paired", "description": "Make the approved paired updates",
                "required_agent_capabilities": ["coding"],
                "expected_deliverables": ["message.txt", "status.txt"],
                "completion_criteria": ["Both prescribed edits and final newlines"],
            }],
        }
        calls = [
            {"function": {"name": "write_file", "arguments": {"path": name, "content": after}}}
            for name, _, after in cli._PAIRED.changes
        ]
        replies = [
            {"content": '{status: "ready"}', "thinking": reasoning},
            {"content": json.dumps(plan), "thinking": reasoning},
            {"content": "", "thinking": reasoning, "tool_calls": calls},
            {"content": json.dumps({
                "status": "completed", "summary": "Staged both fixtures.",
                "needs_approval": [], "unsupported_operations": [],
            }), "thinking": reasoning},
            {"content": '{"overall_status":"complete","findings":["Verified by fixture check."]}'},
        ]
        sent = []

        def server(request):
            self.assertEqual(request.url.host, "127.0.0.1")
            self.assertEqual(request.url.port, 11434)
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"model": tag}]})
            self.assertEqual((request.method, request.url.path), ("POST", "/api/chat"))
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={
                "model": tag, "done": True, "message": {"role": "assistant", **replies[len(sent) - 1]},
            })

        metadata_calls = []

        def metadata(path):
            metadata_calls.append(path)
            if path == "/api/status":
                return {"cloud": {"disabled": True}}
            self.assertEqual(path, "/api/tags")
            return {"models": [{"model": tag}]}

        with TemporaryDirectory() as directory:
            root = Path(directory) / "pilot"
            output, errors = io.StringIO(), io.StringIO()
            with patch.dict("os.environ", {"OLLAMA_API_KEY": ""}), patch(
                "ollama.Client", side_effect=lambda **kwargs: Client(
                    **kwargs, transport=httpx.MockTransport(server),
                ),
            ), patch.object(cli, "_ollama_metadata", side_effect=metadata), patch(
                "builtins.input", side_effect="yyyy",
            ) as prompts, redirect_stdout(output), redirect_stderr(errors):
                result = cli.main([
                    "run", plan["objective"], "--fixture-profile", "paired",
                    "--ollama-model", tag, "--run-dir", str(root),
                ])
            self.assertEqual((result, errors.getvalue(), prompts.call_count), (0, "", 4))
            self.assertEqual((root / "project" / "message.txt").read_bytes(), b"original\n")
            self.assertEqual((root / "project" / "status.txt").read_bytes(), b"pending\n")
            rendered = output.getvalue()
            self.assertIn("+++ b/message.txt", rendered)
            self.assertIn("+++ b/status.txt", rendered)
            self.assertNotIn(reasoning, rendered)

        self.assertEqual(len(sent), 5)
        first, repaired, tool, final, review = sent
        self.assertEqual(first["format"]["properties"]["tasks"]["maxItems"], 1)
        self.assertEqual(first["format"], repaired["format"])
        self.assertIn("previous response was unusable", repaired["messages"][0]["content"])
        self.assertEqual(first["options"]["num_predict"], 4000)
        for body in (tool, final):
            self.assertEqual(body["format"], "json")
            self.assertTrue(body["tools"])
        self.assertTrue(any(row["role"] == "tool" for row in final["messages"]))
        self.assertEqual(review["format"]["required"], ["overall_status"])
        self.assertTrue(all(body.get("think") is False for body in sent))
        self.assertNotIn(reasoning, json.dumps(sent))
        self.assertTrue(all(
            "{status:" not in row.get("content", "")
            for body in sent for row in body["messages"]
        ))
        self.assertEqual(metadata_calls.count("/api/status"), 6)

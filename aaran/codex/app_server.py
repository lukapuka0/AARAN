"""Small JSON-RPC-over-stdio client for the experimental Codex App Server.

This module does not initiate sign-in. App Server initialization and inference
are distinct operations; callers must explicitly authorize the latter.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path


class CodexProtocolError(RuntimeError):
    """The App Server sent malformed or unsupported protocol data."""


class CodexServerError(RuntimeError):
    """An App Server JSON-RPC request failed."""


class AppServerClient:
    def __init__(self, executable=None, process_factory=subprocess.Popen,
                 request_timeout=20.0, event_handler=None, approval_handler=None,
                 codex_home=None):
        self.executable = executable if executable is not None else shutil.which("codex")
        self.process_factory = process_factory
        self.request_timeout = request_timeout
        self.event_handler = event_handler
        self.approval_handler = approval_handler
        self.process = None
        self._reader = None
        self._stderr_reader = None
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending = {}
        self._events = queue.Queue()
        self._request_id = 0
        self._closed = False
        self.server_info = None
        self.codex_home = Path(codex_home).expanduser() if codex_home is not None else None
        # Kept as a compatibility alias for integrations that inspected this field.
        self.isolated_home = str(self.codex_home) if self.codex_home is not None else None
        self.authentication_required = threading.Event()

    @staticmethod
    def _safe_environment(codex_home):
        """Pass only OS/runtime variables; never inherit API or sign-in tokens."""
        allowed = (
            "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP",
            "LOCALAPPDATA", "APPDATA", "USERPROFILE", "PROGRAMDATA",
        )
        environment = {key: os.environ[key] for key in allowed if key in os.environ}
        environment["CODEX_HOME"] = str(codex_home)
        return environment

    def start(self):
        if self.process is not None:
            return self.server_info
        if not self.executable:
            raise FileNotFoundError("Codex CLI was not found on PATH.")
        if self.codex_home is None:
            local_app_data = os.environ.get("LOCALAPPDATA")
            if not local_app_data:
                raise RuntimeError("LOCALAPPDATA is unavailable; refusing to use a temporary Codex home.")
            self.codex_home = Path(local_app_data) / "AARAN" / "CodexHome"
        self.codex_home = self.codex_home.resolve()
        self.isolated_home = str(self.codex_home)
        self.codex_home.mkdir(parents=True, exist_ok=True)
        try:
            self.process = self.process_factory(
                [
                    self.executable,
                    "-c", 'windows.sandbox="elevated"',
                    "-c", "features.prefer_mxc=false",
                    "app-server", "--listen", "stdio://",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=self._safe_environment(self.codex_home),
                cwd=str(self.codex_home),
            )
        except Exception:
            raise
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_reader.start()
        try:
            result = self.request("initialize", {
                "clientInfo": {
                    "name": "aaran",
                    "title": "AARAN",
                    "version": "0.1.0",
                },
                "capabilities": {
                    "experimentalApi": True,
                    "requiredHumanApproval": True,
                    "explicitGatewayOauth": True,
                },
            })
            if not isinstance(result, dict):
                raise CodexProtocolError("App Server initialize returned no result object.")
            if self.authentication_required.is_set():
                raise PermissionError("Codex requested authentication; AARAN stopped the connection.")
            self.server_info = result.get("serverInfo", {})
            self.notify("initialized", {})
            return self.server_info
        except Exception:
            self.close()
            raise

    def _send(self, payload):
        if self.process is None or self.process.poll() is not None:
            raise CodexProtocolError("Codex App Server is not running.")
        line = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        with self._write_lock:
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()

    def notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method, params=None, timeout=None):
        with self._pending_lock:
            self._request_id += 1
            request_id = self._request_id
            waiter = queue.Queue(maxsize=1)
            self._pending[request_id] = waiter
        try:
            self._send({
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or {},
            })
            try:
                message = waiter.get(timeout=self.request_timeout if timeout is None else timeout)
            except queue.Empty as error:
                raise TimeoutError(f"Codex App Server timed out during {method}.") from error
            if "error" in message:
                error = message["error"]
                raise CodexServerError(
                    f"Codex App Server {method} failed ({error.get('code', 'unknown')})."
                )
            if "result" not in message:
                raise CodexProtocolError(f"Codex App Server returned no result for {method}.")
            return message["result"]
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)

    def _read_stdout(self):
        try:
            for line in self.process.stdout:
                try:
                    message = json.loads(line)
                except (json.JSONDecodeError, TypeError):
                    self._events.put({"method": "aaran/protocolError"})
                    continue
                if not isinstance(message, dict):
                    continue
                if "id" in message and ("result" in message or "error" in message):
                    with self._pending_lock:
                        waiter = self._pending.get(message["id"])
                    if waiter is not None:
                        waiter.put(message)
                    continue
                if "id" in message and "method" in message:
                    self._handle_server_request(message)
                    continue
                observer = getattr(self.approval_handler, "observe", None)
                if observer:
                    try:
                        observer(message)
                    except Exception:
                        pass
                self._events.put(message)
                if self.event_handler:
                    try:
                        self.event_handler(message)
                    except Exception:
                        # UI/event consumers must not stop protocol processing.
                        pass
        finally:
            self._events.put({"method": "aaran/serverExited"})

    def _handle_server_request(self, message):
        method = message.get("method", "")
        if method.startswith("account/") or "auth" in method.lower():
            self.authentication_required.set()
            # Authentication RPCs are never answered or forwarded by this client.
            return
        try:
            if not method.endswith("/requestApproval") or not self.approval_handler:
                raise PermissionError("No AARAN approval handler is configured.")
            decision = self.approval_handler(method, message.get("params") or {})
            self._send({"jsonrpc": "2.0", "id": message["id"], "result": decision})
        except Exception:
            # Fail closed without forwarding exception text or data to Codex.
            fallback = (
                {"permissions": {}, "scope": "turn"}
                if method == "item/permissions/requestApproval"
                else {"decision": "decline"}
            )
            self._send({"jsonrpc": "2.0", "id": message["id"], "result": fallback})

    def start_thread(self, cwd, sandbox="read-only", approval_policy="on-request",
                     forbidden_workspace=None):
        if sandbox != "read-only":
            raise CodexProtocolError("AARAN Codex tasks require read-only mode; file changes need individual approval.")
        workspace = Path(cwd).resolve()
        if forbidden_workspace is not None:
            live_root = Path(forbidden_workspace).resolve()
            if (
                workspace == live_root
                or workspace.is_relative_to(live_root)
                or live_root.is_relative_to(workspace)
            ):
                raise CodexProtocolError("Codex task workspace must be separate from the live project.")
        if self.codex_home is not None:
            home = self.codex_home.resolve()
            if home == workspace or home.is_relative_to(workspace) or workspace.is_relative_to(home):
                raise CodexProtocolError("Codex home and task workspace must be separate directories.")
        result = self.request("thread/start", {
            "cwd": str(cwd),
            "ephemeral": True,
            "approvalPolicy": approval_policy,
            "approvalsReviewer": "user",
            "sandbox": sandbox,
        })
        thread = result.get("thread", {}) if isinstance(result, dict) else {}
        if not thread.get("id"):
            raise CodexProtocolError("Codex App Server thread/start returned no thread id.")
        effective_policy = result.get("sandbox")
        effective_approval = result.get("approvalPolicy")
        try:
            effective_cwd = Path(result["cwd"]).resolve()
            expected_cwd = Path(cwd).resolve()
        except (KeyError, OSError, TypeError, ValueError):
            raise CodexProtocolError("Codex App Server did not confirm the requested working directory.")
        if effective_cwd != expected_cwd:
            raise CodexProtocolError("Codex App Server selected a different working directory.")
        if (
            effective_approval != approval_policy
            or result.get("approvalsReviewer") != "user"
            or not isinstance(effective_policy, dict)
        ):
            raise CodexProtocolError(
                "Codex App Server did not confirm the requested sandbox and approval policy."
            )
        if effective_policy.get("type") != "readOnly" or effective_policy.get("networkAccess") is not False:
            raise CodexProtocolError("Codex App Server did not confirm read-only, network-disabled sandboxing.")
        return thread["id"]

    def start_turn(self, thread_id, prompt):
        result = self.request("turn/start", {
            "threadId": thread_id,
            "input": [{"type": "text", "text": prompt}],
            "approvalPolicy": "on-request",
            "approvalsReviewer": "user",
        })
        turn = result.get("turn", {}) if isinstance(result, dict) else {}
        if not turn.get("id"):
            raise CodexProtocolError("Codex App Server turn/start returned no turn id.")
        return turn["id"]

    def wait_for_turn(self, thread_id, turn_id, on_event=None, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        streamed_text = []
        while True:
            remaining = None if deadline is None else max(0, deadline - time.monotonic())
            if remaining == 0:
                raise TimeoutError("Timed out waiting for the Codex turn to finish.")
            try:
                event = self._events.get(timeout=remaining)
            except queue.Empty as error:
                raise TimeoutError("Timed out waiting for the Codex turn to finish.") from error
            method = event.get("method", "")
            params = event.get("params", {})
            if method == "item/agentMessage/delta":
                delta = params.get("delta")
                if isinstance(delta, str):
                    streamed_text.append(delta)
            if on_event:
                on_event(event)
            if method == "aaran/serverExited":
                raise CodexProtocolError("Codex App Server exited during the task.")
            if method in {"turn/completed", "turn/failed", "turn/interrupted"}:
                turn = params.get("turn", {})
                event_thread = params.get("threadId") or turn.get("threadId")
                event_turn = turn.get("id") or params.get("turnId")
                if event_thread not in (None, thread_id) or event_turn not in (None, turn_id):
                    continue
                status = turn.get("status", method.rsplit("/", 1)[-1])
                if status not in {"completed", "interrupted"}:
                    raise CodexServerError(f"Codex turn ended with status {status}.")
                return {"status": status, "event": event, "text": "".join(streamed_text)}

    def interrupt(self, thread_id, turn_id):
        return self.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})

    def close(self, timeout=3.0):
        if self._closed:
            return
        self._closed = True
        process = self.process
        if process is None:
            return
        if process.poll() is None:
            try:
                process.stdin.close()
            except (OSError, AttributeError):
                pass
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=timeout)

    def _drain_stderr(self):
        # Drain to avoid blocking the child; never persist potentially sensitive logs.
        try:
            for _line in self.process.stderr:
                pass
        except (OSError, AttributeError):
            pass

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from deva_cli.core.agent import run_turn
from deva_cli.interfaces.cli import main
from deva_cli.infrastructure.models.provider import Provider
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.capabilities.tools import Tools


ROOT = Path(__file__).resolve().parents[3]
TEMP = ROOT / "out" / "agent-tmp" / "python-cli"


def call(name, arguments, ident="call_1"):
    return {"id": ident, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments)}}


class CliTests(unittest.TestCase):
    def setUp(self):
        TEMP.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=TEMP)
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.tools = Tools(self.workspace, lambda *_: True)

    def test_files_and_unique_edit(self):
        self.tools.execute("write_file", json.dumps({"path": "a.txt", "content": "one two"}))
        self.assertEqual(self.tools.execute("read_file", '{"path":"a.txt"}'), "one two")
        self.tools.execute("edit_file", json.dumps({"path": "a.txt", "old_text": "two", "new_text": "three"}))
        self.assertEqual((self.workspace / "a.txt").read_text(), "one three")
        self.assertIn("exactly once", self.tools.execute("edit_file", '{"path":"a.txt","old_text":"missing","new_text":"x"}'))
        self.assertIn("a.txt", self.tools.execute("list_dir", '{"path":"."}'))

    def test_invalid_arguments_and_path_escape(self):
        for value in ("[]", "null", "{}", "bad", '{"path": 1}'):
            self.assertTrue(self.tools.execute("read_file", value).startswith("Tool error:"))
        self.assertIn("outside workspace", self.tools.execute("read_file", '{"path":"../secret"}'))
        (self.workspace / "link").symlink_to(TEMP, target_is_directory=True)
        self.assertIn("outside workspace", self.tools.execute("write_file", '{"path":"link/escaped","content":"x"}'))

    def test_denied_write_and_command(self):
        tools = Tools(self.workspace, lambda *_: False)
        self.assertIn("Denied", tools.execute("write_file", '{"path":"denied","content":"x"}'))
        self.assertIn("Denied", tools.execute("run_command", '{"command":"echo no"}'))
        self.assertFalse((self.workspace / "denied").exists())

    def test_command_and_timeout(self):
        self.assertIn("hello", self.tools.command("echo hello"))
        self.tools.command_timeout = 0.05
        with self.assertRaises(subprocess.TimeoutExpired):
            self.tools.command(f'"{sys.executable}" -c "import time; time.sleep(5)"')

    def test_session_repair_and_validation(self):
        session = Session(self.workspace)
        session.messages = [{"role": "assistant", "tool_calls": [call("run_command", {"command": "echo hi"})]}]
        session.save()
        restored = Session(self.workspace, session.id)
        self.assertEqual(restored.messages[-1]["tool_call_id"], "call_1")
        self.assertIn("unknown", restored.messages[-1]["content"])
        with self.assertRaises(ValueError):
            Session(self.workspace, "../outside")

    def test_step_limit_preserves_results(self):
        class Repeating:
            def complete(self, *_):
                return {"role": "assistant", "tool_calls": [call("list_dir", {"path": "."})]}
        session = Session(self.workspace)
        with self.assertRaisesRegex(RuntimeError, "stopped after"):
            run_turn(session, Repeating(), self.tools, "inspect", lambda _: None, 1)
        self.assertEqual(Session(self.workspace, session.id).messages[-1]["role"], "tool")

    def test_interrupt_closes_pending_tool_results(self):
        class Model:
            def complete(self, *_):
                return {"role": "assistant", "tool_calls": [call("run_command", {"command": "echo hi"})]}
        session = Session(self.workspace)
        with patch.object(self.tools, "execute", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run_turn(session, Model(), self.tools, "run", lambda _: None)
        restored = Session(self.workspace, session.id)
        self.assertEqual(restored.messages[-1]["role"], "tool")
        self.assertIn("unknown", restored.messages[-1]["content"])

    def test_interactive_chat_and_exit(self):
        with patch("sys.stdin.isatty", return_value=True), \
                patch("builtins.input", side_effect=["hello", "/exit"]), \
                patch.object(Provider, "complete", return_value={"role": "assistant", "content": "Hi"}):
            self.assertEqual(main(["--workspace", str(self.workspace), "--model", "test"]), 0)
        saved = next((self.workspace / ".deva/cli/sessions").glob("*.json"))
        self.assertEqual(json.loads(saved.read_text())["messages"][-1]["content"], "Hi")

    def test_context_commands_execute_without_sending_commands_to_model(self):
        from io import StringIO
        output = StringIO()
        with patch("sys.stdin.isatty", return_value=True), \
                patch("sys.stdout", output), \
                patch("builtins.input", side_effect=["hello", "/context 128000", "/compact", "/exit"]), \
                patch.object(Provider, "complete", return_value={"role": "assistant", "content": "Summary"}) as model:
            self.assertEqual(main(["--workspace", str(self.workspace), "--model", "test"]), 0)
        self.assertEqual(model.call_count, 2)
        self.assertIn('"budget": 128000', output.getvalue())
        saved = next((self.workspace / ".deva/cli/sessions").glob("*.json"))
        self.assertTrue(json.loads(saved.read_text())["context"])

    def server(self, replies):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                status, payload = replies.pop(0)
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def stop():
            server.shutdown()
            server.server_close()
            thread.join()
        self.addCleanup(stop)
        return f"http://127.0.0.1:{server.server_port}/v1", requests

    def run_cli(self, url, *args):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", OPENAI_API_KEY="")
        return subprocess.run([sys.executable, "-m", "deva_cli", "--workspace", str(self.workspace),
                               "--model", "test-model", "--base-url", url, *args],
                              cwd=ROOT / "apps" / "cli", env=env, capture_output=True, text=True, timeout=10)

    def test_cli_http_tool_roundtrip_and_resume(self):
        def reply(message):
            return (200, {"choices": [{"message": message, "finish_reason": "stop"}]})
        url, requests = self.server([
            reply({"role": "assistant", "content": None, "tool_calls": [
                call("write_file", {"path": "result.txt", "content": "done"}),
                call("read_file", {"path": "result.txt"}, "call_2")]}),
            reply({"role": "assistant", "content": "Completed."}),
            reply({"role": "assistant", "content": "Remembered."}),
        ])
        result = self.run_cli(url, "--yes", "write and read")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Completed.", result.stdout)
        self.assertEqual((self.workspace / "result.txt").read_text(), "done")
        self.assertEqual(requests[1]["messages"][-1]["tool_call_id"], "call_2")
        self.assertEqual(requests[1]["messages"][-1]["content"], "done")
        session_id = next((self.workspace / ".deva/cli/sessions").glob("*.json")).stem
        resumed = self.run_cli(url, "--resume", session_id, "remember")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertIn("Completed.", str(requests[2]["messages"]))
        self.assertIn(session_id, self.run_cli(url, "--list-sessions").stdout)

    def test_http_error_is_nonzero_and_session_saved(self):
        url, _ = self.server([(401, {"error": "secret-value"})])
        result = self.run_cli(url, "hello")
        self.assertEqual(result.returncode, 1)
        self.assertIn("HTTP 401", result.stderr)
        self.assertNotIn("secret-value", result.stderr)
        saved = next((self.workspace / ".deva/cli/sessions").glob("*.json"))
        self.assertEqual(json.loads(saved.read_text())["messages"][-1]["content"], "hello")

    def test_invalid_response_and_truncated_tools(self):
        url, _ = self.server([(200, {}), (200, {"choices": [{"finish_reason": "length", "message": {}}]})])
        provider = Provider(url, "test")
        with self.assertRaisesRegex(RuntimeError, "invalid"):
            provider.complete([], [])
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            provider.complete([], [])


if __name__ == "__main__":
    unittest.main()

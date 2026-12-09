import json
import unittest
from unittest.mock import patch

import test_cli
from deva_cli.core.agent import run_turn
from deva_cli.infrastructure.models.provider import Provider
from deva_cli.infrastructure.models.protocols import request_body
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.capabilities.tools import SPECS


class ProtocolTests(unittest.TestCase):
    setUp = test_cli.CliTests.setUp
    server = test_cli.CliTests.server
    run_cli = test_cli.CliTests.run_cli

    def test_anthropic_multi_tool_and_resume_with_signature(self):
        blocks = [{"type": "thinking", "thinking": "inspect", "signature": "signed"},
                  {"type": "tool_use", "id": "a", "name": "write_file",
                   "input": {"path": "a.txt", "content": "hello"}},
                  {"type": "tool_use", "id": "b", "name": "read_file", "input": {"path": "a.txt"}}]
        def reply(content, reason="end_turn"):
            return 200, {"type": "message", "role": "assistant", "content": content, "stop_reason": reason}
        url, requests = self.server([
            reply(blocks, "tool_use"), reply([{"type": "text", "text": "done"}]),
            reply([{"type": "text", "text": "remembered"}])])
        result = self.run_cli(url.removesuffix("/v1"), "--adapter", "anthropic", "--max-output", "1024", "--yes", "write and read")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(requests[0]["max_tokens"], 1024)
        self.assertEqual(requests[0]["tools"][0]["input_schema"], SPECS[0]["function"]["parameters"])
        self.assertEqual(requests[1]["messages"][-2]["content"], blocks)
        outputs = requests[1]["messages"][-1]["content"]
        self.assertEqual([b["tool_use_id"] for b in outputs], ["a", "b"])
        self.assertEqual(outputs[-1]["content"], "hello")
        ident = next((self.workspace / ".deva/cli/sessions").glob("*.json")).stem
        resumed = self.run_cli(url.removesuffix("/v1"), "--adapter", "anthropic", "--resume", ident, "remember")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(requests[2]["messages"][1]["content"], blocks)

    def test_responses_roundtrip_preserves_reasoning_and_call_id(self):
        native = [{"type": "reasoning", "id": "r1", "summary": [], "encrypted_content": "opaque"},
                  {"type": "function_call", "id": "fc1", "call_id": "call1", "status": "completed",
                   "name": "list_dir", "arguments": '{"path":"."}'}]
        final = [{"type": "message", "id": "m1", "role": "assistant", "status": "completed",
                  "content": [{"type": "output_text", "text": "done", "annotations": []}]}]
        url, requests = self.server([(200, {"status": "completed", "output": native}),
                                     (200, {"status": "completed", "output": final}),
                                     (200, {"status": "completed", "output": final})])
        session = Session(self.workspace)
        run_turn(session, Provider(url, "test", adapter="responses"), self.tools, "inspect", lambda _: None)
        self.assertFalse(requests[0]["store"])
        self.assertEqual(requests[1]["input"][1:3], native)
        self.assertEqual(requests[1]["input"][-1]["call_id"], "call1")
        restored = Session(self.workspace, session.id)
        run_turn(restored, Provider(url, "test", adapter="responses"), self.tools, "continue", lambda _: None)
        self.assertIn(final[0], requests[2]["input"])
        self.assertEqual(restored.messages[-1]["content"], "done")

    def test_incomplete_output_never_executes_tools(self):
        for adapter, payload in [
            ("anthropic", {"type": "message", "role": "assistant", "stop_reason": "max_tokens", "content": []}),
            ("responses", {"status": "incomplete", "output": []})]:
            with self.subTest(adapter=adapter):
                url, _ = self.server([(200, payload)])
                with patch.object(self.tools, "execute") as execute:
                    with self.assertRaisesRegex(RuntimeError, "incomplete"):
                        run_turn(Session(self.workspace), Provider(url, "test", adapter=adapter),
                                 self.tools, "hello", lambda _: None)
                    execute.assert_not_called()

    def test_duplicate_call_ids_are_rejected(self):
        call = {"type": "function_call", "call_id": "same", "name": "list_dir", "arguments": '{}'}
        url, _ = self.server([(200, {"status": "completed", "output": [call, call]})])
        with self.assertRaisesRegex(RuntimeError, "invalid"):
            Provider(url, "test", adapter="responses").complete([], SPECS)

    def test_native_metadata_is_not_sent_to_chat_completions(self):
        message = {"role": "assistant", "content": "hello", "_native": {"adapter": "responses", "output": []}}
        body = request_body("openai", "test", [message], SPECS, 1000)
        self.assertNotIn("_native", body["messages"][0])
        self.assertEqual(body["max_completion_tokens"], 1000)

    def test_protocol_endpoint_and_auth_headers(self):
        for adapter, suffix, auth in [("openai", "/chat/completions", "Authorization"),
                                      ("anthropic", "/v1/messages", "X-api-key"),
                                      ("responses", "/responses", "Authorization")]:
            with self.subTest(adapter=adapter), patch("deva_cli.infrastructure.models.provider.urlopen") as opening:
                opening.return_value.__enter__.return_value.read.return_value = b'{}'
                with self.assertRaises(RuntimeError):
                    Provider("http://localhost/root", "test", "test-key", adapter=adapter).complete([], SPECS)
                request = opening.call_args.args[0]
                self.assertEqual(request.full_url, "http://localhost/root" + suffix)
                self.assertIn(auth, request.headers)
                if adapter == "anthropic":
                    self.assertNotIn("Authorization", request.headers)
                    self.assertEqual(request.headers["Anthropic-version"], "2023-06-01")


if __name__ == "__main__":
    unittest.main()

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import threading
import unittest

import test_cli
from deva_cli.core.agent import run_turn
from deva_cli.infrastructure.models.provider import Provider
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.infrastructure.models.streaming import events, receive_stream


def wire(*items):
    return io.BytesIO("".join("data: " + (i if isinstance(i, str) else json.dumps(i, ensure_ascii=False))
                             + "\r\n\r\n" for i in items).encode())


def chunk(delta, reason=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}


class StreamingTests(unittest.TestCase):
    setUp = test_cli.CliTests.setUp
    run_cli = test_cli.CliTests.run_cli

    def server(self, replies, gate=None):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = replies.pop(0)
                for i, value in enumerate(chunks):
                    self.wfile.write(wire(value).read())
                    self.wfile.flush()
                    if gate and i == 0:
                        gate.wait(timeout=3)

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

    def test_delta_arrives_before_response_completion(self):
        gate = threading.Event()
        url, requests = self.server([[chunk({"content": "先"}), chunk({"content": "后"}, "stop"), "[DONE]"]], gate)
        deltas = []
        def emit(text):
            deltas.append(text)
            gate.set()
        response = Provider(url, "model").complete([], [], emit)
        self.assertTrue(requests[0]["stream"])
        self.assertEqual(deltas, ["先", "后"])
        self.assertEqual(response["content"], "先后")

    def test_openai_cli_fragmented_tools_and_no_duplicate_output(self):
        url, requests = self.server([
            [chunk({"tool_calls": [{"index": 0, "id": "c", "type": "function",
                "function": {"name": "write_file", "arguments": '{"path":"stream.txt",'}}]}),
             chunk({"tool_calls": [{"index": 0, "function": {"arguments": '"content":"ok"}'}}]}, "tool_calls"), "[DONE]"],
            [chunk({"content": "Finished"}), chunk({"content": "."}, "stop"), "[DONE]"]])
        result = self.run_cli(url, "--stream", "--yes", "write")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Finished.\n")
        self.assertEqual((self.workspace / "stream.txt").read_text(), "ok")
        self.assertEqual(requests[1]["messages"][-1]["tool_call_id"], "c")

    def test_anthropic_signature_and_json_deltas(self):
        items = [
            {"type": "message_start", "message": {"type": "message", "role": "assistant", "content": []}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "private"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "signed"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "t", "name": "list_dir", "input": {}}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"path":'}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '"."}'}},
            {"type": "content_block_stop", "index": 1},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}, {"type": "message_stop"}]
        url, _ = self.server([items])
        deltas = []
        result = Provider(url, "model", adapter="anthropic").complete([], [], deltas.append)
        self.assertEqual(deltas, [])
        self.assertEqual(result["_native"]["content"][0]["signature"], "signed")
        self.assertEqual(json.loads(result["tool_calls"][0]["function"]["arguments"]), {"path": "."})

    def test_responses_completed_native_output(self):
        final = {"status": "completed", "output": [
            {"type": "reasoning", "id": "r", "summary": [], "encrypted_content": "opaque"},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}]}
        url, _ = self.server([[{"type": "response.output_text.delta", "delta": "ok"},
                               {"type": "response.completed", "response": final}]])
        deltas = []
        result = Provider(url, "model", adapter="responses").complete([], [], deltas.append)
        self.assertEqual(deltas, ["ok"])
        self.assertEqual(result["_native"]["output"], final["output"])

    def test_incomplete_stream_and_invalid_arguments_never_execute(self):
        for ending, arguments in ((None, '{}'), ("tool_calls", '{"broken":')):
            url, _ = self.server([[chunk({"tool_calls": [{"index": 0, "id": "c",
                "function": {"name": "run_command", "arguments": arguments}}]}, ending)]])
            result = self.run_cli(url, "--stream", "--yes", "run")
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("[tool]", result.stderr)
            data = json.loads(next((self.workspace / ".deva/cli/sessions").glob("*.json")).read_text())
            self.assertEqual([m["role"] for m in data["messages"]], ["user"])
        for adapter in ("anthropic", "responses"):
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                receive_stream(adapter, io.BytesIO(b""), lambda _: None)

    def test_sse_multiline_comments_and_limits(self):
        self.assertEqual(list(events(io.BytesIO(b': heartbeat\nevent: sample\ndata: {\ndata: "a":1}\n\n'))), ['{\n"a":1}'])
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            list(events(io.BytesIO(b'data: {}')))
        with self.assertRaisesRegex(RuntimeError, "size limit"):
            list(events(io.BytesIO(b'data: ' + b'x' * 1_048_577)))

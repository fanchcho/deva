from importlib.metadata import version, PackageNotFoundError
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import test_desktop
from deva_cli.infrastructure.mcp_client import McpClient, configured_servers, qualified_name
from deva_cli.capabilities.tools import Tools


class ConfigTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def test_desktop_enable_role_and_secrets(self):
        configs = {"public": {"transport": "stdio", "command": "python"},
                   "private": {"transport": "http", "url": "http://localhost/mcp"},
                   "off": {"transport": "invalid"}}
        (self.home / "mcp.json").write_text(json.dumps({"mcpServers": configs}))
        self.config["mcp"] = {"enabled": {"public": True, "private": True},
                              "roles": {"private": ["engineer"]}}
        (self.home / "config.json").write_text(json.dumps(self.config))
        self.assertEqual([c["id"] for c in configured_servers(self.desktop, None)], ["public"])
        self.assertEqual(len(configured_servers(self.desktop, {"id": "engineer"})), 2)
        configs["public"]["env"] = {"TOKEN": {"secretRef": "key"}}
        (self.home / "mcp.json").write_text(json.dumps({"mcpServers": configs}))
        with self.assertRaisesRegex(ValueError, "credential unavailable"):
            configured_servers(self.desktop, None)

    def test_names_are_stable_collision_safe_and_bounded(self):
        used = {"srv__echo"}
        self.assertEqual(qualified_name("srv", "echo", used), "srv__echo_2")
        self.assertEqual(qualified_name("a.b", "read/file", used), "a_b__read_file")
        self.assertEqual(qualified_name("a", "read😀", used), "a__read__")
        a = qualified_name("long", "x" * 100, used)
        b = qualified_name("long", "x" * 99 + "y", used)
        self.assertEqual(len(a), 64)
        self.assertNotEqual(a, b)

    def test_incompatible_sdk_has_actionable_error(self):
        with patch("deva_cli.infrastructure.mcp_client.version", return_value="2.0.0"):
            with self.assertRaisesRegex(RuntimeError, "isolated environment"):
                McpClient([{"id": "demo"}], self.root, lambda *_: True).start()


try:
    HAS_MCP = version("mcp") == "1.26.0"
except PackageNotFoundError:
    HAS_MCP = False


@unittest.skipUnless(HAS_MCP, "install CLI [mcp] extra for integration tests")
class TransportTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp
    fixture = Path(__file__).with_name("mcp_fixture.py").resolve()

    def client(self, config, approve=lambda *_: True, timeout=10):
        client = McpClient([{**config, "id": "fixture"}], self.root, approve, timeout=timeout)
        self.addCleanup(client.close)
        return client.start()

    def stdio(self):
        return {"transport": "stdio", "command": sys.executable,
                "args": [str(self.fixture), "stdio"], "env": {"DEVA_TEST_MCP": "inherited"}}

    def test_stdio_discovery_call_denial_schema_and_cleanup(self):
        client = self.client(self.stdio())
        result = json.loads(client.call("fixture__echo", '{"text":"hello"}'))
        self.assertEqual(result["structuredContent"],
                         {"text": "hello", "cwd": str(self.root), "env": "inherited"})
        with self.assertRaisesRegex(ValueError, "schema"):
            client.call("fixture__echo", '{"text":123}')
        client.approve = lambda *_: False
        self.assertIn("Denied", client.call("fixture__echo", '{"text":"no"}'))
        client.approve = lambda *_: True
        self.assertTrue(json.loads(client.call("fixture__fail", '{}'))["isError"])
        tools = Tools(self.root, lambda *_: True)
        tools.mcp = client
        self.assertIn("fixture__echo", [s["function"]["name"] for s in tools.specs()])
        self.assertIn("hello", tools.execute("fixture__echo", '{"text":"hello"}'))
        client.close()
        self.assertFalse(client.thread.is_alive())

    def test_timeout_and_failed_connection(self):
        client = self.client(self.stdio())
        client.timeout = .1
        with self.assertRaisesRegex(RuntimeError, "outcome may be unknown"):
            client.call("fixture__slow", '{}')
        client.timeout = 10
        client.close()
        self.assertFalse(client.thread.is_alive())
        broken = McpClient([{**self.stdio(), "id": "bad", "args": ["-c", "raise SystemExit(1)"]}],
                           self.root, lambda *_: True, timeout=1)
        with self.assertRaises(RuntimeError):
            broken.start()
        self.assertFalse(broken.thread.is_alive())

    def test_sse_and_streamable_http(self):
        for transport, route in (("sse", "/sse"), ("http", "/mcp")):
            with self.subTest(transport=transport):
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                server = subprocess.Popen([sys.executable, str(self.fixture),
                    "sse" if transport == "sse" else "streamable-http", str(port)],
                    cwd=self.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=.1):
                                break
                        except OSError:
                            if server.poll() is not None:
                                self.fail("MCP fixture exited early")
                            time.sleep(.05)
                    client = self.client({"transport": transport, "url": f"http://127.0.0.1:{port}{route}"})
                    result = json.loads(client.call("fixture__echo", '{"text":"network"}'))
                    self.assertEqual(result["structuredContent"]["text"], "network")
                    client.close()
                    self.assertFalse(client.thread.is_alive())
                finally:
                    server.terminate()
                    server.wait(timeout=10)

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deva_cli.interfaces.cli import main
from deva_cli.infrastructure.desktop.desktop import Desktop, active_messages, convert_messages, headers, import_chat
from deva_cli.infrastructure.models.provider import Provider
from deva_cli.infrastructure.persistence.session import Session

TEMP = Path(__file__).resolve().parents[3] / "out/agent-tmp/python-cli"


class DesktopTests(unittest.TestCase):
    def setUp(self):
        TEMP.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=TEMP)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "desktop"
        (self.home / "data/chats").mkdir(parents=True)
        self.config = {"models": {"activeModelId": "p:model:variant", "providers": [
            {"id": "p", "adapter": "openai", "apiHost": "http://localhost/v1", "models": [
                {"id": "model:variant"}], "headers": {"X-Tenant": "test", "Authorization": "ignored"}}]}}
        (self.home / "config.json").write_text(json.dumps(self.config))
        self.desktop = Desktop(self.home)

    def test_context_window_is_read_and_validated(self):
        for value, expected in [(128000, 128000), (True, None), (999, None), (20000001, None)]:
            self.config["models"]["providers"][0]["models"][0]["contextWindow"] = value
            (self.home / "config.json").write_text(json.dumps(self.config))
            self.assertEqual(self.desktop.model()["context_window"], expected)

    def test_desktop_model_reference_and_headers(self):
        selected = self.desktop.model()
        self.assertEqual(selected["model"], "model:variant")
        self.assertEqual(selected["headers"], {"x-tenant": "test"})
        with self.assertRaises(ValueError):
            self.desktop.model("missing:model")
        self.config["models"]["providers"][0]["adapter"] = "unknown"
        (self.home / "config.json").write_text(json.dumps(self.config))
        with self.assertRaisesRegex(ValueError, "not yet supported"):
            self.desktop.model()

    def test_header_filter_matches_desktop_contract(self):
        self.assertEqual(headers({" X-Ok ": " yes ", "Host": "x", "bad header": "x",
                                  "x-newline": "a\nb", "x-number": 123}), {"x-ok": "yes"})
        self.assertEqual(len(headers({f"x-{i}": "v" for i in range(40)})), 32)

    def test_compaction_preserves_current_turn_request(self):
        messages = [{"role": "user", "content": "old"}, {"role": "assistant", "content": "old reply"},
                    {"role": "user", "content": "current task"},
                    {"role": "user", "content": "⟦deva:compaction⟧ summary"},
                    {"role": "assistant", "content": "continuing"}]
        self.assertEqual(active_messages(messages), messages[2:])
        messages[-1] = {"role": "user", "content": "new task"}
        self.assertEqual(active_messages(messages), messages[3:])

    def test_import_text_and_tool_history_without_modifying_source(self):
        chat = {"id": "chat_1", "title": "Test", "focusRoot": str(self.root),
                "model": "p:model:variant", "messages": [
                    {"role": "user", "content": "hello"},
                    {"role": "assistant", "content": [{"type": "tool_use", "id": "t",
                        "name": "read_file", "input": {"path": "hello"}}]},
                    {"role": "user", "content": [{"type": "tool_result", "toolUseId": "t", "content": "done"}]}],
                "summaries": {"t": "Read file"}}
        path = self.home / "data/chats/chat_1.json"
        path.write_text(json.dumps(chat))
        before = path.read_bytes()
        session = Session(self.root)
        self.assertEqual(import_chat(self.desktop, "chat_1", session), "p:model:variant")
        self.assertEqual(session.messages[-1], {"role": "tool", "tool_call_id": "t", "content": "done"})
        session.save()
        self.assertEqual(Session(self.root, session.id).desktop_origin["id"], "chat_1")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.desktop.sessions())[0]["title"], "Test")

    def test_media_is_rejected_instead_of_lost(self):
        with self.assertRaisesRegex(ValueError, "not yet supported"):
            convert_messages([{"role": "user", "content": [{"type": "image", "data": "abc"}]}])

    def test_cli_uses_desktop_default(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(Provider, "complete",
                return_value={"role": "assistant", "content": "ok"}) as complete:
            self.assertEqual(main(["--deva-home", str(self.home), "--workspace", str(self.root), "hello"]), 0)
            self.assertEqual(complete.call_count, 1)

    def test_desktop_adapter_and_output_limit_reach_transport(self):
        for adapter in ("openai", "anthropic", "responses"):
            with self.subTest(adapter=adapter):
                provider = self.config["models"]["providers"][0]
                provider["adapter"] = adapter
                provider["models"][0]["maxOutput"] = 2048
                (self.home / "config.json").write_text(json.dumps(self.config))
                observed = []
                def complete(instance, *_):
                    observed.append((instance.adapter, instance.max_output))
                    return {"role": "assistant", "content": "ok"}
                with patch.dict("os.environ", {}, clear=True), patch.object(Provider, "complete", complete):
                    self.assertEqual(main(["--deva-home", str(self.home), "--workspace", str(self.root), "hi"]), 0)
                self.assertEqual(observed, [(adapter, 2048)])
        for value in (True, 0, 255, 2_000_001, "8192"):
            provider["models"][0]["maxOutput"] = value
            (self.home / "config.json").write_text(json.dumps(self.config))
            self.assertIsNone(self.desktop.model()["max_output"])

    def test_encrypted_key_is_not_used_as_plaintext(self):
        (self.home / "secrets.json").write_text(json.dumps({"p": "encrypted-value"}))
        with patch.dict("os.environ", {}, clear=True), patch.object(Provider, "complete") as complete:
            self.assertEqual(main(["--deva-home", str(self.home), "--workspace", str(self.root), "hello"]), 1)
            complete.assert_not_called()


if __name__ == "__main__":
    unittest.main()

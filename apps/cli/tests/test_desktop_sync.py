import json
import os
from pathlib import Path
import subprocess
import unittest
import sys
from unittest.mock import patch

import test_desktop
from deva_cli.infrastructure.desktop.desktop import import_chat
from deva_cli.infrastructure.desktop.desktop_sync import sync_session, desktop_messages
from deva_cli.infrastructure.persistence.session import Session


class DesktopSyncTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def imported(self):
        self.source = self.home / "data/chats/chat1.json"
        self.archive = self.home / "data/chats/chat1.compacted-old.jsonl"
        self.archive.write_text(json.dumps({"role": "user", "content": "old display history"}) + "\n")
        data = {"id": "chat1", "title": "Original", "createdAt": 10, "updatedAt": 20,
                "focusRoot": str(self.root), "model": "p:model:variant", "archived": True,
                "compacted": {"file": self.archive.name, "count": 1},
                "messages": [{"role": "user", "content": "⟦deva:compaction⟧ summary"},
                             {"role": "user", "content": "original task"},
                             {"role": "assistant", "content": "old answer"}],
                "summaries": {"old-tool": "old summary"}, "future": {"keep": 1}}
        self.source.write_text(json.dumps(data))
        self.index = self.home / "data/chats/_index.json"
        self.index.write_text(json.dumps([{"id": "chat1", "title": "Original", "updatedAt": 20,
                                          "indexFuture": True}, {"id": "other", "updatedAt": 1}]))
        session = Session(self.root)
        import_chat(self.desktop, "chat1", session)
        session.save()
        return session

    def append_turn(self, session):
        session.messages.extend([
            {"role": "user", "content": "new task"},
            {"role": "assistant", "content": "Inspect", "tool_calls": [{"id": "t1", "type": "function",
                "function": {"name": "read_file", "arguments": '{"path":"a.txt"}'}}]},
            {"role": "tool", "tool_call_id": "t1", "content": "file data"},
            {"role": "assistant", "content": "new answer"}])
        session.save()

    def test_roundtrip_preserves_metadata_archive_and_index(self):
        session = self.imported()
        archive_before = self.archive.read_bytes()
        self.append_turn(session)
        self.assertEqual(sync_session(self.desktop, session, True)["appended"], 4)
        saved = json.loads(self.source.read_text())
        self.assertEqual(saved["messages"][-2]["content"][0]["toolUseId"], "t1")
        self.assertEqual(saved["future"], {"keep": 1})
        self.assertEqual(saved["summaries"], {"old-tool": "old summary"})
        self.assertFalse(saved["archived"])
        self.assertEqual(self.archive.read_bytes(), archive_before)
        rows = json.loads(self.index.read_text())
        self.assertTrue(rows[0]["indexFuture"])
        self.assertEqual(rows[1], {"id": "other", "updatedAt": 1})
        restored = Session(self.root, session.id)
        self.assertEqual(sync_session(self.desktop, restored, True)["appended"], 0)
        reimported = Session(self.root)
        import_chat(self.desktop, "chat1", reimported)
        self.assertEqual(reimported.messages[-1]["content"], "new answer")

    def test_real_desktop_store_reads_synced_chat(self):
        session = self.imported()
        self.append_turn(session)
        sync_session(self.desktop, session, True)
        repo = Path(__file__).resolve().parents[3]
        script = ("import {getSession,listSessions} from './apps/desktop/src/main/services/chat-store.ts';"
                  "const s=getSession('chat1'); console.log(JSON.stringify({messages:s.messages,meta:listSessions().find(x=>x.id==='chat1')}));")
        env = dict(os.environ, DEVA_HOME=str(self.home))
        run = subprocess.run(["node", "--experimental-strip-types", "--disable-warning=MODULE_TYPELESS_PACKAGE_JSON",
                              "--import", "./apps/desktop/test/support/register.mjs", "--input-type=module", "-e", script],
                             cwd=repo, env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result["messages"][0]["content"], "old display history")
        self.assertEqual(result["messages"][-1]["content"], "new answer")
        self.assertFalse(result["meta"]["archived"])

    def test_source_conflict_and_modified_prefix_rejected(self):
        session = self.imported()
        self.append_turn(session)
        raw = self.source.read_bytes()
        self.source.write_bytes(raw + b"\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            sync_session(self.desktop, session, True)
        self.assertEqual(self.source.read_bytes(), raw + b"\n")
        self.source.write_bytes(raw)
        session.messages[0]["content"] = "changed summary"
        session.save()
        with self.assertRaisesRegex(ValueError, "history was modified"):
            sync_session(self.desktop, session, True)

    def test_recover_after_chat_write_before_index_update(self):
        session = self.imported()
        self.append_turn(session)
        with patch("deva_cli.infrastructure.desktop.desktop_sync.update_index", side_effect=OSError("injected index failure")):
            with self.assertRaises(OSError):
                sync_session(self.desktop, session, True)
        before = self.source.read_bytes()
        restored = Session(self.root, session.id)
        self.assertTrue(sync_session(self.desktop, restored, True)["recovered"])
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(sync_session(self.desktop, restored, True)["appended"], 0)

    def test_recover_before_chat_write(self):
        session = self.imported()
        self.append_turn(session)
        with patch("deva_cli.infrastructure.desktop.desktop_sync.atomic_json", side_effect=OSError("injected write failure")):
            with self.assertRaises(OSError):
                sync_session(self.desktop, session, True)
        restored = Session(self.root, session.id)
        self.assertTrue(sync_session(self.desktop, restored, True)["recovered"])
        self.assertEqual(json.loads(self.source.read_text())["messages"][-1]["content"], "new answer")

    def test_interrupted_sync_rejects_corrupt_target(self):
        session = self.imported()
        self.append_turn(session)
        with patch("deva_cli.infrastructure.desktop.desktop_sync.atomic_json", side_effect=OSError("injected write failure")):
            with self.assertRaises(OSError):
                sync_session(self.desktop, session, True)
        source = self.source.read_bytes()
        session.desktop_origin["sync_pending"]["target"]["title"] = "corrupt target"
        session.save()
        with self.assertRaisesRegex(ValueError, "target was modified"):
            sync_session(self.desktop, Session(self.root, session.id), True)
        self.assertEqual(self.source.read_bytes(), source)

    def test_offline_and_native_history_guards(self):
        session = self.imported()
        with self.assertRaisesRegex(ValueError, "offline"):
            sync_session(self.desktop, session)
        from deva_cli.infrastructure.desktop.desktop import convert_messages
        native = [{"role": "assistant", "content": "x", "_native": {
            "adapter": "responses", "output": [{"type": "reasoning", "encrypted_content": "opaque"}]}}]
        self.assertEqual(convert_messages(desktop_messages(native)), native)
        edited = desktop_messages(native)
        edited[0]["content"] = "desktop edit"
        self.assertNotIn("_native", convert_messages(edited)[0])
        with self.assertRaisesRegex(ValueError, "orphan"):
            desktop_messages([{"role": "tool", "tool_call_id": "missing", "content": "x"}])
        with self.assertRaisesRegex(ValueError, "must precede"):
            desktop_messages([{"role": "assistant", "tool_calls": [{"id": "pending", "type": "function",
                "function": {"name": "list_dir", "arguments": "{}"}}]}, {"role": "user", "content": "next"}])

    def test_sync_cli_requires_no_model_or_credentials(self):
        session = self.imported()
        self.append_turn(session)
        cli = Path(__file__).resolve().parents[1]
        run = subprocess.run([sys.executable, "-m", "deva_cli", "--workspace", str(self.root),
                              "--deva-home", str(self.home), "--desktop-write-offline",
                              "--sync-desktop-session", session.id], cwd=cli,
                             env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["appended"], 4)

    def test_imported_interrupted_tool_batch_is_repaired_in_desktop_history(self):
        path = self.home / "data/chats/interrupted.json"
        path.write_text(json.dumps({"id": "interrupted", "messages": [
            {"role": "assistant", "content": [{"type": "tool_use", "id": "lost", "name": "run_command", "input": {"command": "echo x"}}]}]}))
        session = Session(self.root)
        import_chat(self.desktop, "interrupted", session)
        session.save()
        self.assertEqual(session.desktop_origin["synced_count"], 1)
        sync_session(self.desktop, session, True)
        self.assertEqual(json.loads(path.read_text())["messages"][-1]["content"][0]["toolUseId"], "lost")


if __name__ == "__main__":
    unittest.main()

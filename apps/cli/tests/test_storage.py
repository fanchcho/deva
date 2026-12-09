import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_desktop
from deva_cli.core.agent import run_turn
from deva_cli.infrastructure.desktop.extensions import Extensions
from deva_cli.capabilities.memory_write import mutate_memory
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.infrastructure.persistence.storage import file_lock
from deva_cli.capabilities.tools import Tools


class StorageTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def test_stale_session_rejected_before_model_or_tools(self):
        session = Session(self.root)
        session.save()
        stale = Session(self.root, session.id)
        session.messages.append({"role": "user", "content": "new"})
        session.save()
        before = session.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "changed on disk"):
            run_turn(stale, None, None, "must not run", print)
        self.assertEqual(session.path.read_bytes(), before)

    def test_process_lock_and_release_after_exit(self):
        session = Session(self.root)
        session.save()
        script = "from pathlib import Path\nfrom deva_cli.infrastructure.persistence.storage import file_lock\nimport sys\nwith file_lock(Path(sys.argv[1])): print('acquired')"
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONDONTWRITEBYTECODE="1")
        def child():
            return subprocess.run([sys.executable, "-c", script, str(session.path)], capture_output=True, text=True, env=env, timeout=5)
        with session.turn_lock():
            blocked = child()
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("busy", blocked.stderr)
        self.assertEqual(child().returncode, 0)
        self.assertEqual(child().returncode, 0)

    def test_external_edit_detected_even_under_cli_lock(self):
        session = Session(self.root)
        session.save()
        with session.turn_lock():
            session.path.write_text('{"external":true}')
            with self.assertRaisesRegex(RuntimeError, "changed"):
                session.save()
        self.assertEqual(json.loads(session.path.read_text()), {"external": True})

    def test_memory_mutations_preserve_format_and_unknown_fields(self):
        path = self.home / "memory.json"
        path.write_text(json.dumps({"version": 2, "future": {"keep": True}, "entries": []}))
        ext = Extensions(self.desktop, self.root, allow_memory_write=True)
        result = mutate_memory(ext, {"type": "feedback", "title": "  Always   test  ", "body": "a\r\n\r\n\r\nb"})
        entry = result["entry"]
        self.assertTrue(entry["id"].startswith("m_"))
        self.assertEqual(entry["title"], "Always test")
        self.assertEqual(entry["body"], "a\n\nb")
        same = mutate_memory(ext, {"type": "feedback", "title": "Always test", "body": "a\n\nb"})
        self.assertFalse(same["created"])
        updated = mutate_memory(ext, {"id": entry["id"], "body": "updated"})
        self.assertEqual(updated["entry"]["createdAt"], entry["createdAt"])
        self.assertIn("updated", ext.memory_read([entry["id"]]))
        self.assertTrue(json.loads(path.read_text())["future"]["keep"])
        self.assertTrue(mutate_memory(ext, {"id": entry["id"]}, delete=True)["deleted"])
        self.assertFalse(mutate_memory(ext, {"id": entry["id"]}, delete=True)["deleted"])

    def test_memory_scope_limits_and_denied_writes(self):
        ext = Extensions(self.desktop, self.root, {"id": "engineer"}, allow_memory_write=True)
        for scope, prefix in (("role", "r_"), ("project", "p_")):
            entry = mutate_memory(ext, {"scope": scope, "type": "project", "title": scope})["entry"]
            self.assertTrue(entry["id"].startswith(prefix))
            self.assertIn(entry["id"], ext.memory_read())
        for args in ({"type": "bad", "title": "x"}, {"type": "user", "title": "😀" * 31},
                     {"id": "r_unknown", "scope": "global"}, {"type": "user", "title": "x", "body": "a" * 1501}):
            with self.assertRaises(ValueError):
                mutate_memory(ext, args)
        tools = Tools(self.root, lambda *_: False, extensions=ext)
        self.assertIn("Denied", tools.execute("memory_write", '{"type":"user","title":"denied"}'))
        self.assertFalse((self.home / "memory.json").exists())
        ext.allow_memory_write = False
        self.assertNotIn("memory_write", [t["function"]["name"] for t in tools.specs()])
        self.assertIn("not enabled", tools.execute("memory_write", '{}'))

    def test_memory_capacity_and_lock_conflict_leave_data_unchanged(self):
        path = self.home / "memory.json"
        entries = [{"id": f"m_{i}", "type": "user", "title": str(i), "body": ""} for i in range(100)]
        path.write_text(json.dumps({"version": 2, "entries": entries}))
        before = path.read_bytes()
        ext = Extensions(self.desktop, self.root, allow_memory_write=True)
        with self.assertRaisesRegex(ValueError, "limit"):
            mutate_memory(ext, {"type": "user", "title": "new"})
        with file_lock(path), self.assertRaisesRegex(RuntimeError, "busy"):
            mutate_memory(ext, {"id": "m_0", "body": "changed"})
        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

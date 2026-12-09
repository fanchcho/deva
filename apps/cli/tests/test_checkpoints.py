import json
import os
import unittest
from unittest.mock import patch

import test_desktop
from deva_cli.infrastructure.persistence.checkpoints import rollback_files, write_file
from deva_cli.interfaces.cli import main
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.capabilities.tools import Tools


class CheckpointTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def session(self):
        session = Session(self.root)
        session.save()
        return session

    def test_repeated_writes_new_files_and_idempotent_rollback(self):
        session = self.session()
        file = self.root / "file"
        file.write_text("before")
        file.chmod(0o750)
        with session.turn_lock():
            write_file(session, file, "first", "a")
            write_file(session, file, "second", "b")
            write_file(session, self.root / "new", "new", "b")
        restored = Session(self.root, session.id)
        result = rollback_files(restored, "a", lambda *_: True)
        self.assertEqual(set(result["restored"]), {"file", "new"})
        self.assertEqual(file.read_text(), "before")
        self.assertEqual(file.stat().st_mode & 0o777, 0o750)
        self.assertFalse((self.root / "new").exists())
        self.assertEqual(rollback_files(restored, "a", lambda *_: True)["restored"], [])

    def test_conflict_and_denial_preserve_all_files(self):
        session = self.session()
        with session.turn_lock():
            write_file(session, self.root / "a", "written", "a")
            write_file(session, self.root / "b", "written", "b")
        with self.assertRaisesRegex(ValueError, "denied"):
            rollback_files(session, "a", lambda *_: False)
        (self.root / "b").write_text("external")
        with self.assertRaisesRegex(ValueError, "conflict"):
            rollback_files(session, "a", lambda *_: True)
        self.assertEqual((self.root / "a").read_text(), "written")
        self.assertEqual((self.root / "b").read_text(), "external")

    def test_pending_write_and_interrupted_rollback_recover(self):
        session = self.session()
        path = self.root / "a"
        path.write_text("before")
        from deva_cli.infrastructure.persistence.storage import atomic_bytes
        def written_then_failed(*args):
            atomic_bytes(*args)
            raise OSError("crash after file replacement")
        with session.turn_lock(), patch("deva_cli.infrastructure.persistence.checkpoints.atomic_bytes", side_effect=written_then_failed):
            with self.assertRaises(OSError):
                write_file(session, path, "after", "a")
        session = Session(self.root, session.id)
        self.assertEqual(session.checkpoints[0]["status"], "pending")
        with patch("deva_cli.infrastructure.persistence.checkpoints.atomic_bytes", side_effect=written_then_failed):
            with self.assertRaises(OSError):
                rollback_files(session, "a", lambda *_: True)
        restored = Session(self.root, session.id)
        rollback_files(restored, "a", lambda *_: True)
        self.assertEqual(path.read_text(), "before")
        self.assertEqual(restored.checkpoints[0]["status"], "restored")

    def test_links_corrupt_backup_and_metadata_protection(self):
        session = self.session()
        path = self.root / "file"
        path.write_text("before")
        with session.turn_lock():
            write_file(session, path, "after", "a")
        path.unlink()
        target = self.root / "target"
        target.write_text("external")
        path.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "symlink"):
            rollback_files(session, "a", lambda *_: True)
        self.assertEqual(target.read_text(), "external")
        path.unlink()
        os.link(target, path)
        with self.assertRaisesRegex(ValueError, "hard links"):
            rollback_files(session, "a", lambda *_: True)
        path.unlink()
        path.write_text("after")
        session.checkpoints[0]["before"] = "dGFtcGVyZWQ="
        with self.assertRaisesRegex(ValueError, "corrupt"):
            rollback_files(session, "a", lambda *_: True)
        with session.turn_lock(), self.assertRaisesRegex(ValueError, "session data"):
            write_file(session, session.path, "bad", "bad")

    def test_tool_owner_and_cli_without_model(self):
        session = self.session()
        tools = Tools(self.root, lambda *_: True)
        tools.session = session
        tools.checkpoint_owner = "parent-launch"
        with session.turn_lock():
            self.assertIn("Saved", tools.execute("write_file", '{"path":"made","content":"yes"}', "child-write"))
        self.assertEqual(session.checkpoints[0]["call_id"], "parent-launch")
        self.assertEqual(main(["--workspace", str(self.root), "--resume", session.id,
                               "--rollback-files", "parent-launch", "--yes"]), 0)
        self.assertFalse((self.root / "made").exists())

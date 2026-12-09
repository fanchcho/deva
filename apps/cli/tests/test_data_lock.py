import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_desktop
from deva_cli.infrastructure.persistence.data_lock import data_home_lock
from deva_cli.infrastructure.desktop.desktop_sync import sync_session
from deva_cli.infrastructure.desktop.extensions import Extensions
from deva_cli.capabilities.memory_write import mutate_memory
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.application.tasks import run_due

ROOT = Path(__file__).resolve().parents[3]
NODE = ["node", "--experimental-strip-types", "--disable-warning=MODULE_TYPELESS_PACKAGE_JSON",
        "--import", "./apps/cli/tests/support/register.mjs", "--input-type=module", "-e"]
IMPORT = "import {acquireDataHomeLock} from './apps/cli/integrations/desktop/data-home-lock.ts'; const release=acquireDataHomeLock(process.env.DEVA_HOME); process.on('exit',release);"


class DataLockTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def node(self, script):
        return subprocess.run([*NODE, IMPORT + script], cwd=ROOT, env=dict(os.environ, DEVA_HOME=str(self.home)),
                              capture_output=True, text=True, timeout=10)

    def desktop_process(self):
        child = subprocess.Popen([*NODE, IMPORT + "console.log('locked'); process.stdin.resume(); process.stdin.on('data',()=>process.exit(0));"],
            cwd=ROOT, env=dict(os.environ, DEVA_HOME=str(self.home)), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def cleanup():
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=10)
        self.addCleanup(cleanup)
        self.assertEqual(child.stdout.readline().strip(), "locked")
        return child

    def test_desktop_blocks_all_cli_writers_then_exit_releases(self):
        child = self.desktop_process()
        before = (self.home / "config.json").read_bytes()
        extension = Extensions(self.desktop, self.root, allow_memory_write=True)
        for operation in (
            lambda: sync_session(self.desktop, Session(self.root), True),
            lambda: mutate_memory(extension, {"title": "x", "body": "y", "type": "project"}),
            lambda: run_due(self.desktop, lambda _: self.fail("ran while desktop owned data"), True, True),
        ):
            with self.assertRaisesRegex(RuntimeError, "busy"):
                operation()
        self.assertEqual((self.home / "config.json").read_bytes(), before)
        self.assertFalse((self.home / "memory.json").exists())
        child.communicate("exit\n", timeout=10)
        self.assertEqual(child.returncode, 0)
        with data_home_lock(self.home):
            pass
        self.assertFalse((self.home / ".deva-writer-lock").exists())

    def test_python_blocks_desktop_and_other_python_process(self):
        with data_home_lock(self.home), data_home_lock(self.home):
            result = self.node("console.log('must not start');")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("busy", result.stderr)
            self.assertNotIn("must not start", result.stdout)
            code = "from deva_cli.infrastructure.persistence.data_lock import data_home_lock; import sys\nwith data_home_lock(sys.argv[1]): print('wrong')"
            result = subprocess.run([sys.executable, "-c", code, str(self.home)], cwd=ROOT,
                env=dict(os.environ, PYTHONPATH=str(ROOT / "apps/cli")), capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("busy", result.stderr)
        self.assertEqual(self.node("console.log('ok');").returncode, 0)

    def test_crashed_desktop_leaves_lock_and_never_replays(self):
        child = self.desktop_process()
        child.kill()
        child.communicate(timeout=10)
        owner = self.home / ".deva-writer-lock/owner.json"
        original = owner.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "unreleased"):
            with data_home_lock(self.home):
                self.fail("stole a crash lock")
        self.assertNotEqual(self.node("").returncode, 0)
        self.assertEqual(owner.read_bytes(), original)

    def test_exception_releases_and_foreign_owner_is_preserved(self):
        with self.assertRaisesRegex(ValueError, "fixture"):
            with data_home_lock(self.home):
                raise ValueError("fixture")
        self.assertFalse((self.home / ".deva-writer-lock").exists())
        with self.assertRaisesRegex(RuntimeError, "ownership changed"):
            with data_home_lock(self.home):
                owner = self.home / ".deva-writer-lock/owner.json"
                owner.write_text(json.dumps({"token": "foreign"}))
        self.assertEqual(json.loads(owner.read_text())["token"], "foreign")

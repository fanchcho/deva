from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_desktop
from deva_cli.interfaces.cli import main
from deva_cli.infrastructure.models.provider import Provider
from deva_cli.core.schedule import next_run, parse_cron
from deva_cli.application.tasks import run_due


def timestamp(text):
    return int(datetime.fromisoformat(text).timestamp() * 1000)


class TaskTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def task(self, **extra):
        task = {"id": "scheduled", "title": "task", "prompt": "inspect", "auth": {},
                "sessionId": "task-demo", "schedule": {"kind": "recurring", "cron": "*/5 * * * *", "tz": "UTC"},
                "status": "active", "nextRunAt": timestamp("2026-12-08T12:00:00+00:00"), "runs": [],
                "consecutiveErrors": 0, "future": "preserve", **extra}
        (self.home / "tasks.json").write_text(json.dumps({"version": 1, "tasks": [task], "future": True}))
        return task

    def saved(self):
        return json.loads((self.home / "tasks.json").read_text())["tasks"][0]

    def test_cron_matches_real_desktop_dst_leap_and_wall_clock(self):
        examples = [
            ({"kind": "recurring", "cron": "30 2 * * *", "tz": "America/New_York"}, "2026-03-08T05:00:00+00:00"),
            ({"kind": "recurring", "cron": "30 1 * * *", "tz": "America/New_York"}, "2026-11-01T04:00:00+00:00"),
            ({"kind": "recurring", "cron": "0 0 29 2 *", "tz": "UTC"}, "2096-03-01T00:00:00+00:00"),
            ({"kind": "recurring", "cron": "5/10 9-18 1 * 1-5", "tz": "Asia/Shanghai"}, "2026-12-08T00:00:00+00:00"),
            ({"kind": "once", "at": "2026-03-08T02:30", "tz": "America/New_York"}, "2026-03-08T00:00:00+00:00"),
            ({"kind": "once", "at": "2026-11-01T01:30", "tz": "America/New_York"}, "2026-11-01T00:00:00+00:00"),
        ]
        cases = [[s, timestamp(after)] for s, after in examples]
        script = ("import {nextRun} from './apps/desktop/src/main/services/schedule.ts';"
                  "console.log(JSON.stringify(JSON.parse(process.argv[1]).map(([s,t])=>nextRun(s,t))));")
        run = subprocess.run(["node", "--experimental-strip-types", "--disable-warning=MODULE_TYPELESS_PACKAGE_JSON",
            "--input-type=module", "-e", script, json.dumps(cases)], cwd=Path(__file__).resolve().parents[3],
            capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual([next_run(s, after) for s, after in cases], json.loads(run.stdout))
        for invalid in ("*/0 * * * *", "60 * * * *", "* * * *", "1-0 * * * *"):
            with self.assertRaises(ValueError):
                parse_cron(invalid)

    def test_due_pass_catchup_once_and_preservation(self):
        self.task()
        now = timestamp("2026-12-08T12:16:00+00:00")
        calls = []
        with patch("deva_cli.application.tasks.time.time", return_value=now / 1000):
            result = run_due(self.desktop, lambda task: calls.append(task["id"]) or "done\nmore", True, True, now)
            self.assertEqual(run_due(self.desktop, lambda _: self.fail("replayed"), True, True, now), [])
        self.assertEqual(calls, ["scheduled"])
        task = self.saved()
        self.assertEqual(result[0]["status"], "ok")
        self.assertEqual(task["nextRunAt"], timestamp("2026-12-08T12:20:00+00:00"))
        self.assertIn("3 additional", task["runs"][0]["summary"])
        self.assertEqual(task["future"], "preserve")
        self.assertTrue(json.loads((self.home / "tasks.json").read_text())["future"])

    def test_failure_pause_once_and_unknown_outcome(self):
        now = timestamp("2026-12-08T12:16:00+00:00")
        self.task(consecutiveErrors=4)
        def fail(_):
            raise RuntimeError("fixture failure")
        run_due(self.desktop, fail, True, True, now)
        self.assertEqual(self.saved()["status"], "error")
        self.assertIsNone(self.saved()["nextRunAt"])
        self.task(schedule={"kind": "once", "at": "2026-12-08T12:00", "tz": "UTC"})
        run_due(self.desktop, lambda _: "done", True, True, now)
        self.assertEqual(self.saved()["status"], "completed")
        self.task(_cliRun={"firedAt": now})
        run_due(self.desktop, lambda _: self.fail("must not replay uncertain task"), True, True, now)
        self.assertEqual(self.saved()["runs"][-1]["status"], "aborted")
        self.assertEqual(self.saved()["status"], "error")

    def test_offline_gate_decision_and_reentrant_run(self):
        self.task()
        now = timestamp("2026-12-08T12:16:00+00:00")
        for offline, yes in ((False, True), (True, False)):
            with self.assertRaisesRegex(ValueError, "requires"):
                run_due(self.desktop, lambda _: "never", offline, yes, now)
        def nested(_):
            with self.assertRaisesRegex(RuntimeError, "busy"):
                run_due(self.desktop, lambda _: "never", True, True, now)
            return "done"
        run_due(self.desktop, nested, True, True, now)
        for field in ({"decision": {"enabled": True}}, {"ownerSessionId": "owner"}):
            self.task(**field)
            result = run_due(self.desktop, lambda _: self.fail("must honor desktop gate"), True, True, now)
            self.assertEqual(result[0]["status"], "unsupported")
            self.assertEqual(self.saved()["status"], "active")

    def test_cli_task_turn_syncs_history_and_disables_memory_writes(self):
        self.task(schedule={"kind": "once", "at": "2020-01-01T00:00", "tz": "UTC"}, nextRunAt=1)
        observed = []
        def complete(_, messages, specs):
            observed.extend(s["function"]["name"] for s in specs)
            return {"role": "assistant", "content": "scheduled result"}
        with patch.dict("os.environ", {"DEVA_MODEL": "wrong", "OPENAI_BASE_URL": "http://wrong"}, clear=True), patch.object(Provider, "complete", complete):
            code = main(["--workspace", str(self.root), "--deva-home", str(self.home),
                         "--run-due-tasks", "--desktop-write-offline", "--yes"])
        self.assertEqual(code, 0)
        self.assertNotIn("memory_write", observed)
        desktop = self.desktop.chat("task-demo")
        self.assertEqual(desktop["messages"][-1]["content"], "scheduled result")
        self.assertEqual(self.saved()["status"], "completed")

import json
from pathlib import Path
import threading
import unittest

import test_desktop
from deva_cli.core.agent import run_turn
from deva_cli.application.members import Members
from deva_cli.infrastructure.models.protocols import tool_call
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.application.subagents import Subagents
from deva_cli.capabilities.tools import Tools


class JobsTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def manager(self, provider, approve=lambda *_: True):
        parent = Session(self.root)
        parent.save()
        tools = Tools(self.root, approve)
        tools.session = parent
        manager = tools.subagents = Subagents(parent, provider, tools, 5)
        tools.members = Members(parent, manager)
        self.addCleanup(manager.close)
        return parent, tools, manager

    def test_two_background_children_overlap_and_results_are_delivered_once(self):
        barrier = threading.Barrier(2)
        contexts = []
        class Model:
            def complete(self, messages, specs):
                contexts.append(messages)
                barrier.wait(timeout=5)
                return {"role": "assistant", "content": messages[-1]["content"] + " done"}
        parent, tools, manager = self.manager(Model())
        first = json.loads(tools.execute("run_subagent", '{"prompt":"alpha"}', "a"))
        second = json.loads(tools.execute("run_subagent", '{"prompt":"beta"}', "b"))
        self.assertTrue(first["background"])
        self.assertNotEqual(first["id"], second["id"])
        self.assertTrue(manager.deliver(wait=True))
        self.assertFalse(manager.deliver())
        self.assertEqual(len(parent.messages), 2)
        self.assertTrue(all(r["status"] == "done" for r in parent.jobs.values()))
        self.assertEqual({m[-1]["content"] for m in contexts}, {"alpha", "beta"})

    def test_worker_approval_occurs_on_parent_thread_and_checkpoints_are_merged(self):
        main_thread = threading.get_ident()
        approvals = []
        def approve(name, args):
            approvals.append(threading.get_ident())
            return True
        class Model:
            def complete(self, messages, specs):
                if messages[-1]["role"] == "tool":
                    return {"role": "assistant", "content": "saved"}
                return {"role": "assistant", "tool_calls": [tool_call("w", "write_file", '{"path":"child.txt","content":"child"}')]}
        parent, tools, manager = self.manager(Model(), approve)
        tools.execute("run_subagent", '{"prompt":"write"}', "launch")
        manager.deliver(wait=True)
        self.assertEqual(approvals, [main_thread])
        self.assertEqual((self.root / "child.txt").read_text(), "child")
        self.assertEqual(parent.checkpoints[0]["call_id"], "launch")
        self.assertEqual(parent.jobs[next(iter(parent.jobs))]["status"], "done")

    def test_cancellation_prevents_tools_after_inflight_model_and_marks_status(self):
        started, release = threading.Event(), threading.Event()
        class Model:
            def complete(self, messages, specs):
                started.set()
                release.wait(5)
                return {"role": "assistant", "tool_calls": [tool_call("w", "write_file", '{"path":"forbidden","content":"x"}')]}
        parent, tools, manager = self.manager(Model())
        ident = json.loads(tools.execute("run_subagent", '{"prompt":"write"}', "launch"))["id"]
        self.assertTrue(started.wait(5))
        tools.execute("stop_subagent", json.dumps({"to": ident}), "stop")
        release.set()
        manager.deliver(wait=True)
        self.assertFalse((self.root / "forbidden").exists())
        self.assertEqual(parent.jobs[ident]["status"], "stopped")
        self.assertTrue(any(m["role"] == "tool" for m in Session(self.root, ident).messages))

    def test_member_persists_context_and_can_read_main_report_and_queue_followup(self):
        class Model:
            def complete(self, messages, specs):
                if messages[-1]["role"] == "tool":
                    return {"role": "assistant", "content": "member conclusion"}
                return {"role": "assistant", "tool_calls": [tool_call("read" + str(len(messages)), "read_main", '{}')]}
        parent, tools, manager = self.manager(Model())
        parent.messages = [{"role": "user", "content": "main requirement"}]
        member = json.loads(tools.execute("create_member", '{"name":"backend","folder":"server","duty":"API"}', "create"))
        for index in range(2):
            result = tools.execute("member_send", json.dumps({"member": "backend", "task": f"task{index}", "message": "implement"}), f"send{index}")
            self.assertNotIn("Tool error", result)
        manager.deliver(wait=True)
        manager.deliver(wait=True)
        restored = Session(self.root, parent.id)
        self.assertEqual(restored.members[0]["last"]["text"], "member conclusion")
        child = Session(Path(member["root"]), member["cliSessionId"])
        self.assertEqual(sum(m["role"] == "user" for m in child.messages), 2)
        self.assertIn("main requirement", json.dumps(child.messages))
        self.assertEqual(restored.members[0]["openTasks"], [])

    def test_crashed_job_is_not_replayed_on_resume(self):
        parent = Session(self.root)
        parent.jobs = {"lost": {"id": "lost", "kind": "subagent", "status": "running", "delivered": False}}
        parent.save()
        tools = Tools(self.root, lambda *_: True)
        manager = Subagents(Session(self.root, parent.id), object(), tools)
        self.addCleanup(manager.close)
        self.assertTrue(manager.deliver())
        self.assertEqual(manager.parent.jobs["lost"]["status"], "interrupted")
        self.assertFalse(manager.active if hasattr(manager, "active") else manager.jobs.active)

    def test_parent_loop_waits_delivers_and_resumes_to_summarize(self):
        class Model:
            def complete(self, messages, specs):
                if "You are a subagent" in messages[0]["content"]:
                    return {"role": "assistant", "content": "child fact"}
                if messages[-1]["role"] == "user" and messages[-1]["content"] == "main task":
                    return {"role": "assistant", "tool_calls": [tool_call("launch", "run_subagent", '{"prompt":"research"}')]}
                return {"role": "assistant", "content": "combined" if "child fact" in json.dumps(messages) else "working"}
        provider = Model()
        parent, tools, manager = self.manager(provider)
        output = []
        run_turn(parent, provider, tools, "main task", output.append, max_steps=5)
        self.assertEqual(output[-1], "combined")
        self.assertTrue(all(r["delivered"] and r["status"] == "done" for r in parent.jobs.values()))

    def test_member_report_to_main_and_partial_conclusion_are_delivered(self):
        started, insert = threading.Event(), threading.Event()
        class Model:
            def complete(self, messages, specs):
                if messages[-1]["role"] == "tool":
                    if messages[-1]["tool_call_id"] == "initial":
                        return {"role": "assistant", "content": "waiting"}
                    return {"role": "assistant", "content": "final member result"}
                if "【插入说明】" not in messages[-1]["content"]:
                    started.set()
                    insert.wait(5)
                    return {"role": "assistant", "tool_calls": [tool_call("initial", "read_main", '{}')]}
                return {"role": "assistant", "tool_calls": [
                    tool_call("partial", "reply_task", '{"task":"phase","conclusion":"partial evidence"}'),
                    tool_call("report", "report_to_main", '{"reason":"summarize"}') ]}
        parent, tools, manager = self.manager(Model())
        tools.execute("create_member", '{"name":"tester","duty":"tests"}', "new")
        tools.execute("member_send", '{"member":"tester","task":"verify","message":"run tests"}', "send")
        self.assertTrue(started.wait(5))
        tools.execute("member_send", '{"member":"tester","task":"phase","message":"extra check"}', "insert")
        insert.set()
        self.assertTrue(manager.deliver(wait=True))
        self.assertIn("partial evidence", json.dumps(parent.messages))
        self.assertIn("final member result", parent.messages[-1]["content"])
        self.assertIn("summarize", parent.messages[-1]["content"])
        self.assertEqual(parent.messages[-1]["role"], "user")

    def test_member_insertion_and_partial_reply_arrive_before_worker_finishes(self):
        started, insert, reported, finish = (threading.Event() for _ in range(4))
        class Model:
            def complete(self, messages, specs):
                if messages[-1]["role"] == "tool" and messages[-1]["tool_call_id"] == "partial":
                    reported.set()
                    finish.wait(5)
                    return {"role": "assistant", "content": "original result"}
                if messages[-1]["role"] == "user" and "【插入说明】" in messages[-1]["content"]:
                    return {"role": "assistant", "tool_calls": [tool_call("partial", "reply_task", '{"task":"extra","conclusion":"early evidence"}')]}
                started.set()
                insert.wait(5)
                return {"role": "assistant", "tool_calls": [tool_call("initial", "read_main", '{}')]}
        parent, tools, manager = self.manager(Model())
        output = []
        manager.emit = output.append
        tools.execute("create_member", '{"name":"tester","duty":"tests"}', "new")
        tools.execute("member_send", '{"member":"tester","task":"original","message":"first"}', "send")
        self.assertTrue(started.wait(5))
        tools.execute("member_send", '{"member":"tester","task":"extra","message":"second"}', "insert")
        insert.set()
        self.assertTrue(reported.wait(5))
        manager.deliver()
        self.assertEqual(len(output), 1)
        self.assertIn("early evidence", output[0])
        self.assertTrue(manager.jobs.active)
        self.assertEqual(parent.members[0]["cliQueue"], [])
        self.assertEqual([t["task"] for t in parent.members[0]["openTasks"]], ["original"])
        finish.set()
        manager.deliver(wait=True)
        self.assertEqual(len(output), 2)
        self.assertNotIn("early evidence", output[1])
        self.assertIn("original result", output[1])
        self.assertEqual(parent.members[0]["openTasks"], [])

    def test_invalid_member_tool_is_recoverable_without_aborting_child(self):
        class Model:
            def complete(self, messages, specs):
                if messages[-1]["role"] == "tool":
                    self_result = messages[-1]["content"]
                    return {"role": "assistant", "content": "recovered " + self_result}
                return {"role": "assistant", "tool_calls": [tool_call("bad", "read_main", '{"round":999}')]}
        parent, tools, manager = self.manager(Model())
        member = json.loads(tools.execute("create_member", '{"name":"tester","duty":"tests"}', "new"))
        tools.execute("member_send", '{"member":"tester","task":"verify","message":"inspect"}', "send")
        manager.deliver(wait=True)
        record = parent.jobs[member["cliSessionId"]]
        self.assertEqual(record["status"], "done")
        self.assertIn("recovered Tool error", record["result"])

    def test_resume_recovers_saved_member_reports_without_replaying_accepted_task(self):
        parent = Session(self.root)
        child = Session(self.root)
        child.subagent = {"parent": parent.id, "agent": "member", "job_owner": "launch", "status": "done",
            "result": "final evidence", "accepted_task_ids": ["launch", "insert"],
            "open_tasks": [{"toolUseId": "launch", "task": "original", "reportToMe": False}],
            "reports": [{"toolUseId": "insert", "task": "extra", "conclusion": "early evidence", "reportToMe": False}]}
        child.save()
        parent.jobs[child.id] = {"id": child.id, "workspace": str(self.root), "owner": "launch",
            "kind": "member", "status": "running", "delivered": False}
        parent.members = [{"name": "tester", "duty": "tests", "root": str(self.root), "sessionId": child.id,
                           "cliSessionId": child.id, "cliQueue": [{"call_id": "insert", "args": {}}]}]
        parent.save()
        restored = Session(self.root, parent.id)
        tools = Tools(self.root, lambda *_: True)
        manager = Subagents(restored, object(), tools)
        Members(restored, manager)
        self.addCleanup(manager.close)
        output = []
        manager.emit = output.append
        manager.deliver()
        self.assertEqual(len(output), 2)
        self.assertIn("early evidence", output[0])
        self.assertIn("final evidence", output[1])
        self.assertFalse(manager.jobs.active)
        self.assertEqual(restored.members[0]["cliQueue"], [])
        self.assertFalse(manager.deliver())

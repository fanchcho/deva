import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_desktop
from test_data_lock import ROOT, NODE
from deva_cli.infrastructure.desktop.desktop import import_chat
from deva_cli.infrastructure.desktop.desktop_exchange import exchange_session
from deva_cli.infrastructure.desktop.desktop_live import LiveDesktop
from deva_cli.infrastructure.desktop.extensions import Extensions
from deva_cli.capabilities.memory_write import mutate_memory
from deva_cli.infrastructure.persistence.session import Session


class ExchangeTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def test_stock_desktop_reports_missing_optional_bridge(self):
        with self.assertRaisesRegex(RuntimeError, "stock main"):
            LiveDesktop(self.home).call("sessions")

    def session(self):
        session = Session(self.root)
        session.messages = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "answer"}]
        session.save()
        return session

    def test_offline_export_pull_append_and_conflict(self):
        session = self.session()
        self.assertTrue(exchange_session(self.desktop, session, True)["exported"])
        path = self.home / "data/chats" / (session.id + ".json")
        data = json.loads(path.read_text())
        data["messages"].append({"role": "user", "content": "from desktop"})
        data["future"] = {"keep": 42}
        path.write_text(json.dumps(data))
        self.assertTrue(exchange_session(self.desktop, session, True)["refreshed"])
        self.assertEqual(session.messages[-1]["content"], "from desktop")
        session.messages.append({"role": "assistant", "content": "from cli"})
        session.save()
        self.assertEqual(exchange_session(self.desktop, session, True)["appended"], 1)
        self.assertEqual(json.loads(path.read_text())["future"], {"keep": 42})
        data = json.loads(path.read_text())
        data["messages"].append({"role": "user", "content": "parallel desktop"})
        path.write_text(json.dumps(data))
        session.messages.append({"role": "user", "content": "parallel cli"})
        session.save()
        with self.assertRaisesRegex(ValueError, "both changed"):
            exchange_session(self.desktop, session, True)
        self.assertEqual(json.loads(path.read_text()), data)

    def test_export_recovers_index_failure_without_duplicate(self):
        session = self.session()
        with patch("deva_cli.infrastructure.desktop.desktop_exchange.update_index", side_effect=OSError("index failure")):
            with self.assertRaises(OSError):
                exchange_session(self.desktop, session, True)
        restored = Session(self.root, session.id)
        exchange_session(self.desktop, restored, True)
        self.assertEqual(len(self.desktop.chat(session.id)["messages"]), 2)

    def bridge(self):
        script = """
import {startCliBridge} from './apps/cli/integrations/desktop/cli-bridge.ts';
import {getSession,save} from './apps/desktop/src/main/services/chat-store.ts';
const busySessions=new Set();
import {onSessionsChanged,onStepSaved} from './apps/desktop/src/main/services/chat-bus.ts';
let events=0; onSessionsChanged(()=>events++); onStepSaved(()=>events++);
const close=await startCliBridge(id=>busySessions.has(id)); console.log('ready');
process.stdin.on('data', b=>{
 const x=JSON.parse(b.toString());
 if(x.action==='exit'){close(); process.exit(0)}
 if(x.action==='busy') busySessions.add(x.id);
 if(x.action==='idle') busySessions.delete(x.id);
 if(x.action==='append'){getSession(x.id).messages.push({role:'user',content:x.text});save(x.id)}
 console.log(JSON.stringify({session:getSession(x.id),events}));
});
"""
        child = subprocess.Popen([*NODE, script], cwd=ROOT, env=dict(os.environ, DEVA_HOME=str(self.home)),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def cleanup():
            if child.poll() is None:
                child.communicate('{"action":"exit"}\n', timeout=10)
            else:
                child.communicate(timeout=10)
        self.addCleanup(cleanup)
        ready = child.stdout.readline().strip()
        if ready != "ready":
            self.fail(child.communicate(timeout=10)[1])
        return child, LiveDesktop(self.home)

    def command(self, process, **args):
        process.stdin.write(json.dumps(args) + "\n")
        process.stdin.flush()
        return json.loads(process.stdout.readline())

    def test_live_cache_roundtrip_busy_conflict_and_notifications(self):
        process, desktop = self.bridge()
        session = self.session()
        exchange_session(desktop, session)
        cached = self.command(process, action="inspect", id=session.id)
        self.assertEqual(cached["session"]["messages"][-1]["content"], "answer")
        self.assertEqual(cached["events"], 2)
        self.command(process, action="append", id=session.id, text="desktop continuation")
        exchange_session(desktop, session)
        self.assertEqual(session.messages[-1]["content"], "desktop continuation")
        self.command(process, action="busy", id=session.id)
        with self.assertRaisesRegex(RuntimeError, "busy"):
            exchange_session(desktop, session)
        self.command(process, action="idle", id=session.id)
        session.messages.append({"role": "assistant", "content": "cli continuation"})
        session.save()
        exchange_session(desktop, session)
        self.assertEqual(self.command(process, action="inspect", id=session.id)["session"]["messages"][-1]["content"], "cli continuation")
        self.command(process, action="append", id=session.id, text="competing")
        session.messages.append({"role": "user", "content": "competing too"})
        session.save()
        with self.assertRaisesRegex(ValueError, "both changed"):
            exchange_session(desktop, session)

    def test_live_lost_response_retry_is_idempotent_and_config_memory_are_fresh(self):
        process, desktop = self.bridge()
        session = self.session()
        original = desktop.call
        def interrupted(operation, **args):
            result = original(operation, **args)
            if operation == "write":
                raise OSError("lost response")
            return result
        with patch.object(desktop, "call", interrupted):
            with self.assertRaises(OSError):
                exchange_session(desktop, session)
        restored = Session(self.root, session.id)
        exchange_session(desktop, restored)
        self.assertEqual(len(desktop.chat(session.id)["messages"]), 2)
        config = desktop.call("config_snapshot")
        desktop.call("config", revision=config["revision"], patch={"liveTest": True})
        self.assertTrue(desktop.read("config.json")["liveTest"])
        extension = Extensions(desktop, self.root, allow_memory_write=True)
        result = mutate_memory(extension, {"type": "user", "title": "live", "body": "fresh"})
        self.assertTrue(result["ok"])
        self.assertEqual(extension.memories()[0]["body"], "fresh")
        descriptor = json.loads((self.home / ".cli-bridge.json").read_text())
        request = Request(f"http://127.0.0.1:{descriptor['port']}/", data=b'{}')
        with self.assertRaises(HTTPError) as failure:
            urlopen(request, timeout=5)
        self.assertEqual(failure.exception.code, 403)
        failure.exception.close()
        self.assertEqual((self.home / ".cli-bridge.json").stat().st_mode & 0o777, 0o600)

    def test_live_index_failure_does_not_acknowledge_and_retry_repairs_index(self):
        _, desktop = self.bridge()
        session = self.session()
        index = self.home / "data/chats/_index.json"
        index.mkdir()
        with self.assertRaises(RuntimeError):
            exchange_session(desktop, session)
        self.assertIsNotNone(Session(self.root, session.id).export_pending)
        index.rmdir()
        exchange_session(desktop, Session(self.root, session.id))
        self.assertEqual(len(desktop.chat(session.id)["messages"]), 2)
        self.assertEqual(json.loads(index.read_text())[0]["id"], session.id)

    def test_member_graph_roundtrip_keeps_parent_and_independent_history(self):
        from deva_cli.application.members import Members
        from deva_cli.application.subagents import Subagents
        from deva_cli.capabilities.tools import Tools
        class Model:
            def complete(self, *_):
                return {"role": "assistant", "content": "member evidence"}
        for live in (False, True):
            if live:
                _, desktop = self.bridge()
            else:
                desktop = self.desktop
            session = self.session()
            tools = Tools(self.root, lambda *_: True)
            tools.session = session
            children = tools.subagents = Subagents(session, Model(), tools)
            tools.members = Members(session, children, desktop)
            try:
                tools.execute("create_member", '{"name":"API","folder":"server","duty":"API"}', "new")
                tools.execute("member_send", '{"member":"API","task":"check","message":"inspect"}', "send")
                children.deliver(wait=True)
                exchange_session(desktop, session, not live)
                shared = desktop.chat(session.desktop_origin["id"])
                member = shared["members"][0]
                self.assertNotIn("cliSessionId", member)
                child = desktop.chat(member["sessionId"])
                self.assertEqual(child["parentId"], shared["id"])
                self.assertEqual(child["messages"][-1]["content"], "member evidence")
                restored = Session(self.root)
                import_chat(desktop, shared["id"], restored)
                self.assertEqual(restored.members[0]["name"], "API")
                response = tools.execute("member_send", '{"member":"API","task":"recheck","message":"inspect again"}', "second")
                self.assertNotIn("Tool error", response)
                children.deliver(wait=True)
                exchange_session(desktop, session, not live)
                history = desktop.chat(member["sessionId"])["messages"]
                self.assertEqual(len(history), 4)
                self.assertIn("【任务说明】\ninspect again", history[-2]["content"])
            finally:
                children.close()

    def test_cli_live_turn_automatically_publishes_and_resumes_desktop_continuation(self):
        from deva_cli.interfaces.cli import main
        from deva_cli.infrastructure.models.provider import Provider
        process, desktop = self.bridge()
        prompts = []
        def complete(_, messages, specs):
            prompts.append(messages)
            return {"role": "assistant", "content": "CLI result"}
        args = ["--deva-home", str(self.home), "--desktop-live", "--workspace", str(self.root)]
        with patch.dict("os.environ", {}, clear=True), patch.object(Provider, "complete", complete):
            self.assertEqual(main([*args, "first question"]), 0)
            shared = next(desktop.sessions())
            self.command(process, action="append", id=shared["id"], text="desktop addition")
            self.assertEqual(main([*args, "--resume", shared["id"], "continue"]), 0)
        self.assertIn("desktop addition", json.dumps(prompts[-1]))
        self.assertEqual(desktop.chat(shared["id"])["messages"][-1]["content"], "CLI result")
        self.assertEqual(shared["model"], "p:model:variant")

    def test_desktop_subagent_format_roundtrip_and_cli_continuation(self):
        from deva_cli.application.subagents import Subagents
        from deva_cli.capabilities.tools import Tools
        class Model:
            def complete(self, messages, specs):
                return {"role": "assistant", "content": "evidence " + str(len(messages))}
        for live in (False, True):
            if live:
                _, desktop = self.bridge()
            else:
                desktop = self.desktop
            session = self.session()
            tools = Tools(self.root, lambda *_: True, extensions=Extensions(desktop, self.root))
            children = tools.subagents = Subagents(session, Model(), tools)
            try:
                response = tools.execute("run_subagent", '{"prompt":"check","foreground":true}', "launch")
                child_id = next(p.stem for p in session.path.parent.glob("sub-*.json") if json.loads(p.read_text())["subagent"]["parent"] == session.id)
                self.assertIn(child_id, response)
                exchange_session(desktop, session, not live)
                path = self.home / "data/subagents" / session.id / (child_id + ".json")
                saved = json.loads(path.read_text())
                self.assertEqual(saved["sessionId"], session.id)
                self.assertTrue(saved["tools"][0]["inputSchema"])
                # A fresh CLI parent imports the desktop child on demand, using the original child ID.
                original_child = Session(self.root, child_id)
                original_bytes = original_child.path.read_bytes()
                parent = Session(self.root)
                import_chat(desktop, session.id, parent)
                parent.save()
                resumed = tools.subagents = Subagents(parent, Model(), tools)
                try:
                    result = tools.execute("send_to_subagent", json.dumps({"to": child_id, "message": "continue", "foreground": True}), "follow")
                    self.assertNotIn("Tool error", result)
                    exchange_session(desktop, parent, not live)
                    self.assertEqual(len(json.loads(path.read_text())["messages"]), 4)
                    self.assertIn("follow", json.loads(path.read_text())["toolIds"])
                    self.assertEqual(original_child.path.read_bytes(), original_bytes)
                finally:
                    resumed.close()
            finally:
                children.close()

    def test_live_interactive_recovers_after_parent_step_limit_with_background_child(self):
        from deva_cli.interfaces.cli import main
        from deva_cli.infrastructure.models.provider import Provider
        from deva_cli.infrastructure.models.protocols import tool_call
        _, desktop = self.bridge()
        def complete(_, messages, specs):
            if "You are a subagent" in messages[0]["content"]:
                return {"role": "assistant", "content": "child evidence"}
            if any(m.get("content") == "follow up" for m in messages):
                return {"role": "assistant", "content": "recovered parent"}
            return {"role": "assistant", "tool_calls": [tool_call("launch", "run_subagent", '{"prompt":"check"}')]}
        with patch.dict("os.environ", {}, clear=True), patch("sys.stdin.isatty", return_value=True), \
                patch("builtins.input", side_effect=["first task", "follow up", "/exit"]), \
                patch.object(Provider, "complete", complete):
            self.assertEqual(main(["--deva-home", str(self.home), "--desktop-live", "--workspace", str(self.root),
                                   "--max-steps", "1"]), 0)
        shared = next(desktop.sessions())
        self.assertEqual(desktop.chat(shared["id"])["messages"][-1]["content"], "recovered parent")

import json
import unittest

import test_desktop
from deva_cli.core.agent import run_turn
from deva_cli.infrastructure.models.protocols import tool_call
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.application.subagents import Subagents
from deva_cli.capabilities.tools import Tools


class SubagentTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def setup_agent(self, model, approve=lambda *_: True):
        parent = Session(self.root)
        tools = Tools(self.root, approve)
        tools.subagents = Subagents(parent, model, tools, 3)
        return parent, tools

    def test_parent_loop_isolation_nested_tools_and_resume(self):
        seen = []
        class Model:
            def complete(self, messages, specs):
                seen.append((messages, specs))
                responses = [
                    {"role": "assistant", "tool_calls": [tool_call("dispatch", "run_subagent", '{"prompt":"inspect child","foreground":true}')]},
                    {"role": "assistant", "tool_calls": [tool_call("read", "read_file", '{"path":"sample.txt"}')]},
                    {"role": "assistant", "content": "child conclusion"},
                    {"role": "assistant", "content": "parent conclusion"},
                    {"role": "assistant", "content": "followup"},
                ]
                return responses[len(seen) - 1]
        model = Model()
        parent, tools = self.setup_agent(model)
        (self.root / "sample.txt").write_text("child evidence")
        output = []
        run_turn(parent, model, tools, "parent private context", output.append)
        self.assertEqual(output, ["parent conclusion"])
        self.assertNotIn("parent private context", json.dumps(seen[1][0]))
        self.assertIn("child evidence", json.dumps(seen[2][0]))
        self.assertNotIn("run_subagent", [s["function"]["name"] for s in seen[1][1]])
        children = list(parent.path.parent.glob("sub-*.json"))
        self.assertEqual(len(children), 1)
        ident = children[0].stem
        parent = Session(self.root, parent.id)
        tools.subagents = Subagents(parent, model, tools)
        self.assertIn("followup", tools.execute("send_to_subagent", json.dumps({"to": ident, "message": "continue", "foreground": True}), "again"))
        self.assertIn("child evidence", json.dumps(seen[-1][0]))
        self.assertEqual(Session(self.root, ident).messages[-1]["content"], "followup")

    def test_explore_denies_hidden_tools_and_general_inherits_approval(self):
        for agent, expected in (("Explore", "unavailable"), ("General", "Denied")):
            calls = []
            class Model:
                def complete(self, messages, specs):
                    calls.append(messages)
                    if len(calls) == 1:
                        return {"role": "assistant", "tool_calls": [tool_call("w", "write_file", '{"path":"forbidden","content":"x"}')]}
                    return {"role": "assistant", "content": messages[-1]["content"]}
            _, tools = self.setup_agent(Model(), lambda *_: False)
            result = tools.execute("run_subagent", json.dumps({"agent": agent, "prompt": "do work", "foreground": True}), "launch")
            self.assertIn(expected, result)
            self.assertFalse((self.root / "forbidden").exists())

    def test_fork_excludes_pending_parent_calls_and_keeps_prior_context(self):
        calls = []
        class Model:
            def complete(self, messages, specs):
                calls.append(messages)
                return {"role": "assistant", "content": "done"}
        parent, tools = self.setup_agent(Model())
        parent.messages = [{"role": "user", "content": "context to inherit"},
                           {"role": "assistant", "tool_calls": [tool_call("fork", "run_subagent", "{}")]}]
        tools.subagents.system = "parent system snapshot"
        tools.execute("run_subagent", '{"agent":"fork","prompt":"child task","foreground":true}', "fork")
        self.assertIn("context to inherit", json.dumps(calls[0]))
        self.assertNotIn("tool_calls", json.dumps(calls[0]))
        self.assertEqual(calls[0][0]["content"], "parent system snapshot")

    def test_scope_duplicate_and_invalid_foreground_are_rejected(self):
        class Model:
            def complete(self, *_):
                return {"role": "assistant", "content": "done"}
        parent, tools = self.setup_agent(Model())
        tools.execute("run_subagent", '{"prompt":"work","foreground":true}', "id")
        self.assertIn("already created", tools.execute("run_subagent", '{"prompt":"work","foreground":true}', "id"))
        child_id = next(parent.path.parent.glob("sub-*.json")).stem
        _, other = self.setup_agent(Model())
        self.assertIn("does not belong", other.execute("send_to_subagent", json.dumps({"to": child_id, "message": "x"})))
        self.assertIn("boolean", tools.execute("run_subagent", '{"prompt":"work","foreground":"false"}', "bg"))
        self.assertIn("invalid session ID", tools.execute("send_to_subagent", '{"to":"../x","message":"x"}'))

    def test_child_failure_returns_id_and_repaired_history(self):
        class Model:
            def complete(self, *_):
                raise RuntimeError("fixture unavailable")
        parent, tools = self.setup_agent(Model())
        result = tools.execute("run_subagent", '{"prompt":"work","foreground":true}', "id")
        self.assertIn("Subagent incomplete", result)
        child_id = next(parent.path.parent.glob("sub-*.json")).stem
        self.assertIn(child_id, result)
        self.assertEqual(Session(self.root, child_id).messages, [{"role": "user", "content": "work"}])

import json
import unittest

import test_desktop
from deva_cli.core.context import active_history, estimate, prepare_context
from deva_cli.infrastructure.models.protocols import tool_call
from deva_cli.infrastructure.persistence.session import Session


class ContextTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def history(self):
        session = Session(self.root)
        session.messages = [{"role": "user", "content": "old goal " + "x" * 1800},
                            {"role": "assistant", "content": "old reply " + "y" * 1800},
                            {"role": "user", "content": "current user request"}]
        session.save()
        return session

    def model(self, result=None):
        observed = []
        class Model:
            context_budget = 1100
            def complete(self, messages, specs):
                observed.append(messages)
                self_test.assertEqual(specs, [])
                self_test.assertLessEqual(estimate(messages), self.context_budget)
                return result or {"role": "assistant", "content": "Old task and verified evidence; current task remains."}
        self_test = self
        return Model(), observed

    def test_compaction_preserves_disk_history_and_resumes_view(self):
        session = self.history()
        original = json.dumps(session.messages)
        model, calls = self.model()
        with session.turn_lock():
            view = prepare_context(session, model, {"role": "system", "content": "system"}, [])
        self.assertEqual(view[-1], session.messages[-1])
        self.assertIn("⟦deva:compaction⟧", view[1]["content"])
        self.assertEqual(json.dumps(session.messages), original)
        restored = Session(self.root, session.id)
        self.assertEqual(active_history(restored), view[1:])
        self.assertEqual(len(calls), 2)  # Oversized old history is summarized in bounded chunks.

    def test_tool_batch_is_kept_whole_and_current_request_retained(self):
        session = self.history()
        session.messages.extend([
            {"role": "assistant", "tool_calls": [tool_call("old", "list_dir", '{"path":"."}')]},
            {"role": "tool", "tool_call_id": "old", "content": "old evidence"},
            {"role": "assistant", "tool_calls": [tool_call("new", "read_file", '{"path":"a"}')]},
            {"role": "tool", "tool_call_id": "new", "content": "new evidence"}])
        model, _ = self.model()
        with session.turn_lock():
            view = prepare_context(session, model, {"role": "system", "content": "system"}, [])
        self.assertEqual(view[-2:], session.messages[-2:])
        self.assertIn({"role": "user", "content": "current user request"}, view)
        self.assertNotIn('"tool_call_id": "old"', json.dumps(view))

    def test_failed_summary_preserves_history_and_context(self):
        for reply in ({"role": "assistant", "content": ""},
                      {"role": "assistant", "content": "x" * 5000},
                      {"role": "assistant", "tool_calls": [tool_call("x", "run_command", "{}")] } ):
            session = self.history()
            raw = session.path.read_bytes()
            model, _ = self.model(reply)
            with session.turn_lock(), self.assertRaises(RuntimeError):
                prepare_context(session, model, {"role": "system", "content": "system"}, [])
            self.assertEqual(session.path.read_bytes(), raw)
            self.assertIsNone(session.context)

    def test_stale_summary_and_unsplittable_record_are_rejected(self):
        session = self.history()
        model, _ = self.model()
        with session.turn_lock():
            prepare_context(session, model, {"role": "system", "content": "system"}, [])
        session.messages[0]["content"] = "changed"
        with self.assertRaisesRegex(ValueError, "stale"):
            active_history(session)
        session = self.history()
        model.context_budget = 100
        with session.turn_lock(), self.assertRaisesRegex(RuntimeError, "record exceeds"):
            prepare_context(session, model, {"role": "system", "content": "system"}, [])

    def test_manual_compaction_below_budget_preserves_completed_turn(self):
        session = self.history()
        session.messages.append({'role': 'assistant', 'content': 'finished'})
        model, calls = self.model()
        model.context_budget = 10000
        with session.turn_lock():
            view = prepare_context(session, model, {'role': 'system', 'content': 'sys'}, [], force=True)
        self.assertTrue(calls)
        self.assertEqual(view[-1]['content'], 'finished')
        self.assertIn(session.messages[-2], view)
        self.assertEqual(len(session.messages), 4)

    def test_breakdown_counts_fixed_and_mcp_costs(self):
        from deva_cli.core.context import context_breakdown
        specs = [{'function': {'name': 'read_file'}}, {'function': {'name': 'server__tool'}}]
        result = context_breakdown({'role': 'system', 'content': 'instructions'}, specs, self.history().messages)
        self.assertGreater(result['system'], 0)
        self.assertGreater(result['mcpTools'], 0)
        self.assertGreater(result['tools'], 0)
        self.assertGreater(result['messages'], 0)

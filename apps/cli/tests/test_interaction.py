import io
import json
import threading
import unittest
from unittest.mock import patch

import test_cli
from test_cli import call
from deva_cli.core.agent import run_turn
from deva_cli.interfaces.cli import main
from deva_cli.capabilities.interaction import ask, questions
from deva_cli.interfaces.terminal import terminal_ask
from deva_cli.application.members import Members
from deva_cli.infrastructure.models.provider import Provider
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.application.subagents import Subagents


class InteractionTests(unittest.TestCase):
    setUp = test_cli.CliTests.setUp

    def terminal(self, items, inputs):
        with patch('sys.stdin.isatty', return_value=True), patch('sys.stderr', new_callable=io.StringIO), patch('builtins.input', side_effect=inputs):
            return terminal_ask(items)

    def test_choices_free_text_optional_and_retry(self):
        items = [{'question': 'one', 'options': [{'label': 'A'}, {'label': 'B'}]},
                 {'question': 'many', 'multiSelect': True, 'options': [{'label': 'X'}, {'label': 'Y'}]},
                 {'question': 'optional', 'required': False}, {'question': 'free'}]
        self.assertEqual(self.terminal(items, ['', '3', '1,2', '2', '2,1,2', '', 'custom']), ['B', 'Y、X', '', 'custom'])
        self.assertEqual(self.terminal(items[:1], ['/text 123']), ['123'])

    def test_cancel_eof_and_noninteractive_never_approve(self):
        items = [{'question': 'decision'}]
        self.assertIsNone(self.terminal(items, ['/cancel']))
        self.assertIsNone(self.terminal(items, [EOFError]))
        with patch('sys.stdin.isatty', return_value=False), patch('builtins.input') as read:
            self.assertIsNone(terminal_ask(items))
            read.assert_not_called()
        self.assertIn('未取得回答或批准', ask(lambda _: None, json.dumps({'questions': items})))

    def test_schema_rejects_before_reading_input(self):
        for args in ('null', '{}', '{"questions":[]}', '{"questions":[{"question":"x","required":1}]}',
                     '{"questions":[{"question":"x","options":[{"label":2}]}]}'):
            with self.subTest(args=args), self.assertRaises(ValueError):
                questions(args)

    def test_main_loop_persists_answer_and_reaches_model(self):
        class Model:
            def complete(self, messages, specs):
                if messages[-1]['role'] == 'tool':
                    return {'role': 'assistant', 'content': messages[-1]['content']}
                return {'role': 'assistant', 'tool_calls': [call('ask_user', {'questions': [{'question': 'choice'}]})]}
        self.tools.ask_user = lambda items: ['chosen']
        session = Session(self.workspace)
        output = []
        run_turn(session, Model(), self.tools, 'start', output.append)
        self.assertIn('chosen', output[-1])
        self.assertIn('chosen', Session(self.workspace, session.id).messages[-2]['content'])

    def test_cli_yes_with_pipe_does_not_offer_questions(self):
        observed = []
        def complete(provider, messages, specs):
            observed.extend(s['function']['name'] for s in specs)
            return {'role': 'assistant', 'content': 'done'}
        with patch('sys.stdin.isatty', return_value=False), patch.object(Provider, 'complete', complete):
            self.assertEqual(main(['--workspace', str(self.workspace), '--model', 'test', '--yes', 'start']), 0)
        self.assertNotIn('ask_user', observed)

    def test_member_asks_on_parent_thread_while_subagent_cannot(self):
        thread = threading.get_ident()
        received = []
        def answer(items, owner=None):
            received.append((threading.get_ident(), owner))
            return ['member answer']
        class Model:
            def complete(self, messages, specs):
                if messages[-1]['role'] == 'tool':
                    return {'role': 'assistant', 'content': messages[-1]['content']}
                return {'role': 'assistant', 'tool_calls': [call('ask_user', {'questions': [{'question': 'member choice'}]})]}
        parent = Session(self.workspace)
        self.tools.ask_user = answer
        manager = self.tools.subagents = Subagents(parent, Model(), self.tools)
        self.tools.members = Members(parent, manager)
        self.addCleanup(manager.close)
        self.tools.execute('create_member', '{"name":"tester","duty":"tests"}', 'create')
        self.tools.execute('member_send', '{"member":"tester","task":"test","message":"check"}', 'send')
        manager.deliver(wait=True)
        self.assertEqual(received, [(thread, 'tester')])
        self.assertIn('member answer', parent.messages[-1]['content'])
        child = manager.create({'prompt': 'check'}, 'sub')
        self.assertNotIn('ask_user', child.subagent['tools'])

    def test_cancelled_queued_question_does_not_prompt(self):
        from deva_cli.application.jobs import ApprovalRequest, Jobs
        tools = self.tools
        tools.ask_user = lambda *args, **kwargs: self.fail('cancelled question was shown')
        manager = Jobs(Session(self.workspace), object(), tools, 1)
        self.addCleanup(manager.close)
        cancel = threading.Event()
        cancel.set()
        request = ApprovalRequest('ask_user', [{'question': 'old'}], cancel)
        manager.approvals.put(request)
        manager.pump()
        self.assertTrue(request.ready.is_set())
        self.assertIsNone(request.answer)

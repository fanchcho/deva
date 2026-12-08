import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('studio_smoke', Path(__file__).resolve().parents[1] / 'scripts/studio_api_smoke.py')
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


class StudioSmokeTests(unittest.TestCase):
    def test_all_protocol_paths_and_complete_roundtrip(self):
        for adapter in ('openai', 'responses', 'anthropic'):
            with self.subTest(adapter=adapter), patch.object(smoke, 'Provider') as provider:
                def complete(history, tools, delta=None):
                    if delta:
                        delta('STUDIO_'); delta('OK')
                    if tools:
                        return {'role': 'assistant', 'tool_calls': [{'id': 'probe', 'function': {
                            'name': 'echo_probe', 'arguments': '{"token":"STUDIO_TOOL_OK"}'}}]}
                    return {'role': 'assistant', 'content': 'STUDIO_TOOL_OK' if history[-1]['role'] == 'tool' else 'STUDIO_OK'}
                provider.return_value.complete.side_effect = complete
                self.assertEqual(smoke.run_probe('http://localhost/api/ekko-studio/models/v1', 'p/model', 'secret', adapter)['stream'], 'passed')
                expected = 'http://localhost/api/ekko-studio/models' + ('' if adapter == 'anthropic' else '/v1')
                self.assertEqual(provider.call_args.args[0], expected)
                self.assertEqual(provider.return_value.complete.call_count, 4)

    def test_missing_credentials_fail_before_network(self):
        with patch.dict('os.environ', {}, clear=True), patch.object(smoke, 'Provider') as provider, patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(smoke.main([]), 2)
            provider.assert_not_called()

    def test_failure_output_does_not_echo_secrets(self):
        env = {'STUDIO_MODEL_BASE_URL': 'https://studio.example/api/ekko-studio/models/v1',
               'STUDIO_MODEL_ID': 'p/model', 'STUDIO_MODEL_API_KEY': 'private-secret'}
        with patch.dict('os.environ', env, clear=True), patch.object(smoke, 'run_probe', side_effect=RuntimeError('private-secret')), patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(smoke.main([]), 1)
            self.assertNotIn('private-secret', output.getvalue())

    def test_invalid_tool_response_fails(self):
        with patch.object(smoke, 'Provider') as provider:
            def complete(history, tools, delta=None):
                if delta:
                    delta('STUDIO_OK')
                return {'role': 'assistant', 'content': 'STUDIO_OK'}
            provider.return_value.complete.side_effect = complete
            with self.assertRaisesRegex(RuntimeError, 'tool call'):
                smoke.run_probe('http://localhost/v1', 'model', 'key', 'responses')

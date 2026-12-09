"""Explicit, billable Studio Model API smoke test; never part of test discovery."""
import argparse
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deva_cli.infrastructure.models.provider import Provider

TOKEN = 'STUDIO_OK'
TOOL_TOKEN = 'STUDIO_TOOL_OK'
SPEC = {'type': 'function', 'function': {'name': 'echo_probe',
    'description': 'Return the supplied probe token.',
    'parameters': {'type': 'object', 'properties': {'token': {'type': 'string'}},
                   'required': ['token'], 'additionalProperties': False}}}


def run_probe(base, model, key, adapter, timeout=120):
    # Provider appends /v1/messages for Anthropic, but /responses or
    # /chat/completions for the other two protocols.
    endpoint = base[:-3] if adapter == 'anthropic' else base
    provider = Provider(endpoint, model, key, timeout, adapter=adapter, max_output=1024)
    prompt = [{'role': 'user', 'content': 'API integration test. Reply exactly ' + TOKEN + '.'}]
    for streaming in (False, True):
        chunks = []
        result = provider.complete(prompt, [], chunks.append if streaming else None)
        if result.get('content', '').strip() != TOKEN or result.get('tool_calls'):
            raise RuntimeError('unexpected text probe result')
        if streaming and ''.join(chunks).strip() != TOKEN:
            raise RuntimeError('streamed text does not match completed response')
    history = [{'role': 'user', 'content': 'Call echo_probe with token STUDIO_TOOL_OK exactly once. '
                'After receiving the tool result, reply with exactly its text and do not call again.'}]
    result = provider.complete(history, [SPEC])
    calls = result.get('tool_calls') or []
    if len(calls) != 1 or calls[0]['function']['name'] != 'echo_probe':
        raise RuntimeError('model did not produce the required probe tool call')
    call = calls[0]
    if json.loads(call['function']['arguments']) != {'token': TOOL_TOKEN}:
        raise RuntimeError('unexpected probe tool arguments')
    history.extend([result, {'role': 'tool', 'tool_call_id': call['id'], 'content': TOOL_TOKEN}])
    final = provider.complete(history, [])
    if final.get('content', '').strip() != TOOL_TOKEN or final.get('tool_calls'):
        raise RuntimeError('tool result roundtrip failed')
    return {'adapter': adapter, 'text': 'passed', 'stream': 'passed', 'tool_roundtrip': 'passed'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--adapter', choices=('openai', 'responses', 'anthropic', 'all'), default='responses')
    args = parser.parse_args(argv)
    base = os.environ.get('STUDIO_MODEL_BASE_URL', '').rstrip('/')
    model = os.environ.get('STUDIO_MODEL_ID', '')
    key = os.environ.get('STUDIO_MODEL_API_KEY', '')
    parsed = urlsplit(base)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not parsed.path.endswith('/v1') or not model or not key):
        print('Set STUDIO_MODEL_BASE_URL (ending /v1), STUDIO_MODEL_ID and STUDIO_MODEL_API_KEY.', file=sys.stderr)
        return 2
    adapters = ('openai', 'responses', 'anthropic') if args.adapter == 'all' else (args.adapter,)
    failed = False
    for adapter in adapters:
        try:
            print(json.dumps(run_probe(base, model, key, adapter)))
        except Exception as error:
            # Do not print server bodies, credentials, URLs or arbitrary exception text.
            print(json.dumps({'adapter': adapter, 'status': 'failed', 'error_type': type(error).__name__}))
            failed = True
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())

import asyncio
import json
from unittest.mock import Mock

import httpx
import pytest

from scripts.living_office import latency, reasoning


def test_latency_comparison_rejects_lost_stop_and_overlapping_finals():
    phrases = ['Set the month to March.', 'Actually, call it April.', 'Change it back to March.',
               'No, leave it as April.', 'Stop.']
    trace = ''.join(f'0 onset\n1 last sound\n2 final {phrase}\n' for phrase in phrases)
    assert latency.assess(trace).startswith('words and segment order intact')
    assert latency.assess(trace.replace('Stop.', '.')).startswith('reject: incomplete')
    overlap = trace.replace('2 final Change it back to March.\n0 onset', '0 onset\n2 final Change it back to March.')
    assert latency.assess(overlap).startswith('reject: overlapping')


@pytest.mark.parametrize('final, expected', [('March.', ['March']), ('May.', ['March', 'May.'])])
def test_draft_is_reused_only_on_matching_final(final, expected, capsys):
    guard = Mock()
    guard.interrupted.return_value = False
    requests = []

    async def ask(messages):
        assert len(messages) == 2
        requests.append(messages[-1]['content'])
        return requests[-1]

    async def events():
        yield 'quiet'
        yield 'onset'
        yield 'partial March'
        yield 'quiet'
        await asyncio.sleep(0)
        assert requests == ['March'] and not capsys.readouterr().out
        yield 'final ' + final
        yield 'quiet'
        await asyncio.sleep(0)
        yield 'onset'
        yield 'partial Stop'
        yield 'quiet'
        await asyncio.sleep(0)
        yield 'final Stop.'

    assert asyncio.run(reasoning.converse(events(), guard, ask)) == expected[-1:]
    assert requests == expected


@pytest.mark.parametrize('next_event', ['onset', 'final Stop.'])
def test_completed_preview_never_publishes_on_overlap_or_stop(next_event, capsys):
    guard = Mock()
    guard.interrupted.return_value = False

    async def ask(messages):
        return 'March'

    async def events():
        yield 'onset'
        yield 'partial Change it back to March'
        yield 'quiet'
        await asyncio.sleep(0)
        yield next_event

    proof = reasoning.converse(events(), guard, ask)
    if next_event == 'onset':
        with pytest.raises(RuntimeError, match='Ambiguous'):
            asyncio.run(proof)
    else:
        assert asyncio.run(proof) == []
    assert not capsys.readouterr().out


def test_interrupted_reply_cannot_enter_follow_up_context():
    guard = Mock()
    guard.interrupted.return_value = False
    calls = []

    async def ask(messages):
        calls.append(messages)
        if len(calls) == 2:
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                return 'Late result'
        return 'March'

    async def events():
        for phrase in ('March please', 'Change it', 'What was it?', 'Stop!'):
            yield 'onset'
            yield 'final ' + phrase
            await asyncio.sleep(0)

    assert asyncio.run(reasoning.converse(events(), guard, ask)) == ['March', 'March']
    assert [m['content'] for m in calls[2][1:]] == ['March please', 'March', 'What was it?']
    assert guard.acknowledge.call_count == 4


def test_independent_signal_vetoes_reply_before_onset_event():
    guard = Mock()
    guard.interrupted.side_effect = [False, True]

    async def events():
        yield 'onset'
        yield 'final Hello'
        await asyncio.sleep(0)
        yield 'onset'
        yield 'final Stop.'

    async def ask(messages):
        return 'Late result'

    assert asyncio.run(reasoning.converse(events(), guard, ask)) == []


@pytest.mark.parametrize('remote', [True, False])
def test_model_preflight_and_reply_reject_remote_or_tool_use(remote):
    def respond(request):
        if request.url.path == '/api/show':
            return httpx.Response(200, json={'details': {'format': 'gguf'}, 'remote_host': 'cloud' if remote else ''})
        assert not remote
        assert 'tools' not in json.loads(request.content)
        return httpx.Response(200, json={'model': 'local', 'done_reason': 'stop', 'message': {
            'role': 'assistant', 'content': 'March', 'tool_calls': [{'name': 'read'}]}})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url='http://test') as client:
            await reasoning.prepare(client, 'local')
            await reasoning.answer(client, 'local', [{'role': 'user', 'content': 'March please'}])

    with pytest.raises(ValueError, match='installed local' if remote else 'completed text'):
        asyncio.run(exercise())

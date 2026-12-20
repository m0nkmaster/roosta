import asyncio
import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from scripts.living_office import live


@pytest.mark.parametrize('status', [{}, {'cloud': {'disabled': False}}, {'cloud': {'disabled': 'true'}},
                                    {'cloud': {'disabled': True}}])
def test_live_requires_explicit_offline_status(status):
    async def check():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=status))
        async with httpx.AsyncClient(base_url='http://localhost', transport=transport) as client:
            await live.require_offline(client)

    if status.get('cloud', {}).get('disabled') is True:
        asyncio.run(check())
    else:
        with pytest.raises((KeyError, ValueError)):
            asyncio.run(check())


@pytest.mark.parametrize('late', [True, False])
def test_only_presented_pairs_reach_follow_up_even_when_model_ignores_cancel(late, capsys):
    async def scenario():
        reader = asyncio.StreamReader()
        replies = asyncio.Queue()
        started = asyncio.Event()
        writer = Mock(drain=AsyncMock())

        def sent(data):
            number, value = json.loads(data)
            if number:
                replies.put_nowait((number, value))

        writer.write.side_effect = sent

        def emit(event, number, text=''):
            reader.feed_data(json.dumps([event, number, text]).encode() + b'\n')

        async def ask(messages):
            question = messages[-1]['content']
            if question == 'discard me' and late:
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    pass
            if question == 'recall':
                assert [m['content'] for m in messages[1:]] == ['private', 'PRIVATE', 'recall']
            return question.upper()

        task = asyncio.create_task(live.session(reader, writer, ask))
        emit('ask', 1, 'private')
        assert await replies.get() == (1, 'PRIVATE')
        emit('shown', 1)
        emit('ask', 2, 'discard me')
        if late:
            await started.wait()
        else:
            assert await replies.get() == (2, 'DISCARD ME')
        emit('cancel', 2)
        emit('ask', 3, 'recall')
        assert await replies.get() == (3, 'RECALL')
        emit('shown', 3)
        emit('stop', 3)
        history, cancelled = await task
        assert len(history) == 5 and cancelled == [2] and replies.empty()

    asyncio.run(asyncio.wait_for(scenario(), 2))
    report = capsys.readouterr()
    assert 'private' not in (report.out + report.err).lower()


@pytest.mark.parametrize('end', [b'', b'["shown",2,""]\n', b'["execute",1,"anything"]\n'])
def test_capture_loss_or_invalid_message_cancels_pending_request(end):
    async def scenario():
        reader = asyncio.StreamReader()
        cancelled = asyncio.Event()

        async def ask(messages):
            reader.feed_data(end)
            reader.feed_eof()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        reader.feed_data(b'["ask",1,"private"]\n')
        with pytest.raises(ExceptionGroup) as failure:
            await live.session(reader, Mock(drain=AsyncMock()), ask)
        assert isinstance(failure.value.exceptions[0], (RuntimeError, ValueError))
        assert cancelled.is_set()

    asyncio.run(asyncio.wait_for(scenario(), 2))

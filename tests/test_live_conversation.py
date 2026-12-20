import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
import pytest

from scripts.living_office import live, offline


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


@pytest.mark.parametrize('failure', ['replaced', 'cloud', 'lost', None])
def test_disposable_model_guards_every_turn_and_closes_on_exit(monkeypatch, failure):
    async def scenario():
        exited = asyncio.Event()
        supervisor = Mock()
        supervisor.stdout.readline = AsyncMock(return_value=b'123 45678\n')
        supervisor.wait = exited.wait
        supervisor.stdin.close.side_effect = exited.set
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', AsyncMock(return_value=supervisor))
        owner = Mock(side_effect=[True, failure != 'replaced'])
        monkeypatch.setattr(live, 'owns_listener', owner)
        requests = []

        def respond(req):
            assert req.url.host == '127.0.0.1' and req.url.port == 45678
            requests.append(req.url.path)
            if req.url.path == '/api/status':
                return httpx.Response(200, json={'cloud': {'disabled': len(requests) == 1 or failure != 'cloud'}})
            if req.url.path == '/api/show':
                return httpx.Response(200, json={'details': {'format': 'gguf'}})
            assert req.url.path == '/api/chat'
            if not json.loads(req.content)['messages']:
                return httpx.Response(200, json={})
            assert not failure
            return httpx.Response(200, json={'model': 'local', 'done_reason': 'stop',
                                             'message': {'role': 'assistant', 'content': 'ok'}})

        client = httpx.AsyncClient
        monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
        async with live.offline_model('local') as ask:
            if failure == 'lost':
                exited.set()
                await asyncio.Future()
            assert await ask([{'role': 'user', 'content': 'private'}]) == 'ok'
        return requests

    if failure:
        with pytest.raises(ExceptionGroup) as error:
            asyncio.run(asyncio.wait_for(scenario(), 2))
        assert isinstance(error.value.exceptions[0], ValueError if failure == 'cloud' else RuntimeError)
    else:
        assert asyncio.run(scenario()) == ['/api/status', '/api/show', '/api/chat', '/api/status', '/api/chat']
    asyncio.create_subprocess_exec.return_value.stdin.close.assert_called_once()


def test_offline_server_uses_disposable_home_and_reaps_group_on_eof(tmp_path, monkeypatch):
    user = tmp_path / 'user'
    models = user / '.ollama/models'
    models.mkdir(parents=True)
    monkeypatch.setattr(offline.Path, 'home', lambda: user)
    launch = MagicMock()
    launch.return_value.__enter__.return_value = Mock(pid=123, poll=Mock(return_value=None))
    monkeypatch.setattr(offline.subprocess, 'Popen', launch)
    monkeypatch.setattr(offline.select, 'select', lambda *args: ([0], [], []))
    monkeypatch.setattr(offline.os, 'killpg', Mock())
    monkeypatch.setattr(offline.socket, 'socket', MagicMock())
    offline.socket.socket.return_value.__enter__.return_value.getsockname.return_value = ('127.0.0.1', 54321)
    offline.serve(tmp_path)
    args = launch.call_args.args[0]
    opts = launch.call_args.kwargs
    assert args[0] == '/usr/bin/sandbox-exec' and offline.PROFILE in args
    assert opts['env'] == {'HOME': str(tmp_path), 'TMPDIR': str(tmp_path), 'PATH': '/usr/bin:/bin',
                           'OLLAMA_HOST': '127.0.0.1:54321', 'OLLAMA_MODELS': str(models),
                           'OLLAMA_NO_CLOUD': '1', 'OLLAMA_NOPRUNE': '1'}
    assert opts['start_new_session'] and opts['stderr'] == opts['stdout'] == offline.subprocess.DEVNULL
    offline.os.killpg.assert_called_once_with(123, offline.signal.SIGKILL)


def test_audio_error_is_reported_after_capture_and_model_exit(monkeypatch):
    events = []

    @asynccontextmanager
    async def model(_):
        yield AsyncMock()
        events.append('model closed')

    async def wait():
        events.append('capture exited')
        return 23

    def report(args, **kwargs):
        assert args == ['verified-helper', '--audio-error', '23']
        events.append('report')

    monkeypatch.setattr(live, 'offline_model', model)
    monkeypatch.setattr(live, 'verify_bundle', lambda _: 'verified-helper')
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', AsyncMock(return_value=Mock(wait=wait, returncode=23)))
    monkeypatch.setattr(asyncio, 'open_connection', AsyncMock(return_value=(Mock(), Mock())))
    monkeypatch.setattr(live, 'session', AsyncMock(return_value=([], [])))
    monkeypatch.setattr(live.subprocess, 'run', report)
    with pytest.raises(RuntimeError, match='Microphone input failed'):
        asyncio.run(live.run('local', microphone=True, speak=True))
    assert events == ['capture exited', 'model closed', 'report']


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

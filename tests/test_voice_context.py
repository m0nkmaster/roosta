import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from roosta import app, profile
from scripts.living_office import live
from test_chat_context import router_at


ITEM = 'chat:123456789abc'
OTHER = 'chat:abcdef123456'
URL = '/api/voice/context'


@pytest.fixture
def router(tmp_path, monkeypatch):
    router = router_at(tmp_path)
    monkeypatch.setattr(app, 'chat_router', router)
    monkeypatch.setattr(app, 'shutting_down', False)
    monkeypatch.setattr(profile, 'load', lambda path: profile.Profile(
        assistant_name='Sky', short_name='Lee', tone='Friendly', role='private role'))
    for item, fact in [(ITEM, 'picnic at the lake'), (OTHER, 'private appointment')]:
        router._topics.begin(item, {'title': 'private title', 'project_ref': 'projects/shared'}, 'session')
        router._topics.finish(item, 'private summary')
        router._persistent_history.append(item, 'user', fact, [{'id': 'a' * 12, 'name': 'private.pdf',
                                                               'size': 20, 'image': False}])
        router._persistent_history.append(item, 'assistant', 'Agreed.')
    return router


def local():
    return TestClient(app.app, base_url='http://localhost', client=('127.0.0.1', 1234))


def test_voice_continues_exactly_one_chat_without_admitting_a_turn(router, tmp_path, monkeypatch):
    files = {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    requests = []
    client = httpx.AsyncClient

    async def observe(request):
        requests.append((request.url.path, json.loads(request.content)))

    def board(**kwargs):
        assert kwargs['trust_env'] is False
        return client(**kwargs, transport=httpx.ASGITransport(app=app.app), event_hooks={'request': [observe]})

    monkeypatch.setattr(httpx, 'AsyncClient', board)
    model = AsyncMock(return_value='The lake.')
    messages = [{'role': 'system', 'content': live.SYSTEM}, {'role': 'user', 'content': 'Where was it?'}]

    async def exercise():
        snapshot = await live.chat_snapshot(ITEM)
        answer = live.continue_chat(snapshot, model)
        assert await answer(messages) == 'The lake.'
        assert requests == [(URL, {'item_id': ITEM})] * 3

    asyncio.run(exercise())
    system, background, question = model.await_args.args[0]
    assert question == messages[-1] and background['role'] == 'user'
    assert json.loads(background['content']) == {'assistant': 'Sky', 'user': 'Lee', 'tone': 'Friendly',
                                                  'recent': 'user: picnic at the lake\nassistant: Agreed.'}
    assert 'lake' not in system['content'] and 'private' not in str(model.await_args)
    assert not router.active_items() and not router._origins
    assert files == {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}


def test_voice_respects_context_resets_and_bounds(router):
    client = local()
    body = {'item_id': ITEM}
    preview = router.reset_context(ITEM, 'preview', None, '')
    router.reset_context(ITEM, 'summary', preview['revision'], 'private handoff')
    assert client.post(URL, json=body).status_code == 404
    for i in range(3):
        router._persistent_history.append(ITEM, 'user', f'question {i}')
        router._persistent_history.append(ITEM, 'assistant', 'x' * 400 + 'private suffix')
    response = client.post(URL, json=body)
    assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
    assert 'private' not in response.text and 'lake' not in response.text and 'question 0' not in response.text
    assert response.json()['recent'].count('x') == 800


def test_block_remote_busy_unknown_and_malformed_context(router):
    client = local()
    body = {'item_id': ITEM}
    remote = TestClient(app.app, client=('192.0.2.5', 1234))
    assert remote.post(URL, json=body).status_code == 403
    assert client.post(URL, json=body, headers={'Origin': 'https://other.invalid'}).status_code == 403
    assert client.post(URL, json={**body, 'message': 'send'}).status_code == 400
    for item in ('worker:research', 'projects/shared', 'doc:notes.md', 'chat:../foo'):
        assert client.post(URL, json={'item_id': item}).status_code == 400
    assert client.post(URL, json={'item_id': 'chat:ffffffffffff'}).status_code == 404
    router._paused['approval'] = {'item_id': ITEM}
    assert client.post(URL, json=body).status_code == 409
    router._paused.clear()
    topics = router._topics.read()
    topics[ITEM]['boundaries'] = [{'end': 2}, {'end': 0}]
    router._topics.write(topics)
    assert client.post(URL, json=body).status_code == 503


def test_voice_rejects_control_text_and_unfinished_turns(router):
    client = local()
    body = {'item_id': ITEM}
    router._persistent_history.append(ITEM, 'user', 'unfinished')
    assert client.post(URL, json=body).status_code == 409
    router._persistent_history.append(ITEM, 'assistant', '<<<PAUSE>>> {"action": "private"}')
    response = client.post(URL, json=body)
    assert response.status_code == 409 and 'private' not in response.text


@pytest.mark.parametrize('name', ['topics.json', 'PROFILE.md'])
def test_voice_rejects_linked_context_files(router, tmp_path, name):
    target = tmp_path / name
    if target.exists():
        target.unlink()
    target.symlink_to(tmp_path / 'history.json')
    assert local().post(URL, json={'item_id': ITEM}).status_code == 503


@pytest.mark.parametrize('when', ['before', 'during'])
def test_changed_chat_blocks_stale_answer(when, router, monkeypatch):
    snapshot = router.voice_context(ITEM)
    model = AsyncMock(return_value='stale')
    changed = dict(snapshot, segment=1)
    monkeypatch.setattr(live, 'chat_snapshot', AsyncMock(side_effect=[changed] if when == 'before' else [snapshot, changed]))
    with pytest.raises(RuntimeError, match='changed'):
        asyncio.run(live.continue_chat(snapshot, model)([{'role': 'system', 'content': live.SYSTEM}]))
    assert model.await_count == (when == 'during')


def test_generated_proof_never_reads_an_office(monkeypatch):
    read = AsyncMock()
    monkeypatch.setattr(live, 'chat_snapshot', read)
    with pytest.raises(ValueError):
        asyncio.run(live.run('local', False, True, ITEM))
    read.assert_not_awaited()

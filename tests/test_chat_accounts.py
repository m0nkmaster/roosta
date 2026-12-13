import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from roosta import ai_backend, ai_connections, app, chat


OLD_SESSION = "11111111-1111-4111-8111-111111111111"
NEW_SESSION = "22222222-2222-4222-8222-222222222222"
MISSING_ACCOUNT = "d" * 32


@pytest.fixture
def chat_accounts(tmp_path, monkeypatch):
    default = {"id": "a" * 32, "provider": "openai", "connected": True, "label": "Work"}
    data = {"default": default["id"], "connections": [default]}
    monkeypatch.setattr(ai_connections, "_read_settings", lambda: data)
    monkeypatch.setattr(ai_connections, "CONNECTIONS_DIR", tmp_path)
    monkeypatch.setattr(ai_connections, "default_model", lambda *args, **kwargs: "work-model")
    new = AsyncMock(return_value=NEW_SESSION)
    run = Mock()
    run.parse.return_value = {"kind": "text", "text": "All set."}
    prepare = Mock(return_value=run)
    prompts = []

    async def stream(run, prompt):
        prompts.append(prompt)
        yield "reply"

    monkeypatch.setattr(ai_backend, "new_session", new)
    monkeypatch.setattr(ai_backend, "prepare", prepare)
    monkeypatch.setattr(ai_backend, "stream", stream)
    return data, new, prepare, prompts


def test_inline_chat_choice_is_atomic_and_scoped(tmp_path, monkeypatch, chat_accounts):
    data, new, prepare, prompts = chat_accounts
    work = data['default']
    other = 'b' * 32
    data['connections'].append(dict(data['connections'][0], id=other, provider='openrouter'))
    data['model_choice'] = {'provider': 'openai', 'model': 'work-model', 'effort': 'high'}
    path = tmp_path / 'sessions.json'
    sessions = chat.SessionMap(path)
    history = chat.ConversationHistoryStore(tmp_path / 'history.json')
    router = chat.ChatRouter(sessions, str(tmp_path), persistent_history=history)
    monkeypatch.setattr(app, 'chat_router', router)
    monkeypatch.setattr(app, 'validate_model', AsyncMock())
    monkeypatch.setattr(app, 'model_efforts', AsyncMock(return_value=['low', 'high']))
    item = 'chat:123456789abc'

    def save(connection, model, effort, **kwargs):
        body = dict(item_id=item, previous=sessions.choice(item), connection=connection, model=model, effort=effort)
        return asyncio.run(app.api_ai_set_chat_choice({**body, **kwargs})).status_code

    assert save(work, 'fast-model', 'low') == 200
    assert not history.read(item) and not sessions.get(item)
    sessions.set(item, OLD_SESSION)
    assert save(work, 'fast-model', '') == 200
    restored = chat.SessionMap(path)
    assert restored.get(item) == OLD_SESSION
    assert restored.run_options(item, 'openai') == {'model': 'fast-model', 'effort': ''}
    assert save(work, '', '') == 200
    assert sessions.run_options(item, 'openai') == {'model': 'work-model'}
    before = path.read_bytes()
    assert save(other, 'other-model', 'unknown') == 400
    assert save(other, '', '', previous={}) == 409
    router._paused['approval'] = {'item_id': item}
    assert save(other, '', '') == 409
    router._paused.clear()
    assert before == path.read_bytes()
    history.append(item, 'user', 'Retain this context')
    assert save(other, 'other-model', 'low') == 200
    assert not sessions.get(item) and data['default'] == work

    async def turn():
        return [event async for event in router.run_turn(item, {'id': item}, 'Continue')]
    assert asyncio.run(turn())[-1]['kind'] == 'reply_end'
    new.assert_awaited_once_with(other, str(tmp_path))
    prepare.assert_called_once_with(other, str(tmp_path), session_id=NEW_SESSION, model='other-model', effort='low')
    assert 'Retain this context' in prompts[0]
    data['connections'].pop()
    error, = asyncio.run(turn())
    assert 'removed' in error['payload']['reason'] and prepare.call_count == 1


def test_chat_choice_rechecks_busy_after_catalogue_lookup(tmp_path, monkeypatch, chat_accounts):
    sessions = chat.SessionMap(tmp_path / 'sessions.json')
    router = chat.ChatRouter(sessions, str(tmp_path))
    monkeypatch.setattr(app, 'chat_router', router)
    async def validate(*args):
        router._message_queues['item'] = [object()]
    monkeypatch.setattr(app, 'validate_model', validate)
    response = asyncio.run(app.api_ai_set_chat_choice(dict(item_id='item', previous=sessions.choice('item'),
                           connection=chat_accounts[0]['default'], model='model', effort='')))
    assert response.status_code == 409 and not sessions.has_item('item')


def test_recent_models_follow_saved_picks_and_dispatched_chats(tmp_path, monkeypatch, chat_accounts):
    data, _, prepare, _ = chat_accounts
    work, other = data['default'], 'b' * 32
    data['connections'].append(dict(data['connections'][0], id=other, provider='anthropic'))
    path = tmp_path / 'sessions.json'
    router = chat.ChatRouter(chat.SessionMap(path), str(tmp_path))
    monkeypatch.setattr(app, 'chat_router', router)
    monkeypatch.setattr(app, 'validate_model', AsyncMock())

    async def exercise():
        for connection, model in [(work, 'two'), (work, 'one'), (work, 'two'), (other, 'opus@low')]:
            response = await app.api_ai_set_chat_choice(dict(
                item_id='picker', previous=router.sessions.choice('picker'), connection=connection, model=model, effort=''))
            assert response.status_code == 200
        assert router.sessions.recent_models(work) == ['two', 'one']
        prepare.return_value.model = 'work-model'

        async def stream(run, prompt):
            run.on_dispatch()
            yield 'reply'

        monkeypatch.setattr(ai_backend, 'stream', stream)
        assert [event async for event in router.run_turn('another-chat', {}, 'Hello')][-1]['kind'] == 'reply_end'
        response = await app.api_ai_chat_choice('another-chat')
        assert json.loads(response.body)['recent_models'] == ['work-model', 'two', 'one']
        response = await app.api_ai_chat_choice('picker')
        assert json.loads(response.body)['recent_models'] == ['opus']

    asyncio.run(exercise())
    assert chat.SessionMap(path).recent_models(work) == ['work-model', 'two', 'one']


@pytest.mark.parametrize("binding", [None, OLD_SESSION, "legacy:cursor", "", "default", MISSING_ACCOUNT])
def test_turn_recovers_missing_account_and_retains_context(tmp_path, monkeypatch, chat_accounts, binding):
    data, new, prepare, prompts = chat_accounts
    item = "chat:123456789abc"
    path = tmp_path / "sessions.json"
    record = {"session_id": OLD_SESSION, "connection": binding, "model": "old-model"}
    if binding == OLD_SESSION:
        record = OLD_SESSION
    path.write_text(json.dumps({item: record} if binding is not None else {}))
    topics = chat.TopicStore(tmp_path / "topics.json")
    topics.begin(item, {"title": "Launch"}, OLD_SESSION)
    topics.finish(item, "Retained launch plan" if binding else None)
    history = chat.ConversationHistoryStore(tmp_path / "history.json")
    history.append(item, "user", "Focus on the November launch")
    original = history.read(item)
    router = chat.ChatRouter(chat.SessionMap(path), str(tmp_path), topic_store=topics, persistent_history=history)
    monkeypatch.setattr(app, "chat_router", router)
    monkeypatch.setattr(app, "setup_item", lambda _: None)
    router.reset_context(item, "preview", None, "")
    router._sessions.selected(item)
    account = data["default"]

    async def send():
        response = await app.api_board_chat({"item_id": item, "message": "Continue"})
        events = [json.loads(line.removeprefix("data: ")) async for line in response.body_iterator]
        assert "reply_end" in [event["kind"] for event in events]

    asyncio.run(send())
    new.assert_awaited_once_with(account, str(tmp_path))
    prepare.assert_called_once_with(account, str(tmp_path), session_id=NEW_SESSION, model="work-model")
    assert ("Retained launch plan" if binding else "Focus on the November launch") in prompts[0]
    assert history.read(item)[:1] == original
    restored = chat.SessionMap(path)
    assert restored.selected(item) == account and restored.get(item) == NEW_SESSION
    assert restored.model(item) == ""
    assert topics.get(item)["session_id"] == NEW_SESSION

    data["default"] = ""
    monkeypatch.setattr(app, "chat_router", chat.ChatRouter(restored, str(tmp_path), topic_store=topics,
                                                           persistent_history=history))
    asyncio.run(send())
    new.assert_awaited_once()
    assert prepare.call_args.args[0] == account
    assert prepare.call_args.kwargs["session_id"] == NEW_SESSION


@pytest.mark.parametrize("condition,reason", [
    ("no default", "Settings"), ("deleted default", "Settings"), ("disconnected default", "Settings"),
    ("disconnected pin", "reconnect"), ("pending approval", "approval"), ("sender in flight", "approval"),
])
def test_unavailable_recovery_preserves_state(tmp_path, chat_accounts, condition, reason):
    data, new, prepare, prompts = chat_accounts
    path = tmp_path / "sessions.json"
    path.write_text(json.dumps({"item": {"session_id": OLD_SESSION, "connection": MISSING_ACCOUNT, "model": "old"}}))
    topics = chat.TopicStore(tmp_path / "topics.json")
    topics.begin("item", {"title": "Launch"}, OLD_SESSION)
    history = chat.ConversationHistoryStore(tmp_path / "history.json")
    history.append("item", "user", "Original")
    router = chat.ChatRouter(chat.SessionMap(path), str(tmp_path), topic_store=topics, persistent_history=history)
    if condition == "no default":
        data["default"] = ""
    elif condition == "deleted default":
        data["default"] = "f" * 32
    elif condition == "disconnected default":
        data["connections"][0]["connected"] = False
    elif condition == "disconnected pin":
        data["connections"].append({**data["connections"][0], "id": MISSING_ACCOUNT, "connected": False})
    elif condition == "pending approval":
        router._paused["draft"] = {"connection": MISSING_ACCOUNT, "item_id": "item"}
    else:
        router._sending[object()] = "item"
    paths = (path, topics.path, history._path)
    original = [p.read_bytes() for p in paths]

    async def turn():
        return [e async for e in router.run_turn("item", {}, "Continue")]

    error, = asyncio.run(turn())
    assert error["kind"] == "error" and reason in error["payload"]["reason"]
    assert [p.read_bytes() for p in paths] == original
    new.assert_not_called()
    prepare.assert_not_called()
    assert not prompts


def test_auth_failure_on_existing_pin_never_dispatches_to_default(tmp_path, chat_accounts):
    data, new, prepare, prompts = chat_accounts
    pin = {**data["connections"][0], "id": "b" * 32}
    data["connections"].append(pin)
    path = tmp_path / "sessions.json"
    path.write_text(json.dumps({"item": {"connection": pin["id"], "session_id": OLD_SESSION, "model": "pinned"}}))
    before = path.read_bytes()
    router = chat.ChatRouter(chat.SessionMap(path), str(tmp_path))
    prepare.side_effect = ValueError("Sign in again in Settings.")

    async def turn():
        return [e async for e in router.run_turn("item", {}, "Continue")]

    error, = asyncio.run(turn())
    assert error["payload"]["reason"] == "Sign in again in Settings."
    prepare.assert_called_once_with(pin["id"], str(tmp_path), session_id=OLD_SESSION, model="pinned")
    new.assert_not_called()
    assert not prompts and path.read_bytes() == before


def test_tokenless_invocation_http_acceptance_waits_for_dispatch(tmp_path, monkeypatch, chat_accounts):
    from httpx import ASGITransport, AsyncClient
    from test_chat_context import router_at

    data, new, prepare, _ = chat_accounts
    router = router_at(tmp_path)
    monkeypatch.setattr(app, "chat_router", router)
    monkeypatch.setattr(app, "setup_item", lambda board: None)
    monkeypatch.setattr(app.commands, "invocation", lambda *args: {
        "invoked_skill": {"name": "research", "path": "research/SKILL.md"}, "voice": "Research"})
    item = "chat:123456789abc"
    body = {"item_id": item, "message": "Read the notes", "invocation": {"skill_id": "research"}}

    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=app.app), base_url="http://localhost") as client:
            data["connections"][0]["connected"] = False
            rejected = await client.post("/api/board/chat", json=body)
            assert rejected.status_code == 503 and rejected.json()["error"]
            assert not router.conversation_history(item)
            new.assert_not_called()

            data["connections"][0]["connected"] = True
            new.side_effect = ValueError("Session unavailable")
            rejected = await client.post("/api/board/chat", json=body)
            assert rejected.status_code == 503 and rejected.json() == {"error": "Session unavailable"}
            assert [entry["text"] for entry in router.conversation_history(item)] == ["Read the notes"]

            new.side_effect = None

            async def fail_before_dispatch(run, prompt):
                run.backend = "pi"
                run.prompt_dispatched = False
                yield "handshake"
                raise OSError("Handshake failed")

            with monkeypatch.context() as patch:
                patch.setattr(ai_backend, "stream", fail_before_dispatch)
                rejected = await client.post("/api/board/chat", json=body)
                assert rejected.status_code == 503 and rejected.json() == {"error": "Handshake failed"}
            prepare.return_value.backend = "cursor"
            accepted = await client.post("/api/board/chat", json=body)
            assert accepted.status_code == 200 and "All set." in accepted.text
            assert all("invocation_receipt" not in entry for entry in router.conversation_history(item))

    asyncio.run(scenario())

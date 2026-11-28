import asyncio
from dataclasses import asdict
import json
import time
from unittest.mock import AsyncMock, Mock

import pytest

from roosta import app, chat, cli, paths, telegram as tg
from roosta.chat_items import chat_list


def incoming(uid, text="hello"):
    return {"update_id": uid, "message": {"date": int(time.time()), "text": text,
            "from": {"id": 42, "is_bot": False}, "chat": {"id": 42, "type": "private"}}}


@pytest.fixture
def binding(tmp_path, monkeypatch):
    store = Mock()
    store.get_password.return_value = "123:fixture"
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: store)
    state = tg.State(42, 1)
    paths.write_json(tmp_path / tg.STATE, asdict(state))
    return state, store


def test_cli_binding_secret_and_runner_lock(tmp_path, monkeypatch, capsys):
    (tmp_path / ".roosta").mkdir()
    keyring = Mock()
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: keyring)
    monkeypatch.setattr(tg.getpass, "getpass", lambda _: "123:fixture")
    def run(action, *args):
        return cli.main(["telegram", action, "--workspace", str(tmp_path), *args])

    assert run("configure", "--user-id", "-1") == 1
    assert run("configure", "--user-id", "42") == 0
    key = tg.account(tmp_path, 42)
    keyring.set_password.assert_called_once_with(tg.SERVICE, key, "123:fixture")
    path = tmp_path / tg.STATE
    assert "fixture" not in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert run("status") == 0
    assert run("configure", "--user-id", "43") == 1
    with tg.skills.ownership_lock(tmp_path, "skill-runner", wait=False):
        assert run("disconnect") == 1
    assert path.exists() and run("disconnect") == 0
    assert not path.exists() and run("status") == 0
    keyring.delete_password.assert_called_once_with(tg.SERVICE, key)
    output = capsys.readouterr().out
    assert "configured for user 42" in output and "fixture" not in output


def test_unconfigured_and_unsafe_state_start_no_task(tmp_path, monkeypatch):
    keyring = Mock()
    monkeypatch.setattr(tg.ai_connections, "_keyring", keyring)
    path = tmp_path / tg.STATE
    assert asyncio.run(tg.start(tmp_path, None, None)) is None
    assert list(tmp_path.iterdir()) == []
    path.parent.mkdir(parents=True)
    path.write_text('{"user": true, "since": 0}')
    assert asyncio.run(tg.start(tmp_path, None, None)) is None
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    assert asyncio.run(tg.start(tmp_path, None, None)) is None
    keyring.assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("from", {"id": 41, "is_bot": False}), ("from", {"id": 42}),
    ("from", {"id": 42, "is_bot": True}), ("from", {"id": 42.0, "is_bot": False}),
    ("chat", {"id": -42, "type": "group"}), ("chat", {"id": 42, "type": "supergroup"}),
    ("chat", {"id": 41, "type": "private"}), ("sender_chat", {}), ("via_bot", {}),
    ("edit_date", 10), ("date", 1),
])
def test_private_auth_fails_closed(tmp_path, field, value):
    update = incoming(1)
    update["message"][field] = value
    send = AsyncMock()
    asyncio.run(tg.process(update, tg.State(42, 1), tmp_path, None, None, send))
    send.assert_not_awaited()


def test_commands_media_edits_and_chunks(tmp_path):
    state = tg.State(42, 1)
    api = AsyncMock()
    async def run():
        for text in ("/start", "/help", "/approve"):
            await tg.process(incoming(1, text), state, tmp_path, None, None, api)
        update = incoming(2)
        del update["message"]["text"]
        update["message"]["document"] = {"file_id": "never-download"}
        await tg.process(update, state, tmp_path, None, None, api)
        await tg.process({"update_id": 3, "edited_message": incoming(3)["message"]},
                         state, tmp_path, None, None, api)
    asyncio.run(run())
    assert [c.args[1]["text"] for c in api.await_args_list] == [
        tg.HELP, tg.HELP, "Unknown command. " + tg.HELP, "Send plain text. Roosta does not download Telegram media."]
    assert all(c.args[0] == "sendMessage" for c in api.await_args_list)
    message = "a" * 4095 + "🚀" * 2049 + "<&>"
    parts = list(tg.chunks(message))
    assert parts == ["a" * 4095, "🚀" * 2048, "🚀<&>"]


def test_lifespan_uses_desktop_router_and_approval(tmp_path, binding, monkeypatch):
    history = chat.ConversationHistoryStore(tmp_path / "history.json")
    router = chat.ChatRouter(chat.SessionMap(tmp_path / "sessions"), str(tmp_path), persistent_history=history)
    starts = []
    async def turn(item_id, item, message, run_id):
        assert item["persistent"] and item_id == item["id"]
        starts.append((item_id, message))
        history.append(item_id, "user", message)
        yield {"kind": "progress", "label": "internal tool"}
        yield {"kind": "text", "text": "<b>draft</b>"}
        yield {"kind": "text", "text": '<<<PAUSE>>>{"summary":"internal action"}'}
        router._paused[run_id] = {"item_id": item_id, "action": {"summary": "approve in app"}}
        yield {"kind": "pause", "payload": {"instruction": "internal action"}}
    monkeypatch.setattr(router, "run_turn", turn)
    monkeypatch.setattr(paths, "WORKSPACE", tmp_path)
    monkeypatch.setattr(app, "chat_router", router)
    monkeypatch.setattr(app, "CHAT_HISTORY_FILE", tmp_path / "history.json")
    monkeypatch.setattr(app.skills, "migrate", lambda *_: [])
    monkeypatch.setattr(app, "prune_cursor_session_stores", Mock())
    monkeypatch.setattr(app.activity, "compact", Mock())
    monkeypatch.setattr(app.ai_connections, "offer_system", AsyncMock())
    monkeypatch.setattr(app.runner, "start", Mock())
    monkeypatch.setattr(app.runner, "stop", AsyncMock())
    monkeypatch.setattr(app.ai_backend, "stop_all", AsyncMock())
    sent = []
    async def run():
        idle = asyncio.Event()
        async def api(token, method, data):
            if method == "getUpdates":
                if data["offset"] == 0:
                    return [incoming(1, "/new"), incoming(2), incoming(3, "approve"), incoming(4, "/new")]
                assert data["offset"] == 5
                idle.set()
                await asyncio.Future()
            sent.append(data)
        monkeypatch.setattr(tg, "call", api)
        async with app.lifespan(app.app):
            await asyncio.wait_for(idle.wait(), 2)
            poller = next(t for t in asyncio.all_tasks() if t.get_name() == "telegram")
        assert poller.cancelled()
    asyncio.run(run())
    item, message = starts[0]
    assert len(starts) == 1 and message == "hello" and item in router.pending_approvals()
    assert all(set(d) == {"chat_id", "text", "link_preview_options"} and d["chat_id"] == 42
               and d["link_preview_options"] == {"is_disabled": True} for d in sent)
    assert [d["text"] for d in sent] == [
        tg.NEW_CHAT, f"<b>draft</b>\n\nReview the pending action in Roosta. Open /assistant?item={item} on your Roosta server.",
        f"Review the pending action in Roosta. Open /assistant?item={item} on your Roosta server.", tg.NEW_CHAT]
    current = tg.State.load(tmp_path / tg.STATE)
    assert current.item != item
    assert {row["id"] for row in chat_list(history.read_all(), {})} == {item, current.item}


def test_checkpoint_survives_failed_delivery_and_restart(tmp_path, binding, monkeypatch):
    state, _ = binding
    path = tmp_path / tg.STATE
    turns = []
    async def reply(router, item, text):
        saved = tg.State.load(path)
        assert saved.item == item and saved.offset == int(text) + 1
        turns.append((item, text))
        return text
    monkeypatch.setattr(tg, "reply", reply)
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    async def run():
        offsets = []
        async def failed(method, data):
            if method == "sendMessage":
                raise OSError("ambiguous delivery")
            offsets.append(data["offset"])
            if len(offsets) == 1:
                return [incoming(5, "5")]
            raise tg.BotError(401)
        await tg.poll(tmp_path, state, None, None, failed)
        assert offsets == [0, 6]
        async def restarted(method, data):
            if method == "getUpdates":
                if data["offset"] == 6:
                    return [incoming(5, "5"), incoming(6, "6"), incoming(6, "6")]
                raise tg.BotError(401)
        await tg.poll(tmp_path, tg.State.load(path), None, None, restarted)
    asyncio.run(run())
    sleep.assert_awaited_once_with(1)
    assert [text for _, text in turns] == ["5", "6"] and turns[0][0] == turns[1][0]


def test_failed_checkpoint_never_dispatches_and_poll_backoff(tmp_path, binding, monkeypatch, caplog):
    state, _ = binding
    flaky = AsyncMock(side_effect=[OSError("/bot123:fixture/getUpdates"), tg.BotError(429, 5),
                                   [incoming(5)], tg.BotError(404)])
    process = AsyncMock()
    monkeypatch.setattr(tg, "process", process)
    monkeypatch.setattr(paths, "write_json", Mock(side_effect=OSError()))
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    asyncio.run(tg.poll(tmp_path, state, None, None, flaky))
    process.assert_not_awaited()
    assert [c.args for c in sleep.await_args_list] == [(1,), (5,), (10,)]
    assert all(c.args[1]["offset"] == 0 for c in flaky.await_args_list)
    assert tg.State.load(tmp_path / tg.STATE).offset == 0
    assert "authentication failed" in caplog.text and "fixture" not in caplog.text


def test_error_hides_partial_text_and_diagnostics():
    async def run():
        router = Mock()
        router.active_items.return_value = []
        router.approval_in_progress.return_value = False
        queue = asyncio.Queue()
        router.start_turn.return_value.events = queue
        queue.put_nowait({"kind": "text", "text": "partial"})
        queue.put_nowait({"kind": "error", "payload": {"reason": "sensitive diagnostic"}})
        result = await tg.reply(router, "chat:123456789abc", "hello")
        assert "Check the chat" in result and "partial" not in result and "sensitive" not in result
    asyncio.run(run())


def test_server_shutdown_stops_inflight_telegram_turn(tmp_path):
    router = chat.ChatRouter(chat.SessionMap(tmp_path / "sessions"), str(tmp_path))
    async def run():
        running = asyncio.Event()
        stopped = asyncio.Event()
        async def turn(*args):
            running.set()
            try:
                yield {"kind": "progress", "label": "working"}
                await asyncio.Future()
            finally:
                stopped.set()
        router.run_turn = turn
        delivery = asyncio.create_task(tg.reply(router, "chat:123456789abc", "hello"))
        await asyncio.wait_for(running.wait(), 1)
        delivery.cancel()
        with pytest.raises(asyncio.CancelledError):
            await delivery
        assert stopped.is_set() and router.active_items() == []
    asyncio.run(run())


def test_restart_after_claim_before_turn_does_not_replay(tmp_path, binding, monkeypatch):
    state, _ = binding
    process = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(tg, "process", process)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tg.poll(tmp_path, state, None, None, AsyncMock(return_value=[incoming(9)])))
    recovered = tg.State.load(tmp_path / tg.STATE)
    assert recovered.offset == 10
    duplicate = AsyncMock(side_effect=[[incoming(9)], tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, recovered, None, None, duplicate))
    process.assert_awaited_once()


def test_stale_offset_accepts_new_telegram_sequence(tmp_path, binding, monkeypatch):
    state, _ = binding
    state.offset = 10000
    state.claimed_at = int(time.time()) - 8 * 86400
    process = AsyncMock()
    monkeypatch.setattr(tg, "process", process)
    api = AsyncMock(side_effect=[[incoming(3)], tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, state, None, None, api))
    assert [c.args[1]["offset"] for c in api.await_args_list] == [0, 4]
    process.assert_awaited_once()


def test_missing_checkpoint_fields_fail_closed(tmp_path, binding):
    path = tmp_path / tg.STATE
    record = json.loads(path.read_text())
    del record["offset"]
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="checkpoint"):
        tg.State.load(path)


def test_bot_api_transport_uses_tls_json_and_closes_on_error(monkeypatch):
    https = Mock()
    monkeypatch.setattr(tg.http.client, "HTTPSConnection", https)
    conn = https.return_value
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"ok":true,"result":[]}'
    payload = {"offset": 7, "timeout": 6, "allowed_updates": ["message"]}
    assert tg.request("123:fixture", "getUpdates", payload) == []
    https.assert_called_once_with("api.telegram.org", timeout=12)
    conn.request.assert_called_once_with("POST", "/bot123:fixture/getUpdates", json.dumps(payload),
                                         {"Content-Type": "application/json"})
    response.status = 429
    response.read.return_value = b'{"ok":false,"description":"private","parameters":{"retry_after":9}}'
    with pytest.raises(tg.BotError) as failure:
        tg.request("123:fixture", "getUpdates", payload)
    assert failure.value.retry_after == 9 and failure.value.code == 429
    assert "private" not in str(failure.value) and "fixture" not in str(failure.value)
    assert conn.close.call_count == 2

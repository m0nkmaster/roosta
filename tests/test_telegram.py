import asyncio
from contextlib import nullcontext
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import uvicorn

from roosta import app, chat, cli, paths, telegram as tg
from roosta.chat_items import chat_list


def incoming(uid, text="hello", *, message_id=None):
    return {"update_id": uid, "message": {"date": int(time.time()), "text": text,
            "message_id": uid + 100 if message_id is None else message_id,
            "from": {"id": 42, "is_bot": False}, "chat": {"id": 42, "type": "private"}}}


def replay_key(state, message_id):
    return replace(state, pending={"message_id": message_id}).message_key


def pending_new(update=1):
    state = tg.State(42, 1, update + 1, int(time.time()), "chat:123456789abc",
                     last_private_update=update, last_private_message=update + 100)
    state.pending = {"new_item": state.new_item}
    return state


def incoming_command(uid, text):
    update = incoming(uid, text)
    update["message"]["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
    return update


async def process(update, state, *args):
    await tg.process(tg.private_message(update, state), state, *args)


register_menu = tg.register_menu


@pytest.fixture(autouse=True)
def no_menu(monkeypatch):
    # Transport tests script every Bot API response; the menu call has its own test.
    monkeypatch.setattr(tg, "register_menu", AsyncMock())


@pytest.fixture
def ready_chat(monkeypatch):
    monkeypatch.setattr(tg, "ai_setup_item", lambda: None)


@pytest.fixture
def binding(tmp_path, monkeypatch):
    store = Mock()
    store.get_password.return_value = "123:fixture"
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: store)
    state = tg.State(42, 1)
    paths.write_json(tmp_path / tg.STATE, asdict(state))
    return state, store


@pytest.fixture
def telegram_date(monkeypatch):
    def respond(request):
        assert request.url.path.endswith("/getMe")
        return httpx.Response(200, headers={"Date": "Thu, 01 Jan 1970 00:01:40 GMT"},
                              json={"ok": True, "result": {"is_bot": True}})
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: httpx.MockTransport(respond))


def test_cli_binding_secret_and_runner_lock(tmp_path, monkeypatch, capsys, telegram_date):
    (tmp_path / ".roosta").mkdir()
    keyring = Mock()
    keyring.get_password.side_effect = [None, "123:fixture"]
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: keyring)
    monkeypatch.setattr(tg.getpass, "getpass", lambda _: "123:fixture")
    monkeypatch.setenv("ROOSTA_WORKSPACE", str(tmp_path))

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


def test_configure_preserves_existing_credential(tmp_path, monkeypatch, telegram_date, capsys):
    (tmp_path / ".roosta").mkdir()
    key = tg.account(tmp_path, 42)
    store = Mock()
    store.get_password.return_value = "123:original"
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: store)
    monkeypatch.setattr(tg.getpass, "getpass", lambda _: "123:replacement")

    assert tg.command("configure", tmp_path, 42) == 1
    store.get_password.assert_called_once_with(tg.SERVICE, key)
    store.set_password.assert_not_called()
    store.delete_password.assert_not_called()
    assert not (tmp_path / tg.STATE).exists()
    output = capsys.readouterr().out
    assert tg.SERVICE in output and key in output and "keyring" in output
    assert "123:original" not in output and "123:replacement" not in output


@pytest.mark.parametrize("stored", [False, True])
def test_configure_rolls_back_interrupted_credential_write(tmp_path, monkeypatch, telegram_date, stored):
    (tmp_path / ".roosta").mkdir()
    tokens = {}
    path = tmp_path / tg.STATE

    def save(service, key, token):
        saved = tg.State.load(path)
        assert saved == tg.State(42, 100, replay_secret=saved.replay_secret)
        if stored:
            tokens[service, key] = token
        raise KeyboardInterrupt

    keyring = Mock(set_password=save, get_password=lambda *key: tokens.get(key),
                   delete_password=lambda *key: tokens.pop(key))
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: keyring)
    monkeypatch.setattr(tg.getpass, "getpass", lambda _: "123:fixture")
    with pytest.raises(KeyboardInterrupt):
        tg.command("configure", tmp_path, 42)
    assert not tokens and not path.exists()


@pytest.mark.parametrize("stop_at", ["getMe", "before_install", "installed", "rollback"])
def test_disconnect_after_abrupt_configure_exit(tmp_path, monkeypatch, stop_at):
    (tmp_path / ".roosta").mkdir()
    check = """
import os, signal, sys
from pathlib import Path
from unittest.mock import Mock
from roosta import telegram as tg

root = Path.cwd()
credential = root / "credential"
def stop():
    os.kill(os.getpid(), signal.SIGTERM)

async def validate(token):
    if sys.argv[1] == "getMe":
        stop()
    return 100

def install(service, key, token):
    if sys.argv[1] == "before_install":
        stop()
    credential.write_text(token)
    if sys.argv[1] == "installed":
        stop()
    if sys.argv[1] == "rollback":
        raise OSError("write reported failure")

store = Mock(set_password=install, delete_password=lambda *_: stop(),
             get_password=lambda *_: credential.read_text() if credential.exists() else None)
tg.ai_connections._keyring = lambda: store
tg.getpass.getpass = lambda _: "123:fixture"
tg.telegram_time = validate
tg.command("configure", root, 42)
"""
    child = subprocess.run([sys.executable, "-c", check, stop_at], cwd=tmp_path,
                           env={**os.environ, "ROOSTA_WORKSPACE": str(tmp_path)}, timeout=10)
    assert child.returncode == -signal.SIGTERM
    path, credential = tmp_path / tg.STATE, tmp_path / "credential"
    if stop_at == "getMe":
        assert not path.exists()
    else:
        saved = tg.State.load(path)
        assert saved == tg.State(42, 100, replay_secret=saved.replay_secret)
    if stop_at in ("installed", "rollback"):
        assert credential.read_text() == "123:fixture"
    else:
        assert not credential.exists()
    store = Mock()
    store.get_password.side_effect = lambda *_: credential.read_text() if credential.exists() else None
    store.delete_password.side_effect = lambda *_: credential.unlink()
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: store)
    assert tg.command("disconnect", tmp_path, None) == 0
    if stop_at in ("installed", "rollback"):
        store.delete_password.assert_called_once_with(tg.SERVICE, tg.account(tmp_path, 42))
    else:
        store.delete_password.assert_not_called()
    assert not credential.exists() and not path.exists()


@pytest.mark.parametrize("override", [False, True], ids=["saved", "explicit"])
def test_cli_disconnect_targets_same_workspace_as_start(tmp_path, monkeypatch, capsys, override):
    saved, running, explicit = (tmp_path / name for name in ("saved", "running", "explicit"))
    for root in (saved, running, explicit):
        paths.write_json(root / tg.STATE, {"user": 42})
    monkeypatch.setattr(cli, "CONFIG_FILE", tmp_path / "config.json")
    cli.remember_workspace(saved)
    monkeypatch.setenv("ROOSTA_WORKSPACE", str(running))
    start = Mock(return_value=0)
    monkeypatch.setattr(cli, "start", start)
    store = Mock()
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: store)

    args = ["--workspace", str(explicit)] if override else []
    target = explicit if override else saved
    assert cli.main(["start", *args]) == 0
    assert start.call_args.args[0] == target
    assert cli.main(["telegram", "disconnect", *args]) == 0
    store.delete_password.assert_called_once_with(tg.SERVICE, tg.account(target, 42))
    for root in (saved, running, explicit):
        assert (root / tg.STATE).exists() == (root != target)
    assert str(target.resolve()) in capsys.readouterr().out


@pytest.mark.parametrize("target_ready", [True, False], ids=["target-ready", "caller-ready"])
def test_cli_disconnect_recovers_new_using_target_ai_setup(tmp_path, target_ready):
    caller, target = tmp_path / "caller", tmp_path / "target"
    caller.mkdir()
    account_id = "a" * 32
    ready = target if target_ready else caller
    paths.write_json(ready / ".roosta/state/ai-connections.json", {
        "default": account_id,
        "connections": [{"id": account_id, "provider": "cursor", "connected": True}],
    })
    agent = caller / "agent"
    agent.touch(mode=0o700)
    state = pending_new()
    proposed = state.new_item
    paths.write_json(target / tg.STATE, asdict(state))
    # Start with fresh module imports so paths bind exactly as they do in the CLI.
    check = """
from unittest.mock import Mock, patch
from roosta import cli
store = Mock()
type(store).__module__ = "keyring.backends.macOS"
with patch("keyring.get_keyring", return_value=store):
    raise SystemExit(cli.main(["telegram", "disconnect", "--workspace", "../target"]))
"""
    subprocess.run([sys.executable, "-c", check], cwd=caller, check=True,
                   env={**os.environ, "ROOSTA_WORKSPACE": str(caller), "PATH": str(caller)})
    assert not (target / tg.STATE).exists()
    history = chat.ConversationHistoryStore(target / ".roosta/state/assistant/chat-history.json")
    assert [row["text"] for row in history.read(proposed)] == ([tg.NEW_CHAT] if target_ready else [])


def test_disconnect_only_needs_user_id(tmp_path, binding):
    _, store = binding
    path = tmp_path / tg.STATE
    path.write_text('{"user": 42}')
    assert tg.command("disconnect", tmp_path, None) == 0
    store.delete_password.assert_called_once_with(tg.SERVICE, tg.account(tmp_path, 42))
    assert not path.exists()


def test_disconnect_preserves_pending_message_if_history_needs_repair(tmp_path, binding):
    state, store = binding
    item = "chat:123456789abc"
    state.offset, state.claimed_at = 10, int(time.time())
    state.last_private_update, state.last_private_message = 9, 109
    state.pending = {"item": item, "text": "recover me", "message_id": 109}
    path = tmp_path / tg.STATE
    paths.write_json(path, asdict(state))
    transcript = tmp_path / ".roosta/state/assistant/chat-history.json"
    transcript.parent.mkdir()
    transcript.write_text("{")
    assert tg.command("disconnect", tmp_path, None) == 1
    assert transcript.read_text() == "{" and tg.State.load(path) == state
    store.delete_password.assert_not_called()
    transcript.write_text("{}")
    assert tg.command("disconnect", tmp_path, None) == 0
    entry, = chat.ConversationHistoryStore(transcript).read(item, strict=True)
    assert (entry["text"], entry["telegram_message_key"]) == ("recover me", state.message_key)
    assert not path.exists()


def test_startup_preserves_claim_when_history_parent_becomes_linked(tmp_path, server, binding, monkeypatch):
    workspace = tmp_path / "workspace"
    state, store = binding
    state.offset, state.claimed_at = 10, int(time.time())
    state.last_private_update, state.last_private_message = 9, 109
    state.pending = {"item": "chat:123456789abc", "text": "private", "message_id": 109}
    path = workspace / tg.STATE
    paths.write_json(path, asdict(state))
    checkpoint = path.read_bytes()
    history = workspace / ".roosta/state/assistant/chat-history.json"
    outside = tmp_path / "outside"
    outside.mkdir()
    transcript = outside / history.name
    transcript.write_text("{}")
    monkeypatch.setattr(paths, "WORKSPACE", workspace)
    monkeypatch.setattr(app, "history_store", app.ConversationHistoryStore(history, workspace=workspace))
    monkeypatch.setattr(app, "chat_router", None)
    backoff = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(tg, "backoff", backoff)
    monkeypatch.setattr(tg, "call", AsyncMock(side_effect=tg.BotError(401)))

    async def restart():
        async with app.running_app(app.app):
            # Both stores exist, but the scheduled recovery has yet to read the transcript.
            history.parent.symlink_to(outside, target_is_directory=True)
            with pytest.raises(asyncio.CancelledError):
                await app.telegram_task
            with pytest.raises(ValueError):
                app.chat_router.conversation_history(state.pending["item"])

    asyncio.run(restart())
    backoff.assert_awaited_once_with(1, "ValueError")
    store.get_password.assert_not_called()
    assert path.read_bytes() == checkpoint and transcript.read_text() == "{}"


@pytest.mark.parametrize("record", ['{"user": true}', '{}', '{'])
def test_disconnect_explains_how_to_recover_unknown_user(tmp_path, binding, capsys, record):
    _, store = binding
    path = tmp_path / tg.STATE
    path.write_text(record)
    assert tg.command("disconnect", tmp_path, None) == 1
    message = capsys.readouterr().out
    assert str(path) in message and "BotFather" in message
    assert path.read_text() == record
    store.get_password.assert_not_called()


def test_unconfigured_and_unsafe_state_start_no_task(tmp_path, monkeypatch):
    keyring = Mock()
    monkeypatch.setattr(tg.ai_connections, "_keyring", keyring)
    path = tmp_path / tg.STATE
    assert tg.start(tmp_path, Mock(), None) is None
    assert list(tmp_path.iterdir()) == []
    path.parent.mkdir(parents=True)
    path.write_text('{"user": true, "since": 0}')
    assert tg.start(tmp_path, Mock(), None) is None
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    assert tg.start(tmp_path, Mock(), None) is None
    keyring.assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("from", {"id": 41, "is_bot": False}), ("from", {"id": 42}),
    ("from", {"id": 42, "is_bot": True}), ("from", {"id": 42.0, "is_bot": False}),
    ("chat", {"id": -42, "type": "group"}), ("chat", {"id": 42, "type": "supergroup"}),
    ("chat", {"id": 41, "type": "private"}), ("sender_chat", {}), ("via_bot", {}),
    ("message_thread_id", 10), ("message_thread_id", 20), ("is_topic_message", True),
    ("edit_date", 10), ("date", 1), ("message_id", None), ("message_id", True), ("message_id", 0),
])
def test_private_auth_fails_closed(tmp_path, field, value):
    update = incoming(1)
    update["message"][field] = value
    send = AsyncMock()
    asyncio.run(process(update, tg.State(42, 1), tmp_path, None, None, send))
    send.assert_not_awaited()


def test_commands_media_edits_and_chunks(tmp_path):
    state = tg.State(42, 1)
    api = AsyncMock()
    async def run():
        for text in ("/start", "/help", "/status"):
            await process(incoming_command(1, text), state, tmp_path, None, None, api)
        update = incoming(2)
        del update["message"]["text"]
        update["message"]["document"] = {"file_id": "never-download"}
        await process(update, state, tmp_path, None, None, api)
        await process({"update_id": 3, "edited_message": incoming(3)["message"]},
                         state, tmp_path, None, None, api)
    asyncio.run(run())
    assert [c.args[1]["text"] for c in api.await_args_list] == [
        f"{tg.telegram_commands.UNAVAILABLE}\nNo Telegram chat yet. Send a message to start one.", tg.HELP,
        f"{tg.telegram_commands.UNAVAILABLE}\nNo Telegram chat yet. Send a message to start one.", "Send plain text. Roosta does not download Telegram media."]
    assert all(c.args[0] == "sendMessage" for c in api.await_args_list)
    message = "a" * 4095 + "🚀" * 2049 + "<&>"
    parts = list(tg.chunks(message))
    assert parts == ["a" * 4095, "🚀" * 2048, "🚀<&>"]


@pytest.fixture
def server(tmp_path, binding, monkeypatch):
    history = chat.ConversationHistoryStore(tmp_path / "history.json")
    router = chat.ChatRouter(chat.SessionMap(tmp_path / "sessions"), str(tmp_path), persistent_history=history)
    monkeypatch.setattr(paths, "WORKSPACE", tmp_path)
    monkeypatch.setattr(app, "chat_router", router)
    monkeypatch.setattr(app, "history_store", app.ConversationHistoryStore(tmp_path / "history.json"))
    monkeypatch.setattr(app.skills, "migrate", lambda *_: [])
    monkeypatch.setattr(app, "prune_cursor_session_stores", Mock())
    monkeypatch.setattr(app.activity, "compact", Mock())
    monkeypatch.setattr(app.ai_connections, "offer_system", AsyncMock())
    monkeypatch.setattr(app.runner, "start", Mock())
    monkeypatch.setattr(app.runner, "stop", AsyncMock())
    monkeypatch.setattr(app.ai_backend, "stop_all", AsyncMock())
    return router, history


@pytest.mark.parametrize("update", [incoming(2, "/Applications"), incoming(2, "/Users/rob/Documents is the folder I meant"),
                                    incoming(2, "/new")])
def test_lifespan_uses_desktop_router_and_approval(tmp_path, server, monkeypatch, ready_chat, update):
    router, history = server
    starts = []
    async def turn(item_id, item, message, run_id):
        assert item["persistent"] and item_id == item["id"]
        starts.append((item_id, message))
        history.append(item_id, "user", message, telegram_message_key=item["telegram_message_key"])
        yield {"kind": "progress", "label": "internal tool"}
        yield {"kind": "text", "text": "<b>draft</b>"}
        yield {"kind": "text", "text": '<<<PAUSE>>>{"summary":"internal action"}'}
        router._paused[run_id] = {"item_id": item_id, "action": {"summary": "approve in app"}}
        yield {"kind": "pause", "prose": "<b>draft</b>", "payload": {"instruction": "internal action"}}
    monkeypatch.setattr(router, "run_turn", turn)
    sent = []
    async def run():
        idle = asyncio.Event()
        async def api(transport, token, method, data, *, claimed_at=None):
            if method == "getUpdates":
                if data["offset"] == 0:
                    return [incoming_command(1, "/new"), update, incoming(3, "approve"), incoming_command(4, "/new")]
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
    assert len(starts) == 1 and message == update["message"]["text"] and item in router.pending_approvals()
    # Model replies go as HTML with the model's own markup escaped; notices stay plain.
    assert all(set(d) - {"parse_mode"} == {"chat_id", "text", "link_preview_options"} and d["chat_id"] == 42
               and d.get("parse_mode", "HTML") == "HTML"
               and d["link_preview_options"] == {"is_disabled": True} for d in sent)
    assert [d["text"] for d in sent] == [
        tg.NEW_CHAT, f"&lt;b&gt;draft&lt;/b&gt;\n\nReview the pending action in Roosta. Open /assistant?item={item} on your Roosta server.",
        f"Review the pending action in Roosta. Open /assistant?item={item} on your Roosta server. "
        "Send your message again after you cancel the action or the approved action finishes.", tg.NEW_CHAT]
    current = tg.State.load(tmp_path / tg.STATE)
    assert current.item != item
    assert {row["id"] for row in chat_list(history.read_all(), {})} == {item, current.item}


@pytest.mark.parametrize("after_opening", [False, True], ids=["during-readiness", "before-switch"])
def test_interrupted_new_routes_waiting_follow_up_to_claimed_chat(tmp_path, server, monkeypatch, after_opening):
    router, history = server
    old = "chat:123456789abc"
    state = tg.State(42, 1, item=old)
    batch = [incoming_command(8, "/new"), incoming(9, "follow-up")]
    with monkeypatch.context() as interrupt:
        probe = Mock(return_value=None, side_effect=None if after_opening else asyncio.CancelledError)
        interrupt.setattr(tg, "ai_setup_item", probe)
        if after_opening:
            interrupt.setattr(tg.State, "finish", Mock(side_effect=asyncio.CancelledError))
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(tg.poll(tmp_path, state, router, history, AsyncMock(return_value=batch)))

    path = tmp_path / tg.STATE
    saved = tg.State.load(path)
    item = saved.pending["new_item"]
    assert saved.offset == 9 and item != old and len(history.read(item)) == int(after_opening)
    monkeypatch.setattr(tg, "ai_setup_item", lambda: None)
    events = asyncio.Queue()
    events.put_nowait({"kind": "reply_end"})
    start = Mock()
    start.return_value.events = events
    monkeypatch.setattr(router, "start_turn", start)
    api = AsyncMock(side_effect=[batch, None, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, saved, router, history, api))
    assert api.await_args_list[0].args[1]["offset"] == 0
    start.assert_called_once()
    target, _, message = start.call_args.args
    assert (target, message) == (item, "follow-up")
    assert [entry["text"] for entry in history.read(item)] == [tg.NEW_CHAT]
    restored = tg.State.load(path)
    assert restored.item == item and restored.offset == 10 and restored.pending is None


def test_restart_refuses_substituted_older_telegram_chat(tmp_path, server, binding, ready_chat, monkeypatch):
    router, history = server
    state, store = binding
    path = tmp_path / tg.STATE
    api = AsyncMock(side_effect=[[incoming_command(6, "/new"), incoming_command(7, "/new")],
                                 None, None, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, state, router, history, api))
    state = tg.State.load(path)
    older, = history.read_all().keys() - {state.item}
    history.append(older, "user", "earlier conversation")
    batch = [incoming_command(8, "/new"), incoming(9, "follow-up")]
    with monkeypatch.context() as interrupt:
        interrupt.setattr(tg.State, "finish", Mock(side_effect=asyncio.CancelledError))
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(tg.poll(tmp_path, state, router, history, AsyncMock(return_value=batch)))

    damaged = json.loads(path.read_text())
    damaged["pending"]["new_item"] = older
    paths.write_json(path, damaged)
    checkpoint = path.read_bytes()
    transcript = history.read_all()
    api = AsyncMock(return_value=batch)
    monkeypatch.setattr(tg, "call", api)

    async def restart():
        assert tg.start(tmp_path, router, history) is None

    asyncio.run(restart())
    assert path.read_bytes() == checkpoint and history.read_all() == transcript
    store.get_password.assert_not_called()
    api.assert_not_awaited()


@pytest.mark.parametrize("after_opening", [False, True])
def test_restart_new_with_setup_unavailable(tmp_path, server, monkeypatch, after_opening):
    router, history = server
    old = "chat:123456789abc"
    state = tg.State(42, 1, item=old)
    with monkeypatch.context() as interrupt:
        interrupt.setattr(tg, "ai_setup_item", lambda: None)
        if after_opening:
            interrupt.setattr(tg.State, "finish", Mock(side_effect=asyncio.CancelledError))
        else:
            interrupt.setattr(tg, "ai_setup_item", Mock(side_effect=asyncio.CancelledError))
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(tg.poll(tmp_path, state, router, history, AsyncMock(return_value=[incoming_command(8, "/new")])))

    path = tmp_path / tg.STATE
    proposed = tg.State.load(path).pending["new_item"]
    setup = Mock(return_value={"title": "Connect your AI"})
    monkeypatch.setattr(tg, "ai_setup_item", setup)
    monkeypatch.setattr(tg, "call", AsyncMock(side_effect=tg.BotError(401)))
    async def restart():
        await tg.start(tmp_path, router, history)
    asyncio.run(restart())

    restored = tg.State.load(path)
    assert restored.item == (proposed if after_opening else old)
    assert restored.offset == 9
    assert (restored.pending is None) == after_opening
    assert setup.call_count == int(not after_opening)
    assert [row["text"] for row in history.read(proposed)] == ([tg.NEW_CHAT] if after_opening else [])


@pytest.mark.parametrize("other_item,pending_id", [(True, 109), (False, 108)], ids=["item", "message-id"])
def test_mismatched_pending_claim_blocks_recovery(tmp_path, binding, other_item, pending_id):
    path = tmp_path / tg.STATE
    selected, other = "chat:123456789abc", "chat:000000000001"
    target = other if other_item else selected
    state = tg.State(42, 1, 10, 1, selected, {"item": target, "text": "hello", "message_id": pending_id},
                     last_private_update=9, last_private_message=109)
    paths.write_json(path, asdict(state))
    transcript = tmp_path / ".roosta/state/assistant/chat-history.json"
    history = chat.ConversationHistoryStore(transcript)
    history.append(target, "user", "hello", telegram_message_key=state.message_key)
    checkpoint, original = path.read_bytes(), transcript.read_bytes()

    with pytest.raises(ValueError, match="Invalid pending Telegram message"):
        tg.State.load(path)
    assert tg.command("disconnect", tmp_path, None) == 1
    assert path.read_bytes() == checkpoint and transcript.read_bytes() == original


@pytest.mark.parametrize("damage", ["pending", "switch_failed", "wrong-update", "unclaimed-switch"])
def test_damaged_claim_blocks_restart_and_disconnect(tmp_path, binding, monkeypatch, damage):
    state, store = binding
    state.item = "chat:123456789abc"
    update = incoming_command(9, "/new")
    state.offset, state.claimed_at = 10, int(time.time())
    state.last_private_update, state.last_private_message = 9, 109
    state.pending = {"new_item": state.new_item}
    if damage == "pending":
        update = incoming(9)
        state.pending = {"item": state.item, "text": "hello", "message_id": 109}
    elif damage == "switch_failed":
        state.switch_failed, state.pending = True, None
        update = incoming(10, "follow-up")
    elif damage == "wrong-update":
        state.last_private_update = 8
    else:
        state.last_private_update, state.last_private_message = -1, 0

    record = asdict(state)
    if damage in {"pending", "switch_failed"}:
        del record[damage]
    path = tmp_path / tg.STATE
    paths.write_json(path, record)
    transcript = tmp_path / ".roosta/state/assistant/chat-history.json"
    history = chat.ConversationHistoryStore(transcript)
    history.append(state.item, "user", "existing conversation")
    checkpoint, original = path.read_bytes(), transcript.read_bytes()
    api = AsyncMock(side_effect=[[update], tg.BotError(401)])
    monkeypatch.setattr(tg, "call", api)

    async def restart():
        assert tg.start(tmp_path, Mock(), history) is None

    asyncio.run(restart())
    assert tg.command("disconnect", tmp_path, None) == 1
    api.assert_not_awaited()
    store.get_password.assert_not_called()
    assert path.read_bytes() == checkpoint and transcript.read_bytes() == original


def test_recovery_requires_the_new_chat_opening(tmp_path):
    path = tmp_path / tg.STATE
    state = pending_new()
    old, proposed = state.item, state.new_item
    paths.write_json(path, asdict(state))
    history = chat.ConversationHistoryStore(tmp_path / "history.json")
    history.append(proposed, "user", "existing conversation")
    history.append(proposed, "assistant", tg.NEW_CHAT)
    transcript = (tmp_path / "history.json").read_bytes()
    checkpoint = path.read_bytes()
    with pytest.raises(ValueError, match="missing its opening"):
        asyncio.run(state.recover(history, path))
    assert tg.State.load(path) == state and state.item == old
    assert path.read_bytes() == checkpoint
    assert (tmp_path / "history.json").read_bytes() == transcript


@pytest.mark.parametrize("field", [
    {"telegram_message_key": ["42:109"]},
    {"telegram_message_key": "a" * 63},
    {"telegram_message_key": "A" * 64},
    {"telegram_message_key": "g" * 64},
    {"attachments": [{"id": "bad", "name": "notes"}]},
    {"attachments": [{"id": "123456789abc", "name": "notes", "size": False, "image": False}]},
], ids=["claimed-message-key", "truncated-key", "uppercase-key", "nonhex-key", "dropped-attachment", "coerced-attachment-size"])
def test_recovery_rejects_damaged_message_fields(tmp_path, field):
    state = pending_new(update=9)
    old, target = state.item, state.new_item
    row = {"role": "user", "text": "hello", **field}
    if "telegram_message_key" in field:
        pending = {"item": old, "text": "hello", "message_id": 109}
        histories = {old: [row]}
    else:
        pending = {"new_item": target}
        histories = {target: [{"role": "assistant", "text": tg.NEW_CHAT}, row]}
    state.pending = pending
    path = tmp_path / tg.STATE
    transcript = tmp_path / "history.json"
    paths.write_json(path, asdict(state))
    paths.write_json(transcript, histories)
    checkpoint, original = path.read_bytes(), transcript.read_bytes()

    with pytest.raises(ValueError, match="Invalid conversation history"):
        asyncio.run(state.recover(chat.ConversationHistoryStore(transcript), path))
    assert path.read_bytes() == checkpoint and tg.State.load(path) == state
    assert transcript.read_bytes() == original


@pytest.mark.parametrize("turn_error", [False, True], ids=["recovery", "turn-error"])
def test_message_key_collision_preserves_checkpoint(tmp_path, server, monkeypatch, turn_error):
    router, history = server
    item = "chat:123456789abc"
    state = tg.State(42, 1, 10, 1, item, {"item": item, "text": " incoming ", "message_id": 109},
                     last_private_update=9, last_private_message=109)
    path = tmp_path / tg.STATE
    paths.write_json(path, asdict(state))
    checkpoint = path.read_bytes()
    history.append(item, "user", "different message", telegram_message_key=state.message_key)
    original = history.read_all()
    events = asyncio.Queue()
    events.put_nowait({"kind": "error"})
    monkeypatch.setattr(router, "start_turn", Mock(return_value=Mock(events=events)))
    with pytest.raises(ValueError, match="conflicting transcript text"):
        if turn_error:
            asyncio.run(tg.reply(router, state, state.pending["text"], history))
        else:
            asyncio.run(state.recover(history, path))
    assert tg.State.load(path) == state and path.read_bytes() == checkpoint
    assert history.read_all() == original


@pytest.mark.parametrize("operation", ["append", "clear"])
def test_pending_new_stays_blocked_after_other_chat_write(tmp_path, operation):
    state = pending_new()
    old, proposed = state.item, state.new_item
    path = tmp_path / tg.STATE
    paths.write_json(path, asdict(state))
    checkpoint = path.read_bytes()
    transcript = tmp_path / "history.json"
    malformed = [{"role": "assistant", "text": tg.NEW_CHAT}, None]
    paths.write_json(transcript, {proposed: malformed, old: [{"role": "user", "text": "hello"}]})
    history = chat.ConversationHistoryStore(transcript)

    with pytest.raises(ValueError, match="Invalid conversation history"):
        asyncio.run(state.recover(history, path))
    if operation == "append":
        history.append(old, "user", "follow-up")
    else:
        history.clear(old)
    with pytest.raises(ValueError, match="Invalid conversation history"):
        asyncio.run(state.recover(history, path))
    assert json.loads(transcript.read_text())[proposed] == malformed
    assert path.read_bytes() == checkpoint


@pytest.mark.parametrize("error", [PermissionError, json.JSONDecodeError])
def test_new_recovery_retries_after_history_read_error(tmp_path, monkeypatch, error):
    state = pending_new()
    proposed = state.new_item
    path = tmp_path / tg.STATE
    paths.write_json(path, asdict(state))
    checkpoint = path.read_bytes()
    transcript = tmp_path / "history.json"
    history = chat.ConversationHistoryStore(transcript)
    history.append(proposed, "assistant", tg.NEW_CHAT)
    opening = transcript.read_bytes()
    monkeypatch.setattr(tg, "ai_setup_item", lambda: {"title": "Connect your AI"})
    with monkeypatch.context() as failure:
        if error is PermissionError:
            failure.setattr(Path, "read_text", Mock(side_effect=PermissionError))
        else:
            transcript.write_text("{")
        with pytest.raises(error):
            asyncio.run(state.recover(history, path))
    assert path.read_bytes() == checkpoint and tg.State.load(path) == state
    transcript.write_bytes(opening)
    asyncio.run(state.recover(history, path))
    assert tg.State.load(path).item == proposed and state.pending is None
    assert transcript.read_bytes() == opening


@pytest.mark.parametrize("broken", ["{", '{"chat:000000000001":{}}', '{"chat:000000000001":[null]}'],
                         ids=["invalid-json", "invalid-chat", "invalid-entry"])
def test_start_retries_pending_new_after_history_repair(tmp_path, server, monkeypatch, ready_chat, broken):
    router, history = server
    state = pending_new(update=8)
    proposed = state.new_item
    broken = broken.replace("chat:000000000001", proposed)
    path = tmp_path / tg.STATE
    paths.write_json(path, asdict(state))
    checkpoint = path.read_bytes()
    transcript = tmp_path / "history.json"
    history.append(proposed, "assistant", tg.NEW_CHAT)
    opening = transcript.read_bytes()
    transcript.write_text(broken)

    respond = Mock(return_value=httpx.Response(401))
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: httpx.MockTransport(respond))

    def repair(delay):
        respond.assert_not_called()
        assert path.read_bytes() == checkpoint and transcript.read_text() == broken
        transcript.write_bytes(opening)

    sleep = AsyncMock(side_effect=repair)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    async def restart():
        await tg.start(tmp_path, router, history)
    asyncio.run(restart())

    sleep.assert_awaited_once_with(1)
    respond.assert_called_once()
    request, = respond.call_args.args
    assert request.url.path.endswith("/getUpdates") and json.loads(request.content)["offset"] == 0
    restored = tg.State.load(path)
    assert restored.item == proposed and restored.offset == 9 and restored.pending is None
    assert transcript.read_bytes() == opening


def test_new_preserves_binding_when_history_write_fails(tmp_path, ready_chat):
    state = pending_new()
    path = tmp_path / tg.STATE
    paths.write_json(path, asdict(state))
    history = Mock()
    history.read.return_value = []
    history.append.side_effect = OSError("disk full")
    api = AsyncMock()
    with pytest.raises(OSError, match="disk full"):
        asyncio.run(process(incoming_command(1, "/new"), state, tmp_path, None, history, api))
    assert state.item == tg.State.load(path).item == "chat:123456789abc"
    api.assert_not_awaited()


def test_new_recovers_opening_and_follow_up_when_binding_write_fails(tmp_path, ready_chat, monkeypatch):
    path = tmp_path / tg.STATE
    state = pending_new()
    paths.write_json(path, asdict(state))
    history = chat.ConversationHistoryStore(tmp_path / "history.json")
    history.append(state.item, "user", "keep me")
    proposed = state.pending["new_item"]
    checkpoint = path.read_bytes()
    write_json = paths.write_json

    def fail_binding(target, data):
        if target == path:
            history.append(proposed, "user", "concurrent follow-up")
            raise OSError("disk full")
        write_json(target, data)

    monkeypatch.setattr(paths, "write_json", fail_binding)
    api = AsyncMock()
    with pytest.raises(OSError, match="disk full"):
        asyncio.run(process(incoming_command(1, "/new"), state, tmp_path, None, history, api))
    assert path.read_bytes() == checkpoint
    assert state.item == tg.State.load(path).item == "chat:123456789abc"
    api.assert_not_awaited()
    monkeypatch.setattr(paths, "write_json", write_json)
    asyncio.run(state.recover(history, path))
    assert tg.State.load(path).item == proposed and state.pending is None
    assert [row["text"] for row in history.read(proposed)] == [tg.NEW_CHAT, "concurrent follow-up"]
    assert history.read("chat:123456789abc")[0]["text"] == "keep me"


def test_new_rechecks_restored_history_after_readiness(tmp_path, monkeypatch):
    path = tmp_path / tg.STATE
    state = pending_new()
    old, proposed = state.item, state.new_item
    paths.write_json(path, asdict(state))
    checkpoint = path.read_bytes()
    history = chat.ConversationHistoryStore(tmp_path / "history.json")

    def restore_during_probe():
        history.append(proposed, "user", "restored conversation")

    monkeypatch.setattr(tg, "ai_setup_item", restore_during_probe)
    with pytest.raises(ValueError, match="missing its opening"):
        asyncio.run(state.open_new(history, path))
    assert path.read_bytes() == checkpoint and state.item == old
    assert [row["text"] for row in history.read(proposed)] == ["restored conversation"]


def test_blocked_readiness_check_allows_other_coroutines(tmp_path, monkeypatch):
    async def run():
        loop = asyncio.get_running_loop()
        entered, release = asyncio.Event(), threading.Event()

        def probe():
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(2)
            return {"title": "Connect your AI"}

        monkeypatch.setattr(tg, "ai_setup_item", probe)
        task = asyncio.create_task(process(incoming(1), tg.State(42, 1), tmp_path, None, None, AsyncMock()))
        try:
            await asyncio.wait_for(entered.wait(), 2)
        finally:
            release.set()
            await task
    asyncio.run(run())


def test_follow_up_during_approved_send(tmp_path, server, monkeypatch):
    router, _ = server
    item = "chat:123456789abc"
    router._sending[object()] = item
    start = Mock()
    monkeypatch.setattr(router, "start_turn", start)
    result = asyncio.run(tg.reply(router, tg.State(42, 1, item=item), "follow-up", None))
    assert result == (f"The approved action is still running. Send your message again when it finishes. "
                      f"Open /assistant?item={item} on your Roosta server.")
    start.assert_not_called()


def test_rate_limit_retries_only_rejected_chunk(tmp_path, binding, monkeypatch, ready_chat):
    state, _ = binding
    parts = ["a" * 4096, "b" * 4096, "c"]
    reply = AsyncMock(return_value=parts[0] + " \n" * 2048 + parts[1] + parts[2])
    monkeypatch.setattr(tg, "reply", reply)
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    api = AsyncMock(side_effect=[None, tg.BotError(429, 3), None, None])
    asyncio.run(process(incoming(1), state, tmp_path, None, None, api))
    reply.assert_awaited_once()
    sleep.assert_awaited_once_with(3)
    assert [c.args[1]["text"] for c in api.await_args_list] == [parts[0], parts[1], parts[1], parts[2]]


def test_checkpoint_survives_failed_delivery_and_restart(tmp_path, binding, monkeypatch, ready_chat):
    state, _ = binding
    path = tmp_path / tg.STATE
    turns = []
    async def reply(router, state, text, history, context=None):
        item = state.item
        saved = tg.State.load(path)
        assert saved.item == item and saved.offset == int(text) + 1
        turns.append((item, text))
        return text
    monkeypatch.setattr(tg, "reply", reply)
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    async def run():
        offsets = []
        async def failed(method, data, *, claimed_at=None):
            if method == "sendMessage":
                raise OSError("ambiguous delivery")
            offsets.append(data["offset"])
            if len(offsets) == 1:
                return [incoming(5, "5")]
            raise tg.BotError(401)
        await tg.poll(tmp_path, state, None, chat.ConversationHistoryStore(tmp_path / "history"), failed)
        assert offsets == [0, 6]
        async def restarted(method, data, *, claimed_at=None):
            if method == "getUpdates":
                if data["offset"] == 0:
                    return [incoming(5, "5"), incoming(6, "6"), incoming(6, "6")]
                raise tg.BotError(401)
        await tg.poll(tmp_path, tg.State.load(path), Mock(shutdown_requested=False), None, restarted)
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


@pytest.mark.parametrize("update", [incoming(1), incoming_command(1, "/new")])
@pytest.mark.parametrize("missing", ["account", "runtime"])
def test_new_chat_requires_ready_account_before_binding(tmp_path, server, monkeypatch, update, missing):
    router, history = server
    account = {"id": "a" * 32, "provider": "cursor", "connected": True}
    accounts = [account] if missing == "runtime" else []
    monkeypatch.setattr(tg.ai_connections, "_read_settings", lambda: {"default": account["id"], "connections": accounts})
    monkeypatch.setattr(app.ai_runtime, "find", lambda _: None)
    state = tg.State.load(tmp_path / tg.STATE)
    start = Mock()
    monkeypatch.setattr(router, "start_turn", start)
    api = AsyncMock(side_effect=[[update], None, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, state, router, history, api))
    start.assert_not_called()
    saved = tg.State.load(tmp_path / tg.STATE)
    assert saved.item == "" and saved.pending is None
    assert history.read_all() == {}
    action = "Install your AI software" if missing == "runtime" else "Connect your AI"
    notice, = [c.args[1]["text"] for c in api.await_args_list if c.args[0] == "sendMessage"]
    instruction = ", then send /new to start the chat." if "entities" in update["message"] else " and resend your message."
    assert notice == f"{action} in Settings → AI connections{instruction}"


def test_rejected_new_keeps_existing_chat_after_failed_notice(tmp_path, server, monkeypatch):
    router, history = server
    item = "chat:123456789abc"
    state = tg.State(42, 1, item=item)
    history.append(item, "user", "earlier message")
    original = history.read_all()
    monkeypatch.setattr(tg, "ai_setup_item", lambda: {"title": "Connect your AI"})
    batch = [incoming_command(9, "/new"), incoming(10, "follow-up")]
    reply = AsyncMock(return_value="reply")
    monkeypatch.setattr(tg, "reply", reply)
    api = AsyncMock(side_effect=[batch, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, state, router, history, api))
    method, payload = api.await_args.args
    assert method == "sendMessage" and "send /new" in payload["text"]

    path = tmp_path / tg.STATE
    saved = tg.State.load(path)
    assert saved.item == item and saved.offset == 10 and saved.pending is not None
    monkeypatch.setattr(tg, "ai_setup_item", lambda: None)
    retry = AsyncMock(side_effect=tg.BotError(401))
    asyncio.run(tg.poll(tmp_path, saved, router, history, retry))
    retry.assert_awaited_once_with("sendMessage", payload)
    reply.assert_not_awaited()
    assert tg.State.load(path) == saved and history.read_all() == original

    accepted = AsyncMock(side_effect=[None, batch, None, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, tg.State.load(path), router, history, accepted))
    assert accepted.await_args_list[0].args == ("sendMessage", payload)
    assert accepted.await_args_list[1].args[1]["offset"] == 0
    reply.assert_not_awaited()
    assert "Send /new" in accepted.await_args_list[2].args[1]["text"]
    restored = tg.State.load(path)
    assert restored.item == item and restored.offset == 11 and restored.pending is None
    assert history.read_all() == original


@pytest.mark.parametrize("missing", [False, True], ids=["disconnected", "missing"])
def test_existing_chat_saves_update_on_account_error(tmp_path, server, monkeypatch, missing):
    router, history = server
    item = "chat:123456789abc"
    account = {"id": "a" * 32, "provider": "cursor", "label": "Test", "connected": False}
    monkeypatch.setattr(tg.ai_connections, "_read_settings", lambda: {
        "default": account["id"], "connections": [] if missing else [account]})
    router.sessions.bind(item, account["id"])
    path = tmp_path / tg.STATE
    state = tg.State(42, 1, item=item)
    expected_keys = [replay_key(state, 103), replay_key(state, 109)]
    history.append(item, "user", "hello", telegram_message_key=expected_keys[0])
    start = Mock(wraps=router.start_turn)
    monkeypatch.setattr(router, "start_turn", start)
    api = AsyncMock(side_effect=[[incoming(9)], asyncio.CancelledError])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tg.poll(tmp_path, state, router, history, api))
    notice = api.await_args.args[1]["text"].lower()
    assert "reconnect" in notice and "resend" in notice
    assert [row["telegram_message_key"] for row in history.read(item, strict=True)] == expected_keys
    saved = tg.State.load(path)
    assert saved.offset == 10 and saved.item == item
    retry = AsyncMock(side_effect=[[incoming(9)], tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, saved, router, history, retry))
    assert tg.State.load(path).pending is None
    assert [row["telegram_message_key"] for row in history.read(item, strict=True)] == expected_keys
    start.assert_called_once()


@pytest.mark.parametrize("reason", ["setup", "busy", "approval"])
@pytest.mark.parametrize("delivered", [False, True])
def test_rejection_notice_checkpoint(tmp_path, server, monkeypatch, reason, delivered):
    router, history = server
    state = tg.State(42, 1)
    if reason == "setup":
        monkeypatch.setattr(tg, "ai_setup_item", lambda: {"title": "Connect your AI"})
    else:
        state.item = "chat:123456789abc"
        router.sessions.set(state.item, "session")
        if reason == "busy":
            monkeypatch.setattr(router, "active_items", lambda: [state.item])
        else:
            router._paused["run"] = {"item_id": state.item}
    start = Mock()
    monkeypatch.setattr(router, "start_turn", start)
    responses = [[incoming(9)]]
    if delivered:
        responses.extend([tg.BotError(429, 1), None])
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    api = AsyncMock(side_effect=[*responses, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, state, router, history, api))
    notices = [c for c in api.await_args_list if c.args[0] == "sendMessage"]
    assert len(notices) == (2 if delivered else 1) and notices[0] == notices[-1]
    path = tmp_path / tg.STATE
    saved = tg.State.load(path)
    assert saved.offset == 10 and saved.item == state.item
    assert (saved.pending is None) == delivered
    assert history.read_all() == {}
    retry = AsyncMock(side_effect=[[incoming(9)], tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, saved, router, history, retry))
    assert [c.args[1]["offset"] for c in retry.await_args_list] == [0, 10]
    restored = tg.State.load(path)
    assert restored.pending is None and restored.offset == 10
    if delivered:
        assert history.read_all() == {}
    else:
        entry, = history.read(restored.item, strict=True)
        assert (entry["role"], entry["text"], entry["telegram_message_key"]) == ("user", "hello", replay_key(state, 109))
    start.assert_not_called()


@pytest.mark.parametrize(("kind", "notes", "reason"), [
    ("reply_end", ["Added to your board: Check schedule"], ""),
    ("error", [], "No approval card was created. The draft is incomplete."),
])
def test_telegram_reply_includes_card_outcome(kind, notes, reason):
    router = Mock()
    router.active_items.return_value = []
    router.approval_in_progress.return_value = False
    events = asyncio.Queue()
    router.start_turn.return_value.events = events
    events.put_nowait({"kind": "text", "text": "Draft ready.\n```json\n<<<REMIND>>>{}"})
    events.put_nowait({"kind": kind, "card_error": bool(reason), "payload": {"reason": reason, "card_notes": notes}})
    state = tg.State(42, 1, item="chat:123456789abc", pending={"text":"hello", "message_id":101})
    assert asyncio.run(tg.reply(router, state, "hello", None)) == "Draft ready.\n\n" + (reason or notes[0])


@pytest.mark.parametrize("reason", [None, {"private": "details"}, "sensitive diagnostic"])
def test_telegram_actor_error_delivers_only_card_outcomes(reason):
    router = Mock()
    router.active_items.return_value = []
    router.approval_in_progress.return_value = False
    events = router.start_turn.return_value.events = asyncio.Queue()
    notes = ["Added to your board: One", "Could not save board card: Two."]
    events.put_nowait({"kind": "text", "text": "Partial response."})
    events.put_nowait({"kind": "error", "payload": {"reason": reason, "card_notes": notes}})
    state = tg.State(42, 1, item="chat:123456789abc", pending={"text":"hello", "message_id":101})
    assert asyncio.run(tg.reply(router, state, "hello", None)) == "\n\n".join([*notes,
        "Roosta could not finish the reply. Check the chat and your AI connection. "
        "Open /assistant?item=chat:123456789abc on your Roosta server."])


@pytest.mark.parametrize("with_card", [False, True])
def test_telegram_error_postscript(server, tmp_path, monkeypatch, fake_chat_connection, with_card):
    from roosta.board_state import BoardState
    router, history = server
    router.board = BoardState(tmp_path)
    lines = ["Partial response."]
    if with_card:
        lines.append('<<<REMIND>>>{"title":"Saved"}')
    lines.extend(['<<<ERROR>>>{"reason":"private diagnostic"}', "Please try again."])

    async def stream(run, prompt):
        yield json.dumps({"type": "assistant", "timestamp_ms": 1,
                          "message": {"content": [{"type": "text", "text": "\n".join(lines)}]}})
    monkeypatch.setattr(chat.ai_backend, "stream", stream)
    state = tg.State(42, 1, item="chat:123456789abc", pending={"text":"hello", "message_id":101})
    reply = asyncio.run(tg.reply(router, state, "hello", history))
    receipt = "Added to your board: Saved\n\n" if with_card else ""
    assert reply == (receipt + "Roosta could not finish the reply. Check the chat and your AI connection. "
                     "Open /assistant?item=chat:123456789abc on your Roosta server.")
    assert history.read(state.item)[-1]["text"] == receipt + "The Assistant could not finish this reply."


@pytest.mark.parametrize("actor_error", ["first", "last", None])
def test_telegram_draft_conflict_with_actor_error(server, tmp_path, monkeypatch, fake_chat_connection, actor_error):
    from roosta.board_state import BoardState
    router, history = server
    router.board = BoardState(tmp_path)
    error = '<<<ERROR>>>{"reason":"private diagnostic"}'
    controls = ['<<<PAUSE>>>{"draft":"incomplete"}']
    if actor_error == "first":
        controls.insert(0, error)
    elif actor_error == "last":
        controls.append(error)
    text = "\n".join(["Partial response.", '<<<REMIND>>>{"title":"Saved"}', *controls])

    async def stream(run, prompt):
        yield json.dumps({"type": "assistant", "timestamp_ms": 1, "message": {"content": [{"type":"text", "text":text}]}})
    monkeypatch.setattr(chat.ai_backend, "stream", stream)
    state = tg.State(42, 1, item="chat:123456789abc", pending={"text":"hello", "message_id":101})
    reply = asyncio.run(tg.reply(router, state, "hello", history))
    receipt = "Added to your board: Saved"
    if actor_error:
        assert reply == (receipt + "\n\nRoosta could not finish the reply. Check the chat and your AI connection. "
                         "Open /assistant?item=chat:123456789abc on your Roosta server.")
    else:
        assert reply == "Partial response.\n\n" + receipt + "\n\nNo approval card was created. The draft is incomplete."
    assert not router.pending_approvals()
    assert [r["title"] for r in router.board.reminders()] == ["Saved"]


@pytest.mark.parametrize("already_saved", [False, True])
def test_error_hides_partial_text_and_diagnostics(tmp_path, already_saved):
    async def run():
        router = Mock()
        router.active_items.return_value = []
        router.approval_in_progress.return_value = False
        item = "chat:123456789abc"
        transcript = tmp_path / "history.json"
        store = chat.ConversationHistoryStore(transcript)
        queue = asyncio.Queue()
        router.start_turn.return_value.events = queue
        queue.put_nowait({"kind": "text", "text": "partial"})
        queue.put_nowait({"kind": "error", "payload": {"reason": "sensitive diagnostic"}})
        state = tg.State(42, 1, item=item, pending={"item": item, "text": " hello ", "message_id": 101})
        if already_saved:
            store.append(item, "user", "hello", telegram_message_key=state.message_key)
        result = await tg.reply(router, state, " hello ", store)
        assert ("Check the chat" if already_saved else "resend your message") in result
        assert "partial" not in result and "sensitive" not in result
    asyncio.run(run())


def test_server_shutdown_stops_active_turns_and_discards_queue(server, monkeypatch, ready_chat):
    router, _ = server
    started = []
    running = asyncio.Event()
    async def turn(item_id, item, message, run_id):
        started.append(message)
        running.set()
        yield {"kind": "progress", "label": "working"}
        await asyncio.Future()
    monkeypatch.setattr(router, "run_turn", turn)
    api = AsyncMock(return_value=[incoming(1)])
    monkeypatch.setattr(tg, "call", api)

    async def run():
        async with app.lifespan(app.app):
            await asyncio.wait_for(running.wait(), 2)
            item, = router.active_items()
            assert router.start_turn(item, {}, "queued from desktop").queued
            router.start_turn("other", {}, "other desktop turn")
            desktop = router._active_runs["other"]
            await asyncio.sleep(0)
        assert desktop.cancelled() and not router.active_items()
        assert started == ["hello", "other desktop turn"]
        with pytest.raises(RuntimeError, match="shutting down"):
            router.start_turn("other", {}, "late")
        assert asyncio.all_tasks() == {asyncio.current_task()}
    asyncio.run(run())


@pytest.mark.parametrize("poll_first", [False, True])
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_shutdown_with_open_activity_stream_leaves_late_update_unclaimed(tmp_path, server, monkeypatch, ready_chat,
                                                                        poll_first, sig):
    router, _ = server
    launch = Mock()
    monkeypatch.setattr(router, "_launch_turn", launch)

    async def run():
        polling, release_update, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def api(transport, token, method, data, **kwargs):
            assert method == "getUpdates"
            polling.set()
            try:
                await release_update.wait()
                if not data["offset"]:
                    return [incoming(9)]
                await asyncio.Future()
            finally:
                stopped.set()

        monkeypatch.setattr(tg, "call", api)
        config = uvicorn.Config(app.app, http="h11", timeout_graceful_shutdown=1, log_config=None)
        backend = app.RoostaServer(config)
        monkeypatch.setattr(backend, "capture_signals", nullcontext)
        serving = asyncio.create_task(backend.serve(sockets=[]))
        async with asyncio.timeout(4):
            await polling.wait()
            # Feed a real Uvicorn HTTP connection without binding a listening port.
            client, accepted = socket.socketpair()
            reader, writer = await asyncio.open_connection(sock=client)
            try:
                await asyncio.get_running_loop().connect_accepted_socket(
                    lambda: config.http_protocol_class(config, backend.server_state, backend.lifespan.state),
                    accepted)
                writer.write(b"GET /api/activity/stream HTTP/1.1\r\nHost: localhost\r\n\r\n")
                headers = await reader.readuntil(b"\r\n\r\n")
                assert b"200 OK" in headers and b"text/event-stream" in headers

                if poll_first:
                    release_update.set()
                backend.handle_exit(sig, None)
                if not poll_first:
                    release_update.set()
                await stopped.wait()
                assert tg.State.load(tmp_path / tg.STATE).offset == 0
                app.runner.stop.assert_not_awaited()
                assert backend.server_state.connections
                with pytest.raises(RuntimeError, match="shutting down"):
                    router.start_turn("other", {}, "late")
                await serving
            finally:
                writer.close()
                await writer.wait_closed()
        launch.assert_not_called()
        app.runner.stop.assert_awaited_once()
        app.ai_backend.stop_all.assert_awaited_once()

    asyncio.run(run())


def test_blocked_keyring_allows_startup_and_shutdown(server, binding, monkeypatch):
    _, store = binding
    entered, release = threading.Event(), threading.Event()
    def lookup(*args):
        assert threading.current_thread().daemon
        entered.set()
        release.wait(10)
        return "123:fixture"
    store.get_password.side_effect = lookup
    transport = Mock()
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)

    async def run():
        async with asyncio.timeout(2):
            async with app.lifespan(app.app):
                assert await asyncio.to_thread(entered.wait, 1)
        assert not release.is_set()
    try:
        asyncio.run(run())
    finally:
        release.set()
    transport.assert_not_called()


def test_inflight_http_poll_cancelled_and_transport_closed(server, monkeypatch):
    async def run():
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        async def block(request):
            assert request.url.path.endswith("/getUpdates")
            entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        transport = httpx.MockTransport(block)
        transport.aclose = AsyncMock()
        monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: transport)
        async with asyncio.timeout(2):
            async with app.lifespan(app.app):
                await entered.wait()
        assert cancelled.is_set()
        transport.aclose.assert_awaited_once()
    asyncio.run(run())


@pytest.mark.parametrize("after_actor", [False, True], ids=["during-readiness", "after-history-write"])
def test_restart_recovers_claim_in_chats_without_replaying(tmp_path, server, monkeypatch, after_actor):
    router, history = server
    state = tg.State.load(tmp_path / tg.STATE)
    monkeypatch.setattr(tg, "ai_setup_item", Mock(side_effect=None if after_actor else asyncio.CancelledError,
                                                  return_value=None))
    monkeypatch.setattr(router.sessions, "connection", Mock(return_value="test"))
    # Stop the real turn after its user history write and before any provider call.
    monkeypatch.setattr(router, "_ensure_session", AsyncMock(side_effect=ValueError("offline")))
    start = Mock(wraps=router.start_turn)
    monkeypatch.setattr(router, "start_turn", start)
    api = AsyncMock(side_effect=[[incoming(9)], asyncio.CancelledError])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tg.poll(tmp_path, state, router, history, api))
    recovered = tg.State.load(tmp_path / tg.STATE)
    assert recovered.offset == 10
    item = recovered.pending["item"]
    assert len(history.read(item)) == int(after_actor)
    duplicate = AsyncMock(side_effect=[[incoming(9)], tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, recovered, router, history, duplicate))
    assert start.call_count == int(after_actor)
    assert [row["id"] for row in chat_list(history.read_all(), {})] == [item]
    entry, = history.read(item, strict=True)
    assert (entry["role"], entry["text"], entry["telegram_message_key"]) == ("user", "hello", replay_key(state, 109))
    restored = tg.State.load(tmp_path / tg.STATE)
    assert restored.pending is None and restored.item == item
    monkeypatch.setattr(tg, "ai_setup_item", lambda: None)
    follow_up = AsyncMock(side_effect=[[incoming_command(10, "/status"), incoming(11, "next")],
                                       None, None, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, restored, router, history, follow_up))
    assert "Chatting in <i>hello</i>" in follow_up.await_args_list[1].args[1]["text"]
    assert start.call_args.args[0] == item
    assert [row["telegram_message_key"] for row in history.read(item, strict=True)] == [
        replay_key(state, 109), replay_key(state, 111)]


@pytest.mark.parametrize("after_append", [False, True])
def test_expired_offset_reused_update_keeps_both_messages(tmp_path, server, monkeypatch, ready_chat, after_append):
    router, history = server
    path = tmp_path / tg.STATE
    monkeypatch.setattr(router.sessions, "connection", Mock(return_value="test"))
    monkeypatch.setattr(router, "_ensure_session", AsyncMock(side_effect=ValueError("offline")))
    first = AsyncMock(side_effect=[[incoming(9, "first", message_id=70)], None, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, tg.State.load(path), router, history, first))
    state = tg.State.load(path)
    state.claimed_at -= 8 * 86400
    paths.write_json(path, asdict(state))

    second = AsyncMock(side_effect=[[incoming(9, "second", message_id=71)], asyncio.CancelledError])
    if not after_append:
        monkeypatch.setattr(tg, "process", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tg.poll(tmp_path, tg.State.load(path), router, history, second))
    assert second.await_args_list[0].args[1]["offset"] == 0
    assert [row["text"] for row in history.read(state.item)] == (["first", "second"] if after_append else ["first"])
    asyncio.run(tg.poll(tmp_path, tg.State.load(path), router, history, AsyncMock(side_effect=tg.BotError(401))))
    assert [(row["text"], row["telegram_message_key"]) for row in history.read(state.item, strict=True)] == [
        ("first", replay_key(state, 70)), ("second", replay_key(state, 71))]
    assert tg.State.load(path).pending is None


@pytest.mark.parametrize("apparent_age", [60, 8 * 86400])
def test_restart_accepts_new_telegram_sequence(tmp_path, binding, monkeypatch, apparent_age):
    state, _ = binding
    state.offset = 10000
    state.claimed_at = int(time.time()) - apparent_age
    process = AsyncMock()
    monkeypatch.setattr(tg, "process", process)
    api = AsyncMock(side_effect=[[incoming(3)], tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, state, None, None, api))
    assert [c.args[1]["offset"] for c in api.await_args_list] == [0, 4]
    process.assert_awaited_once()


@pytest.mark.parametrize("jump", [8 * 86400, -1])
@pytest.mark.parametrize("before_selection", [False, True])
def test_sleep_before_request_write_preserves_fresh_low_id(tmp_path, binding, monkeypatch, jump, before_selection):
    state, _ = binding
    clock = Mock()
    clock.time.return_value = state.claimed_at = 1_000_000
    state.offset = 100
    monkeypatch.setattr(tg, "time", clock)
    process = AsyncMock()
    monkeypatch.setattr(tg, "process", process)
    pending = [incoming(3, message_id=201)]
    offsets = []
    attempts = []

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            attempts.append(request)
            if len(attempts) == 2 and not before_selection:
                clock.time.return_value += jump
            try:
                offset = json.loads(await request.aread())["offset"]
            except tg.StaleOffset:
                # A correction can end between the aborted write and the retry.
                clock.time.return_value = state.claimed_at
                raise
            offsets.append(offset)
            if len(attempts) == 1:
                if before_selection:
                    clock.time.return_value += jump
                return httpx.Response(200, json={"ok": True, "result": [incoming(99)]})
            pending[:] = [update for update in pending if update["update_id"] >= offset]
            if not pending:
                return httpx.Response(401)
            return httpx.Response(200, json={"ok": True, "result": pending})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", Transport)
    asyncio.run(tg.run(tmp_path, state, Mock(shutdown_requested=False), None))
    assert offsets == [0, 0, 4]
    assert len(attempts) == (3 if before_selection else 4)
    assert process.await_count == 2
    assert process.await_args.args[1].offset == 4


def test_poll_processes_returned_batch_after_clock_jump(tmp_path, binding, monkeypatch):
    state, _ = binding
    clock = Mock()
    clock.time.return_value = state.claimed_at = 1_000_000
    state.offset = 100
    monkeypatch.setattr(tg, "time", clock)
    write = Mock(wraps=paths.write_json)
    monkeypatch.setattr(paths, "write_json", write)
    process = AsyncMock()
    monkeypatch.setattr(tg, "process", process)
    offsets = []

    async def api(method, data, *, claimed_at=None):
        offsets.append(data["offset"])
        if len(offsets) == 1:
            batch = [incoming(100)]
            await asyncio.sleep(0)
            clock.time.return_value += 2 * 86400
            return batch
        if len(offsets) == 2:
            return [incoming(3, message_id=202)]
        raise tg.BotError(401)

    asyncio.run(tg.poll(tmp_path, state, None, None, api))
    assert offsets == [0, 0, 4]
    assert [call.args[1]["offset"] for call in write.call_args_list] == [101, 101, 4, 4]
    assert [(c.args[0][:2], c.args[1].offset) for c in process.await_args_list] == [
        (("hello", ""), 101), (("hello", ""), 4)]


def test_slow_first_update_does_not_refresh_batch_checkpoint(tmp_path, binding, monkeypatch):
    state, _ = binding
    clock = Mock()
    clock.time.return_value = 1_000_000
    monkeypatch.setattr(tg, "time", clock)
    checkpoints = []
    async def process(update, claimed, *args):
        checkpoints.append((claimed.offset, claimed.claimed_at))
        if claimed.offset == 101:
            clock.time.return_value += 8 * 86400
    monkeypatch.setattr(tg, "process", process)
    api = AsyncMock(side_effect=[[incoming(100), incoming(101)], [incoming(3, message_id=202)], tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, state, None, None, api))
    assert [c.args[1]["offset"] for c in api.await_args_list] == [0, 0, 4]
    assert checkpoints == [(101, 1_000_000), (102, 1_000_000), (4, clock.time.return_value)]


def test_missing_checkpoint_fields_fail_closed(tmp_path, binding):
    path = tmp_path / tg.STATE
    record = json.loads(path.read_text())
    del record["offset"]
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="checkpoint"):
        tg.State.load(path)


def test_bot_api_transport_redacts_token_and_preserves_other_http_logs(caplog):
    caplog.set_level("DEBUG")
    payload = {"offset": 7, "timeout": 6, "allowed_updates": ["message"]}
    responses = [httpx.Response(200, json={"ok": True, "result": []}),
                 httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 9}})]
    def respond(request):
        assert str(request.url) == "https://api.telegram.org/bot123:fixture/getUpdates"
        assert request.method == "POST" and json.loads(request.content) == payload
        if responses:
            return responses.pop(0)
        raise httpx.ReadError(str(request.url))

    async def run():
        async with httpx.MockTransport(respond) as transport:
            async def call():
                return await tg.call(transport, "123:fixture", "getUpdates", payload)
            assert await call() == []
            with pytest.raises(tg.BotError) as failure:
                await call()
            assert failure.value.code == 429 and failure.value.retry_after == 9
            with pytest.raises(RuntimeError) as failure:
                await call()
            assert "fixture" not in str(failure.value)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
            await client.get("https://example.test/unrelated")
    asyncio.run(run())
    assert "fixture" not in caplog.text and "https://example.test/unrelated" in caplog.text


def test_disconnect_after_workspace_move(tmp_path, monkeypatch, capsys, telegram_date):
    original, moved = tmp_path / "original", tmp_path / "moved"
    (original / ".roosta").mkdir(parents=True)
    entries = {}
    store = Mock()
    store.set_password.side_effect = lambda service, key, token: entries.update({(service, key): token})
    store.get_password.side_effect = lambda service, key: entries.get((service, key))
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: store)
    monkeypatch.setattr(tg.getpass, "getpass", lambda _: "123:fixture")
    assert tg.command("configure", original, 42) == 0
    original.rename(moved)
    assert tg.command("disconnect", moved, None) == 0
    assert not (moved / tg.STATE).exists()
    assert entries == {(tg.SERVICE, tg.account(original, 42)): "123:fixture"}
    store.delete_password.assert_not_called()
    output = capsys.readouterr().out
    assert "No token found" in output and "BotFather" in output and "old Roosta Telegram entry" in output


@pytest.mark.parametrize("skew", [86400, -86400])
def test_first_message_after_configure_passes_date_cutoff(tmp_path, monkeypatch, telegram_date, skew):
    (tmp_path / ".roosta").mkdir()
    clock = Mock()
    clock.time.return_value = 100 + skew
    clock.monotonic.return_value = 37.25
    def advance(seconds):
        clock.monotonic.return_value += seconds
    clock.sleep.side_effect = advance
    monkeypatch.setattr(tg, "time", clock)
    monkeypatch.setattr(tg.getpass, "getpass", lambda _: "123:fixture")
    monkeypatch.setattr(tg.ai_connections, "_keyring", lambda: Mock(get_password=lambda *_: None))
    assert tg.command("configure", tmp_path, 42) == 0
    state = tg.State.load(tmp_path / tg.STATE)
    assert state.since == 100
    api = AsyncMock()
    clock.sleep.assert_called_once_with(1)
    for date in (99, 100, 101):
        update = incoming_command(1, "/help")
        update["message"]["date"] = date
        asyncio.run(process(update, state, tmp_path, None, None, api))
        if date <= 100:
            api.assert_not_awaited()
        else:
            api.assert_awaited_once()
            assert api.await_args.args[1]["text"] == tg.HELP


def test_signal_prevents_already_scheduled_actor_start(server, monkeypatch):
    router, _ = server
    actor = Mock()
    monkeypatch.setattr(tg, "call", AsyncMock(side_effect=tg.BotError(401)))
    monkeypatch.setattr(router, "run_turn", actor)
    async def run():
        async with app.lifespan(app.app):
            backend = app.RoostaServer(uvicorn.Config(app.app))
            router.start_turn("chat:123456789abc", {}, "already admitted")
            backend.handle_exit(signal.SIGTERM, None)
            await asyncio.sleep(0)
        actor.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize("session_ready", [True, False], ids=["ready-before-cancel", "still-waiting"])
def test_signal_during_session_creation(server, monkeypatch, fake_chat_connection, sig, session_ready):
    router, _ = server
    monkeypatch.setattr(tg, "call", AsyncMock(side_effect=tg.BotError(401)))
    actor = Mock()
    monkeypatch.setattr(chat.ai_backend, "stream", actor)

    async def run():
        entered, ready = asyncio.Event(), asyncio.Event()
        cleaning, finish_cleanup, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def new_session(*args):
            entered.set()
            try:
                await ready.wait()
            except asyncio.CancelledError:
                cleaning.set()
                await asyncio.wait_for(finish_cleanup.wait(), 1)
                cleaned.set()
                raise
            return "sid"

        monkeypatch.setattr(chat.ai_backend, "new_session", new_session)
        async with app.lifespan(app.app):
            backend = app.RoostaServer(uvicorn.Config(app.app))
            router.start_turn("item", {}, "first")
            task = router._active_runs["item"]
            assert router.start_turn("item", {}, "queued").queued
            await asyncio.wait_for(entered.wait(), 1)
            if session_ready:
                ready.set()
            backend.handle_exit(sig, None)
            if session_ready:
                await asyncio.sleep(0)
                assert not cleaning.is_set()
            else:
                await asyncio.wait_for(cleaning.wait(), 1)
                asyncio.get_running_loop().call_soon(finish_cleanup.set)
        assert task.cancelled() and not router.active_items()
        assert cleaned.is_set() == (not session_ready)
        actor.assert_not_called()

    asyncio.run(run())


def test_zero_offset_replay_after_chat_switch(tmp_path, server, monkeypatch, ready_chat):
    router, history = server
    path = tmp_path / tg.STATE
    clock = Mock()
    clock.time.return_value = 1_000_000
    monkeypatch.setattr(tg, "time", clock)
    reply = AsyncMock(return_value="reply")
    monkeypatch.setattr(tg, "reply", reply)
    ignored = incoming(13)
    ignored["message"]["from"]["id"] = 43
    batch = [incoming(10), incoming_command(11, "/new"), incoming_command(12, "/help"), ignored]
    api = AsyncMock(side_effect=[batch, None, None, None, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, tg.State.load(path), router, history, api))
    saved = tg.State.load(path)
    selected = saved.item
    assert (saved.last_private_update, saved.last_private_message) == (12, 112)
    assert reply.await_args.args[1].item != selected

    clock.time.return_value += tg.OFFSET_EXPIRY
    api = AsyncMock(side_effect=[[*batch, incoming(14, "follow-up")], None, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, tg.State.load(path), router, history, api))
    assert api.await_args_list[0].args[1]["offset"] == 0
    assert [c.args[1]["text"] for c in api.await_args_list if c.args[0] == "sendMessage"] == ["reply"]
    assert reply.await_count == 2 and reply.await_args.args[1].item == selected
    assert tg.State.load(path).item == selected


@pytest.mark.parametrize("recovering", [False, True])
def test_setup_notice_lost_response_is_consumed(tmp_path, server, monkeypatch, recovering):
    router, history = server
    path = tmp_path / tg.STATE
    old = "chat:123456789abc"
    state = tg.State(42, 1, item=old)
    if recovering:
        state.offset, state.claimed_at = 10, int(time.time())
        state.last_private_update, state.last_private_message = 9, 109
        state.pending = {"new_item": state.new_item}
    paths.write_json(path, asdict(state))
    monkeypatch.setattr(tg, "ai_setup_item", lambda: {"title": "Connect your AI"})
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    sent, consumed = [], []
    def respond(request):
        data = json.loads(request.content)
        if request.url.path.endswith("/sendMessage"):
            sent.append(data["text"])
            consumed.append(tg.State.load(path).pending)
            if len(sent) == 1:
                raise httpx.ReadError("response lost after delivery")
        elif data["offset"] == 0:
            return httpx.Response(200, json={"ok": True, "result": [incoming_command(9, "/new")]})
        return httpx.Response(401)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: httpx.MockTransport(respond))
    for _ in range(2):
        asyncio.run(tg.run(tmp_path, tg.State.load(path), router, history))
    assert consumed == [None]
    assert len(sent) == 1 and "Connect your AI" in sent[0]
    assert tg.State.load(path).item == old and history.read_all() == {}


@pytest.mark.parametrize("damaged", [False, True])
def test_restore_during_unavailable_readiness(tmp_path, monkeypatch, damaged):
    path = tmp_path / tg.STATE
    transcript = tmp_path / "history.json"
    history = chat.ConversationHistoryStore(transcript)
    state = pending_new()
    proposed = state.new_item
    paths.write_json(path, asdict(state))
    checkpoint = path.read_bytes()
    entries = [{"role": "assistant", "text": tg.NEW_CHAT}]
    if damaged:
        entries.append(None)

    def restore():
        paths.write_json(transcript, {proposed: entries})
        return {"title": "Connect your AI"}

    monkeypatch.setattr(tg, "ai_setup_item", restore)
    if damaged:
        with pytest.raises(ValueError, match="Invalid conversation history"):
            asyncio.run(state.recover(history, path))
        assert path.read_bytes() == checkpoint
    else:
        assert asyncio.run(state.recover(history, path)) is None
        assert tg.State.load(path).item == proposed and state.pending is None
    assert json.loads(transcript.read_text()) == {proposed: entries}


def test_recovered_telegram_identity_stays_in_checkpoint(tmp_path, server, monkeypatch, fake_chat_connection):
    router, history = server
    item = "chat:123456789abc"
    message = "Hello from the private chat"
    user_id, message_id = 987654321012, 876543210123
    path = tmp_path / tg.STATE
    state = tg.State(user_id, 1, 10, 1, item, {"item": item, "message_id": message_id, "text": message},
                     last_private_update=9, last_private_message=message_id)
    paths.write_json(path, asdict(state))
    asyncio.run(tg.State.load(path).recover(history, path))
    saved = tg.State.load(path)
    assert (saved.user, saved.last_private_message, saved.pending) == (user_id, message_id, None)
    raw = (tmp_path / "history.json").read_text()
    assert state.message_key in raw
    visible = router.conversation_history(item)
    board = json.loads(asyncio.run(app.api_board(thread=[item])).body)
    assert board["chat_histories"][item] == visible
    assert [row["text"] for row in visible] == [message]
    assert "telegram_message_key" not in visible[0]
    follow_up = "Continue our chat"
    state.pending = {"item": item, "message_id": message_id + 1, "text": follow_up}
    prompts = []

    async def stream(run, prompt):
        prompts.append(prompt)
        yield '{"type":"assistant","timestamp_ms":1,"message":{"content":[{"type":"text","text":"Hi there."}]}}'

    monkeypatch.setattr(chat.ai_backend, "stream", stream)
    assert asyncio.run(tg.reply(router, state, follow_up, history)) == "Hi there."
    raw = (tmp_path / "history.json").read_text()
    follow_up_row, = [row for row in json.loads(raw)[item] if row["text"] == follow_up]
    assert follow_up_row["telegram_message_key"] == state.message_key
    prompt, = prompts
    assert item in prompt and message in prompt and follow_up in prompt
    assert "telegram_message_key" not in prompt and state.message_key not in prompt
    for output in (raw, json.dumps(board), json.dumps(visible), prompt):
        assert str(user_id) not in output and str(message_id) not in output and str(message_id + 1) not in output
        assert state.replay_secret not in output



@pytest.mark.parametrize("text,terminal", [(" hello ", "reply_end"), ("changed", "error")])
def test_keyed_turn_stops_before_session_on_replay(server, monkeypatch, text, terminal):
    router, history = server
    item = "chat:123456789abc"
    key = "a" * 64
    history.append(item, "user", "hello", telegram_message_key=key)
    monkeypatch.setattr(router.sessions, "connection", Mock(return_value="test"))
    session = AsyncMock()
    monkeypatch.setattr(router, "_ensure_session", session)

    async def turn():
        return [event async for event in router.run_turn(item, {"telegram_message_key": key}, text)]

    event, = asyncio.run(turn())
    assert event["kind"] == terminal
    if terminal == "error":
        assert "conflicting transcript text" in event["payload"]["reason"]
    session.assert_not_awaited()
    assert [row["text"] for row in history.read(item)] == ["hello"]


@pytest.mark.parametrize("interrupted", [False, True], ids=["telegram-rejects", "cancelled"])
def test_interrupted_switch_rejection_blocks_text_until_successful_new(tmp_path, server, monkeypatch, interrupted):
    router, history = server
    path = tmp_path / tg.STATE
    old = "chat:123456789abc"
    router.sessions.set(old, "old-session")
    monkeypatch.setattr(tg, "ai_setup_item", lambda: {"title": "Connect your AI"})
    rejected = AsyncMock(side_effect=[[incoming_command(8, "/new")], asyncio.CancelledError])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tg.poll(tmp_path, tg.State(42, 1, item=old), router, history, rejected))

    monkeypatch.setattr(tg, "ai_setup_item", lambda: None)
    reply = AsyncMock(return_value="ok")
    monkeypatch.setattr(tg, "reply", reply)
    checkpoint = path.read_bytes()
    follow_up = incoming(9, "private follow-up")
    blocked = AsyncMock(side_effect=[[follow_up], asyncio.CancelledError if interrupted else tg.BotError(401)])
    with pytest.raises(asyncio.CancelledError) if interrupted else nullcontext():
        asyncio.run(tg.poll(tmp_path, tg.State.load(path), router, history, blocked))
    assert "Send /new" in blocked.await_args.args[1]["text"]
    assert path.read_bytes() == checkpoint
    state = tg.State.load(path)
    assert state.switch_failed and state.pending is None and state.item == old
    assert history.read_all() == {}
    reply.assert_not_awaited()

    retry = AsyncMock(side_effect=[[follow_up, incoming_command(10, "/new"), incoming(11, "resending")],
                                 None, None, None, tg.BotError(401)])
    asyncio.run(tg.poll(tmp_path, state, router, history, retry))
    assert retry.await_args_list[1] == blocked.await_args
    selected = tg.State.load(path)
    assert not selected.switch_failed and selected.item != old
    reply.assert_awaited_once()
    assert (reply.await_args.args[1].item, reply.await_args.args[2]) == (selected.item, "resending")


@pytest.mark.parametrize("field", [
    "reply_to_message", "external_reply", "reply_to_story",
    "quote", "reply_to_checklist_task_id", "reply_to_poll_option_id",
])
def test_reply_after_chat_switch_declined_before_claiming_text(tmp_path, server, monkeypatch, ready_chat, field):
    router, history = server
    old = "chat:123456789abc"
    update = incoming(9, "revise the old draft")
    update["message"][field] = {"message_id": 103}
    reply = AsyncMock()
    monkeypatch.setattr(tg, "reply", reply)
    api = AsyncMock(side_effect=[[incoming_command(8, "/new"), update], None, asyncio.CancelledError])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tg.poll(tmp_path, tg.State(42, 1, item=old), router, history, api))
    assert "standalone message" in api.await_args.args[1]["text"]
    saved = tg.State.load(tmp_path / tg.STATE)
    assert saved.item != old and saved.pending is None and saved.offset == 10
    assert [row["text"] for row in history.read(saved.item)] == [tg.NEW_CHAT]
    reply.assert_not_awaited()


@pytest.mark.parametrize("case", ["recover-new", "first-text"])
def test_shutdown_reaps_readiness_probe_before_process_exit(tmp_path, case):
    env = {**os.environ, "HOME": str(tmp_path), "ROOSTA_WORKSPACE": str(tmp_path),
           "XDG_CONFIG_HOME": str(tmp_path), "PATH": str(tmp_path),
           "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
           "PYTHONPATH": str(Path(tg.__file__).resolve().parents[1])}
    helper = tmp_path / "claude"
    helper.write_text(f"#!{sys.executable}\nimport os, sys, time\nfrom pathlib import Path\n"
                      "assert sys.argv[1:] == ['--version']\n"
                      "Path('checking').write_text(str(os.getpid()))\ntime.sleep(10)\nprint('1.2.3')\n")
    helper.chmod(0o700)
    # asyncio.run joins the default executor after the Telegram task has exited.
    child = """
import asyncio, signal, sys, time
from dataclasses import asdict
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from roosta import ai_connections, paths, telegram as tg
from roosta.chat import ConversationHistoryStore

async def main():
    key = 'a' * 32
    paths.write_json(ai_connections.CONNECTIONS_FILE, {'default': key, 'connections': [
        dict(id=key, label='fixture', provider='anthropic', auth='api_key', connected=True)]})
    root = Path.cwd()
    history = ConversationHistoryStore(root / 'history.json')
    state = tg.State(42, 1, 2, int(time.time()), last_private_update=1, last_private_message=1)
    if sys.argv[1] == 'recover-new':
        state.pending = {'new_item': state.new_item}
        paths.write_json(root / tg.STATE, asdict(state))
        job = tg.start(root, Mock(), history)
    else:
        job = asyncio.create_task(tg.process(('hello', None, 0), state, root, None, history, AsyncMock()))
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, job.cancel)
    try:
        await job
    except asyncio.CancelledError:
        pass

asyncio.run(main())
"""
    proc = subprocess.Popen([sys.executable, "-c", child, case], cwd=tmp_path, env=env)
    marker = tmp_path / "checking"
    try:
        deadline = time.monotonic() + 5
        while not (marker.exists() and marker.stat().st_size):
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)
        proc.terminate()
        assert proc.wait(timeout=5) == 0
        with pytest.raises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_telegram_cancelled_reply_keeps_visible_partial_and_reason(server, monkeypatch):
    router, history = server
    item = "chat:123456789abc"
    state = tg.State(42, 1, item=item, pending={"item": item, "text": "hello", "message_id": 101})
    writing = asyncio.Event()

    async def turn(item_id, item, message, run_id):
        history.append(item_id, "user", message, telegram_message_key=item["telegram_message_key"])
        yield {"kind": "text", "text": 'Explained <<<STATE>>> syntax. <<<DONE>>>{"acted":'}
        writing.set()
        await asyncio.Future()

    monkeypatch.setattr(router, "run_turn", turn)

    async def scenario():
        answer = asyncio.create_task(tg.reply(router, state, "hello", history))
        await asyncio.wait_for(writing.wait(), 1)
        assert await router.cancel_turn(item, router.active_progress[item]["run_id"]) is None
        assert await answer == "Explained <<<STATE>>> syntax.\n\nReply interrupted. Completed actions still apply."

    asyncio.run(scenario())

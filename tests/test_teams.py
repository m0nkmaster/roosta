import asyncio
from dataclasses import asdict
import json
import time
from unittest.mock import AsyncMock, Mock

import pytest

from roosta import cli, paths, teams, telegram as tg
from roosta.chat import ConversationHistoryStore
from roosta.telegram_commands import Screen, button

from test_telegram_commands import office  # noqa: F401  (fixture)


class Notes:
    """A fake Notes to self chat. Each time the chat is quiet, the next scripted message arrives."""

    def __init__(self, script, next_id=1001):
        self.script, self.next_id = list(script), next_id
        self.messages, self.posts = [], []

    def add(self, content, **extra):
        self.messages.append({"id": str(self.next_id), "content": content, **extra})
        self.next_id += 1

    async def __call__(self, tool, timeout, **flags):
        assert flags["conversationId"] == teams.NOTES
        if tool == "send_message":
            self.posts.append((flags["contentType"], flags["content"]))
            server = str(self.next_id)
            self.add(flags["content"], clientMessageId="c" + server)
            return {"success": True, "serverMessageId": server, "messageId": "c" + server}
        assert tool == "wait_for_reply" and flags["includeSelf"] is True
        new = [m for m in self.messages if int(m["id"]) > int(flags["after"])]
        if not new and self.script:
            self.add(self.script.pop(0))
            new = self.messages[-1:]
        if not new or len(self.posts) > 20:
            raise asyncio.CancelledError  # script finished, or Roosta is answering itself: stop polling
        return {"success": True, "newMessages": new}


def run_poll(workspace, state, history, office_=None, router=None):
    router = router or Mock(shutdown_requested=False, sessions=Mock(has_item=lambda _: True))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(teams.poll(workspace, state, router, history, office_))


def bound(workspace, **fields):
    state = teams.State(1000, **fields)
    paths.write_json(workspace / teams.STATE, asdict(state))
    return state


def test_numbered_choices_pick_from_the_latest_menu_only(office, monkeypatch):
    office_, history = office
    monkeypatch.setattr(tg, "ai_setup_item", lambda: None)
    texts = []

    async def reply(router, state, text, history, context=None):
        assert state.pending == {"item": state.item, "text": text, "message_id": state.cursor}
        texts.append(text)
        return "**Hi** there"

    monkeypatch.setattr(tg, "reply", reply)
    notes = Notes(["/start", "1", "hello", "2", "!workers"])
    monkeypatch.setattr(teams, "msteams", notes)
    state = bound(office_.workspace)

    run_poll(office_.workspace, state, history, office_)

    kinds = [kind for kind, _ in notes.posts]
    assert kinds == ["html", "html", "markdown", "markdown", "html"]
    home, inbox, *_, workers = [content for _, content in notes.posts]
    assert "<b>1</b> · Inbox (2)" in home and "<b>Roosta</b>" in home
    assert "<b>Inbox</b>" in inbox and "<b>1</b> · ● Review PR 12" in inbox
    # After a chat reply a bare number is a message, not a pick; Roosta's own posts are never read back.
    assert texts == ["hello", "2"]
    assert "<b>Workers</b>" in workers
    saved = teams.State.load(office_.workspace / teams.STATE)
    assert saved.pending is None and saved.item.startswith("chat:") and saved.cursor == notes.next_id - 1
    assert saved.choices and saved.posting == []


def test_new_chat_and_unknown_numbers(office, monkeypatch):
    office_, history = office
    monkeypatch.setattr(tg, "ai_setup_item", lambda: None)
    notes = Notes(["/start", "42", "1", "/new"])
    monkeypatch.setattr(teams, "msteams", notes)
    state = bound(office_.workspace)

    run_poll(office_.workspace, state, history, office_)

    assert "There is no choice 42" in notes.posts[1][1]
    assert "<b>Inbox</b>" in notes.posts[2][1]  # the menu survives the notice
    assert notes.posts[3] == ("html", "<p>Started a new chat from Teams.</p>")
    saved = teams.State.load(office_.workspace / teams.STATE)
    assert history.read(saved.item) == [{"role": "assistant", "text": teams.NEW_CHAT, "at": history.read(saved.item)[0]["at"]}]


def test_unrecorded_post_hides_only_its_window(tmp_path, monkeypatch):
    (tmp_path / ".roosta").mkdir()
    now = int(time.time() * 1000)
    state = bound(tmp_path, posting=[now])
    state.since = now - 10_000
    notes = Notes([], next_id=now + 500)
    notes.add("Roosta's reply whose ID was lost")
    notes.next_id = now + teams.POST_WINDOW + 1
    notes.add("/help")
    monkeypatch.setattr(teams, "msteams", notes)

    run_poll(tmp_path, state, ConversationHistoryStore(tmp_path / "history.json"))

    assert len(notes.posts) == 1 and "Roosta in Teams" in notes.posts[0][1]
    assert state.posting == [] and state.cursor == notes.next_id - 1


@pytest.mark.parametrize("code, kept", [("AUTH_EXPIRED", 0), ("NETWORK_ERROR", 1)])
def test_failed_post_keeps_its_window_unless_teams_refused_it(tmp_path, monkeypatch, code, kept):
    state = bound(tmp_path)
    monkeypatch.setattr(teams, "msteams", AsyncMock(side_effect=teams.TeamsError("failed", code)))
    with pytest.raises(teams.TeamsError):
        asyncio.run(teams.post(state, tmp_path / teams.STATE, "<p>hi</p>", "html"))
    assert len(teams.State.load(tmp_path / teams.STATE).posting) == kept


def test_msteams_flags_and_failures(monkeypatch):
    calls = []

    def runner(output, error=None):
        async def run(argv, timeout):
            calls.append(argv)
            return 1, output, error
        return run

    monkeypatch.setattr(teams, "run_command", runner(json.dumps({"success": True, "messageId": "1"})))
    asyncio.run(teams.msteams("send_message", 5, content="--json -x", includeSelf=True, limit=1))
    assert calls[-1] == ["msteams", "send_message", "--json", "--content=--json -x", "--includeSelf", "--limit=1"]

    monkeypatch.setattr(teams, "run_command", runner(json.dumps({"success": False, "errorCode": "AUTH_EXPIRED"})))
    with pytest.raises(teams.TeamsError) as failed:
        asyncio.run(teams.msteams("thread", 5))
    assert failed.value.code == "AUTH_EXPIRED"
    monkeypatch.setattr(teams, "run_command", runner("", "'msteams' not found on PATH"))
    with pytest.raises(teams.TeamsError, match="not found"):
        asyncio.run(teams.msteams("thread", 5))


@pytest.mark.parametrize("output, reason, code", [
    ("not json", "returned unreadable output", ""),
    ("[]", "failed (no reason)", ""),
    ('{"success": "true"}', "failed (no reason)", ""),
    ('{"success": false, "errorCode": 42}', "failed (42)", ""),
])
def test_msteams_rejects_invalid_payloads(monkeypatch, output, reason, code):
    monkeypatch.setattr(teams, "run_command", AsyncMock(return_value=(0, output, None)))

    with pytest.raises(teams.TeamsError) as failed:
        asyncio.run(teams.msteams("thread", 5))

    assert str(failed.value) == f"msteams thread {reason}"
    assert failed.value.code == code


def test_screens_render_as_teams_html():
    screen = Screen("<b>Plan</b>\nline one\n\n<pre>a\nb</pre>\nafter",
                    [[button("‹ Home", "h"), button("<Next>", "d:x:2")],
                     [{"text": "PR", "url": "https://github.com/x/y/pull/1?a=1&b=2"}]], toast="Worker not found")
    content, choices = teams.render(screen)
    assert choices == {"1": "h", "2": "d:x:2"}
    assert content == ("<p><i>Worker not found</i><br><b>Plan</b><br>line one</p><pre><code>a\nb</code></pre>"
                       '<p>after<br><br><a href="https://github.com/x/y/pull/1?a=1&amp;b=2">PR</a><br><br>'
                       "<b>1</b> · ‹ Home<br><b>2</b> · &lt;Next&gt;</p>")


def test_checkpoint_rejects_mismatched_claims(tmp_path):
    path = tmp_path / teams.STATE
    good = teams.State(1000, cursor=1001, pending={"item": "chat:123456789abc", "text": "hi", "message_id": 1001})
    for bad in ({"cursor": 1002}, {"choices": {"0": "h"}}, {"sent": [1]}, {"since": 0}):
        paths.write_json(path, {**asdict(good), **bad})
        with pytest.raises(ValueError):
            teams.State.load(path)
    paths.write_json(path, asdict(good))
    assert teams.State.load(path) == good


def test_cli_connects_and_disconnect_recovers_a_claimed_message(tmp_path, monkeypatch, capsys):
    (tmp_path / ".roosta").mkdir()
    monkeypatch.setenv("ROOSTA_WORKSPACE", str(tmp_path))
    newest = 99_999_999_999_999
    monkeypatch.setattr(teams, "msteams", AsyncMock(return_value={"success": True, "messages": [{"id": str(newest)}]}))

    def run(action):
        return cli.main(["teams", action, "--workspace", str(tmp_path)])

    assert run("configure") == 0 and run("configure") == 1
    path = tmp_path / teams.STATE
    state = teams.State.load(path)
    assert state.since == newest and run("status") == 0
    state.claim(path, newest + 1, {"item": "chat:123456789abc", "text": "sent while stopping", "message_id": newest + 1})
    with tg.skills.ownership_lock(tmp_path, "skill-runner", wait=False):
        assert run("disconnect") == 1
    assert run("disconnect") == 0 and not path.exists()
    history = ConversationHistoryStore(".roosta/state/assistant/chat-history.json", workspace=tmp_path)
    assert [e["text"] for e in history.read("chat:123456789abc")] == ["sent while stopping"]
    assert "Teams disconnected" in capsys.readouterr().out

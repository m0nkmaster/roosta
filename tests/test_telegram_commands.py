import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import time
from unittest.mock import AsyncMock, Mock

import pytest

from roosta import app, chat, paths, telegram as tg, telegram_commands as tc
from roosta.board_state import BoardState
from roosta.chat_items import document_chat_item

ITEMS = [{"id": "gh-pr-12", "title": "Review PR 12", "why": "CI is green", "action_owner": "user",
          "links": [{"label": "PR", "url": "https://github.com/x/y/pull/12"}]},
         {"id": "mail-7", "title": "Reply to Alex", "documents": [{"label": "Draft", "path": "notes/draft.md"}]}]
WORKERS = [{"id": "assistant", "skill": "assistant", "nickname": "Ada", "status": "success",
            "last_run": "2026-12-04T09:00:00+00:00", "interval": 3600, "run_id": "",
            "last_output": {"summary": "Board refreshed"}},
           {"id": "inbox-watch", "skill": "inbox-watch", "status": "error", "last_error": "gh auth failed",
            "run_at": "08:30", "weekdays_only": True, "run_id": ""}]
RUNS = [{"kind": "skill", "task_id": "inbox-watch", "status": "error", "summary": "gh auth failed",
         "finished": "2026-12-04T08:31:00+00:00"},
        {"kind": "chat", "task_id": "", "status": "success", "summary": "not a worker"},
        {"kind": "skill", "task_id": "assistant", "status": "success", "summary": "Board refreshed",
         "finished": "2026-12-04T09:01:00+00:00"}]


def command(uid, text, date=None):
    return {"update_id": uid, "message": {
        "date": date or int(time.time()), "text": text, "message_id": uid + 100,
        "from": {"id": 42, "is_bot": False}, "chat": {"id": 42, "type": "private"},
        "entities": [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]}}


@pytest.fixture
def office(tmp_path, monkeypatch):
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes/draft.md").write_text("# Draft reply\n\nThanks Alex, the budget looks right.\n")
    (tmp_path / "projects/apollo").mkdir(parents=True)
    (tmp_path / "projects/apollo/README.md").write_text("# Apollo\n\nLaunch plan.\n")
    (tmp_path / "projects/apollo/plan.md").write_text("# Plan\n\n" + "Step.\n" * 1200)
    (tmp_path / "private").mkdir()
    (tmp_path / "private/secret.md").write_text("# Secret budget\n")
    (tmp_path / "outside.md").write_text("# Outside\n")
    (tmp_path / "notes/link.md").symlink_to(tmp_path / "private/secret.md")
    monkeypatch.setattr(tg, "ai_setup_item", Mock(side_effect=AssertionError("read commands need no AI")))
    history = chat.ConversationHistoryStore(tmp_path / "history.json")
    board = BoardState(tmp_path / "board", history)

    def lanes(states):
        handled, snoozed = board.handled(), board.snoozed()
        current = [i for i in ITEMS if i["id"] not in handled]
        return ([i for i in current if i["id"] not in snoozed],
                [{**i, "snoozed_until": snoozed[i["id"]]["until"]} for i in current if i["id"] in snoozed])

    def chat_item(item_id):
        if item_id.startswith("doc:"):
            return document_chat_item(item_id, tmp_path)
        return next((i for i in ITEMS if i["id"] == item_id), None) or (
            {"id": item_id} if chat.is_general_chat_id(item_id) else None)

    paths.write_json(tmp_path / tg.STATE, asdict(tg.State(42, 1)))
    return tc.Office(tmp_path, Mock(get_states=lambda: WORKERS), board, Mock(recent=lambda n: RUNS),
                     lanes, chat_item, tmp_path / "archived.json"), history


def say(office, history, *texts, state=None, date=None):
    office_, root = office, office.workspace
    state = state or tg.State.load(root / tg.STATE)
    api = AsyncMock()

    async def run():
        for uid, text in enumerate(texts, 1):
            await tg.process(tg.private_message(command(uid, text, date), state), state, root, None, history,
                             api, office_)
    asyncio.run(run())
    return [c.args[1]["text"] for c in api.await_args_list], state


def test_menu_registers_every_command():
    api = AsyncMock()
    asyncio.run(tg.register_menu(api))
    method, payload = api.await_args.args
    assert method == "setMyCommands" and payload["scope"] == {"type": "all_private_chats"}
    names = {c["command"] for c in payload["commands"]}
    assert names == {c.removeprefix("/") for c in tc.COMMANDS} | {"chat", "new", "help"}
    asyncio.run(tg.register_menu(AsyncMock(side_effect=tg.BotError(400))))  # never stops polling


def test_unknown_and_malformed_commands_never_reach_the_model(office):
    office_, history = office
    reply = AsyncMock()
    tg_reply, tg.reply = tg.reply, reply
    try:
        answers, state = say(office_, history, "/approve now", "/done", "/snooze", "/worker", "/doc@RoostaBot")
    finally:
        tg.reply = tg_reply
    reply.assert_not_awaited()
    assert answers == ["Unknown command /approve. Send /help for the list.", tc.USAGE["/done"],
                       tc.USAGE["/snooze"], tc.USAGE["/worker"], tc.USAGE["/doc"]]
    assert state.item == "" and history.read_all() == {}


def test_status_workers_and_updates(office):
    office_, history = office
    (status, workers, worker, updates, filtered), _ = say(
        office_, history, "/status", "/workers", "/worker ADA", "/updates", "/updates inbox-watch")
    assert "Needs attention: inbox-watch (inbox-watch): error" in status and "Inbox: 2 open, 0 later" in status
    assert "Telegram chat: none yet" in status
    assert workers.splitlines()[:2] == ["assistant – Ada (assistant): success, last run " + tc.when(WORKERS[0]["last_run"]),
                                        "inbox-watch – inbox-watch (inbox-watch): error, not run yet"]
    assert "Schedule: every 1h" in worker and "Latest result: Board refreshed" in worker
    assert updates.index("Ada (assistant)") < updates.index("inbox-watch (inbox-watch)") and "not a worker" not in updates
    assert "Ada" not in filtered and "gh auth failed" in filtered


def test_references_are_stable_and_stale_ones_do_nothing(office):
    office_, history = office
    first = tc.ref("i", "gh-pr-12")
    (inbox, item, stale, done, again), _ = say(
        office_, history, "/inbox", f"/item {first}", "/done i000000", f"/done {first}", f"/done {first}")
    assert inbox.startswith(f"{first} Review PR 12 – user\n{tc.ref('i', 'mail-7')} Reply to Alex")
    assert "https://github.com/x/y/pull/12" in item and f"/done {first}" in item
    assert stale.startswith("No open item matches i000000") and list(office_.board.handled()) == ["gh-pr-12"]
    assert done == "Closed Review PR 12. Its conversation stays in Chats."
    assert again.startswith("No open item matches")  # a repeat cannot close the next item
    assert tc.find("i" + "0" * 6, "i", ["a", "b"]) is None


def test_snooze_counts_from_message_time(office):
    office_, history = office
    sent = int(datetime(2026, 12, 4, 10, tzinfo=timezone.utc).timestamp())
    key = tc.ref("i", "mail-7")
    (bad, ok, inbox), _ = say(office_, history, f"/snooze {key} 9y", f"/snooze {key} 2h", "/inbox", date=sent)
    assert bad == tc.USAGE["/snooze"]
    until = office_.board.snoozed()["mail-7"]["until"]
    assert datetime.fromisoformat(until) == datetime.fromtimestamp(sent, timezone.utc) + timedelta(hours=2)
    assert ok.startswith("Snoozed Reply to Alex until") and "1 later" in inbox


def test_reading_never_moves_the_chat_but_select_does(office):
    office_, history = office
    general = "chat:aaaaaaaaaaaa"
    history.append(general, "user", "plan my week")
    history.append("gh-pr-12", "user", "what changed?")
    history.append("gh-pr-12", "assistant", "Two files.")
    state = tg.State.load(office_.workspace / tg.STATE)
    state.item = general
    paths.write_json(office_.workspace / tg.STATE, asdict(state))
    item_ref = tc.ref("i", "gh-pr-12")
    before = history.read_all()
    (chats, read, status), state = say(office_, history, "/chats", f"/history {item_ref}", "/status", state=state)
    assert f"{tc.ref('c', general)} plan my week" in chats and "← Telegram chat" in chats
    assert read.startswith("Review PR 12\n\nRoosta: Two files.\nYou: what changed?") and f"/chat {item_ref}" in read
    assert state.item == general and history.read_all() == before
    assert tg.State.load(office_.workspace / tg.STATE).item == general

    (selected,), state = say(office_, history, f"/chat {item_ref}", state=state)
    assert selected.startswith(f"Now chatting in: Review PR 12 ({item_ref})")
    assert tg.State.load(office_.workspace / tg.STATE).item == "gh-pr-12" == state.item

    contexts = []

    async def reply(router, state, text, history, context=None):
        contexts.append(context)
        return "ok"
    tg_reply, tg.reply = tg.reply, reply
    try:
        state.pending = {"item": state.item, "text": "approve it?", "message_id": 1}
        asyncio.run(tg.process(("approve it?", "", 0), state, office_.workspace,
                               Mock(sessions=Mock(has_item=lambda _: True)), history, AsyncMock(), office_))
    finally:
        tg.reply = tg_reply
    assert contexts == [ITEMS[0]]


def test_documents_search_and_pages_respect_visibility(office):
    office_, history = office
    plan = tc.ref("d", "projects/apollo/plan.md")
    (found, hidden, page1, page2, secret, link, missing), _ = say(
        office_, history, "/search budget", "/search secret", f"/doc {plan}", f"/doc {plan} 2",
        "/doc private/secret.md", "/doc notes/link.md", "/doc d000000")
    assert found.startswith(f"{tc.ref('d', 'notes/draft.md')} Draft reply – notes/draft.md")
    assert hidden == "No documents match secret."
    assert page1.startswith("Apollo — Plan\nprojects/apollo/plan.md") and f"/doc {plan} 2 for more" in page1
    assert len(page1) < 4096 and "Page 2 of" in page2
    assert secret.startswith("Cannot show private/secret.md") and link.startswith("Cannot show notes/link.md")
    assert missing.startswith("No document matches")


def test_projects_and_document_chat(office):
    office_, history = office
    (listing,), _ = say(office_, history, "/projects")
    key = listing.split()[0]
    (detail, selected), state = say(office_, history, f"/project {key}", "/chat projects/apollo/plan.md")
    assert listing.startswith(f"{key} Apollo – 2 document(s)")
    assert f"{tc.ref('d', 'projects/apollo/plan.md')} Apollo — Plan" in detail
    assert selected.startswith("Now chatting in: projects/apollo/plan.md") and state.item == "doc:projects/apollo/plan.md"
    (refused,), state = say(office_, history, "/chat private/secret.md", state=state)
    assert refused.startswith("No conversation matches") and state.item == "doc:projects/apollo/plan.md"


def test_selected_conversation_survives_restart_validation(tmp_path):
    for item in ("gh-pr-12", "doc:notes/a.md", "worker:assistant"):
        paths.write_json(tmp_path / tg.STATE, asdict(tg.State(42, 1, item=item)))
        assert tg.State.load(tmp_path / tg.STATE).item == item
    for item in ("roosta-setup", "hire:abc", " padded", "x" * 521):
        paths.write_json(tmp_path / tg.STATE, asdict(tg.State(42, 1, item=item)))
        with pytest.raises(ValueError):
            tg.State.load(tmp_path / tg.STATE)


def test_app_resolves_only_continuable_conversations():
    assert app.chat_context("chat:aaaaaaaaaaaa")["id"] == "chat:aaaaaaaaaaaa"
    assert app.chat_context("roosta-ai-setup") is None and app.chat_context("hire:abc") is None
    assert app.chat_context("doc:private/secret.md") is None

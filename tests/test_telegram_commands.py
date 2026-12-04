import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import time
from unittest.mock import AsyncMock, Mock

import pytest

from roosta import app, chat, paths, telegram as tg, telegram_commands as tc
from roosta.board import snooze_deadline
from roosta.board_state import BoardState
from roosta.chat_items import document_chat_item

ITEMS = [{"id": "gh-pr-12", "title": "Review PR 12", "why": "CI is green", "action_owner": "user", "new": True,
          "links": [{"label": "PR", "url": "https://github.com/x/y/pull/12"}, {"label": "Bad", "url": "file:///etc"}]},
         {"id": "mail-7", "title": "Reply to Alex", "documents": [{"label": "Draft", "path": "notes/draft.md"}]}]
WORKERS = [{"id": "assistant", "skill": "assistant", "nickname": "Ada", "status": "success",
            "last_run": "2026-12-04T09:00:00+00:00", "interval": 3600, "run_id": "",
            "last_output": {"summary": "Board refreshed"}},
           {"id": "inbox-watch", "skill": "inbox-watch", "nickname": "Hannah", "status": "error",
            "last_error": "gh auth failed", "run_at": "08:30", "weekdays_only": True, "run_id": ""}]
# Oldest first, as the activity log returns them.
RUNS = [{"kind": "skill", "task_id": "assistant", "status": "error", "summary": "Couldn't reach the AI provider",
         "finished": "2026-12-04T08:00:00+00:00"},
        {"kind": "skill", "task_id": "inbox-watch", "status": "error", "summary": "gh auth failed",
         "finished": "2026-12-04T08:31:00+00:00"},
        {"kind": "chat", "task_id": "", "status": "success", "summary": "not a worker"},
        {"kind": "skill", "task_id": "assistant", "status": "success", "summary": "Board refreshed",
         "finished": "2026-12-04T09:01:00+00:00"}]


def command(uid, text, date=None):
    return {"update_id": uid, "message": {
        "date": date or int(time.time()), "text": text, "message_id": uid + 100,
        "from": {"id": 42, "is_bot": False}, "chat": {"id": 42, "type": "private"},
        "entities": [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]}}


def tapped(uid, data, *, user=42, date=1):
    return {"update_id": uid, "callback_query": {
        "id": f"q{uid}", "data": data, "chat_instance": "x", "from": {"id": user, "is_bot": False},
        "message": {"message_id": 7, "date": date, "chat": {"id": 42, "type": "private"}}}}


def labels(screen):
    return [b["text"] for row in screen.buttons for b in row]


def data_for(screen, text):
    return next(b["callback_data"] for row in screen.buttons for b in row if b["text"] == text)


@pytest.fixture
def office(tmp_path, monkeypatch):
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes/draft.md").write_text("# Draft reply\n\nThanks Alex, the **budget** looks right.\n")
    (tmp_path / "projects/apollo").mkdir(parents=True)
    (tmp_path / "projects/apollo/README.md").write_text("# Apollo\n\nLaunch plan.\n")
    (tmp_path / "projects/apollo/plan.md").write_text("# Plan\n\n" + "Step <one> & two.\n" * 400)
    (tmp_path / "private").mkdir()
    (tmp_path / "private/secret.md").write_text("# Secret budget\n")
    (tmp_path / "notes/link.md").symlink_to(tmp_path / "private/secret.md")
    monkeypatch.setattr(tg, "ai_setup_item", Mock(side_effect=AssertionError("screens need no AI")))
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


def state_of(office):
    return tg.State.load(office.workspace / tg.STATE)


def typed(office, history, text, state=None, date=None):
    state = state or state_of(office)
    return asyncio.run(tc.command(text.split()[0], text.split()[1:], state, office, None, history,
                                  date or int(time.time())))


def tap(office, history, data, state=None):
    return asyncio.run(tc.tap(data, state or state_of(office), office, None, history))


def test_menu_registers_the_main_commands():
    api = AsyncMock()
    asyncio.run(tg.register_menu(api))
    method, payload = api.await_args.args
    assert method == "setMyCommands" and payload["scope"] == {"type": "all_private_chats"}
    assert {c["command"] for c in payload["commands"]} == {
        "start", "inbox", "updates", "workers", "run", "chats", "projects", "search", "new", "help"}
    asyncio.run(tg.register_menu(AsyncMock(side_effect=tg.BotError(400))))  # never stops polling


def test_unknown_and_malformed_commands_never_reach_the_model(office, monkeypatch):
    office_, history = office
    reply = AsyncMock()
    monkeypatch.setattr(tg, "reply", reply)
    api = AsyncMock()
    state = state_of(office_)

    async def run():
        for uid, text in enumerate(("/approve now", "/done", "/snooze PR", "/worker", "/doc@RoostaBot"), 1):
            await tg.process(tg.private_message(command(uid, text), state), state, office_.workspace, None,
                             history, api, office_)
    asyncio.run(run())
    reply.assert_not_awaited()
    assert [c.args[1]["text"] for c in api.await_args_list] == [
        "Unknown command /approve. Send /help for the list.", tc.USAGE["/done"], tc.USAGE["/snooze"],
        tc.USAGE["/worker"], tc.USAGE["/doc"]]
    assert all(c.args[1]["parse_mode"] == "HTML" for c in api.await_args_list)
    assert state.item == "" and history.read_all() == {}


def test_home_and_workers(office):
    office_, history = office
    home = typed(office_, history, "/start")
    assert "Inbox: 2 open" in home.text and "Workers: ⚠ Hannah needs attention" in home.text
    assert labels(home) == ["Inbox (2)", "Updates", "Workers", "Chats", "Projects", "Search"]
    workers = tap(office_, history, data_for(home, "Workers"))
    assert labels(workers)[:2] == ["⚠ Hannah", "✓ Ada"]  # attention first
    ada = tap(office_, history, data_for(workers, "✓ Ada"))
    assert "Schedule: every 1h" in ada.text and "Board refreshed" in ada.text
    assert labels(ada) == ["▶ Run now", "Run history", "💬 1:1 chat", "‹ Workers"]
    runs = tap(office_, history, data_for(ada, "Run history"))
    assert runs.text.index("Board refreshed") < runs.text.index("Couldn't reach")
    assert typed(office_, history, "/worker hannah").text.startswith("<b>Hannah</b>")


def test_run_queues_a_worker_once(office, monkeypatch):
    office_, history = office
    states = [dict(s) for s in WORKERS]
    office_.runner = Mock(get_states=lambda: states, trigger=Mock(return_value=True))
    hannah = typed(office_, history, "/worker hannah")
    run = tap(office_, history, data_for(hannah, "▶ Run now"))
    office_.runner.trigger.assert_called_once_with("inbox-watch")
    assert run.toast == "Run requested" and "<b>Hannah</b>" in run.text

    states[1]["queued"] = True
    assert typed(office_, history, "/run Hannah").toast == "Already queued"
    states[0]["status"] = "running"
    assert typed(office_, history, "/run ada").toast == "Already running"
    assert typed(office_, history, "/run").text == tc.USAGE["/run"]
    office_.runner.trigger.assert_called_once()  # nothing else asked for a run
    office_.runner.trigger.return_value = False
    states[1]["queued"] = False
    assert typed(office_, history, "/run hannah").toast == "Could not start"


def test_updates_show_latest_per_worker_with_failures_first(office):
    office_, history = office
    screen = typed(office_, history, "/updates")
    assert screen.text.index("Hannah") < screen.text.index("Ada")
    assert "Couldn't reach" not in screen.text  # Ada's later success replaces the failure
    assert "not a worker" not in screen.text and labels(screen)[:2] == ["Hannah ›", "Ada ›"]


def test_inbox_taps_resolve_stable_references_and_stale_ones_do_nothing(office):
    office_, history = office
    inbox = tap(office_, history, "i:1")
    assert labels(inbox) == ["● Review PR 12", "Reply to Alex", "‹ Home"]
    review = tap(office_, history, data_for(inbox, "● Review PR 12"))
    assert "CI is green" in review.text
    assert labels(review) == ["💬 Chat about it", "✓ Done", "Snooze 1h", "Tomorrow", "Monday", "PR", "‹ Inbox"]
    assert review.buttons[2] == [{"text": "PR", "url": "https://github.com/x/y/pull/12"}]

    stale = tap(office_, history, "dn:i000000")
    assert stale.toast == "No longer open" and office_.board.handled() == {}
    done = data_for(review, "✓ Done")
    closed = tap(office_, history, done)
    assert closed.text.startswith("✓ Closed <b>Review PR 12</b>") and list(office_.board.handled()) == ["gh-pr-12"]
    assert labels(closed) == ["Reply to Alex", "‹ Home"]
    assert tap(office_, history, done).toast == "No longer open"  # a repeat cannot close the next item


def test_snooze_presets_and_typed_durations(office):
    office_, history = office
    review = typed(office_, history, "/item review")
    snoozed = tap(office_, history, data_for(review, "Tomorrow"))
    until = datetime.fromisoformat(office_.board.snoozed()["gh-pr-12"]["until"])
    assert until == datetime.fromisoformat(snooze_deadline("tomorrow")) and snoozed.toast == "Snoozed"
    assert "1 later" in snoozed.text

    sent = int(datetime(2026, 12, 4, 10, tzinfo=timezone.utc).timestamp())
    assert typed(office_, history, "/snooze alex 9y").text == tc.USAGE["/snooze"]
    typed(office_, history, "/snooze alex 2h", date=sent)
    until = office_.board.snoozed()["mail-7"]["until"]
    assert datetime.fromisoformat(until) == datetime.fromtimestamp(sent, timezone.utc) + timedelta(hours=2)


def test_reading_never_moves_the_chat_but_continue_does(office, monkeypatch):
    office_, history = office
    general = "chat:aaaaaaaaaaaa"
    history.append(general, "user", "plan my week")
    history.append("gh-pr-12", "user", "what changed?")
    history.append("gh-pr-12", "assistant", "Two **files**.")
    state = state_of(office_)
    state.item = general
    paths.write_json(office_.workspace / tg.STATE, asdict(state))
    before = history.read_all()

    chats = tap(office_, history, "c:1", state)
    assert any(label.startswith("▶ plan my week") for label in labels(chats))
    item = tap(office_, history, data_for(tap(office_, history, "i:1", state), "● Review PR 12"), state)
    assert "Two **files**." in item.text
    read = asyncio.run(tc.command("/history", ["review"], state, office_, None, history, 0))
    assert "<b>You:</b> what changed?" in read.text and "💬 Continue here" in labels(read)
    assert history.read_all() == before and state_of(office_).item == general

    api = AsyncMock()
    tap_update = tapped(5, data_for(item, "💬 Chat about it"))
    asyncio.run(tg.process_tap(tg.private_tap(tap_update, state), state, office_.workspace, None, history, api,
                               office_))
    (answer, toast), (send, message) = [c.args for c in api.await_args_list]
    assert (answer, toast) == ("answerCallbackQuery", {"callback_query_id": "q5", "text": "Switched chat"})
    assert send == "sendMessage" and message["text"].startswith("Now chatting in <b>Review PR 12</b>")
    assert state_of(office_).item == "gh-pr-12" == state.item

    contexts = []

    async def reply(router, state, text, history, context=None):
        contexts.append(context)
        return "**ok**"
    monkeypatch.setattr(tg, "reply", reply)
    api = AsyncMock()
    state.pending = {"item": state.item, "text": "approve it?", "message_id": 1}
    asyncio.run(tg.process(("approve it?", "", 0), state, office_.workspace,
                           Mock(sessions=Mock(has_item=lambda _: True)), history, api, office_))
    assert contexts == [ITEMS[0]] and api.await_args.args[1]["text"] == "<b>ok</b>"


def test_typed_names_pick_one_target_or_ask(office):
    office_, history = office
    history.append("chat:aaaaaaaaaaaa", "user", "Review the budget")
    ambiguous = typed(office_, history, "/chat review")
    assert ambiguous.select is None and labels(ambiguous) == ["Review PR 12", "Review the budget", "‹ Home"]
    assert typed(office_, history, "/done re").text == "Which item?"  # never closes on a guess
    assert office_.board.handled() == {}
    assert typed(office_, history, "/chat alex").select == "mail-7"


def test_documents_search_pages_and_visibility(office):
    office_, history = office
    found = typed(office_, history, "/search budget")
    assert "<b>Draft reply</b>" in found.text and "Secret" not in found.text
    draft = tap(office_, history, data_for(found, "📄 Draft reply"))
    assert "<b>budget</b>" in draft.text and "💬 Chat about this" in labels(draft)

    plan = typed(office_, history, "/doc projects/apollo/plan.md")
    assert "page 1 of 3" in plan.text and "Step &lt;one&gt; &amp; two." in plan.text
    assert len(tc.plain(plan.text)) < 4096  # Telegram counts the text after parsing the markup
    second = tap(office_, history, data_for(plan, "Next ›"))
    assert "page 2 of 3" in second.text and labels(second)[:2] == ["‹ Prev", "Next ›"]
    assert typed(office_, history, "/doc private/secret.md").text.startswith("Cannot show")
    assert typed(office_, history, "/doc notes/link.md").text.startswith("Cannot show")

    chosen = tap(office_, history, data_for(plan, "💬 Chat about this"))
    assert chosen.select == "doc:projects/apollo/plan.md" and chosen.new
    assert typed(office_, history, "/chat private/secret.md").select is None


def test_projects_list_and_open_documents(office):
    office_, history = office
    projects = typed(office_, history, "/projects")
    assert labels(projects)[0] == "Apollo · 2 docs" and labels(projects)[-1] == "‹ Home"
    apollo = tap(office_, history, data_for(projects, "Apollo · 2 docs"))
    assert labels(apollo) == ["📄 Apollo", "📄 Apollo — Plan", "‹ Projects"]


def test_markdown_becomes_safe_telegram_html():
    html = tc.markdown_html("## Plan\n- **Bold** and *soft* <script>\n[ok](https://x.y/?a=1&b=2) [no](notes/a.md)"
                            "\n`a<b>`\n```\nx < y\n```")
    assert html == ("<b>Plan</b>\n• <b>Bold</b> and <i>soft</i> &lt;script&gt;\n"
                    '<a href="https://x.y/?a=1&amp;b=2">ok</a> no\n<code>a&lt;b&gt;</code>\n<pre>x &lt; y</pre>')
    assert tc.plain("<b>a &amp; b</b>") == "a & b"
    assert tc.markdown_html("snake_case_name and 2*3*4") == "snake_case_name and 2*3*4"


def test_taps_from_others_are_ignored_and_replays_only_answered(tmp_path, monkeypatch):
    state = tg.State(42, 1, 10, int(time.time()), last_private_update=9, last_private_message=109)
    assert tg.private_tap(tapped(10, "h", user=41), state) is None
    assert tg.private_tap(tapped(10, "x" * 65), state) is None
    assert tg.private_tap(tapped(10, "h", date=0), state) == ("q10", "h", 7, False)
    paths.write_json(tmp_path / tg.STATE, asdict(state))
    process_tap = AsyncMock()
    monkeypatch.setattr(tg, "process_tap", process_tap)
    calls = []

    async def api(method, data, *, claimed_at=None):
        calls.append((method, data))
        if method == "getUpdates":
            if len([c for c in calls if c[0] == "getUpdates"]) == 1:
                return [tapped(9, "dn:i000000"), tapped(11, "h")]
            raise tg.BotError(401)
    asyncio.run(tg.poll(tmp_path, state, None, None, api))
    assert [c for c in calls if c[0] == "answerCallbackQuery"] == [
        ("answerCallbackQuery", {"callback_query_id": "q9",
                                 "text": "That button is out of date. Send /start for a fresh screen."})]
    assert [c.args[0][:2] for c in process_tap.await_args_list] == [("q11", "h")]
    assert tg.State.load(tmp_path / tg.STATE).last_private_update == 11


def test_tap_edits_in_place_and_falls_back(office):
    office_, history = office
    state = state_of(office_)
    sent = []

    async def api(method, data):
        sent.append((method, data))
        if method == "editMessageText":
            raise tg.BotError(400, description="Bad Request: message to edit not found")
    asyncio.run(tg.process_tap(("q1", "w:1", 7, True), state, office_.workspace, None, history, api, office_))
    assert [m for m, _ in sent] == ["answerCallbackQuery", "editMessageText", "sendMessage"]
    assert sent[1][1]["message_id"] == 7 and sent[2][1]["reply_markup"]["inline_keyboard"][0][0]["text"] == "⚠ Hannah"

    sent.clear()

    async def unchanged(method, data):
        sent.append(method)
        if method == "editMessageText":
            raise tg.BotError(400, description="Bad Request: message is not modified")
    asyncio.run(tg.process_tap(("q2", "w:1", 7, True), state, office_.workspace, None, history, unchanged, office_))
    assert sent == ["answerCallbackQuery", "editMessageText"]

    sent.clear()

    async def unparsable(method, data):
        sent.append(data)
        if data.get("parse_mode"):
            raise tg.BotError(400, description="Bad Request: can't parse entities")
    asyncio.run(tg.send(unparsable, 42, "**open", markdown=True))
    assert [d.get("parse_mode") for d in sent] == ["HTML", None] and sent[-1]["text"] == "**open"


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

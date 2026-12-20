"""Private Telegram text transport for the workspace's ordinary chat router."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
from dataclasses import asdict, dataclass, field, replace
from email.utils import parsedate_to_datetime
import getpass
import hmac
import json
import logging
from pathlib import Path
import re
import secrets
import threading
import time
import uuid
import warnings

import httpx

from roosta import ai_connections, ai_runtime, paths, skills, telegram_commands
from roosta.board import AI_SETUP_ITEM_ID, SETUP_ITEM_ID, ai_setup_item
from roosta.chat import ChatOrigin, ConversationHistoryStore, extract_marker, is_general_chat_id
from roosta.chat_items import GENERAL_CHAT_ITEM, HIRE_CHAT_PREFIX

log = logging.getLogger(__name__)
STATE = ".office/state/ai-connections/telegram.json"
SERVICE = "Roosta Telegram"
CHECKPOINT_LIMIT = 64 * 1024  # Includes up to 4096 JSON-escaped Telegram characters.
OFFSET_EXPIRY = 2 * 86400
HELP = telegram_commands.HELP
COMMAND = re.compile(r"/([A-Za-z0-9_]{1,32})(?:@[A-Za-z0-9_]{1,64})?")
TOKEN = re.compile(r"[1-9][0-9]*:[A-Za-z0-9_-]+")
NEW_CHAT = "Started a new chat from Telegram."


def selectable(item_id) -> bool:
    """A conversation Telegram may continue: a chat, document, worker 1:1 or board item."""
    return (isinstance(item_id, str) and 0 < len(item_id) <= 520 and item_id == item_id.strip()
            and item_id not in {SETUP_ITEM_ID, AI_SETUP_ITEM_ID} and not item_id.startswith(HIRE_CHAT_PREFIX))


class Binding:
    """The selected chat and its crash-safe claim, shared by the Telegram and Teams transports.

    A subclass is a dataclass with `item`, `pending`, `switch_failed`, `message_key` and `new_item`.
    """
    channel = "Telegram"
    opening = NEW_CHAT

    def finish(self, path, *, item=None, switch_failed=False):
        finished = replace(self, item=self.item if item is None else item, pending=None,
                           switch_failed=switch_failed)
        paths.write_json(path, asdict(finished))
        self.item = finished.item
        self.switch_failed = finished.switch_failed
        self.pending = None

    async def open_new(self, history, path):
        item = self.pending["new_item"]
        entries = history.read(item, strict=True)
        setup = None
        if not entries:
            setup = await ai_runtime.cancellable_readiness(ai_setup_item)
            entries = history.read(item, strict=True)
        if entries:
            if entries[0]["role"] != "assistant" or entries[0]["text"] != self.opening:
                raise ValueError(f"Proposed {self.channel} chat is missing its opening")
            # The opening survived an interruption before the binding write.
            self.finish(path, item=item)
            return
        if setup:
            notice = f"{setup['title']} in Settings → AI connections, then send /new to start the chat."
            rejected = replace(self, pending={"new_rejected": notice})
            paths.write_json(path, asdict(rejected))
            self.pending = rejected.pending
            return notice
        history.append(item, "assistant", self.opening, require_empty=True)
        self.finish(path, item=item)

    async def recover(self, history, path):
        if self.pending is not None and "new_item" in self.pending:
            return await self.open_new(history, path)
        if self.pending is not None:
            if "new_rejected" in self.pending:
                return self.pending["new_rejected"]
            history.append(self.pending["item"], "user", self.pending["text"], telegram_message_key=self.message_key)
            self.finish(path, item=self.item or self.pending["item"])


@dataclass
class State(Binding):
    user: int
    since: int
    offset: int = 0
    claimed_at: int = 0
    item: str = ""
    pending: dict | None = None
    last_private_update: int = -1
    last_private_message: int = 0
    switch_failed: bool = False
    replay_secret: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)

    @classmethod
    def load(cls, path):
        record = json.loads(skills.read_small(path, CHECKPOINT_LIMIT))
        required = {"user", "since", "offset", "claimed_at", "item", "pending", "switch_failed",
                    "last_private_update", "last_private_message", "replay_secret"}
        if not isinstance(record, dict) or set(record) != required:
            raise ValueError("Incomplete Telegram checkpoint")
        state = cls(**record)
        if (any(type(n) is not int or n < 0 for n in
                (state.user, state.since, state.offset, state.claimed_at))
                or not isinstance(state.replay_secret, str) or not re.fullmatch(r"[0-9a-f]{64}", state.replay_secret)
                or type(state.switch_failed) is not bool
                or type(state.last_private_update) is not int or state.last_private_update < -1
                or type(state.last_private_message) is not int or state.last_private_message < 0
                or (state.last_private_update == -1) != (state.last_private_message == 0)
                or not state.user or bool(state.offset) != bool(state.claimed_at)
                or (state.item != "" and not selectable(state.item))):
            raise ValueError("Invalid Telegram settings")
        if state.pending is not None:
            pending = state.pending
            if not state.last_private_message or state.offset != state.last_private_update + 1:
                raise ValueError("Invalid pending Telegram claim")
            if (isinstance(pending, dict) and set(pending) == {"new_item"}
                    and pending["new_item"] == state.new_item):
                return state
            if (isinstance(pending, dict) and set(pending) == {"new_rejected"}
                    and isinstance(pending["new_rejected"], str) and 0 < len(pending["new_rejected"].strip()) <= 4096):
                return state
            if (state.switch_failed or not isinstance(pending, dict)
                    or set(pending) != {"item", "text", "message_id"}
                    or (state.item and state.item != pending["item"])
                    or type(pending["message_id"]) is not int or pending["message_id"] <= 0
                    or pending["message_id"] != state.last_private_message
                    or not selectable(pending["item"]) or not isinstance(pending["text"], str)
                    or not pending["text"].strip() or len(pending["text"]) > 4096):
                raise ValueError("Invalid pending Telegram message")
        return state

    @property
    def message_key(self):
        identity = f"{self.user}:{self.pending['message_id']}".encode()
        return hmac.digest(bytes.fromhex(self.replay_secret), identity, "sha256").hex()

    @property
    def new_item(self):
        identity = f"/new:{self.user}:{self.last_private_message}".encode()
        return "chat:" + hmac.digest(bytes.fromhex(self.replay_secret), identity, "sha256").hex()[:12]


def account(workspace, user):
    return f"{workspace.resolve()}#{user}"


def command(action, workspace: Path, user: int | None):
    workspace = workspace.expanduser().resolve()
    try:
        path = skills.local(workspace, STATE)
        if not (workspace / ".office").is_dir():
            print("Choose an initialised Roosta workspace with --workspace.")
            return 1
        if action == "status":
            if path.exists():
                print(f"Telegram configured for user {State.load(path).user} in {workspace}.")
            else:
                print(f"Telegram disconnected in {workspace}.")
            return 0
        with skills.ownership_lock(workspace, "skill-runner", wait=False):
            if action == "disconnect":
                if path.exists():
                    try:
                        record = json.loads(skills.read_small(path, CHECKPOINT_LIMIT))
                        user = record["user"]
                        if type(user) is not int or user <= 0:
                            raise ValueError
                    except (OSError, ValueError, KeyError, TypeError, RecursionError):
                        print(f"Could not read the Telegram user ID. Revoke the token via BotFather, "
                              f"remove the old Roosta Telegram entry from your OS keyring, then remove {path}.")
                        return 1
                    claimed = (record.get("offset") or record.get("claimed_at") or record.get("item")
                               or record.get("last_private_update", -1) != -1 or record.get("last_private_message")
                               or record.get("switch_failed"))
                    if claimed and ("pending" not in record or "switch_failed" not in record):
                        raise ValueError("Incomplete Telegram checkpoint")
                    if record.get("pending") is not None:
                        history = ConversationHistoryStore(".office/state/assistant/chat-history.json", workspace=workspace)
                        asyncio.run(State.load(path).recover(history, path))
                    store = ai_connections._keyring()
                    key = account(workspace, user)
                    if store.get_password(SERVICE, key):
                        store.delete_password(SERVICE, key)
                    else:
                        print("No token found for this workspace path. Revoke the token via BotFather "
                              "or remove the old Roosta Telegram entry from your OS keyring.")
                    path.unlink()
                print(f"Telegram disconnected in {workspace}. Chat history is available in Roosta.")
            else:
                if path.exists() or type(user) is not int or user <= 0:
                    print("Disconnect an existing bot first and supply a positive numeric user ID.")
                    return 1
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    token = getpass.getpass("Telegram bot token: ").strip()
                if not TOKEN.fullmatch(token):
                    print("Invalid bot token format.")
                    return 1
                store = ai_connections._keyring()
                key = account(workspace, user)
                if store.get_password(SERVICE, key) is not None:
                    print(f"Remove the existing {SERVICE} entry for {key} from your OS keyring before configuring.")
                    return 1
                since = asyncio.run(telegram_time(token))
                ready_at = time.monotonic() + 1
                # Disconnect needs this binding even if the process dies inside the keyring.
                paths.write_json(path, asdict(State(user, since)))
                try:
                    store.set_password(SERVICE, key, token)
                except BaseException:
                    if store.get_password(SERVICE, key) == token:
                        store.delete_password(SERVICE, key)
                    path.unlink()
                    raise
                while (remaining := ready_at - time.monotonic()) > 0:
                    time.sleep(remaining)
                print("Telegram configured. Start the workspace server, then send /start.")
    except BlockingIOError:
        print("Stop this workspace's Roosta server before changing Telegram settings.")
        return 1
    except Exception:
        print("Could not access Telegram settings. Check the workspace, terminal, Telegram connection and OS credential store.")
        return 1
    return 0


class BotError(Exception):
    def __init__(self, code, retry_after=0, description=""):
        super().__init__("Telegram request failed")
        self.code = code
        self.retry_after = retry_after if type(retry_after) is int and retry_after > 0 else 0
        self.description = description if isinstance(description, str) else ""


class StaleOffset(Exception):
    pass


async def telegram_time(token):
    async with httpx.AsyncHTTPTransport() as transport:
        return await call(transport, token, "getMe", {})


def fresh_offset(claimed_at, now):
    return 0 <= now - claimed_at < OFFSET_EXPIRY


async def call(transport, token, method, payload, *, claimed_at=None):
    body = json.dumps(payload).encode()

    async def request_body():
        # Connecting can span a long sleep. Check when the transport pulls the body for writing.
        if claimed_at is not None and not fresh_offset(claimed_at, time.time()):
            raise StaleOffset
        yield body

    # Use the transport directly: AsyncClient logs the full URL, including the token.
    request = httpx.Request("POST", f"https://api.telegram.org/bot{token}/{method}", content=request_body(),
                            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
                            extensions={"timeout": httpx.Timeout(12).as_dict()})
    try:
        response = await transport.handle_async_request(request)
        try:
            code = response.status_code
            if code in (401, 404):
                raise BotError(code)
            body = json.loads(await response.aread())
            if body.get("ok") is False:
                raise BotError(code, body.get("parameters", {}).get("retry_after", 0), body.get("description", ""))
            if code != 200 or body.get("ok") is not True:
                raise RuntimeError("Telegram request failed")
            if method == "getMe":
                date = parsedate_to_datetime(response.headers["Date"])
                if date.tzinfo is None or date.timestamp() <= 0:
                    raise ValueError("Invalid Telegram date")
                return int(date.timestamp())
            return body["result"]
        finally:
            await response.aclose()
    except (httpx.HTTPError, OSError, ValueError, KeyError, AttributeError):
        raise RuntimeError("Telegram request failed") from None


def chunks(text):
    start = units = 0
    for index, char in enumerate(text):
        size = 2 if ord(char) > 0xffff else 1
        if units + size > 4096:
            yield text[start:index]
            start, units = index, 0
        units += size
    if start < len(text):
        yield text[start:]


async def reply(router, state, message, history, context=None):
    item = state.item
    location = f"Open /assistant?item={item} on your Roosta server."
    approval = "Review the pending action in Roosta. " + location
    if router.approval_in_progress(item):
        if item in router.pending_approvals():
            return approval + " Send your message again after you cancel the action or the approved action finishes."
        return "The approved action is still running. Send your message again when it finishes. " + location
    if item in router.active_items():
        return "This conversation is busy. Send your message again when the reply finishes. " + location
    message_key = state.message_key
    context = context or {**GENERAL_CHAT_ITEM, "id": item}
    handle = router.start_turn(item, {**context, "telegram_message_key": message_key}, message,
                               origin=ChatOrigin.REMOTE)
    parts = []
    while True:
        event = await handle.events.get()
        kind = event["kind"]
        payload = event.get("payload", {})
        notes = payload.get("card_notes", [])
        if kind == "text":
            parts.append(event["text"])
        elif kind in {"error", "_close"} and not (payload.get("interrupted") or event.get("card_error")):
            if "card_notes" not in payload and history.append(
                    item, "user", state.pending["text"], telegram_message_key=message_key):
                return "Reconnect your AI account in Settings → AI connections and resend your message. " + location
            generic = "Roosta could not finish the reply. Check the chat and your AI connection. " + location
            return "\n\n".join([*notes, generic])
        elif kind in {"reply_end", "done", "defer", "pause", "error"}:
            prose = event.get("prose")
            if prose is None:
                prose, _ = extract_marker("".join(parts))
            lines = [prose.strip(), *notes]
            if kind == "error":
                lines.append(payload["reason"])
            elif kind == "pause":
                lines.append(approval)
            return "\n\n".join(filter(None, lines)) or "Turn finished. " + location



def private_message(update, state):
    message = update.get("message")
    if set(update) != {"update_id", "message"} or not isinstance(message, dict):
        return
    sender, chat = message.get("from"), message.get("chat")
    if (not isinstance(sender, dict) or not isinstance(chat, dict)
            or sender.get("is_bot") is not False or chat.get("type") != "private"
            or any(type(n) is not int or n != state.user for n in (sender.get("id"), chat.get("id")))
            or type(message.get("message_id")) is not int or message["message_id"] <= 0
            or type(message.get("date")) is not int or message["date"] <= state.since
            or "message_thread_id" in message or "is_topic_message" in message
            or "sender_chat" in message or "via_bot" in message or "edit_date" in message):
        return
    text = message.get("text")
    if isinstance(text, str) and len(text) > 4096:
        return
    if any(field in message for field in (
        "reply_to_message", "external_reply", "reply_to_story",
        "quote", "reply_to_checklist_task_id", "reply_to_poll_option_id",
    )):
        return None, "reply", message["date"]
    command_text = ""
    if isinstance(text, str):
        token = text.split(maxsplit=1)[0] if text.strip() else ""
        # Telegram must mark the whole first token as a command. Commands are ASCII, so the
        # UTF-16 entity length equals len(token); prose such as /Users/… carries no entity.
        if (text.startswith(token) and (match := COMMAND.fullmatch(token))
                and any(isinstance(e, dict) and e.get("type") == "bot_command"
                        and e.get("offset") == 0 and e.get("length") == len(token)
                        for e in message.get("entities", []))):
            command_text = "/" + match[1].lower()
    return text, command_text, message["date"]


def private_tap(update, state):
    """An inline-button tap by the authorised user in the private chat, or None."""
    query = update.get("callback_query")
    if set(update) != {"update_id", "callback_query"} or not isinstance(query, dict):
        return None
    sender, message, data = query.get("from"), query.get("message"), query.get("data")
    chat = message.get("chat") if isinstance(message, dict) else None
    if (not isinstance(sender, dict) or sender.get("is_bot") is not False
            or not isinstance(chat, dict) or chat.get("type") != "private"
            or any(type(n) is not int or n != state.user for n in (sender.get("id"), chat.get("id")))
            or not isinstance(query.get("id"), str) or not query["id"]
            or not isinstance(data, str) or not 0 < len(data.encode()) <= 64
            or type(message.get("message_id")) is not int or message["message_id"] <= 0):
        return None
    # Telegram marks a message the bot can no longer reach with date 0; answer those with a new message.
    return query["id"], data, message["message_id"], message.get("date") != 0


async def process(message, state, workspace, router, history, api, office=None):
    if message is None:
        return
    text, command_text, sent_at = message
    new = command_text == "/new"
    formatted = False
    if command_text == "reply":
        answer = "Send a standalone message. Roosta cannot route Telegram replies."
    elif not isinstance(text, str) or not text.strip():
        answer = "Send plain text. Roosta does not download Telegram media."
    elif command_text and not new:
        try:
            screen = await telegram_commands.command(command_text, text.split()[1:], state, office, router,
                                                     history, sent_at)
        except (OSError, ValueError):
            log.warning("Telegram %s could not read the workspace.", command_text, exc_info=True)
            answer = "Roosta could not read that just now. Try again, or check the Roosta app."
        else:
            await present(api, workspace, state, screen)
            return
    elif new:
        path = skills.local(workspace, STATE)
        if notice := await state.open_new(history, path):
            await send_rejection(api, state, path, notice)
            return
        answer = NEW_CHAT
    else:
        answer, formatted = await chat_reply(state, skills.local(workspace, STATE), text, router, history, office)
    await send(api, state.user, answer, markdown=formatted)


async def chat_reply(state, path, text, router, history, office):
    """The answer to plain text in the selected conversation, and whether it is model Markdown."""
    if state.switch_failed:
        return "The chat switch failed. Send /new to start a chat before resending your message.", False
    context = None
    if state.item and not (context := chat_context(state.item, office)):
        return "That conversation is no longer available. Send /chats or /inbox to pick another, or /new.", False
    if ((not state.item or not router.sessions.has_item(state.item))
            and (setup := await ai_runtime.cancellable_readiness(ai_setup_item))):
        return f"{setup['title']} in Settings → AI connections and resend your message.", False
    if not state.item:
        item = state.pending["item"] if state.pending else "chat:" + uuid.uuid4().hex[:12]
        paths.write_json(path, {**asdict(state), "item": item})
        state.item = item
    return await reply(router, state, text, history, context), True


async def process_tap(tap, state, workspace, router, history, api, office=None):
    query_id, data, message_id, editable = tap
    try:
        screen = await telegram_commands.tap(data, state, office, router, history)
    except (OSError, ValueError):
        log.warning("Telegram button could not read the workspace.", exc_info=True)
        screen = telegram_commands.Screen("Roosta could not read that just now. Try again.", toast="Try again")
    await answer_tap(api, query_id, screen.toast)
    await present(api, workspace, state, screen, edit=None if screen.new or not editable else message_id)


async def answer_tap(api, query_id, text=""):
    """Stop the button's spinner. An expired query only loses its toast."""
    try:
        await api("answerCallbackQuery", {"callback_query_id": query_id, **({"text": text} if text else {})})
    except BotError as exc:
        if exc.code != 400:
            raise


async def present(api, workspace, state, screen, edit=None):
    if screen.select:
        paths.write_json(skills.local(workspace, STATE), asdict(replace(state, item=screen.select, switch_failed=False)))
        state.item, state.switch_failed = screen.select, False
    await show(api, state.user, screen.text, buttons=screen.buttons, edit=edit)


async def show(api, user, text, *, buttons=None, edit=None, fallback=None):
    """Send or edit one HTML message. If Telegram rejects it, post it new, then as plain text."""
    base = {"chat_id": user, "link_preview_options": {"is_disabled": True}}
    if buttons:
        base["reply_markup"] = {"inline_keyboard": buttons}
    attempts = ([(edit, True)] if edit else []) + [(None, True), (None, False)]
    for target, formatted in attempts:
        payload = {**base, "text": text if formatted else (fallback or telegram_commands.plain(text))}
        if formatted:
            payload["parse_mode"] = "HTML"
        if target:
            payload["message_id"] = target
        try:
            await deliver(api, "editMessageText" if target else "sendMessage", payload)
            return
        except BotError as exc:
            if exc.code != 400:
                raise
            if "not modified" in exc.description:
                return
            error = exc
    raise error


async def deliver(api, method, payload):
    while True:
        try:
            return await api(method, payload)
        except BotError as exc:
            if exc.code != 429 or not exc.retry_after:
                raise
            await asyncio.sleep(exc.retry_after)


def chat_context(item_id, office):
    """The chat item for a selected conversation, or None when it no longer resolves to the same ID."""
    if is_general_chat_id(item_id):
        return {**GENERAL_CHAT_ITEM, "id": item_id}
    context = office.chat_item(item_id) if office else None
    return context if context and context.get("id") == item_id else None


async def send_part(api, user, text):
    await api("sendMessage", {"chat_id": user, "text": text, "link_preview_options": {"is_disabled": True}})


async def send(api, user, answer, *, markdown=False):
    """Send text in Telegram-sized parts. Model replies go as HTML, falling back to the raw part."""
    for part in chunks(answer):
        if not part.strip():
            continue
        if markdown:
            await show(api, user, telegram_commands.markdown_html(part), fallback=part)
        else:
            await deliver(api, "sendMessage", {"chat_id": user, "text": part,
                                               "link_preview_options": {"is_disabled": True}})


async def send_rejection(api, state, path, notice):
    pending = state.pending
    state.finish(path, switch_failed=True)
    try:
        await send_part(api, state.user, notice)
    except BotError:
        paths.write_json(path, asdict(replace(state, pending=pending)))
        state.pending = pending
        raise


async def backoff(delay, reason):
    log.warning("Telegram polling resumes in %s seconds after %s.", delay, reason)
    await asyncio.sleep(delay)
    return min(60, delay * 2)


async def poll(workspace, state, router, history, api, office=None):
    delay = 1
    request_offset = 0
    while True:
        try:
            path = skills.local(workspace, STATE)
            if notice := await state.recover(history, path):
                await send_rejection(api, state, path, notice)
            # Telegram expires updates after 24h and may randomise IDs after a week idle.
            poll_started = time.time()
            if not fresh_offset(state.claimed_at, poll_started):
                request_offset = 0
            offset = request_offset
            updates = await api("getUpdates", {"timeout": 6, "offset": offset,
                                               "allowed_updates": ["message", "callback_query"]},
                                claimed_at=state.claimed_at if offset else None)
            for update in updates:
                uid = update["update_id"]
                if type(uid) is not int or uid < offset:
                    continue
                offset = uid + 1
                claimed = replace(state, offset=offset, claimed_at=int(poll_started))
                message = private_message(update, state)
                tap = private_tap(update, state) if message is None else None
                stale_tap = False
                if tap is not None:
                    # A tap has no new message ID, so its update ID alone guards against replay.
                    stale_tap = uid <= state.last_private_update or not state.last_private_message
                    if not stale_tap:
                        claimed.last_private_update = uid
                if message is not None:
                    message_id = update["message"]["message_id"]
                    # A reset update ID can still carry a newer message in this private chat.
                    if uid <= state.last_private_update and message_id <= state.last_private_message:
                        message = None
                    else:
                        claimed.last_private_update = uid
                        claimed.last_private_message = message_id
                if message is not None:
                    text, cmd, _ = message
                    if cmd == "/new":
                        claimed.pending = {"new_item": claimed.new_item}
                    elif isinstance(text, str) and text.strip() and not cmd:
                        if state.switch_failed:
                            # There is no safe recovery transcript. Claim only after visible rejection.
                            if router is not None and router.shutdown_requested:
                                return
                            await process(message, state, workspace, router, history, api, office)
                            message = None
                        else:
                            claimed.pending = {"item": state.item or "chat:" + uuid.uuid4().hex[:12],
                                               "text": text, "message_id": message_id}
                if router is not None and router.shutdown_requested:
                    return
                paths.write_json(skills.local(workspace, STATE), asdict(claimed))
                state = claimed
                request_offset = offset
                if message is not None:
                    await process(message, state, workspace, router, history, api, office)
                if tap is not None and stale_tap:
                    await answer_tap(api, tap[0], "That button is out of date. Send /start for a fresh screen.")
                elif tap is not None:
                    await process_tap(tap, state, workspace, router, history, api, office)
                if state.pending is not None:
                    state.finish(skills.local(workspace, STATE))
            delay = 1
        except StaleOffset:
            request_offset = 0
            continue
        except BotError as exc:
            if exc.code in (401, 404):
                log.warning("Telegram authentication failed. Disconnect and configure the bot again.")
                return
            delay = max(delay, exc.retry_after)
            reason = f"Bot API status {exc.code}"
        except Exception as exc:
            # Network exceptions may contain the credential-bearing request path.
            reason = type(exc).__name__
        else:
            continue
        delay = await backoff(delay, reason)


async def register_menu(api):
    """Fill Telegram's / menu. Telegram keeps the latest list, so repeating it on start is harmless."""
    try:
        await api("setMyCommands", {"scope": {"type": "all_private_chats"},
                                    "commands": [{"command": c, "description": d} for c, d in telegram_commands.MENU]})
    except Exception:
        log.warning("Telegram command menu not registered.")


async def run(workspace, state, router, history, office=None):
    # Native credential prompts cannot be cancelled. A daemon thread may outlive this task.
    credential = Future()

    def lookup():
        if credential.set_running_or_notify_cancel():
            try:
                credential.set_result(ai_connections._keyring().get_password(SERVICE, account(workspace, state.user)))
            except Exception as exc:
                credential.set_exception(exc)

    try:
        delay = 1
        while state.pending is not None:
            try:
                await state.recover(history, skills.local(workspace, STATE))
                break  # A rejected /new still needs the transport to deliver its notice.
            except Exception as exc:
                delay = await backoff(delay, type(exc).__name__)
        if router is None:
            raise ValueError
        threading.Thread(target=lookup, name="telegram-keyring", daemon=True).start()
        token = await asyncio.wrap_future(credential)
        if not token or not TOKEN.fullmatch(token):
            raise ValueError
        async with httpx.AsyncHTTPTransport() as transport:
            async def api(method, payload, *, claimed_at=None):
                return await call(transport, token, method, payload, claimed_at=claimed_at)

            await register_menu(api)
            await poll(workspace, state, router, history, api, office)
    except Exception:
        log.warning("Telegram disabled. Check the workspace settings, OS credential store and chat setup.")


def start(workspace, router, history, office=None):
    try:
        path = skills.local(workspace, STATE)
        if not path.exists():
            return None
        state = State.load(path)
    except Exception:
        log.warning("Telegram disabled. Check the workspace settings and chat setup.")
        return None
    return asyncio.create_task(run(workspace, state, router, history, office), name="telegram")

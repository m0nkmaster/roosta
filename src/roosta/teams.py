"""Private Teams transport: your Notes to self chat as another way into Roosta Chats.

`msteams` reads and posts as you, so there is no bot and no public address. Roosta skips its own
posts by the IDs it records, and screens show their buttons as numbered choices: reply with the
number to pick one. Claims, replay keys, chat switches and replies reuse the Telegram transport.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field, fields
import hmac
import html
import json
import logging
from pathlib import Path
import re
import secrets
import time
import uuid

from roosta import paths, skills, telegram, telegram_commands
from roosta.chat import ConversationHistoryStore
from roosta.connectors import run_command
from roosta.telegram_commands import Screen, button, esc

log = logging.getLogger(__name__)
STATE = ".roosta/state/ai-connections/teams.json"
NOTES = "48:notes"  # the signed-in user's Notes to self chat
NEW_CHAT = "Started a new chat from Teams."
CHECKPOINT_LIMIT = 64 * 1024
TEXT_LIMIT = 4096  # the longest message Roosta claims, as for Telegram
WAIT = 100  # seconds one long poll blocks; msteams caps it at 110
POST_WINDOW = 60_000  # ms in which a post whose ID was never recorded may still appear
# Failures where Teams certainly did not post the message.
NOT_POSTED = {"AUTH_REQUIRED", "AUTH_EXPIRED", "AUTH_INTERACTION_REQUIRED", "ACCESS_DENIED", "INVALID_INPUT",
              "NOT_FOUND", "RATE_LIMITED"}
COMMAND = re.compile(r"[/!]([A-Za-z_]{1,32})")
PRE = re.compile(r"<pre>(.*?)</pre>", re.S)
HELP = ("<b>Roosta in Teams</b>\n"
        "Write here to chat in your selected conversation, or send /new for a fresh one. "
        "Menus number their choices: reply with a number to pick one. "
        "Approve actions in the Roosta app. Files and images are unsupported.\n\n"
        "/start home · /inbox · /updates · /workers · /chats · /projects\n"
        "/search <i>words</i> finds documents.\n"
        "Shortcuts take a name: /item, /done, /worker, /run, /project, /doc and /chat, for example /chat christmas.\n"
        "If Teams takes over a slash, start with ! instead, for example !inbox.")


class TeamsError(Exception):
    def __init__(self, reason, code=""):
        super().__init__(reason)
        self.code = code


@dataclass
class State(telegram.Binding):
    since: int  # newest Notes to self message ID (epoch ms) at connection; older messages are ignored
    cursor: int = 0  # the last claimed message ID
    item: str = ""
    pending: dict | None = None
    switch_failed: bool = False
    choices: dict = field(default_factory=dict)  # number -> button data on the latest screen
    sent: list = field(default_factory=list)  # IDs of Roosta's recent posts
    posting: list = field(default_factory=list)  # start times (epoch ms) of posts whose IDs are unknown
    replay_secret: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)
    channel = "Teams"
    opening = NEW_CHAT

    @classmethod
    def load(cls, path):
        record = json.loads(skills.read_small(path, CHECKPOINT_LIMIT))
        if not isinstance(record, dict) or set(record) != {f.name for f in fields(cls)}:
            raise ValueError("Incomplete Teams checkpoint")
        state = cls(**record)
        if (any(type(n) is not int or n < 0 for n in (state.since, state.cursor)) or not state.since
                or not isinstance(state.replay_secret, str) or not re.fullmatch(r"[0-9a-f]{64}", state.replay_secret)
                or type(state.switch_failed) is not bool
                or (state.item != "" and not telegram.selectable(state.item))
                or not isinstance(state.choices, dict)
                or not all(re.fullmatch(r"[1-9][0-9]?", k) and isinstance(v, str) and 0 < len(v) <= 64
                           for k, v in state.choices.items())
                or not isinstance(state.sent, list) or not all(isinstance(i, str) for i in state.sent)
                or not isinstance(state.posting, list) or not all(type(t) is int for t in state.posting)):
            raise ValueError("Invalid Teams settings")
        pending = state.pending
        if pending is None or pending == {"new_item": state.new_item}:
            return state
        if (isinstance(pending, dict) and set(pending) == {"new_rejected"}
                and isinstance(pending["new_rejected"], str) and pending["new_rejected"].strip()):
            return state
        if (state.switch_failed or not isinstance(pending, dict) or set(pending) != {"item", "text", "message_id"}
                or type(pending["message_id"]) is not int or pending["message_id"] != state.cursor
                or not telegram.selectable(pending["item"]) or (state.item and state.item != pending["item"])
                or not isinstance(pending["text"], str) or not pending["text"].strip()
                or len(pending["text"]) > TEXT_LIMIT):
            raise ValueError("Invalid pending Teams message")
        return state

    def digest(self, identity):
        return hmac.digest(bytes.fromhex(self.replay_secret), identity.encode(), "sha256").hex()

    @property
    def message_key(self):
        return self.digest(f"teams:{self.pending['message_id']}")

    @property
    def new_item(self):
        return "chat:" + self.digest(f"teams/new:{self.cursor}")[:12]

    def own(self, message) -> bool:
        """Whether a message is Roosta's: a recorded post, or one inside an unrecorded post's window."""
        moment = int(message["id"])
        # shortcut: a post whose ID was lost also hides your messages from the next minute; send our
        # own clientmessageid through msteams if that ever bites.
        return (message["id"] in self.sent or message.get("clientMessageId") in self.sent
                or any(t - 5000 <= moment <= t + POST_WINDOW for t in self.posting))

    def claim(self, path, message_id, pending=None):
        self.cursor, self.pending = message_id, pending
        self.posting = [t for t in self.posting if t + POST_WINDOW >= message_id]
        paths.write_json(path, asdict(self))


async def msteams(tool, timeout, **flags):
    """Run one msteams command. Values go as --flag=value, so message text can never read as a flag."""
    argv = ["msteams", tool, "--json"] + [f"--{name}" if value is True else f"--{name}={value}"
                                          for name, value in flags.items()]
    _, out, error = await run_command(argv, timeout)
    if error:
        raise TeamsError(error)
    try:
        payload = json.loads(out)
    except ValueError:
        raise TeamsError(f"msteams {tool} returned unreadable output") from None
    if not isinstance(payload, dict):
        raise TeamsError(f"msteams {tool} failed (no reason)")
    if payload.get("success") is not True:
        code = payload.get("errorCode")
        raise TeamsError(f"msteams {tool} failed ({code or 'no reason'})", code if isinstance(code, str) else "")
    return payload


async def post(state, path, content, kind):
    """Post to Notes to self. The post's window is saved first, so a lost ID never reads as your message."""
    started = int(time.time() * 1000)
    state.posting = [*state.posting, started][-8:]
    paths.write_json(path, asdict(state))
    try:
        sent = await msteams("send_message", 60, conversationId=NOTES, contentType=kind, content=content)
    except TeamsError as exc:
        if exc.code in NOT_POSTED:
            state.posting.remove(started)
            paths.write_json(path, asdict(state))
        raise
    ids = [str(sent[key]) for key in ("serverMessageId", "messageId") if sent.get(key)]
    state.sent = [*state.sent, *ids][-64:]
    if ids:
        state.posting.remove(started)
    paths.write_json(path, asdict(state))


def paragraphs(text):
    """Telegram HTML keeps newlines; Teams needs paragraphs and breaks. Preformatted blocks keep theirs."""
    def lines(part):
        part = part.strip("\n")
        return "<p>" + part.replace("\n", "<br>") + "</p>" if part else ""

    out, pos = [], 0
    for m in PRE.finditer(text):
        out += [lines(text[pos:m.start()]), f"<pre><code>{m[1]}</code></pre>"]
        pos = m.end()
    return "".join(out) + lines(text[pos:])


def render(screen: Screen) -> tuple[str, dict]:
    """A screen as Teams HTML: buttons become numbered choices, link buttons plain links."""
    choices, options, links = {}, [], []
    for row in screen.buttons:
        for entry in row:
            label = esc(entry["text"])
            if "url" in entry:
                links.append(f'<a href="{html.escape(entry["url"])}">{label}</a>')
            else:
                choices[str(len(choices) + 1)] = entry["callback_data"]
                options.append(f"<b>{len(choices)}</b> · {label}")
    text = screen.text
    if screen.toast and screen.toast.casefold() not in telegram_commands.plain(text).casefold():
        text = f"<i>{esc(screen.toast)}</i>\n{text}"
    for extra in (" · ".join(links), "\n".join(options)):
        if extra:
            text += "\n\n" + extra
    return paragraphs(text), choices


async def present(state, path, screen):
    content, state.choices = render(screen)
    if screen.select:
        state.item, state.switch_failed = screen.select, False
    await post(state, path, content, "html")


async def say(state, path, text, *, markdown=False):
    """Post a reply or notice. Model Markdown goes through msteams, which strips raw HTML."""
    state.choices = {}  # a bare number now answers this message, not an older menu
    for part in telegram.chunks(text):
        if part.strip():
            await post(state, path, part if markdown else paragraphs(esc(part)), "markdown" if markdown else "html")


async def send_rejection(state, path, notice):
    pending = state.pending
    state.finish(path, switch_failed=True)
    try:
        await say(state, path, notice)
    except TeamsError as exc:
        if exc.code in NOT_POSTED:
            state.pending = pending
            paths.write_json(path, asdict(state))
        raise


async def answer(text, command, pick, sent_at, state, path, router, history, office):
    try:
        if pick:
            screen = await telegram_commands.tap(pick, state, office, router, history)
        elif command == "/help":
            screen = Screen(HELP, [[button("‹ Home", "h")]])
        elif command and command != "/new":
            screen = await telegram_commands.command(command, text.split()[1:], state, office, router,
                                                     history, sent_at)
        else:
            screen = None
    except (OSError, ValueError):
        log.warning("Teams %s could not read the workspace.", command or "choice", exc_info=True)
        return await say(state, path, "Roosta could not read that just now. Try again, or check the Roosta app.")
    if screen:
        return await present(state, path, screen)
    if command == "/new":
        if notice := await state.open_new(history, path):
            return await send_rejection(state, path, notice)
        return await say(state, path, NEW_CHAT)
    reply, formatted = await telegram.chat_reply(state, path, text, router, history, office)
    await say(state, path, reply, markdown=formatted)


async def handle(message, state, path, router, history, office):
    """Claim one new Notes to self message, then answer it."""
    message_id = int(message["id"])
    if state.own(message):
        return state.claim(path, message_id)
    text = message.get("content").strip() if isinstance(message.get("content"), str) else ""
    match = COMMAND.fullmatch(text.split(maxsplit=1)[0]) if text else None
    command = "/" + match[1].lower() if match else ""
    pick = state.choices.get(text) if not command else None
    notice = ("Send plain text. Roosta does not open Teams files or images." if not text
              else "Send a shorter message, up to 4,096 characters." if len(text) > TEXT_LIMIT
              else f"There is no choice {text}. Pick a number from the latest menu, or send /start."
              if text.isdigit() and state.choices and not pick else "")
    if notice:
        state.claim(path, message_id)
        return await post(state, path, paragraphs(esc(notice)), "html")  # keeps the menu's choices
    if command == "/new":
        state.cursor = message_id  # the new chat's ID derives from the claimed message
        state.claim(path, message_id, {"new_item": state.new_item})
    elif command or pick:
        state.claim(path, message_id)
    elif state.switch_failed:
        # There is no safe recovery transcript. Claim only after the rejection is visible.
        await answer(text, command, pick, message_id // 1000, state, path, router, history, office)
        return state.claim(path, message_id)
    else:
        state.claim(path, message_id, {"item": state.item or "chat:" + uuid.uuid4().hex[:12], "text": text,
                                       "message_id": message_id})
    await answer(text, command, pick, message_id // 1000, state, path, router, history, office)
    if state.pending is not None:
        state.finish(path)


async def backoff(delay, reason):
    log.warning("Teams polling resumes in %s seconds after %s.", delay, reason)
    await asyncio.sleep(delay)
    return min(60, delay * 2)


async def poll(workspace, state, router, history, office=None):
    path = skills.local(workspace, STATE)
    delay = 1
    while True:
        try:
            if notice := await state.recover(history, path):
                await send_rejection(state, path, notice)
            found = await msteams("wait_for_reply", WAIT + 30, conversationId=NOTES,
                                  after=max(state.cursor, state.since), includeSelf=True, maxWaitSeconds=WAIT)
            messages = [m for m in found.get("newMessages") or []
                        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"].isdigit()]
            for message in sorted(messages, key=lambda m: int(m["id"])):
                if router.shutdown_requested:
                    return
                if int(message["id"]) > max(state.cursor, state.since):
                    await handle(message, state, path, router, history, office)
            delay = 1
        except TeamsError as exc:
            reason = str(exc) + ("; run msteams login" if exc.code.startswith("AUTH") else "")
        except Exception as exc:
            reason = type(exc).__name__
        else:
            continue
        delay = await backoff(delay, reason)


async def run(workspace, state, router, history, office=None):
    try:
        if router is None:
            raise ValueError
        await poll(workspace, state, router, history, office)
    except Exception:
        log.warning("Teams chat disabled. Check the workspace settings and chat setup.")


def start(workspace, router, history, office=None):
    try:
        path = skills.local(workspace, STATE)
        if not path.exists():
            return None
        state = State.load(path)
    except Exception:
        log.warning("Teams chat disabled. Check the workspace settings and chat setup.")
        return None
    return asyncio.create_task(run(workspace, state, router, history, office), name="teams")


async def newest():
    found = await msteams("thread", 30, conversationId=NOTES, limit=1)
    return max((int(m["id"]) for m in found.get("messages") or []
                if isinstance(m, dict) and str(m.get("id", "")).isdigit()), default=0)


def command(action, workspace: Path):
    workspace = workspace.expanduser().resolve()
    try:
        path = skills.local(workspace, STATE)
        if not (workspace / ".roosta").is_dir():
            print("Choose an initialised Roosta workspace with --workspace.")
            return 1
        if action == "status":
            if path.exists():
                State.load(path)
                print(f"Teams Notes to self connected in {workspace}.")
            else:
                print(f"Teams disconnected in {workspace}.")
            return 0
        with skills.ownership_lock(workspace, "skill-runner", wait=False):
            if action == "disconnect":
                if path.exists():
                    state = State.load(path)
                    if state.pending is not None:
                        history = ConversationHistoryStore(".roosta/state/assistant/chat-history.json",
                                                           workspace=workspace)
                        asyncio.run(state.recover(history, path))
                    path.unlink()
                print(f"Teams disconnected in {workspace}. Chat history is available in Roosta.")
            elif path.exists():
                print("Teams is already connected. Disconnect first.")
                return 1
            else:
                since = max(asyncio.run(newest()), int(time.time() * 1000))
                paths.write_json(path, asdict(State(since)))
                print("Teams connected. Start the workspace server, then send /start in your Notes to self chat.")
    except BlockingIOError:
        print("Stop this workspace's Roosta server before changing Teams settings.")
        return 1
    except TeamsError as exc:
        print(f"Could not read your Teams Notes to self chat: {exc}. Check `msteams status` "
              "or sign in with `msteams login`, then try again.")
        return 1
    except Exception:
        print(f"Could not access Teams settings. Check the workspace, or remove {STATE} if it is damaged.")
        return 1
    return 0

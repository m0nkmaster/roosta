"""Telegram slash commands: read the workspace, triage the inbox and pick a conversation.

Every command reads shared app state directly and answers in plain text. Only `/done`,
`/snooze` and `/chat` change anything, and none of them starts an AI turn or a worker.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import re

from roosta import profile
from roosta.chat_items import (DOCUMENT_CHAT_PREFIX, WORKER_CHAT_PREFIX, archived_chats, chat_list,
                               is_chat_id)
from roosta.workspace import build_catalogue, read_document, split_front_matter

PAGE = 8
DOC_PAGE = 3500  # characters per /doc page, well inside one Telegram message
CLIP = 160

MENU = [
    ("status", "Workspace snapshot"),
    ("workers", "Workers and their status"),
    ("worker", "One worker's schedule and latest result"),
    ("updates", "Recent worker results"),
    ("inbox", "Open inbox items"),
    ("item", "Read an inbox item"),
    ("done", "Close an inbox item"),
    ("snooze", "Hide an inbox item for a while"),
    ("chats", "Recent chats"),
    ("chat", "Continue a chat, item or document conversation"),
    ("history", "Read recent messages"),
    ("new", "Start a new chat"),
    ("search", "Find workspace documents"),
    ("doc", "Read a document"),
    ("projects", "List projects"),
    ("project", "A project's documents"),
    ("help", "All commands"),
]

HELP = """Plain text continues the selected chat. Approve actions in the Roosta app. Attachments are unsupported.

Team
/status – workspace snapshot
/workers – workers and their status
/worker <id> – schedule and latest result
/updates [worker] [page] – recent worker results

Inbox
/inbox [page] – open items
/item <ref> – read an item
/done <ref> – close an item
/snooze <ref> <30m|2h|1d|1w> – hide an item for a while

Chats
/chats [words] – recent chats
/chat <ref> – continue a chat, item or document conversation
/history [ref] [page] – read recent messages
/new – start a new chat

Workspace
/search <words> – find documents
/doc <ref or path> [page] – read a document
/projects – list projects
/project <ref> – a project's documents

References start with i (items), c (chats), d (documents) or p (projects)."""

USAGE = {
    "/worker": "Send /worker <id>. /workers lists the IDs.",
    "/item": "Send /item <ref>. /inbox lists item references.",
    "/done": "Send /done <ref>. /inbox lists item references.",
    "/snooze": "Send /snooze <ref> <duration>, for example /snooze i1a2b3c 2h. Use m, h, d or w up to 4 weeks.",
    "/chat": "Send /chat <ref> with a chat (c), item (i) or document (d) reference from /chats, /inbox or /search.",
    "/search": "Send /search <words>.",
    "/doc": "Send /doc <ref or path> [page]. /search lists document references.",
    "/project": "Send /project <ref>. /projects lists project references.",
}
COMMANDS = {"/status", "/workers", "/updates", "/inbox", "/chats", "/history", "/projects", *USAGE} - {"/chat"}


@dataclass
class Office:
    """Shared app services the commands read, wired once in app.py."""
    workspace: Path
    runner: object
    board: object
    activity: object
    lanes: Callable[[list[dict]], tuple[list[dict], list[dict]]]
    chat_item: Callable[[str], dict | None]
    archived: Path


def ref(kind: str, stable_id: str) -> str:
    """A short typed reference derived from a stable ID, so a stale list never points elsewhere."""
    return kind + hashlib.sha256(stable_id.encode()).hexdigest()[:6]


def find(raw: str, kind: str, ids) -> str | None:
    """The one ID a reference names, or None when it names none or several."""
    raw = raw.lower()
    matches = {i for i in ids if ref(kind, i) == raw}
    return matches.pop() if len(matches) == 1 else None


def clip(text, limit=CLIP) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def when(iso) -> str:
    try:
        moment = datetime.fromisoformat(str(iso))
    except ValueError:
        return ""
    moment = (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone()
    return f"{moment:%a} {moment.day} {moment:%b %H:%M}"


def page_of(args: list[str]) -> tuple[list[str], int]:
    """Split a trailing page number off the arguments."""
    if args and args[-1].isdigit():
        return args[:-1], max(1, int(args[-1]))
    return args, 1


def paged(rows: list[str], page: int, more: str, size=PAGE) -> str:
    pages = max(1, -(-len(rows) // size))
    page = min(page, pages)
    shown = rows[(page - 1) * size:page * size]
    footer = f"Page {page} of {pages}. Send {more} {page + 1} for more." if page < pages else ""
    return "\n".join(shown + ([footer] if footer else []))


def label(status: str) -> str:
    return str(status or "idle").replace("-", " ").replace("_", " ")


def worker_name(state: dict) -> str:
    name = str(state.get("nickname") or state.get("name") or state["id"]).strip()
    return f"{name} ({state.get('skill') or state['id']})"


def schedule(state: dict) -> str:
    if state.get("run_at"):
        days = ("weekdays" if state.get("weekdays_only")
                else ", ".join(d.title() for d in state.get("days_of_week") or []) or "daily")
        return f"{days} at {state['run_at']}"
    interval = int(state.get("interval") or 0)
    if not interval:
        return "manual only"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if interval >= size and interval % size == 0:
            return f"every {interval // size}{unit}"
    return f"every {interval}s"


def histories(router, history) -> dict:
    return router.conversation_histories() if router else history.read_all()


def title(item_id: str, router, history, items=()) -> str:
    """A readable name for a conversation, from its board item, topic or first message."""
    for item in items:
        if item["id"] == item_id:
            return clip(item.get("title") or "Item", 80)
    known = router.known_item(item_id) if router else None
    if known and known["title"] != "Conversation":
        return clip(known["title"], 80)
    if item_id.startswith(DOCUMENT_CHAT_PREFIX):
        return item_id.removeprefix(DOCUMENT_CHAT_PREFIX)
    if item_id.startswith(WORKER_CHAT_PREFIX):
        return "1:1 with " + item_id.removeprefix(WORKER_CHAT_PREFIX)
    first = next((e.get("text") for e in history.read(item_id) if e.get("role") == "user"), "")
    return clip(first, 60) or "Chat"


def conversation_ref(item_id: str) -> str:
    if item_id.startswith(DOCUMENT_CHAT_PREFIX):
        return ref("d", item_id.removeprefix(DOCUMENT_CHAT_PREFIX))
    return ref("c" if is_chat_id(item_id) else "i", item_id)


def excerpt(entries: list[dict], count: int) -> list[str]:
    return [f"{'You' if e.get('role') == 'user' else 'Roosta'}: {clip(e.get('text'), 400)}"
            for e in entries[-count:] if str(e.get("text") or "").strip()]


async def catalogue(office) -> dict:
    return await asyncio.to_thread(build_catalogue, office.workspace)


def projects(cat: dict) -> list[dict]:
    return [c for c in cat["collections"] if c.get("group") in {"projects", "work"}]


async def answer(command: str, args: list[str], state, office, router, history, sent_at: int) -> str:
    """Reply to a read or triage command. Missing arguments return usage, never an AI turn."""
    if office is None:
        unavailable = "The workspace is unavailable. Check that the Roosta server is running."
        return unavailable + "\n" + selected_chat(state, router, history, []) if command == "/status" else unavailable
    if command in USAGE and not args:
        return USAGE[command]
    states = office.runner.get_states()
    if command == "/status":
        return status(state, office, router, history, states)
    if command == "/workers":
        return workers(states, page_of(args)[1])
    if command == "/worker":
        return worker(args[0], states)
    if command == "/updates":
        return updates(page_of(args), states, office)
    if command in {"/inbox", "/item", "/done", "/snooze"}:
        active, later = office.lanes(states)
        if command == "/inbox":
            return inbox(active, later, page_of(args)[1])
        chosen = find(args[0], "i", [i["id"] for i in active + later])
        target = next((i for i in active + later if i["id"] == chosen), None)
        if target is None:
            return f"No open item matches {args[0]}. Send /inbox for fresh references."
        if command == "/item":
            return item(target, router)
        if command == "/done":
            return done(target, office)
        return snooze(target, args[1:], active, office, sent_at)
    if command == "/chats":
        return chats(page_of(args), state, router, history, office)
    if command == "/history":
        return await read_history(page_of(args), state, office, router, history, states)
    if command == "/search":
        return search(" ".join(args), await catalogue(office))
    if command == "/doc":
        return document(page_of(args), await catalogue(office), office)
    if command == "/projects":
        return list_projects(await catalogue(office))
    if command == "/project":
        return project(args[0], await catalogue(office))
    raise ValueError(command)


def status(state, office, router, history, states) -> str:
    if not states:
        return "No workers are scheduled yet. Add workers in the Roosta app."
    running = [worker_name(s) for s in states if s.get("status") == "running" or s.get("run_id")]
    attention = [f"{worker_name(s)}: {label(s.get('status'))}" for s in states
                 if s.get("status") in {"error", "blocked", "auth-failed", "auth failed", "interrupted"}]
    active, later = office.lanes(states)
    board = next((s for s in states if s["id"] == "assistant"), {})
    lines = [f"Running: {', '.join(running) or 'none'}",
             f"Needs attention: {'; '.join(attention) or 'none'}",
             f"Inbox: {len(active)} open, {len(later)} later"]
    if board.get("last_run"):
        lines.append(f"Board checked {when(board['last_run'])}")
    lines.append(selected_chat(state, router, history, active + later))
    return "\n".join(lines)


def selected_chat(state, router, history, items) -> str:
    if not state.item:
        return "Telegram chat: none yet. Send text to start one."
    return f"Telegram chat: {title(state.item, router, history, items)} ({conversation_ref(state.item)})"


def workers(states, page) -> str:
    if not states:
        return "No workers are scheduled yet."
    rows = [f"{s['id']} – {worker_name(s)}: {label(s.get('status'))}"
            + (f", last run {when(s['last_run'])}" if s.get("last_run") else ", not run yet")
            for s in sorted(states, key=lambda s: s["id"])]
    return paged(rows, page, "/workers") + "\n\nSend /worker <id> for details."


def match_worker(raw: str, states) -> dict | None:
    raw = raw.casefold()
    exact = [s for s in states if raw in {s["id"].casefold(), str(s.get("nickname") or "").casefold()}]
    return exact[0] if len(exact) == 1 else None


def worker(raw: str, states) -> str:
    s = match_worker(raw, states)
    if s is None:
        return f"No worker matches {raw}. Send /workers for the IDs."
    output = s.get("last_output") if isinstance(s.get("last_output"), dict) else {}
    lines = [worker_name(s), f"Schedule: {schedule(s)}", f"Status: {label(s.get('status'))}"
             + (" (queued)" if s.get("queued") else "")]
    if s.get("last_run"):
        lines.append(f"Last run: {when(s['last_run'])}")
    if output.get("summary"):
        lines.append(f"Latest result: {clip(output['summary'], 600)}")
    if s.get("last_error"):
        lines.append(f"Last error: {clip(s['last_error'], 300)}")
    if s.get("config_error"):
        lines.append(f"Configuration problem: {clip(s['config_error'], 300)}")
    return "\n".join(lines)


def updates(parsed, states, office) -> str:
    args, page = parsed
    task = None
    if args:
        task = match_worker(" ".join(args), states)
        if task is None:
            return f"No worker matches {' '.join(args)}. Send /workers for the IDs."
    names = {s["id"]: worker_name(s) for s in states}
    runs = [e for e in reversed(office.activity.recent(10_000)) if e.get("kind") == "skill"
            and e.get("status") != "running" and (task is None or e.get("task_id") == task["id"])]
    if not runs:
        return "No finished worker runs yet."
    rows = [f"{names.get(e.get('task_id'), e.get('label') or e.get('task_id'))} – {label(e.get('status'))}, "
            f"{when(e.get('finished') or e.get('started'))}" + (f"\n  {clip(e['summary'])}" if e.get("summary") else "")
            for e in runs]
    return paged(rows, page, "/updates" + (f" {task['id']}" if task else ""))


def inbox(active, later, page) -> str:
    if not active:
        return "Inbox is clear." + (f" {len(later)} item(s) are snoozed or scheduled for later." if later else "")
    rows = [f"{ref('i', i['id'])} {clip(i.get('title') or 'Item', 90)}"
            + (" (new)" if i.get("new") else "")
            + (f" – {i['action_owner']}" if i.get("action_owner") == "user" else "")
            for i in active]
    footer = f"\n\n{len(later)} later. Send /item <ref> to read one." if later else "\n\nSend /item <ref> to read one."
    return paged(rows, page, "/inbox") + footer


def item(target, router) -> str:
    key = ref("i", target["id"])
    lines = [target.get("title") or "Item"]
    for field in ("why", "situation", "opening_move"):
        if target.get(field):
            lines.append(clip(target[field], 600))
    if target.get("snoozed_until"):
        lines.append(f"Snoozed until {when(target['snoozed_until'])}")
    for link in target.get("links") or []:
        if isinstance(link, dict) and str(link.get("url", "")).startswith("http"):
            lines.append(f"{clip(link.get('label') or 'Link', 40)}: {link['url']}")
    for doc in target.get("documents") or []:
        if isinstance(doc, dict) and doc.get("path"):
            lines.append(f"Document {ref('d', doc['path'])}: {doc['path']}")
    if router and router.approval_in_progress(target["id"]):
        lines.append("An action is waiting for approval in the Roosta app.")
    lines.append(f"\n/chat {key} · /done {key} · /snooze {key} 2h")
    return "\n".join(lines)


def done(target, office) -> str:
    name = clip(target.get("title") or "Item", 90)
    try:
        office.board.mark_handled(target["id"], f"Closed by {profile.load().user} from Telegram", target)
    except (OSError, ValueError):
        return f"Could not close {name}. Try again in the Roosta app."
    return f"Closed {name}. Its conversation stays in Chats."


DURATION = re.compile(r"([1-9][0-9]{0,3})([mhdw])")
UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}


def snooze(target, args, active, office, sent_at) -> str:
    match = DURATION.fullmatch(args[0].lower()) if len(args) == 1 else None
    seconds = int(match[1]) * UNITS[match[2]] if match else 0
    if not 60 <= seconds <= 4 * UNITS["w"]:
        return USAGE["/snooze"]
    if not any(i["id"] == target["id"] for i in active):
        return f"{clip(target.get('title') or 'Item', 90)} is already parked until {when(target.get('snoozed_until'))}."
    # Count from the message's own time so a replayed update parks the item until the same moment.
    until = datetime.fromtimestamp(sent_at, timezone.utc) + timedelta(seconds=seconds)
    try:
        office.board.snooze(target["id"], until.isoformat())
    except (OSError, ValueError):
        return "Could not snooze the item. Try again in the Roosta app."
    local = until.astimezone()
    return f"Snoozed {clip(target.get('title') or 'Item', 90)} until {when(until.isoformat())} {local.tzname()}."


def chats(parsed, state, router, history, office) -> str:
    args, page = parsed
    query = " ".join(args).casefold()
    all_histories = histories(router, history)
    try:
        archived = archived_chats(office.archived)
    except (OSError, ValueError):
        archived = {}
    rows = []
    for row in chat_list(all_histories, archived):
        name = title(row["id"], router, history)
        if query and query not in name.casefold() and query not in row.get("preview", "").casefold():
            continue
        marker = " ← Telegram chat" if row["id"] == state.item else ""
        rows.append(f"{conversation_ref(row['id'])} {name} – {when(row['at'])}{marker}")
    if not rows:
        return f"No chats match {' '.join(args)}." if query else "No chats yet. Send text to start one."
    return paged(rows, page, "/chats" + (f" {' '.join(args)}" if args else "")) + "\n\nSend /chat <ref> to continue one."


def resolve(raw: str, office, router, history, states) -> tuple[str | None, list[dict]]:
    """The conversation a chat, item or document reference names, and the open items."""
    active, later = office.lanes(states)
    kind = raw[:1].lower()
    if kind == "c":
        return find(raw, "c", [i for i in histories(router, history) if is_chat_id(i)]), active + later
    if kind == "i":
        return find(raw, "i", [i["id"] for i in active + later]), active + later
    if kind == "d" or raw.lower().endswith(".md"):
        path = raw if raw.lower().endswith(".md") else None
        if path is None:
            files = build_catalogue(office.workspace)["files"]
            path = find(raw, "d", [f["path"] for f in files])
        return (DOCUMENT_CHAT_PREFIX + path if path else None), active + later
    return None, active + later


async def select(args, state, office, router, history) -> tuple[str, str | None]:
    """Pick the conversation the next plain message continues. Starts no AI turn."""
    if office is None:
        return "The workspace is unavailable. Check that the Roosta server is running.", None
    if not args:
        return USAGE["/chat"], None
    raw = " ".join(args)  # a document path may contain spaces
    target, items = await asyncio.to_thread(resolve, raw, office, router, history, office.runner.get_states())
    context = office.chat_item(target) if target else None
    if context is None or context["id"] != target:
        return f"No conversation matches {raw}. Send /chats, /inbox or /search for fresh references.", None
    lines = [f"Now chatting in: {title(target, router, history, items)} ({conversation_ref(target)})"]
    recent = excerpt(history.read(target), 2)
    lines += recent or ["No messages yet. Your next message starts this conversation."]
    if router and router.approval_in_progress(target):
        lines.append("An action is waiting for approval in the Roosta app.")
    return "\n".join(lines), target


async def read_history(parsed, state, office, router, history, states) -> str:
    args, page = parsed
    if args:
        target, items = await asyncio.to_thread(resolve, args[0], office, router, history, states)
        if target is None:
            return f"No conversation matches {args[0]}. Send /chats for fresh references."
    else:
        if not state.item:
            return "No Telegram chat yet. Send /history <ref> to read another conversation."
        target, items = state.item, []
    entries = excerpt(history.read(target), 10_000)
    if not entries:
        return "No messages yet."
    entries.reverse()  # newest first, so page 1 is the latest
    header = title(target, router, history, items)
    note = "" if target == state.item else f"\n\nSend /chat {conversation_ref(target)} to continue it."
    more = "/history" + (f" {args[0]}" if args else "")
    return f"{header}\n\n" + paged(entries, page, more, size=6) + note


def search(query: str, cat: dict) -> str:
    words = query.casefold().split()
    hits = []
    for f in cat["files"]:
        heading = (f["title"] + " " + f["path"]).casefold()
        body = f["text"].casefold()
        if all(w in heading or w in body for w in words):
            hits.append((not all(w in heading for w in words), -datetime.fromisoformat(f["modified"]).timestamp(), f))
    if not hits:
        return f"No documents match {query}."
    rows = []
    for _, _, f in sorted(hits, key=lambda hit: hit[:2])[:PAGE]:
        at = f["text"].lower().find(words[0])
        snippet = clip(f["text"][max(0, at - 40):at + 120] if at >= 0 else f.get("summary", ""), 140)
        project = f" · {f['project']}" if f.get("project") else ""
        rows.append(f"{ref('d', f['path'])} {clip(f['title'], 80)} – {f['path']}{project}\n  {snippet}")
    more = f"\n\nShowing {PAGE} of {len(hits)}. Add words to narrow it." if len(hits) > PAGE else ""
    return "\n".join(rows) + more + "\n\nSend /doc <ref> to read one."


def document(parsed, cat, office) -> str:
    args, page = parsed
    if not args:
        return USAGE["/doc"]
    raw = " ".join(args)  # a document path may contain spaces
    path = raw if raw.lower().endswith(".md") else find(raw, "d", [f["path"] for f in cat["files"]])
    if path is None:
        return f"No document matches {raw}. Send /search for fresh references."
    try:
        canonical, text, _ = read_document(office.workspace, path)
    except FileNotFoundError:
        return f"{path} no longer exists."
    except (OSError, UnicodeError, ValueError):
        return f"Cannot show {path}. Only visible workspace Markdown documents are available."
    body = split_front_matter(text)[0].strip()
    name = next((f["title"] for f in cat["files"] if f["path"] == canonical.as_posix()), canonical.stem)
    pages, rest = [], body
    while rest:
        cut = len(rest) if len(rest) <= DOC_PAGE else (rest.rfind("\n", 0, DOC_PAGE) + 1 or DOC_PAGE)
        pages.append(rest[:cut].strip())
        rest = rest[cut:]
    pages = [p for p in pages if p] or ["(empty document)"]
    if page > len(pages):
        return f"{name} has {len(pages)} page(s)."
    key = ref("d", canonical.as_posix())
    footer = (f"\n\nPage {page} of {len(pages)}. Send /doc {key} {page + 1} for more." if page < len(pages)
              else f"\n\nSend /chat {key} to discuss it.")
    return f"{name}\n{canonical.as_posix()}\n\n{pages[page - 1]}{footer}"


def list_projects(cat) -> str:
    found = projects(cat)
    if not found:
        return "No projects found. Projects are folders with a projects/<name>/README.md."
    rows = [f"{ref('p', c['id'])} {c['title']} – {len(c['paths'])} document(s)"
            + (f", {c['status']}" if c.get("status") else "") for c in found]
    return "\n".join(rows[:30]) + "\n\nSend /project <ref> for its documents."


def project(raw: str, cat) -> str:
    found = projects(cat)
    chosen = find(raw, "p", [c["id"] for c in found])
    c = next((c for c in found if c["id"] == chosen), None)
    if c is None:
        return f"No project matches {raw}. Send /projects for fresh references."
    titles = {f["path"]: f["title"] for f in cat["files"]}
    lines = [c["title"]]
    if c.get("summary"):
        lines.append(clip(c["summary"], 600))
    if c.get("overview"):
        lines.append(f"Overview: {ref('d', c['overview'])} {c['overview']}")
    lines.append(f"{len(c['paths'])} document(s):")
    lines += [f"{ref('d', p)} {titles.get(p, p)}" for p in c["paths"][:15]]
    if len(c["paths"]) > 15:
        lines.append(f"…and {len(c['paths']) - 15} more. Use /search to find others.")
    return "\n".join(lines)

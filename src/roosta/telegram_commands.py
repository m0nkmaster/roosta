"""Chat screens for Telegram and Teams: a home view, inbox triage, workers, chats and documents.

Each command or button tap returns a `Screen`: Telegram HTML plus buttons, which Teams shows
as numbered choices. Lists are buttons, so the user picks instead of typing references. Button data carries
a short typed reference derived from the target's stable ID, so a stale button can only
reach the same target or nothing. Only Done, Snooze, Run and choosing a conversation change
anything. Run queues a worker as the Workers page does; nothing here starts an AI chat turn.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
import hashlib
import html
from pathlib import Path
import re

from roosta import profile
from roosta.board import snooze_deadline
from roosta.chat_items import DOCUMENT_CHAT_PREFIX, WORKER_CHAT_PREFIX, archived_chats, chat_list, is_chat_id
from roosta.workspace import build_catalogue, read_document, split_front_matter

PAGE = 8
DOC_PAGE = 3000  # source characters per document page; one Telegram message holds 4096
UNAVAILABLE = "The workspace is unavailable. Check that the Roosta server is running."
EXPIRED = "That button is out of date. Send /start for a fresh screen."
ATTENTION = {"error", "blocked", "auth-failed", "auth failed", "interrupted"}
MARK = {"running": "▶", "success": "✓", "idle": "·", **{status: "⚠" for status in ATTENTION}}
PRESETS = {"1h": "one_hour", "tm": "tomorrow", "nm": "next_monday"}
UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}

MENU = [
    ("start", "Home: inbox, workers and chats"),
    ("inbox", "Open inbox items"),
    ("updates", "Latest result from each worker"),
    ("workers", "Workers and their status"),
    ("run", "Run a worker now"),
    ("chats", "Recent chats"),
    ("projects", "Projects and their documents"),
    ("search", "Find workspace documents"),
    ("new", "Start a new chat"),
    ("help", "How this works"),
]

HELP = ("<b>Roosta on Telegram</b>\n"
        "Send a message to chat in your selected conversation, or /new for a fresh one. "
        "Tap the buttons to move around. Approve actions in the Roosta app. Attachments are unsupported.\n\n"
        "/start home · /inbox · /updates · /workers · /chats · /projects\n"
        "/search <i>words</i> finds documents.\n"
        "Shortcuts take a name: /item, /done, /worker, /run, /project, /doc and /chat, for example /chat christmas.")

USAGE = {
    "/worker": "Send /worker and a name, for example /worker Ada.",
    "/run": "Send /run and a worker's name, for example /run Ada.",
    "/item": "Send /item and words from the item's title.",
    "/done": "Send /done and words from the item's title.",
    "/snooze": "Send /snooze, words from the item's title and a time such as 2h, 1d or 1w (up to 4 weeks).",
    "/chat": "Send /chat and words from a chat, item or document title.",
    "/search": "Send /search and some words.",
    "/doc": "Send /doc and a document path or title.",
    "/project": "Send /project and a project name.",
}
COMMANDS = {"/start", "/help", "/status", "/inbox", "/updates", "/workers", "/chats", "/history", "/projects",
            *USAGE}


@dataclass
class Office:
    """Shared app services the screens read, wired once in app.py."""
    workspace: Path
    runner: object
    board: object
    activity: object
    lanes: Callable[[list[dict]], tuple[list[dict], list[dict]]]
    chat_item: Callable[[str], dict | None]
    archived: Path


@dataclass
class Screen:
    text: str  # Telegram HTML; every interpolated value is escaped
    buttons: list[list[dict]] = field(default_factory=list)
    toast: str = ""  # a tap's brief confirmation
    select: str | None = None  # the conversation the next plain message continues
    new: bool = False  # post as a new message instead of editing the tapped one


# --- Formatting ---


def esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


def clip(text, limit=160) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def button(label, data) -> dict:
    return {"text": clip(label, 48), "callback_data": data}


def parse_time(iso):
    try:
        moment = datetime.fromisoformat(str(iso))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone()


def when(iso) -> str:
    moment = parse_time(iso)
    return f"{moment:%a} {moment.day} {moment:%b %H:%M}" if moment else ""


def short_when(iso) -> str:
    """The time for today, otherwise the date."""
    moment = parse_time(iso)
    if not moment:
        return ""
    if moment.date() == datetime.now().astimezone().date():
        return f"{moment:%H:%M}"
    return f"{moment:%a} {moment.day} {moment:%b}"


FENCE = re.compile(r"```[^\n]*\n?(.*?)```", re.S)
CODE = re.compile(r"`([^`\n]+)`")
LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", re.M)
BULLET = re.compile(r"^([ \t]*)[-*+][ \t]+", re.M)
BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__")
ITALIC = re.compile(r"(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])")


def markdown_html(text: str) -> str:
    """Model or document Markdown as Telegram HTML. Escapes first; only http(s) links become links.

    Unbalanced input can still produce markup Telegram rejects; the sender then falls back to plain text.
    """
    def styled(part):
        part = HEADING.sub(r"<b>\1</b>", esc(part))
        part = BULLET.sub(r"\1• ", part)
        part = BOLD.sub(lambda m: f"<b>{m[1] or m[2]}</b>", part)
        return ITALIC.sub(r"<i>\1</i>", part)

    def linked(part):
        out, pos = [], 0
        for m in LINK.finditer(part):
            label, url = styled(m[1]), m[2]
            out += [styled(part[pos:m.start()]),
                    f'<a href="{html.escape(url)}">{label}</a>' if url.startswith(("https://", "http://")) else label]
            pos = m.end()
        return "".join(out) + styled(part[pos:])

    def inline(part):
        out, pos = [], 0
        for m in CODE.finditer(part):
            out += [linked(part[pos:m.start()]), f"<code>{esc(m[1])}</code>"]
            pos = m.end()
        return "".join(out) + linked(part[pos:])

    out, pos = [], 0
    for m in FENCE.finditer(text):
        out += [inline(text[pos:m.start()]), f"<pre>{esc(m[1].rstrip())}</pre>"]
        pos = m.end()
    return "".join(out) + inline(text[pos:])


def plain(html_text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", html_text))


# --- References and paging ---


def ref(kind: str, stable_id: str) -> str:
    """A short typed reference derived from a stable ID, so a stale button never points elsewhere."""
    return kind + hashlib.sha256(stable_id.encode()).hexdigest()[:6]


def find(raw: str, kind: str, ids) -> str | None:
    """The one ID a reference names, or None when it names none or several."""
    matches = {i for i in ids if ref(kind, i) == raw.lower()}
    return matches.pop() if len(matches) == 1 else None


def pick(raw: str, kind: str, entries: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Entries (id, name) a typed reference or name means: by reference, exact name, then title words."""
    raw = raw.strip().casefold()
    for test in (lambda i, n: ref(kind, i) == raw, lambda i, n: raw in {i.casefold(), n.casefold()},
                 lambda i, n: raw in n.casefold()):
        if found := [(i, n) for i, n in entries if test(i, n)]:
            return found
    return []


def window(count: int, page: int, size: int) -> tuple[int, int]:
    pages = max(1, -(-count // size))
    return min(max(page, 1), pages), pages


def moves(verb: str, page: int, pages: int, back="‹ Prev", forward="Next ›") -> list[list[dict]]:
    row = ([button(back, f"{verb}:{page - 1}")] if page > 1 else []) + (
        [button(forward, f"{verb}:{page + 1}")] if page < pages else [])
    return [row] if row else []


def page_rows(entries: list[dict], page: int, verb: str, size=PAGE) -> tuple[list[list[dict]], int, int]:
    """One button per row for this page, then Prev/Next buttons that send `verb:<page>`."""
    page, pages = window(len(entries), page, size)
    return [[entry] for entry in entries[(page - 1) * size:page * size]] + moves(verb, page, pages), page, pages


def with_note(screen: Screen, toast: str) -> Screen:
    return replace(screen, toast=toast)


# --- Workers ---


def label(status) -> str:
    return str(status or "idle").replace("-", " ").replace("_", " ")


def mark(status) -> str:
    return MARK.get(str(status or "idle"), "·")


def short_name(state: dict) -> str:
    return str(state.get("nickname") or state.get("name") or state["id"]).strip()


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


def finished_runs(office, task_id=None) -> list[dict]:
    return [e for e in reversed(office.activity.recent(10_000)) if e.get("kind") == "skill"
            and e.get("status") != "running" and (task_id is None or e.get("task_id") == task_id)]


# --- Conversations ---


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
    return ref("c" if is_chat_id(item_id) else "i", item_id)


def excerpt(entries: list[dict], count: int, limit=300) -> list[str]:
    return [f"<b>{'You' if e.get('role') == 'user' else 'Roosta'}:</b> {esc(clip(e.get('text'), limit))}"
            for e in entries[-count:] if str(e.get("text") or "").strip()]


def resolve(raw: str, office, router, history, states) -> tuple[str | None, list[dict]]:
    """The conversation a chat (c), item (i), document (d) or worker (w) reference names."""
    active, later = office.lanes(states)
    kind = raw[:1].lower()
    if kind == "c":
        return find(raw, "c", [i for i in histories(router, history) if is_chat_id(i)]), active + later
    if kind == "i":
        return find(raw, "i", [i["id"] for i in active + later]), active + later
    if kind == "w":
        task = find(raw, "w", [s["id"] for s in states])
        return (WORKER_CHAT_PREFIX + task if task else None), active + later
    if kind == "d":
        path = find(raw, "d", [f["path"] for f in build_catalogue(office.workspace)["files"]])
        return (DOCUMENT_CHAT_PREFIX + path if path else None), active + later
    return None, active + later


def chosen(target, office, router, history, items) -> Screen:
    """Make `target` the selected chat, after checking it still resolves to the same conversation."""
    context = office.chat_item(target) if target else None
    if context is None or context["id"] != target:
        return Screen("That conversation isn't available any more.",
                      [[button("Chats", "c:1"), button("Inbox", "i:1")]], toast="Not available")
    lines = [f"Now chatting in <b>{esc(title(target, router, history, items))}</b>. Your next message goes here."]
    if recent := excerpt(history.read(target), 2):
        lines += ["", *recent]
    if router and router.approval_in_progress(target):
        lines.append("\n⏳ An action is waiting for approval in the Roosta app.")
    return Screen("\n".join(lines), select=target, new=True, toast="Switched chat")


# --- Screens ---


def home(state, office, router, history) -> Screen:
    if office is None:
        return Screen(esc(UNAVAILABLE) + "\n" + chat_line(state, router, history, []))
    states = office.runner.get_states()
    active, later = office.lanes(states)
    attention = [short_name(s) for s in states if s.get("status") in ATTENTION]
    running = [short_name(s) for s in states if s.get("status") == "running" or s.get("run_id")]
    if not states:
        workers_line = "Workers: none scheduled yet"
    elif attention:
        workers_line = f"Workers: ⚠ {esc(', '.join(attention))} need{'s' if len(attention) == 1 else ''} attention"
    else:
        workers_line = "Workers: all fine"
    if running:
        workers_line += f" · {esc(', '.join(running))} running"
    lines = ["<b>Roosta</b>", f"Inbox: {len(active)} open" + (f" · {len(later)} later" if later else ""),
             workers_line]
    board = next((s for s in states if s["id"] == "assistant"), {})
    if board.get("last_run"):
        lines.append(f"Board checked {esc(short_when(board['last_run']))}")
    lines.append(chat_line(state, router, history, active + later))
    return Screen("\n".join(lines), [
        [button(f"Inbox ({len(active)})", "i:1"), button("Updates", "u:1")],
        [button("Workers", "w:1"), button("Chats", "c:1")],
        [button("Projects", "p:1"), button("Search", "s")],
    ])


def chat_line(state, router, history, items) -> str:
    if not state.item:
        return f"No {state.channel} chat yet. Send a message to start one."
    return f"Chatting in <i>{esc(title(state.item, router, history, items))}</i>"


def inbox(active, later, page, note="") -> Screen:
    entries = [button(("● " if i.get("new") else "") + (i.get("title") or "Item"), f"it:{ref('i', i['id'])}")
               for i in active]
    rows, page, pages = page_rows(entries, page, "i")
    header = f"<b>Inbox</b> · {len(active)} open" + (f" · {len(later)} later" if later else "")
    header += f" · page {page} of {pages}" if pages > 1 else ""
    header += "" if active else "\nNothing needs you right now."
    rows.append(([button(f"Later ({len(later)})", "l:1")] if later else []) + [button("‹ Home", "h")])
    return Screen((note + "\n\n" if note else "") + header, rows)


def later_list(later, page) -> Screen:
    entries = [button(f"{i.get('title') or 'Item'} · {short_when(i.get('snoozed_until'))}", f"it:{ref('i', i['id'])}")
               for i in later]
    rows, _, _ = page_rows(entries, page, "l")
    return Screen(f"<b>Later</b> · {len(later)} snoozed or scheduled", rows + [[button("‹ Inbox", "i:1")]])


def item(target, router, history, active) -> Screen:
    key = ref("i", target["id"])
    lines = [f"<b>{esc(target.get('title') or 'Item')}</b>"]
    lines += [esc(clip(target[name], 600)) for name in ("why", "situation") if target.get(name)]
    if target.get("opening_move"):
        lines.append(f"<i>Next: {esc(clip(target['opening_move'], 300))}</i>")
    if target.get("snoozed_until"):
        lines.append(f"Snoozed until {esc(when(target['snoozed_until']))}")
    if router and router.approval_in_progress(target["id"]):
        lines.append("⏳ An action is waiting for approval in the Roosta app.")
    if recent := excerpt(history.read(target["id"]), 2, 200):
        lines += ["", *recent]
    rows = [[button("💬 Chat about it", f"go:{key}"), button("✓ Done", f"dn:{key}")]]
    if any(i["id"] == target["id"] for i in active):
        rows.append([button("Snooze 1h", f"sz:{key}:1h"), button("Tomorrow", f"sz:{key}:tm"),
                     button("Monday", f"sz:{key}:nm")])
    links = [{"text": clip(link.get("label") or "Open", 48), "url": link["url"]}
             for link in target.get("links") or []
             if isinstance(link, dict) and str(link.get("url", "")).startswith(("https://", "http://"))][:4]
    rows += [links[n:n + 2] for n in range(0, len(links), 2)]
    rows += [[button("📄 " + (doc.get("label") or doc["path"]), f"d:{ref('d', doc['path'])}:1")]
             for doc in (target.get("documents") or [])[:3] if isinstance(doc, dict) and doc.get("path")]
    return Screen("\n".join(lines), rows + [[button("‹ Inbox", "i:1")]])


def close(target, office, states, channel) -> Screen:
    name = clip(target.get("title") or "Item", 90)
    try:
        office.board.mark_handled(target["id"], f"Closed by {profile.load().user} from {channel}", target)
    except (OSError, ValueError):
        return Screen(f"Could not close {esc(name)}. Try again in the Roosta app.", [[button("‹ Inbox", "i:1")]])
    note = f"✓ Closed <b>{esc(name)}</b>. Its conversation stays in Chats."
    return with_note(inbox(*office.lanes(states), 1, note), "Closed")


def park(target, until: datetime, office, states) -> Screen:
    name = clip(target.get("title") or "Item", 90)
    active, later = office.lanes(states)
    if not any(i["id"] == target["id"] for i in active):
        return inbox(active, later, 1, f"{esc(name)} is already parked until {esc(when(target.get('snoozed_until')))}.")
    try:
        office.board.snooze(target["id"], until.astimezone(timezone.utc).isoformat())
    except (OSError, ValueError):
        return Screen("Could not snooze the item. Try again in the Roosta app.", [[button("‹ Inbox", "i:1")]])
    note = f"Snoozed <b>{esc(name)}</b> until {esc(when(until.isoformat()))} {esc(until.astimezone().tzname())}."
    return with_note(inbox(*office.lanes(states), 1, note), "Snoozed")


def workers(states, page) -> Screen:
    if not states:
        return Screen("No workers are scheduled yet. Add them in the Roosta app.", [[button("‹ Home", "h")]])
    attention = sum(s.get("status") in ATTENTION for s in states)
    header = f"<b>Workers</b> · {len(states)}" + (f" · ⚠ {attention} need attention" if attention else " · all fine")
    rank = lambda s: (0 if s.get("status") in ATTENTION else 1 if s.get("status") == "running" else 2,
                      short_name(s).casefold())
    entries = [button(f"{mark(s.get('status'))} {short_name(s)}", f"wd:{ref('w', s['id'])}")
               for s in sorted(states, key=rank)]
    rows, _, _ = page_rows(entries, page, "w")
    return Screen(header, rows + [[button("Updates", "u:1"), button("‹ Home", "h")]])


def worker(s, office) -> Screen:
    key = ref("w", s["id"])
    output = s.get("last_output") if isinstance(s.get("last_output"), dict) else {}
    status = f"{mark(s.get('status'))} {label(s.get('status'))}" + (" · queued" if s.get("queued") else "")
    status += f" · last run {when(s['last_run'])}" if s.get("last_run") else " · not run yet"
    lines = [f"<b>{esc(short_name(s))}</b> · <i>{esc(s.get('skill') or s['id'])}</i>",
             f"Schedule: {esc(schedule(s))}", esc(status)]
    if output.get("summary"):
        lines += ["", "<b>Latest result</b>", esc(clip(output["summary"], 1500))]
    if s.get("last_error"):
        lines += ["", "<b>Last error</b>", esc(clip(s["last_error"], 400))]
    if s.get("config_error"):
        lines += ["", "<b>Configuration problem</b>", esc(clip(s["config_error"], 400))]
    return Screen("\n".join(lines), [[button("▶ Run now", f"wn:{key}"), button("Run history", f"wr:{key}:1")],
                                      [button("💬 1:1 chat", f"go:{key}"), button("‹ Workers", "w:1")]])


def run_now(s, office) -> Screen:
    """Queue a manual run, as the Workers page's Run button does. A queued or running worker is not run twice."""
    name = esc(short_name(s))
    if s.get("status") == "running" or s.get("run_id"):
        note, toast = f"{name} is already running.", "Already running"
    elif s.get("queued"):
        note, toast = f"{name} is already queued to run.", "Already queued"
    elif office.runner.trigger(s["id"]):
        note, toast = f"▶ Run requested for {name}. It starts as soon as the worker is free.", "Run requested"
        s = next((fresh for fresh in office.runner.get_states() if fresh["id"] == s["id"]), s)
    else:
        note, toast = f"Could not start {name}. Check Workers in the Roosta app.", "Could not start"
    screen = worker(s, office)
    return replace(screen, text=f"{note}\n\n{screen.text}", toast=toast)


def runs(s, office, page) -> Screen:
    key = ref("w", s["id"])
    found = finished_runs(office, s["id"])
    page, pages = window(len(found), page, 6)
    lines = [f"<b>{esc(short_name(s))}</b> · run history" + (f" · page {page} of {pages}" if pages > 1 else "")]
    lines += [f"\n{mark(e.get('status'))} <b>{esc(when(e.get('finished') or e.get('started')))}</b>\n"
              f"{esc(clip(e.get('summary') or label(e.get('status')), 300))}"
              for e in found[(page - 1) * 6:page * 6]] or ["No finished runs yet."]
    rows = moves(f"wr:{key}", page, pages, "‹ Newer", "Older ›") + [[button(f"‹ {short_name(s)}", f"wd:{key}")]]
    return Screen("\n".join(lines), rows)


def updates(states, office, page) -> Screen:
    """The latest finished run per worker, failures first. A later success replaces an earlier failure."""
    latest = {}
    for run in finished_runs(office):
        latest.setdefault(run.get("task_id"), run)
    by_id = {s["id"]: s for s in states}
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    found = sorted(((by_id[t], r) for t, r in latest.items() if t in by_id),
                   key=lambda pair: (pair[1].get("status") == "success",
                                     -(parse_time(pair[1].get("finished")) or oldest).timestamp()))
    if not found:
        return Screen("No finished worker runs yet.", [[button("‹ Home", "h")]])
    page, pages = window(len(found), page, PAGE)
    shown = found[(page - 1) * PAGE:page * PAGE]
    lines = ["<b>Updates</b> · latest from each worker" + (f" · page {page} of {pages}" if pages > 1 else "")]
    lines += [f"\n{mark(r.get('status'))} <b>{esc(short_name(s))}</b> · {esc(short_when(r.get('finished')))}\n"
              f"{esc(clip(r.get('summary') or label(r.get('status')), 110))}" for s, r in shown]
    names = [button(short_name(s) + " ›", f"wd:{ref('w', s['id'])}") for s, _ in shown]
    rows = [names[n:n + 2] for n in range(0, len(names), 2)] + moves("u", page, pages)
    return Screen("\n".join(lines), rows + [[button("‹ Home", "h")]])


def chats(state, office, router, history, page, query="") -> Screen:
    try:
        archived = archived_chats(office.archived)
    except (OSError, ValueError):
        archived = {}
    entries = []
    for row in chat_list(histories(router, history), archived):
        name = title(row["id"], router, history)
        if query and query.casefold() not in f"{name} {row.get('preview', '')}".casefold():
            continue
        entries.append(button(f"{'▶ ' if row['id'] == state.item else ''}{name} · {short_when(row['at'])}",
                              f"cv:{conversation_ref(row['id'])}"))
    if not entries:
        text = f"No chats match {esc(query)}." if query else "No chats yet. Send a message to start one."
        return Screen(text, [[button("‹ Home", "h")]])
    header = f"<b>Chats</b> · {len(entries)}" + (f" matching {esc(query)}" if query else "")
    header += f"\n▶ marks your {state.channel} chat." if state.item else ""
    if query:  # button data cannot carry the query, so a search shows one page
        rows = [[entry] for entry in entries[:PAGE]]
        header += "\nAdd words to narrow it." if len(entries) > PAGE else ""
    else:
        rows, _, _ = page_rows(entries, page, "c")
    return Screen(header, rows + [[button("‹ Home", "h")]])


def conversation(target, state, router, history, items, page) -> Screen:
    """Recent messages, newest page first. Reading never changes the selected chat."""
    key = conversation_ref(target)
    entries = excerpt(history.read(target), 10_000)[::-1]
    page, pages = window(len(entries), page, 6)
    lines = [f"<b>{esc(title(target, router, history, items))}</b>" + (f" · page {page} of {pages}" if pages > 1 else "")]
    shown = entries[(page - 1) * 6:page * 6][::-1]
    lines += ["", *shown] if shown else ["No messages yet."]
    rows = moves(f"hs:{key}", page, pages, "‹ Newer", "Older ›")
    if target == state.item:
        lines.append(f"\nThis is your {state.channel} chat.")
    else:
        rows.append([button("💬 Continue here", f"go:{key}")])
    return Screen("\n".join(lines), rows + [[button("‹ Chats", "c:1")]])


async def catalogue(office) -> dict:
    return await asyncio.to_thread(build_catalogue, office.workspace)


def collections(cat: dict) -> list[dict]:
    return [c for c in cat["collections"] if c.get("group") in {"projects", "work"}]


def projects(cat, page) -> Screen:
    found = collections(cat)
    if not found:
        return Screen("No projects yet. A project is a folder with projects/&lt;name&gt;/README.md.",
                      [[button("‹ Home", "h")]])
    entries = [button(f"{c['title']} · {len(c['paths'])} doc{'s' if len(c['paths']) != 1 else ''}",
                      f"pd:{ref('p', c['id'])}:1") for c in found]
    rows, _, _ = page_rows(entries, page, "p")
    return Screen(f"<b>Projects</b> · {len(found)}", rows + [[button("‹ Home", "h")]])


def project(c, cat, page) -> Screen:
    titles = {f["path"]: f["title"] for f in cat["files"]}
    lines = [f"<b>{esc(c['title'])}</b>" + (f" · {esc(c['status'])}" if c.get("status") else "")]
    if c.get("summary"):
        lines.append(esc(clip(c["summary"], 600)))
    paths = ([c["overview"]] if c.get("overview") else []) + [p for p in c["paths"] if p != c.get("overview")]
    entries = [button("📄 " + titles.get(p, p), f"d:{ref('d', p)}:1") for p in paths]
    rows, _, _ = page_rows(entries, page, f"pd:{ref('p', c['id'])}")
    return Screen("\n".join(lines), rows + [[button("‹ Projects", "p:1")]])


def document(path, cat, office, page) -> Screen:
    try:
        canonical, text, _ = read_document(office.workspace, path)
    except FileNotFoundError:
        return Screen(f"{esc(path)} no longer exists.", [[button("‹ Home", "h")]])
    except (OSError, UnicodeError, ValueError):
        return Screen(f"Cannot show {esc(path)}. Only visible workspace Markdown documents are available.",
                      [[button("‹ Home", "h")]])
    relative = canonical.as_posix()
    pages, rest = [], split_front_matter(text)[0].strip()
    while rest:
        cut = len(rest) if len(rest) <= DOC_PAGE else (rest.rfind("\n", 0, DOC_PAGE) + 1 or DOC_PAGE)
        pages.append(rest[:cut].strip())
        rest = rest[cut:]
    pages = [p for p in pages if p] or ["(empty document)"]
    page, count = window(len(pages), page, 1)
    key = ref("d", relative)
    name = next((f["title"] for f in cat["files"] if f["path"] == relative), canonical.stem)
    header = f"<b>{esc(name)}</b>\n<i>{esc(relative)}</i>" + (f" · page {page} of {count}" if count > 1 else "")
    rows = moves(f"d:{key}", page, count) + [[button("💬 Chat about this", f"go:{key}")],
                                             [button("Projects", "p:1"), button("‹ Home", "h")]]
    return Screen(f"{header}\n\n{markdown_html(pages[page - 1])}", rows)


def search(query: str, cat: dict) -> Screen:
    words = query.casefold().split()
    hits = []
    for f in cat["files"]:
        heading, body = (f["title"] + " " + f["path"]).casefold(), f["text"].casefold()
        if all(w in heading or w in body for w in words):
            hits.append((not all(w in heading for w in words), -datetime.fromisoformat(f["modified"]).timestamp(), f))
    if not hits:
        return Screen(f"No documents match {esc(query)}.", [[button("‹ Home", "h")]])
    hits.sort(key=lambda hit: hit[:2])
    lines, rows = [f"<b>Search</b> · {esc(query)} · {len(hits)} found"], []
    for _, _, f in hits[:6]:
        at = f["text"].lower().find(words[0])
        snippet = clip(f["text"][max(0, at - 40):at + 120] if at >= 0 else f.get("summary", ""), 140)
        project_name = f" · {esc(f['project'])}" if f.get("project") else ""
        lines.append(f"\n<b>{esc(clip(f['title'], 80))}</b>{project_name}\n<i>{esc(f['path'])}</i>\n{esc(snippet)}")
        rows.append([button("📄 " + f["title"], f"d:{ref('d', f['path'])}:1")])
    if len(hits) > 6:
        lines.append("\nAdd words to narrow it.")
    return Screen("\n".join(lines), rows + [[button("‹ Home", "h")]])


def choose(prompt: str, rows: list[list[dict]]) -> Screen:
    return Screen(esc(prompt), rows + [[button("‹ Home", "h")]])


# --- Dispatch ---


async def command(name: str, args: list[str], state, office, router, history, sent_at: int) -> Screen:
    """A typed command. Missing arguments return usage; nothing here starts an AI turn."""
    if name not in COMMANDS:
        return Screen(f"Unknown command {esc(name)}. Send /help for the list.")
    if name in {"/start", "/status"}:
        return home(state, office, router, history)
    if name == "/help":
        return Screen(HELP, [[button("‹ Home", "h")]])
    if office is None:
        return Screen(esc(UNAVAILABLE))
    if name in USAGE and not args:
        return Screen(esc(USAGE[name]))
    states = office.runner.get_states()
    page = int(args[-1]) if args and args[-1].isdigit() else 1
    words = " ".join(args)
    if name == "/inbox":
        return inbox(*office.lanes(states), page)
    if name == "/workers":
        return workers(states, page)
    if name == "/updates" and not args:
        return updates(states, office, 1)
    if name in {"/worker", "/updates", "/run"}:
        found = pick(words, "w", [(s["id"], short_name(s)) for s in states])
        if len(found) != 1:
            return choose(f"No worker matches {words}." if not found else "Which worker?",
                          [[button(n, f"wd:{ref('w', i)}")] for i, n in found[:PAGE]])
        s = next(s for s in states if s["id"] == found[0][0])
        if name == "/run":
            return run_now(s, office)
        return worker(s, office) if name == "/worker" else runs(s, office, 1)
    if name in {"/item", "/done", "/snooze"}:
        return item_command(name, args, state, office, router, history, states, sent_at)
    if name == "/chats":
        return chats(state, office, router, history, 1, words)
    if name in {"/chat", "/history"}:
        if name == "/history" and not args:
            if not state.item:
                return Screen(f"No {state.channel} chat yet. Send a message to start one.")
            return conversation(state.item, state, router, history, [], 1)
        return await typed_conversation(name, words, state, office, router, history, states)
    cat = await catalogue(office)
    if name == "/search":
        return search(words, cat)
    if name == "/projects":
        return projects(cat, page)
    if name == "/project":
        found = pick(words, "p", [(c["id"], c["title"]) for c in collections(cat)])
        if len(found) != 1:
            return choose(f"No project matches {words}." if not found else "Which project?",
                          [[button(n, f"pd:{ref('p', i)}:1")] for i, n in found[:PAGE]])
        return project(next(c for c in collections(cat) if c["id"] == found[0][0]), cat, 1)
    # /doc: a path (which may contain spaces), a reference or title words, then an optional page.
    raw = " ".join(args[:-1]) if len(args) > 1 and args[-1].isdigit() else words
    if raw.lower().endswith(".md"):
        return document(raw, cat, office, page)
    found = pick(raw, "d", [(f["path"], f["title"]) for f in cat["files"]])
    if len(found) != 1:
        return choose(f"No document matches {raw}." if not found else "Which document?",
                      [[button("📄 " + n, f"d:{ref('d', i)}:1")] for i, n in found[:PAGE]])
    return document(found[0][0], cat, office, page)


def item_command(name, args, state, office, router, history, states, sent_at) -> Screen:
    active, later = office.lanes(states)
    words, duration = " ".join(args), None
    if name == "/snooze":
        match = re.fullmatch(r"([1-9][0-9]{0,3})([mhdw])", args[-1].lower()) if len(args) > 1 else None
        seconds = int(match[1]) * UNITS[match[2]] if match else 0
        if not 60 <= seconds <= 4 * UNITS["w"]:
            return Screen(esc(USAGE["/snooze"]))
        words, duration = " ".join(args[:-1]), timedelta(seconds=seconds)
    found = pick(words, "i", [(i["id"], i.get("title") or "") for i in active + later])
    if len(found) != 1:
        # Several matches never act: the user picks one and acts from its screen.
        return choose(f"No open item matches {words}." if not found else "Which item?",
                      [[button(n or "Item", f"it:{ref('i', i)}")] for i, n in found[:PAGE]])
    target = next(i for i in active + later if i["id"] == found[0][0])
    if name == "/item":
        return item(target, router, history, active)
    if name == "/done":
        return close(target, office, states, state.channel)
    # Count from the message's own time so a replayed update parks the item until the same moment.
    return park(target, datetime.fromtimestamp(sent_at, timezone.utc) + duration, office, states)


async def typed_conversation(name, raw, state, office, router, history, states) -> Screen:
    active, later = office.lanes(states)
    if raw.lower().endswith(".md"):
        target, items = DOCUMENT_CHAT_PREFIX + raw, active + later
    else:
        target, items = await asyncio.to_thread(resolve, raw, office, router, history, states)
    if target is None:
        chat_ids = [i for i in histories(router, history) if is_chat_id(i)]
        entries = [(i["id"], i.get("title") or "") for i in active + later] + [
            (i, title(i, router, history)) for i in chat_ids]
        found = pick(raw, "x", entries)
        if len(found) != 1:
            data = "go:{}" if name == "/chat" else "hs:{}:1"
            return choose(f"No conversation matches {raw}." if not found else "Which conversation?",
                          [[button(n or "Chat", data.format(conversation_ref(i)))] for i, n in found[:PAGE]])
        target, items = found[0][0], active + later
    if name == "/chat":
        return chosen(target, office, router, history, items)
    return conversation(target, state, router, history, items, 1)


async def tap(data: str, state, office, router, history) -> Screen:
    """A button tap. Data is `verb[:reference][:page or preset]`; anything stale gets a fresh screen."""
    if office is None:
        return Screen(esc(UNAVAILABLE), toast="Unavailable")
    verb, *args = data.split(":")
    page = int(args[-1]) if args and args[-1].isdigit() else 1
    states = office.runner.get_states()
    if verb == "h":
        return home(state, office, router, history)
    if verb == "s":
        return Screen("Send /search and some words, for example /search budget.", [[button("‹ Home", "h")]])
    if verb in {"i", "l", "it", "dn", "sz"}:
        active, later = office.lanes(states)
        if verb == "i":
            return inbox(active, later, page)
        if verb == "l":
            return later_list(later, page)
        target_id = find(args[0], "i", [i["id"] for i in active + later]) if args else None
        target = next((i for i in active + later if i["id"] == target_id), None)
        if target is None:
            return with_note(inbox(active, later, 1, "That item is no longer open."), "No longer open")
        if verb == "it":
            return item(target, router, history, active)
        if verb == "dn":
            return close(target, office, states, state.channel)
        if len(args) != 2 or args[1] not in PRESETS:
            return Screen(EXPIRED)
        return park(target, datetime.fromisoformat(snooze_deadline(PRESETS[args[1]])), office, states)
    if verb == "w":
        return workers(states, page)
    if verb == "u":
        return updates(states, office, page)
    if verb in {"wd", "wr", "wn"}:
        task = find(args[0], "w", [s["id"] for s in states]) if args else None
        s = next((s for s in states if s["id"] == task), None)
        if s is None:
            return with_note(workers(states, 1), "Worker not found")
        if verb == "wn":
            return run_now(s, office)
        return worker(s, office) if verb == "wd" else runs(s, office, page)
    if verb == "c":
        return chats(state, office, router, history, page)
    if verb in {"cv", "hs", "go"} and args:
        target, items = await asyncio.to_thread(resolve, args[0], office, router, history, states)
        if verb == "go":
            return chosen(target, office, router, history, items)
        if target is None:
            return with_note(chats(state, office, router, history, 1), "Chat not found")
        return conversation(target, state, router, history, items, page if verb == "hs" else 1)
    if verb in {"p", "pd", "d"}:
        cat = await catalogue(office)
        if verb == "p":
            return projects(cat, page)
        if verb == "pd":
            project_id = find(args[0], "p", [c["id"] for c in collections(cat)]) if args else None
            c = next((c for c in collections(cat) if c["id"] == project_id), None)
            return project(c, cat, page) if c else with_note(projects(cat, 1), "Project not found")
        path = find(args[0], "d", [f["path"] for f in cat["files"]]) if args else None
        if path is None:
            return Screen("That document isn't available any more.", [[button("‹ Home", "h")]], toast="Not found")
        return document(path, cat, office, page)
    return Screen(EXPIRED)

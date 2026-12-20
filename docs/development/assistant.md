# Assistant board and conversations

[Agent guide](../../AGENTS.md). Read before changing board feeds, chat identity, markers, reminders or approvals.
Implementation: `src/roosta/chat.py`, `board.py` (card normalisation, feed merging, reminders,
setup and health), `chat_items.py` (open, document, worker and new-worker chats), `app.py`
(routes) and `static/assistant.html`. Store paths
starting `assistant/` are under the workspace's `.office/state/`. Also see
[harnesses](harnesses.md) and [shared UI rules](ui.md).

## Board and document contracts

`/assistant` is a chat-app **board**. Left rail = the things that genuinely need the user now; right pane = a live conversation about the selected one. The spirit: **awareness in, judgement-ranked attention out, chat to resolve, workspace for memory.** Per-item compact conversation continuity persists locally; durable business outcomes still belong in the workspace (`projects/`, `PRIORITIES.md`, `notes/`).


- **Assistant task** (`assistant` skill, run as the `assistant` task in `tasks.yaml`): periodically reads the workspace + connected tools, judges what needs the user, and emits a minimal ranked `items` doc (`{id,project_ref,title,why,situation,opening_move,action_owner,action_label,action_type,links,documents,new}` + `done_today`). `id` identifies one distinct attention item and stays stable while that reason remains open. `project_ref` optionally names the single canonical workspace project directory, after the assistant task verifies its README, but is context only: several items from the same project always retain separate conversations. Lifecycle state is unified under the gitignored `.office/state/assistant/` directory (`seen.json`, `handled.json`, `snoozed.json`). `action_type` is an optional visual category (`chat`, `ticket`, `email`, `standup`, `meeting`, `document`, `review`, `decision`, `task`); `normalise_board_doc` infers it from the proposed opening move when absent, so old cached items also get a clear badge. `action_owner` says whether the Assistant can handle the next move or the user must act; `action_label` supplies the specific button wording, with safe category-based fallbacks for older cached items. `links` is a short list of `{label,url}` direct CTAs (Teams permalink, Jira/PR URL, calendar/doc) - `_normalise_links` drops any non-http(s) link and caps at 4, so a fabricated or unsafe URL cannot render as a CTA. It also repairs group-chat links whose conversation id ends in `@thread.v2` by replacing channel-only query fields with `context={"contextType":"chat"}`; channel `@thread.tacv2` links remain unchanged. `documents` is a separate list of `{label,path}` CTAs for relative Markdown files inside the workspace and outside `dashboard/`. `/document?path=...` renders them inside the app through the path-validated, read-only `/api/workspace/document` endpoint. A scheduled feed's top-level `details.draft` is attached as `Open draft` to its matching item, including legacy rolling-comms output. The board **re-verifies live state each pass** and drops items resolved out-of-band rather than nagging from memory; it caps at ~5-7 items.

- **Board state is not chat state.** `board_state.BoardState` owns the closed, snoozed, first-seen
  and merged card stores and reminders in `.office/state/assistant/`. `app.py` builds it at import,
  so closing, snoozing and reminders work even when no AI connection can run. `ChatRouter` gets the
  same instance and only records outcomes (DONE, DEFER, REMIND) through it.
- Board cards may link Markdown records under `.office/engineer/`, including upstream feedback drafts. The viewer validates the resolved target before reading it.

- **Workspace documents stay one click away.** The chat prompt tells the actor to return created or
  referenced Markdown documents as relative Markdown links. As a backstop, the sanitised reply
  renderer turns an inline-code relative `.md` path into an in-app document link. Absolute paths,
  traversal, URLs and dashboard internals are never linked; the document endpoint still performs
  authoritative server-side path validation. Markdown links to workspace skill forks and to files under
  `.agents/skills/<skill>/` open in the same viewer. A heading fragment such as `#workspace-scope`
  scrolls to the first matching heading on load. An unmatched fragment opens the full document at the top.

- **Documents can open their own chat.** The viewer's *Chat about this* opens
  `/assistant?item=doc:<workspace path>`, a persistent standing thread like `person:` (no Close or
  Not now). `document_chat_item` resolves it through `resolve_workspace_markdown`, so an invented or
  escaping path 404s on document lookup. The submitted path has a 500-character limit before trimming, excluding `doc:`.
  Opening a saved chat keeps the submitted ID and its transcript. On an alias, the browser follows the validated canonical URL only when a successful history read finds no conversation and the submitted ID has no local draft, skill, context or uploads.
  An unavailable document or invalid history path keeps the submitted ID for local draft recovery. Workspace links preserve saved text and context on the chosen ID. Returning from the attachment picker replaces or clears context on the ID that opened it, even if its document alias now points elsewhere.
  The pane polls history with that ID. Sending returns 409 if the path now resolves to a different document. The composer keeps its text and pending uploads until the server accepts the send.
  The item sets `project_ref` when the document sits under `projects/<slug>/`.

- **The chat shows its document alongside.** `showDocPane` in `static/assistant.html` renders the
  first linked workspace document (a `doc:` thread's own path, or an item's first `documents` entry) in a
  right-hand pane via `/api/workspace/document`; hidden under 1100px, ✕ hides it until the next item opens. The pane shares the [manual Markdown editor](ui.md#workspace-and-documents). Editing works independently of the chat and its history. Relative document links in this pane resolve from the displayed document’s folder; in chat replies they resolve from the workspace root. Neither can traverse above the workspace.

- **The rail has two tabs: Inbox and Chats.** Inbox is what the assistant raises; Chats is what the user
  starts. `/api/board` returns `chats` (`chat_list`): every `chat:`, `worker:`, `hire:` and `doc:` thread with
  history, newest activity first, capped at 100. Opening a chat switches to its tab. The page names
  the chats it has opened in `/api/board?thread=` (`standing_thread_ids`, capped at 20) so only
  their transcripts come back with the board. The page sends one query parameter per id so document paths containing commas stay intact. The API also accepts legacy comma-separated `threads`.

- **✕ archives a chat, never deletes it.** `POST /api/chats/archive` records the close time and displayed
  title in `assistant/archived-chats.json` for chats with history. The Chats tab offers Undo for
  ten seconds. Settings previews the newest 10 still-closed chats and can expand to the latest 50 by close time
  (`GET /api/chats/archived`), including legacy timestamp-only records. A newer message brings
  a chat back automatically. Undo and Settings both call `POST /api/chats/restore {item_id}` and
  open the original thread. Its restore time ranks it among recent chats even if its last message
  predates the 100-row rail. Closing and restoring leave transcripts and running turns intact.

- **First assistant pass.** A successful `roosta snapshot board` with empty active and deferred
  card lists allows the assistant task to start from an empty board before a cache exists. If the
  snapshot fails and the prior cards cannot be recovered from cache, the assistant task reports an
  error without items so the runner carries its previous cards forward.
- **Scheduled sensor feeds.** Every scheduled task may return board-shaped items in
  `details.items`; there is no allowlist. `/api/board` merges each task's latest findings into the
  assistant snapshot by stable id (`merge_board_feed_items`). A repeated id **refines** the
  existing card: tasks apply oldest output first (`output_at`, falling back to `last_run`), supplied fields replace older wording (the
  assistant task's included), omitted fields stay, links and documents combine, and an untitled update
  for an unknown id is dropped. Skills avoid duplicates by reading the board and reusing an
  existing card's id - see [board contract](../../src/roosta/skills/assistant/references/board-contract.md). Duplicates
  under different ids are resolved by the assistant task's `details.merges` map, persisted by
  `BoardState.record_merges` in `assistant/merged.json` and applied via `resolve_alias` before
  merging; the card the user has a conversation on always keeps its id. A folded duplicate only fills
  blank fields and adds links and documents: the kept card is the assistant task's synthesis, so it
  never takes the duplicate's title or wording.

- **Executive brief, not wall of text.** Each item answers what changed, why it matters now, and
  what happens next. Headlines carry outcomes rather than ticket lists; context is at most two
  short sentences; the recommendation is visually separated, names its owner, and uses a specific
  action button instead of a generic "Go". The card body fields (`why`, `situation`,
  `opening_move`) render Markdown via the same `md()`/`marked` path as chat - bullets, tables and
  inline links display in both streamed and restored replies. Rendered Markdown is reduced to an
  allowlist of structural tags and safe HTTP(S) links; `title` and labels stay plain escaped text.

- **Personal ordering stays local.** The rail can retain the assistant task's recommended order or sort
  by newest, action type, or a visible 1-5 importance score calculated from urgency language,
  ownership, newness and decision work. Pinned items always stay above the selected order. Sort and
  pin preferences live in browser storage because they are presentation choices, not shared work
  state.

- **User-owned recommendations are display-only.** Only `action_owner: assistant` renders an action
  button that starts an empty-message AI turn. Items owned by the user (`action_owner: user`) show their full context and
  recommendation without triggering AI; direct destinations belong in `links`.

- **Chat AI settings are tucked behind the sliders icon below the composer, on the right.** The icon opens a non-modal popover above the composer without moving the text box. Its model shortlist always includes the current pick, distinguishes a pin from following the account default, and links to a searchable list for larger catalogues. Both lists show recently selected or used models for this account first, newest first, followed by the provider’s catalogue order. A saved model choice or a dispatched chat turn with a known model updates this workspace history. Picking a model saves and closes; account and supported effort choices save and return to the shortlist. The current model name sits immediately left of the icon; both are part of the same keyboard-accessible picker button. The closed composer reads the chat selection and resolves the catalogue name when needed. If the runtime does not identify its default, the label says so rather than guessing. Settings owns account setup and defaults. A chat override takes priority without changing other chats or workers. Selecting effort on an inherited model pins that model and effort. Choices persist by item id without adding a message, even before the first send. Changing accounts keeps the transcript and seeds a fresh runtime session from the topic summary and, if incomplete, recent context. Changing only model or effort reuses the session. Running replies, queued messages, pending approvals and active senders block changes.

- **Composer hierarchy.** The paperclip menu (upload from this computer, or add from Workspace),
  textarea and Send share one compact row; upload and context-file tags sit above only when
  selected. Paste and drag-and-drop also upload. Group Not now and Close in the conversation header. Textarea growth never
  stretches adjacent buttons. The attachment SVG is inline: a cached external sprite can leave a
  newly added symbol blank even when the page HTML is fresh.

- **Uploads.** Files from the computer are stored under `assistant/uploads/<hashed item id>/`
  (item ids are untrusted, so never used in a path), at most 20 MB each, 8 per message and 200 MB
  per conversation. Image types are sniffed from magic bytes; everything else, including HTML and
  SVG, is served as a download with `nosniff`. Chat image thumbnails open a modal preview;
  Close or Escape dismisses it without navigating away from the conversation. The upload POST is a raw body and refuses
  cross-origin requests. A send carries `uploads: [id]`; the turn's item gains `uploaded_files`
  with workspace-relative paths the model opens with its own read tool, never inlined, so non-image
  formats depend on the harness. History stores `{id, name, size, image}` only. Archiving keeps
  files; firing a worker removes them.

- **Close feedback uses Tabler.** Show a dismissible native toast for a closed action and a native
  success alert with Undo in the completed conversation. Page JavaScript manages visibility and
  expiry; preserve the standard component appearance and reduced-motion accessibility.

## First-run AI prerequisite

`setup_item()` offers the deterministic `roosta-ai-setup` card whenever no AI connection can run,
including in an established workspace, because every chat and worker needs one; otherwise it
checks whether workspace setup is pending (an empty profile or an existing setup conversation).
The AI card stays until the default named account is connected and has installed software and a model when its provider requires one. The card points to the outstanding step for a saved account, including default selection, runtime installation, browser sign-in when Pi reports it missing, or model choice. A detected system Claude Code account explains login reuse. Its fixed Settings link needs
no model, and the page hides its composer and Close/Not now controls. The disclosed connection check
is optional. `/api/ai/connections.workspace_setup_ready` lets Settings show Continue workspace setup, a page-level notice above Your AI, only when the prerequisite
is satisfied, `roosta-setup` is not yet handled and `workspace_setup_missing` lists a concrete gap (name in PROFILE.md, an item under `## My priorities`, or no tasks; see `setup_gaps()`), which the notice names; the board then replaces the AI card with `roosta-setup`. Only this prerequisite pane
auto-advances when its source disappears. Cached/model items cannot replace either reserved setup id.
New first-run chats and stale setup requests return a Settings destination before creating a session
or invoking a harness. Existing conversations keep their history.

## Conversation lifecycle

- **Turn origin.** The chat route and shared Telegram/Teams reply path pass transport
  evidence separately from item data. `ChatRouter.active_origin(item_id, run_id)` is
  in-process only and returns unknown for inactive, stale or cancelling replies and during
  shutdown. The router downgrades the whole item at admission, including queued messages.
  Later browser messages cannot upgrade remote or unknown context. A restored conversation
  has no persisted proof of origin. Loopback browser evidence **never authorises a device
  action**; browser headers can be imitated. This does not change ordinary chat eligibility,
  prompts or sender approvals. See [device control](device-control.md).

- **Queued messages.** While a turn is in progress, further sends for the same item are queued
  server-side and run automatically when the current reply finishes. The UI shows a dashed
  "Queued…" bubble immediately; background turns rely on `/api/board` polling for the current reply’s progress.

- **Chat** (`chat.py`, `ChatRouter` + the `actor` skill): each turn runs on the chat's AI
  connection through `ai_backend.prepare` and `stream`, resuming that connection's session
  (Claude `--resume`, Pi `--session-id`, Cursor `--resume <chat-id>`).
  `start_turn` owns the run in a background task and puts events on a queue consumed by SSE, so
  changing page or losing the browser stream cannot cancel the model process. `GET /api/board`
  exposes active item ids and `chat_progress`, keyed by item id with the current `run_id` and
  display `label`. Each browser submission sends a fresh `attempt_id` (1–80 ASCII letters, digits or hyphens). The chat route generates one when omitted and echoes the admitted attempt in board and streamed progress. An invocation’s `draft_token` stays stable across replay attempts and is also included in board progress. When a submitted document ID differs from the resolved item key, progress includes `submitted_item_id`. The submitting pane accepts progress for its own item, attempt and run. Cancel reply is disabled while the displayed pane differs from the selected conversation. An already-open More menu can acquire a target only for the submission attempt it opened on, as soon as its first matching board or stream progress arrives. Cancellation uses the resolved key and run ID. SSE events carry both ids. A transient `progress` event reports running
  status, tool activity or an explicit harness tool summary. Streamed and polled generic progress
  displays as “Thinking” with decorative dots that stay still under reduced motion. Specific
  labels such as tool activity and “Writing reply” stay static. After a minute the same line shows
  how long it has been since the last reported update, not a verdict that the run is stuck. Repeated
  tool events refresh `updated_at` without duplicating stream labels. Claude background task updates
  show only the tool identifier when available. Tool inputs, results and reasoning
  stay out of progress. Terminal events clear it, and history stores only the conversation.
  `SessionMap` (`assistant/sessions.json`), `TopicStore` (`assistant/topics.json`) and
  `ConversationHistoryStore` (`assistant/chat-history.json`) are keyed only by stable item id.
  History mutations require a readable store and atomically replace the file after writing.
  Appends validate the target transcript. Appends and clears preserve every other item's raw history.
  The handled, snoozed, reminders, raised and merged stores are `JsonFile`s, written through
  `paths.write_json` like every other state file, so a crash never leaves half a file.
  Non-UUID session ids are discarded. The history store
  preserves the visible transcript when the user switches tabs or reloads the app; the topic store
  keeps a compact rolling summary and verified `project_ref`, then rotates the raw model session
  every 24 turns. Project or topic metadata must never group chats because one project can have
  several unrelated live items. The actor reads a referenced project's README before acting and
  writes durable outcomes into that project unless a more specific linked note is the proper home.
  Live turns use the restrictive dashboard permission profile, so local outcome writes work while
  external actions remain blocked until the separate approved sender invocation.
  A live conversation must outlive the item leaving the board: the assistant task drops items it
  considers resolved, capped out or aged off, so `api_board_chat` falls back to
  `ChatRouter.known_item` (topic record / transcript / handled note / live session) to keep
  answering instead of 404ing a thread the user is mid-conversation on; only a truly unseen id 404s.
  For the same reason `mark_handled` records the outcome but never wipes the session, topic
  summary or transcript - resolving an item still hides it from the rail, but a follow-up keeps its
  context. `BoardState.handled()` normalises an accidental `{"items": [...]}` wrapper (written by
  a misbehaving local-model pass) before board code reads it. Malformed values must never take
  down `/api/board`.
  `CHAT_PROMPT` tells the model to keep skill loading and tool use invisible before asking it to
  load `actor`; this ordering is deliberate because otherwise the model narrates the load before
  it has read the skill's output-discipline rules. Board replies must begin with the answer and
  default to 1-3 short sentences, under 80 words unless asked for detail. Factual synthesis from
  the workspace or enterprise systems includes its strongest direct source links in the first reply
  and labels inference rather than making the user ask where it came from. `VisibleReplyFilter` is the
  hard backstop: it strips first-person preambles and opening progress narration such as
  "Investigating..." or "Updating the project README", including across streamed chunks. On
  Claude, `ToolRoundHold` drops any message text under 160 characters that is followed by a tool
  call, so progress lines go whatever their wording.
  A failed turn is never retried automatically, because local actions may already have occurred.

- **Every question is its own chat.** The Chats tab's *Ask anything…* box (or `?item=new`, which
  Workspace links use) mints `chat:<12 hex>` in the page; the server learns of it with the first
  message and titles it from that message. A chat uses the same actor and approval boundary as item
  chats, but has no Close or Not now controls and is never marked handled after acting. People ask
  roughly two messages per chat, so there is no single permanent General thread to reset.
  `hire:<12 hex>` (New worker) chats work the same way, listed in Chats and titled from the first message.

- **A new chat opens on ideas, and Chats always starts with one.** The Chats tab's first row is
  always *New chat* (an open, unsent chat takes that row rather than appearing twice), and switching
  to Chats while an inbox item is showing opens a new chat. Its greeting shows a grid of ideas;
  clicking one fills the composer, never sends. The ideas come from `GET /api/chat-ideas`
  (`load_chat_ideas`), which validates `.office/state/assistant/chat-ideas.json` - written weekly
  by the `chat-ideas` core skill (a starter task) from the workspace's priorities, projects and
  tools, kept to durable ideas that still hold a week later - and drops anything malformed; with none, the page's built-in
  `EXAMPLES` show. `idea_used` usage events record only whether a workspace or starter idea was picked.

## Local voice context

The [Living Office controller](device-control.md#132--continue-a-roosta-chat-by-voice) reads
`POST /api/voice/context` with exactly `{"item_id":"chat:0123456789ab"}`. This no-store,
local-only route reads the existing router; it never initialises an account, starts or cancels
a turn, writes a transcript, grants authority or issues an Azure token. It exports a bounded
assistant name, user name, tone and the last four visible text entries (400 characters each)
since the last context boundary, with item ID, message count and segment number for comparison.
No topic summary, handoff, attachments, tools or session credentials. Absent, incomplete, busy,
invalid or unavailable context blocks continuation. This is not authentication of the speaker.
The existing header call and `/api/voice/session` are independent.

## Endpoints

`GET /api/board` (rail + done-today + current chat histories + active chat ids +
`agent_up` + `health`), `POST /api/board/refresh` (trigger an assistant pass),
`GET /document?path=<relative-md>` + `GET /api/workspace/document?path=<relative-md>` (read-only,
in-app workspace Markdown; a chat-reply link to a workspace `.html/.txt/.json/.yaml/.csv` file outside
dot-folders opens there too, shown as fenced read-only source with no doc chat; `.office/` config
and Markdown under `.agents/skills/<skill>/` are allowed, excluding nested dotfiles and `.office/state/`;
a Markdown path must still be a visible Markdown path, outside `private/`, after symlinks resolve),
`POST /api/board/chat {item_id, message, context_paths?, uploads?}` (starts a detached turn and streams its queued events;
returns `202 {queued, position}` when a turn for that item is already running), `POST /api/chats/archive {item_id}`,
`POST /api/board/chat/upload?item_id=&name=` (raw file body) and `GET /api/board/chat/upload/{id}?item_id=`,
`POST /api/board/chat/{run_id}/approve {approved, edit?}`,
`POST /api/notify {title, body?, id?, url?, due?}` (any skill/script can push a notification straight
onto the board with one `curl "127.0.0.1:${ROOSTA_PORT:-7667}/api/notify"`; it becomes a `new` item held in
`_pushed_notifications` and merged into `/api/board`, so the desktop notifier fires it deduped by
`id` and closing it on the board clears it). Both the desktop app and the web board poll
`/api/board` every 5s, so a pushed item notifies and appears within a few seconds without any SSE.
With a future timezone-aware `due`, `/api/notify` instead persists a **file-backed reminder**
(see below) rather than an in-memory ping, so it survives a restart and surfaces only when due.
Endpoints acting on visible cards must resolve them through `collect_board_items`, which includes
assistant task, sensor, pushed-notification and reminder sources.

## Explicit one-off skill invocations

Commands confirm the selected source/file and a task/context before dispatching a new `chat:<12 hex>`
conversation. The Assistant adapter preserves the previous chat draft; a cross-page handoff uses a
per-tab, once-consumed random `sessionStorage` key, never an auto-send `ask` link. Confirmation reserves the destination chat ID and submission token for skill and project invocations, so duplicated tabs submit the same turn. If the reserved draft has edited text, a changed binding, uploads or document context, a delayed tab displays that draft and waits for Send. `/chat` alone only
prefills a draft. The new-chat rail keeps its own selected skill and task across navigation until removal or transfer to a conversation. Assistant consumes the handoff on the first successful board load. The Chats rail
can reopen a local unsent chat by its original item id, including after a cross-page handoff when only uploads, document context or a skill binding remain. Draft content marks a fresh chat for local discovery. Its first recorded turn retires that marker while preserving document context for restore. For an explicit invocation the route starts the HTTP 200 stream with the cancellable run ID as soon as the runtime receives the prompt, including when the request omits a draft token. During provider setup the submitting tab matches board progress by the per-send attempt ID and submitted item. When the runner also echoes a submission ID, it must match too. Earlier errors return an unsuccessful status so the composer retains its binding and uploads. The desktop uses this same page/adapter; it has no second dispatcher.

`POST /api/board/chat` optionally accepts `invocation: {skill_id}` or `{project: <README path>}`.
Only this explicit path requires local/same-origin checks and a non-empty task (up to 16000
characters). `commands.invocation` looks up the chosen skill again through the canonical catalogue,
appends exact-file instructions to the conversation voice. The project README and selected documents share one context budget. Refresh validates the derived destination before dispatch. ChatRouter lists that explicit skill
route in the invocation prompt so a lower-precedence custom choice is not rediscovered by name;
ordinary turns retain normal discovery. Dispatch, connection identity, progress, history and
approvals are unchanged. Skill invocations can use an existing conversation; the explicit route applies
to this turn only and preserves its history, account and selected context. Project refresh still requires
a fresh general chat. An account binding alone leaves it fresh if the first transcript write failed.
A rail skill selection reserves the destination chat and binding token before either tab transfers the task. An edited project task following a recorded post-dispatch failure opens a fresh draft and copies its context and chat-owned uploads. Sending that draft requires a second Send.
The browser sends its durable binding token as `draft_token`. The user transcript entry stores the
receipt atomically with the message. A document invocation records the submitted link alongside the receipt so a replay still finds its outcome after the link changes or disappears. Removing a worker clears its visible 1:1 transcript and retains the receipt and outcome under the stable worker-chat ID. A local retry checks that receipt and its payload digest before looking up the current worker. Replaying the same successful submission returns 204.
A pre-dispatch failure supplies a retry token when its outcome can be saved. A post-dispatch
stream failure or actor error marker carries its recorded error in the terminal event so the browser
can retain it while the board is offline. Replay returns that error without a retry token. A failed response with a saved receipt echoes the draft token in the `Roosta-Invocation-Receipt` header so the composer can keep the error with its bound draft until the transcript shows it. Open tabs reconcile the recorded error by draft token even when the transcript length stays the same. If the final outcome could
not be saved, replay reports that uncertainty and leaves the draft in place.
A changed submission using a recorded token returns 409. Editing a known failed task uses its pre-dispatch retry token when available or a fresh binding token when the text changes.
Any explicit invocation during an active turn returns 409 instead of queuing,
including concurrent double activation after catalogue IO. The inline composer binds an exact catalogue
ID without sending, pins a removable `/name` tag with the source and file available on inspection, and dispatches only through normal Send.
Ordinary chat messages, including leading slashes after dismissal, are never parsed as commands.
Source/skill changes or unavailable targets return actionable errors without scheduling anything.
The selected skill is subordinate to installed actor/output protocols and safe permissions; even
skills designed as unrestricted workers cannot bypass PAUSE/sender approval in this actor turn.

The `project-refresh` skill owns source refresh: read the selected README and explicitly linked
sources, then write only a derived overview/status/evidence file at `projects/<slug>/refresh.md`.
The README and authored notes stay unchanged. An existing authored file at the derived destination
must be preserved and a new destination requested; unavailable sources are reported as limitations.
This does not trigger other workers or implicitly create a schedule.

## Recently closed + revive

`mark_handled` stores a compact `item` snapshot (title, why,
situation, action fields, links, documents, project_ref via `closed_snapshot`) alongside the
`{result, at}` outcome so a closed item can be reviewed and revived with its original context;
`api_board_close` resolves the full visible item before closing. `/api/board` returns
`document.closed` (newest-first, capped 15) via `recently_closed`, each `{id, title, result, at,
action_type}` with title falling back to `known_item` for pre-snapshot records. `POST
/api/board/reopen {item_id}` calls `BoardState.unhandle` (drops it from `handled.json`, returns the
snapshot) and re-pushes it to `_pushed_notifications` under its **original id**, so the conversation
thread is preserved and no duplicate appears if the assistant task still produces it. Revival is
in-memory: an item the assistant task no longer knows about is lost on restart if not actioned. The rail
shows a collapsible "Recently closed" section with a Reopen button; a header search box (top right)
filters the rail client-side.

## Reminders (file-backed board cards)

A board chat can create a *new* standalone card - not
reschedule the current item - when the user says "remind me about X" / "put X on my board". The actor
emits `<<<REMIND>>>{title,body,due}` (validated in `chat.py`, `due` null = now, else a bounded
future tz-aware instant); `BoardState.add_reminder` persists it to the gitignored
`assistant/reminders.json` (`[{id,title,body,due,created}]`). This is deliberately distinct from
snooze: a reminder has no live assistant source, so it can't rely on assistant re-validation to
resurface - it must persist. Assistant, the Office count and Pulse share the active and later lanes: due reminders become
`new` rail items (notified, deduped by id); future ones join the `later` lane by `snoozed_until`
and auto-promote when due. Closing a reminder card runs `mark_handled`, which calls
`remove_reminder` so the store entry is dropped rather than leaking. `/api/notify` with a `due`
writes to the same store, so external scripts get scheduled reminders too.

## Board health (honest all-clear)

`board_health(states)` reports failed or stale
`BOARD_SENSOR_IDS` in `degraded`, plus failed non-sensor tasks in `automation_failures`. Workers requiring a manual run report their saved recovery reason. Workers awaiting package approval also appear there, including the directory recovery reason when review is unavailable. The engineer’s attention card shows its manual recovery reason even before its first completed run.
`ok` remains the sensor-trust verdict used by Pulse. The Assistant status strip warns when its
picture may be incomplete or any scheduled automation has failed, and links to the Skill runner
for details. It informs, never blocks. `health.restart_pending` (`restart_pending()`) is true when
any `*.py` under `APP_ROOT` changed on disk after the server started (an editable install or an
upgrade under a running runner), and the strip then says "Restart Roosta to load the latest update".

## Turn protocol

the actor streams plain assistant prose (rendered as markdown via `marked`) and can emit one REMIND per new card before its final control marker carrying a compact `thread_summary`: `<<<STATE>>>{json}` (discussion), `<<<DEFER>>>{json}` (schedule a revisit of THIS item), `<<<REMIND>>>{json}` (create a NEW durable board card/reminder, optionally scheduled), `<<<PAUSE>>>{json}` (external send drafted - the chat stops, the UI shows inline Send/Cancel, and only on Send does the privileged `sender` skill perform it), `<<<DONE>>>{json}` (acted - UI auto-advances), or `<<<ERROR>>>{json}`. Markers are parsed in `chat.py` and never shown to the user. Ordinary desktop appends preserve existing transcript list entries verbatim, including malformed rows and legacy control markers. Optional `learned: [{path,fact}]` on `STATE`/`DONE` surfaces inline workspace captures in the chat UI; the actor writes the canonical doc and appends `notes/assistant-captures.jsonl` in the same turn (see the actor skill). Deferral timestamps must include a timezone, be in the future and be no more than 366 days away.
Controls start on their own lines in the final tool round. The parser consumes each complete JSON object, including marker names quoted in drafts. It accepts an optional code fence (including a language label) and an accidental closing `>>>`. For REMIND and PAUSE it tolerates intervening or trailing prose and separately fenced controls. Visible prose ends at the first accepted control. Each completed pre-tool round contributes only its visible prose before the first standalone control. Inline mentions remain literal. Multiple non-reminder controls conflict. Only a final DONE or DEFER, followed by whitespace or the closing delimiters, can resolve or snooze the current item.

The runner reports each successful reminder write and each card validation or storage failure. When closing or snoozing the current item fails after a reminder was saved, the terminal event and transcript pair the receipt with the item-action failure. The handled write commits the close. A later cleanup failure returns a warning with the successful close or send. Repeating the close retries cleanup and preserves the original snapshot and timestamp. The runner registers a valid new approval before publishing PAUSE. Referring the user to an existing approval ends with STATE. If the transcript cannot be saved, both clients still receive the known card outcomes and a separate history warning. A standalone actor ERROR ends the reply even when prose follows it or a draft conflicts. Desktop, Telegram and saved history show a generic failure and any known card receipts. Ordinary replies are saved before the rolling topic summary. If topic completion fails on a card turn, the router saves the filtered answer (the generic failure for actor ERROR) and skips the card actions. After successful topic completion, the card turn saves one entry with the known outcomes. Runner card validation errors retain their specific explanations.

These guarantees cover marked requests. A prose claim of card creation with no marker or only STATE still produces a normal reply and zero cards. Roosta does not verify the truthfulness of arbitrary natural-language claims.
Before invoking `sender`, `normalise_sender_action` validates the actor's untrusted pause payload and maps its generic `{draft,target}` fields to the sender contract: `{text,target}` for messages, `{status,ticket}` for Jira changes, or `{project,ticket}` for new Jira tickets (target must be a bare project key such as `PROJ`). Unknown or incomplete action shapes are rejected.
Chat drafts and sends end with `[AI]`; the actor includes it in the
approval text and the sender adds it if absent as a final backstop. Email is unchanged.

**Attention scheduling:** "Not now" is a first-class outcome, separate from resolving an item. The
board offers allowlisted presets (one hour, tomorrow morning, next Monday) and stores the choice in
`assistant/snoozed.json` through `BoardState`. `GET /api/board` partitions the assistant task's current
items into active `items` and a visible `later` lane. An expired item only resurfaces if the latest
assistant pass still says it needs the user, so the board never revives stale work from its own memory.
The user can use "Bring back" at any point. Marking an item handled clears any snooze for the same id.
The API accepts preset names rather than arbitrary timestamps, keeping the scheduling surface small
and validated. Conversational requests such as "bring this back in a few days" use the actor's
validated `DEFER` marker; the assistant task reads the same snooze store and preserves a live episode
while it is parked.

## Approval lifetime

The approval endpoint requires a JSON boolean in `approved`. Invalid input leaves the draft pending.
It accepts only same-origin requests from this computer, which stops remote and cross-site browser
requests. It cannot tell a worker running as the user from the dashboard; only an OS sandbox could.
Approval cards survive a dropped stream, not a restart. `/api/board` re-offers
`pending_approvals` until the user acts, so a queued turn or reload never loses a Send/Cancel card.
Held cards live in memory (`ChatRouter._paused`), so a runner restart drops them.

`teams`/`teams_message` and `jira`/`jira_ticket` remain accepted aliases for the generic `chat`
and `ticket` visual categories. Service-specific permalink and content repair stay URL/CLI matched.
A chat with a missing account recovers on its next turn. Pending approvals and approved sends stay tied to the drafting account. See [AI harnesses](harnesses.md).

**More → Cancel reply** interrupts the displayed actor run. The server checks its item and run IDs, waits for cleanup, saves visible partial text and records the interruption. Cancelled skill and project turns record the interruption against their draft receipt, including receipts retained after worker removal. Cancellation before prompt dispatch issues a retry token. A project retry can use that token while the receipt and its interruption are still the latest turn. Queued messages continue in order. Approval cards and approved sends have separate lifetimes.

## Starting a new conversation segment

The **More** menu offers **Start fresh** and **Continue with a summary** on inbox items,
general chats, worker 1:1s and document chats. Both keep the item id, subject, account,
model and visible transcript. Archive, Restore and inbox handling are independent.

`POST /api/chats/context` with `item_id` and `mode: preview` returns a local editable
handoff and a revision of this item's transcript, topic and session binding. A preview
does not write or contact a provider. Accept with that revision and mode `fresh` or
`summary`. Only the latter carries the supplied `handoff`. A changed revision, live or
queued turn, pending approval, or approved sender in flight returns 409.

Acceptance atomically replaces the topic record with a dated transcript boundary,
a reset turn count, the chosen summary and a flag requiring a new session. Session
allocation waits until the next turn owns the item lock. Board responses expose the
boundaries as message offsets for rendering. Legacy transcripts start at offset zero.
When a turn omits its summary or fails, any retained summary is labelled potentially
outdated in subsequent prompts. Legacy summaries have the same uncertain freshness.

## Telegram private chat

For configuration and the user-facing command tour, see [Telegram](../../README.md#private-chat-from-telegram)
and [Teams](../../README.md#private-chat-from-teams) in the README. Both transports share
`telegram_commands.py` screens; menu browsing needs no AI, while new conversations and
model turns use the desktop's AI-readiness and approval boundary. They do not provide
remote approval, attachment upload, context-reset or cancellation controls.

`roosta telegram` uses the same workspace as `roosta start` when `--workspace` is omitted. Both use the saved workspace, falling back to the current directory.

The optional `telegram.py` poller starts inside the server lifespan under the existing workspace runner lock. Configure and disconnect take that same lock while the server is stopped. The binding and checkpoint share one atomic JSON file in the harness-protected `.office/state/ai-connections/telegram.json`. The OS credential store holds the token under the resolved workspace path and authorised user ID. Configure refuses an existing keyring entry for that account. It validates the token with getMe and saves the binding before installing the token. Rollback removes the token before the binding so disconnect can finish interrupted cleanup. Disconnect before moving a workspace so the CLI can remove the credential at its original path. With no binding, startup skips the credential lookup and poll task. With a binding, the Telegram task reads the credential on a daemon thread so a pending native prompt can outlive server teardown without delaying startup or shutdown. The task owns its cancellable HTTP transport.

Only plain private chats are supported. Messages carrying a topic flag or thread ID are ignored before dispatch. Telegram replies are declined with a request for standalone text because their parent may belong to an earlier conversation. Each accepted message targets the persisted selected conversation via the shared `ChatRouter.start_turn`: a general `chat:<12 hex>` item by default, or a chat, board item, document or worker 1:1 chosen with `/chat`. `app.chat_context` builds the same item context the board chat route uses. If the selection no longer resolves to the same ID (a closed-off item with no trace, a moved document), text is refused with a request to pick again.

Commands require a leading Telegram `bot_command` entity covering the whole first token, optionally suffixed `@botname`. Arguments follow it. An unrecognised command entity returns "Unknown command" rather than starting a turn; slash-prefixed prose without an entity, such as a path, still goes to chat. Startup registers the main commands with `setMyCommands` for private chats; failure only logs.

`telegram_commands.py` turns typed commands and inline-button taps into a `Screen`: Telegram HTML, inline buttons, an optional tap toast, an optional conversation to select and whether to post a new message. Screens read shared app state (runner states, `BoardState`, the activity log, the workspace catalogue and chat history) without an AI turn or account readiness. Every interpolated value is HTML-escaped. Model replies and document pages go through `markdown_html`, which escapes first and only links http(s) URLs. If Telegram rejects the markup, the sender retries as plain text. Taps edit the tapped message in place; when the edit fails (the message is gone or too old) the screen is posted new. "Message is not modified" is ignored.

Polling asks for `message` and `callback_query` updates. A tap is accepted only from the authorised user in the private chat, with at most 64 bytes of data. It has no new message ID, so its update ID alone guards against replay: a tap at or below the last claimed private update, or before any private message, is only answered with a "send /start" toast. Accepted taps advance `last_private_update` with the offset before dispatch, so a tap's effect is at most once, as with commands. Every tap gets `answerCallbackQuery`; an expired query (HTTP 400) is ignored.

Button data is `verb[:reference][:page or preset]`. References are a type letter (`i` item, `c` chat, `d` document, `p` project, `w` worker) plus six hex digits of the SHA-256 of the stable ID, so a stale button can name the same target, nothing, or (on a collision) several, and never a different list position. No match or an ambiguous match does nothing and shows a fresh list. Typed shortcuts resolve a reference, an exact name, then title words; several matches show buttons to pick from and never act. Only Done, Snooze, Run and choosing a conversation change state. Run (`wn` or `/run <name>`) calls `runner.trigger`, as the Workers page's Run button does, after skipping a worker that is already running or queued; it starts no chat turn. Reading an item, chat or document never changes the selection or writes history. Choosing a conversation persists the selection, clears a failed switch, starts no turn and posts a new confirmation message. Done uses `BoardState.mark_handled` with the item snapshot and leaves its conversation and pending approvals alone. Snooze buttons use the desktop's `snooze_deadline` presets; typed `/snooze` accepts 1 minute to 4 weeks counted from the message date. Documents go through `read_document`, so hidden, private and symlinked paths stay out; they page at 3,000 source characters on line breaks. Updates are serial, so a reply always finishes before a later tap can change the selection. Before opening a chat or starting its first AI turn, Telegram checks the same default-account readiness as desktop. When setup is required it directs the user to Settings before creating a chat binding or saving history. A new-chat command derives its target ID from the binding secret, private chat ID and command message ID. It checkpoints the target with the next offset before checking readiness. Loading the checkpoint verifies that the target belongs to that command. After readiness succeeds, the opening write checks that the target transcript is still empty. If saving the binding fails, the opening and checkpoint survive for retry. Recovery finishes the switch only if the first entry is the saved assistant opening. For both pending messages and switches, recovery raises and preserves the checkpoint and transcript if normalising the target history would change any entry. If the proposed chat is empty, recovery checks the selected workspace’s AI readiness and strictly rereads the transcript. A restored opening completes the switch. If the target is still empty and setup is required, the failed switch is saved. Text stays blocked until a successful /new, even if delivery of the setup notice is interrupted. A blocked follow-up advances the checkpoint only after Telegram accepts its rejection notice, so a retry cannot route it to the previous chat. The poller durably consumes the setup notice before sending and restores it for retry only on explicit Telegram rejection. An ambiguous delivery or interruption can therefore leave the user without a notice. A history read or JSON parse error preserves the pending switch for retry. A user-cancelled reply delivers its visible partial prose and the interruption reason. Other errors suppress partial prose and provider diagnostics. A pause directs the user to the exact app conversation, and the adapter refuses further turns there while approval is pending. Desktop turns and approval decisions use the existing routes.

The poller serialises updates, persists the next offset before dispatch and skips older IDs within a batch. Every fresh polling session starts at offset zero and acknowledges only updates observed during that session. For authorised chat text, the same checkpoint holds the message and target chat until processing finishes. Operational checkpoints require both `pending` and `switch_failed`. While an operation is pending, the private message ID must be recorded and the offset must equal the last private update ID plus one. Startup and disconnect preserve an inconsistent claim for repair. A user-ID-only record still permits credential cleanup on disconnect. A pending message must match the last claimed private message ID and target the selected chat when one exists. The protected checkpoint holds the numeric private chat and message IDs and a random per-binding secret. The transcript stores an HMAC of the ID pair for replay checks. Strict history reads require any stored replay key to be exactly 64 lowercase hexadecimal characters. Public history, board responses and actor prompts omit the replay key. Startup, router turns and disconnect validate the workspace transcript path at each history read and write. A linked assistant directory leaves recovery pending. After an interruption, startup, polling retry or disconnect uses the same key to restore a missing entry to Chats. Recovery and turn errors treat an existing user row as delivered to the transcript only when its text matches the stripped checkpoint text. A matching keyed transcript entry ends a replayed turn before session creation or actor execution. A key collision with different text leaves the checkpoint pending for repair. Setup, busy and approval rejections keep the message pending until Telegram accepts the notice. If delivery fails, the same transcript recovery applies. Recovery never dispatches the actor. When Telegram rejects a reply chunk with HTTP 429 and supplies a retry delay, the poller waits and resends that chunk. Other delivery failures end the send. Check the normal conversation history before resending. Transient failures back off from one to 60 seconds (longer if Telegram requests it). Rejected credentials stop polling. After two idle days the offset expires because Telegram retains updates for only 24 hours and can choose a lower ID after a week of inactivity. The poller and HTTP transport both require a checkpoint age from zero up to, but excluding, two days before confirming an offset observed in the current session. A stale or future checkpoint uses offset zero. The checkpoint retains the last claimed private update and message IDs across commands, ignored updates and chat switches so a repeated batch can be acknowledged without dispatch. A new private message can reuse a reset update ID. A returned batch is processed even after a clock jump, and its offsets retain the original poll time. Configuration takes its cutoff second from the HTTP Date of a successful Telegram getMe response, ignores messages dated at or before that second and waits one second on a monotonic clock before reporting success.

SIGTERM and SIGINT immediately close admission for Telegram claims and chat actor starts. The event loop drops queued messages and cancels Telegram polling, active turns and approved sends before Uvicorn drains HTTP responses. The drain has a one-second limit so an open activity stream leaves time for lifespan cleanup before the desktop’s five-second kill deadline. Lifespan cleanup joins outstanding work without interrupting cancellation cleanup. Desktop chat admission rejected during shutdown returns HTTP 503 with instructions to retry after restart. If a message has a nonblank string target, invalid message text returns HTTP 409 with the original pending action. The user can correct the text and send with the same run ID. Invalid fixed fields, such as a missing instruction or target, return HTTP 409 and consume the pause. A confirmed failure before sender prompt dispatch restores the original paused draft and its approval controls. After dispatch, a runtime failure or missing sender verdict returns `delivery: "unknown"`, as does shutdown interruption. An explicit sender `error` reports a failed action. The dashboard asks the user to check the destination before retrying, including when the approval response is lost. Roosta makes no automatic retry. Telegram cancels and reaps runtime probes during first-message readiness and new-chat recovery before joining their thread. Ordinary turn cancellation still advances the queue.

Board mutations and chat binding restoration require a readable existing store. Missing files start
empty. Startup keeps Cursor sessions referenced by saved chat bindings and skips pruning when those
bindings are unreadable. A successful sender reports delivery separately from a local close failure.
Only the JSON boolean true in a DONE marker confirms that the actor changed something.

## Teams Notes to self

`roosta teams configure|status|disconnect` uses the same workspace selection as Telegram.
Status reports the saved binding; `msteams status` checks the connector's live sign-in.
These commands manage an optional second transport, `teams.py`, which uses the signed-in `msteams` CLI to read and post in the user's own Notes to self chat (`48:notes`). It needs no bot, token, keyring entry or public address. Configure, disconnect and the lifespan start follow Telegram's runner-lock rules. The checkpoint lives in `.office/state/ai-connections/teams.json`. `since` is the newest Notes to self message ID (epoch milliseconds) at configure time, or the current time if that is later. Older messages are ignored.

The poller runs `msteams wait_for_reply --includeSelf` as a long poll of up to 100 seconds after `max(cursor, since)`, passing every value as `--flag=value` so message text can never read as a flag. Teams message IDs are millisecond timestamps, so the cursor orders claims the way Telegram's offset does, and an edit keeps its ID and is ignored. msteams failures back off from one to 60 seconds. Authentication failures log a reminder to run `msteams login` and keep polling, so signing in again resumes without a restart.

Every Teams message is posted as the user, so Roosta tells its own posts apart by ID. Before each post it saves the post's start time in `posting`. After the post it records the returned server and client message IDs in `sent` (the last 64) and drops the start time. A message whose ID is in `sent`, or that falls from five seconds before to 60 seconds after an unconfirmed start time, is Roosta's own and is claimed without a reply. A failure where Teams certainly did not post the message (authentication, access, invalid input, not found or rate limiting) drops its window at once. An ambiguous failure, timeout or cancellation keeps it, so a user message sent in that minute is also skipped.

Claims reuse `telegram.Binding`: the same pending message, `/new` and rejected-switch shapes, the HMAC replay key in `telegram_message_key` (derived from `teams:<message id>`) and the same recovery. Plain text goes through `telegram.chat_reply`, so readiness, busy, approval and selected-conversation rules match Telegram. Commands start with `/` or `!` and are otherwise Telegram's, except that `/help` describes numbered choices. Text over 4,096 characters and messages with no text (files, images) get a notice instead of a claim.

Screens come from `telegram_commands.py`. `render` turns their Telegram HTML into Teams HTML: each line becomes a paragraph or line break, `<pre>` keeps its newlines, and a toast whose words are missing from the text appears as an italic first line. Callback buttons become numbered choices, which the checkpoint records as `{number: button data}`; URL buttons become links. Every screen is posted as a new message. A reply that is exactly a recorded number runs `telegram_commands.tap` with that data, so stale choices keep Telegram's stable-reference guarantees. Any other post (a model reply or a notice) clears the choices, so a bare number after a reply goes to the conversation. A number with no matching choice while a menu is showing gets a notice. Model replies are posted as Markdown, which msteams converts and strips of raw HTML. Notices are escaped and posted as HTML, in parts of up to 4,096 characters.

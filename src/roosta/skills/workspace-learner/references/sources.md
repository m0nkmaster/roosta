# Sources - AI conversations and connected chat

Use the independent cursors and gap rules in `checkpoints.md`. Never infer that a source was covered from the pass watermark in the learning log.

## AI conversations (the baseline, always available)

The bundled helper reads genuine interactive sessions from OpenCode, Cursor, Claude Code and the Assistant's `.roosta/state/assistant/chat-history.json`, while excluding subagents, scheduled Roosta runs (matched by `BG_PHRASES` in `sessions.py`) and trivial sessions:

```bash
# Run from the workspace.
roosta sessions status
roosta sessions list [SINCE] --source SOURCE --before EPOCH_MS --json
roosta sessions transcript SOURCE:ID
roosta sessions transcript SOURCE:ID --tools
```

In JSON listings, pass the row’s `transcript_id` verbatim as one quoted argument to `transcript`. For example, an Assistant row with `id` of `chat:abc` has `transcript_id` of `assistant:chat:abc`. Add `--tools` when a session suggests a query, path or tool failure.

Assistant history uses each conversation’s latest message timestamp, falling back to the history file’s modification time for undated conversations. Read each returned conversation completely and deduplicate already handled facts.

**Inline Assistant captures:** when the `actor` skill already promoted a correction in a board chat, it wrote the canonical doc and appended a line to `notes/assistant-captures.jsonl`. Treat matching facts from that conversation as **Already handled**.

## Connected chat and email

Learn from whatever chat or email connectors the workspace has (`.roosta/connectors.yaml`, `TOOLS.md`). Skip this section entirely when there are none: AI conversations alone are a complete pass.

For each connected source:

- Read the channels and tracked DMs `TOOLS.md` names as mattering, plus the user's activity feed if the tool has one. Follow that tool's paging and timestamp rules in `TOOLS.md` before any read; a wrong field name looks like an empty source.
- Sort by timestamp before reading; many tools return newest first. Keep each message's permalink.
- An activity feed also surfaces replies outside the named channels. When one names a thread the user is personally driving, read that single thread rather than adopting the whole channel.
- Track each channel separately and chat discovery separately from each DM, so one inaccessible conversation cannot hide or advance the others. A newly relevant DM gets its own state key, its live checkpoint set to the discovery window's start and backfill marked incomplete.

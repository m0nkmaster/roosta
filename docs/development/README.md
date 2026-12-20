# Developing Roosta

[User guide](../../README.md) · [Essential agent constraints](../../AGENTS.md) ·
[Release process](releases.md)

This is an on-demand map, not a checklist to load for every task. Feature contracts
live with their subsystems:

- [Runner](runner.md): schedules, worker settings, connector checks, blocked-command review and activity.
- [AI harnesses](harnesses.md): accounts, credentials, runtime installation, model selection, sessions and permissions.
- [Assistant](assistant.md): board feeds, conversation identity, drafts, approvals, cancellation, context resets, Telegram and Teams.
- [UI](ui.md): shared shell, themes, commands, document editing, custom pages, Workspace and Pulse.
- [Office](office.md): simulation, sprites, casting and visual validation.
- [Living Office handoff](living-office-handoff.md): current evidence, open risks and next integration. [Device control](device-control.md) covers reproduction, safety gates and the end-to-end test.
- [Desktop](desktop.md) and [desktop README](../../desktop/README.md): supervision, packaging, notifications and deep links.
- [Workspace skills](../skills.md): built-ins, custom skills, extensions and pinned forks.

## Code map

Paths are relative to `src/roosta/` unless marked otherwise.

| File or directory | Responsibility |
| --- | --- |
| `paths.py`, `profile.py` | App/workspace roots; user identity and preferences |
| `cli.py`, `skeleton/` | Init/adopt, start, update, doctor, service install and workspace scaffolding |
| `skills.py`, `skills/`, `operating-model.md` | Shipped skills, lookup, extensions and forks |
| `app.py` | FastAPI routes, lifespan and shared runner, chat router and activity instances |
| `scheduler.py`, `task_config.py` | Task loops, writer serialisation, prompts and comment-preserving task YAML edits |
| `commands.py` | Explicit command catalogue and skill/project invocation validation |
| `chat.py`, `chat_items.py` | Detached turns, markers, approvals, conversation stores and standing chat items |
| `board.py`, `board_state.py` | Feed merging, card normalisation, setup, health and persistent board lifecycle |
| `telegram.py`, `teams.py`, `telegram_commands.py` | Private chat transports, checkpoints and shared non-AI command screens |
| `ai_backend.py`, `ai_connections.py`, `ai_runtime.py` | Dispatch, named accounts, credentials and managed runtimes |
| `ai_settings.py`, `workspace_settings.py` | Runtime/model setup and workspace/runner/skill settings |
| `permissions.py`, `permissions.json` | Worker policy, connector denials and protected roots |
| `pi_agent.py`, `pi_guard.mjs` | Pi RPC transport and permission hook |
| `cursor_agent.py`, `cursor_sessions.py` | Cursor invocation, CLI config and transcript reading |
| `claude_code.py`, `claude_guard.py` | Claude invocation, stream parsing and permission hook |
| `connectors.py` | Generic sign-in probes and external-write denials |
| `workspace.py`, `document_editor.py`, `attachments.py` | Catalogue, validated document reads, revision-checked saves and bounded uploads |
| `pulse.py`, `usage.py` | Workspace telemetry and privacy-preserving interaction signals |
| `pages.py`, `teletext.py` | Custom pages and Office lounge TV feeds |
| `activity_log.py` | Activity history and live subscribers |
| `static/` | Pages and shared navigation, theme, resizing and Markdown helpers |
| `desktop/` (repo root) | Native macOS shell and runner supervision |

Workspace configuration is `.office/tasks.yaml` and `.office/connectors.yaml`.
Gitignored runtime data lives under `.office/state/`: task output in `cache/{id}.json`,
chat/board stores in `assistant/`, transport checkpoints in `ai-connections/` and
custom-page data in `pages/<name>/`.

`roosta init` copies missing skeleton files without overwriting. It links `CLAUDE.md`
to `AGENTS.md` and `.claude/skills` to `.agents/skills`, using independent folders
when links are unavailable. The saved workspace is in `~/.config/roosta/config.json`.
Core skills and the operating model run from the installed package; workspace
additions and pinned forks live in `.office/skill-extensions/` and `.office/skill-forks/`.
Existing startup migration logic runs before workers and chats.

## Validation and reloads

```sh
uv venv                              # if .venv is absent
uv pip install -e '.[dev]'
.venv/bin/python -m pytest -q
```

For Electron changes, also run `node --test` from `desktop/`. Use the test process's
exit code, not a pipeline's. Documentation-only changes need link and diff checks.

Tests use `tests/conftest.py` to isolate workspace and activity paths before imports.
Runner tests fake task loading, authentication, execution and cache paths; never
invoke real harnesses or live workspace tools. Pulse tests use relative instants.
Test observable behaviour with independent expectations and doubles at external
boundaries. Avoid source-spelling checks and duplicate failure cases; retain artifact
checks when the shipped artifact itself is the contract.

HTML/CSS changes load on refresh; Python needs a runner restart; core skill changes
apply on the next turn. Task YAML reloads automatically. Only `desktop/` changes need
an Electron rebuild. Never run the dev reloader without runtime-output exclusions.
For screenshots of polling/SSE pages, use a disposable static harness with real styles
and mocked API data, not headless virtual time; see the UI and Office references.

## Review and ownership

Keep changes small enough to review and revert independently. Prefer removing
redundancy at an existing boundary to introducing a new abstraction. Confirm a bug
against the implementation and an observable failure before fixing it; turn confirmed
regressions into focused tests rather than growing the always-loaded instructions.

Report the checks actually run, their outcomes and what they do not cover. Match
review effort to blast radius: credentials, permissions, external sends, persisted
state and release/install code deserve closer scrutiny than copy or internal cleanup.
After the initial review, focus follow-up review on the new diff rather than reopening
settled findings indefinitely. Whoever lands the change owns diagnosing and fixing
regressions, regardless of who or what wrote it. State how to undo risky changes;
automated checks are evidence, not a substitute for that ownership.

This approach follows [Anthropic's code-review account](https://claude.dev/blog/solving-code-review-at-anthropic/#you-land-it-you-own-it)
without adding its organisation-scale approval machinery to this single-maintainer project.

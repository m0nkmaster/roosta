# Roosta — agent guide

Roosta is a local agentic office. Application code is in `src/roosta/`; the Electron
shell is in `desktop/`. Change this checkout, not a user's workspace.

## Essential constraints

- Preserve other sessions' uncommitted work. Stage only your own paths/hunks;
  never `git add -A` or stash live runtime files.
- Roosta is pre-adoption with one user. Add migrations or backwards compatibility
  only when requested.
- Keep routes and shared service instances in `app.py`, subsystem logic in its
  own module. Pages are static HTML + fetch; no framework or build step.
- Use `paths.py` for app/workspace roots and `profile.load()` for user identity
  and reviewer provenance; never hardcode the maintainer's details.
- Workers may read, write and delete locally, run local tools and read the web
  without asking. Deny external-write actions, not general-purpose tools.
  Default runs use draft/approval/sender for external writes; `unrestricted: true`
  grants standing approval. Both retain protected connection/package roots;
  default runs also guard secrets. Do not add per-task permission flags.
- Preserve resolved-symlink validation, attachment limits, Markdown sanitisation
  and sender-action validation. Workspace paths and model output are untrusted.
- A worker is a skill on a schedule: UI says **worker** and names its skill;
  code/API/YAML say **task**. Schedules belong only in `.roosta/tasks.yaml`.
  Display statuses as `idle`, `queued`, `running`, `success`, `error`, `blocked`,
  `auth failed`, `interrupted`; `kind` describes what ran, not its verdict.
- Chats use stable item IDs, not project IDs. Closing a card or losing its feed
  must not erase its chat; browser disconnects must not cancel live turns.
- Shipped dashboard changes need a version bump and dated `CHANGELOG.md` entry.
  Check for concurrent edits first; release rules are in that file.

## References — use the relevant slice

| Working on | Reference |
| --- | --- |
| Scheduling, task YAML, connectors, activity | [Runner](docs/development/runner.md) |
| AI accounts, runtimes, policies, sessions | [AI harnesses](docs/development/harnesses.md) |
| Board, chats, approvals, Telegram and Teams | [Assistant](docs/development/assistant.md) |
| Pages, themes, commands, Workspace, Pulse | [UI](docs/development/ui.md) |
| Office simulation, sprites, visual checks | [Office](docs/development/office.md) |
| Electron supervision, notifications, deep links | [Desktop notes](docs/development/desktop.md), [desktop README](desktop/README.md) |

Update the owning reference when behaviour changes. [Development](docs/development/README.md)
contains the code map, validation details and review approach; [README.md](README.md)
covers use. Track work in [GitHub Issues](https://github.com/m0nkmaster/roosta/issues).
The roosta-engineer's feedback/delivery log belongs in the maintainer's workspace
`.roosta/engineer/`, never this repo.

## Checks

- Python: `.venv/bin/python -m pytest -q` (setup: `uv venv`, then
  `uv pip install -e '.[dev]'`). Establish a baseline before implementation changes.
- Electron changes: also run `node --test` from `desktop/`.
- Keep tests isolated from real workspaces, credentials, harnesses and external tools;
  `tests/conftest.py` sets the workspace before app imports.
- Docs-only changes: check links and the diff; no app build needed.

Keep this file minimal: non-obvious shared constraints and commands, not a feature
inventory. Put subsystem contracts and debugging recipes in their owning references.

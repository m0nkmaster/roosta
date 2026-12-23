# Roosta

<img src="assets/roosta-pixel.png" alt="Roosta, an orange-hooded pixel character with glowing eyes and goggles" width="160" align="right">

**Your agentic office. Tiny desks. Proper work.**

Give your AI team jobs: research a topic, organise project notes, build something useful or keep an eye on what matters. Workers share knowledge of your priorities, learn from your feedback and bring findings and decisions to your Assistant board.

Your office runs on your computer, with its knowledge in readable Markdown files. Chat with the team, shape their jobs and watch them at work in the pixel-art Office. You set the direction. Roosta keeps the desks busy.

![Roosta's pixel-art Office, with AI workers at desks, in meeting rooms and around shared spaces](assets/office.png)

## Get started

<img src="assets/roosta-working.png" alt="Roosta typing on a laptop" width="160" align="right">

Choose how to open your office. [Python in your browser](#run-in-the-browser-with-python) is the quickest way in. The [macOS app](#download-the-macos-app) gives you the same office with a Dock icon, menu bar controls and native notifications.

<a id="altenatively-run-in-the-browser-with-python"></a>

### Run in the browser with Python

On macOS or Linux, you'll need [Git](https://git-scm.com/downloads) and either [uv](https://docs.astral.sh/uv/getting-started/installation/) or [pipx](https://pipx.pypa.io/stable/installation/). Roosta needs Python 3.11 or newer. If you have **uv**, it can download Python for you:

```sh
uv tool install --python 3.11 roosta
```

If you use **pipx** instead, install a compatible Python first and select it by name (here, Python 3.11):

```sh
pipx install --python python3.11 roosta
```

For a background service, run **`roosta install`**. On first use it suggests `~/Roosta`. Type `c` to choose another folder or `y` to confirm. Roosta can create a new folder, initialise an empty one or add its files to a folder of notes. It opens the dashboard once the service is ready.

To run in a terminal instead, initialise a workspace and start Roosta. For an existing folder of notes, use `roosta init --adopt <folder>` as the first command.

```sh
roosta init ~/workspace
roosta start
```

Leave that terminal open and visit [your Assistant board](http://127.0.0.1:7667/assistant). The default port is 7667, or ROOS on a phone keypad.

### Download the macOS app

Download the DMG for your Mac from [GitHub Releases](https://github.com/m0nkmaster/roosta/releases). Choose **arm64** for Apple Silicon (M-series) or **x64** for Intel. Drag Roosta into Applications, eject the disk image and open Roosta from Applications. Python comes bundled.

Releases are **self-signed and not notarised by Apple**. If macOS blocks a download you trust, go to **System Settings → Privacy & Security → Open Anyway** for Roosta and confirm.

On first launch, Roosta uses your configured workspace or creates `~/workspace`. It asks before adopting a non-empty folder. When upgrading an existing workspace, quit the app and stop its runner, add `.office/state/` to the workspace’s `.gitignore`, then manually rename `.roosta/` to `.office/`. If both directories exist, stop and inspect them rather than merging. Update any workspace-local scripts or skills that reference the old path. There is no automatic migration. To update, quit Roosta and replace the app in Applications with the new copy. Your workspace lives outside the app.

### Set up your office

1. **Connect your AI.** On a fresh workspace, the board offers **Connect your AI**, or **Choose your Claude Code account** if Claude Code is already installed. Open AI settings to select **Use as default** on that account, or choose **Add and use as default** when adding your account. Install its software and complete any requested sign-in or model choice. The connection test is optional.
2. **Tell Roosta about your work.** Choose **Continue workspace setup**, then open **Set up your workspace** on the board. Roosta helps you describe your priorities, projects and tools, sets up a starter schedule and creates your first board card.
3. **Build your team.** Open Workers and choose **New worker** to describe a job. Each worker runs a named skill on a schedule. Visit the Office to find its desk and chat about the job.

Bring your own AI accounts. Use an OpenAI or Anthropic subscription, or pay separately for API usage. OpenAI, OpenRouter and local Ollama models run through the [Pi](https://pi.dev/) agent harness. A Cursor account runs through the [Cursor Agent CLI](https://cursor.com/cli) with a Cursor API key.

### Updating and diagnosing Python installations

Let active workers and chats finish, then run `roosta update` from the installation serving your workspace. Restart the runner (Ctrl+C and `roosta start` for the foreground setup above) or restart its existing service, then reload the dashboard. To preview the upgrade, use `roosta update --check`.

For a read-only health report, run `roosta doctor`.

To switch to the background, stop the foreground runner with Ctrl+C. Navigate to your existing workspace and run `roosta install`, or specify a folder and port with `roosta install --workspace ~/workspace --port 7667`. Without a path, Roosta suggests the current folder if it is a workspace, then a saved workspace, then `~/Roosta`. Enter cancels.

Check the path and port before confirming. Use a dedicated folder, not your home directory or a drive root. Adopting a folder adds starter files and updates `.gitignore` without committing your existing files. After a successful install, `roosta start` uses the chosen workspace. A port supplied with `--port` applies only to the service.

| Command | What it does |
| --- | --- |
| `roosta start` | Run in this terminal until Ctrl+C. |
| `roosta status` | Show the background service state, workspace, port and log location. |
| `roosta stop` | Stop the service until next login. |
| `roosta restart` | Start or restart the installed service. |
| `roosta uninstall` | Stop the service and remove its login registration. Keep the workspace. |

The service runs as your user through launchd on macOS, systemd on Linux or Task Scheduler on Windows (requires PowerShell and pythonw.exe).

<details>
<summary>Upgrade compatibility and diagnostic options</summary>

The updater looks for the latest stable GitHub release and a compatible, non-yanked wheel on PyPI. It keeps a current or newer version. It uses the original uv or pipx tool installation, or pip or uv in a standalone virtual environment. Source checkouts, bundled apps and installations with an unknown owner receive manual instructions.

Doctor checks the installation, runtimes, configuration, worker skills and directories, changes to core skills, and the local runner. It uses the workspace from `--workspace <folder>`, then `ROOSTA_WORKSPACE`, saved configuration or the current directory, in that order. Use `--offline` to skip release and local runner requests and `--json` for structured results. A blocking failure returns 1. Warnings and skipped optional features leave the exit status at zero.

Account and connector checks inspect configuration. To verify sign-in, use AI Settings or the connector's own login check.

</details>

## Inside your office

The Assistant board brings together what needs you now. Workers handle recurring jobs; the Office shows the team at work. Ask Roosta to build custom pages when you need another view of your work.

| Page | What you can do |
|------|----------------|
| Assistant (`/assistant`) | Review findings, make decisions and continue your chats |
| Office (`/office`) | See your scheduled workers in a pixel-art office |
| Workers (`/runner`) | Give workers jobs, set schedules, check run history and chat to refine their skills |
| Workspace (`/workspace`) | Search your shared knowledge and choose files as chat context |
| Pulse (`/pulse`) | Explore workspace activity and review pages that need attention |
| Custom pages (`/pages/<name>/`) | Use views Roosta builds for you with the `page-builder` skill |

### Work with the board and your chats

**Inbox** holds findings that need your attention; **Chats** holds conversations you start,
including worker 1:1s and document chats. Close or snooze inbox items without losing their
conversation. Archiving a chat hides it rather than deleting it: use Undo or restore it
from **Settings → Recently closed chats**. A new message brings it back too.

- Press `/` outside a text field to
  start a chat, run a worker, refresh the board or a project, or open a page or document.
  A project refresh writes a derived overview without rewriting your authored notes.
- **Use a skill once:** type `/` at the start of a chat message, choose a skill and
  describe the task. Choosing it only binds that turn; Send starts the work. It does
  not create a scheduled worker. Unsent drafts survive moving between pages.
- **Bring context:** attach local files with the paperclip, paste or drag-and-drop,
  or choose documents from Workspace. A document's **Chat about this** opens its own
  thread. Linked Markdown can open alongside the chat, where you can edit and save it;
  Roosta checks for intervening changes before overwriting.
- **Manage long turns:** **More → Cancel reply** stops the displayed reply and keeps
  its visible partial text. Navigating away does not stop it. Workers have their own
  cancel control on Workers.
- **Reset model context without losing the transcript:** **More → Start fresh** starts
  a new context segment on the next message; **Continue with a summary** lets you review
  and edit a handoff first. Both keep the same chat and visible history.

Use the chat's **Send/Cancel** controls for external actions. On a voice call, you can also ask to review a pending card. After the read-back and your spoken reply, confirm on screen to send. Dismissing the dialog leaves the card pending. Approvals
survive page reloads but not a server restart. If delivery is reported as unknown, check
the destination before retrying; Roosta does not automatically send again.

### Skills give your workers their jobs

A skill teaches a worker or chat how to do one job. **Built-in skills** (called core skills in the CLI) come with Roosta and receive updates with it. **Custom skills** are new jobs you add to your workspace; Roosta updates leave them alone. For a separate job, ask `write-a-skill` to create a skill with a distinct name, such as `client-briefing`, or write its instructions in `.agents/skills/client-briefing/SKILL.md`.

Extensions and forks are two ways to customise a built-in skill, not extra types of job. For a skill such as `workspace-gardener`, choose how much you want to change.

- **Extensions add preferences.** For example, ask the gardener to check active client notes first. It still follows its usual gardening procedure. Start here for most customisation: the built-in keeps receiving updates and your additions stay in place.
- **Forks replace the whole built-in skill tree.** For example, give the gardener your own duplicate-review procedure and script. A fork pins a complete workspace copy that you maintain, including its instructions, scripts and references. Package upgrades update the built-in tree. Roosta never automatically merges those updates into your fork.

```mermaid
flowchart LR
    Q{Pinned fork?} -->|No| B["Read built-in skill<br/>Updated with Roosta"]
    Q -->|Yes| F["Read your fork instead<br/>Maintained by you"]
    B --> E[Then read extension if present]
    F --> E
```

On each turn, workers and chats read the installed operating model. For each skill they use, they read one `SKILL.md` and use scripts and references from that same tree. A gardener extension applies whichever gardener is selected, including a fork. The operating model and Roosta’s tool, approval and output rules take precedence over both forks and extensions.

To run a custom job regularly, open **Workers → New worker** and ask it to use your skill. Choose a distinct name: a same-named custom skill does not override a built-in.

For commands to extend, fork or return to a built-in skill, see [Managing workspace skills](docs/skills.md).

#### Built-in skill catalogue

| Skill | Job |
|-------|-----|
| `assistant` | Ranks findings and turns them into board cards |
| `chat-ideas` | Suggests useful new chats from your priorities, projects and tools |
| `actor` | Handles the chat on a card and drafts actions for approval |
| `sender` | Performs one action you approved |
| `workspace-gardener` | Digests, verifies, connects and tidies the workspace |
| `workspace-learner` | Learns from your AI chats and connected tools |
| `skill-auditor` | Reviews and improves the skill set |
| `workspace-new-project` | Scaffolds a project |
| `setup` | First-run setup and guided fork review |
| `connectors` | Connects a tool safely, with a catalogue of common ones |
| `page-builder` | Builds custom pages |
| `write-a-skill` | Writes and sharpens skills |
| `roosta-engineer` | Evolves your pages, tasks and skills from how you use them |

### Shared knowledge you own

Your office's knowledge lives in a local folder of Markdown files: your profile, priorities, project notes and skills. You can read and edit them yourself, or work with them directly from Claude Code, Codex, Cursor or Pi. The operating model is the set of conventions that helps agents use that knowledge consistently.

```
~/workspace/
  AGENTS.md            # your rules and standalone skill routing (CLAUDE.md points here)
  PROFILE.md           # who you are and how the assistant should sound
  PRIORITIES.md        # your short list of what matters now
  CONTEXT.md TOOLS.md  # your domain and your tools
  projects/ notes/ drafts/ analysis/ templates/
  .agents/skills/      # your custom skills (.claude/skills points here)
  .office/
    skill-extensions/  # additive instructions for installed skills
    skill-forks/       # explicitly pinned skill trees
    tasks.yaml         # the schedule
    connectors.yaml    # tool sign-in checks and write denials
    pages/             # your custom pages
    state/             # runtime state (gitignored)
```

### Choose your Workspace collections

In `WORKSPACE.md`, list the collection overviews you want to browse.

```markdown
# Workspace

- [Clients](Clients/README.md)
- [Projects](projects/README.md)
```

In `Clients/README.md`, explain the collection and list its members.

```markdown
# Clients

Current engagements, in review order.

- [North Coast](North%20Coast.md)
- [Acme](Enterprise/Acme.md)
```

To keep an index current without editing it, add membership rules to its
frontmatter. The gardener appends matching pages on every pass and never removes,
reorders or rewrites existing entries.

```yaml
---
title: Clients
collect_tag: client                  # pages tagged `client` join
collect_path: Clients/*/README.md    # and/or a glob from the workspace root
collect_order: alphabetical          # or newest-first (date-prefixed names); default appends
exclude: [Enterprise/Old.md]         # never auto-add these, relative to the index
---
```

To drop an added page, list it under `exclude`; deleting its line alone lets the
next pass add it again.

Use the first inline Markdown link on each top-level list item. Paths are relative
to that index and case-sensitive. Encode spaces as `%20` or enclose the destination
in angle brackets. Headings and paragraphs are yours. The first occurrence sets the
order. Hidden, private, symlinked, external and missing targets are ignored.
Only collection members become stars, once per source path. A README's supporting
folder documents and a single page's list of linked documents can appear as moons.

Without `WORKSPACE.md`, Roosta shows existing `projects/*/README.md` overviews,
or the existing priorities and context pages if there are no projects. Creating an
empty index clears that selection. All knowledge still searches visible Markdown.

Use `topics/<tag>.md` for an introduction and a reading list alongside shared tag
discovery. Decisions and plans surface matching level-two sections from the source.
Optionally list sources in `Decisions.md` or `Plans.md`, for example
`- [Delivery sequence](Clients/Enterprise/Acme.md#delivery-sequence)` for a
`## Delivery sequence` section. Open source reads the whole document.

Constellation rings use the later of the page's valid `last_updated` and dated
`verified` entries. With neither, the page's own modification time is an estimate
and formatting that page can move its star. Editing a collection index or a supporting
file leaves its members' attention dates alone. Active or blocked pages drift after
30 days. An expired `stale_after` or missing verification brings an unfinished page
into review. Confirming records your profile reviewer and today's date.

## Safety

- By default, external writes (messages, tickets, pages, email) pause for **Send/Cancel** on the board. Only then does the `sender` skill run.
- In **Workers**, expand a worker and open **Settings → Unrestricted** to grant standing approval for any action, local or external; nothing is off limits. Clear the checkbox to revoke approval. Choose **Save** to apply the change to future runs. A worker already executing or waiting for another writer keeps its current permissions.
- Standard runs use permission guardrails that allow any local change but block secret access, external writes (git push, GitHub creates), write-shaped MCP tools and configured connector write commands. These are tool policies, not an OS sandbox; explicitly unrestricted tasks bypass them.
- Tasks marked as writers run one at a time; other tasks may run concurrently.
- Posts the assistant sends end with `[AI]`.

Connector write denials can be loosened per connector, never globally.

## AI connections

Settings → **Your AI** shows the account Roosta uses. Open **Model and reasoning** to choose a
model and its supported reasoning effort, or **Change AI or manage accounts** to connect another
account. Each account records its provider and billing route; model choice is saved separately.
API keys live in the OS credential store (Keychain on macOS). Account sign-in credentials stay in
Claude Code's or Pi's authentication storage; Roosta can also use your existing Claude Code login.
Choose **Use as default** on any connected account. The optional connection test makes one small
billable request to check that the model can read a temporary file. Choose **Cancel test** to stop it.

Anthropic models run through the unmodified Claude Code runtime. OpenAI, non-Anthropic OpenRouter
models and local Ollama models run through Pi. Anthropic models on OpenRouter are rejected: choose
an Anthropic connection explicitly.

The current model appears below the chat box on the right. Click the model name or the sliders icon beside it to change the account, model and reasoning effort for that conversation. Pick a model from the popover, or use **More models…** to search a longer list. Each change saves immediately without sending a message. Choose **Use account default** to follow the provider’s default again. Settings manages accounts and defaults; changing the default account does not move existing chats.

Changing accounts starts a fresh session on the next message, sharing the topic summary and recent context when needed. The visible conversation stays intact. Changing only the model or effort keeps the session. If an account you explicitly chose is removed, select a replacement in the chat. Workers follow the connected
default when `connection` is omitted; choosing a named connection pins only that worker.
Disconnect lists affected chats, approvals and workers.
**Install / Update to latest** downloads the publisher's latest release and verifies its checksum,
preserving other CLI installs. Roosta runs the newest installed copy of Claude Code or Pi, preferring
your own installation when versions match. Updates are explicit and wait for active AI turns to finish;
there are no Roosta version pins or background downloads. Managed downloads support macOS and glibc
Linux on Apple/ARM64 and x64; Windows runtime installation is not implemented yet.

## Private chat from Telegram

You can use a private Telegram bot conversation as another way into Roosta Chats. Use one dedicated bot per running workspace. The local Roosta server needs to be running with an AI connection configured and outbound HTTPS access to Telegram. Long polling works without a public address or webhook.

1. Create a bot with Telegram’s **@BotFather** using `/newbot`. Keep its token private. Use a fresh bot without an existing webhook or another polling client.
2. Find **your own numeric Telegram user ID**. For example, export your account information as JSON in Telegram Desktop and look for `user_id` in `personal_information`. The bot ID and your @username identify different things.
3. Stop this workspace’s server (quit Roosta desktop if it runs the server). From a terminal using the workspace’s Roosta installation, run the following command, substituting your workspace and numeric ID. Enter the token at the hidden prompt.

   ```sh
   roosta telegram configure --workspace /path/to/workspace --user-id 123456789
   ```

   If you installed only the macOS desktop app in Applications, use its bundled backend from the terminal.

   ```sh
   backend="/Applications/Roosta.app/Contents/Resources/roosta-backend/roosta-backend"
   "$backend" telegram configure --workspace /path/to/workspace --user-id 123456789
   ```

   Use the same `"$backend" telegram` prefix for `status` and `disconnect`.

4. Start Roosta on that workspace under the same OS account. Open the bot privately and send `/start` or `/help`. Send text to continue the same chat across restarts, or `/new` to open another chat. Both are accessible in the desktop Chats tab. When approval is required, open the conversation indicated in the reply on your local Roosta server and use its approval controls.

Send `/start` for the home screen: inbox and worker counts, the chat your messages go to, and buttons for Inbox, Updates, Workers, Chats, Projects and Search. Tap through from there. Buttons update the same message, so the chat doesn't fill up as you move around. None of this needs an AI connection.

- **Inbox:** tap an item to read it, then Chat about it, Done, or Snooze for an hour, until tomorrow or until Monday.
- **Updates:** the latest result from each worker, failures first. Tap a worker for its schedule, latest result, run history and a 1:1 chat, or Run now to start it.
- **Chats:** recent conversations. Tap one to read its last messages without switching, then Continue here to send your next message there.
- **Projects** and `/search <words>`: open documents page by page, and Chat about this to discuss one.

Typed shortcuts take a name: `/item`, `/done`, `/snooze <name> 2h`, `/worker`, `/run`, `/project`, `/doc` and `/chat`, for example `/chat christmas`. If a name matches more than one thing, Roosta shows buttons to pick from instead of guessing. An unknown command gets a reply instead of going to chat. Replies from Roosta show formatting such as bold, lists and links.

Only new private messages from the configured account are accepted. Use a plain private chat with topic mode disabled. Roosta ignores topic messages, groups, other users, bots and edits. Media and attachments stay on Telegram. Replies support basic formatting, with a plain-text fallback if Telegram rejects the markup; link previews are disabled. If desktop is already answering in the same chat, wait for it to finish and resend your message.

`roosta telegram status --workspace /path/to/workspace` shows the local binding. Check the server log for polling or authentication errors. To disconnect, stop the server and run `roosta telegram disconnect --workspace /path/to/workspace`. This removes the local binding and the credential stored for the current workspace path. Desktop conversations remain available. To rotate a token, revoke it with BotFather, disconnect and configure again. Disconnect can recover a damaged checkpoint if its user ID is readable. If the ID is lost, the command prints the checkpoint path and instructions for removing the credential.

Disconnect **before moving or renaming the workspace**, then configure again at the new path. If you already moved it, disconnect at the new path and revoke the old token via BotFather or manually remove the old `Roosta Telegram` entry from the OS keyring. Its account name is the old absolute workspace path followed by `#` and your numeric Telegram user ID.

Roosta records each incoming update before running it. If delivery fails or the server stops mid-turn, check the conversation in Chats before deciding whether to resend. Messages sent before configuration are ignored.

## Private chat from Teams

If you use Microsoft Teams, your **Notes to self** chat (your own name at the top of Chat) can be another way into Roosta Chats, with no bot to register. Roosta reads and posts there as you through the `msteams` CLI, so set up the Teams connector first and check that `msteams status` works in a terminal. The local Roosta server needs to be running.

1. Stop this workspace's server (quit Roosta desktop if it runs the server).
2. Run `roosta teams configure --workspace /path/to/workspace`. Messages already in Notes to self are ignored.
3. Start Roosta, open Notes to self in Teams on any device and send `/start`.

Menus number their choices: reply `1`, `2` and so on to pick one. Numbers only pick from the most recent menu. After a chat reply, a bare number goes to the conversation. Commands are the same as Telegram's. If the Teams compose box takes over a slash, start the command with `!` instead, for example `!inbox`. Item links such as Teams, Jira and pull request URLs appear under the menu. Approve actions in the Roosta app.

Roosta's messages appear as yours, because Teams posts them from your account. Roosta records the ID of each post so it never answers itself. If the server stops during a post, a message you send in the following minute may be ignored, so resend it. Edits, files and images are ignored. If Teams asks you to sign in again, run `msteams login`; the server picks it up within a minute.

`roosta teams status --workspace /path/to/workspace` shows the local binding, not a live sign-in test; use `msteams status` to check sign-in. To stop, stop the server and run `roosta teams disconnect --workspace /path/to/workspace`. Your conversations stay in Chats. As with Telegram, omitting `--workspace` uses the saved workspace, falling back to the current directory.

## Develop

**From a local checkout**, to work on Roosta:

```bash
git clone https://github.com/m0nkmaster/roosta.git && cd roosta
uv tool install --editable .      # `roosta` now runs this checkout
roosta init ~/workspace
roosta start
```

With an editable install, refresh the dashboard for HTML and CSS changes, restart the runner for Python changes, and start a new turn for core skill changes. For the optional macOS shell, including how to run it from source, build it, sign it and troubleshoot notifications, see the [desktop README](desktop/README.md).

Run checks from the repository root:

```bash
uv venv && uv pip install -e '.[dev]'
.venv/bin/python -m pytest -q
cd desktop && node --test
```

Architecture, code map, validation and review: [Development guide](docs/development/README.md).
Essential coding constraints: [AGENTS.md](AGENTS.md). Release notes: [CHANGELOG.md](CHANGELOG.md).

## Licence

Apache-2.0. The Office uses the [LPC Revised](https://github.com/ElizaWy/LPC) sprites (OGA-BY 3.0) and OFL fonts; Tabler is MIT. Credits are beside each vendored asset.

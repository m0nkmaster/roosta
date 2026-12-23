# Changelog

Record each release newest first. Bump minor for features and visible behaviour, patch for fixes and polish.

## 0.29.0 - 2026-12-23

- Run `roosta install` to choose a workspace and start a background service at login. Manage it with `status`, `stop`, `restart` and `uninstall`.
- Voice follows the conversation on screen, takes dictation for chats and reads back approval cards. Confirm on screen before sending.
- Discover new Office games, investigate clues in Paper Panic, play Pontoon and join seasonal activities in the lounge.
- Documents open at the top. Workers keep project status out of your priorities and check for pending cards before suggesting a send.

## 0.28.0 - 2026-12-16

- **Upgrading from v0.26.4 or earlier?** Stop the app and runner, add `.office/state/` to your workspace’s `.gitignore`, then rename `.roosta/` to `.office/` before restarting. Roosta does not migrate workspace settings or state automatically.
- Start live voice calls from the header with your own Azure Realtime deployment. The Office adds winter outfits, snow and an interactive server rack.
- Play five After Hours games in the Office and review suggestions as unsent Assistant drafts.
- Keep voice calls connected while navigating the dashboard. The chat model picker shows recent models first for each account. Use `/` outside a text field to open commands.

## 0.27.0 - 2026-12-13

- Live voice calls are available from the header with a user-configured Azure Realtime deployment. The Office also gains winter outfits, snow and an interactive server rack.
- Workspace settings and state now live in `.office/`. Stop the app and runner, ignore `.office/state/` in your workspace Git configuration, then manually rename `.roosta/` to `.office/` before restarting. No automatic migration.

## 0.26.4 - 2026-12-08

- Chat shows the last reported background tool when available and how long a reply has gone without a progress update.

## 0.26.3 - 2026-12-08

- Relative links in the Assistant document pane open from the document’s folder, just as they do in the standalone viewer.
- The packaged Lounge TV uses the system certificate bundle when needed to fetch news and quiz questions, and reads article previews from the BBC’s newer markup.

## 0.26.2 - 2026-12-07

- Open chat images in a preview. Close it or press Escape to return to the same conversation.

## 0.26.1 - 2026-12-07

- Choose Monokai, Nord or Parchment in Settings → Appearance. Parchment offers a subdued, warm light palette.
- Workspace document links open in the current browser tab.
- Chat links to workspace skill Markdown files open in the document viewer.

## 0.26.0 - 2026-12-06

- Choose the AI account, model and reasoning effort for each chat from the message box.

## 0.25.0 - 2026-12-05

- Chat with your workspace from Telegram or Teams Notes to self. Conversations also appear in Chats, where you review and approve actions.
- Send `/start` in Telegram for a home screen: triage the inbox with Done and Snooze, check workers and their latest results, pick up conversations, and browse projects and documents. Teams offers the same menus with numbered choices.
- Run a worker from Telegram or Teams, without opening the dashboard.
- Roosta's replies in Telegram and Teams preserve formatting such as bold, lists and links.
- Cancel a running reply from the Assistant's More menu, or a running worker from Workers.
- Press `/` or open Commands from the header to start a chat, run a worker, refresh the board and open pages and documents.
- Type `/` at the start of a chat message to choose a skill for that turn. The compact picker shows one skill per line; your selection appears as a removable tag with its source.
- Unsent chat drafts survive moving between pages.
- Your chat messages keep the formatting you type: line breaks, bold, lists, links and code.
- Hide the Assistant sidebar to give the conversation more room. The toggle sits at the bottom of the inbox and Roosta remembers your choice.
- When a worker is blocked on a sign-in or package install, review the command on Workers, approve it in Terminal, and the worker retries.
- Roosta now only listens on this computer (127.0.0.1). `roosta start --host` is gone.
- Cancelling or timing out a run on macOS also stops helpers that start after their parent exits.
- Bug fixes.

## 0.24.0 - 2026-11-28

- Workers can use `curl` and `wget` to read web pages. Sending, posting and pushing still wait for your approval.
- Bug fixes.

## 0.23.0 - 2026-11-27

- Roosta says "workspace" everywhere it used to say "vault", and Vault Pulse is now Pulse. Custom pages read documents from `/api/workspace/...` instead of `/api/vault/...`.
- The worker that keeps your board is now called the Assistant.
- Close, reopen and snooze board items and set reminders even when no AI connection is ready.
- Bug fixes.

## 0.22.0 - 2026-11-26

- Collections can maintain themselves. Add `collect_tag`, `collect_path`, `collect_order` or `exclude` to a collection index's frontmatter and the gardener adds matching pages, without touching your own entries.
- Links to skill files in the Assistant open in the document viewer.
- When you revise something the Assistant already drafted, it drafts an edit instead of a duplicate.
- `harness:` and `claude_model:` in `tasks.yaml` are ignored; use `model:`.
- Bug fixes.

## 0.21.0 - 2026-11-25

- Workers can change anything in the workspace without asking, including deleting files. External writes still need your approval.
- Worker permissions have two levels: the default, and Unrestricted, which has standing approval for any action.
- Cursor accounts use the Agent CLI and a Cursor API key.
- Run local Ollama models through Pi by choosing Local (Ollama).
- Bug fixes.

## 0.19.0 - 2026-11-24

- Edit Markdown source in Workspace, the document page and the Assistant document pane, with a preview before saving.
- Zoom the macOS dashboard from the View menu or with Command and plus, minus or zero.
- Bug fixes.

## 0.18.0 - 2026-11-23

- Grant or revoke Unrestricted for a worker in its settings.

## 0.17.0 - 2026-11-22

- Workers and chats use the installed core skills, so your workspace picks up core improvements on every upgrade. Your own edits are kept as reviewable forks, shown in Settings and `roosta skills status`.
- Chats show "Thinking" while waiting for a reply.
- Bug fixes.

## 0.16.0 - 2026-11-22

- Choose Workspace collections and Constellation stars with ordered Markdown links in WORKSPACE.md and collection overviews.
- Browse topic reading lists and source-linked decisions and plans.

## 0.15.0 - 2026-11-22

- `roosta update` installs the latest stable release. `roosta doctor` diagnoses installation, workspace and runner problems.
- Pick a default AI account straight away, without waiting for its connection test.
- Bug fixes.

## 0.14.0 - 2026-11-22

- Copy code buttons on code blocks in chats.
- Pulse and the constellations follow all six appearance schemes.

## 0.13.0 - 2026-11-22

- Settings lists recently closed chats, 10 at a time.

## 0.12.0 - 2026-11-21

- Chats show live reply status and tool activity.
- Roosta checks for new releases, and Settings shows the running version and how to update.
- Settings explains how to turn on Mac notification banners and sounds.

## 0.11.0 - 2026-11-20

- The Office gains a fireplace, a second café table, darts, foosball, console games and table tennis, and the lounge TV filters distressing headlines.

## 0.10.0 - 2026-11-19

- Start a chat afresh, or continue from a summary you can edit first, from the chat's More menu. Earlier messages stay in the chat.

## 0.9.0 - 2026-11-19

- Undo closing a chat, and restore any of your 50 most recently closed chats from Settings.

## 0.8.0 - 2026-11-19

- Find text in the desktop app with Command+F (Ctrl+F on Windows and Linux).

## 0.7.0 - 2026-11-19

- Turn Roosta's notifications on or off in Settings.
- Expanded workers on the Workers page are easier to read, with settings grouped under Schedule, AI and Name.

## 0.6.0 - 2026-11-18

- The Workers page lists skills that aren't on a schedule yet, so you can read them or ask the Assistant to schedule them.

## 0.5.0 - 2026-11-18

- Workers can edit Roosta's own source when its checkout is your workspace.

## 0.4.0 - 2026-11-18

- If your workspace has moved or been deleted, Roosta says so and lets you pick another.
- Workers follow your default AI account unless you pick one for them.

## 0.3.0 - 2026-11-18

- Grant a worker standing approval to comment on and label issues in one GitHub repository.
- The Roosta worker wears the mascot's orange hood and purple goggles in the Office.
- Bug fixes.

## 0.2.0 - 2026-11-18

- Drag to resize the columns on the Assistant, Workspace, Workers and Pulse pages. Each page remembers your widths.
- Roosta Engineer improves your workspace and drafts feedback when a change belongs in the app.

## 0.1.0 - 2026-11-17

- Initial release of Roosta, your agentic office.
- Open your workspace in Finder from the Workspace page.

# Living office: device control

Accepted direction, not shipped functionality. [Delivery tracker #121](https://github.com/m0nkmaster/roosta/issues/121). Work can proceed in parallel; enable live actions only after the relevant checks pass.

## Start here after a context reset

Planning is complete. No device-control implementation has shipped or been added in this planning pass. Read `AGENTS.md` and the relevant development references, check the working tree and #121 for newer progress, then **start #124**. Build a disposable macOS fixture and a no-input permission preflight before trying any real actions. Run #123 with a fake executor and #122 with simulated events independently. Do not wait for a complete platform design to test the first user journey. Record results, blockers and follow-up issues under #121. Challenge unnecessary infrastructure; the aim is a useful office, not a second agent framework.

Planning baseline: 1,575 Python tests passed (one warning). Recheck before implementation. The test process on the M1 Pro (16 GB) had Swift available but neither Accessibility nor screen capture permission. This says nothing about the eventual helper's grants. No live interaction, audio, model benchmark or overlay has been verified. `tests/test_board.py` had unrelated edits; preserve them. For Electron changes also run `node --test` in `desktop/`. Follow the dashboard release rules in `CHANGELOG.md` when shipping.

## First end-to-end test

With another app in front, ask the assistant by voice to change a named field in a disposable native test app. Show the real acting identity, read the field back, then accept “actually, call it April” in the same conversation. Interrupt a repeat halfway through. Check that no queued input lands after stop, the real pointer and foreground app are unchanged, and no other window was modified. A filesystem shortcut, animation or successful event post is not evidence of GUI control. If background operation is unsupported, report `blocked`, never silently switch to physical input.

## What stays the same

- Python and `roosta start` work without Electron, native tools, models or OS grants. Desktop presentation is optional. Keep routes and shared instances in `app.py`; isolate platform code from skills. Target macOS first.
- The executive assistant is a conversational identity, not a permanent model loop. Its recurring duties use the same mechanism as other jobs: **a worker is a named skill on a schedule**, only in `.office/tasks.yaml`. Voice joins existing chats. Preserve item identity, named workers and provenance across bounded delegation. No parallel scheduler or private worker memory.
- Files hold durable knowledge. Activity is evidence, not fact. `workspace-gardener` curates it. Explicit demonstrations and corrections feed `write-a-skill` and `skill-auditor` for review, not silent procedure or authority changes. Decisions return to the existing board. See [assistant](assistant.md) and [runner](runner.md).

## Parallel proofs

1. [Native interaction #124](https://github.com/m0nkmaster/roosta/issues/124). Try semantic Accessibility actions on a fixture before screenshots or input events. Revalidate the intended window and element immediately before acting; verify the effect independently. Record results by app, display configuration and helper identity. Check denied permissions without prompts. Never request blanket terminal access as installation guidance.
2. [Authority #123](https://github.com/m0nkmaster/roosta/issues/123). Use a fake executor. Local device use only at launch. `local_ai_settings` in `app.py` checks HTTP locality and browser origin, not the origin of an in-process chat. Preserve trusted origin through resume, delegation and scheduling; deny remote or unknown device authority even through a local intermediary. Model output and screen text cannot grant permission. No raw input endpoint.
3. [Presentation and voice #122](https://github.com/m0nkmaster/roosta/issues/122). Use fixture events and test audio first. Reuse [office](office.md) sprites and [desktop](desktop.md) shell. A click-through cursor represents a target, not a second hardware pointer. Show conversation, capture, active owners and stop controls in a global control centre and existing pages. Benchmark local recognition, interruption and follow-up latency separately from model planning.

## Release gates

- Prefer existing tools and connectors. A generic click or Return can send a message. Default runs must still use draft, approval and validated sender for external writes. `chat.py` uses an unrestricted profile for approved sending; that is not authority for arbitrary desktop actions. Preserve existing standing approvals and protected roots; no per-task flags. If the effect or target cannot be established, block it. See [harnesses](harnesses.md).
- Prove stop at the executor, not just in the UI. Double Escape, explicit stop and conversation interruption must invalidate pending work before another input. Serialize focus-sensitive actions. Drive requires handover; physical input pauses it. Unattended Drive defaults off. No lock bypass. Power preferences are independent of permission to act; an awake system need not have an available desktop.
- No idle capture by default, persistent screenshots by default, or cloud audio/screen transmission without consent. Exclude sensitive surfaces and stop on uncertainty. A visible indicator and immediate privacy pause are required. Keep local model setup optional; evaluate existing runtimes and OpenRouter rather than assuming an audio API is interchangeable with chat.

## Evidence and open questions

Freefall's [macOS executor](https://github.com/walidboulanouar/freefall/blob/67d375713405aab12cea4bc5eadab121d822af71/app/Sources/FreefallClient/Executor.swift#L49-L78) distinguishes dry run, Accessibility-first background input and Drive. It also guards system shortcuts even for process-targeted events. Its [safety gate](https://github.com/walidboulanouar/freefall/blob/67d375713405aab12cea4bc5eadab121d822af71/src/freefall/safety/gate.py) checks focused controls. Neither technique proves isolation or enforces Roosta's sender contract. This is a reference, not a dependency.

## Delivery plan and agreed product decisions

These are dependencies, not week-long phases. Aim for rapid parallel delivery this week, without treating unverified work as complete. Only the first three proofs have individual issues so far. Split later work into testable issues as evidence arrives.

| Stage | Outcome and acceptance |
| --- | --- |
| 0. Investigation | Review the pinned Freefall implementation, Roosta runtime boundaries, packaging and permissions. Selectively reuse suitable licensed components only after review. Swift helper vs native bindings is open. Keep platform details out of skills. |
| 1. Hands and eyes | Python users can opt into native capabilities without installing Electron. Inspect windows, read controls, act, verify and stop. Prefer APIs, browser DOM, files and Accessibility over pixels. Test denial, lock, stale targets and cancellation. No silent Drive fallback. |
| 2. Living desktop | Reuse actual worker identities, colours and sprites in the office, optional floating companion, menu bar and click-through multi-display overlays. Offer minimal mode. Virtual cursors track real actions, not invented activity. Integrate a global control centre into existing surfaces rather than add a dashboard section. |
| 3. Conversation | Start and end a live session. Stream speech, support interruption, redirection, spoken or silent replies and references to the current screen. Default to the executive assistant; address named workers or continue an existing chat. No wake word or push-to-talk required. Pass the end-to-end test above before widening access. |
| 4. Intelligence and availability | Benchmark speech, vision, memory, latency and cost under normal use. Prefer native operations, then capable local inference, then permitted cloud models. Reuse existing AI accounts for reasoning; evaluate Ollama, OpenRouter for system tasks and dedicated realtime voice separately. Respect existing provider restrictions. Detect installed models, recommend and offer managed installation, unloading, budgets and advanced overrides. No mandatory subscription or cloud fallback. |
| 5. Workforce | Coordinate shared desktop use, independent background work and explicit Drive handover. Surface real ownership, waits, outcomes and decisions through Workers, Office, Pulse and the board. Verify blocked work resumes only after rechecking state and authority. |
| 6. Learning | Turn explicit demonstrations, instructions and successful runs into ordinary editable skills, scripts and references, not coordinate macros. Test a learned procedure against a moved window. Scheduling it creates an ordinary worker. Preserve built-in extension/fork rules. |
| 7. Executive assistance | Garden evidence into project knowledge and proactive briefings. Prepare options, delegate within authority, interrupt only for urgency, and use the board for decisions. Verify provenance, correction, deletion and privacy controls. |
| 8. Later work | Evaluate isolated graphical desktops after shared operation, opt-in visual recall and other OS implementations independently. Remote device delegation is deferred, not enabled by this plan. |

### Interaction and ownership

- Shared capabilities are for eligible chats and workers. Use tools for actions, skills for procedures and delegation for owned outcomes. Workers can initiate bounded help requests through shared files and explicit handoffs. Prevent cycles, duplicate work and runaway cost. The assistant owns the combined outcome. Keep recurring executive duties in scheduled skills.
- Priority: physical user and emergency controls, live conversation, interactive requests, then scheduled work. Parallelise independent operations only when isolation is demonstrated. Pause on human interference; cancel stale inputs before resuming. Offer temporary or standing unattended handover separately from existing action approvals. Never auto-unlock or type credentials for the user.
- Settings should offer system defaults, keep-awake during jobs, plugged-in availability and explicit always-awake. Respect display sleep and locking, release owned power assertions, and do not promise closed-lid operation. Continue eligible work when graphical access is unavailable. Plugged-in availability is a recommendation, not a forced default.

### Privacy and learning

- No idle observation by default. Observe relevant windows during work and current context during conversation. Ambient awareness and encrypted visual recall are separate opt-ins, not prerequisites. Provide exclusions, private mode, inspectable retention and deletion. Do not assume redaction catches all secrets.
- Separate transient observations, local activity evidence, curated Markdown and skills. Indexes must be rebuildable. No private worker knowledge silos. Record evidence and verified preferences; propose, test and review substantive procedure changes. Changes to job meaning, authority, schedule, merging or retirement require user approval. Prefer extensions over editing shipped skills.
- Intelligence settings, power management and privacy belong in Settings. Worker outcomes belong in Pulse and existing chats; approval and intervention belong on the board. Preserve the existing Python/browser experience if every optional capability is absent.

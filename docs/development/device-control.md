# Living office: device control

[Delivery tracker #121](https://github.com/m0nkmaster/roosta/issues/121). The real chat router tracks transport origin. All device actions remain isolated development proofs: no executor is connected to chat, the runner or the desktop launcher. Read `AGENTS.md`, the [developer handoff](living-office-handoff.md) and the tracker before continuing.

## Reproduce the first proofs

### #124 — native helper

From the checkout root on macOS with Swift, build the test app **once** using the existing local desktop signing identity. This is a development build, not an installer or a permission request. It creates neither a signing key nor a grant. It refuses to overwrite a previous build; move that build aside before rebuilding.

~~~sh
.venv/bin/python -m scripts.living_office.mac_probe build
.venv/bin/python -m scripts.living_office.mac_probe check
.venv/bin/python -m scripts.living_office.mac_probe preflight
~~~

`check` is a no-input self-check, **not** proof of GUI control. The signed helper starts a hidden child, checks the AppKit accessibility tree, replaces the disposable Reset button and requires the child's independent report. No cross-process AX action or grant is needed. On this Mac AppKit exposed the field and button as cells; setting identifiers only on their enclosing controls left the identifiers empty. The signed check passed with cell identifiers; the control-only negative build failed.

The wrapper verifies the signed bundle ID and certificate before launching via Launch Services. It checks the helper's own final result, not the exit code of `open`. Preflight reports session and display geometry without opening fixture windows. Screen capture is informational, never used. A missing Accessibility grant or unavailable session returns 2. Before authorisation, all signed action modes exited 2 before creating windows. After the user granted the signed fixture Accessibility, preflight reported AX available and capture denied. The initial action run reported blocked before confirming an edit; the old generic error did not identify the reason.

Only on an isolated test Mac, with explicit consent, authorise **Roosta Fixture** in System Settings → Privacy & Security → Accessibility. Never grant a terminal, interpreter or Roosta itself access for this experiment. Re-run preflight. Run `.venv/bin/python -m scripts.living_office.mac_probe inspect` to check the visible child without input. The signed read-only check verified January, AXValue writability and AXPress availability on one 1800 × 1169 point display at 2×, with unchanged foreground and pointer at the checks. This does not prove either action works. For each action mode below, press Start in the right witness window within 60 seconds and hold still. Focus alone does not start a probe. Revoke the grant afterwards.

- `probe`: the helper only addresses its own child, identified by process and a fresh window title. It sets Month to April, reads back, queues Reset one second later and requires January after AXPress.
- `cancel`: cancel halfway through the delay; April must remain after the queued callback runs.
- `stale`: the child replaces Reset with a new control bearing the same role, identifier and label. The original AX reference must not match; April must remain. Missing controls are a failure, not a pass.

**Observed on one 1800 × 1169 point display at 2×:** the user started all three signed trials with Accessibility granted and capture off. Each verified AXValue. The independent target reports were `reset` (April → January, one valid press), `retained` (April, no press after timed cancellation) and `replaced` (April, replacement not pressed). These trials passed the sampled focus and pointer checks. They do not exercise a human or spoken interruption, physical lock, arbitrary apps or the live assistant.

In addition to AX read-back the target process independently checks its own field, button replacement, Reset invocation count and whether it ever became key. Its private pipe can request replacement or end the trial, not set the field or press Reset. Missing or inconsistent evidence blocks the trial. Stop or Escape in the witness window, loss of its key status after Start, session deactivation and sleep notifications stop pending work. This is not global emergency stop. Foreground, key window, witness field and pointer are sampled, not continuously monitored. On failure the child is discarded; no retries or input fallback. The session dictionary is a preliminary signal, not proof of lock detection. Still test actual lock, deliberate focus loss and a user-triggered stop before widening access. Never wire the test helper to chat.

### #125 — continuous test speech to the native Month field

The speech trial uses a **separate** signed `dist/Roosta Speech Fixture.app` (`com.m0nkmaster.roosta.speech-fixture`). It does not replace the authorised #124 app or require its grant. On macOS 26 with the installed en_GB Apple speech model and existing local desktop signer, from the checkout root:

~~~sh
.venv/bin/python -m scripts.living_office.mac_probe check-voice-logic
.venv/bin/python -m scripts.living_office.mac_probe build-voice  # once, before granting access
.venv/bin/python -m scripts.living_office.mac_probe voice-check
~~~

The logic check links the actual trial to a deterministic stream instead of SpeechAnalyzer. It requires zero writes for ambiguous, out-of-order and stale input. A quiet positive control dispatches the repeat; an interrupted control withholds the final transcript beyond dispatch. `voice-check` uses the signed bundle's fixed generated recording and the same continuous recogniser as the desktop proof, but an in-memory field. Neither check needs Accessibility. The recording is part of the signature; no microphone, playback, arbitrary audio path, app target or user-supplied text is accepted by the signed trial.

For the live test only, on an isolated test desktop explicitly grant **Roosta Speech Fixture** Accessibility. Run:

~~~sh
.venv/bin/python -m scripts.living_office.mac_probe voice-preflight
.venv/bin/python -m scripts.living_office.mac_probe voice
~~~

Click **Start** in the right window within 60 seconds, leave the left untouched and hold the pointer still for about 15–25 seconds. The only permitted writes are Month changes in the disposable child. Expect January → March → April, then a blocked repeat and final Stop. The audio producer maintains the onset count and 250 ms continuity limit independently of transcript delivery. The main queue revalidates the window, controls, foreground, pointer, grant and original value before each change. The child independently samples its own field and requires the expected sequence without Reset. Only `target: corrected` followed by `verified: voice` passes. Revoke the grant afterwards. Stop or Escape aborts; no fallback. This is not a microphone or assistant session, and the separate UI/recogniser stall and physical-lock gates remain.

**User-operated native result:** on one 1800 × 1169 point display at 2× with AX enabled and capture off, March was read back 5 ms after dispatch and April 4 ms after dispatch. The repeat reached its dispatch check at 12.835 s. Sound onset vetoed the write at 12.839 s, 2.043 s before the final Stop transcript. `dispatch` marks entry to the check, not a completed write. The child returned `target: corrected` and the helper returned `verified: voice`. These are single-run measurements for the signed recording and disposable target, not live conversation latency.

### #126 — isolated local listening test

`dist/Roosta Listening Test.app` (`com.m0nkmaster.roosta.listening-test`) is a separate, sandboxed macOS 26 app. Its only entitlements are App Sandbox and audio input. It compiles `ListeningApp.swift`, `ListeningTrial.swift` and `SpeechStream.swift`, **not** the Accessibility fixture. Do not grant it Accessibility. It has no chat connection, network entitlement, sender or native executor. The window owns a single session. Month is a disposable in-memory example, not a workspace change.

~~~sh
.venv/bin/python -m scripts.living_office.mac_probe check-voice-logic
.venv/bin/python -m scripts.living_office.mac_probe build-listen  # once
.venv/bin/python -m scripts.living_office.mac_probe listen-check
~~~

`listen-check` feeds the signed synthetic recording into the same frame detector, en_GB Apple SpeechTranscriber and conversation state as the live path, without creating a capture session or requesting permission. One injected run measured ~1.6–1.9 s from last sound to final text. The repeat was interrupted on the first new loud frame at 11.761 s and Stop recognised at 14.800 s. This is not a measurement from a microphone.

Only the consenting user should run `.venv/bin/python -m scripts.living_office.mac_probe listen`. The window starts with the microphone off. Click **Start listening**. If prompted, granting permission leaves the mic off until a second click. Keep the window in front. Say “Set month to May”, wait for May, then “Actually, call it June”. Wait for June. Say “Change it back to May” and, once pending, “Stop”. Other month pairs work. This is a small command vocabulary, not free-form assistant reasoning. A loud frame cancels the pending change; a recognised Stop ends the session. The first live run detected the next sound 4.779 s after pending, after the original three-second wait had expired. The test now shows a six-second countdown with “say Stop now”. Continued quiet frames allow the change at expiry. Rejected commands show and log a fixed reason, not the phrase or month. Overlapping sounds are excluded from final latency measurements. The 400 ms quiet threshold and amplitude threshold are fixture assumptions, not proof of a reliable endpoint detector in a noisy room.

Stop, Escape, closing or leaving the active window, sleep, session deactivation, device loss, stale frames and a 90-second limit end the process. No automatic restart. The app prints fixed status and timing lines, not recognised text or selected months. It does not save live audio. Review or revoke the grant under Privacy & Security → Microphone after testing. Verify permission denial, lock, disconnect and the system mic indicator manually. `listening ended` means the process ended, not that recognition succeeded.

The second user-operated microphone run detected sound and cancelled the pending simulation on the same frame at 31.167 s. Stop was recognised 791 ms later; no third change occurred. This measures the gap between detection and final recognition, not physical latency from the speaker. Two previous attempts were rejected. Lock, sleep, permission denial and device loss remain separate checks.

### #127 — local reasoning with generated speech

Run `.venv/bin/python -m scripts.living_office.reasoning --model qwen3.5:latest` with that model already installed on the local Ollama service. The script checks local GGUF metadata, warms the model and uses the same continuous Apple recognition and independent audio pipe as the simulated conversation. It sends only generated speech text and in-memory conversation history to loopback Ollama, with no tools, redirects, proxy environment, download or provider fallback. It trusts the local daemon; this is not a route for live audio. A new onset cancels the pending request and a late reply cannot enter follow-up context. Cancelling the client does not establish when server computation stops.

The test asks for a March picnic, moves it two months later without naming May, then asks for the original month. Only the verifier has the expected answers. Stop is handled locally, not by the model. This is a reasoning benchmark, not a board turn or an AI account binding. Ordinary chat harnesses have tool and workspace access; don't forward unreviewed transcripts to them.

### #128 — why not force early finalisation?

`.venv/bin/python -m scripts.living_office.latency` replays the same generated WAV twice. Compare default Apple Speech with a `finalize(through: nil)` request after 600 ms of quiet. The last instruction includes a pause: “Change it back to March … no, leave it as April.” The checker reports word loss and segment overlap; successful process completion means the comparison ran, not that either policy is safe.

In three completed comparisons the default preserved the words but returned the March instruction **after** the correcting sound had started. The early request sped up the first two results but lost words, including Stop. One additional run failed during audio analysis. Do not use this early-finalisation policy in the live path. Sound onset must still veto outstanding work independently of text, and a final result is not proof that the speaker has finished correcting it.

### #129 — overlap inference with recognition, not action

Run `.venv/bin/python -m scripts.living_office.reasoning --model qwen3.5:latest --preview` and compare with the same command without `--preview`. Only the generated-audio CLI requests provisional results. After 30 quiet 20 ms frames, it can submit **one** provisional text to the same tool-free local model. It does not request early speech finalisation. A draft cannot enter the history until final recognition matches (ignoring one trailing full stop) and the independent audio guard remains healthy. Changed text requires a fresh answer; Stop discards the draft. A second onset before final recognition blocks the trial rather than guessing which words belong to which utterance.

Reported times run from receipt of final text to acceptance of the reply, not from the end of speech. A near-zero time means inference overlapped recognition, not instantaneous speech processing. The signed microphone app and ordinary chat do not use this path.

### #130 — tool-free conversation

[Acceptance log](https://github.com/m0nkmaster/roosta/issues/130). This is a separate macOS 26 development app, **Roosta Conversation Test** (`com.m0nkmaster.roosta.conversation-test`), not a replacement for #126. Same local signing and installed en_GB requirements. No Accessibility, chat tools, account lookup, workspace context, downloads or provider fallback. The sandbox has only audio input. The Python controller expects the signed Ollama app in `/Applications/Ollama.app` and the explicitly named GGUF model already installed under `~/.ollama/models` (not a symlink). It does not contact the normal service on port 11434.

~~~sh
.venv/bin/python -m scripts.living_office.mac_probe check-voice-logic
.venv/bin/python -m scripts.living_office.mac_probe build-live  # once; refuses to overwrite
.venv/bin/python -m scripts.living_office.live --model qwen3.5:latest
~~~

Default: no mic or window. The signed recording asks the model to remember a plan, correct it, start a story and recall the original plan. Shorter silence after the third utterance puts the recall question inside the response window. The controller checks location words and cancellation of exactly turn three after spoken Stop. If inference beats the interruption or recognition merges turns, the proof fails. No expected answers, fixed vocabulary or artificial delay in the conversation path. This checks keywords, not general understanding.

**Observed with generated speech:** turn 3 final 18.424 s, onset and revocation 19.232 s, follow-up final 22.280 s, answer accepted 23.644 s, final Stop 28.000 s. No third reply accepted. This run cancelled an outstanding client request; an earlier control held a completed reply. Neither proves when server computation stopped. `accepted` is a headless commit, not a rendered window. Earlier multi-sentence input also hit a decoder timeout. Split finals can be combined while speech continues; endpointing and the fixed amplitude threshold are not calibrated for real rooms.

**Boundary.** Python verifies the bundle ID, signature and signer, then starts the binary directly with a fresh inherited Unix socket pair, not `open --stdout`. Trust the local checkout and launcher; this channel isolates sessions, not a malicious local launcher. Only bounded final text, silent replies, turn events and monotonic heartbeats cross it. Raw audio stays inside the helper and Apple recognition. No transcript file, text diagnostics or command channel. Speech ranges must advance and cover the latest onset; quiet without a matching final for five seconds ends the session. A loud frame revokes a pending reply locally, before waiting for words or Python. Only a matching reply acknowledged by the helper adds either side to in-memory history. EOF, missing heartbeat (one second), lost frames (250 ms once started), recognition failure or loss of the active capture window ends the session without restart. These are event-loop checks, not protection against a frozen OS or a global stop.

**Temporary model service.** Both modes now start a separate Ollama server via `offline.py`. The normal daemon reported cloud features enabled; leave it alone. The supervisor verifies the installed app signature and publisher, launches the server and its runners under a development-only macOS `sandbox-exec` profile and supplies a fresh home and minimal environment. It sets `OLLAMA_NO_CLOUD` and `OLLAMA_NOPRUNE`, restricts IP traffic to loopback, denies home reads except the model store and metadata on its two parent directories, and denies filesystem writes except the temporary identity paths and /dev/null. Server stdout and stderr go to /dev/null. Temporary Ollama identity files are not the user's account keys. Controller pipe closure, timeout (five minutes including startup) or server exit ends the process group and normal cleanup removes its home. Do not rely on cleanup after power loss or killing the supervisor itself.

The controller checks the server PID owns the selected listener and requires literal `cloud.disabled: true` before warming and before sending each turn. No fallback to the usual daemon. A random loopback port is not authenticated isolation from malicious local processes. Trust the Mac, installed software and launcher; this is not a general filesystem sandbox, a guarantee against system diagnostics or a production packaging approach. Missing signer match, profile support or model must block.

**Observed on Ollama 0.33.2:** the isolated generated run took 83 s including about 55 s before replay. Turn 3 final 18.406 s, onset and interruption 19.231 s, follow-up final 22.259 s, accepted 23.522 s, spoken Stop 27.977 s. Server and runner exited. A separate EOF check removed the listener and temporary home. Synthetic file controls permitted model reads and temporary key creation, denied unrelated home reads, transcript creation and model writes.

**Live gate — user only.** Prior #126 consent does not cover sending speech text to another process. Review the service and retention limits first. `--trust-local-retention` is the operator's attestation, not an automated audit. Do not change daemon settings or grant permission on the user's behalf.

After fresh consent, the user can append `--microphone --trust-local-retention` to the last command. Click Start in the dedicated helper. Deny and stop if the prompt names a terminal, interpreter or other app. Permission alone leaves capture off; click Start again. Keep the window in front. Use a non-sensitive topic, correct it, ask about the original fact, interrupt during Thinking and check that the discarded reply never appears or affects the next answer. Say Stop, or use Stop/Escape for immediate exit. Check the system indicator clears and revoke the grant after testing. A session ends after 90 seconds of capture. Report timings and verdicts only; distinguish last sound, quiet, recognition, inference and presentation. Physical permission attribution, denial, lock/sleep, device loss, display and release remain unverified.

**User-operated silent run:** after a first attempt ended with controller exit 1 following one reply, the user restarted and reported a good experience. Three replies presented 3.755 / 2.433 / 1.963 s after last detected sound, recognised Stop at 25.218 s, clean exit. The next onset was 74 ms *after* the third presentation. This is not evidence of interruption during inference or confirmation of recall accuracy.

### #131 — interruptible spoken replies

[Acceptance log](https://github.com/m0nkmaster/roosta/issues/131). The separate **Roosta Talk Test** (`com.m0nkmaster.roosta.talk-test`) uses the same private channel, offline model service, explicit Start and capture limits as #130. It does not replace the authorised silent helper. Both apps have only App Sandbox and audio-input entitlements. No production chat, device execution or voice downloads.

~~~sh
.venv/bin/python -m scripts.living_office.mac_probe check-voice-logic
.venv/bin/python -m scripts.living_office.mac_probe build-talk  # once
.venv/bin/python -m scripts.living_office.live --model qwen3.5:latest --speak
~~~

Without `--microphone`, the signed recording drives Apple recognition with **muted** AVSpeechSynthesizer playback. Longer pauses allow the first two replies to finish. The third answer should be interrupted during playback, not just during inference. Passing requires the synthesizer to be speaking when interrupted and report idle within 250 ms, the Python controller to discard exactly turn 3 and the original location to be recalled. Timing depends on recognition, inference and utterance length. Removing `--speak` selects the original silent app and its shorter recording.

A final segment sometimes arrived just before 400 ms of quiet. Previously this could merge two turns. The helper now holds a matching final until the quiet frame; renewed sound requires a fresh final. No forced decoding or provisional speech. The older installed silent bundle may predate this change; never replace an authorised app silently.

`ReplyVoice.swift` selects the installed Apple compact en-GB Daniel voice, with plain text, no markup. The helper withholds the text display and history acknowledgement until that utterance finishes and the controller and audio checks pass. A loud frame invalidates the current utterance before requesting immediate stop. Late callbacks are matched by utterance identity. The synthesizer can omit `didCancel`, so the test checks `isSpeaking` independently. Callback and idle times are not measurements of physical sound delivery or silence at the ear.

**Generated result with Ollama 0.40.25 and qwen3.5:latest:** final 3 arrived at 28.013 s and was submitted on quiet at 28.049 s. Speech began at 29.859 s. The next onset revoked it at 31.828 s; the synthesizer reported idle at 31.839 s. The original plan was recalled, reply 4 completed at 39.921 s and Stop was recognised at 46.219 s. No third acknowledgement. Earlier runs failed during model use or merged turns. Ollama needed to stat the two parents of the model store; isolated dummy-file checks allowed those metadata reads but denied directory listing, account-file reads and model writes.

**Microphone startup regression:** the first user-operated Talk Test stopped just after capture began, before recognition, with the old combined `invalid or dropped microphone frames` error. No crash report was found. The old message doesn't identify the cause. A synthetic burst reproduced a full decoder queue. Live startup now obtains permission first, prepares the local decoder for the requested PCM format, then starts the mic. The 32-buffer bound and frame deadlines are unchanged. Invalid buffer, copy failure, wrong format, full queue and ended stream have separate codes. For #130/#131 microphone sessions the controller asks the signed helper to show a fixed error after capture and the temporary model service exit. No automatic restart.

To compare the same synthetic 10 ms input with and without preparation (requires installed en_GB, no mic):

~~~sh
check_dir=$(mktemp -d)
swiftc -warnings-as-errors scripts/living_office/{SpeechStream,check_input}.swift -o "$check_dir/check-input"
"$check_dir/check-input" --cold  # timing-dependent control; can exit 2 on overflow
"$check_dir/check-input"         # require all 200 buffers accepted
~~~

The cold control filled the queue and failed on buffer 34; prepared input passed. This doesn't establish the original failure or prove a physical fix. A fresh build is necessary; do not replace an authorised app or relaunch capture without permission.

**Physical test, user only:** review the #130 trust boundary and obtain fresh consent for audible replies. Connect headphones first. This proof has no acoustic echo cancellation; loudspeaker output could be recognised as user speech. Append `--microphone --trust-local-retention` to the last command. Only grant microphone access to **Roosta Talk Test**. Click Start again after any prompt. Let two replies finish, request a story, then redirect it *while you can hear it speaking*. Verify immediate silence, no continuation or delayed text from that answer and correct recall of an earlier fact. Say Stop, or use Escape or Stop and close. Check the system mic indicator clears. Record timings and verdicts only.

**Physical retest:** the user approved a rebuild and reported the next session worked. Speech revoked at 60.284 s on the onset frame, synthesizer idle 10 ms later and Stop recognised at 64.600 s. The TV was on; timing alone cannot attribute five earlier interruptions. No audio threshold change.

### #132 — continue a Roosta chat by voice

[Acceptance log](https://github.com/m0nkmaster/roosta/issues/132). Run Roosta from this branch with a disposable workspace and a configured chat router. Use an existing **general** chat in Assistant → Chats. Copy the `chat:<12 hex>` item ID from the selected chat URL (decode `%3A` as `:`). Do not use a project, worker, document, board card or chat title. Finish any pending turn or approval. Only the consenting user should run the following, after the [offline service review](#130--tool-free-conversation). Replace the example ID and set `ROOSTA_PORT` if the branch server is not on 7667:

~~~sh
.venv/bin/python -m scripts.living_office.live --model qwen3.5:latest --microphone --trust-local-retention --chat chat:0123456789ab
~~~

The terminal confirms the selection. Silent by default; add `--speak` only with headphones and the separate Talk Test installed. The existing signed helpers need no change for this link. Without `--chat` the independent conversation remains available. Generated mode refuses a chat ID.

The controller reads the [bounded local snapshot](assistant.md#local-voice-context) before and after model loading and checks it again before and after each inference. It does not follow the active browser tab. A changed snapshot, busy chat or failed read ends the session rather than switching context. Checks are snapshots, not a lock or continuous revocation of already delivered speech. Only the item ID goes to the app. The isolated local model receives the profile subset and recent conversation as untrusted background, not system instructions. Voice turns are ephemeral: they cannot run the board actor, commands or senders, write history or change account bindings. Return to text still requires manual review and entry.

For acceptance, put different facts in two chats. Ask a question that can only be answered from the selected one, correct it in voice, interrupt a reply and ask about the original. After Stop, verify the board transcript is unchanged. In a separate run, refresh the text context and check old messages are not reused. Do not use private content for evidence.

### #123 and #122 — isolated conversation and overlay

For a user-operated test on macOS 26 with the checkout's Python environment, desktop dependencies and en_GB Apple SpeechTranscriber installed, run from the checkout root:

~~~sh
npm --prefix desktop run living-office
~~~

The separate **Roosta test** menu starts idle. Choose **Start test conversation** to run one generated-audio session. The menu names the model and shows the current step; a dot marks an active run. No microphone, production chat, workspace or AX helper is involved. Try **Stop test** when Month is pending. The overlay should disappear, the menu should show stopping until cleanup finishes, and the test should not restart. Run again without intervening to see the spoken interruption and April retained. **Quit Roosta test** ends the fixture. Do not infer a human-presence guarantee from a menu event.

Stop, quit, screen lock, sleep, user-session deactivation and display layout changes close the child's private input pipe. A display change discards pending renders and removes the old windows. The next explicit start uses the current display work areas; it never resumes the interrupted session. Both the event loop and the independent fake executor treat input or EOF as a veto. No command can be sent through it. The child cancels and joins its audio subprocess before exiting. Idle starts no Python process. The developer viewer below remains available without menu controls:

~~~sh
.venv/bin/python -m pytest -q tests/test_living_office.py
# Scripted baseline, no speech model:
.venv/bin/python -m scripts.living_office.conversation
# Freeze the planner across dispatch and require an independent veto:
.venv/bin/python -m scripts.living_office.conversation --local --stall
# Require installed on-device recognition. Keep the simulator's exit status in the pipeline:
set -o pipefail
.venv/bin/python -m scripts.living_office.conversation --local | desktop/node_modules/.bin/electron desktop/scripts/living-office.js
~~~

The [chat router](assistant.md#conversation-lifecycle) records a conservative origin per stable item. Local browser evidence requires loopback, an unambiguous matching Origin and same-origin fetch metadata without forwarding headers. Telegram and Teams share a remote ingress. Existing sessions, topics or history on first contact cannot establish locality. The exact active run can be checked again at dispatch; cancellation, shutdown and stale IDs give unknown. Request bodies, prompts and workspace files cannot grant device permission. No device tool or HTTP action route is registered.

In `scripts/living_office/authority.py` the test controller explicitly opens `local_chat(item_id, run_id)` for one live browser reply. This simulates initiation; it is not a human-presence check. The audio recording proof cannot be used on a chat-bound executor. Only the controller can prepare a change. A delegate receives a one-use callable for one fixed field and value, bound to the nominated asyncio task, not the session. Dispatch rechecks the run, target, current value and session. A wrong recipient consumes the handoff without acting. Stop, scope exit, chat completion, cancellation, shutdown and remote admission invalidate pending work. A follow-up needs a fresh scope.

Integration tests exercise the real chat route, queue and `TaskRunner._run_task` with fake model and worker bodies. The existing process-owner context vetoes both opening and using a chat scope inside a scheduled run, including `unrestricted` runs. Neither external-write approval nor that context can grant device access. Python task identity is a test boundary, not isolation against arbitrary code. No native action, persistent grant or production delegation is wired to these tests.

The simulation uses macOS `say` to build one temporary 16 kHz mono recording. The default baseline scripts onset and transcript events using the phrase durations. `--local` requires macOS 26 and an installed en_GB Apple SpeechTranscriber. One SpeechAnalyzer session consumes continuous 20 ms frames, including 2.5 s of silence between phrases. It gets neither the expected words nor phrase boundaries. No microphone, playback, cloud processing, chat model, screen capture, downloads or fallback.

The Python proof checks a fixed sequence of final transcripts: March, correction to April, repeat March, stop. Partial text cannot start actions. After the third final result, a timer independently dispatches the queued fake change two seconds later. New sound **revokes work before transcription**. The timer still fires: it must report `blocked` and the field must still read April. Only then, with the final Stop transcript, does the viewer report a verified stop. A late onset, missing transcript or recognition failure fails the proof. The onset threshold (peak magnitude ≥512 after 400 ms of quiet) is for generated PCM only, not microphone calibration or speaker authentication.

Swift sends one record per processed audio frame on a private pipe before notifying the planner. Each record contains an onset flag and the producer's monotonic timestamp, not audio. The planner acknowledges one onset at a time. At dispatch a separate timer thread checks under the fake executor's lock for unacknowledged sound and recent, continuous frames. Quiet frames count as progress; an open pipe alone does not. EOF, malformed or non-increasing records, stale buffered data or a gap of 250 ms or more invalidate the session. Later frames cannot revive it. The threshold is for this fixture only. The pipe cannot request an action.

A paired check replaced the last word with silence and paused the planner for 2.5 s. With the producer running, the pending fake action succeeded. Suspending only the disposable Swift process for that interval left the pipe open but blocked dispatch. Neither run reported a spoken Stop. This measures frame delivery and onset detection, **not** health of the speech decoder, an in-flight AX call or a process-wide freeze.

With `--stall`, the planner sleeps for 2.5 seconds after queuing the repeat. In a run using only the fake executor, the timer blocked at 13.694 s, the planner processed the onset at 14.196 s and final Stop arrived at 15.752 s. Replacing the final word with 50 ms of synthetic noise also blocked the timer but produced no verified Stop.

In a continuous run, the repeat was queued at 11.607 s, sound interrupted at 12.639 s, dispatch was blocked at 13.608 s and final “Stop” arrived at 15.653 s. Waiting for the words would have missed the deadline. Earlier per-clip tests measured 53 ms beyond the Stop file duration with explicit end-of-input; that is **not** continuous speech latency. The viewer shows a simulated Roosta sprite per display and distinguishes interruption from confirmed stop. A previous one-display scripted run sampled an unchanged frontmost PID and pointer 302 times. Verify continuous focus isolation, mixed displays, real interruption and capture indication separately.

### Native overlay check

On macOS with Swift and the desktop dependencies installed, run `npm --prefix desktop run check:overlay`. Leave the pointer still and do not switch apps until it exits. On each connected display this places a disposable witness behind the actual sprite overlay. AppKit checks three locations in four states: witness alone, normal click-through overlay, overlay deliberately accepting mouse events, and click-through restored. The middle control rules out a false pass from a hidden or misplaced window. AppKit also checks pointer position and foreground process at each sample. No mouse event, screen capture or Accessibility grant is involved.

Verified on one 2× display. Forcing mouse interception failed the check as expected. A simulated display change stopped the Electron session and a fresh start rebuilt the overlay. Native hit testing is not delivery of a physical click. Re-run on a physical mixed-scale setup and check hot-plugging separately.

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

These are dependencies, not week-long phases. Deliver in parallel without treating unverified work as complete. Split later work into testable issues as evidence arrives.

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

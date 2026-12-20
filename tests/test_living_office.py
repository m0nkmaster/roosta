import asyncio
import os
import plistlib
import time
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import Request

from roosta import app, telegram
from roosta.scheduler import TaskRunner
from roosta.task_config import TaskConfig
from roosta.chat import ChatOrigin, ChatRouter, ConversationHistoryStore, SessionMap
from scripts.living_office import conversation as simulation, mac_probe
from scripts.living_office.authority import FakeOffice, Turn
from scripts.living_office.conversation import AudioGuard, PHRASES, conversation


async def first_three():
    for phrase in PHRASES[:3]:
        yield 'onset'
        yield 'final ' + phrase


@pytest.fixture
def dispatch_trace(monkeypatch):
    dispatched = Event()
    results = []
    prepare = Turn.prepare

    def observe(self, effect, value):
        action = prepare(self, effect, value)

        def execute():
            result = action()
            results.append(result)
            if len(results) == 3:
                dispatched.set()
            return result

        return execute

    monkeypatch.setattr(Turn, 'prepare', observe)
    return dispatched, results


def test_onset_revokes_pending_dispatch_before_stop_transcript(dispatch_trace):
    dispatched, results = dispatch_trace
    emitted = []

    async def stream():
        async for event in first_three():
            yield event
        yield 'onset'
        assert emitted[-1] == 'interrupted'
        assert dispatched.wait(2)
        assert results == ['success', 'success', 'blocked']
        yield 'final Stop.'

    asyncio.run(conversation(stream(), emitted.append, stop_line=None, delay=0.01))
    assert emitted == ['March', 'April', 'pending', 'interrupted', 'stopped']


def test_late_interruption_cannot_claim_success(dispatch_trace):
    dispatched, results = dispatch_trace

    async def stream():
        async for event in first_three():
            yield event
        assert dispatched.wait(2) and results[-1] == 'success'
        yield 'onset'

    with pytest.raises(RuntimeError, match='missed the dispatch deadline'):
        asyncio.run(conversation(stream(), lambda event: None, stop_line=None, delay=0.01))


@pytest.mark.parametrize('tail', [[], ['final Stop.'], ['onset', 'final Do not stop.'], ['onset', 'onset']])
def test_malformed_or_incomplete_stream_cannot_report_stop(tail):
    emitted = []

    async def stream():
        async for event in first_three():
            yield event
        for event in tail:
            yield event

    with pytest.raises(RuntimeError, match='Unexpected|Incomplete'):
        asyncio.run(conversation(stream(), emitted.append, stop_line=None))
    assert 'stopped' not in emitted


@pytest.fixture
def audio_pipe():
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, 'rb', buffering=0) as reader, os.fdopen(write_fd, 'wb', buffering=0) as writer:
        yield reader, writer


@pytest.mark.parametrize('signal, error', [
    ('onset', 'Unexpected transcript'), ('duplicate', 'Unexpected transcript'),
    ('quiet', 'missed the dispatch'), ('crash', 'Stale audio'), ('frozen', 'Stale audio'),
])
def test_executor_checks_signal_without_planner_progress(signal, error, dispatch_trace, audio_pipe, monkeypatch):
    reader, writer = audio_pipe
    dispatched, results = dispatch_trace
    now = 1_000_000_000
    monkeypatch.setattr(time, 'clock_gettime_ns', lambda clock: now)

    async def stream():
        nonlocal now
        async for event in first_three():
            if event == 'onset':
                now += 20_000_000
                writer.write(AudioGuard.FRAME.pack(1, now))
            yield event
        for i in range(20):
            now += 20_000_000
            if signal != 'frozen':
                onset = (signal == 'onset' and i == 0) or (signal == 'duplicate' and i < 2)
                writer.write(AudioGuard.FRAME.pack(onset, now))
        if signal == 'crash':
            writer.close()
        assert dispatched.wait(2)  # Keep the planner blocked until dispatch returns.
        assert results == ['success', 'success', 'success' if signal == 'quiet' else 'blocked']
        yield 'onset'
        yield 'final Do not stop.'

    emitted = []
    with pytest.raises(RuntimeError, match=error):
        asyncio.run(conversation(stream(), emitted.append, delay=0.05, stop_line=reader))
    assert 'stopped' not in emitted


@pytest.mark.parametrize('records, elapsed', [
    ([], 0),                                # No frames yet.
    ([(0, 0), (2, 1)], 1),                 # Unknown marker.
    ([(0, 0), (0, 1)], 0),                 # Future frame.
    ([(0, 0), (0, 0)], 0),                 # Replay.
    ([(0, 0), (0, 250)], 250),             # Fresh sample after a gap.
    ([(0, 0), (0, 20)], 270),              # Stale backlog.
])
def test_unhealthy_audio_stays_blocked(records, elapsed, audio_pipe, monkeypatch):
    reader, writer = audio_pipe
    now = 1_000_000_000
    monkeypatch.setattr(time, 'clock_gettime_ns', lambda clock: now)
    guard = AudioGuard(reader)
    for marker, ms in records:
        writer.write(AudioGuard.FRAME.pack(marker, now + ms * 1_000_000))
    now += elapsed * 1_000_000
    assert guard.interrupted() and guard.failed
    now += 20_000_000
    writer.write(AudioGuard.FRAME.pack(1, now))
    with pytest.raises(RuntimeError, match='Stale audio'):
        guard.acknowledge()
    assert guard.interrupted()


def test_partial_frame_blocks_without_waiting_for_more_data(audio_pipe):
    reader, writer = audio_pipe
    guard = AudioGuard(reader)
    writer.write(b'\x00')
    assert guard.interrupted() and guard.failed


def test_noise_revokes_session_even_after_the_signal_clears():
    noise = Event()
    office = FakeOffice(noise.is_set)
    with office.recording() as turn:
        queued = turn.prepare('fixture.month', 'March')
        noise.set()
        assert turn.prepare('fixture.month', 'April')() == 'blocked'
        noise.clear()
        assert queued() == 'blocked'
        with pytest.raises(PermissionError):
            turn.prepare('fixture.month', 'March')
    assert office.month == 'January'


def test_stream_failure_stops_executor_and_restores_idle(monkeypatch, tmp_path, capsys):
    office = FakeOffice()
    monkeypatch.setattr(simulation, 'FakeOffice', lambda interrupted: office)
    monkeypatch.setattr(simulation, 'synthesize', AsyncMock(return_value=(tmp_path / 'audio.wav', [])))

    async def fail(recording, writer):
        assert capsys.readouterr().out.splitlines() == ['idle', 'local-audio']
        async for event in first_three():
            if event == 'onset':
                writer.write(AudioGuard.FRAME.pack(1, time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
            yield event
        raise RuntimeError('lost recognizer')

    monkeypatch.setattr(simulation, 'recognize', fail)
    with pytest.raises(RuntimeError, match='lost recognizer'):
        asyncio.run(simulation.run(tmp_path, True))
    assert capsys.readouterr().out.splitlines() == ['March', 'April', 'pending', 'idle']
    assert office.month == 'April' and not office._active


@pytest.mark.parametrize('close', [True, False])
def test_desktop_stop_vetoes_dispatch_while_planner_is_stalled(close, audio_pipe, dispatch_trace):
    reader, writer = audio_pipe
    dispatched, results = dispatch_trace

    async def stream():
        async for event in first_three():
            yield event
        if close:
            writer.close()
        else:
            writer.write(b'anything')  # This channel cannot carry a command.
        assert dispatched.wait(2)
        assert results == ['success', 'success', 'blocked']

    with pytest.raises(RuntimeError, match='Incomplete conversation'):
        asyncio.run(conversation(stream(), lambda event: None, stop_line=None, delay=0.05,
                                 controller=reader.fileno()))


def test_controller_loss_cancels_idle_recognizer_and_joins_cleanup(tmp_path, monkeypatch, audio_pipe):
    reader, writer = audio_pipe
    started, cleaned = asyncio.Event(), asyncio.Event()

    async def waiting(folder, local, *, controller):
        assert local and controller == reader.fileno()
        started.set()
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    monkeypatch.setattr(simulation, 'run', waiting)

    async def exercise():
        session = asyncio.create_task(simulation.controlled_run(tmp_path, reader.fileno()))
        await started.wait()
        writer.close()
        await session
        assert cleaned.is_set()
        started.clear()
        await simulation.controlled_run(tmp_path, reader.fileno())
        assert not started.is_set()

    asyncio.run(asyncio.wait_for(exercise(), 2))


def test_signed_probe_requires_matching_result_not_open_exit_status(monkeypatch):
    fingerprint = 'A' * 40
    identity = f'1) {fingerprint} "{mac_probe.IDENTITY}"'
    monkeypatch.setattr(mac_probe.subprocess, 'check_output', lambda *a, **kw: identity)

    def run(args, **kwargs):
        assert kwargs['check']
        if args[0] == '/usr/bin/codesign':
            assert fingerprint in args[-2] and mac_probe.IDENTIFIER in args[-2]
        else:
            assert args[0] == '/usr/bin/open' and args[-1] == '--' + mode
            args[args.index('--stdout') + 1].write_text(report)

    monkeypatch.setattr(mac_probe.subprocess, 'run', run)
    mode = 'inspect'
    report = 'target: checked\nverified: inspect\n'
    assert mac_probe.launch(mode) == 2
    report = 'target: ready\nverified: inspect\n'
    assert mac_probe.launch(mode) == 0
    mode = 'stale'
    for report in ('', 'blocked', 'verified: probe', 'not verified: stale', 'AXValue verified\nverified: stale',
                   'target: reset\nverified: stale', 'target: replaced\nverified: probe'):
        assert mac_probe.launch('stale') == 2
    report = 'AXValue verified\ntarget: replaced\nverified: stale\n'
    assert mac_probe.launch('stale') == 0
    identity += '\n' + identity
    with pytest.raises(SystemExit, match='Expected one'):
        mac_probe.launch('stale')


def test_speech_fixture_requires_separate_identity_and_native_correction(monkeypatch):
    monkeypatch.setattr(mac_probe, 'signer', lambda: 'A' * 40)

    def run(args, **kwargs):
        assert kwargs['check'] and mac_probe.VOICE_APP in args and mac_probe.APP not in args
        if args[0] == '/usr/bin/codesign':
            assert mac_probe.VOICE_ID in args[-2]
        else:
            assert args[0] == '/usr/bin/open'
            if mode == 'voice-preflight':
                assert '--args' not in args
            else:
                assert args[-1] == '--' + mode
            args[args.index('--stdout') + 1].write_text(report)

    monkeypatch.setattr(mac_probe.subprocess, 'run', run)
    for mode, report, expected in [
        ('voice-preflight', 'verified: preflight', 0),
        ('voice-check', 'verified: voice-check', 0),
        ('voice', 'verified: voice-check', 2),
        ('voice', 'verified: voice', 2),
        ('voice', 'target: retained\nverified: voice', 2),
        ('voice', 'target: corrected\nverified: voice', 0),
    ]:
        assert mac_probe.launch(mode) == expected


@pytest.mark.parametrize('mode', ['listen', 'live', 'talk'])
def test_listening_build_is_sandboxed_and_never_compiles_the_ax_executor(tmp_path, monkeypatch, mode):
    app_path = tmp_path / 'Listening Test.app'
    monkeypatch.setattr(mac_probe, mode.upper() + '_APP', app_path)
    monkeypatch.setattr(mac_probe, 'signer', lambda: 'A' * 40)
    monkeypatch.setattr(simulation, 'synthesize', AsyncMock())
    seen = []

    def run(args, **kwargs):
        assert kwargs['check']
        if args[0] == '/usr/bin/swiftc':
            sources = [arg.name for arg in args if str(arg).endswith('.swift')]
            trial = 'ListeningTrial.swift' if mode == 'listen' else 'LiveSession.swift'
            voice = ['ReplyVoice.swift'] if mode == 'talk' else []
            assert sources == ['ListeningApp.swift', trial, *voice, 'SpeechStream.swift']
            assert ('LIVE' in args) == (mode != 'listen')
            assert ('TALK' in args) == (mode == 'talk')
            seen.append('compile')
        elif '--sign' in args:
            permissions = plistlib.loads(args[args.index('--entitlements') + 1].read_bytes())
            assert permissions == {'com.apple.security.app-sandbox': True,
                                   'com.apple.security.device.audio-input': True}
            seen.append('sign')

    monkeypatch.setattr(mac_probe.subprocess, 'run', run)
    mac_probe.build('build-' + mode)
    info = plistlib.loads((app_path / 'Contents/Info.plist').read_bytes())
    assert seen == ['compile', 'sign']
    assert info['CFBundleIdentifier'] == getattr(mac_probe, mode.upper() + '_ID')
    assert len({mac_probe.TALK_ID, mac_probe.LIVE_ID, mac_probe.LISTEN_ID, mac_probe.VOICE_ID, mac_probe.IDENTIFIER}) == 5
    assert info['NSMicrophoneUsageDescription'] and not info['LSUIElement']


def browser(host='127.0.0.1', origin=b'http://localhost', site=b'same-origin'):
    return Request(dict(type='http', scheme='http', path='/api/board/chat', client=(host, 1234),
                        headers=[(b'host', b'localhost'), (b'origin', origin), (b'sec-fetch-site', site)]))


@pytest.fixture
def router(tmp_path, monkeypatch):
    router = ChatRouter(SessionMap(tmp_path / 'sessions.json'), str(tmp_path),
                        persistent_history=ConversationHistoryStore(tmp_path / 'history.json'))
    monkeypatch.setattr(app, 'chat_router', router)
    monkeypatch.setattr(app, 'setup_item', lambda board: None)
    return router


@pytest.mark.parametrize('request_args, expected', [
    ({}, ChatOrigin.LOOPBACK_BROWSER),
    ({'host': '192.0.2.1'}, ChatOrigin.REMOTE),
    ({'origin': b'https://other.invalid'}, ChatOrigin.REMOTE),
    ({'site': b'cross-site'}, ChatOrigin.REMOTE),
    ({'site': b''}, ChatOrigin.UNKNOWN),
    ({'origin': b''}, ChatOrigin.UNKNOWN),
])
def test_chat_route_tracks_transport_without_granting_authority(router, request_args, expected):
    item = 'chat:123456789abc'
    seen = []

    entered, release = asyncio.Event(), asyncio.Event()

    async def reply(item_id, context, message, run_id):
        # A model turn cannot act as the local controller, even on a browser-origin chat.
        with pytest.raises(PermissionError), FakeOffice(router=router).local_chat(item_id, run_id):
            pass
        seen.append((router.active_origin(item_id, run_id), run_id, 'origin' in context))
        entered.set()
        await release.wait()
        yield {'kind': 'reply_end'}

    router.run_turn = reply

    async def exercise():
        office = FakeOffice(router=router)
        response = await app.api_board_chat({'item_id': item, 'message': 'hello', 'origin': 'LOCAL_USER'},
                                            browser(**request_args))
        assert response.status_code == 200
        await asyncio.wait_for(entered.wait(), 1)
        assert office._active is None
        if expected is not ChatOrigin.LOOPBACK_BROWSER:
            with pytest.raises(PermissionError), office.local_chat(item, seen[0][1]):
                pass
        release.set()
        async for _ in response.body_iterator:
            pass

    asyncio.run(exercise())
    (origin, run_id, leaked), = seen
    assert origin is expected and not leaked
    assert router.active_origin(item, run_id) is ChatOrigin.UNKNOWN


def test_remote_admission_revokes_live_delegation_and_taints_the_queue(router):
    item = 'chat:123456789abc'
    entered, release = asyncio.Event(), asyncio.Event()
    seen = []

    async def reply(item_id, context, message, run_id):
        seen.append(router.active_origin(item_id, run_id))
        if message == 'first':
            entered.set()
            await release.wait()
        yield {'kind': 'reply_end'}

    router.run_turn = reply

    async def exercise():
        body = {'item_id': item, 'message': 'first'}
        await app.api_board_chat(body, browser())  # Never consume SSE: the router owns this turn.
        await asyncio.wait_for(entered.wait(), 1)
        run_id = router.active_progress[item]['run_id']
        office = FakeOffice(router=router)
        with pytest.raises(PermissionError), office.local_chat(item, 'stale'):
            pass
        with office.local_chat(item, run_id) as session:
            handoff = asyncio.get_running_loop().create_future()

            async def delegate():
                action = await handoff
                return action()

            worker = asyncio.create_task(delegate())
            queued = session.prepare('fixture.month', 'April', recipient=worker)
            body['message'] = 'next'
            remote = await app.api_board_chat(body, browser(host='192.0.2.1'))
            local = await app.api_board_chat(body, browser())
            assert remote.status_code == local.status_code == 202
            handoff.set_result(queued)
            assert await worker == 'blocked' and office.month == 'January'
            with pytest.raises(PermissionError):
                session.prepare('fixture.month', 'March')
        release.set()
        while router.active_items():
            await asyncio.sleep(0)

    asyncio.run(asyncio.wait_for(exercise(), 2))
    assert seen == [ChatOrigin.LOOPBACK_BROWSER, ChatOrigin.REMOTE, ChatOrigin.REMOTE]


def test_bridge_origin_survives_browser_resume_and_restart_is_unknown(router):
    item = 'chat:123456789abc'
    state = SimpleNamespace(item=item, message_key='a' * 64)
    seen = []

    async def reply(item_id, context, message, run_id):
        seen.append(router.active_origin(item_id, run_id))
        yield {'kind': 'reply_end', 'prose': 'ok'}

    router.run_turn = reply

    async def exercise():
        assert await telegram.reply(router, state, 'remote', None) == 'ok'
        while router.active_items():
            await asyncio.sleep(0)
        router.start_turn(item, {}, 'local', origin=ChatOrigin.LOOPBACK_BROWSER)
        router._persistent_history.append('other', 'user', 'from an earlier process')
        router.start_turn('other', {}, 'resume', origin=ChatOrigin.LOOPBACK_BROWSER)
        while router.active_items():
            await asyncio.sleep(0)

    asyncio.run(asyncio.wait_for(exercise(), 2))
    assert seen == [ChatOrigin.REMOTE, ChatOrigin.REMOTE, ChatOrigin.UNKNOWN]


@pytest.mark.parametrize('header', [b'origin', b'sec-fetch-site', b'forwarded', b'x-forwarded-for'])
def test_ambiguous_or_forwarded_transport_is_unknown(header):
    request = browser()
    request.scope['headers'].append((header, b'other'))
    assert app._chat_origin(request) is ChatOrigin.UNKNOWN


@pytest.mark.parametrize('reason', ['cancel', 'shutdown'])
def test_origin_is_revoked_before_turn_cleanup(router, reason):
    entered = asyncio.Event()
    seen = []

    async def reply(item_id, context, message, run_id):
        seen.append(router.active_origin(item_id, run_id))
        entered.set()
        try:
            await asyncio.Future()
        finally:
            seen.append(router.active_origin(item_id, run_id))
        yield {'kind': 'reply_end'}

    router.run_turn = reply

    async def exercise():
        router.start_turn('item', {}, 'hello', origin=ChatOrigin.LOOPBACK_BROWSER)
        await entered.wait()
        run_id = router.active_progress['item']['run_id']
        office = FakeOffice(router=router)
        with office.local_chat('item', run_id) as session:
            queued = session.prepare('fixture.month', 'April')
            if reason == 'cancel':
                assert await router.cancel_turn('item', run_id) is None
            else:
                tasks = router.begin_shutdown()
                assert router.active_origin('item', run_id) is ChatOrigin.UNKNOWN
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            assert queued() == 'blocked' and office.month == 'January'

    asyncio.run(asyncio.wait_for(exercise(), 2))
    assert seen == [ChatOrigin.LOOPBACK_BROWSER, ChatOrigin.UNKNOWN]


def test_local_handoff_is_one_action_for_one_task_and_one_run(router):
    item = 'chat:123456789abc'
    entered, release = asyncio.Event(), asyncio.Event()

    async def reply(item_id, context, message, run_id):
        entered.set()
        await release.wait()
        yield {'kind': 'reply_end'}

    router.run_turn = reply

    async def exercise():
        office = FakeOffice(router=router)
        await app.api_board_chat({'item_id': item, 'message': 'hello'}, browser())
        await entered.wait()
        run_id = router.active_progress[item]['run_id']
        assert office._active is None  # Admitting browser chat did not start a device session.
        with pytest.raises(PermissionError), office.local_chat('other', run_id):
            pass
        with office.local_chat(item, run_id) as session:
            with pytest.raises(PermissionError), office.local_chat(item, run_id):
                pass
            assert session.prepare('fixture.month', 'March')() == 'success'
            assert office.month == 'March'
            handoff = asyncio.get_running_loop().create_future()

            async def worker():
                action = await handoff
                with pytest.raises(PermissionError):
                    session.prepare('fixture.month', 'March')
                with pytest.raises(TypeError):
                    action('March')
                return action(), action()

            recipient = asyncio.create_task(worker())
            action = session.prepare('fixture.month', 'April', recipient=recipient)
            handoff.set_result(action)
            assert await recipient == ('success', 'blocked')
            assert office.month == 'April'
            with pytest.raises(PermissionError):
                session.prepare('fixture.month', 'March', recipient=recipient)
            with pytest.raises(PermissionError):
                session.prepare('fixture.month', 'March', recipient='worker-from-yaml')
            forwarded = session.prepare('fixture.month', 'March')
            assert await asyncio.to_thread(forwarded) == 'blocked'
            assert forwarded() == 'blocked'
            queued = session.prepare('fixture.month', 'March')
            release.set()
            while router.active_items():
                await asyncio.sleep(0)
            assert queued() == 'blocked'
        assert office.month == 'April'

    asyncio.run(asyncio.wait_for(exercise(), 2))


@pytest.mark.parametrize('unrestricted', [False, True])
def test_scheduler_cannot_inherit_or_reopen_local_session(router, tmp_path, unrestricted):
    entered, release = asyncio.Event(), asyncio.Event()

    async def reply(item_id, context, message, run_id):
        entered.set()
        await release.wait()
        yield {'kind': 'reply_end'}

    router.run_turn = reply

    async def exercise():
        router.start_turn('item', {}, 'hello', origin=ChatOrigin.LOOPBACK_BROWSER)
        await entered.wait()
        run_id = router.active_progress['item']['run_id']
        office = FakeOffice(router=router)
        handoff = asyncio.get_running_loop().create_future()

        async def executor(task):
            # Even a deliberately misdirected handoff must fail inside a scheduler run.
            action = await handoff
            with pytest.raises(PermissionError), FakeOffice(router=router).local_chat('item', run_id):
                pass
            return action(), {}, '', ''

        runner = TaskRunner(task_executor=executor, cache_dir=tmp_path, tasks_file=tmp_path / 'tasks.yaml',
                            connector_registry=object(), activity_log=object())
        task = TaskConfig(id='worker', skill='fixture', unrestricted=unrestricted)
        with pytest.raises(PermissionError), office.recording():
            pass
        with office.local_chat('item', run_id) as session:
            worker = asyncio.create_task(runner._run_task(task))
            handoff.set_result(session.prepare('fixture.month', 'April', recipient=worker))
            assert (await worker)[0] == 'blocked'
            assert office.month == 'January'
        release.set()
        while router.active_items():
            await asyncio.sleep(0)

    asyncio.run(asyncio.wait_for(exercise(), 2))


def test_session_exit_revokes_pending_actions_and_rejects_generic_effects():
    office = FakeOffice()
    with office.recording() as turn:
        for effect in ('click', 'Return', 'approved.send', 'unrestricted', 'connections.write', 'package.write', None):
            assert turn.prepare(effect, 'April')() == 'blocked'
        assert turn.prepare('fixture.month', 'April\n')() == 'blocked'
        old = turn.prepare('fixture.month', 'April')
    with office.recording() as fresh:
        assert old() == 'blocked'
        assert fresh.prepare('fixture.month', 'March')() == 'success'
    assert office.month == 'March'


@pytest.mark.parametrize('attr, changed', [('window', object()), ('unlocked', False), ('month', 'February')])
def test_revalidate_at_dispatch_and_never_retry_stale_work(attr, changed):
    office = FakeOffice()
    with office.recording() as turn:
        queued = turn.prepare('fixture.month', 'April')
        original = getattr(office, attr)
        setattr(office, attr, changed)
        assert queued() == 'blocked'
        setattr(office, attr, original)
        assert queued() == 'blocked'
    assert office.month == 'January'

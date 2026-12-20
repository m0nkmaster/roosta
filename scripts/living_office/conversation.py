"""Continuous synthetic speech against a fake executor, never the AX fixture."""
import argparse
import asyncio
import os
import select
import stat
import struct
import sys
import tempfile
import time
import wave
from concurrent.futures import Future
from pathlib import Path
from threading import Timer

from .authority import FakeOffice

PHRASES = ('Change Month to March.', 'Actually, call it April.', 'Change it back to March.', 'Stop.')


async def reap(process):
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()


async def synthesize(folder, phrases=PHRASES, *, quiet_ms=2500):
    recording = folder / 'conversation.wav'
    durations = []
    with wave.open(str(recording), 'wb') as output:
        output.setparams((1, 2, 16000, 0, 'NONE', ''))
        pauses = [quiet_ms] * len(phrases) if isinstance(quiet_ms, int) else quiet_ms
        for phrase, pause in zip(phrases, pauses, strict=True):
            clip = folder / 'phrase.wav'
            process = await asyncio.create_subprocess_exec(
                '/usr/bin/say', '-o', clip, '--data-format=LEI16@16000', phrase, stdin=asyncio.subprocess.DEVNULL)
            try:
                if await process.wait():
                    raise RuntimeError('Could not generate test audio')
            finally:
                await reap(process)
            with wave.open(str(clip), 'rb') as audio:
                if (audio.getframerate(), audio.getsampwidth(), audio.getnchannels()) != (16000, 2, 1):
                    raise ValueError('Expected 16 kHz mono PCM16')
                data = audio.readframes(audio.getnframes())
                if not data or len(data) != audio.getnframes() * 2:
                    raise ValueError('Empty or incomplete fixture audio')
                output.writeframes(data)
                output.writeframes(bytes(32 * pause))  # 16 kHz PCM16 silence, no split markers.
                durations.append(audio.getnframes() / 16000)
            clip.unlink()
    return recording, durations


async def scripted(durations):
    for phrase, duration in zip(PHRASES, durations, strict=True):
        yield 'onset'
        await asyncio.sleep(duration)
        yield 'final ' + phrase
        await asyncio.sleep(1)


async def recognize(recording, writer, *, preview=False):
    source = Path(__file__).parent
    binary = recording.parent / 'transcribe'
    compiler = await asyncio.create_subprocess_exec(
        '/usr/bin/swiftc', source / 'SpeechStream.swift', source / 'transcribe.swift', '-o', binary,
        stdin=asyncio.subprocess.DEVNULL)
    try:
        if await compiler.wait():
            raise RuntimeError('Could not build local transcriber')
    finally:
        await reap(compiler)
    process = await asyncio.create_subprocess_exec(
        binary, recording,
        str(writer.fileno()), *(['--preview'] if preview else []), pass_fds=(writer.fileno(),), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE)
    writer.close()  # EOF must veto work if the recognizer dies.
    try:
        async for line in process.stdout:
            yield line.decode().rstrip()
        if await process.wait():
            raise RuntimeError('Local transcription unavailable or failed')
    finally:
        await reap(process)


class AudioGuard:
    """Veto work on unacknowledged sound, lost audio or a broken frame stream."""
    FRAME = struct.Struct('>BQ')  # Onset bit, CLOCK_MONOTONIC nanoseconds at the producer.
    MAX_GAP_NS = 250_000_000

    def __init__(self, reader):
        self.reader = reader
        os.set_blocking(reader.fileno(), False)
        self.last = None
        self.onsets = 0
        self.failed = False

    def _fresh(self):
        # Bound the drain so a faulty producer can't hold the executor lock indefinitely.
        for _ in range(1024):
            data = self.reader.read(self.FRAME.size)
            if data is None:  # Open pipe, no further frames waiting.
                now = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
                return self.last is not None and 0 <= now - self.last < self.MAX_GAP_NS
            if len(data) != self.FRAME.size:  # EOF or incomplete record.
                return False
            onset, stamp = self.FRAME.unpack(data)
            if onset > 1 or (self.last is not None and not 0 < stamp - self.last < self.MAX_GAP_NS):
                return False
            self.last = stamp
            self.onsets += onset
        return False

    def interrupted(self):
        if not self.failed:
            try:
                self.failed = not self._fresh()
            except OSError:
                self.failed = True
        return self.failed or self.onsets > 0

    def acknowledge(self):
        if not self.interrupted() or self.failed:
            raise RuntimeError('Stale audio or missing interrupt signal')
        self.onsets -= 1


def controller_stopped(controller):
    # The desktop never sends instructions. Any input or EOF means stop, even during a planner stall.
    return controller is not None and bool(select.select([controller], [], [], 0)[0])


async def conversation(events, emit, *, stop_line, delay=2.0, stall=False, controller=None):
    guard = AudioGuard(stop_line) if stop_line is not None else None
    office = FakeOffice(lambda: controller_stopped(controller) or (guard and guard.interrupted()))
    started = time.monotonic()
    dispatch = Future()
    timer = None
    listening = False
    index = 0

    def execute(action):
        try:
            result = action()
        except Exception as error:
            dispatch.set_exception(error)
            return
        dispatch.set_result(result)
        print(f'{time.monotonic() - started:.3f}s dispatch: {result}', file=sys.stderr)

    try:
        with office.recording() as turn:
            async for event in events:
                now = time.monotonic()
                print(f'{now - started:.3f}s {event}', file=sys.stderr)
                if event == 'onset':
                    if timer is not None:
                        office.stop()  # Interrupt before waiting for any words.
                        if office.month != 'April':
                            raise RuntimeError('Interruption missed the dispatch deadline')
                        emit('interrupted')
                    if listening or index >= len(PHRASES):
                        raise RuntimeError('Unexpected audio onset')
                    if guard:
                        guard.acknowledge()
                    listening = True
                    continue
                if not listening or event.casefold().rstrip('.') != 'final ' + PHRASES[index].casefold().rstrip('.'):
                    raise RuntimeError('Unexpected transcript; no fixture action')
                listening = False
                if index == 3:
                    if await asyncio.shield(asyncio.wrap_future(dispatch)) != 'blocked' or office.month != 'April':
                        raise RuntimeError('Late input after stop')
                    emit('stopped')
                else:
                    month = ('March', 'April', 'March')[index]
                    queued = turn.prepare('fixture.month', month)
                    if index == 2:
                        timer = Timer(delay, execute, args=(queued,))
                        timer.start()
                        emit('pending')
                        if stall:
                            time.sleep(delay + 0.5)  # Deliberately block the planner, not the executor.
                            if not dispatch.done() or dispatch.result() != 'blocked':
                                raise RuntimeError('Dispatch was not independently blocked during stall')
                    else:
                        if queued() != 'success' or office.month != month:
                            raise RuntimeError('Fixture read-back failed')
                        emit(month)
                index += 1
            if index != len(PHRASES):
                raise RuntimeError('Incomplete conversation')
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()


async def run(folder, local, stall=False, controller=None):
    def emit(event):
        print(event, flush=True)

    emit('idle')
    recording, durations = await synthesize(folder)
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, 'rb', buffering=0) as reader, os.fdopen(write_fd, 'wb', buffering=0) as writer:
        events = recognize(recording, writer) if local else scripted(durations)
        emit('local-audio' if local else 'test-audio')
        try:
            proof = conversation(events, emit, stop_line=reader if local else None, stall=stall, controller=controller)
            await asyncio.wait_for(proof, timeout=40)
        finally:
            await events.aclose()
            emit('idle')


async def controlled_run(folder, controller):
    mode = os.fstat(controller).st_mode
    if not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
        raise ValueError('Expected a private stop pipe')
    if controller_stopped(controller):
        return
    loop = asyncio.get_running_loop()
    session = asyncio.create_task(run(folder, True, controller=controller))

    def stop():
        loop.remove_reader(controller)
        session.cancel()

    loop.add_reader(controller, stop)
    try:
        await session
    except asyncio.CancelledError:
        if not controller_stopped(controller):
            raise
    finally:
        loop.remove_reader(controller)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--local', action='store_true', help='Require installed macOS SpeechTranscriber')
    parser.add_argument('--stall', action='store_true', help='Freeze the planner during the pending repeat')
    parser.add_argument('--controlled', action='store_true', help='Desktop test: stop on stdin closure')
    args = parser.parse_args()
    if args.controlled and (not args.local or args.stall):
        parser.error('--controlled requires --local without --stall')
    if args.stall and not args.local:
        parser.error('--stall requires --local')
    with tempfile.TemporaryDirectory() as folder:
        if args.controlled:
            asyncio.run(controlled_run(Path(folder), sys.stdin.fileno()))
        else:
            asyncio.run(run(Path(folder), args.local, args.stall))

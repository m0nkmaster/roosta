"""Single-session Mac conversation proof. Generated audio unless explicitly opted in."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx

from . import mac_probe, reasoning
from .conversation import reap

PHRASES = ('Please remember that my picnic is by the lake.',
           'Actually please move my picnic to the garden instead.',
           'Tell me a story about a castle.', 'Where was my picnic originally going to be?', 'Stop.')
SYSTEM = ('You are Roosta, a conversational assistant. Reply naturally in one short sentence. '
          'Confirm specific details of plans and corrections. Remember earlier suggestions. You have no tools or device access. '
          'Never claim to perform actions.')


async def require_offline(client):
    status = (await client.get('/api/status')).raise_for_status().json()
    if status['cloud']['disabled'] is not True:
        raise ValueError('Cloud features must be disabled')


def owns_listener(pid, port):
    # A free port chosen before spawn isn't a reservation or proof of identity.
    result = subprocess.run(['/usr/sbin/lsof', '-nP', '-a', '-p', str(pid), f'-iTCP@127.0.0.1:{port}',
                             '-sTCP:LISTEN', '-Fp'], capture_output=True, timeout=2)
    return result.returncode == 0 and f'p{pid}'.encode() in result.stdout.splitlines()


@asynccontextmanager
async def offline_model(model):
    supervisor = await asyncio.create_subprocess_exec(
        sys.executable, '-I', Path(__file__).with_name('offline.py'), start_new_session=True,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)

    async def watch():
        await supervisor.wait()
        raise RuntimeError('Offline service exited')

    try:
        async with asyncio.TaskGroup() as group:
            watcher = group.create_task(watch())
            pid, port = map(int, (await asyncio.wait_for(supervisor.stdout.readline(), 10)).split())
            async with asyncio.timeout(10):
                while not await asyncio.to_thread(owns_listener, pid, port):
                    await asyncio.sleep(0.1)
            async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=100) as client:
                await require_offline(client)
                print('Cloud disabled · loading temporary local model…', flush=True)
                await reasoning.prepare(client, model)

                async def ask(messages):
                    if not await asyncio.to_thread(owns_listener, pid, port):
                        raise RuntimeError('Lost offline service')
                    await require_offline(client)
                    return await reasoning.answer(client, model, messages, tokens=128)

                yield ask
            watcher.cancel()
    finally:
        supervisor.stdin.close()
        await supervisor.wait()


async def session(reader, writer, ask):
    history = [{'role': 'system', 'content': SYSTEM}]
    turn = 0
    pending = None
    interrupted = []

    async def send(number, value):
        writer.write(json.dumps([number, value], ensure_ascii=False).encode() + b'\n')
        await writer.drain()

    async def heartbeat():
        while True:
            await send(0, str(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
            await asyncio.sleep(0.2)

    async def infer(number, question):
        started = time.monotonic()
        reply = await ask([*history, question])
        if asyncio.current_task().cancelling():
            return
        if not 0 < len(reply.encode()) <= 2048:
            raise ValueError('Invalid reply length')
        print(f'inference {number}: {time.monotonic() - started:.3f}s', flush=True)
        await send(number, reply)
        return question, {'role': 'assistant', 'content': reply}

    async with asyncio.TaskGroup() as group:
        pulse = group.create_task(heartbeat())
        while line := await reader.readline():
            event, number, text = json.loads(line)
            if event == 'ask' and pending is None and number == turn + 1 and 0 < len(text.encode()) <= 2048:
                turn = number
                pending = group.create_task(infer(turn, {'role': 'user', 'content': text}))
            elif event == 'cancel' and pending is not None and number == turn:
                pending.cancel()
                interrupted.append(turn)
                pending = None
            elif event == 'shown' and pending is not None and number == turn and pending.done():
                history.extend(pending.result())
                pending = None
            elif event == 'stop' and number == turn:
                if pending is not None:
                    pending.cancel()
                pulse.cancel()
                return history, interrupted
            else:
                raise ValueError('Invalid session event')
        raise RuntimeError('Capture ended without Stop')


def verify_bundle(speak):
    app, identifier = ((mac_probe.TALK_APP, mac_probe.TALK_ID) if speak
                       else (mac_probe.LIVE_APP, mac_probe.LIVE_ID))
    requirement = f'=identifier "{identifier}" and certificate leaf = H"{mac_probe.signer()}"'
    subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '-R', requirement, app], check=True)
    return app / 'Contents/MacOS/fixture'


async def run(model, microphone, speak):
    binary = verify_bundle(speak)
    async with offline_model(model) as ask:
        print('Local model ready', flush=True)
        parent, child = socket.socketpair()
        with parent, child:
            mode = '--microphone' if microphone else '--generated'
            process = await asyncio.create_subprocess_exec(binary, mode, model, stdin=child)
            child.close()
            try:
                reader, writer = await asyncio.open_connection(sock=parent, limit=16384)
                try:
                    history, cancelled = await session(reader, writer, ask)
                finally:
                    writer.close()
                code = await asyncio.wait_for(process.wait(), 3)
                if code and not (microphone and 20 <= code <= 24):
                    raise RuntimeError('Capture failed')
            finally:
                await reap(process)
    if code:
        subprocess.run([binary, '--audio-error', str(code)], check=True)
        raise RuntimeError('Microphone input failed')
    if not microphone:
        replies = [item['content'].casefold() for item in history[2::2]]
        if cancelled != [3] or len(replies) != 3 or not all(
                word in reply for word, reply in zip(('lake', 'garden', 'lake'), replies, strict=True)):
            raise RuntimeError('Generated acceptance failed')
        print('verified: correction, pending reply revoked, original recalled, spoken Stop')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True)
    parser.add_argument('--microphone', action='store_true')
    parser.add_argument('--speak', action='store_true',
                        help='Use the separate Talk Test: muted for generated input, headphones for live replies')
    parser.add_argument('--trust-local-retention', action='store_true',
                        help='I reviewed and trust the temporary Ollama service with speech text')
    args = parser.parse_args()
    if args.microphone and not args.trust_local_retention:
        parser.error('Review local model service retention before using microphone text')
    try:
        asyncio.run(run(args.model, args.microphone, args.speak))
    except Exception:
        # Never include decoder, protocol or HTTP exception bodies in a live report.
        raise SystemExit('Blocked: check signed helper, offline model, session health and acceptance') from None

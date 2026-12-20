"""Generated speech → on-device recognition → tool-free local reasoning. No microphone or executor."""
import argparse
import asyncio
import os
import tempfile
import time
from pathlib import Path

import httpx

from roosta import ai_connections
from .conversation import AudioGuard, recognize, synthesize


QUESTIONS = ('Let us plan the picnic for March.', 'Actually, make that two months later.',
             'Which month did I originally suggest?', 'Stop.')
SYSTEM = ('You are Roosta in a spoken planning conversation. Answer each turn with just the English '
          'month name that answers the question or reflects the updated plan. You cannot take actions.')


async def prepare(client, model):
    ai_connections.runtime('ollama', model)
    info = (await client.post('/api/show', json={'model': model})).raise_for_status().json()
    if (info.get('remote_host') or info.get('remote_model') or info.get('details', {}).get('format') != 'gguf'
            or 'cloud' in model.lower()):
        raise ValueError('Expected an installed local GGUF model')
    # Warm the model before starting continuous audio. No pull, account lookup or provider fallback.
    (await client.post('/api/chat', json={'model': model, 'messages': [], 'stream': False})).raise_for_status()


async def answer(client, model, messages, *, tokens=16):
    response = await client.post('/api/chat', json={
        'model': model, 'messages': messages, 'stream': False, 'think': False,
        'options': {'temperature': 0, 'num_predict': tokens},
    })
    data = response.raise_for_status().json()
    reply = data['message']
    if (data.get('model') != model or data.get('done_reason') != 'stop' or reply.get('role') != 'assistant'
            or reply.get('tool_calls') or not reply.get('content', '').strip()):
        raise ValueError('Expected a completed text reply from the selected model')
    return reply['content'].strip()


async def converse(events, guard, ask):
    history = [{'role': 'system', 'content': SYSTEM}]
    pending = draft = None
    partial = candidate = ''
    listening = False

    async def discard(task):
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def respond(text, preview, final_at):
        question = {'role': 'user', 'content': text}
        reply = await preview if preview is not None else await ask([*history, question])
        if guard.interrupted() or asyncio.current_task().cancelling():
            return
        history.extend([question, {'role': 'assistant', 'content': reply}])
        source = 'matched draft' if preview is not None else 'fresh'
        print(f'reply {len(history) // 2}: {time.monotonic() - final_at:.3f}s after final ({source})', flush=True)

    try:
        async for event in events:
            if event == 'onset' and not listening:
                if pending is not None:
                    await discard(pending)
                    await discard(draft)  # The reply task might not have started awaiting its draft.
                    draft = None
                    if not pending.cancelled():
                        pending.result()
                    pending = None
                guard.acknowledge()
                listening = True
                partial = candidate = ''
                continue
            if listening and event.startswith('partial '):
                partial = event[8:].strip().removesuffix('.')
                continue
            if event == 'quiet':
                # Silence may precede the first onset or follow an already-final result.
                if not listening or not partial or partial.casefold().rstrip('!') == 'stop':
                    continue
                if draft is None and not guard.interrupted():
                    candidate = partial
                    draft = asyncio.create_task(ask([*history, {'role': 'user', 'content': candidate}]))
                continue
            if not listening or not event.startswith('final ') or not event[6:].strip():
                raise RuntimeError('Ambiguous speech boundary')
            listening = False
            final_at = time.monotonic()
            text = event[6:].strip()
            if text.casefold().rstrip('.!') == 'stop':
                return [message['content'] for message in history if message['role'] == 'assistant']
            if draft is not None and candidate != text.removesuffix('.'):
                await discard(draft)
                draft = None
            if guard.interrupted():
                raise RuntimeError('Stale audio at recognition')
            pending = asyncio.create_task(respond(text, draft, final_at))
        raise RuntimeError('Missing spoken Stop')
    finally:
        await discard(pending)
        await discard(draft)


async def run(model, preview):
    print(f'Generated audio · Apple en_GB · Ollama {model} · no tools', flush=True)
    async with httpx.AsyncClient(base_url='http://127.0.0.1:11434', trust_env=False, timeout=60) as client:
        start = time.monotonic()
        await prepare(client, model)
        print(f'model ready: {time.monotonic() - start:.3f}s', flush=True)
        with tempfile.TemporaryDirectory() as folder:
            recording, _ = await asyncio.wait_for(synthesize(Path(folder), QUESTIONS, quiet_ms=4500), timeout=45)
            print('generated recording ready', flush=True)
            read_fd, write_fd = os.pipe()
            with os.fdopen(read_fd, 'rb', buffering=0) as reader, os.fdopen(write_fd, 'wb', buffering=0) as writer:
                events = recognize(recording, writer, preview=preview)
                try:
                    proof = converse(events, AudioGuard(reader), lambda messages: answer(client, model, messages))
                    replies = await asyncio.wait_for(proof, timeout=60)
                finally:
                    await events.aclose()
    if [reply.lower().rstrip('.') for reply in replies] != ['march', 'may', 'march']:
        raise RuntimeError('Expected original month, corrected month and recall of original')
    print('verified: correction, recall, spoken Stop')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True)
    parser.add_argument('--preview', action='store_true', help='Try one uncommitted local draft during quiet')
    args = parser.parse_args()
    asyncio.run(run(args.model, args.preview))

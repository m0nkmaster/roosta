"""Compare Apple Speech endpoints, including a pause before a correction. No microphone."""
import asyncio
import re
import subprocess
import tempfile
from pathlib import Path

from .conversation import synthesize


def assess(trace):
    events = [line.split(maxsplit=1)[1].partition(' ') for line in trace.splitlines()]
    words = [word for kind, _, text in events if kind == 'final' for word in re.findall('[a-z]+', text.lower())]
    expected = 'set the month to march actually call it april change it back to march no leave it as april stop'
    if words != expected.split():
        return 'reject: incomplete or changed words'
    if [kind for kind, _, _ in events] != ['onset', 'last', 'final'] * 5:
        return 'reject: overlapping or unmatched segments'
    return 'words and segment order intact; a pause still splits the correction'


async def run(folder):
    source = Path(__file__).parent
    check = folder / 'check-latency'
    subprocess.run(['/usr/bin/swiftc', '-warnings-as-errors', source / 'SpeechStream.swift',
                    source / 'check_latency.swift', '-o', check], check=True, timeout=45)
    recording, _ = await synthesize(folder, ('Set the month to March.', 'Actually, call it April.',
        'Change it back to March [[slnc 900]] no, leave it as April.', 'Stop.'), quiet_ms=3500)
    for threshold in (0, 600):
        print(f'Quiet threshold: {threshold} ms' if threshold else 'Default finalisation', flush=True)
        trace = subprocess.check_output([check, recording, str(threshold)], text=True, timeout=40)
        print(trace, end='')
        print(assess(trace))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(run(Path(root)))

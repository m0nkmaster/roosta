"""Build or launch isolated, separately signed macOS development fixtures."""
import argparse
import asyncio
import plistlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / 'dist' / 'Roosta Fixture.app'
IDENTIFIER = 'com.m0nkmaster.roosta.fixture'
VOICE_APP = ROOT / 'dist' / 'Roosta Speech Fixture.app'
VOICE_ID = 'com.m0nkmaster.roosta.speech-fixture'
LISTEN_APP = ROOT / 'dist' / 'Roosta Listening Test.app'
LISTEN_ID = 'com.m0nkmaster.roosta.listening-test'
LIVE_APP = ROOT / 'dist' / 'Roosta Conversation Test.app'
LIVE_ID = 'com.m0nkmaster.roosta.conversation-test'
TALK_APP = ROOT / 'dist' / 'Roosta Talk Test.app'
TALK_ID = 'com.m0nkmaster.roosta.talk-test'
IDENTITY = 'Assistant Local Notifications'


def signer():
    identities = subprocess.check_output(['/usr/bin/security', 'find-identity', '-v', '-p', 'codesigning'], text=True)
    matches = re.findall(rf'\b([0-9A-F]{{40}}) "{re.escape(IDENTITY)}"', identities)
    if len(matches) != 1:
        raise SystemExit('Expected one existing Roosta desktop signing identity')
    return matches[0]


def build(mode):
    talk = mode == 'build-talk'
    live = talk or mode == 'build-live'
    listening = live or mode == 'build-listen'
    voice = mode == 'build-voice'
    app, identifier = {
        'build': (APP, IDENTIFIER), 'build-voice': (VOICE_APP, VOICE_ID),
        'build-listen': (LISTEN_APP, LISTEN_ID), 'build-live': (LIVE_APP, LIVE_ID),
        'build-talk': (TALK_APP, TALK_ID),
    }[mode]
    app.parent.mkdir(exist_ok=True)
    if app.exists():
        raise SystemExit(f'Remove the previous fixture before rebuilding: {app}')
    with tempfile.TemporaryDirectory(dir=app.parent) as folder:
        bundle = Path(folder) / app.name
        contents = bundle / 'Contents'
        binary = contents / 'MacOS' / 'fixture'
        binary.parent.mkdir(parents=True)
        info = {'CFBundleExecutable': binary.name, 'CFBundleIdentifier': identifier,
                'CFBundleName': app.stem, 'CFBundlePackageType': 'APPL',
                'CFBundleVersion': '1', 'LSUIElement': not listening}
        source = Path(__file__).parent
        signing = []
        if listening:
            info['NSMicrophoneUsageDescription'] = 'Listen during a test you start. Speech stays on this Mac.'
            entitlements = Path(folder) / 'listening.plist'
            entitlements.write_bytes(plistlib.dumps({'com.apple.security.app-sandbox': True,
                                                    'com.apple.security.device.audio-input': True}))
            signing = ['--entitlements', entitlements]
            sources = [source / 'ListeningApp.swift']
            if live:
                sources.extend(['-D', 'LIVE', source / 'LiveSession.swift'])
                if talk:
                    sources.extend(['-D', 'TALK', source / 'ReplyVoice.swift'])
            else:
                sources.append(source / 'ListeningTrial.swift')
        else:
            sources = [shutil.copyfile(source / 'fixture.swift', Path(folder) / 'main.swift')]
        (contents / 'Info.plist').write_bytes(plistlib.dumps(info))
        if voice or listening:
            from .conversation import synthesize
            resources = contents / 'Resources'
            resources.mkdir()
            if live:
                from .live import PHRASES
                # Interrupt the third turn during speech rather than during inference.
                pauses = (10500, 10500, 4100, 10500, 5500) if talk else (5500, 5500, 1500, 5500, 5500)
                asyncio.run(synthesize(resources, PHRASES, quiet_ms=pauses))
            else:
                asyncio.run(synthesize(resources))
            sources.append(source / 'SpeechStream.swift')
        if voice:
            sources.extend(['-D', 'VOICE', source / 'SpokenTrial.swift'])
        subprocess.run(['/usr/bin/swiftc', '-warnings-as-errors', *sources, '-o', binary], check=True)
        # Use the existing local desktop signer. Never create a key or fall back to ad-hoc.
        subprocess.run(['/usr/bin/codesign', '--force', '--options', 'runtime', '--timestamp=none',
                        *signing, '--sign', signer(), bundle], check=True)
        subprocess.run(['/usr/bin/codesign', '--verify', '--strict', bundle], check=True)
        bundle.rename(app)
    print(app)


def check_voice_logic():
    source = Path(__file__).parent
    with tempfile.TemporaryDirectory() as folder:
        check = Path(folder) / 'check-speech'
        subprocess.run(['/usr/bin/swiftc', '-warnings-as-errors', source / 'ListeningTrial.swift',
                        source / 'check_listening.swift', '-o', check], check=True)
        subprocess.run([check], check=True, timeout=10)
        subprocess.run(['/usr/bin/swiftc', '-warnings-as-errors', source / 'LiveSession.swift',
                        source / 'check_live.swift', '-o', check], check=True)
        subprocess.run([check, '--generated', 'fake'], check=True, timeout=10)
        subprocess.run(['/usr/bin/swiftc', '-warnings-as-errors', source / 'SpokenTrial.swift',
                        source / 'check_speech.swift', '-o', check], check=True)
        for case in ('ambiguous', 'out-of-order', 'stale', 'quiet', 'interrupt'):
            subprocess.run([check, case], check=True, timeout=10)


def launch(mode):
    voice = mode in ('voice', 'voice-check', 'voice-preflight')
    app, identifier = (VOICE_APP, VOICE_ID) if voice else (APP, IDENTIFIER)
    if mode in ('listen', 'listen-check'):
        app, identifier = LISTEN_APP, LISTEN_ID
    if mode == 'voice-preflight':
        mode = 'preflight'
    subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '-R',
                    f'=identifier "{identifier}" and certificate leaf = H"{signer()}"', app], check=True)
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / 'result'
        output.touch()
        args = [] if mode in ('preflight', 'listen') else ['--args', '--' + mode]
        # open -W does not propagate the app's exit status. Require a final success marker.
        flags = [] if mode == 'listen' else ['-n', '-g']
        subprocess.run(['/usr/bin/open', *flags, '-W', '--stdout', output, app, *args],
                       check=True, timeout=None if mode == 'listen' else 100)
        report = output.read_text()
    print(report, end='')
    evidence = {'check': 'checked', 'inspect': 'ready', 'probe': 'reset', 'cancel': 'retained', 'stale': 'replaced',
                'voice': 'corrected'}
    expected = ['listening ended' if mode == 'listen' else f'verified: {mode}']
    if mode in evidence:
        expected.insert(0, f'target: {evidence[mode]}')
    return 0 if report.splitlines()[-len(expected):] == expected else 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['build', 'preflight', 'check', 'inspect', 'probe', 'cancel', 'stale',
                                         'build-voice', 'voice-preflight', 'voice-check', 'voice', 'check-voice-logic',
                                         'build-talk', 'build-live', 'build-listen', 'listen-check', 'listen'])
    mode = parser.parse_args().mode
    if mode in ('build', 'build-voice', 'build-listen', 'build-live', 'build-talk'):
        build(mode)
    elif mode == 'check-voice-logic':
        check_voice_logic()
    else:
        raise SystemExit(launch(mode))

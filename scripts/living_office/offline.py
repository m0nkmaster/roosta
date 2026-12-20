"""Supervise one disposable macOS Ollama server. Controller EOF ends the entire group."""
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import tempfile
import time

APP = Path('/Applications/Ollama.app')
REQUIREMENT = ('=identifier "com.electron.ollama" and anchor apple generic '
               'and certificate leaf[subject.OU] = "3MU9H2V9Y9"')
# Development-only seatbelt profile. Only the temporary server identity needs writes.
PROFILE = '''(version 1)
(allow default)
(deny network*)
(allow network-outbound (remote ip "localhost:*"))
(allow network-bind network-inbound (local ip "localhost:*"))
(deny file-read* (subpath (param "USERHOME")))
; Ollama resolves the model directory one component at a time.
(allow file-read-metadata (literal (param "USERHOME")) (literal (param "STORE")))
(allow file-read* (subpath (param "MODELS")))
(deny file-write*)
(allow file-write* (literal "/dev/null") (literal (param "KEYDIR"))
                   (literal (param "KEY")) (literal (param "PUB")))'''


def serve(home):
    user = Path.home().resolve()
    models = user / '.ollama/models'
    if models.resolve(strict=True) != models or not models.is_dir():
        raise ValueError('Expected the local Ollama models directory')
    keydir = home / '.ollama'
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    address = f'127.0.0.1:{port}'
    env = {'HOME': str(home), 'TMPDIR': str(home), 'PATH': '/usr/bin:/bin', 'OLLAMA_HOST': address,
           'OLLAMA_MODELS': str(models), 'OLLAMA_NOPRUNE': '1', 'OLLAMA_NO_CLOUD': '1'}
    args = ['/usr/bin/sandbox-exec', '-D', f'USERHOME={user}', '-D', f'STORE={models.parent}',
            '-D', f'MODELS={models}',
            '-D', f'KEYDIR={keydir}', '-D', f'KEY={keydir}/id_ed25519', '-D', f'PUB={keydir}/id_ed25519.pub',
            '-p', PROFILE, APP / 'Contents/Resources/ollama', 'serve']
    with subprocess.Popen(args, cwd=home, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as server:
        try:
            print(server.pid, port, flush=True)
            deadline = time.monotonic() + 300
            while server.poll() is None and time.monotonic() < deadline:
                if select.select([0], [], [], 0.2)[0]:
                    break
        finally:
            try:
                os.killpg(server.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


if __name__ == '__main__':
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', '-R', REQUIREMENT, APP],
                   check=True, timeout=8)
    with tempfile.TemporaryDirectory() as folder:
        serve(Path(folder).resolve())

"""Process identity and inherited-marker regressions; no external harnesses."""
import asyncio
import ctypes
import os
import signal
import struct
import sys
from types import SimpleNamespace

import pytest

from roosta import ai_backend, worker_processes as processes


@pytest.mark.parametrize("changed", [False, True])
def test_darwin_environment_skips_executable_and_argv(monkeypatch, changed):
    process = processes.Process(42, 100, 1, 42, 3)
    data = (struct.pack("=i", 2) + b"/bin/python\0\0\0python\0"
            b"ROOSTA_WORKER_RUN=argv-only\0ROOSTA_WORKER_RUN=environment\0PATH=/bin\0")

    def sysctl(mib, count, buf, size, *_):
        assert list(mib) == [1, 49, 42]
        ctypes.memmove(buf, data, len(data))
        size._obj.value = len(data)
        return 0

    monkeypatch.setattr(processes, "libproc", SimpleNamespace(sysctl=sysctl), raising=False)
    monkeypatch.setattr(processes, "_darwin_process", lambda _: None if changed else process)
    env = processes._darwin_environment(process)
    assert env == (b"" if changed else b"ROOSTA_WORKER_RUN=environment\0PATH=/bin\0")


@pytest.mark.parametrize("marker", ["own", "peer", "prefix", "none"])
def test_darwin_adopted_exec_requires_exact_run_marker(monkeypatch, marker):
    launchd = processes.Process(1, 1, 0, 1, 0)
    orphan = processes.Process(42, 100, 1, 42, 3)
    owner = processes.WorkerProcesses()
    owner.before = {(1, 1)}
    owner.other_markers = {"peer-marker"}
    values = {"own": owner.marker, "peer": "peer-marker", "prefix": owner.marker + "suffix"}
    env = f"ROOSTA_WORKER_RUN={values[marker]}\0".encode() if marker in values else b""
    monkeypatch.setattr(processes.sys, "platform", "darwin")
    monkeypatch.setattr(processes, "_snapshot", lambda *_: [launchd, orphan])
    monkeypatch.setattr(processes, "_darwin_process", {1: launchd, 42: orphan}.get)
    monkeypatch.setattr(processes, "_darwin_environment", lambda _: env)
    sent = []
    monkeypatch.setattr(processes, "_signal", lambda p, sig: sent.append((p, sig)))
    assert owner._sweep() is (marker == "own")
    assert sent == ([(orphan, signal.SIGKILL)] if marker == "own" else [])


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS adoption and exec identities")
def test_darwin_cleanup_reaps_helper_execed_after_adoption(tmp_path):
    marker = tmp_path / "helper"
    code = """
import os, pathlib, sys, time
pid = os.fork()
if pid:
    os._exit(0)
os.setsid()
while os.getppid() != 1:
    time.sleep(.01)
os.execv(sys.executable, [sys.executable, '-c',
    'import os, pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)',
    sys.argv[1]])
"""

    async def scenario():
        owner = processes.WorkerProcesses()
        owner.activate()
        helper = None
        try:
            proc = await ai_backend.spawn_group(sys.executable, "-c", code, str(marker))
            await asyncio.wait_for(proc.wait(), 5)
            async with asyncio.timeout(5):
                while not marker.exists() or not marker.read_text():
                    await asyncio.sleep(.01)
            helper = processes._darwin_process(int(marker.read_text()))
            assert helper.parent == processes._darwin_process(1).birth
            await asyncio.wait_for(owner.stop(), 5)
            assert processes._darwin_process(helper.pid) is None
        finally:
            if helper and (current := processes._darwin_process(helper.pid)):
                processes._signal(current, signal.SIGKILL)
            owner.close()

    asyncio.run(scenario())

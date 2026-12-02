"""Identify worker descendants across process groups, using process identities rather than command names."""
import asyncio
import ctypes
import errno
import logging
import os
from pathlib import Path
import signal
import struct
import sys
from contextvars import ContextVar
from typing import NamedTuple
from uuid import uuid4


class Process(NamedTuple):
    pid: int
    birth: int
    parent: int  # Darwin kernel unique ID, or Linux PPID
    session: int
    version: int


if sys.platform == "darwin":
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)


def _darwin_process(pid):
    # PROC_PIDUNIQIDENTIFIERINFO includes fork-time parent identity even after adoption by launchd.
    buf = ctypes.create_string_buffer(56)
    try:
        session = os.getsid(pid)
    except ProcessLookupError:
        return None
    if libproc.proc_pidinfo(pid, 17, 0, buf, len(buf)) != len(buf):
        err = ctypes.get_errno()
        if err == errno.ESRCH:
            return None
        raise OSError(err, os.strerror(err))
    birth, parent, version = struct.unpack_from("=QQI", buf, 16)
    try:
        if session != os.getsid(pid):
            raise OSError("Process session changed during inspection")
    except ProcessLookupError:
        return None
    return Process(pid, birth, parent, session, version)


def _runner_adopts_orphans():
    subreaper = ctypes.c_int()
    # PR_GET_CHILD_SUBREAPER. Treat an unavailable answer conservatively.
    result = ctypes.CDLL(None).prctl(37, ctypes.byref(subreaper), 0, 0, 0)
    return os.getpid() == 1 or result != 0 or bool(subreaper.value)


def _linux_process(pid):
    try:
        directory = Path(f"/proc/{pid}")
        stat = (directory / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    if stat[0] == b"Z":
        return None
    return Process(pid, int(stat[19]), int(stat[1]), int(stat[3]), 0)


def _snapshot():
    if sys.platform == "darwin":
        # PROC_RUID_ONLY returns bytes written. Grow if the table filled during enumeration.
        size = 256
        while True:
            buf = (ctypes.c_int * size)()
            count = libproc.proc_listpids(5, os.getuid(), buf, ctypes.sizeof(buf))
            if count <= 0:
                raise OSError("Could not inspect worker processes")
            if count < ctypes.sizeof(buf):
                break
            size *= 2
        return [p for pid in buf[:count // 4] if (p := _darwin_process(pid))]
    return [p for name in os.listdir("/proc") if name.isdecimal() and (p := _linux_process(int(name)))]


def _kill(p):
    if sys.platform == "darwin":
        token = (ctypes.c_uint32 * 8)()
        token[5], token[7] = p.pid, p.version
        err = libproc.proc_signal_with_audittoken(token, signal.SIGKILL)
        if err not in (0, errno.ESRCH):
            raise OSError(err, os.strerror(err))
    else:
        try:
            fd = os.pidfd_open(p.pid)
            try:
                if _linux_process(p.pid) == p:
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
            finally:
                os.close(fd)
        except ProcessLookupError:
            pass


class WorkerProcesses:
    def __init__(self):
        self.owned = set()
        self.before = None
        self.unidentified = []
        self.started = False
        self.marker = uuid4().hex

    def before_spawn(self):
        if self.before is None:
            self.before = {(p.pid, p.birth) for p in _snapshot()}

    def spawned(self, proc):
        self.started = True
        try:
            self._identify(proc)
        except OSError:
            # Keep the transport if the OS cannot identify this newly created child yet.
            self.unidentified.append(proc)

    def _identify(self, proc):
        if proc.returncode is not None:
            return
        pid = proc.pid
        p = _darwin_process(pid) if sys.platform == "darwin" else _linux_process(pid)
        if p and p.session == pid:
            self.owned.add((p.pid, p.birth))

    def _sweep(self):
        processes = _snapshot()
        darwin = sys.platform == "darwin"
        parents = {(p.birth if darwin else p.pid): p for p in processes}
        owned_births = {birth for _, birth in self.owned}
        # A session number alone can be reused. Anchor it to a living, identified member.
        own_sessions = {p.session for p in processes if (p.pid, p.birth) in self.owned}
        outside_sessions = {p.session for p in processes if (p.pid, p.birth) in self.before}

        def ownership(p):
            chain = set()
            while p and p not in chain:
                if p.session in own_sessions or (darwin and p.parent in owned_births):
                    return True
                if p.session in outside_sessions:
                    if not darwin and chain:
                        # Linux reparents orphans to a subreaper (or PID 1). A new session
                        # can therefore appear to descend from an unrelated old process.
                        if p.pid != os.getpid() or _runner_adopts_orphans():
                            return None
                    return False
                chain.add(p)
                if not darwin and p.parent == 1:
                    break
                parent = parents.get(p.parent)
                if parent and not darwin and parent.birth > p.birth:
                    break  # PID reuse between procfs reads.
                p = parent
            return None  # Orphan in a new session whose ancestry cannot be proved.

        pending = False
        for p in processes:
            verdict = ownership(p)
            if verdict is None and not darwin:
                # Linux loses the original PPID on reparenting. Check only ambiguous orphans.
                try:
                    with Path(f"/proc/{p.pid}/environ").open("rb") as f:
                        env = f.read(os.sysconf("SC_ARG_MAX"))
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    env = b""
                if f"ROOSTA_WORKER_RUN={self.marker}".encode() in env.split(b"\0"):
                    verdict = True
            if verdict:
                self.owned.add((p.pid, p.birth))
                _kill(p)
            if verdict is not False:
                pending = True
        return pending

    async def stop(self):
        if not self.started:
            return
        reported = False
        while True:
            try:
                while self.unidentified:
                    self._identify(self.unidentified[-1])
                    self.unidentified.pop()
                if not await asyncio.to_thread(self._sweep):
                    # A child may have forked after the PID listing but before its parent exited.
                    if not await asyncio.to_thread(self._sweep):
                        return
            except OSError as exc:
                if not reported:
                    logging.getLogger(__name__).warning("Cannot verify worker cleanup: %s", exc)
                    reported = True
            await asyncio.sleep(.1)


current: ContextVar[WorkerProcesses | None] = ContextVar("worker_processes", default=None)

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
    # Parent identity survives adoption, but a subsequent exec can replace it with launchd.
    buf = ctypes.create_string_buffer(56)
    try:
        while True:
            session = os.getsid(pid)
            if libproc.proc_pidinfo(pid, 17, 0, buf, len(buf)) != len(buf):
                err = ctypes.get_errno()
                if err == errno.ESRCH:
                    return None
                raise OSError(err, os.strerror(err))
            if session == os.getsid(pid):
                birth, parent, version = struct.unpack_from("=QQI", buf, 16)
                return Process(pid, birth, parent, session, version)
            # setsid raced this read. Sample both session and kernel identity again.
    except ProcessLookupError:
        return None


def _darwin_environment(p):
    """Read a verified process's initial environment, not its command-line arguments."""
    buf = ctypes.create_string_buffer(os.sysconf("SC_ARG_MAX"))
    size = ctypes.c_size_t(len(buf))
    mib = (ctypes.c_int * 3)(1, 49, p.pid)  # CTL_KERN, KERN_PROCARGS2, PID
    if libproc.sysctl(mib, len(mib), buf, ctypes.byref(size), None, 0) != 0:
        return b""
    if _darwin_process(p.pid) != p:
        return b""  # Exit, exec or PID reuse during the read.
    data = buf.raw[:size.value]
    if len(data) < 4:
        return b""
    argc = struct.unpack_from("=i", data)[0]
    if argc < 0:
        return b""
    end = data.find(b"\0", 4)  # Executable path, followed by padding.
    if end < 0:
        return b""
    start = end + 1
    while start < len(data) and data[start] == 0:
        start += 1
    for _ in range(argc):
        end = data.find(b"\0", start)
        if end < 0:
            return b""
        start = end + 1
    return data[start:]


def _runner_adopts_orphans():
    subreaper = ctypes.c_int()
    # PR_GET_CHILD_SUBREAPER. Treat an unavailable answer conservatively.
    result = ctypes.CDLL(None).prctl(37, ctypes.byref(subreaper), 0, 0, 0)
    return os.getpid() == 1 or result != 0 or bool(subreaper.value)


def _linux_may_be_namespace_init(pid):
    try:
        lines = Path(f"/proc/{pid}/status").read_bytes().splitlines()
    except OSError:
        return True
    for line in lines:
        if line.startswith(b"NSpid:"):
            pids = line.split()[1:]
            return not pids or pids[-1] == b"1"
    return True


def _linux_process(pid):
    try:
        directory = Path(f"/proc/{pid}")
        stat = (directory / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    if stat[0] == b"Z":
        return None
    return Process(pid, int(stat[19]), int(stat[1]), int(stat[3]), 0)


def _snapshot(owned=()):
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
    known_pids = {pid for pid, _ in owned}
    processes = []
    for name in os.listdir("/proc"):
        if not name.isdecimal():
            continue
        pid = int(name)
        try:
            p = _linux_process(pid)
        except PermissionError:
            if pid in known_pids:
                raise
            continue
        if p:
            processes.append(p)
    return processes


def _signal(p, sig):
    if sys.platform == "darwin":
        token = (ctypes.c_uint32 * 8)()
        token[5], token[7] = p.pid, p.version
        err = libproc.proc_signal_with_audittoken(token, sig)
        if err not in (0, errno.ESRCH):
            raise OSError(err, os.strerror(err))
    else:
        try:
            fd = os.pidfd_open(p.pid)
            try:
                if _linux_process(p.pid) == p:
                    signal.pidfd_send_signal(fd, sig)
            finally:
                os.close(fd)
        except ProcessLookupError:
            pass


# Registration and verified root publication run on the event loop.
_active_roots = {}


class WorkerProcesses:
    def __init__(self):
        self.owned = set()
        self.before = None
        self.linux_ancestors = None
        self.unidentified = []
        self.other_markers = frozenset()
        self.other_roots = frozenset()
        self.started = False
        self.marker = uuid4().hex

    def activate(self):
        self.other_roots = frozenset().union(*_active_roots.values())
        self.other_markers = frozenset(peer.marker for peer in _active_roots)
        for peer in _active_roots:
            peer.other_markers |= {self.marker}
        _active_roots[self] = set()
        self._token = current.set(self)

    def close(self):
        del _active_roots[self]
        self.other_markers = frozenset()
        self.other_roots = frozenset()
        current.reset(self._token)

    def before_spawn(self):
        if self.before is None:
            processes = _snapshot()
            before = {(p.pid, p.birth) for p in processes}
            if sys.platform == "linux":
                # Only an ancestor subreaper or init can adopt a worker orphan.
                by_pid = {p.pid: p for p in processes}
                ancestors = set()
                p = by_pid.get(os.getpid())
                while p and (p.pid, p.birth) not in ancestors:
                    ancestors.add((p.pid, p.birth))
                    if p.parent == 1 or p.pid == 1:
                        self.linux_ancestors = ancestors
                        break
                    parent = by_pid.get(p.parent)
                    if parent and parent.birth > p.birth:
                        break
                    p = parent
            # Root-owned launchd is outside the user PID list, but can fork new services.
            if sys.platform == "darwin" and (launchd := _darwin_process(1)):
                before.add((launchd.pid, launchd.birth))
            self.before = before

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
        parent = _darwin_process(os.getpid()).birth if sys.platform == "darwin" else os.getpid()
        if proc.returncode is None:
            if not p or p.session != pid or p.parent != parent:
                raise OSError("Could not verify the spawned process identity")
            identity = (p.pid, p.birth)
            self.owned.add(identity)
            if self in _active_roots:
                _active_roots[self].add(identity)
                for peer in _active_roots:
                    if peer is not self:
                        peer.other_roots |= {identity}

    def _owned_sessions(self, processes):
        # The table is read one PID at a time. Recheck anchors after collecting all members.
        inspect = _darwin_process if sys.platform == "darwin" else _linux_process
        return {p.session for p in processes if (p.pid, p.birth) in self.owned and inspect(p.pid) == p}

    def signal_session(self, proc, sig):
        if proc in self.unidentified:
            self._identify(proc)
            self.unidentified.remove(proc)
        processes = [p for p in _snapshot(self.owned) if p.session == proc.pid]
        if proc.pid in self._owned_sessions(processes):
            for p in processes:
                self.owned.add((p.pid, p.birth))
                _signal(p, sig)

    def _sweep(self):
        processes = _snapshot(self.owned)
        darwin = sys.platform == "darwin"
        parents = {(p.birth if darwin else p.pid): p for p in processes}
        owned_births = {birth for _, birth in self.owned}
        other_roots = self.other_roots
        outside_births = {birth for _, birth in self.before | other_roots} if darwin else set()
        # A session number alone can be reused. Anchor it to a living, identified member.
        own_sessions = self._owned_sessions(processes)
        outside_sessions = {p.session for p in processes if (p.pid, p.birth) in self.before}

        def ownership(p):
            chain = set()
            while p and p not in chain:
                if (p.pid, p.birth) in self.owned or p.session in own_sessions or (darwin and p.parent in owned_births):
                    return True
                # Namespace init can adopt a helper even if init joined after our snapshot.
                if not darwin and chain and _linux_may_be_namespace_init(p.pid):
                    return None
                if (p.pid, p.birth) in other_roots or (darwin and p.parent in outside_births):
                    return False
                if p.session in outside_sessions:
                    if darwin or not chain:
                        return False
                    # A pre-existing ancestor (or init) may have adopted this job.
                    if p.pid == 1:
                        return None
                    if p.pid == os.getpid():
                        return None if _runner_adopts_orphans() else False
                    if (p.pid, p.birth) in self.before:
                        if self.linux_ancestors is None or (p.pid, p.birth) in self.linux_ancestors:
                            return None
                        return False
                    # A new wrapper in an old session needs a live parent chain of its own.
                    if _linux_process(p.pid) != p:
                        return None
                chain.add(p)
                if not darwin and p.parent == 1:
                    break
                parent = parents.get(p.parent)
                if parent and not darwin and parent.birth > p.birth:
                    break  # PID reuse between procfs reads.
                p = parent
            return None  # Orphan in a new session whose ancestry cannot be proved.

        launchd = _darwin_process(1) if darwin else None
        pending = False
        for p in processes:
            verdict = ownership(p)
            if (darwin and verdict is not True and launchd
                    and p.parent == launchd.birth and (p.pid, p.birth) not in self.before):
                # An orphan that execs after adoption loses its fork-time parent identity.
                # Only an exact inherited run marker can attribute it to this run.
                fields = set(_darwin_environment(p).split(b"\0"))
                if f"ROOSTA_WORKER_RUN={self.marker}".encode() in fields:
                    verdict = True
                elif any(f"ROOSTA_WORKER_RUN={marker}".encode() in fields for marker in self.other_markers):
                    verdict = False
            if verdict is None and not darwin:
                # Linux loses the original PPID on reparenting. Check only ambiguous orphans.
                try:
                    with Path(f"/proc/{p.pid}/environ").open("rb") as f:
                        env = f.read(os.sysconf("SC_ARG_MAX"))
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    env = b""
                fields = set(env.split(b"\0"))
                if f"ROOSTA_WORKER_RUN={self.marker}".encode() in fields:
                    verdict = True
                elif any(f"ROOSTA_WORKER_RUN={marker}".encode() in fields for marker in self.other_markers):
                    verdict = False
            if verdict:
                self.owned.add((p.pid, p.birth))
                _signal(p, signal.SIGKILL)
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

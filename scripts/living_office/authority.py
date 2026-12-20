"""In-memory authority proof. No native executor, model tool or HTTP grant."""
import asyncio
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from threading import RLock


class FakeOffice:
    def __init__(self, interrupted=None, *, router=None):
        self._router = router
        self._controller = asyncio.current_task() if router is not None else None
        self._lock = RLock()
        self._interrupted = interrupted
        self.window = object()
        self.month = 'January'
        self.unlocked = True
        self._active = None

    def stop(self):
        with self._lock:
            self._active = None

    @contextmanager
    def _session(self, turn):
        with self._lock:
            if self._active is not None or not self.unlocked or not turn.live():
                raise PermissionError('No eligible local session')
            self._active = turn
        try:
            yield turn
        finally:
            with self._lock:
                if self._active is turn:
                    self._active = None

    def recording(self):
        """Synthetic WAV proof only, with no chat or real device attached."""
        if self._router is not None:
            raise PermissionError('Recording mode cannot control a chat session')
        return self._session(Turn(self, self.window, lambda: True))

    def local_chat(self, item_id, run_id):
        """Only the test controller opens this scope, simulating explicit local initiation."""
        from roosta import worker_processes
        from roosta.chat import ChatOrigin

        loop = asyncio.get_running_loop()
        owner = asyncio.current_task()
        if owner is None or owner is not self._controller:
            raise PermissionError('Expected a local controller task')

        def live():
            # Scheduled runs, actor turns and approved senders already carry a process owner.
            return (asyncio.get_running_loop() is loop and not owner.done() and not owner.cancelling()
                    and worker_processes.current.get() is None
                    and self._router.active_origin(item_id, run_id) is ChatOrigin.LOOPBACK_BROWSER)

        return self._session(Turn(self, self.window, live, owner))


@dataclass(frozen=True)
class Turn:
    office: FakeOffice
    window: object
    live: Callable[[], bool]
    owner: asyncio.Task | None = None

    def prepare(self, effect, value, *, recipient=None):
        """Give a delegate only the returned one-shot action, never the session."""
        office = self.office
        with office._lock:
            if office._active is not self or not self.live():
                raise PermissionError('Session is no longer active')
            if self.owner is not None and asyncio.current_task() is not self.owner:
                raise PermissionError('Only the session owner can prepare work')
            if recipient is not None and (self.owner is None or not isinstance(recipient, asyncio.Task)
                                          or recipient.get_loop() is not self.owner.get_loop()
                                          or recipient.done() or recipient.cancelling()):
                raise PermissionError('Expected a live delegate in this session')
            worker = recipient if recipient is not None else self.owner
            before = office.month
        pending = True

        def execute():
            nonlocal pending
            with office._lock:
                if not pending:
                    return 'blocked'
                pending = False
                if worker is not None:
                    try:
                        if asyncio.current_task() is not worker or worker.cancelling():
                            return 'blocked'
                    except RuntimeError:  # No router event loop on this thread.
                        return 'blocked'
                if office._active is not self:
                    return 'blocked'
                if (not self.live() or not office.unlocked or self.window is not office.window
                        or (office._interrupted and office._interrupted())):
                    office.stop()
                    return 'blocked'
                if not (before == office.month and type(effect) is str and type(value) is str
                        and effect == 'fixture.month' and value in ('March', 'April')):
                    return 'blocked'
                office.month = value
                return 'success'

        return execute

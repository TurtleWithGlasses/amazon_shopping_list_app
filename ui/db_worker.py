"""One background thread for every database call, so the window never waits for one.

    db.run(lambda: repo.list_groups(), self._on_groups, owner=self)

Jobs run one at a time in the order they were submitted, and their callbacks arrive
on the GUI thread in that order. So "write, then read" just works: submit both, and
the read sees the write. A single thread also means the shared HTTP connection to
Supabase is never used by two calls at once.

Rules for callers:
- Call `run()` from the GUI thread. `fn` runs on the worker thread: it must not touch
  widgets, only plain data and `core` / `services`.
- Put writes that belong together in one `fn`.
"""
import threading
import time
from collections import deque

from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal, Slot
from shiboken6 import isValid


class JobCancelled(BaseException):
    """Ends a background job at its next checkpoint. Not an Exception, so retry and
    fallback handlers inside the job don't swallow it."""


class _Job:
    def __init__(self, fn, done, error, key, what, owner, background, epoch):
        self.fn, self.done, self.error = fn, done, error
        self.key, self.what, self.owner = key, what, owner
        self.background, self.epoch = background, epoch
        self.cancelled = False
        self.expires = None     # time.monotonic() after which it is no longer started

    def release(self) -> None:
        """Drop references on the GUI thread: a callback can hold the last reference
        to a widget, which must not be destroyed on the worker thread."""
        self.fn = self.done = self.error = self.owner = None


class DbWorker(QObject):
    #: (what, exception) for a failed job without its own `error` callback. `what`
    #: is the user's action ("add to the cart"), or "" for a plain read.
    failed = Signal(str, object)
    _finished = Signal(object, object, object)  # job, result, exception

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cond = threading.Condition()
        self._queue = deque()
        self._background = deque()
        self._running = []      # jobs being executed (a checkpoint nests them)
        self._latest = {}       # key -> newest job submitted with it (GUI thread only)
        self._epoch = 0
        self._thread = None
        self._finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    # --- GUI thread ---------------------------------------------------------

    def run(self, fn, done=None, error=None, *, key=None, what="", owner=None,
            background=False) -> None:
        """Run `fn()` on the worker, then `done(result)` or `error(exception)` here.

        `key`: a newer job with the same key replaces this one (it is skipped if it
        hasn't started, and its callbacks are dropped if it has).
        `owner`: a QObject; callbacks are dropped once it has been destroyed.
        `background`: for long read-only loads. They give way to normal jobs, both
        in the queue and at every `checkpoint()`."""
        job = _Job(fn, done, error, key, what, owner, background, self._epoch)
        with self._cond:
            if key is not None:
                old = self._latest.get(key)
                self._latest[key] = job
                if old is not None:
                    old.cancelled = True
                    for queue in (self._queue, self._background):
                        if old in queue:
                            queue.remove(old)
                            old.release()
            (self._background if background else self._queue).append(job)
            self._cond.notify_all()
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="db-worker", daemon=True)
            self._thread.start()

    def is_pending(self, key) -> bool:
        """True while a job with this key is queued, running or undelivered."""
        return key in self._latest

    def flush(self, timeout: float = 15.0) -> bool:
        """Before quitting or logging out: finish the queued writes, drop background
        loads and forget all callbacks. Blocks; False if the time ran out."""
        with self._cond:
            for job in [*self._background, *self._running]:
                job.cancelled = job.cancelled or job.background
            self._background.clear()
            idle = self._cond.wait_for(lambda: not self._queue and not self._running, timeout)
            self._queue.clear()
            self._epoch += 1
        self._latest.clear()
        return idle

    def detach(self, timeout: float = 15.0) -> None:
        """Like flush(), without waiting: the queued writes finish in the background
        and jobs submitted later run after them. Writes that haven't started when the
        time runs out are dropped, so a dead connection can't hold up the rest."""
        expires = time.monotonic() + timeout
        with self._cond:
            for job in [*self._background, *self._running]:
                job.cancelled = job.cancelled or job.background
            self._background.clear()
            for job in self._queue:
                job.expires = expires
            self._epoch += 1
        self._latest.clear()

    def drain(self, timeout: float = 15.0) -> bool:
        """Like flush(), but keeps handling events meanwhile, e.g. a second launch of
        the app. For use after the window is closed."""
        self.detach(timeout)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._cond:
                if self._cond.wait_for(lambda: not self._queue and not self._running, 0.02):
                    break
            QCoreApplication.processEvents()
        return self.flush(0)

    @Slot(object, object, object)
    def _deliver(self, job, result, exc) -> None:
        done, error, what, owner = job.done, job.error, job.what, job.owner
        current = job.epoch == self._epoch
        if job.key is not None:
            if self._latest.get(job.key) is job:
                del self._latest[job.key]
            else:
                current = False  # replaced by a newer job
        job.release()
        if not current or (owner is not None and not isValid(owner)):
            return
        if exc is None:
            if done is not None:
                done(result)
        elif isinstance(exc, JobCancelled):
            pass
        elif error is not None:
            error(exc)
        else:
            self.failed.emit(what, exc)

    # --- worker thread --------------------------------------------------------

    def _loop(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._queue or self._background)
                job = (self._queue or self._background).popleft()
                self._running.append(job)
            self._execute(job)
            job = None

    def _execute(self, job) -> None:
        result = exc = None
        try:
            if job.expires is not None and time.monotonic() > job.expires:
                raise JobCancelled()
            result = job.fn()
        except BaseException as error:  # incl. JobCancelled; the thread must survive
            exc = error
        with self._cond:
            self._running.remove(job)
        try:
            self._finished.emit(job, result, exc)
        except RuntimeError:
            pass  # the app is shutting down
        with self._cond:
            self._cond.notify_all()

    def checkpoint(self) -> None:
        """Called by a long job between steps, on the worker thread: stops the job if
        it was cancelled and, if it is a background job, first runs any normal jobs
        that are waiting. (A normal job never lets a later one overtake it.)"""
        while True:
            with self._cond:
                if not self._running:
                    return
                if self._running[-1].cancelled:
                    raise JobCancelled()
                if not self._running[-1].background or not self._queue:
                    return
                job = self._queue.popleft()
                self._running.append(job)
            self._execute(job)


db = DbWorker()

#: A second thread for slow requests that have nothing to do with the database, so a
#: server that doesn't answer never holds up a save.
web = DbWorker()

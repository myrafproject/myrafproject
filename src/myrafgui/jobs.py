"""Background jobs: every library call runs off the main thread, one at a time.

A job is a function ``fn(progress, cancel)``. It gets a :class:`Reporter` (a
``myraflib.protocol.Progress`` that turns progress into Qt signals) and a
``threading.Event`` that the Cancel button sets; it passes both to the
``FitsArray`` it works on (``progress=``, ``cancel=``). Jobs run one at a time,
so two never change the same images or compete for the processors; a job
submitted while another runs waits its turn.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from typing import Any

from PySide6 import QtCore

from myraflib.errors import Cancelled

logger = logging.getLogger(__name__)

JobFunction = Callable[["Reporter", threading.Event], Any]


def for_each[T](desc: str, items: Sequence[T], work: Callable[[T], object], progress: Reporter,
                cancel: threading.Event) -> bool:
    """Call ``work`` for each of ``items`` and report the progress; return whether Cancel left some of them out."""
    progress.start(desc, [len(items)])
    try:
        for item in items:
            if cancel.is_set():
                return True
            work(item)
            progress.advance(0)
    finally:
        progress.close()
    return False


class Reporter(QtCore.QObject):
    """A ``Progress`` for ``FitsArray(progress=...)`` that emits Qt signals (safe from any thread)."""

    started = QtCore.Signal(str, list)
    advanced = QtCore.Signal(int)
    closed = QtCore.Signal()

    def start(self, desc: str, sizes: Sequence[int]) -> None:
        self.started.emit(desc, list(sizes))

    def advance(self, segment: int) -> None:
        self.advanced.emit(segment)

    def close(self) -> None:
        self.closed.emit()


class _Signals(QtCore.QObject):
    begun = QtCore.Signal()
    result = QtCore.Signal(object)
    error = QtCore.Signal(object)
    cancelled = QtCore.Signal()
    finished = QtCore.Signal()


class Job(QtCore.QRunnable):
    """One library call, run on the job thread; its outcome arrives as signals on the main thread."""

    def __init__(self, desc: str, fn: JobFunction) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.desc = desc
        self.fn: JobFunction | None = fn
        self.cancel = threading.Event()
        self.reporter = Reporter()
        self.signals = _Signals()

    def run(self) -> None:
        assert self.fn is not None  # only a job that has ended, or was taken back, has none
        self.signals.begun.emit()
        try:
            result = self.fn(self.reporter, self.cancel)
        except Cancelled:
            self.stopped()
        except Exception as exc:
            logger.exception("%s failed", self.desc)
            self.signals.error.emit(exc)
        else:
            self.signals.result.emit(result)
        finally:
            self.signals.finished.emit()

    def stopped(self) -> None:
        """Tell that it was cancelled."""
        logger.info("%s: cancelled", self.desc)
        self.signals.cancelled.emit()

    def release(self) -> None:
        """Let go of all it was given, once it has ended or will never begin; on the main thread (see ``garbage``).

        Otherwise that would stay for good: PySide keeps every job, and what the job's signals are connected to.
        """
        self.fn = None
        for sender in (self.signals, self.reporter):
            meta = sender.metaObject()
            for signal in map(meta.method, range(meta.methodOffset(), meta.methodCount())):
                if sender.isSignalConnected(signal):
                    getattr(sender, signal.name().toStdString()).disconnect()


class Jobs(QtCore.QObject):
    """Runs :class:`Job`\\ s one at a time on a thread of its own and tells the window what runs."""

    job_queued = QtCore.Signal(object)  # the Job, before it can start
    job_started = QtCore.Signal(object)  # the Job
    job_finished = QtCore.Signal(object)  # the Job

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.pool = QtCore.QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.current: Job | None = None
        self._jobs: list[Job] = []  # kept alive until they finish

    def submit(self, desc: str, fn: JobFunction, on_result: Callable[[Any], object] | None = None,
               on_error: Callable[[BaseException], object] | None = None,
               on_cancelled: Callable[[], object] | None = None,
               prepare: Callable[[Job], None] | None = None) -> Job:
        """Queue ``fn`` and return its job; the callbacks run on the main thread.

        ``prepare(job)`` runs before the job can start: connect to
        ``job.reporter`` there, or the first progress signals may be missed.
        """
        job = Job(desc, fn)
        if prepare is not None:
            prepare(job)
        job.signals.begun.connect(lambda: self._begun(job))
        job.signals.finished.connect(lambda: self._finished(job))
        if on_result is not None:
            job.signals.result.connect(on_result)
        if on_error is not None:
            job.signals.error.connect(on_error)
        if on_cancelled is not None:
            job.signals.cancelled.connect(on_cancelled)
        self._jobs.append(job)
        self.job_queued.emit(job)
        self.pool.start(job)
        return job

    def busy(self) -> bool:
        """Return whether a job runs or waits."""
        return bool(self._jobs)

    def ahead(self) -> Job | None:
        """Return the job that runs, or begins next: a new one would have to wait for it."""
        return self._jobs[0] if self._jobs else None

    def waiting(self) -> int:
        """Return how many jobs wait for the running one."""
        return sum(job is not self.current for job in self._jobs)

    def cancel(self, job: Job | None = None) -> None:
        """Ask ``job`` to stop (the running one; it keeps the frames that finished); one that waits ends at once.

        The others still run.
        """
        job = self.current if job is None else job
        if job is None:
            return
        job.cancel.set()
        if self.pool.tryTake(job):  # it had not begun
            job.stopped()
            job.signals.finished.emit()

    def stop_all(self) -> None:
        """Drop the jobs that have not started and ask the running one to stop (when the window closes)."""
        for job in self._jobs[:]:
            job.cancel.set()
            if self.pool.tryTake(job):
                self._jobs.remove(job)
                job.release()

    def wait(self, msecs: int = -1) -> bool:
        """Block until every job is done (for closing and tests); return ``False`` on timeout."""
        return self.pool.waitForDone(msecs)

    def _begun(self, job: Job) -> None:
        self.current = job
        self.job_started.emit(job)

    def _finished(self, job: Job) -> None:
        if self.current is job:
            self.current = None
        if job in self._jobs:
            self._jobs.remove(job)
        self.job_finished.emit(job)
        job.release()

"""Worker processes for ``FitsArray`` batches.

The worker side runs as ``python -m myraflib._worker``: it imports only
``myraflib``, never the user's script, so scripts need no ``__main__`` guard on
any OS. It reads tasks from its standard input and answers on its standard
output, both as pickles; its own prints and logs go to standard error.

A task is one chunk of a batch: the method name, its arguments, and the
frames (``Fits`` pickle as their path when they have a file, else with their
data, header, WCS, mask and uncertainty). For each frame the worker answers:

- ``("ccd", index, ccd)``: an image result, sent back as pixels (the batch fits
  the memory budget);
- ``("path", index, path)``: an image result the worker wrote itself (to
  ``save_to`` or a temporary file), when the task gives an output path;
- ``("self", index, frame)``: the frame itself, changed in place (no ``save_to``):
  a frame from a file travels back as its path (the worker rewrote the
  file), a frame only in memory with its new pixels;
- ``("value", index, value)``: any other result (tables, timings, ...);
- ``("error", index, exception)``: the frame failed; the rest of the chunk is skipped;

then ``("done",)`` when the chunk is over.

The parent side, :class:`Pool`, starts workers when a batch first needs them,
lends them to one batch at a time, and keeps them for the rest of the session;
:func:`run` splits a batch into one equal chunk per worker, reports progress (a
segmented bar on the terminal, or the caller's
:class:`~myraflib.protocol.Progress`), and stops the batch's workers on Ctrl+C
or when the caller's cancel event is set.
"""

from __future__ import annotations

import atexit
import logging
import os
import pickle
import queue
import subprocess
import sys
import threading
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, Protocol

from tqdm.auto import tqdm

from myraflib import _pickling  # noqa: F401  (registers the pickling fixes on both sides of the pipe)
from myraflib.errors import Cancelled

if TYPE_CHECKING:
    from myraflib.protocol import CancelEvent, Progress

logger = logging.getLogger(__name__)


# ----- the worker side ------------------------------------------------------------------


def _picklable(error: BaseException) -> BaseException:
    """Return ``error`` if it survives pickling, else a ``RuntimeError`` carrying its text."""
    try:
        pickle.loads(pickle.dumps(error))
        return error
    except Exception:
        text = "".join(traceback.format_exception(error)).rstrip()
        return RuntimeError(f"{type(error).__name__}: {error}\n{text}")


def serve(tasks: IO[bytes], answers: IO[bytes]) -> None:
    """Answer tasks from ``tasks`` on ``answers`` until ``tasks`` ends."""
    from myraflib.fits import Fits

    def send(message: tuple[Any, ...]) -> None:
        pickle.dump(message, answers, protocol=pickle.HIGHEST_PROTOCOL)
        answers.flush()

    while True:
        try:
            task = pickle.load(tasks)
        except EOFError:
            return
        method, args, kwargs = task["method"], task["args"], task["kwargs"]
        for index, image, extra, output in task["frames"]:
            try:
                result = getattr(image, method)(*args, **kwargs, **extra)
                if result is image:  # changed in place: its file was rewritten here, or its pixels changed
                    image._unload()
                    send(("self", index, image))
                elif isinstance(result, Fits) and output is not None:
                    path, overwrite = output
                    result.save(path, overwrite=overwrite)
                    send(("path", index, str(path)))
                elif isinstance(result, Fits):
                    send(("ccd", index, result._loaded()))
                else:
                    send(("value", index, result))
            except Exception as error:
                send(("error", index, _picklable(error)))
                break
            finally:
                image._unload()
        send(("done",))


def main() -> None:
    """Run as a worker process: answers go to the real standard output, everything else to standard error."""
    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # stray prints, from Python or from C libraries, go to standard error...
    sys.stdout = sys.stderr  # ...and never mix with the answers
    logging.basicConfig(level=logging.WARNING, format="worker %(process)d: %(levelname)s %(message)s")
    try:
        serve(sys.stdin.buffer, answers)
    except KeyboardInterrupt:  # pragma: no cover - the parent stops workers itself
        pass


# ----- the parent side ------------------------------------------------------------------


@dataclass
class _Process:
    process: subprocess.Popen[bytes]
    answers: queue.Queue[tuple[Any, ...]] = field(default_factory=queue.Queue)

    def __post_init__(self) -> None:
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        stream = self.process.stdout
        assert stream is not None
        try:
            while True:
                self.answers.put(pickle.load(stream))
        except (EOFError, OSError, pickle.UnpicklingError):
            self.answers.put(("gone",))
        except Exception as exc:  # an answer that cannot be rebuilt here; the rest of the stream is out of step
            self.answers.put(("unreadable", None, exc))

    def send(self, task: dict[str, Any]) -> None:
        stream = self.process.stdin
        assert stream is not None
        pickle.dump(task, stream, protocol=pickle.HIGHEST_PROTOCOL)
        stream.flush()

    def alive(self) -> bool:
        return self.process.poll() is None

    def stop(self) -> None:
        if self.alive():
            self.process.kill()
        self.process.wait()
        for stream in (self.process.stdin, self.process.stdout):
            if stream is not None:
                stream.close()


class Pool:
    """Worker processes, started when first needed and kept for the rest of the session.

    A worker answers one batch at a time. Batches that run at the same time, in several threads, get
    workers of their own: otherwise each would read the other's answers.
    """

    def __init__(self) -> None:
        self._idle: list[_Process] = []
        self._lent: list[_Process] = []
        self._lock = threading.Lock()
        atexit.register(self.stop)

    @contextmanager
    def lend(self, count: int) -> Iterator[list[_Process]]:
        """Lend ``count`` running workers to a batch, for as long as the ``with`` block runs; start any missing.

        When the block ends with an error, Ctrl+C or a cancel, they are stopped, since they may be at
        work on the batch still. The workers of other batches go on.
        """
        workers = self._take(count)
        try:
            yield workers
        except BaseException:
            self._give_back(workers, stop=True)
            raise
        self._give_back(workers)

    def _take(self, count: int) -> list[_Process]:
        with self._lock:
            self._idle = [worker for worker in self._idle if worker.alive()]
            while len(self._idle) < count:
                self._idle.append(_start())
            workers, self._idle = self._idle[:count], self._idle[count:]
            self._lent += workers
            return workers

    def _give_back(self, workers: Sequence[_Process], stop: bool = False) -> None:
        with self._lock:
            self._lent = [worker for worker in self._lent if worker not in workers]
            if not stop:
                self._idle = [*workers, *self._idle]
        if stop:
            for worker in workers:
                worker.stop()

    def stop(self) -> None:
        """Stop every worker, also those at work (at exit)."""
        with self._lock:
            for worker in self._idle + self._lent:
                worker.stop()
            self._idle, self._lent = [], []


def _start() -> _Process:
    flags: dict[str, Any] = {}
    if sys.platform == "win32":  # sys.platform, not os.name: mypy checks each platform's branch on its own
        flags["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # Ctrl+C reaches only the parent
    else:
        flags["start_new_session"] = True
    process = subprocess.Popen([sys.executable, "-m", "myraflib._worker"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, **flags)
    return _Process(process)


pool = Pool()


def chunks(count: int, parts: int) -> list[range]:
    """Return ``count`` frame positions split into ``parts`` equal runs (the first ones one longer)."""
    size, extra = divmod(count, parts)
    runs, start = [], 0
    for part in range(parts):
        end = start + size + (1 if part < extra else 0)
        runs.append(range(start, end))
        start = end
    return [run for run in runs if len(run)]


class SegmentedBar:
    """A one-line progress bar with one segment per worker, each filling on its own."""

    def __init__(self, desc: str, sizes: Sequence[int], width: int = 40, stream: IO[str] | None = None) -> None:
        self.desc = desc
        self.sizes = list(sizes)
        self.done = [0] * len(self.sizes)
        self.width = max(width, len(self.sizes))
        self.stream = stream if stream is not None else sys.stderr

    def text(self) -> str:
        """Return the bar, e.g. ``shift |██░░|█░░░| 3/8``."""
        cells = max(1, self.width // len(self.sizes))
        segments = []
        for done, size in zip(self.done, self.sizes, strict=True):
            filled = cells if size == 0 else cells * done // size
            segments.append("█" * filled + "░" * (cells - filled))
        return f"{self.desc} |{'|'.join(segments)}| {sum(self.done)}/{sum(self.sizes)}"

    def advance(self, segment: int) -> None:
        self.done[segment] += 1
        self.stream.write("\r" + self.text())
        self.stream.flush()

    def close(self) -> None:
        self.stream.write("\n")
        self.stream.flush()


class _Bar(Protocol):
    """A started progress report: what :func:`open_progress` returns."""

    def advance(self, segment: int) -> None: ...

    def close(self) -> None: ...


class _LineBar:
    """The terminal bar for one segment (no workers): tqdm, cleared when done."""

    def __init__(self, desc: str, total: int) -> None:
        self._bar = tqdm(desc=desc, total=total, unit="image", leave=False)

    def advance(self, segment: int) -> None:
        self._bar.update(1)

    def close(self) -> None:
        self._bar.close()


def open_progress(progress: bool | Progress, desc: str, sizes: Sequence[int]) -> _Bar | None:
    """Start reporting one operation of ``sizes`` frames per segment; ``None`` when ``progress`` is off.

    ``True`` draws on the terminal (tqdm for one segment, :class:`SegmentedBar`
    for more); a :class:`~myraflib.protocol.Progress` is started and returned.
    """
    if progress is True:
        return SegmentedBar(desc, sizes) if len(sizes) > 1 else _LineBar(desc, sum(sizes))
    if not progress:
        return None
    progress.start(desc, list(sizes))
    return progress


def check_cancel(cancel: CancelEvent | None) -> None:
    """Raise :class:`~myraflib.errors.Cancelled` when ``cancel`` is set."""
    if cancel is not None and cancel.is_set():
        raise Cancelled("cancelled: the frames that finished were kept")


def run(method: str, frames: Sequence[Any], args: Sequence[Any], kwargs: dict[str, Any],
        extras: Sequence[dict[str, Any]], outputs: Sequence[tuple[Path, bool] | None], workers: int,
        on_answer: Callable[[str, int, Any], Any], progress: bool | Progress = False,
        on_cancel: Callable[[], None] | None = None, desc: str | None = None,
        cancel: CancelEvent | None = None) -> list[Any]:
    """Run ``method`` on every frame across ``workers`` processes; return the results in frame order.

    ``outputs[i]`` is where the worker writes frame ``i``'s image result, or
    ``None`` to send it back as pixels. ``on_answer(kind, index, payload)``
    turns each answer into the result kept (it runs in this process, in the
    order answers arrive). On Ctrl+C, or when ``cancel`` is set, the workers of
    this batch are stopped, ``on_cancel`` runs, and ``KeyboardInterrupt`` is
    raised again (``Cancelled`` for ``cancel``); frames that finished before stay
    where they were written. On an error they are stopped too, and the first
    error is raised.
    """
    runs = chunks(len(frames), workers)
    owner = {index: part for part, run_ in enumerate(runs) for index in run_}
    results: list[Any] = [None] * len(frames)
    bar = open_progress(progress, desc or method, [len(run_) for run_ in runs])
    try:
        with pool.lend(len(runs)) as processes:
            for process, run_ in zip(processes, runs, strict=True):
                process.send({"method": method, "args": list(args), "kwargs": kwargs,
                              "frames": [(index, frames[index], extras[index], outputs[index]) for index in run_]})
            waiting = set(range(len(processes)))
            while waiting:
                check_cancel(cancel)
                for part in list(waiting):
                    try:
                        answer = processes[part].answers.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    kind = answer[0]
                    if kind == "done":
                        waiting.discard(part)
                    elif kind == "gone":
                        raise RuntimeError("a MYRaf worker process stopped unexpectedly")
                    elif kind == "unreadable":
                        raise RuntimeError(f"an answer from a MYRaf worker could not be read back: {answer[2]!r}"
                                           ) from answer[2]
                    elif kind == "error":
                        raise answer[2]
                    else:
                        index = answer[1]
                        results[index] = on_answer(kind, index, answer[2])
                        if bar is not None:
                            bar.advance(owner[index])
    except (KeyboardInterrupt, Cancelled):
        if on_cancel is not None:
            on_cancel()
        logger.warning("cancelled: workers stopped; frames that finished were kept")
        raise
    finally:
        if bar is not None:
            bar.close()
    return results


if __name__ == "__main__":  # pragma: no cover - runs in the worker process
    main()

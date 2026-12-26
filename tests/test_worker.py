"""Phase 4c: worker processes, chunks, the segmented bar, errors, cancelling and the frozen-app safety net.

Also the job control the GUI uses: progress reporters and the cancel event (question 78).
"""

import io
import json
import logging
import pickle
import queue
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from astropy.io import fits

from myraflib import _worker, temp
from myraflib._worker import worker_count  # the real one: conftest patches the module's for other tests
from myraflib.config import config
from myraflib.errors import Cancelled, OverwriteError
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray, _Output


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    paths = []
    for index in range(1, 6):
        path = tmp_path / "raw" / f"frame{index}.fits"
        path.parent.mkdir(exist_ok=True)
        fits.PrimaryHDU(np.arange(48, dtype=np.int16).reshape(6, 8) * index).writeto(path)
        paths.append(path)
    return paths


@pytest.fixture
def temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "tmp"
    config.set("temp.folder", str(folder))
    monkeypatch.setattr(temp, "_session", None)
    monkeypatch.setattr(temp, "_leftovers_checked", False)
    return folder


# ----- pieces ---------------------------------------------------------------------------


def test_chunks_are_equal_runs() -> None:
    assert _worker.chunks(7, 3) == [range(0, 3), range(3, 5), range(5, 7)]
    assert _worker.chunks(2, 4) == [range(0, 1), range(1, 2)]
    assert _worker.chunks(6, 2) == [range(0, 3), range(3, 6)]


def test_segmented_bar() -> None:
    stream = io.StringIO()
    bar = _worker.SegmentedBar("shift", [2, 4], width=8, stream=stream)
    assert bar.text() == "shift |░░░░|░░░░| 0/6"
    bar.advance(0)
    bar.advance(1)
    assert bar.text() == "shift |██░░|█░░░| 2/6"
    bar.close()
    assert stream.getvalue().endswith("shift |██░░|█░░░| 2/6\n") and "\r" in stream.getvalue()


def test_worker_count(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    assert worker_count(3) == 3
    monkeypatch.setattr(_worker.os, "cpu_count", lambda: 8)
    assert worker_count(0) == 4 and worker_count(None) == 4  # the setting's default is 0: half the CPUs
    config.set("workers", 2)
    assert worker_count() == 2
    monkeypatch.setattr(_worker.os, "cpu_count", lambda: None)
    assert worker_count(0) == 1
    monkeypatch.setattr(_worker, "_frozen_logged", False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with caplog.at_level(logging.INFO, logger="myraflib._worker"):
        assert worker_count(6) == 1 and worker_count(6) == 1
    assert caplog.text.count("running as a frozen app") == 1


def test_fits_pickles_as_path_or_pixels(files: list[Path]) -> None:
    on_disk = Fits.from_path(files[0])
    on_disk.data()  # loaded, but it still travels as its path
    copy = pickle.loads(pickle.dumps(on_disk))
    assert copy.path == on_disk.path and copy.label == on_disk.label and copy._ccd is None
    in_memory = Fits.from_data_header(np.ones((2, 3)))
    copy = pickle.loads(pickle.dumps(in_memory))
    assert copy.path is None and copy.label == in_memory.label
    np.testing.assert_array_equal(copy.data(), in_memory.data())


# ----- the worker loop, in this process ---------------------------------------------------


def _answers(tasks: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    stream = io.BytesIO()
    for task in tasks:
        pickle.dump(task, stream)
    stream.seek(0)
    answers = io.BytesIO()
    _worker.serve(stream, answers)
    answers.seek(0)
    result = []
    while True:
        try:
            result.append(pickle.load(answers))
        except EOFError:
            return result


def test_serve_answers_each_kind(tmp_path: Path) -> None:
    image = Fits.from_data_header(np.arange(12, dtype=np.float32).reshape(3, 4))
    answers = _answers([
        {"method": "_made", "args": ["crop", 0, 0, 2, 2], "kwargs": {}, "frames": [(0, image, {}, None)]},
        {"method": "_made", "args": ["crop", 0, 0, 2, 2], "kwargs": {},
         "frames": [(3, image, {}, (tmp_path / "a.fits", False))]},
        {"method": "imstat", "args": [], "kwargs": {}, "frames": [(1, image, {}, None)]},
        {"method": "crop", "args": [0, 0, 9, 9], "kwargs": {}, "frames": [(2, image, {}, None), (5, image, {}, None)]},
        {"method": "crop", "args": [0, 0, 2, 2], "kwargs": {}, "frames": [(4, image, {}, None)]},
    ])
    kinds = [answer[0] for answer in answers]
    # an error skips the rest; an image changed in place comes back as itself
    assert kinds == ["ccd", "done", "path", "done", "value", "done", "error", "done", "self", "done"]
    assert answers[0][2].shape == (2, 2) and answers[2][2] == str(tmp_path / "a.fits")
    assert answers[4][2]["mean"][0] == pytest.approx(5.5)
    assert isinstance(answers[6][2], ValueError)
    assert answers[8][2].data().shape == (2, 2) and image.data().shape == (3, 4)  # a copy changed, in the worker


def test_unpicklable_errors_become_runtime_errors() -> None:
    class Odd(Exception):
        def __init__(self) -> None:
            super().__init__("odd")
            self.hook = lambda: None

    converted = _worker._picklable(Odd())
    assert isinstance(converted, RuntimeError) and "Odd: odd" in str(converted)
    plain = ValueError("plain")
    assert _worker._picklable(plain) is plain


# ----- real workers ---------------------------------------------------------------------


def test_workers_give_the_same_results(files: list[Path], capsys: pytest.CaptureFixture[str]) -> None:
    alone = FitsArray.from_paths(files, workers=1)
    together = FitsArray.from_paths(files, workers=2, progress=True)
    shifted = together + 1.5
    for one, other in zip(alone + 1.5, shifted, strict=True):
        np.testing.assert_array_equal(one.data(), other.data())
    assert all(image.path is None for image in shifted)  # under budget: pixels came back
    assert len(set(shifted.labels())) == 5 and not set(shifted.labels()) & set(alone.labels())
    assert "imarith |" in capsys.readouterr().err
    stats = together.imstat()
    assert stats["image"].tolist() == together.labels()
    assert stats["mean"].tolist() == alone.imstat()["mean"].tolist()
    in_memory = FitsArray([Fits.from_data_header(np.full((6, 8), 2.0)) for _ in files], workers=2)
    paired = (together / in_memory)
    np.testing.assert_array_equal(paired[4].data(), (alone[4] / 2.0).data())
    same_image = FitsArray([Fits.from_data_header(np.zeros((2, 2)))] * 3, workers=3)
    assert len(same_image.imstat()) == 3


def test_workers_write_save_to_and_spills(files: list[Path], tmp_path: Path, temp_folder: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    images = FitsArray.from_paths(files, workers=2)
    saved = images.bin(2, save_to=tmp_path / "out")
    assert [path.name for path in saved.files() if path is not None] == [path.name for path in files]
    assert saved[0].data().shape == (3, 4)
    with pytest.raises(OverwriteError):
        images.bin(2, save_to=tmp_path / "out")
    monkeypatch.setattr(temp, "budget_bytes", lambda: 0)
    spilled = images * 2
    session = temp.session()
    assert all(path is not None and path.parent == session.path / "batch1" for path in spilled.files())
    manifest = json.loads((session.path / temp.MANIFEST).read_text(encoding="utf-8"))
    assert [frame["finished"] for frame in manifest["batches"][0]["frames"]] == [True] * 5
    np.testing.assert_array_equal(spilled[3].data(), images[3].data() * 2)


def test_relative_paths_after_a_change_of_folder(files: list[Path], tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """Workers stay in the folder they were started in; relative paths mean the folder this process is in now."""
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    pixels = np.asarray(fits.getdata(files[4], memmap=False))
    images = FitsArray.from_paths(files, workers=2)
    pool = _worker.Pool()  # workers of its own, started in ``one``
    monkeypatch.setattr(_worker, "pool", pool)
    try:
        monkeypatch.chdir(one)
        images.imarith(2, "*", save_to="first")
        with pool.lend(2) as started:
            pass
        monkeypatch.chdir(two)
        saved = images.imarith(3, "*", save_to="out")
        assert saved.files() == [two / "out" / path.name for path in files]
        np.testing.assert_array_equal(saved[4].data(), pixels * 3)
        again = FitsArray.from_pattern("out/*.fits", workers=2).imarith(2, "*", save_to="again")
        assert again.files() == [two / "again" / path.name for path in files]
        np.testing.assert_array_equal(again[4].data(), pixels * 6)
        with pool.lend(2) as workers:
            assert workers == started  # the same workers all the time
        assert [path.name for path in one.iterdir()] == ["first"]
        with pytest.raises(OverwriteError):  # the files that are there are seen, not returned as the result
            images.imarith(4, "*", save_to="out")
    finally:
        pool.stop()


def test_worker_errors_are_raised_here(files: list[Path]) -> None:
    images = FitsArray.from_paths(files, workers=2)
    with pytest.raises(ValueError):
        images.crop(0, 0, 50, 50)
    assert len(images.crop(0, 0, 2, 2)) == 5  # new workers start after the error


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> Iterator[_worker.Pool]:
    """A pool with no workers yet, in place of the one that the other tests use."""
    own = _worker.Pool()
    monkeypatch.setattr(_worker, "pool", own)
    yield own
    own.stop()


def test_batches_in_threads_keep_their_own_results(tmp_path: Path, pool: _worker.Pool) -> None:
    """Several batches at a time: each has workers of its own, which the next batches use again."""
    results: dict[int, list[float]] = {}
    starts = range(0, 400, 100)
    for start in starts:
        for number in range(6):
            fits.writeto(tmp_path / f"{start:03d}_{number}.fits", np.full((50, 50), start + number, np.float32))

    def measure(start: int) -> None:
        images = FitsArray.from_pattern(tmp_path / f"{start:03d}_*.fits", workers=2)
        ready.wait()
        results[start] = (images + 1).imstat()["mean"].tolist()

    for _ in range(2):
        ready = threading.Barrier(len(starts))
        threads = [threading.Thread(target=measure, args=(start,), daemon=True) for start in starts]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        assert results == {start: [start + number + 1 for number in range(6)] for start in starts}
        results.clear()


def test_the_pool_lends_each_worker_once(pool: _worker.Pool) -> None:
    with pool.lend(2) as first:
        with pool.lend(1) as second:
            assert not {id(worker) for worker in first} & {id(worker) for worker in second}
        with pytest.raises(ValueError), pool.lend(2) as failed:  # one that came back, and a new one
            assert failed[0] is second[0]
            raise ValueError
        assert not any(worker.alive() for worker in failed)  # they may still work on the batch that failed
        assert all(worker.alive() for worker in first)  # those of the other batch go on
    with pool.lend(2) as again:
        assert again == first
        pool.stop()  # at exit, those at work are stopped too
        assert not any(worker.alive() for worker in again)
    with pool.lend(1) as new:
        assert new[0].alive() and new[0] not in first


# ----- cancelling and lost workers -----------------------------------------------------


class _FakeAnswers:
    def __init__(self, *answers: Any) -> None:
        self.items = list(answers)

    def get(self, timeout: float = 0.0) -> Any:
        if not self.items:
            raise queue.Empty
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class _FakeProcess:
    def __init__(self, *answers: Any) -> None:
        self.answers = _FakeAnswers(*answers)
        self.stopped = False

    def send(self, task: dict[str, Any]) -> None:
        self.task = task

    def stop(self) -> None:
        self.stopped = True


def test_ctrl_c_stops_workers_and_keeps_finished(pool: _worker.Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    cancelled, kept = [], []
    process = _FakeProcess(("value", 0, "first"), KeyboardInterrupt())
    monkeypatch.setattr(_worker, "_start", lambda: process)
    with pytest.raises(KeyboardInterrupt):
        _worker.run("imstat", ["a", "b"], [], {}, [{}, {}], [None, None], 1,
                    lambda kind, index, payload: kept.append(payload),
                    on_cancel=lambda: cancelled.append(process.stopped))
    assert kept == ["first"] and cancelled == [True]  # the workers were stopped before


def test_a_lost_worker_is_an_error(pool: _worker.Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_worker, "_start", lambda: _FakeProcess(("gone",)))
    with pytest.raises(RuntimeError, match="stopped unexpectedly"):
        _worker.run("imstat", ["a"], [], {}, [{}], [None], 1, lambda kind, index, payload: payload)


def test_an_unreadable_answer_is_an_error(pool: _worker.Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_worker, "_start", lambda: _FakeProcess(("unreadable", None, ValueError("bad"))))
    with pytest.raises(RuntimeError, match="could not be read back: ValueError"):
        _worker.run("imstat", ["a"], [], {}, [{}], [None], 1, lambda kind, index, payload: payload)


def _refuse() -> None:
    raise ValueError("cannot rebuild")


class _Unbuildable:
    def __reduce__(self) -> tuple[Any, tuple[()]]:
        return _refuse, ()


class _FakePopen:
    def __init__(self, stdout: io.BytesIO) -> None:
        self.stdout = stdout


def test_the_reader_reports_an_answer_it_cannot_rebuild() -> None:
    stream = io.BytesIO(pickle.dumps(("value", 0, _Unbuildable())))
    process = _worker._Process(_FakePopen(stream))  # type: ignore[arg-type]
    kind, _, error = process.answers.get(timeout=5)
    assert kind == "unreadable" and isinstance(error, ValueError)


def test_masked_times_survive_pickling() -> None:
    from astropy.table import QTable
    from astropy.time import Time

    table = QTable({"datetime": Time(np.ma.masked_array([0.0, 2460000.5], mask=[True, False]), format="jd")})
    back = pickle.loads(pickle.dumps(table))
    assert list(back["datetime"].mask) == [True, False] and back["datetime"][1].jd == 2460000.5
    assert len(back.copy()) == 2


def test_cancelled_sessions_follow_auto_clean(temp_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(self: Fits, *args: object) -> Fits:
        raise KeyboardInterrupt

    monkeypatch.setattr(Fits, "_made", interrupt)
    monkeypatch.setattr(temp, "budget_bytes", lambda: 0)
    images = FitsArray([Fits.from_data_header(np.zeros((4, 4))), Fits.from_data_header(np.ones((4, 4)))])
    config.set("temp.auto_clean", False)
    with pytest.raises(KeyboardInterrupt):
        images + 1
    session = temp.session()
    session.close()
    assert session.path.exists()  # kept at exit, for FitsArray.restore
    config.set("temp.auto_clean", True)
    fresh = temp.Session()
    _Output(["a.fits"], session=fresh, batch=1).cancelled()
    fresh.close()
    assert not fresh.path.exists()  # auto_clean on: removed as usual


def test_header_reads_use_workers(files: list[Path], monkeypatch: pytest.MonkeyPatch) -> None:
    images = FitsArray.from_paths(files, workers=2)
    sent = []
    real_run = _worker.run

    def counting_run(method: str, *args: Any, **kwargs: Any) -> Any:
        sent.append(method)
        return real_run(method, *args, **kwargs)

    monkeypatch.setattr(_worker, "run", counting_run)
    alone = FitsArray.from_paths(files, workers=1)
    assert images.header().pformat(max_lines=-1) == alone.header().pformat(max_lines=-1)
    assert images.hselect("NAXIS1").pformat(max_lines=-1) == alone.hselect("NAXIS1").pformat(max_lines=-1)
    assert images.history().pformat(max_lines=-1) == alone.history().pformat(max_lines=-1)
    assert list(images.group_by("NAXIS1")) == list(alone.group_by("NAXIS1"))
    assert [str(header) for header in images.pure_header()] == [str(header) for header in alone.pure_header()]
    assert sent == ["header", "hselect", "history", "hselect", "pure_header"]


def test_in_process_methods_say_so(files: list[Path], caplog: pytest.LogCaptureFixture) -> None:
    images = FitsArray.from_paths(files, workers=2)
    with caplog.at_level(logging.INFO, logger="myraflib.fitsarray"):
        images.data()
        images.hedit("OBSERVER", "Ada")
    assert "data runs in this process, without workers" in caplog.text
    assert "hedit runs in this process, without workers" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="myraflib.fitsarray"):
        FitsArray.from_paths(files, workers=1).data()
    assert "without workers" not in caplog.text


def test_workers_change_images_in_place(files: list[Path], tmp_path: Path) -> None:
    from_files = FitsArray.from_paths(files, workers=2)
    expected = [np.asarray(fits.getdata(path, memmap=False))[1:4, 2:6] for path in files]
    assert from_files.crop(2, 1, 4, 3) is from_files
    for image, path, pixels in zip(from_files, files, expected, strict=True):
        assert image.path == path and image._ccd is None  # the worker rewrote the file; read again when needed
        np.testing.assert_array_equal(image.data(), pixels)
        np.testing.assert_array_equal(fits.getdata(path, memmap=False), pixels)
    in_memory = FitsArray([Fits.from_data_header(np.full((6, 8), float(n))) for n in range(4)], workers=2)
    originals = list(in_memory)
    assert in_memory.bin(2) is in_memory
    assert all(image is original for image, original in zip(in_memory, originals, strict=True))
    assert [image.data().shape for image in in_memory] == [(3, 4)] * 4
    assert [float(image.data()[0, 0]) for image in in_memory] == [0.0, 1.0, 2.0, 3.0]


# ----- job control: progress reporters and the cancel event ------------------------------


class _Reporter:
    """A ``Progress`` that records its calls, and can set a cancel event after some frames."""

    def __init__(self, cancel: threading.Event | None = None, after: int = 0) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.cancel, self.after = cancel, after

    def start(self, desc: str, sizes: list[int]) -> None:
        self.calls.append(("start", desc, list(sizes)))

    def advance(self, segment: int) -> None:
        self.calls.append(("advance", segment))
        if self.cancel is not None and len(self.advanced()) == self.after:
            self.cancel.set()

    def close(self) -> None:
        self.calls.append(("close",))

    def advanced(self) -> list[tuple[Any, ...]]:
        return [call for call in self.calls if call[0] == "advance"]


def test_open_progress_kinds() -> None:
    assert _worker.open_progress(False, "op", [3]) is None
    assert isinstance(_worker.open_progress(True, "op", [2, 2]), _worker.SegmentedBar)
    line = _worker.open_progress(True, "op", [3])
    assert isinstance(line, _worker._LineBar)
    line.advance(0)
    line.close()
    reporter = _Reporter()
    assert _worker.open_progress(reporter, "op", [2, 1]) is reporter
    assert reporter.calls == [("start", "op", [2, 1])]


def test_check_cancel() -> None:
    _worker.check_cancel(None)
    event = threading.Event()
    _worker.check_cancel(event)
    event.set()
    with pytest.raises(Cancelled):
        _worker.check_cancel(event)


def test_reporter_without_workers(files: list[Path]) -> None:
    reporter = _Reporter()
    stats = FitsArray.from_paths(files, progress=reporter).imstat()
    assert len(stats) == 5
    assert reporter.calls[0] == ("start", "imstat", [5])
    assert reporter.advanced() == [("advance", 0)] * 5
    assert reporter.calls[-1] == ("close",)


def test_reporter_with_workers(files: list[Path]) -> None:
    reporter = _Reporter()
    shifted = FitsArray.from_paths(files, workers=2, progress=reporter) + 1.0
    assert len(shifted) == 5 and shifted.progress is reporter
    start = reporter.calls[0]
    assert start[0] == "start" and start[2] == [3, 2]
    assert sorted(call[1] for call in reporter.advanced()) == [0, 0, 0, 1, 1]
    assert reporter.calls[-1] == ("close",)


def test_cancel_without_workers_keeps_finished(files: list[Path]) -> None:
    cancel = threading.Event()
    reporter = _Reporter(cancel, after=2)
    images = FitsArray.from_paths(files, progress=reporter, cancel=cancel)
    with pytest.raises(Cancelled):
        images.imstat()
    assert len(reporter.advanced()) == 2 and reporter.calls[-1] == ("close",)
    cancel.clear()
    assert images.cancel is cancel and (images + 1).cancel is cancel  # carried to new arrays


def test_cancel_before_start(files: list[Path]) -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        FitsArray.from_paths(files, cancel=cancel).imstat()


def test_cancel_stops_workers(pool: _worker.Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    cancelled, kept = [], []
    cancel = threading.Event()
    process = _FakeProcess(("value", 0, "first"))
    monkeypatch.setattr(_worker, "_start", lambda: process)

    def answer(kind: str, index: int, payload: Any) -> Any:
        kept.append(payload)
        cancel.set()
        return payload

    reporter = _Reporter()
    with pytest.raises(Cancelled):
        _worker.run("imstat", ["a", "b"], [], {}, [{}, {}], [None, None], 1, answer,
                    progress=reporter, on_cancel=lambda: cancelled.append(process.stopped), cancel=cancel)
    assert kept == ["first"] and cancelled == [True]
    assert reporter.calls[-1] == ("close",)


def test_cancel_while_reading_planes(temp_folder: Path) -> None:
    cancel = threading.Event()
    reporter = _Reporter(cancel, after=2)
    planes = ((np.zeros((2, 2)), fits.Header()) for _ in range(5))
    with pytest.raises(Cancelled):
        FitsArray._from_planes(planes, "cube", 5, 80, "from_cube", reporter, None, cancel)
    assert reporter.calls[0] == ("start", "from_cube", [5])
    assert len(reporter.advanced()) == 2 and reporter.calls[-1] == ("close",)

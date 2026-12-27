"""Only the main thread collects Python's garbage while the window is there (issue #166)."""

import gc
import threading
import weakref
from collections.abc import Iterator
from typing import Any

import pytest
from PySide6 import QtCore

from myrafgui import app, garbage


class Thing:
    """An object that holds itself, so only the collector can free it."""

    def __init__(self) -> None:
        self.me = self


@pytest.fixture
def before_the_window(qapp: QtCore.QCoreApplication) -> None:
    """Python as it is when MYRaf starts: it collects by itself, on any thread. (conftest.py has stopped that.)"""
    for timer in qapp.findChildren(QtCore.QTimer, garbage.TIMER):
        timer.setParent(None)
        timer.stop()
    gc.enable()


@pytest.fixture
def collectors() -> Iterator[list[threading.Thread]]:
    """The thread of every collection."""
    threads: list[threading.Thread] = []

    def note(phase: str, info: dict[str, int]) -> None:
        if phase == "stop":
            threads.append(threading.current_thread())

    gc.callbacks.append(note)
    yield threads
    gc.callbacks.remove(note)


def test_the_garbage_of_a_job_is_collected_on_the_main_thread(before_the_window: None, qtbot: Any,
                                                              collectors: list[threading.Thread]) -> None:
    window = app.create_window()
    qtbot.addWidget(window)
    left, ran = [], []

    def work(progress: Any, cancel: threading.Event) -> None:
        ran.append(threading.current_thread())
        left.append(weakref.ref(Thing()))
        for _ in range(20 * gc.get_threshold()[0]):
            Thing()

    window.jobs.submit("Make garbage", work)
    qtbot.waitUntil(lambda: bool(left) and not window.jobs.busy(), timeout=20000)
    assert ran != [threading.main_thread()] and ran[0] not in collectors
    qtbot.waitUntil(lambda: left[0]() is None, timeout=20000)
    assert set(collectors) == {threading.main_thread()}


def test_two_windows_have_one_timer(before_the_window: None, qtbot: Any, qapp: QtCore.QCoreApplication) -> None:
    for _ in range(2):
        qtbot.addWidget(app.create_window())
    assert len(qapp.findChildren(QtCore.QTimer, garbage.TIMER)) == 1 and not gc.isenabled()


@pytest.mark.parametrize("counts, limits, collected", [
    ((2000, 0, 0), (2000, 10, 0), []),
    ((2001, 0, 0), (2000, 10, 0), [0]),
    ((2001, 9, 5), (2000, 10, 10), [0]),
    ((2001, 10, 0), (2000, 10, 10), [2]),
    ((2000, 10, 0), (2000, 10, 10), []),
    ((9999, 99, 9), (0, 10, 10), []),  # Python's own way to say never
])
def test_it_collects_when_python_would(counts: tuple[int, ...], limits: tuple[int, ...], collected: list[int],
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[int] = []
    monkeypatch.setattr(gc, "get_count", lambda: counts)
    monkeypatch.setattr(gc, "get_threshold", lambda: limits)
    monkeypatch.setattr(gc, "collect", done.append)
    garbage.collect()
    assert done == collected


def test_garbage_that_has_become_old_goes_too(qapp: QtCore.QCoreApplication) -> None:
    thing = Thing()
    gc.collect(0)  # it is not a new object any more
    old = weakref.ref(thing)
    del thing
    for rounds in range(1, 13):
        for _ in range(2 * gc.get_threshold()[0]):
            Thing()
        garbage.collect()
        if old() is None:
            break
    assert old() is None and rounds > 1

"""Python's garbage collector, kept on the main thread.

Python collects garbage on whichever thread makes the next object. On the thread of a job that can stop MYRaf for
ever (issue #166). When the garbage holds something that a signal is connected to, PySide disconnects it: it takes
Qt's lock for connections, then waits for Python's own lock. The main thread may hold that one and wait for Qt's, for
example while it opens a form. So Python's automatic collection is off while the window is there, and a timer does the
same on the main thread.
"""

from __future__ import annotations

import gc

from PySide6 import QtCore

EVERY = 1000  # milliseconds between two looks at whether there is enough to collect
TIMER = "garbage"


def keep_on_main_thread(app: QtCore.QCoreApplication) -> None:
    """Stop the automatic collection, and collect on the thread of ``app`` for as long as its event loop runs."""
    gc.disable()
    if app.findChild(QtCore.QTimer, TIMER) is None:
        timer = QtCore.QTimer(app)
        timer.setObjectName(TIMER)
        timer.timeout.connect(collect)
        timer.start(EVERY)


def collect() -> None:
    """Collect garbage if Python would have done so by now: among the new objects, and after ten times among all.

    Python also knows a step between the two. It is not used, as versions 3.14.0 to 3.14.4 find next to nothing with it.
    """
    new, rounds, _ = gc.get_count()
    enough, many, _ = gc.get_threshold()
    if 0 < enough < new:
        gc.collect(2 if rounds >= many else 0)

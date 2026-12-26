"""Importing files: read them and their statistics as one job, behind a :class:`JobDialog`.

Cancel keeps the files imported so far: they still make a new group.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from myrafgui import references
from myrafgui.filetree import STATS, Imported
from myrafgui.jobs import Job, Reporter
from myrafgui.messages import error_text
from myrafgui.widgets import JobDialog
from myraflib.fits import Fits

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow

logger = logging.getLogger(__name__)

FILE_FILTER = "FITS files (*.fits *.fit *.fts *.fits.gz *.fit.gz *.fits.bz2 *.fits.fz);;All files (*)"


@dataclass
class ImportResult:
    """What an import read: the images with their statistics, what failed, how many files, and if it was cancelled."""

    entries: list[Imported] = field(default_factory=list)
    failed: list[tuple[Path, str]] = field(default_factory=list)
    files: int = 0
    cancelled: bool = False


def read_files(paths: Sequence[Path], progress: Reporter, cancel: threading.Event) -> ImportResult:
    """Read the statistics (``imstat``) of every image of each file, in order, until done or ``cancel`` is set."""
    result = ImportResult()
    progress.start("Importing", [len(paths)])
    try:
        for path in paths:
            if cancel.is_set():
                result.cancelled = True
                break
            known = path
            try:
                for known in references.in_file(path):
                    image = Fits.from_path(known)
                    table = image.imstat()
                    name = str(image.pure_header().get("EXTNAME", "")) if image.hdu is not None else ""
                    result.entries.append(Imported(known, {key: table[key][0] for key in STATS}, name))
            except Exception as exc:
                logger.warning("cannot import %s: %s", known, exc)
                result.failed.append((known, error_text(exc)))
            result.files += 1
            progress.advance(0)
    finally:
        progress.close()
    return result


def read_in_background(window: MainWindow, paths: Sequence[Path], use: Callable[[list[Imported]], object]) -> Job:
    """Read the statistics of ``paths`` as a job, without a dialog; ``use`` gets the files read."""
    def done(result: ImportResult) -> None:
        if result.entries:
            use(result.entries)
        if result.failed:
            window.show_message(f"{len(result.failed)} file(s) could not be read: {result.failed[0][0].name}",
                                error=True)

    return window.jobs.submit("Read statistics", lambda progress, cancel: read_files(paths, progress, cancel),
                              on_result=done)


class ImportDialog(JobDialog):
    """The progress dialog of one import; Cancel keeps the files imported so far."""

    def __init__(self, window: MainWindow, paths: Sequence[Path]) -> None:
        count = len(paths)
        super().__init__(window, window.jobs, "Import files",
                         f"Importing {count} file" + ("" if count == 1 else "s") + "…", count)
        self.window_ = window
        self.paths = list(paths)
        self.result_: ImportResult | None = None

    def start(self) -> Job:
        """Show the dialog and start reading."""
        return self.run("Import files", lambda progress, cancel: read_files(self.paths, progress, cancel),
                        on_result=self._done, on_error=self._failed,
                        on_cancelled=lambda: self._done(ImportResult(cancelled=True)))

    def _done(self, result: ImportResult) -> None:
        self.result_ = result
        window = self.window_
        if result.entries:
            window.files.add_group(result.entries)
        parts = []
        if result.cancelled:
            parts.append(f"Cancelled: imported {result.files} of {len(self.paths)} files")
        if result.failed:
            names = ", ".join(path.name for path, _ in result.failed[:3])
            more = "" if len(result.failed) <= 3 else f" and {len(result.failed) - 3} more"
            parts.append(f"{len(result.failed)} file(s) could not be read: {names}{more}")
        if parts:
            window.show_message(". ".join(parts), error=bool(result.failed))

    def _failed(self, exc: BaseException) -> None:
        self.window_.show_error("Import failed", exc)

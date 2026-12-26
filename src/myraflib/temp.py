"""Temporary files: where the results of large batches go, and how to get them back.

New images made from many others (``images * 2``) stay in memory when they fit in the
memory budget: a share of the memory that is free at the start, the setting
``memory.fraction`` (half, unless changed). Otherwise each one is written to a temporary
file as soon as it is calculated, and read again when needed.

- Every Python process that needs them has a folder of its own, its session, named
  ``myraf-<computer>-<process>-<random>``. It is in the folder that the setting
  ``temp.folder`` names, else in the system's folder for temporary files.
- A file is deleted when its image is no longer used, and the folder when Python ends.
- After a crash the folder is left over. The next process that needs temporary files
  deletes such leftovers, and so do the command line and the window when they start. With
  the setting ``temp.auto_clean`` off they are kept: :func:`analyze` lists them,
  :func:`batches` says what one holds, ``FitsArray.restore`` opens its finished images, and
  :func:`clean` deletes them.
- Several computers may use the same folder, for example on a network drive. Nothing tells
  whether a session of another one is still in use there, so only its own computer deletes it.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import shutil
import socket
import sys
import tempfile
import threading
import weakref
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psutil
from astropy.table import QTable

from myraflib import _writing
from myraflib._version import __version__

if TYPE_CHECKING:
    from myraflib.fits import Fits

logger = logging.getLogger(__name__)

MANIFEST = "manifest.json"

_lock = threading.Lock()
_session: Session | None = None
_leftovers_checked = False

on_disk_notice: Callable[[str], object] | None = None
"""A function that is given the warning of :func:`disk_check`, on the thread that found it; the window sets it."""


# ----- the memory budget ----------------------------------------------------------------


def budget_bytes() -> int:
    """Return how many bytes the results of a batch may take in memory: ``memory.fraction`` of what is free now."""
    from myraflib.config import config

    return int(psutil.virtual_memory().available * float(config.get("memory.fraction")))


def fits_in_memory(estimate: int) -> bool:
    """Return True if a result of ``estimate`` bytes fits in the memory budget."""
    budget = budget_bytes()
    if estimate > budget:
        logger.info("results need about %s, over the memory budget of %s: spilling to temporary files",
                    size_text(estimate), size_text(budget))
        return False
    return True


# ----- folders --------------------------------------------------------------------------


def folder() -> Path:
    """Return the folder that the session folders are in: ``temp.folder``, else the system's temporary folder."""
    from myraflib.config import config

    chosen = str(config.get("temp.folder") or "").strip()
    return Path(chosen).expanduser() if chosen else Path(tempfile.gettempdir())


def size_text(count: float) -> str:
    """Return ``count`` bytes in a short readable form (``48 GB``)."""
    for unit in ("B", "KB", "MB", "GB"):
        if abs(count) < 1024 or unit == "GB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024
    return f"{count:.1f} TB"  # pragma: no cover


def working_folder(purpose: str) -> tempfile.TemporaryDirectory[str]:
    """Return a new temporary folder for one step of this process (``purpose``, e.g. ``"solve"``); use it in ``with``.

    It is next to the session folders and has no manifest. Its name too tells the computer and
    the process (``myraf-<computer>-<process>-<purpose>-<random>``), so other MYRaf processes
    keep it while this one runs, and clean it as a leftover if this one was killed.
    """
    base = folder()
    base.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix=f"{_writing.folder_prefix()}{purpose}-", dir=base)


def _folder_size(path: Path) -> int:
    """Return the bytes used by the files in a folder; a file deleted meanwhile (its process still runs) counts as 0."""
    total = 0
    for file in path.rglob("*"):
        try:
            if file.is_file():
                total += file.stat().st_size
        except FileNotFoundError:
            continue
    return total


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        content = json.loads((path / MANIFEST).read_text(encoding="utf-8"))
        return content if isinstance(content, dict) else {}
    except (OSError, ValueError):
        return {}


def _start_time(process: int) -> float:
    """Return when a process started, as a number that a correction of the computer's clock does not change.

    Linux counts from the start of the computer. ``psutil`` adds the moment of that start,
    which Linux calculates from the present clock, so it is taken off again.
    """
    computer = psutil.boot_time() if sys.platform == "linux" else 0.0
    return float(psutil.Process(process).create_time() - computer)


def _status(path: Path, manifest: dict[str, Any]) -> str:
    """Return ``running`` or ``leftover`` for a session folder of this computer, else ``other computer``.

    The number of a process that has ended is given to a new one some day, which
    started at another time. Without a manifest (a working folder) that is not
    known: the folder is kept until the new process ends.
    """
    process = _writing.maker(path.name)
    if process is None:
        return "other computer"
    try:
        started = _start_time(process)
    except psutil.NoSuchProcess:
        return "leftover"
    except psutil.AccessDenied:  # it runs, and is not ours
        return "running"
    return "running" if abs(started - float(manifest.get("started_at", started))) < 1.0 else "leftover"


def _session_path(which: str) -> Path:
    """Return the folder of session ``which``; refuse anything that is not the name of one."""
    path = folder() / which
    if not _writing.FOLDER.fullmatch(which) or not path.is_dir():
        raise FileNotFoundError(f"no MYRaf temporary session {which!r} in {folder()}")
    return path


def _sessions() -> list[Path]:
    """Return the session folders, also those of other computers. A folder with any other name is not MYRaf's."""
    base = folder()
    if not base.is_dir():
        return []
    return sorted(path for path in base.iterdir() if _writing.FOLDER.fullmatch(path.name) and path.is_dir())


def _remove(path: Path) -> int:
    """Delete a session folder; return the bytes freed."""
    size = _folder_size(path)
    shutil.rmtree(path, ignore_errors=True)
    return size - (_folder_size(path) if path.exists() else 0)


# ----- the session ----------------------------------------------------------------------


class Session:
    """This process's temporary folder and its manifest.

    ``manifest.json`` records, for every batch written here, the operation, the original
    images, which frames finished, and the date.
    """

    def __init__(self) -> None:
        base = folder()
        base.mkdir(parents=True, exist_ok=True)
        self.path = Path(tempfile.mkdtemp(prefix=_writing.folder_prefix(), dir=base))
        self._lock = threading.Lock()
        self._keep = False
        self._manifest: dict[str, Any] = {
            "myraf_version": __version__,
            "computer": socket.gethostname(),
            "started_at": _start_time(os.getpid()),
            "created": datetime.now(UTC).isoformat(timespec="seconds"),
            "batches": [],
        }
        self._write()
        atexit.register(self.close)

    @property
    def name(self) -> str:
        return self.path.name

    def _write(self) -> None:
        temporary = self.path / f".{MANIFEST}.tmp"
        temporary.write_text(json.dumps(self._manifest, indent=1), encoding="utf-8")
        os.replace(temporary, self.path / MANIFEST)

    def start_batch(self, operation: str, sources: list[str]) -> int:
        """Record a new spilled batch; return its number. Runs the disk check first."""
        disk_check()
        with self._lock:
            number = len(self._manifest["batches"]) + 1
            (self.path / f"batch{number}").mkdir()
            self._manifest["batches"].append({
                "batch": number,
                "operation": operation,
                "date": datetime.now(UTC).isoformat(timespec="seconds"),
                "frames": [{"source": source, "file": None, "finished": False} for source in sources],
            })
            self._write()
            return number

    def frame_path(self, batch: int, index: int, name: str) -> Path:
        """Return where frame ``index`` of ``batch`` is written."""
        return self.path / f"batch{batch}" / f"{index + 1:05d}_{name}"

    def spill(self, batch: int, index: int, name: str, image: Fits) -> Fits:
        """Write frame ``index`` of ``batch`` to the session and return it as a lazily loaded ``Fits``.

        The file is deleted when the returned ``Fits`` is no longer used.
        """
        path = self.frame_path(batch, index, name)
        image.save(path, overwrite=True)
        return self.finished(batch, index, path)

    def finished(self, batch: int, index: int, path: Path) -> Fits:
        """Record frame ``index`` of ``batch`` as written to ``path`` (by this process or a worker).

        Returns it as a lazily loaded ``Fits`` whose file is deleted when it is no longer used.
        """
        from myraflib.fits import Fits

        saved = Fits(path=path)
        weakref.finalize(saved, _delete_file, Path(path))
        with self._lock:
            frames = self._manifest["batches"][batch - 1]["frames"]
            while len(frames) <= index:  # a video can hold more frames than its header says
                frames.append({"source": "", "file": None, "finished": False})
            frame = frames[index]
            frame["file"], frame["finished"] = Path(path).relative_to(self.path).as_posix(), True
            self._write()
        return saved

    def keep_on_exit(self) -> None:
        """Keep the folder when Python exits (after a cancelled batch with ``temp.auto_clean`` off)."""
        self._keep = True

    def close(self) -> None:
        """Delete the session folder (at exit), unless :meth:`keep_on_exit` was called."""
        if not self._keep:
            shutil.rmtree(self.path, ignore_errors=True)


def _delete_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:  # pragma: no cover - e.g. still open elsewhere on Windows
        logger.debug("could not delete %s: %s", path, exc)


def session() -> Session:
    """Return this process's session, made (after the leftover check) on first use."""
    global _session
    with _lock:
        if _session is None or not _session.path.is_dir():
            _check_leftovers_once()
            _session = Session()
        return _session


# ----- leftovers ------------------------------------------------------------------------


def _leftovers() -> list[Path]:
    return [path for path in _sessions() if _status(path, _read_manifest(path)) == "leftover"]


def _check_leftovers_once() -> None:
    global _leftovers_checked
    if not _leftovers_checked:
        _leftovers_checked = True
        auto_clean()


def auto_clean() -> int:
    """Delete what crashed processes left over, if the setting ``temp.auto_clean`` is on; return the bytes freed.

    One line in the log says what was deleted.
    """
    from myraflib.config import config

    if not config.get("temp.auto_clean"):
        return 0
    leftovers = _leftovers()
    if not leftovers:
        return 0
    freed = sum(_remove(path) for path in leftovers)
    logger.info("removed %d leftover MYRaf temporary folder(s) (%s), freeing %s", len(leftovers),
                ", ".join(path.name for path in leftovers), size_text(freed))
    return freed


def analyze() -> QTable:
    """Return the session folders on the disk as a table, one row for each.

    The columns are ``session`` (its name), ``computer`` (that made it), ``date``, ``size`` (bytes),
    ``batches``, ``frames``, ``finished`` and ``status``. ``finished`` counts the images that can still be
    opened: written, and not deleted since. ``status`` is ``running`` while the session's process is,
    this one for example, and else ``leftover``. It is ``other computer`` for the session of
    another one, which may be running there.
    """
    rows = []
    for path in _sessions():
        manifest = _read_manifest(path)
        batches = manifest.get("batches", [])
        frames = [frame for batch in batches for frame in batch.get("frames", [])]
        rows.append({
            "session": path.name,
            "computer": manifest.get("computer", ""),
            "date": manifest.get("created", ""),
            "size": _folder_size(path),
            "batches": len(batches),
            "frames": len(frames),
            "finished": sum(len(_finished_files(path, batch)) for batch in batches),
            "status": _status(path, manifest),
        })
    names = ("session", "computer", "date", "size", "batches", "frames", "finished", "status")
    if not rows:
        return QTable(names=names, dtype=(str, str, str, int, int, int, int, str))
    return QTable(rows=rows, names=names)


def batches(which: str) -> QTable:
    """Return the batches of the session ``which``, a name from :func:`analyze`, as a table.

    The columns are ``batch`` (its number), ``operation``, ``date``, ``frames`` and ``finished``. The
    folder of a single step, such as a plate solve, has none.
    """
    path = _session_path(which)
    rows = [{"batch": number, "operation": str(batch.get("operation", "")), "date": str(batch.get("date", "")),
             "frames": len(batch.get("frames", [])), "finished": len(_finished_files(path, batch))}
            for number, batch in enumerate(_read_manifest(path).get("batches", []), start=1)]
    names = ("batch", "operation", "date", "frames", "finished")
    if not rows:
        return QTable(names=names, dtype=(int, str, str, int, int))
    return QTable(rows=rows, names=names)


def clean(which: str) -> int:
    """Delete a leftover session, or all of them; return the bytes freed.

    ``which`` is a name from :func:`analyze`, or ``"all"``. The session of a process that is
    running is never deleted, nor that of another computer, where it may be running.
    """
    if which == "all":
        targets = _leftovers()
    else:
        path = _session_path(which)
        status = _status(path, _read_manifest(path))
        if status == "running":
            raise ValueError(f"session {which!r} belongs to a running MYRaf; it cannot be deleted")
        if status == "other computer":
            raise ValueError(f"session {which!r} is from another computer and may be in use there; "
                             f"delete it there, or the folder {path} yourself")
        targets = [path]
    freed = sum(_remove(path) for path in targets)
    kept = [path.name for path in targets if path.exists()]
    logger.info("deleted %d MYRaf temporary session(s), freeing %s", len(targets) - len(kept), size_text(freed))
    if kept:
        logger.warning("could not delete all of %s in %s", ", ".join(kept), folder())
    return freed


def _finished_files(path: Path, batch: dict[str, Any]) -> list[Path]:
    """Return the files of a manifest's ``batch`` that were finished and are still in the session folder ``path``."""
    return [path / frame["file"] for frame in batch.get("frames", [])
            if frame.get("finished") and frame.get("file") and (path / frame["file"]).is_file()]


def finished_frames(which: str, batch: int | None = None) -> list[Path]:
    """Return the files of the finished frames of session ``which`` (its last batch, or ``batch``)."""
    path = _session_path(which)
    held = _read_manifest(path).get("batches", [])
    if not held:
        raise ValueError(f"session {which!r} has no batches")
    number = len(held) if batch is None else batch
    if not 1 <= number <= len(held):
        raise ValueError(f"session {which!r} has batches 1 to {len(held)}, not {number}")
    return _finished_files(path, held[number - 1])


def output_name(file: Path) -> str:
    """Return the name a spilled frame had as a result: its temporary file's, without the number in front."""
    return file.name.split("_", 1)[1] if "_" in file.name else file.name


# ----- the disk check -------------------------------------------------------------------


def disk_check() -> str | None:
    """Return a warning when the disk is nearly full and MYRaf's leftovers are a real part of that, else ``None``.

    The setting ``temp.low_free`` is the share of the disk that should be free (0.1), and
    ``temp.min_share`` the share the leftovers must take to be worth a warning (0.05). The
    warning is logged, and given to :data:`on_disk_notice`. MYRaf looks before a batch writes
    temporary files, and the window when it opens.
    """
    from myraflib.config import config

    base = folder()
    if not base.is_dir():
        return None
    usage = psutil.disk_usage(str(base))
    if not usage.total:
        return None
    free = usage.free / usage.total
    if free >= float(config.get("temp.low_free")):
        return None
    used = sum(_folder_size(path) for path in _leftovers())
    share = used / usage.total
    if share < float(config.get("temp.min_share")):
        return None
    message = (f"Disk {1 - free:.0%} full. MYRaf leftovers use {share:.0%} ({size_text(used)}). "
               f"Cleaning would bring free space from {free:.0%} to {free + share:.0%}.")
    logger.warning(message)
    if on_disk_notice is not None:
        on_disk_notice(message)
    return message

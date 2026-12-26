"""Phase 4b: the memory budget, spilling, save_to, sessions, leftovers and the disk check."""

import gc
import json
import logging
import os
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import psutil
import pytest
from astropy.io import fits

from myraflib import _storage, _writing, temp
from myraflib.config import config
from myraflib.errors import FileFormatError, OverwriteError
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray


@pytest.fixture(autouse=True)
def temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Each test gets its own temp folder and a fresh session state."""
    folder = tmp_path / "tmp"
    config.set("temp.folder", str(folder))
    monkeypatch.setattr(temp, "_session", None)
    monkeypatch.setattr(temp, "_leftovers_checked", False)
    return folder


@pytest.fixture
def files(tmp_path: Path) -> list[Path]:
    paths = []
    for index in range(1, 4):
        path = tmp_path / "raw" / f"frame{index}.fits"
        path.parent.mkdir(exist_ok=True)
        fits.PrimaryHDU(np.full((6, 8), index, dtype=np.int16)).writeto(path)
        paths.append(path)
    return paths


@pytest.fixture
def spill(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every batch go over the memory budget."""
    monkeypatch.setattr(temp, "budget_bytes", lambda: 0)


def _dead_pid() -> int:
    pid = 4_000_000
    while psutil.pid_exists(pid):
        pid += 1
    return pid


def _name(pid: int, end: str, computer: str = _writing.COMPUTER) -> str:
    """Return the name of the session folder that a process made."""
    return f"myraf-{computer}-{pid}-{end}"


def _leftover(folder: Path, name: str = "", frames: int = 2, finished: int = 1, computer: str = "obs-1") -> Path:
    """Make a leftover session folder from a process that is gone, with one batch."""
    path = folder / (name or _name(_dead_pid(), "old"))
    (path / "batch1").mkdir(parents=True)
    records = []
    for index in range(frames):
        file = f"batch1/{index + 1:05d}_frame{index + 1}.fits"
        done = index < finished
        if done:
            fits.PrimaryHDU(np.full((4, 4), index + 1, dtype=np.float32)).writeto(path / file)
        records.append({"source": f"frame{index + 1}.fits", "file": file if done else None, "finished": done})
    manifest = {"computer": computer, "started_at": 0.0, "created": "2026-12-01T10:00:00+00:00",
                "batches": [{"batch": 1, "operation": "shift", "date": "2026-12-01T10:00:00+00:00",
                             "frames": records}]}
    (path / temp.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return path


# ----- the memory budget ----------------------------------------------------------------


def test_budget_is_a_share_of_available_memory(monkeypatch: pytest.MonkeyPatch,
                                               caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(temp.psutil, "virtual_memory", lambda: SimpleNamespace(available=1000))
    assert temp.budget_bytes() == 500
    config.set("memory.fraction", 0.25)
    assert temp.budget_bytes() == 250
    assert temp.fits_in_memory(250)
    with caplog.at_level(logging.INFO, logger="myraflib.temp"):
        assert not temp.fits_in_memory(251)
    assert "over the memory budget of 250 B" in caplog.text


def test_estimate_reads_headers_only(files: list[Path]) -> None:
    images = FitsArray.from_paths(files)
    assert images.estimate_bytes() == 3 * 48 * 4  # int16 results are float32
    assert not any(image._is_loaded() for image in images)
    wide = FitsArray([Fits.from_data_header(np.zeros((2, 5), dtype=np.float64))])
    assert wide.estimate_bytes() == 10 * 8


def test_stored_size(files: list[Path], tmp_path: Path) -> None:
    assert _storage.stored_size(files[0]) == (48, 2)
    assert _storage.stored_shape(files[0])[0] == Fits.from_path(files[0]).data().shape
    packed = tmp_path / "packed.fits.fz"
    fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(np.zeros((5, 7), dtype=np.int32))]).writeto(packed)
    assert _storage.stored_size(packed) == (35, 4)
    assert _storage.stored_size(packed, hdu=1) == (35, 4)
    empty = tmp_path / "empty.fits"
    fits.PrimaryHDU().writeto(empty)
    with pytest.raises(FileFormatError, match="no image data"):
        _storage.stored_size(empty)
    with pytest.raises(FileFormatError, match="cannot be read"):
        _storage.stored_size(files[0].parent)


# ----- spilling ------------------------------------------------------------------------


@pytest.mark.usefixtures("spill")
def test_over_budget_results_spill_to_the_session(files: list[Path], tmp_path: Path) -> None:
    images = FitsArray.from_paths(files)
    shifted = images + 0  # operators make new images: over budget they spill
    session = temp.session()
    assert all(image.path is not None and image.path.parent == session.path / "batch1" for image in shifted)
    assert [float(image.data()[0, 1]) for image in shifted] == [1.0, 2.0, 3.0]
    manifest = json.loads((session.path / temp.MANIFEST).read_text(encoding="utf-8"))
    assert manifest["batches"][0]["operation"] == "imarith"
    assert [frame["finished"] for frame in manifest["batches"][0]["frames"]] == [True] * 3
    saved = shifted.save(tmp_path / "out")
    assert [path.name for path in saved.files() if path is not None] == ["frame1.fits", "frame2.fits", "frame3.fits"]


@pytest.mark.usefixtures("spill")
def test_a_spilled_frame_is_deleted_when_unused(files: list[Path]) -> None:
    shifted = FitsArray.from_paths(files[:1]) + 0
    path = shifted[0].path
    assert path is not None and path.is_file()
    del shifted
    gc.collect()
    assert not path.exists()


def test_images_read_for_one_operation_are_dropped(files: list[Path]) -> None:
    images = FitsArray.from_paths(files)
    images.imstat()
    assert not any(image._is_loaded() for image in images)
    images[0].data()  # loaded by the user: kept
    images.imstat()
    assert images[0]._is_loaded() and not images[1]._is_loaded()


def test_session_close_and_status() -> None:
    session = temp.session()
    assert temp.session() is session
    table = temp.analyze()
    assert table["session"].tolist() == [session.name] and table["status"].tolist() == ["running"]
    with pytest.raises(ValueError, match="belongs to a running MYRaf"):
        temp.clean(session.name)
    session.close()
    assert not session.path.exists()
    assert temp.session() is not session  # made again when its folder is gone


# ----- save_to ------------------------------------------------------------------------


def test_save_to_writes_each_result(files: list[Path], tmp_path: Path) -> None:
    cropped = FitsArray.from_paths(files).crop(0, 0, 4, 4, save_to=tmp_path / "out")
    assert [path.name for path in cropped.files() if path is not None] == ["frame1.fits", "frame2.fits",
                                                                           "frame3.fits"]
    assert all(path is not None and path.parent == tmp_path / "out" for path in cropped.files())
    assert cropped[2].data().shape == (4, 4)
    with pytest.raises(OverwriteError):
        FitsArray.from_paths(files).crop(0, 0, 4, 4, save_to=tmp_path / "out")
    with pytest.raises(ValueError, match="output file names repeat"):
        FitsArray.from_paths([files[0], files[0]]).bin(2, save_to=tmp_path / "twice")


# ----- leftovers ------------------------------------------------------------------------


def test_analyze_restore_and_clean(temp_folder: Path) -> None:
    old = _leftover(temp_folder, frames=3, finished=2)
    table = temp.analyze()
    assert table["session"].tolist() == [old.name]
    assert (table["status"][0], table["batches"][0], table["frames"][0], table["finished"][0]) == (
        "leftover", 1, 3, 2)
    assert table["size"][0] > 0 and table["date"][0] == "2026-12-01T10:00:00+00:00"
    restored = FitsArray.restore(old.name)
    assert len(restored) == 2 and [float(image.data()[0, 0]) for image in restored] == [1.0, 2.0]
    assert [name.file for name in restored._names] == ["frame1.fits", "frame2.fits"]
    assert FitsArray.restore(old.name, batch=1).files() == restored.files()
    with pytest.raises(ValueError, match="batches 1 to 1, not 2"):
        FitsArray.restore(old.name, batch=2)
    del restored
    gc.collect()
    assert temp.clean(old.name) > 0 and not old.exists()


def test_batches_of_a_session(temp_folder: Path) -> None:
    old = _leftover(temp_folder, frames=3, finished=2)
    table = temp.batches(old.name)
    assert table.colnames == ["batch", "operation", "date", "frames", "finished"]
    assert [tuple(row) for row in table] == [(1, "shift", "2026-12-01T10:00:00+00:00", 3, 2)]
    next((old / "batch1").glob("00001_*")).unlink()  # a frame no longer used is deleted: it cannot be restored
    assert temp.batches(old.name)["finished"].tolist() == [1] == temp.analyze()["finished"].tolist()
    assert len(FitsArray.restore(old.name)) == 1
    empty = temp_folder / _name(_dead_pid(), "solve-x")
    empty.mkdir()
    assert len(temp.batches(empty.name)) == 0
    with pytest.raises(FileNotFoundError, match="no MYRaf temporary session"):
        temp.batches("other")


def test_restore_into_a_folder(temp_folder: Path, tmp_path: Path) -> None:
    old, folder = _leftover(temp_folder, frames=3, finished=2), tmp_path / "back"
    restored = FitsArray.restore(old.name, save_to=folder)
    assert restored.files() == [folder / "frame1.fits", folder / "frame2.fits"]
    assert [float(image.data()[0, 0]) for image in restored] == [1.0, 2.0]
    (folder / "frame1.fits").unlink()
    with pytest.raises(OverwriteError, match="frame2.fits exists"):
        FitsArray.restore(old.name, save_to=folder)
    assert not (folder / "frame1.fits").exists()  # refused before anything is written
    assert len(FitsArray.restore(old.name, save_to=folder, overwrite=True)) == 2


def test_restore_without_finished_frames(temp_folder: Path, tmp_path: Path) -> None:
    old = _leftover(temp_folder, finished=0)
    with pytest.raises(ValueError, match="has no finished frames in its last batch"):
        FitsArray.restore(old.name, save_to=tmp_path / "back")
    with pytest.raises(ValueError, match="has no finished frames in batch 1"):
        FitsArray.restore(old.name, batch=1)
    assert not (tmp_path / "back").exists()


def test_clean_says_what_it_could_not_delete(temp_folder: Path, monkeypatch: pytest.MonkeyPatch,
                                             caplog: pytest.LogCaptureFixture) -> None:
    old = _leftover(temp_folder)
    monkeypatch.setattr(temp.shutil, "rmtree", lambda path, ignore_errors: None)
    with caplog.at_level(logging.INFO, logger="myraflib.temp"):
        assert temp.clean(old.name) == 0
    assert "deleted 0 MYRaf temporary session(s)" in caplog.text
    assert f"could not delete all of {old.name}" in caplog.text


def test_session_names_are_checked(temp_folder: Path) -> None:
    old = _leftover(temp_folder)
    for name in (_name(1, "nothing"), "../tmp", "other", f"{old.name}/batch1"):
        with pytest.raises(FileNotFoundError, match="no MYRaf temporary session"):
            temp.clean(name)
        with pytest.raises(FileNotFoundError):
            FitsArray.restore(name)
    empty = temp_folder / _name(_dead_pid(), "empty")
    empty.mkdir()
    with pytest.raises(ValueError, match="has no batches"):
        FitsArray.restore(empty.name)


def test_clean_all_keeps_running_sessions(temp_folder: Path) -> None:
    session = temp.session()
    first, second = (_leftover(temp_folder, _name(_dead_pid(), end)) for end in "ab")
    assert temp.clean("all") > 0
    assert not first.exists() and not second.exists() and session.path.exists()


def test_reused_process_id_is_a_leftover(temp_folder: Path) -> None:
    _leftover(temp_folder, _name(os.getpid(), "reused"))
    assert temp.analyze()["status"].tolist() == ["leftover"]


@pytest.mark.skipif(sys.platform != "linux", reason="other systems keep the time when a process started")
@pytest.mark.parametrize("seconds", [-3600, 3600])
def test_a_corrected_clock_makes_no_leftovers(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    session, started = temp.session(), psutil.boot_time()
    monkeypatch.setattr(psutil._pslinux, "boot_time", lambda: started + seconds)  # Linux takes it from the clock
    assert temp.analyze()["status"].tolist() == ["running"] and temp.auto_clean() == 0 and session.path.is_dir()


def test_sessions_of_another_computer_are_kept(temp_folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """They may be in use there, whatever is said here of a process with the same number."""
    held = [_leftover(temp_folder, _name(pid, "x", "0badc0de"), computer="obs-2") for pid in (_dead_pid(), os.getpid())]
    solve = temp_folder / _name(_dead_pid(), "solve-x", "0badc0de")
    solve.mkdir()
    session = temp.session()
    told = {row["session"]: (row["computer"], row["status"]) for row in temp.analyze()}
    assert told == {session.name: (socket.gethostname(), "running"), solve.name: ("", "other computer"),
                    **{path.name: ("obs-2", "other computer") for path in held}}
    monkeypatch.setattr(temp.psutil, "disk_usage", lambda path: SimpleNamespace(total=100_000, free=10))
    assert temp.disk_check() is None  # cleaning would not help
    assert temp.auto_clean() == 0 and temp.clean("all") == 0
    for path in (*held, solve):
        with pytest.raises(ValueError, match="is from another computer and may be in use there"):
            temp.clean(path.name)
        assert path.is_dir()
    assert len(FitsArray.restore(held[0].name)) == 1  # that does no harm


def test_folders_of_the_user_are_no_sessions(temp_folder: Path) -> None:
    names = {"myraf-results", "myraf-2026-m51", f"myraf-{_writing.COMPUTER}", _name(_dead_pid(), "m51.old")}
    for name in names:
        (temp_folder / name).mkdir(parents=True)
    (temp_folder / _name(_dead_pid(), "file")).write_text("notes")
    kept = set(temp_folder.iterdir())
    assert len(temp.analyze()) == 0 and temp.auto_clean() == 0 and temp.clean("all") == 0
    for name in names:
        with pytest.raises(FileNotFoundError, match="no MYRaf temporary session"):
            temp.clean(name)
    assert set(temp_folder.iterdir()) == kept


def test_auto_clean(temp_folder: Path, caplog: pytest.LogCaptureFixture) -> None:
    config.set("temp.auto_clean", False)
    old = _leftover(temp_folder)
    assert temp.auto_clean() == 0 and old.exists()
    temp.session()
    assert old.exists()  # the setting is off: leftovers are kept
    config.set("temp.auto_clean", True)
    with caplog.at_level(logging.INFO, logger="myraflib.temp"):
        assert temp.auto_clean() > 0
    assert not old.exists() and f"removed 1 leftover MYRaf temporary folder(s) ({old.name})" in caplog.text
    assert temp.auto_clean() == 0


def test_first_session_cleans_leftovers(temp_folder: Path) -> None:
    old = _leftover(temp_folder)
    temp.session()
    assert not old.exists()


def test_analyze_with_nothing(temp_folder: Path) -> None:
    table = temp.analyze()
    assert len(table) == 0 and table.colnames == ["session", "computer", "date", "size", "batches", "frames",
                                                  "finished", "status"]
    (temp_folder / _name(_dead_pid(), "broken")).mkdir(parents=True)  # no manifest
    assert temp.analyze()["status"].tolist() == ["leftover"]


# ----- working folders ------------------------------------------------------------------


def test_working_folder_of_a_live_process_is_kept(temp_folder: Path) -> None:
    with temp.working_folder("solve") as name:
        path = Path(name)
        assert path.parent == temp_folder and path.name.startswith(_name(os.getpid(), "solve-"))
        (path / "image.fits.bz2").write_bytes(b"12345")
        assert temp.auto_clean() == 0 and temp.clean("all") == 0
        assert (path / "image.fits.bz2").is_file()
        table = temp.analyze()
        assert table["session"].tolist() == [path.name] and table["status"].tolist() == ["running"]
        assert (table["size"][0], table["batches"][0], table["frames"][0], table["date"][0]) == (5, 0, 0, "")
        with pytest.raises(ValueError, match="belongs to a running MYRaf"):
            temp.clean(path.name)
    assert not path.exists()


@pytest.mark.parametrize("clean", [temp.auto_clean, lambda: temp.clean("all")], ids=["auto_clean", "clean all"])
def test_working_folder_of_a_dead_process_is_cleaned(temp_folder: Path, monkeypatch: pytest.MonkeyPatch,
                                                     clean: Callable[[], int]) -> None:
    dead = _dead_pid()
    with monkeypatch.context() as patch:
        patch.setattr(temp.os, "getpid", lambda: dead)
        working = temp.working_folder("solve")
    with working as name:
        path = Path(name)
        (path / "image.fits.bz2").write_bytes(b"12345")
        assert path.name.startswith(_name(dead, "solve-"))
        assert temp.analyze()["status"].tolist() == ["leftover"]
        with pytest.raises(ValueError, match="has no batches"):
            FitsArray.restore(path.name)
        assert clean() == 5
        assert not path.exists()


def test_folder_size_skips_files_deleted_meanwhile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "kept").write_bytes(b"123")
    (tmp_path / "gone").write_bytes(b"12345")
    is_file = Path.is_file

    def is_file_then_delete(path: Path) -> bool:
        found = is_file(path)
        if path.name == "gone":
            path.unlink()
        return found

    monkeypatch.setattr(Path, "is_file", is_file_then_delete)
    assert temp._folder_size(tmp_path) == 3


# ----- the disk check -------------------------------------------------------------------


def test_disk_check(temp_folder: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    assert temp.disk_check() is None  # no temp folder yet
    old = _leftover(temp_folder)
    used = temp._folder_size(old)
    usage = SimpleNamespace(total=used * 10, free=used // 2)
    monkeypatch.setattr(temp.psutil, "disk_usage", lambda path: usage)
    told: list[str] = []
    monkeypatch.setattr(temp, "on_disk_notice", told.append)
    with caplog.at_level(logging.WARNING, logger="myraflib.temp"):
        message = temp.disk_check()
    assert told == [message]
    assert message is not None and message.startswith("Disk 95% full. MYRaf leftovers use 10% (")
    assert message.endswith("Cleaning would bring free space from 5% to 15%.") and message in caplog.text
    usage.free = used * 5  # plenty of free space
    assert temp.disk_check() is None
    usage.free, usage.total = used // 2, used * 100  # leftovers too small to matter
    assert temp.disk_check() is None
    usage.total = 0
    assert temp.disk_check() is None


def test_size_text() -> None:
    assert temp.size_text(512) == "512 B"
    assert temp.size_text(2048) == "2.0 KB"
    assert temp.size_text(5 * 1024**3) == "5.0 GB"
    assert temp.size_text(3 * 1024**4) == "3072.0 GB"

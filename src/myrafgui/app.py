"""Entry point of the MYRaf desktop app, started by ``myraf gui``."""

from __future__ import annotations

import gc
import importlib.util
import logging
import logging.handlers
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from myrafgui.main_window import MainWindow

INSTALL_HINT = 'The MYRaf GUI needs extra packages. Install them with: pip install "myraf[gui]"'

REQUIRED_MODULES = ("PySide6", "ginga", "qt_themes")

PACKAGES = ("myraflib", "myrafgui")  # whose loggers write to the log
LOG_FILE = "myraf.log"
LOG_BACKUPS = 2  # full logs kept, as myraf.log.1 (the newest) and myraf.log.2
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"  # the Log window finds the entries by it
DEFAULT_LEVEL = "INFO"

logger = logging.getLogger(__name__)


def missing_modules() -> list[str]:
    """Return the GUI packages that are not installed."""
    return [name for name in REQUIRED_MODULES if importlib.util.find_spec(name) is None]


def setup_logging() -> logging.Handler:
    """Send MYRaf's log to ``myraf.log`` in the settings folder, at the ``log.level`` setting; return the handler.

    Where that file cannot be written, the log goes to the terminal. Only the ``myraflib`` and ``myrafgui``
    loggers are set up, not the root logger, so other libraries' logging is left alone. Called once, by
    :func:`main`.
    """
    from myraflib.config import config

    handler: logging.Handler
    problem = None
    try:
        config.folder.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(config.folder / LOG_FILE, maxBytes=2_000_000,
                                                       backupCount=LOG_BACKUPS, encoding="utf-8")
    except OSError as exc:
        handler, problem = logging.StreamHandler(), exc
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    for name in PACKAGES:
        logging.getLogger(name).addHandler(handler)
    apply_log_level()
    if problem is not None:
        logger.warning("the log is not kept in a file: %s", problem)
    return handler


def apply_log_level() -> None:
    """Make MYRaf's loggers follow the ``log.level`` setting; one that is not a level counts as the default."""
    from myraflib.config import config

    level = str(config.get("log.level")).upper()
    known = level in logging.getLevelNamesMapping()
    for name in PACKAGES:
        logging.getLogger(name).setLevel(level if known else DEFAULT_LEVEL)
    if not known:
        logger.warning("unknown log level %r: using %s", level, DEFAULT_LEVEL)


def create_window() -> MainWindow:
    """Start Qt (if needed), apply the theme, clean leftovers, and return the main window (not shown).

    When leftovers are kept and fill the disk, the window says so (``temp.disk_check``).
    """
    from PySide6 import QtWidgets

    from myrafgui import garbage, settings
    from myrafgui.main_window import MainWindow, icon
    from myraflib import temp

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    garbage.keep_on_main_thread(app)
    if isinstance(app, QtWidgets.QApplication):
        app.setApplicationName("MYRaf")
        app.setWindowIcon(icon())
    settings.apply_theme()
    temp.auto_clean()
    window = MainWindow()
    temp.disk_check()  # its message goes to the window
    return window


def main() -> int:
    """Start the MYRaf GUI and return its exit code."""
    if missing_modules():
        print(INSTALL_HINT, file=sys.stderr)
        return 1
    from PySide6 import QtWidgets

    setup_logging()
    window = create_window()
    window.show()
    gc.freeze()  # what is loaded now stays to the end, so collections need not look through it
    logger.info("MYRaf GUI started")
    return QtWidgets.QApplication.exec()

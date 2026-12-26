"""The main window: tool panel and file tree on the left, the MDI area on the right, menu bar and status bar.

The tool panel and the menus Calibrate, Geometry, Measure, Header and Tools
show the same actions, made from :data:`myrafgui.tools.GROUPS`.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import Any, TypeVar

from PySide6 import QtCore, QtGui, QtWidgets

from myrafgui import picture, references, settings, style
from myrafgui.app import apply_log_level
from myrafgui.compare import CompareViewer
from myrafgui.filetree import FileTree
from myrafgui.forms.about import AboutDialog
from myrafgui.hedit import HeditWindow
from myrafgui.importing import FILE_FILTER, ImportDialog, read_in_background
from myrafgui.jobs import Job, Jobs
from myrafgui.marks import Layers
from myrafgui.messages import error_text
from myrafgui.palette import CommandPalette, entries
from myrafgui.results import ResultWindow
from myrafgui.statusbar import StatusBar
from myrafgui.titles import MaximisedButtons, SubWindow
from myrafgui.tools import GROUPS, Tool
from myrafgui.ui.ui_main_window import Ui_MainWindow
from myrafgui.viewer import Viewer
from myrafgui.widgets import Toaster, ask_where
from myraflib import temp, version_string
from myraflib.config import config
from myraflib.errors import ConfigError

logger = logging.getLogger(__name__)

Window = TypeVar("Window", bound=QtWidgets.QWidget)
AnyViewer = TypeVar("AnyViewer", bound=Viewer)


def icon() -> QtGui.QIcon:
    """Return MYRaf's logo (package data)."""
    with resources.as_file(resources.files("myrafgui") / "assets" / "myraf.png") as path:
        return QtGui.QIcon(str(path))


class MainWindow(QtWidgets.QMainWindow):
    """MYRaf's window. Library calls run through :attr:`jobs`, one at a time, off the main thread."""

    files_changed = QtCore.Signal(list)  # paths MYRaf changed: windows showing their headers read them again
    settings_changed = QtCore.Signal(str)  # a setting's key: windows showing the setting too read it again
    observatories_changed = QtCore.Signal()  # the user's own: forms offering observatories list them again
    disk_low = QtCore.Signal(str)  # the disk check's message, from any thread

    def __init__(self) -> None:
        super().__init__()
        self.ui = Ui_MainWindow()
        self.ui.setupUi(self)
        self.setWindowIcon(icon())
        self.setWindowTitle(f"MYRaf {version_string()}")
        self.jobs = Jobs(self)
        self.layers = Layers(self)  # the marks of result tables, drawn by every viewer
        self.files = FileTree(self.ui.fileTree, self)
        self.files.display_requested.connect(self.display)
        self.status = StatusBar(self.ui.statusbar, self.jobs)
        self.tools: dict[str, QtGui.QAction] = {}
        self.group_buttons: dict[str, QtWidgets.QToolButton] = {}
        self._fill_menus()
        MaximisedButtons(self.ui.menubar)
        self.ui.mdi.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.ui.mdi.customContextMenuRequested.connect(self._mdi_menu)
        self.ui.mdi.subWindowActivated.connect(lambda window: self.status.show_cursor())
        self.ui.actionImport.triggered.connect(lambda checked=False: self.import_files())
        self.ui.dockFiles.setTitleBarWidget(QtWidgets.QWidget())  # no title bar: the tree starts at the top
        if not settings.restore_window(self):
            self.resize(1280, 800)
        self.ui.actionFullScreen.setChecked(self.isFullScreen())
        self.ui.actionTabs.setChecked(bool(config.get("gui.tabs")))
        self.settings_changed.connect(self._setting_changed)
        self.disk_notice: Toaster | None = None
        self.disk_low.connect(self.show_disk_notice)
        self._tell_disk = self.disk_low.emit
        temp.on_disk_notice = self._tell_disk

    # ----- menus and the tool panel -------------------------------------------

    def _fill_menus(self) -> None:
        """Add the tools to their menus and the tool panel, the file tree's actions, and connect the fixed ones."""
        ui, files = self.ui, self.files
        menus = {"Calibrate": ui.menuCalibrate, "Geometry": ui.menuGeometry, "Measure": ui.menuMeasure,
                 "Header": ui.menuHeader, "Tools": ui.menuTools}
        for group, tools in GROUPS.items():
            menu = menus[group]
            menu.setToolTipsVisible(True)
            for tool in tools:
                self.tools[tool.name] = self._tool_action(tool)
                menu.addAction(self.tools[tool.name])
            button = QtWidgets.QToolButton(ui.toolPanel)
            button.setText(group)
            button.setToolTip(f"{group}: " + ", ".join(tool.name for tool in tools))
            button.setMenu(menu)
            button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
            button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
            ui.toolPanel.addWidget(button)
            self.group_buttons[group] = button
        self._draw_icons()
        ui.menuEdit.addActions([files.rename_action, files.merge_action, files.group_by_action, files.remove_action])
        ui.menuView.insertActions(ui.actionSavePicture, [files.display_action, files.compare_action])
        ui.menuView.insertAction(ui.actionFullScreen, ui.toolPanel.toggleViewAction())
        ui.actionQuit.triggered.connect(lambda checked=False: self.close())
        ui.actionSavePicture.triggered.connect(lambda checked=False: self.save_picture())
        ui.actionFullScreen.toggled.connect(self._full_screen)
        ui.actionTile.triggered.connect(lambda checked=False: self.tile())
        ui.actionCascade.triggered.connect(lambda checked=False: self.cascade())
        ui.actionTabs.toggled.connect(self.set_tabs)
        ui.actionCloseWindow.triggered.connect(lambda checked=False: ui.mdi.closeActiveSubWindow())
        ui.actionCloseAll.triggered.connect(lambda checked=False: ui.mdi.closeAllSubWindows())
        ui.actionFindTool.triggered.connect(lambda checked=False: self.find_tool())
        ui.actionAbout.triggered.connect(lambda checked=False: self.about())

    def _tool_action(self, tool: Tool) -> QtGui.QAction:
        """Return the action that opens ``tool``."""
        action = QtGui.QAction(tool.name, self)
        action.setToolTip(tool.about)
        if tool.shortcut:
            action.setShortcut(QtGui.QKeySequence(tool.shortcut))
        action.triggered.connect(lambda checked=False: tool.open(self))
        return action

    def _draw_icons(self) -> None:
        """Draw the tool panel's icons in the theme's text colour."""
        for group, button in self.group_buttons.items():
            button.setIcon(style.tool_icon(f"{group.lower()}.svg"))

    def _setting_changed(self, key: str) -> None:
        """Apply a setting that takes effect at once; most are read when they are next used."""
        if key == "gui.theme":
            self.apply_theme()
        elif key == "log.level":
            apply_log_level()

    def apply_theme(self) -> None:
        """Apply the theme of the settings, also to what is open now."""
        settings.apply_theme()
        self._draw_icons()
        self.ui.mdi.setBackground(self.palette().brush(QtGui.QPalette.ColorRole.Dark))  # Qt sets it only at the start
        for window in self.ui.mdi.subWindowList():
            if callable(retheme := getattr(window.widget(), "retheme", None)):  # it draws in the theme's colours
                retheme()

    def _full_screen(self, on: bool) -> None:
        full = QtCore.Qt.WindowState.WindowFullScreen
        self.setWindowState(self.windowState() | full if on else self.windowState() & ~full)

    def find_tool(self) -> CommandPalette:
        """Open the command palette (Ctrl+K) over the menu bar's actions."""
        palette = CommandPalette(self, entries(self.ui.menubar, skip=self.ui.actionFindTool))
        palette.open()
        return palette

    def about(self) -> AboutDialog:
        """Show the version, the authors, the licence and links."""
        dialog = AboutDialog(self)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()
        return dialog

    # ----- the MDI area -----------------------------------------------------

    def add_window(self, widget: QtWidgets.QWidget, title: str, width: int = 0,
                   height: int = 0) -> QtWidgets.QMdiSubWindow:
        """Show ``widget`` as a window in the MDI area and return it. Without a size, it gets the one it asks for.

        It is no larger than the area, unless it needs more, and stands where it covers the others least.
        """
        window = SubWindow()
        window.setWidget(widget)
        if width and height:
            size = QtCore.QSize(width, height)
            if self.ui.mdi.isVisible():
                size = size.boundedTo(self.ui.mdi.viewport().size()).expandedTo(window.minimumSizeHint())
            window.resize(size)
        self.ui.mdi.addSubWindow(window)  # it gets its place here, so its size comes before
        window.setWindowTitle(title)
        window.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        for action in window.systemMenu().actions():  # Qt gives each window its own Ctrl+W: it is in our Window menu
            action.setShortcuts([])
        window.show()
        return window

    def display(self, paths: Sequence[str | Path], title: str, new: bool = True) -> Viewer:
        """Show ``paths`` in a viewer: a new one, or the active one when ``new`` is false and there is one."""
        active = self.ui.mdi.activeSubWindow()
        viewer = active.widget() if active is not None else None
        if not new and active is not None and isinstance(viewer, Viewer) and not isinstance(viewer, CompareViewer):
            viewer.set_frames(paths)
            active.setWindowTitle(title)
            return viewer
        viewer = self._connected(Viewer(paths))
        frame = self.style().pixelMetric(QtWidgets.QStyle.PixelMetric.PM_MdiSubWindowFrameWidth)
        width = max(640, viewer.sizeHint().width() + 2 * frame)  # with a large font, its parts need more
        self.add_window(viewer, title, width, 860)  # tall enough for a square image under the info and buttons
        return viewer

    def compare(self, first: str | Path, second: str | Path) -> CompareViewer:
        """Show two files side by side in a new window."""
        viewer = self._connected(CompareViewer(first, second))
        self.add_window(viewer, viewer.windowTitle(), 960, 720)
        return viewer

    def _connected(self, viewer: AnyViewer) -> AnyViewer:
        """Return the new ``viewer``, with the marks of the tables and a line to the status bar and the settings."""
        viewer.show_layers(self.layers)
        viewer.cursor_moved.connect(self.status.show_cursor)
        viewer.value_changed.connect(self.status.show_value)
        viewer.chosen.connect(lambda key, value: self.store({key: value}))
        viewer.save_requested.connect(lambda: self.save_picture(viewer))
        return viewer

    def save_picture(self, viewer: Viewer | None = None) -> Path | None:
        """Ask for a file and write what ``viewer`` shows (default: the one used last); return the file, if any."""
        viewer = viewer or self.last_viewer()
        if viewer is None:
            self.show_message("Save picture: open an image first", error=True)
            return None
        try:
            shown = viewer.picture()
        except ValueError as exc:
            self.show_error("Save picture", exc)
            return None
        path = ask_where(self, viewer, "Save picture", viewer.picture_name(), picture.FORMATS)
        if path is None:
            return None
        try:
            picture.write(shown, path, viewer.windowTitle() or path.stem)
        except OSError as exc:
            self.show_error("The picture cannot be saved", exc)
            return None
        self.show_message(f"Saved {path.name}")
        return path

    def last_viewer(self) -> Viewer | None:
        """Return the viewer used last, or ``None`` when none is open."""
        order = QtWidgets.QMdiArea.WindowOrder.ActivationHistoryOrder
        viewers = [window.widget() for window in self.ui.mdi.subWindowList(order)]
        return next((viewer for viewer in reversed(viewers) if isinstance(viewer, Viewer)), None)

    def viewer_of(self, path: Path) -> Viewer | None:
        """Return the viewer used last among those with ``path`` as a frame, or ``None``."""
        order = QtWidgets.QMdiArea.WindowOrder.ActivationHistoryOrder
        viewers = [window.widget() for window in self.ui.mdi.subWindowList(order)]
        return next((viewer for viewer in reversed(viewers) if isinstance(viewer, Viewer) and path in viewer.paths),
                    None)

    def activate(self, widget: QtWidgets.QWidget) -> None:
        """Bring the window of ``widget`` to the front."""
        for window in self.ui.mdi.subWindowList():
            if window.widget() is widget:
                self.ui.mdi.setActiveSubWindow(window)

    def open_tool(self, name: str) -> object:
        """Open the tool called ``name`` (see :data:`myrafgui.tools.GROUPS`) and return its window."""
        return next(tool.open for tools in GROUPS.values() for tool in tools if tool.name == name)(self)

    def open_once(self, kind: type[Window], title: str, width: int = 620, height: int = 620) -> Window:
        """Open the one window of ``kind`` (made as ``kind(self)``), or bring it to the front."""
        for window in self.ui.mdi.subWindowList():
            widget = window.widget()
            if isinstance(widget, kind):
                window.showNormal()
                self.ui.mdi.setActiveSubWindow(window)
                return widget
        made = kind(self)
        self.add_window(made, title, width, height)
        return made

    def open_hedit(self) -> HeditWindow:
        """Open the one Hedit window, or bring it to the front; it follows the file tree."""
        return self.open_once(HeditWindow, "Hedit")

    def show_table(self, table: Any, title: str) -> ResultWindow:
        """Show a result table in a new window."""
        results = ResultWindow(self, table, title)
        self.add_window(results, title, 620 if results.marks is None else 760, 420)  # room for its buttons
        return results

    def viewers(self) -> list[Viewer]:
        """Return the open viewers."""
        widgets = [window.widget() for window in self.ui.mdi.subWindowList()]
        return [widget for widget in widgets if isinstance(widget, Viewer)]

    def tile(self) -> None:
        """Lay the windows out side by side (leaving the tabs), with scroll bars where there is too little room."""
        self.ui.actionTabs.setChecked(False)
        self.ui.mdi.tileSubWindows()

    def cascade(self) -> None:
        """Lay the windows out one over the other (leaving the tabs)."""
        self.ui.actionTabs.setChecked(False)
        self.ui.mdi.cascadeSubWindows()

    def set_tabs(self, on: bool) -> None:
        """Show the windows as tabs, or as windows again; kept in the settings."""
        mode = QtWidgets.QMdiArea.ViewMode
        self.ui.mdi.setViewMode(mode.TabbedView if on else mode.SubWindowView)
        self.ui.mdi.setTabsClosable(True)
        self.store({"gui.tabs": on})

    def _mdi_menu(self, position: QtCore.QPoint) -> None:
        """Right click on the empty MDI area: Tile, Cascade, Tabs."""
        if self.ui.mdi.viewport().childAt(position) is not None:
            return  # on a window
        menu = QtWidgets.QMenu(self)
        menu.addActions([self.ui.actionTile, self.ui.actionCascade, self.ui.actionTabs])
        self.show_menu(menu, self.ui.mdi.viewport().mapToGlobal(position))

    def show_menu(self, menu: QtWidgets.QMenu, position: QtCore.QPoint) -> None:
        """Open a context menu and wait for the choice (tests replace this)."""
        menu.exec(position)

    # ----- files ------------------------------------------------------------

    def import_files(self, paths: Sequence[str | Path] | None = None) -> ImportDialog | None:
        """Import files into a new group (asking which, when ``paths`` is not given); return the import dialog."""
        if paths is None:
            chosen, _ = QtWidgets.QFileDialog.getOpenFileNames(self, "Import files", "", FILE_FILTER)
            paths = chosen
        if not paths:
            return None
        dialog = ImportDialog(self, [Path(path) for path in paths])
        dialog.start()
        return dialog

    def refresh_files(self, paths: Sequence[Path]) -> Job:
        """The files changed on disk: viewers show them again, and the tree's statistics are read again.

        ``paths`` are images, or files with any number of them.
        """
        shown = [path for group in self.files.groups() for path in self.files.paths(group)]
        paths = references.in_files(paths, shown + [path for viewer in self.viewers() for path in viewer.paths])
        for viewer in self.viewers():
            viewer.reload(paths)
        self.files_changed.emit(list(paths))
        return read_in_background(self, paths, self.files.update_stats)

    def add_files(self, paths: Sequence[Path], name: str) -> Job | None:
        """Add a group ``name`` of files an operation made, once their statistics are read in the background."""
        if not paths:
            return None
        return read_in_background(self, paths, lambda read: self.files.add_group(read, name))

    # ----- messages ---------------------------------------------------------

    def show_message(self, message: str, error: bool = False) -> Toaster:
        """Show a short message over the MDI area (errors in red); it also goes to the log."""
        (logger.error if error else logger.info)("%s", message)
        return Toaster.show_message(self.ui.mdi, message, error=error)

    def show_error(self, what: str, exc: BaseException) -> Toaster:
        """Show that ``what`` went wrong, and why."""
        return self.show_message(f"{what}: {error_text(exc)}", error=True)

    def show_disk_notice(self, message: str) -> None:
        """Say that MYRaf's leftovers fill the disk, and offer Analyze storage; once while MYRaf runs."""
        if self.disk_notice is None:
            self.disk_notice = Toaster.show_message(self.ui.mdi, message, buttons=(
                ("Analyze storage", lambda: self.open_tool("Analyze storage")), ("Not now", lambda: None)))

    # ----- settings ---------------------------------------------------------

    def change_setting(self, key: str, value: Any) -> None:
        """Store a setting, and tell the windows when that changes it."""
        before = config.get(key)
        if value != before and config.set(key, value) != before:
            self.settings_changed.emit(key)

    def store(self, values: Mapping[str, Any]) -> bool:
        """Store settings by their keys; when they cannot be written, a message says so and this returns ``False``.

        A value that does not fit its setting is left out: a field that is not in use may hold any text.
        """
        for key, value in values.items():
            try:
                self.change_setting(key, value)
            except ConfigError as exc:
                logger.info("setting not stored: %s", exc)
            except OSError as exc:  # nor can the others
                self.show_error("The settings cannot be stored", exc)
                return False
        return True

    # ----- closing ----------------------------------------------------------

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802 (Qt's name)
        """Stop a running job (what it finished is kept) and store the window's layout."""
        if self.jobs.busy():
            self.jobs.stop_all()
            self.jobs.wait(10000)
        try:
            settings.save_window(self)
        except OSError as exc:  # it closes all the same
            logger.warning("the window's layout is not stored: %s", exc)
        if temp.on_disk_notice is self._tell_disk:
            temp.on_disk_notice = None
        super().closeEvent(event)

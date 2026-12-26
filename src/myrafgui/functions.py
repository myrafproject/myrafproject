from logging import getLogger, Logger
from pathlib import Path
from PyQt5.QtWidgets import QMessageBox, QTreeWidgetItem, QDialog, QVBoxLayout, QListWidget, QDialogButtonBox

from myraflib import Fits
from myrafgui.worker import work

SCHEMA = {"primary": "#F5AE71"}

from PyQt5 import QtCore, QtWidgets, QtGui
import sys


class QToaster(QtWidgets.QFrame):
    closed = QtCore.pyqtSignal()

    def __init__(self, *args, **kwargs):
        super(QToaster, self).__init__(*args, **kwargs)
        QtWidgets.QHBoxLayout(self)

        self.setSizePolicy(QtWidgets.QSizePolicy.Maximum,
                           QtWidgets.QSizePolicy.Maximum)

        self.setStyleSheet('''
            QToaster {
                border: 1px solid black;
                border-radius: 0px; 
                color: rgb(255, 255, 255);
                background-color: rgb(57, 66, 81);
            }
        ''')

        self.timer = QtCore.QTimer(singleShot=True, timeout=self.hide)

        if self.parent():
            self.opacityEffect = QtWidgets.QGraphicsOpacityEffect(opacity=0)
            self.setGraphicsEffect(self.opacityEffect)
            self.opacityAni = QtCore.QPropertyAnimation(self.opacityEffect, b'opacity')
            self.parent().installEventFilter(self)
        else:
            self.opacityAni = QtCore.QPropertyAnimation(self, b'windowOpacity')
        self.opacityAni.setStartValue(0.)
        self.opacityAni.setEndValue(1.)
        self.opacityAni.setDuration(100)
        self.opacityAni.finished.connect(self.checkClosed)

        self.corner = QtCore.Qt.TopLeftCorner
        self.margin = 10

    def checkClosed(self):
        if self.opacityAni.direction() == self.opacityAni.Backward:
            self.close()

    def restore(self):
        self.timer.stop()
        self.opacityAni.stop()
        if self.parent():
            self.opacityEffect.setOpacity(1)
        else:
            self.setWindowOpacity(1)

    def hide(self):
        self.opacityAni.setDirection(self.opacityAni.Backward)
        self.opacityAni.setDuration(500)
        self.opacityAni.start()

    def eventFilter(self, source, event):
        if source == self.parent() and event.type() == QtCore.QEvent.Resize:
            self.opacityAni.stop()
            parentRect = self.parent().rect()
            geo = self.geometry()
            if self.corner == QtCore.Qt.TopLeftCorner:
                geo.moveTopLeft(
                    parentRect.topLeft() + QtCore.QPoint(self.margin, self.margin))
            elif self.corner == QtCore.Qt.TopRightCorner:
                geo.moveTopRight(
                    parentRect.topRight() + QtCore.QPoint(-self.margin, self.margin))
            elif self.corner == QtCore.Qt.BottomRightCorner:
                geo.moveBottomRight(
                    parentRect.bottomRight() + QtCore.QPoint(-self.margin, -self.margin))
            else:
                geo.moveBottomLeft(
                    parentRect.bottomLeft() + QtCore.QPoint(self.margin, -self.margin))
            self.setGeometry(geo)
            self.restore()
            self.timer.start()
        return super(QToaster, self).eventFilter(source, event)

    def enterEvent(self, event):
        self.restore()

    def leaveEvent(self, event):
        self.timer.start()

    def closeEvent(self, event):
        self.deleteLater()

    def resizeEvent(self, event):
        super(QToaster, self).resizeEvent(event)
        if not self.parent():
            path = QtGui.QPainterPath()
            path.addRoundedRect(QtCore.QRectF(self.rect()).translated(-.5, -.5), 4, 4)
            self.setMask(QtGui.QRegion(path.toFillPolygon(QtGui.QTransform()).toPolygon()))
        else:
            self.clearMask()

    @staticmethod
    def show_message(parent, message,
                     icon=QtWidgets.QStyle.SP_MessageBoxInformation,
                     corner=QtCore.Qt.TopLeftCorner, margin=10, closable=True,
                     timeout=5000, desktop=False, parentWindow=True):

        if parent and parentWindow:
            parent = parent.window()

        if not parent or desktop:
            self = QToaster(None)
            self.setWindowFlags(self.windowFlags() | QtCore.Qt.FramelessWindowHint |
                                QtCore.Qt.BypassWindowManagerHint)
            self.__self = self

            currentScreen = QtWidgets.QApplication.primaryScreen()
            if parent and parent.window().geometry().size().isValid():
                reference = parent.window().geometry()
            else:
                reference = QtCore.QRect(
                    QtGui.QCursor.pos() - QtCore.QPoint(1, 1),
                    QtCore.QSize(3, 3))
            maxArea = 0
            for screen in QtWidgets.QApplication.screens():
                intersected = screen.geometry().intersected(reference)
                area = intersected.width() * intersected.height()
                if area > maxArea:
                    maxArea = area
                    currentScreen = screen
            parentRect = currentScreen.availableGeometry()
        else:
            self = QToaster(parent)
            parentRect = parent.rect()

        self.timer.setInterval(timeout)

        self.label = QtWidgets.QLabel(message)
        self.label.setStyleSheet("color: rgb(255, 255, 255);")
        font = QtGui.QFont()
        # font.setFamily("IRANYekanWeb")
        font.setPointSize(12)
        font.setWeight(100)
        self.label.setFont(font)
        self.layout().addWidget(self.label)

        if closable:
            self.closeButton = QtWidgets.QToolButton()
            self.layout().addWidget(self.closeButton)
            closeIcon = self.style().standardIcon(
                QtWidgets.QStyle.SP_TitleBarCloseButton)
            self.closeButton.setIcon(closeIcon)
            self.closeButton.setAutoRaise(True)
            self.closeButton.clicked.connect(self.close)

        self.timer.start()

        self.raise_()
        self.adjustSize()

        self.corner = corner
        self.margin = margin

        geo = self.geometry()
        if corner == QtCore.Qt.TopLeftCorner:
            geo.moveTopLeft(
                parentRect.topLeft() + QtCore.QPoint(margin, margin))
        elif corner == QtCore.Qt.TopRightCorner:
            geo.moveTopRight(
                parentRect.topRight() + QtCore.QPoint(-margin, margin))
        elif corner == QtCore.Qt.BottomRightCorner:
            geo.moveBottomRight(
                parentRect.bottomRight() + QtCore.QPoint(-margin, -margin))
        else:
            geo.moveBottomLeft(
                parentRect.bottomLeft() + QtCore.QPoint(margin, -margin))

        self.setGeometry(geo)
        self.show()
        self.opacityAni.start()


class MultiSelectDialog(QDialog):
    def __init__(self, items, parent=None):
        super().__init__(parent)
        self.selected_items = []

        self.setWindowTitle('Select Items')

        layout = QVBoxLayout(self)

        self.list_widget = QListWidget(self)
        self.list_widget.addItems(items)
        self.list_widget.setSelectionMode(QListWidget.MultiSelection)
        layout.addWidget(self.list_widget)

        self.button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)
        layout.addWidget(self.button_box)

    def accept(self):
        self.selected_items = [item.text() for item in self.list_widget.selectedItems()]
        super().accept()


class CustomQTreeWidgetItem(QTreeWidgetItem):
    def __hash__(self):
        return id(self)


class GUIFunctions:
    def __init__(self, parent: QtWidgets.QMainWindow, logger: Logger=None):

        if logger is None:
            self.logger = getLogger(__file__)
        else:
            self.logger = logger

        self.parent = parent

    def error(self, text):
        QMessageBox.critical(self.parent, "MYRaf", text)

    def warning(self, text):
        QMessageBox.warning(self.parent, "MYRaf", text)

    def get_file(self, caption, file_type=None):
        try:
            if file_type is not None:
                file_type_to_use = file_type
            else:
                file_type_to_use = "fits, fit, fts (*.fits *.fit *.fts)"

            file, _ = QtWidgets.QFileDialog.getOpenFileName(self.parent, caption, '', file_type_to_use)
            return file
        except Exception as e:
            self.logger.error(e)
            self.toast(str(e))
            return ""

    def get_files(self, caption, file_type=None):
        try:
            if file_type is not None:
                file_type_to_use = file_type
            else:
                file_type_to_use = "fits, fit, fts (*.fits *.fit *.fts)"

            files, _ = QtWidgets.QFileDialog.getOpenFileNames(self.parent, caption, '', file_type_to_use)
            return files
        except Exception as e:
            self.logger.error(e)
            self.toast(str(e))
            return []

    def get_directory(self,  caption):
        try:
            directory = QtWidgets.QFileDialog.getExistingDirectory(self.parent, caption)
            return directory
        except Exception as e:
            self.logger.error(e)
            self.toast(str(e))
            return ""

    def save_file(self,  caption, file_type_to_use):
        file, _ = QtWidgets.QFileDialog.getSaveFileName(self.parent, caption, filter=file_type_to_use)

        return file

    def do(self, form, title, function, jobs, names):
        """Do the jobs in the background, and tell the user how many failed. Returns what the others gave."""
        done = work(form, title, function, jobs, names)
        for number, error in done.errors:
            self.logger.warning(f"{names[number]}: {error}")

        if done.errors:
            self.toast(f"There were problems with {len(done.errors)} files.\nCheck logs.")

        return done.results

    def do_one(self, form, title, function, *args):
        """
        Do one thing in the background that writes no file the user knows, so that Abort need not wait for it.
        Returns None if it was aborted, or if it failed, which the user is told.
        """
        done = work(form, title, function, [args], can_leave=True)
        for _, error in done.errors:
            self.logger.warning(error)
            self.error(str(error))

        return done.results[0] if done.results else None

    def make_images(self, form, title, group, directory, fits_array, function, *others):
        """
        Make a new image of each one in the background and list them as a group.

        `function` gets the image, the path to write and an item of each of `others`, and returns the new `Fits`.
        """
        names = [fits.file.name for fits in fits_array]
        outputs = [Path(directory).absolute() / name for name in names]

        existing = sum(output.exists() for output in outputs)
        if existing and not self.ask("MYRaf", f"{existing} of these files are in the folder already.\nReplace them?"):
            return

        described = self.do(
            form, title, lambda *job: self.describe(function(*job)),
            list(zip(fits_array, map(str, outputs), *others)), names
        )
        self.add_group(self.parent.treeWidget, group, described)

    @staticmethod
    def describe(fits):
        """What the list shows of an image: its name, and the folder and statistics below it."""
        statistics = fits.imstat().iloc[0].items()
        return fits.file.name, [
            ("Path", str(fits.file.resolve().parent)), *((key.capitalize(), f"{value:.2f}") for key, value in statistics)
        ]

    @staticmethod
    def add_group(device, group, described):
        if not described:
            return

        group_layer = CustomQTreeWidgetItem(device, [group])
        group_layer.setFirstColumnSpanned(True)
        for name, rows in described:
            file_name_layer = CustomQTreeWidgetItem(group_layer, [name])
            file_name_layer.setFirstColumnSpanned(True)
            for row in rows:
                item = CustomQTreeWidgetItem(file_name_layer, list(row))
                item.setFlags(QtCore.Qt.ItemIsEnabled)

    def add_to_files(self, images_to_add, device, grp="Group"):
        described = self.do(
            self.parent, "Adding files ...", lambda file: self.describe(Fits.from_path(file)),
            [(file,) for file in images_to_add], [Path(file).name for file in images_to_add]
        )
        self.add_group(device, grp, described)

    def get_selected_files(self, tree_widget):
        selected_items_dict = {}

        def traverse_item(item: QTreeWidgetItem):
            if item.isSelected():
                selected_items_dict[item] = []
                child_count = item.childCount()
                for i in range(child_count):
                    child = item.child(i)
                    selected_items_dict[item].append(child)
            else:
                child_selected = []
                child_count = item.childCount()
                for i in range(child_count):
                    child = item.child(i)
                    if child.isSelected():
                        child_selected.append(child)
                if child_selected:
                    selected_items_dict[item] = child_selected

        root_count = tree_widget.topLevelItemCount()
        for i in range(root_count):
            root = tree_widget.topLevelItem(i)
            traverse_item(root)

        return selected_items_dict

    def remove_from_files(self, tree_widget):
        selected_items_dict = self.get_selected_files(tree_widget)
        for parent, children in selected_items_dict.items():
            for child in children:
                parent.removeChild(child)

            if parent.childCount() == 0:
                tree_widget.takeTopLevelItem(tree_widget.indexOfTopLevelItem(parent))

    def get_number(self, caption, text, min_val=0, max_val=100, step_val=1, default=0):
        number, ok = QtWidgets.QInputDialog.getInt(
            self.parent, caption, text, min=min_val, max=max_val, step=step_val, value=default
        )
        return number, ok

    def get_text(self,  caption: str, text: str, default: str = None):
        text, ok = QtWidgets.QInputDialog.getText(self.parent, caption, text, text=default)
        return text, ok

    def get_item(self,  caption, label, items):
        item, ok = QtWidgets.QInputDialog.getItem(self.parent, caption, label, items)
        return item, ok

    def ask(self,  caption, question):
        answer = QtWidgets.QMessageBox.question(self.parent, caption, question,
                                                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                                                QtWidgets.QMessageBox.No)

        return answer == QtWidgets.QMessageBox.Yes

    def add_to_combo(self, combo_widget, items):
        combo_widget.addItems(items)

    def clear_table(self, table_widget):
        while table_widget.rowCount() > 0:
            table_widget.removeRow(0)

    def get_from_table(self, table_widget):
        number_of_rows = table_widget.rowCount()
        number_of_columns = table_widget.columnCount()
        ret = []
        if number_of_rows > 0 and number_of_columns > 0:
            for i in range(number_of_rows):
                row = []
                for j in range(number_of_columns):
                    row.append(table_widget.item(i, j).text())

                ret.append(row)

            return ret

        return []

    def get_from_table_selected(self, table_widget):
        ret = []
        for i in table_widget.selectionModel().selectedRows():
            row = []
            for j in range(table_widget.columnCount()):
                row.append(table_widget.item(i.row(), j).text())
            ret.append(row)

        return ret

    def add_to_table(self, table_widget, data):
        for line in data:
            row_position = table_widget.rowCount()
            table_widget.insertRow(row_position)
            for it, value in enumerate(line):
                table_widget.setItem(row_position, it, QtWidgets.QTableWidgetItem(str(value)))

    def remove_from_table(self, table_widget):
        selected_rows = list(set([index.row() for index in table_widget.selectedIndexes()]))
        selected_rows.sort(reverse=True)
        for row in selected_rows:
            table_widget.removeRow(row)

    def add_to_list(self, list_widget, data):
        it = list_widget.count() - 1
        for x in data:
            it = it + 1
            item = QtWidgets.QListWidgetItem()
            list_widget.addItem(item)
            item = list_widget.item(it)
            item.setText(x)

    def get_from_list(self, list_widget):
        return [
            list_widget.item(x).text()
            for x in range(list_widget.count())
        ]

    def get_from_list_selected(self, list_widget):
        return [
            x.text()
            for x in list_widget.selectedItems()
        ]

    def remove_from_list(self, list_widget):
        for x in list_widget.selectedItems():
            list_widget.takeItem(list_widget.row(x))

    def toast(self, message,
              icon=QtWidgets.QStyle.SP_MessageBoxInformation,
              corner=QtCore.Qt.BottomRightCorner, margin=10, closable=True,
              timeout=5000, desktop=False, parentWindow=True):

        if self.parent and parentWindow:
            parent = self.parent.window()

        if not parent or desktop:
            toaster = QToaster(None)
            toaster.setWindowFlags(toaster.windowFlags() | QtCore.Qt.FramelessWindowHint |
                                   QtCore.Qt.BypassWindowManagerHint)

            toaster.__self = toaster

            currentScreen = QtWidgets.QApplication.primaryScreen()
            if parent and parent.window().geometry().size().isValid():
                reference = parent.window().geometry()
            else:
                reference = QtCore.QRect(
                    QtGui.QCursor.pos() - QtCore.QPoint(1, 1),
                    QtCore.QSize(3, 3))
            maxArea = 0
            for screen in QtWidgets.QApplication.screens():
                intersected = screen.geometry().intersected(reference)
                area = intersected.width() * intersected.height()
                if area > maxArea:
                    maxArea = area
                    currentScreen = screen
            parentRect = currentScreen.availableGeometry()
        else:
            toaster = QToaster(parent)
            parentRect = parent.rect()

        toaster.timer.setInterval(timeout)

        toaster.label = QtWidgets.QLabel(message)
        toaster.label.setStyleSheet("color: rgb(255, 255, 255);")
        font = QtGui.QFont()
        # font.setFamily("IRANYekanWeb")
        font.setPointSize(12)
        font.setWeight(100)
        toaster.label.setFont(font)
        toaster.layout().addWidget(toaster.label)

        if closable:
            toaster.closeButton = QtWidgets.QToolButton()
            toaster.layout().addWidget(toaster.closeButton)
            closeIcon = toaster.style().standardIcon(
                QtWidgets.QStyle.SP_TitleBarCloseButton)
            toaster.closeButton.setIcon(closeIcon)
            toaster.closeButton.setAutoRaise(True)
            toaster.closeButton.clicked.connect(toaster.close)

        toaster.timer.start()

        toaster.raise_()
        toaster.adjustSize()

        toaster.corner = corner
        toaster.margin = margin

        geo = toaster.geometry()
        if corner == QtCore.Qt.TopLeftCorner:
            geo.moveTopLeft(
                parentRect.topLeft() + QtCore.QPoint(margin, margin))
        elif corner == QtCore.Qt.TopRightCorner:
            geo.moveTopRight(
                parentRect.topRight() + QtCore.QPoint(-margin, margin))
        elif corner == QtCore.Qt.BottomRightCorner:
            geo.moveBottomRight(
                parentRect.bottomRight() + QtCore.QPoint(-margin, -margin))
        else:
            geo.moveBottomLeft(
                parentRect.bottomLeft() + QtCore.QPoint(margin, -margin))

        toaster.setGeometry(geo)
        toaster.show()
        toaster.opacityAni.start()

    def collapse_all_children(self, tree_widget):
        top_level_items = self.get_selected_files(tree_widget)
        for top_level_item in top_level_items.keys():
            for i in range(top_level_item.childCount()):
                child_item = top_level_item.child(i)
                tree_widget.collapseItem(child_item)

    def expand_all_children(self, tree_widget):
        top_level_items = self.get_selected_files(tree_widget)
        for top_level_item in top_level_items.keys():
            for i in range(top_level_item.childCount()):
                child_item = top_level_item.child(i)
                tree_widget.collapseItem(child_item)
                tree_widget.expandItem(child_item)
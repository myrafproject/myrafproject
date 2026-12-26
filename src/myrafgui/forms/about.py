"""Help → About MYRaf: the version, the authors, the licence, links, and the versions of what MYRaf runs on."""

from __future__ import annotations

import html
import platform
from importlib import metadata

from PySide6 import QtWidgets

from myrafgui.ui.ui_about import Ui_About
from myraflib import version_string

AUTHORS = ("Mohammad S.Niaei", "Yücel KILIÇ")
HOMEPAGE = "https://github.com/myrafproject/myrafproject"
LINKS = {"Homepage": HOMEPAGE, "Report a problem": f"{HOMEPAGE}/issues",
         "Licence": "https://www.gnu.org/licenses/gpl-3.0.html"}
LIBRARIES = ("astropy", "astroquery", "ccdproc", "photutils", "numpy", "scipy", "scikit-image", "matplotlib",
             "opencv-python-headless", "pillow", "ginga", "PySide6", "qt-themes")


def versions() -> str:
    """Return the versions of MYRaf and of what it runs on, one per line (for a problem report)."""
    lines = [f"MYRaf {version_string()}", f"Python {platform.python_version()} on {platform.platform()}"]
    for name in LIBRARIES:
        try:
            lines.append(f"{name} {metadata.version(name)}")
        except metadata.PackageNotFoundError:
            lines.append(f"{name} (version unknown)")
    return "\n".join(lines)


class AboutDialog(QtWidgets.QDialog):
    """The About window; see the module's description."""

    def __init__(self, window: QtWidgets.QWidget) -> None:
        super().__init__(window)
        self.ui = Ui_About()
        self.ui.setupUi(self)
        ui = self.ui
        self.setWindowTitle("About MYRaf")
        ui.logo.setPixmap(window.windowIcon().pixmap(96, 96))
        ui.title.setText(f'<b style="font-size: 16pt">MYRaf {html.escape(version_string())}</b>'
                         "<p>Astronomical image reduction and photometry, built on astropy.</p>")
        ui.authors.setText(f"By {' and '.join(AUTHORS)}.")
        ui.licence.setText("Free software under the GNU General Public License, version 3. "
                           "It comes with absolutely no warranty.")
        ui.links.setText(" · ".join(f'<a href="{address}">{name}</a>' for name, address in LINKS.items()))
        ui.versions.setPlainText(versions())
        ui.copyButton.clicked.connect(
            lambda checked=False: QtWidgets.QApplication.clipboard().setText(ui.versions.toPlainText()))
        ui.closeButton.clicked.connect(lambda checked=False: self.close())
        ui.closeButton.setDefault(True)

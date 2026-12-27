"""Play and Blink: the frames of a viewer one after the other, or two of them in turn.

While they run, the panner and the magnifier are not redrawn; they catch up at the end.
Each has its own speed, which the field *fps* shows and changes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6 import QtCore

from myraflib.config import config

if TYPE_CHECKING:
    from myrafgui.viewer import Viewer

BLINK_RATE = 2  # switches per second when Blink first starts


class Player(QtCore.QObject):
    """Plays the frames of ``viewer``, or blinks between two of them."""

    def __init__(self, viewer: Viewer) -> None:
        super().__init__(viewer)
        self.viewer = viewer
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.running = ""  # "play" or "blink" while the timer runs
        interval = max(1, int(config.get("display.interval")))
        self.rates = {"play": max(1, min(60, round(1000 / interval))), "blink": BLINK_RATE}  # frames per second
        self._pair = (0, 0)  # the frames Blink switches between
        ui = viewer.ui
        ui.fps.setValue(self.rates["play"])
        ui.play.toggled.connect(self.play)
        ui.blink.toggled.connect(self.blink)
        ui.fps.valueChanged.connect(self._fps_changed)

    @property
    def active(self) -> bool:
        """Whether frames are played or blink now."""
        return self.timer.isActive()

    def play(self, on: bool = True) -> None:
        """Start or stop playing. On the last frame, it starts again from the first, also without Loop."""
        viewer = self.viewer
        if on and not viewer.ui.loop.isChecked() and viewer.index == len(viewer.paths) - 1:
            viewer.show_frame(0)
        self._run("play" if on else "")

    def blink(self, on: bool = True) -> None:
        """Start or stop switching between the frame shown and the next one (the last: the first)."""
        self._run("blink" if on else "")

    def stop(self) -> None:
        """Stop what runs."""
        self._run("")

    def _run(self, what: str) -> None:
        """Run ``"play"`` or ``"blink"``, each at its own speed, or stop (``""``)."""
        ui, was = self.viewer.ui, self.active
        self.running = what if len(self.viewer.paths) > 1 else ""
        ui.fps.blockSignals(True)
        ui.fps.setValue(self.rates[self.running or "play"])
        ui.fps.blockSignals(False)
        if self.running:
            self._pair = (self.viewer.index, (self.viewer.index + 1) % len(self.viewer.paths))
            self.timer.start(round(1000 / self.rates[self.running]))
        else:
            self.timer.stop()
            if was:
                self.viewer.panels.refresh()
        for button, name in ((ui.play, "play"), (ui.blink, "blink")):
            button.blockSignals(True)
            button.setChecked(self.running == name)
            button.blockSignals(False)
        ui.play.setText("⏸" if self.running == "play" else "▶")

    def _tick(self) -> None:
        if self.running == "blink":
            first, second = self._pair
            if self.viewer.index not in self._pair:  # the user went to another frame
                self.stop()
            else:
                self.viewer.show_frame(second if self.viewer.index == first else first)
            return
        if self.viewer.index >= len(self.viewer.paths) - 1 and not self.viewer.ui.loop.isChecked():
            self.stop()
            return
        self.viewer.step(1)

    def _fps_changed(self, fps: int) -> None:
        self.rates[self.running or "play"] = fps
        if self.active:
            self.timer.setInterval(round(1000 / fps))

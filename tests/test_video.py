"""Frames of a video as images."""

import cv2
import numpy as np
import pytest
from astropy.time import Time

from myraflib import FitsArray

pytestmark = pytest.mark.usefixtures("defaults")

FPS = 4
START = 2460000.5


@pytest.fixture
def video(tmp_path):
    """Three frames of 0, 50 and 100 counts."""
    path = str(tmp_path / "video.avi")
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), FPS, (64, 48))
    for value in (0, 50, 100):
        writer.write(np.full((48, 64, 3), value, "uint8"))
    writer.release()
    return path


def times(images):
    return [header["MY-RELJD"] for header in images.pure_header()]


@pytest.mark.parametrize("start, first", [
    (None, 0), (START, START), (Time(START, format="jd"), START), (2460000, 2460000), (np.float32(100), 100)
])
def test_time_of_each_frame(video, start, first):
    images = FitsArray.from_video(video, start_time=start)
    assert [round(float(each.mean())) for each in images.data()] == [0, 50, 100]
    seconds = [(time - first) * 86400 for time in times(images)]
    # a Julian date in a 64 bit number is good for some 40 microseconds
    assert seconds == pytest.approx([0, 1 / FPS, 2 / FPS], abs=1e-4)
    assert [header["MY-EXPTM"] for header in images.pure_header()] == [1 / FPS] * 3


def test_start_must_be_a_time(video):
    with pytest.raises(ValueError, match="start_time"):
        FitsArray.from_video(video, start_time="tomorrow")


@pytest.mark.parametrize("rate", [0, float("nan")])
def test_a_video_without_a_frame_rate(video, monkeypatch, rate):
    """OpenCV gives 0 when it does not know the rate, and then no frame has a time."""
    real = cv2.VideoCapture

    class Capture:
        def __init__(self, path):
            self.capture = real(path)

        def get(self, _):
            return rate

        def __getattr__(self, name):
            return getattr(self.capture, name)

    monkeypatch.setattr(cv2, "VideoCapture", Capture)
    with pytest.raises(ValueError, match="frame rate"):
        FitsArray.from_video(video)


def test_a_file_that_is_not_a_video(tmp_path):
    path = tmp_path / "text.avi"
    path.write_text("no video")
    with pytest.raises(ValueError, match="video"):
        FitsArray.from_video(str(path))

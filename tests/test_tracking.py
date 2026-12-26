"""Phase 4e: star tracking in ``FitsArray.photometry(track=True)``."""

import numpy as np
import pytest
from astropy.io import fits

from myraflib import _photometry
from myraflib.fits import Fits
from myraflib.fitsarray import FitsArray

SIZE = 200
STARS = np.random.default_rng(7).uniform(35, 165, (20, 2))
FLUXES = np.linspace(3000, 600, len(STARS))  # brightest first


def _move(points: np.ndarray, angle: float, shift: tuple[float, float]) -> np.ndarray:
    """Rotate ``points`` by ``angle`` degrees about the image centre, then shift them."""
    radians = np.deg2rad(angle)
    matrix = np.array([[np.cos(radians), -np.sin(radians)], [np.sin(radians), np.cos(radians)]])
    centre = np.array([SIZE / 2, SIZE / 2])
    return (points - centre) @ matrix.T + centre + shift


def _render(points: np.ndarray, fluxes: np.ndarray = FLUXES, noise: float = 2.0, seed: int = 0) -> np.ndarray:
    """Return a star field: Gaussian stars (sigma 1.5) on a background of 100 with noise."""
    y, x = np.mgrid[0:SIZE, 0:SIZE]
    data = np.full((SIZE, SIZE), 100.0 if noise else 0.0)
    for (sx, sy), flux in zip(points, fluxes, strict=False):
        data += flux / (2 * np.pi * 1.5**2) * np.exp(-((x - sx) ** 2 + (y - sy) ** 2) / (2 * 1.5**2))
    if noise:
        data += np.random.default_rng(seed).normal(0, noise, data.shape)
    return data


def _frame(data: np.ndarray, header: fits.Header | None = None) -> Fits:
    return Fits.from_data_header(data, header or fits.Header({"EXPTIME": 10.0}))


def _wcs_header(crpix_shift: tuple[float, float] = (0.0, 0.0)) -> fits.Header:
    header = fits.Header({"EXPTIME": 10.0})
    header["CTYPE1"], header["CTYPE2"] = "RA---TAN", "DEC--TAN"
    header["CRPIX1"], header["CRPIX2"] = 100.0 + crpix_shift[0], 100.0 + crpix_shift[1]
    header["CRVAL1"], header["CRVAL2"] = 150.0, 30.0
    header["CDELT1"], header["CDELT2"] = -2e-4, 2e-4
    return header


@pytest.fixture
def moved_frames() -> tuple[FitsArray, list[np.ndarray]]:
    """A reference and two frames rotated and shifted from it, with the true star positions of each."""
    moves = [(0.0, (0.0, 0.0)), (4.0, (6.0, -4.0)), (-3.0, (-5.0, 7.0))]
    truths = [_move(STARS, angle, shift) for angle, shift in moves]
    frames = FitsArray([_frame(_render(truth, seed=index)) for index, truth in enumerate(truths)])
    return frames, truths


# ----- the normal case: star match ------------------------------------------------------


def test_tracking_follows_the_reference_stars(moved_frames: tuple[FitsArray, list[np.ndarray]]) -> None:
    frames, truths = moved_frames
    table = frames.photometry(track=True)
    assert table.meta["tracking"] == {image.label: "match" for image in frames}
    assert set(table["order"]) == {1, 2, 3}
    for order, truth in enumerate(truths, start=1):
        rows = table[table["order"] == order]
        assert list(rows["id"]) == list(range(1, len(STARS) + 1))  # stable, from the brightest
        found = np.column_stack([rows["x_centroid"].value, rows["y_centroid"].value])
        assert np.max(np.hypot(*(found - truth).T)) < 0.5
        assert (rows["cier"] == 0).all() and (rows["flag"] == "").all()
    brightest = table[table["id"] == 1]["flux"].value
    assert np.ptp(brightest) / brightest.mean() < 0.05  # the same star on every frame


def test_tracking_given_positions_and_a_reference(moved_frames: tuple[FitsArray, list[np.ndarray]]) -> None:
    frames, truths = moved_frames
    wanted = STARS[[5, 2]]
    table = frames.photometry(wanted[:, 0], wanted[:, 1], track=True, apertures=[2.0, 4.0])
    rows = table[table["order"] == 2]
    assert list(rows["id"]) == [1, 1, 2, 2]  # in the order given, one row per aperture
    found = np.column_stack([rows["x_centroid"].value, rows["y_centroid"].value])[::2]
    assert np.max(np.hypot(*(found - truths[1][[5, 2]]).T)) < 0.5
    same = frames.photometry(wanted[:, 0], wanted[:, 1], track=True, reference=-3, apertures=[2.0, 4.0])
    np.testing.assert_allclose(same["flux"].value, table["flux"].value)  # -3 is the first image
    outside = frames[1]
    with_outside = frames.photometry(truths[1][[5]][:, 0], truths[1][[5]][:, 1], track=True, reference=outside)
    assert np.hypot(with_outside["x_centroid"][0].value - STARS[5, 0],
                    with_outside["y_centroid"][0].value - STARS[5, 1]) < 0.5


def test_calgorithm_none_measures_at_the_prediction(moved_frames: tuple[FitsArray, list[np.ndarray]]) -> None:
    frames, _ = moved_frames
    table = frames.photometry(track=True, calgorithm="none")
    assert (table["x"] == table["x_centroid"]).all()


def test_a_star_off_the_image_keeps_its_id(moved_frames: tuple[FitsArray, list[np.ndarray]]) -> None:
    frames, _ = moved_frames
    near_edge = np.array([[3.0, 100.0], *STARS[:1]])  # the first one leaves the image when shifted
    shifted = FitsArray([frames[0], _frame(_render(_move(STARS, 0.0, (-10.0, 0.0))))])
    table = shifted.photometry(near_edge[:, 0], near_edge[:, 1], track=True)
    rows = table[table["order"] == 2]
    assert list(rows["id"]) == [1, 2]
    assert rows["flag"][0] == _photometry.FLAG_OFF_IMAGE and np.isnan(rows["flux"][0].value)
    assert rows["flag"][1] == ""


def test_tracking_in_workers(moved_frames: tuple[FitsArray, list[np.ndarray]]) -> None:
    frames, _ = moved_frames
    in_process = frames.photometry(track=True)
    parallel = FitsArray(list(frames), workers=2).photometry(track=True)
    assert parallel.meta["tracking"] == in_process.meta["tracking"]
    np.testing.assert_allclose(parallel["flux"].value, in_process["flux"].value)


# ----- the fallback chain --------------------------------------------------------------


@pytest.fixture
def no_match(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every star match fail: no frame has sources to match."""
    monkeypatch.setattr(_photometry, "source_positions", lambda ccd: np.empty((0, 2)))


@pytest.mark.usefixtures("no_match")
def test_wcs_fallback_keeps_the_ids_centring_finds() -> None:
    reference = _frame(_render(STARS, noise=0.0), _wcs_header())
    few = _move(STARS[:3], 0.0, (3.0, 2.0))  # only three stars, on a moved frame with a matching WCS
    frame = _frame(_render(few, FLUXES[:3], noise=0.0), _wcs_header((3.0, 2.0)))
    table = FitsArray([reference, frame]).photometry(STARS[:5, 0], STARS[:5, 1], track=True)
    assert table.meta["tracking"] == {reference.label: "wcs", frame.label: "wcs"}
    rows = table[table["order"] == 2]
    assert list(rows["id"].mask) == [False, False, False, True, True]  # stars 4 and 5 are not there
    found = np.column_stack([rows["x_centroid"].value, rows["y_centroid"].value])[:3]
    assert np.max(np.hypot(*(found - few).T)) < 0.5


@pytest.mark.usefixtures("no_match")
def test_a_wrong_wcs_falls_back_to_an_unmatched_measurement() -> None:
    reference = _frame(_render(STARS, noise=0.0), _wcs_header())
    stale = _frame(_render(STARS, noise=0.0), _wcs_header((40.0, 0.0)))  # the WCS says 40 px; the stars did not move
    table = FitsArray([reference, stale]).photometry(STARS[:3, 0], STARS[:3, 1], track=True)
    assert table.meta["tracking"][stale.label] == "none"
    rows = table[table["order"] == 2]
    assert rows["id"].mask.all() and (rows["flag"] == _photometry.FLAG_NOT_MATCHED).all()
    assert np.allclose(rows["x"].value, STARS[:3, 0])


@pytest.mark.usefixtures("no_match")
def test_no_wcs_gives_an_unmatched_measurement_and_blank_frames_are_skipped() -> None:
    reference = _frame(_render(STARS))
    blank = _frame(np.zeros((SIZE, SIZE)))
    table = FitsArray([reference, blank]).photometry(STARS[:4, 0], STARS[:4, 1], track=True)
    assert table.meta["tracking"] == {reference.label: "none", blank.label: "skipped"}
    assert set(table["order"]) == {1}
    assert table["id"].mask.all() and (table["flag"] == _photometry.FLAG_NOT_MATCHED).all()
    assert np.isfinite(table["flux"].value).all()
    with pytest.raises(ValueError, match="no frame could be measured"):
        FitsArray([blank, _frame(np.zeros((SIZE, SIZE)))]).photometry([50.0], [50.0], track=True)


# ----- arguments -----------------------------------------------------------------------


def test_tracking_arguments(moved_frames: tuple[FitsArray, list[np.ndarray]]) -> None:
    frames, _ = moved_frames
    with pytest.raises(ValueError, match="no positions to measure; give them, or use track=True"):
        frames.photometry()
    with pytest.raises(IndexError, match="reference=3 is outside"):
        frames.photometry(track=True, reference=3)
    with pytest.raises(TypeError, match="reference must be a position"):
        frames.photometry(track=True, reference="first")  # type: ignore[arg-type]
    blank = FitsArray([_frame(np.zeros((SIZE, SIZE)))])
    with pytest.raises(ValueError, match="no clean sources"):
        blank.photometry(track=True)


def test_untracked_photometry_is_unchanged(moved_frames: tuple[FitsArray, list[np.ndarray]]) -> None:
    frames, _ = moved_frames
    table = frames.photometry(STARS[:2, 0], STARS[:2, 1])
    assert "tracking" not in table.meta and (table["x"] == table["x_centroid"]).all()  # calgorithm "none"
    assert list(table["order"]) == [1, 1, 2, 2, 3, 3]

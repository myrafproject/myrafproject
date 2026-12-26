"""What becomes of a header when the pixels of its image change."""

import re
from pathlib import Path
from string import ascii_uppercase
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np
from astropy.io.fits.header import Header
from astropy.wcs import WCS, FITSFixedWarning
from astropy.wcs.utils import fit_wcs_from_points

from .utils import without_warnings

__all__ = ["EXPOSURES", "name_of", "of_image", "read_wcs", "to_save", "without_wcs", "replace_wcs", "transform_wcs"]

# Keywords with the exposure time
EXPOSURES = ("EXPTIME", "EXPOSURE", "XPOSURE", "EXP_TIME", "ITIME", "DARKTIME", "MY-EXPTM")

# The primary WCS. The alternative ones, which end with a letter, are not in it.
WCS_KEYWORD = re.compile(
    r"WCSAXES|WCSNAME|WCSDIM|LONPOLE|LATPOLE|RADESYS|RADECSYS|EQUINOX"
    r"|(CTYPE|CUNIT|CRVAL|CRPIX|CDELT|CROTA|CNAME|CRDER|CSYER)\d+"
    r"|(CD|PC)\d+_\d+|PC\d{6}|(PV|PS)\d+_\d+|WAT\d_\d{3}"
    r"|[AB]P?_(ORDER|DMAX|\d+_\d+)"
)

# The plate solution of the Digitized Sky Survey. WCSLIB uses it instead of the WCS if there are both.
PLATE_KEYWORD = re.compile(r"AMD[XY]\d+|PLTRA[HMS]|PLTDEC(SN|[DMS])|PPO\d|CNPIX[12]|[XY]PIXELSZ")

Polynomial = Dict[Tuple[int, int], float]


def name_of(file: Path) -> str:
    """The name of a file for a header, which can have ASCII only."""
    return file.name.encode("ascii", "replace").decode()


def of_image(primary: Header, extension: Header) -> Header:
    """
    The header of an image in an extension, with the keywords of the primary HDU that count for it.

    Those are the ones the extension doesn't have itself. If the extension has a WCS, the one of
    the primary HDU is left out, and with INHERIT = F everything is.
    """
    header = extension.copy()
    if header.get("INHERIT") is not False:
        inherited = primary.copy(strip=True)
        header.extend(without_wcs(inherited) if "CTYPE1" in header else inherited, unique=True)
    return header


def read_wcs(header: Header) -> WCS:
    """The WCS of a header, without a warning for each thing that Astropy adds, like MJD-OBS from DATE-OBS."""
    with without_warnings(FITSFixedWarning):
        return WCS(header)


def to_save(header: Header) -> Header:
    """
    The header for new pixels: without the keywords that were true for the old ones only.

    BLANK is the integer that meant "no value" in the old file. Such pixels are NaN by now, and
    a new pixel with that number would become NaN when the file is read.
    """
    header = header.copy()
    for key in ("BLANK", "CHECKSUM", "DATASUM"):
        header.remove(key, ignore_missing=True, remove_all=True)
    return header


def _has_plate(header: Header) -> bool:
    return "AMDX1" in header and "CNPIX1" in header


def _wcs_keywords(header: Header) -> List[str]:
    """The keywords of the primary WCS, and of the plate solution if there is one."""
    plate = _has_plate(header)
    return [key for key in dict.fromkeys(header)
            if WCS_KEYWORD.fullmatch(key) or plate and PLATE_KEYWORD.fullmatch(key)]


def without_wcs(header: Header) -> Header:
    """The header without its primary WCS."""
    header = header.copy()
    for key in _wcs_keywords(header):
        header.remove(key, remove_all=True)
    return header


def replace_wcs(header: Header, solved: Header) -> Header:
    """The header with the primary WCS of `solved` in place of its own, so that the two don't mix."""
    header = without_wcs(header)
    for key in _wcs_keywords(solved):
        header[key] = (solved[key], solved.comments[key])
    return header


def _without_plate(header: Header) -> Header:
    """
    The header with a WCS in place of the plate solution, which can't be turned or scaled.

    The two agree to 0.0001 arc seconds. The WCS that such images have besides the plate solution
    is off by some tenths.
    """
    x, y = (axis.ravel() for axis in np.meshgrid(
        *(np.linspace(0, header.get(f"NAXIS{i}", 1000) - 1, 15) for i in (1, 2))
    ))
    fitted = fit_wcs_from_points((x, y), read_wcs(header).pixel_to_world(x, y), sip_degree=3)
    return replace_wcs(header, fitted.to_header(relax=True))


def transform_wcs(header: Header, matrix: Any = ((1, 0), (0, 1)), offset: Sequence[float] = (0, 0)) -> Header:
    """
    The header after the pixels moved: what was at pixel p is at `matrix` @ p + `offset` now.

    The result is exact, whatever way the WCS is written. Pixels are (x, y) and the first one is (0, 0), as in the rest of MYRaf.

    Parameters
    ----------
    header : Header
        the header of the image before the operation
    matrix : Any
        2x2 matrix of the operation
    offset : Sequence[float]
        x and y of the operation

    Returns
    -------
    Header
        a new header. Without a WCS nothing changes in it.
    """
    header = header.copy()
    m = np.asarray(matrix, dtype=float)
    # FITS counts pixels from 1
    shift = np.asarray(offset, dtype=float) + 1 - m @ np.ones(2)
    moved_only = np.array_equal(m, np.eye(2))

    if _has_plate(header):
        if moved_only:
            for i, value in enumerate(shift, start=1):
                corner = float(header.get(f"CNPIX{i}", 0)) - value
                header[f"CNPIX{i}"] = int(corner) if corner.is_integer() else corner
        else:
            header = _without_plate(header)

    for alt in ("",) + tuple(ascii_uppercase):
        if f"CTYPE1{alt}" not in header and f"CRPIX1{alt}" not in header:
            continue

        old = [float(header.get(f"CRPIX{i}{alt}", 0)) for i in (1, 2)]
        for i, value in enumerate(m @ old + shift, start=1):
            header[f"CRPIX{i}{alt}"] = float(value)

        if not moved_only:
            _change_matrix(header, alt, np.linalg.inv(m))

    if not moved_only and "A_ORDER" in header and "B_ORDER" in header:
        _change_distortion(header, "A", "B", m)
        if "AP_ORDER" in header and "BP_ORDER" in header:
            _change_distortion(header, "AP", "BP", m)

    _change_physical(header, m, shift)
    return header


def _change_matrix(header: Header, alt: str, inverse: Any) -> None:
    """Multiply the CD matrix of a WCS; one that is written in another way becomes a CD matrix."""
    pattern = re.compile(rf"(?:(CD|PC)(\d+)_(\d+)|(?:CTYPE|CRPIX|CDELT)(\d+)){alt}")
    found = [match for match in map(pattern.fullmatch, header) if match]
    axes = max([2] + [int(number) for match in found for number in match.groups()[1:] if number])

    if any(match.group(1) == "CD" for match in found):
        cd = _read_matrix(header, "CD", alt, np.zeros((axes, axes)))
    else:
        steps = [float(header.get(f"CDELT{i}{alt}", 1)) for i in range(1, axes + 1)]
        pc = _read_matrix(header, "PC", alt, np.eye(axes))
        angle = np.radians(float(header.get("CROTA2", 0))) if not alt else 0.0
        if angle and not any(match.group(1) == "PC" for match in found):
            pc[:2, :2] = [[np.cos(angle), -np.sin(angle) * steps[1] / steps[0]],
                          [np.sin(angle) * steps[0] / steps[1], np.cos(angle)]]
        cd = np.diag(steps) @ pc

    cd[:, :2] = cd[:, :2] @ inverse

    for i in range(1, axes + 1):
        for key in [f"CDELT{i}{alt}"] + ([f"CROTA{i}"] if not alt else []):
            header.remove(key, ignore_missing=True, remove_all=True)
        for j in range(1, axes + 1):
            header.remove(f"PC{i}_{j}{alt}", ignore_missing=True, remove_all=True)
            if cd[i - 1, j - 1] or (i <= 2 and j <= 2) or f"CD{i}_{j}{alt}" in header:
                header[f"CD{i}_{j}{alt}"] = float(cd[i - 1, j - 1])


def _read_matrix(header: Header, name: str, alt: str, default: Any) -> Any:
    matrix = np.array(default, dtype=float)
    for i, j in np.ndindex(matrix.shape):
        matrix[i, j] = float(header.get(f"{name}{i + 1}_{j + 1}{alt}", matrix[i, j]))
    return matrix


def _change_distortion(header: Header, name_x: str, name_y: str, matrix: Any) -> None:
    """
    Rewrite the SIP polynomials for the new pixels.

    They give the distortion f(u) at the distance u from CRPIX. As u is now matrix @ u, the
    distortion is matrix @ f(inverse @ u), which is a polynomial of the same order.
    """
    order = max(int(header[f"{name}_ORDER"]) for name in (name_x, name_y))
    inverse = np.linalg.inv(matrix)

    olds = []
    for name in (name_x, name_y):
        terms: Polynomial = {}
        for p in range(order + 1):
            for q in range(order + 1 - p):
                value = float(header.get(f"{name}_{p}_{q}", 0))
                header.remove(f"{name}_{p}_{q}", ignore_missing=True, remove_all=True)
                if value:
                    _add(terms, _substitute(p, q, inverse), value)
        olds.append(terms)

    for name, row in zip((name_x, name_y), matrix):
        header.remove(f"{name}_DMAX", ignore_missing=True, remove_all=True)
        header[f"{name}_ORDER"] = order
        new: Polynomial = {}
        for terms, factor in zip(olds, row):
            _add(new, terms, factor)
        for (p, q), value in sorted(new.items()):
            if value:
                header[f"{name}_{p}_{q}"] = float(value)


def _add(terms: Polynomial, others: Polynomial, factor: float) -> None:
    for powers, value in others.items():
        terms[powers] = terms.get(powers, 0.0) + factor * value


def _substitute(p: int, q: int, inverse: Any) -> Polynomial:
    """u^p v^q as a polynomial of the new pixels."""
    result: Polynomial = {(0, 0): 1.0}
    rows: List[Any] = [inverse[0]] * p + [inverse[1]] * q
    for along_x, along_y in rows:
        product: Polynomial = {}
        for (i, j), value in result.items():
            _add(product, {(i + 1, j): along_x, (i, j + 1): along_y}, value)
        result = product
    return result


def _change_physical(header: Header, matrix: Any, shift: Any) -> None:
    """LTM and LTV, with which IRAF and DS9 give the pixels of the original image."""
    keys = ("LTV1", "LTV2", "LTM1_1", "LTM1_2", "LTM2_1", "LTM2_2")
    if not any(key in header for key in keys):
        return

    ltm = matrix @ _read_matrix(header, "LTM", "", np.eye(2))
    ltv = matrix @ [float(header.get(key, 0)) for key in keys[:2]] + shift
    for key, value in zip(keys, [*ltv, *ltm.ravel()]):
        if value or key in header or not key.startswith("LTM"):
            header[key] = float(value)

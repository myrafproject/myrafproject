# Changes

## 3.2.0

This version fixes 41 issues ([#25 to #65](https://github.com/myrafproject/myrafproject/pull/66)) and some faults that
were found on the way. Update if you use an earlier one.

### Check older results

These faults gave wrong numbers without an error, so results of earlier versions may need a second look:

- **Zero correction:** in 16-bit images, each pixel below the master zero became about 65535 instead of a small negative
  number, when the master zero has whole numbers as well.
- **Decimals:** they were cut when an image was saved, so 0.9 became 0. This spoils normalised flats most.
- **HJD and BJD:** the header calculator of the window wrote each under the name of the other. The values in the files
  stay as they are until they are calculated again. The BJD is in TDB now and the HJD in UTC, and the comments say so.
- **Cosmic rays:** the window cleaned them with "Median" unless another way was selected, which wrote values near 0
  instead of the sky. The fault is in astroscrappy up to 1.3.0. MYRaf uses `medmask` in place of `median` now.
- **Photometry in the window:** positions were cut to whole pixels, so an aperture was up to a pixel beside its star.
- **Combining:** `clipping="minmax"` rejected nothing, and `clipping="sigma"` nothing among up to 10 images.

### New and better

- **Installing:** `pip install myraf` gives both commands, `im` and `myraf`.
- **Photometry:** the sky is measured in a ring around each star and subtracted. The error has the noise of the star and
  of the sky, and `snr` is the flux divided by it. `annulus` and `gain` are new options, also in the window, and `sky` and
  `sky_rms` are new columns.
- **Combining:** `minmax` leaves out the lowest and the highest value. `sigma` measures from the median, with a scatter
  that an outlier does not change. Rejected pixels no longer leave a hole in the average.
- **Header and WCS:** `align`, `shift`, `rotate`, `crop`, `bin` and plate solving keep the header, and the WCS is computed
  from the operation. Combined images have a header with the right exposure, so a master dark can be scaled.
- **Flats:** pixels at or below 0 no longer give infinite or negative results. `min_value` sets a lowest value.
- **Window:** it reacts while it works, and Abort ends the work. Files that exist are replaced only after asking. The
  threshold of DAOFIND, ZMag and the detection sigma of align are used, and images can be grouped by a keyword with numbers.
- **Commands:** `im rotate` works, `im align` takes the number of an image as the reference, and `--no-sepmed` and
  `--no-gain_apply` turn these off in `im clean`.
- **Files:** a missing output folder is made, files are sorted, and 16-bit images stay 16-bit.
- **Plate solving:** the timeout is used, and the error tells the reason. `map_to_sky` searches the whole image.
- **Video:** each frame has its own time, counted from the start time.

### What may need changes in scripts

- Magnitudes, errors and `snr` of photometry differ from those of earlier versions. Do not mix them in one light curve.
  The gain is 1 electron per count unless it is given.
- `value(x, y)` and `bin([x, y])` take x first. They give other results than before for x ≠ y.
- When an operation fails for an image of a `FitsArray`, an `ImageError` with the name of the file is raised. Before, the
  image was left out. `on_error="skip"` goes on without it and lists it in `skipped`.
- Images with decimals are saved as 32-bit float.
- `im hedit` writes `12` as a number and `T` as a logical value. `--text` keeps text.
- `clipping="minmax"` needs at least 3 images, and `sigma` warns below 3.
- A number as `start_time` of `from_video` is a Julian date.
- `extract` gives an empty table when there is no source.
- `commands.py` is `myraflib.commands` now.

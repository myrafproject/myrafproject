# Changelog

## 4.0.0 "Arf" (not released yet)

The release is named after the Turkish mathematician Cahit Arf.

MYRaf 4 is written anew. Scripts for MYRaf 3 need changes:
[From MYRaf 3 to 4](https://myraf.readthedocs.io/en/latest/migration.html) has the old and the new names side by side.

**MYRaf 3 is discontinued.** There will be no further releases of it, so the faults below stay in it. MYRaf 4 needs
Python 3.14 or newer. The last MYRaf 3, for Python 3.11, can still be installed with `pip install "myraf<4"`.

### New

- The command `myraf` does everything the library does, and replaces `im`. Combining, calibrating, finding stars,
  photometry, plate solving, times and more are new on the command line. The Tab key completes commands, options,
  file names and header keywords.
- A new window, `myraf gui`: a list of files in groups, images as frames or side by side, positions picked on the image,
  and tables that can be sorted, filtered, plotted and exported. It keeps working while a job runs, and a job can be
  cancelled.
- Photometry as IRAF's `phot`, with the sky from a ring around each star. It can follow the stars through a night, so
  the images need not be aligned.
- Images are kept in memory, and only what is asked for is read. Several processes share the work on many images, and
  results that are too large for the memory go to temporary files.
- Every operation is written to the header's history.
- Times: JD, HJD, BJD and airmass, and moving the time in a header, in the library and on the command line, too.
- Masks and uncertainties are kept, compressed files (`.fz`, `.gz`, `.bz2`) are read and written, and a FITS cube can be
  split into images, each with its own time, exposure or wavelength.
- A file with several images, such as one for each CCD, gives all of them: `mosaic.fits[1]`, `mosaic.fits[2]`, named as in
  IRAF. An operation changes only its own image in the file, and copies of the images of one file are one file again.
- Images can be written as another kind of file, and `myraf convert` and the window's *Convert* do the same: one FITS file
  with all images, one for each, a FITS cube, an MP4 or GIF video, or ADV (Astronomical Digital Video). A cube and an ADV
  file keep the header of every image. ADV files, as SharpCap records them for occultations, can be read, too.
- Shift, rotate and bin can give the same pixels as IRAF; they are compared with the output of IRAF 2.18.1.
- One set of settings and observatories for the library, the command line and the window.
- The window remembers the options of every tool. Align, Shift and Rotate share theirs, so *As IRAF* is ticked once for all
  three, there or in Settings. An image window saves what it shows as a PNG, JPEG or PDF file.
- New documentation, with example notebooks.

### Changed

- An operation changes the image and its file, unless `save_to` names a folder for a changed copy. `output` and
  `override` are gone.
- Tables are astropy `QTable`s, not pandas `DataFrame`s, and `image` is a column, not the index.
- The commands print tables; JSON needs `--format json`.
- `rotate` takes degrees, not radians, and turns counter-clockwise with row 0 at the bottom.
- The defaults are IRAF's, or SExtractor's for `extract`. Master zeros, darks and flats are averages with rejection, not
  medians, and a dark is scaled to the exposure.
- Two settings of `extract` are called what they are: `n_pixels`, the smallest area of a source, was `maximum_area`, and
  `threshold` was `sigma`. The old names still work, and the settings file keeps them.
- An image that cannot be processed stops the work with an error. It was left out of the result, with a message in the
  log.
- The library and the command are installed with `pip install myraf`; the window needs `pip install "myraf[gui]"`.
- No C compiler is needed: sep and astroalign are gone. pandas and PyQt5 are no longer needed either.

### Faults of MYRaf 3 that are fixed

Files and headers:

- Pixels with decimals were saved as whole numbers. A flat with a mean of 1 became zeros and ones.
- Crop, bin, shift, rotate, align and plate solving threw away the header, except for the WCS.
- The WCS after bin, shift and rotate was fitted to 20 random positions, for bin and rotate rounded to whole pixels. It was
  not exact, and not the same twice.
- If the folder in `output` did not exist, the results of many images went to temporary files, which were then deleted.
- For an image in an extension, the header came from another part of the file. The keywords of the primary header count for
  it, too, if it says so with `INHERIT`, as in IRAF.
- `hedit` without a comment deleted the comment that was there.
- A combined image had no header, so a master dark could not be scaled to the exposure.

Pixels:

- `value(x, y)` and `im value` gave the pixel at column `y`, row `x`.
- `bin([x, y])` and `im bin` used the factor for `x` on the rows, and the one for `y` on the columns.
- `combine(clipping="minmax")` rejected nothing.
- Dead pixels of a flat, at or below 0, gave infinite pixels or ones of the wrong sign, without a message. Now flats are
  combined with a lowest value of 1, as in IRAF, and dividing by a flat with such pixels gives a warning.

Photometry:

- The sky was not subtracted from the flux, so magnitudes were too bright.
- The signal to noise ratio was worked out from one pixel, at `x` and `y` the wrong way round, and with the noise of the
  sky in place of its level.
- The errors were worked out with the level of the sky in place of its noise, and the exposure in place of the gain.
- `extract` should have raised an error when it found no source, but its check was never true. It returns an empty table
  now.

Times and sky positions:

- The header calculator wrote the HJD as `MY_BJD` and the BJD as `MY_HJD`.
- A video with a start time got wrong times.
- `map_to_sky` rounded the corners of the image to 0.1 degrees, so objects on small fields could be missing.
- `solve_timeout` had no effect.

Command line, window and installation:

- `im rotate` always failed, `im align` did not take the number of an image as the reference, and `--sepmed` and
  `--gain_apply` of `im clean` could not be turned off.
- The window froze while an image was being processed.
- The package lacked the files of `im` and of the window, so neither started after `pip install`.

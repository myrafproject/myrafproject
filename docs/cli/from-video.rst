myraf from-video
================

..
   The files of the examples:

   >>> import cv2
   >>> import numpy as np
   >>> video = cv2.VideoWriter("occultation.avi", cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (8, 6))
   >>> for number in range(3):
   ...     _ = video.write(np.full((6, 8, 3), 40 * number, np.uint8))
   >>> video.release()

.. command:: from-video

Examples
--------

.. code-block:: console

   $ myraf from-video occultation.avi --start-time 2026-12-09T21:30:00 --output-dir frames
   wrote 3 frame(s) to frames
   $ myraf hselect "frames/*.fits" --keys DATE-OBS EXPTIME
                  image                  key             value                             comment
   ----------------------------------- -------- ----------------------- ---------------------------------------------
   /data/frames/occultation_00000.fits DATE-OBS 2026-12-09T21:30:00.000            frame time (MYRaf, from the video)
   /data/frames/occultation_00000.fits  EXPTIME                     0.1 [s] one frame at the video frame rate (MYRaf)
   /data/frames/occultation_00001.fits DATE-OBS 2026-12-09T21:30:00.100            frame time (MYRaf, from the video)
   /data/frames/occultation_00001.fits  EXPTIME                     0.1 [s] one frame at the video frame rate (MYRaf)
   /data/frames/occultation_00002.fits DATE-OBS 2026-12-09T21:30:00.200            frame time (MYRaf, from the video)
   /data/frames/occultation_00002.fits  EXPTIME                     0.1 [s] one frame at the video frame rate (MYRaf)

The time of each frame is worked out from the start and the frames per second. Many videos have no reliable date, so give
``--start-time`` (UTC) if the times matter. A video that knows the time of each frame is an ADV file: read it with
:doc:`from-adv`. In the window: :menuselection:`Tools --> Import pictures, video or cube`.

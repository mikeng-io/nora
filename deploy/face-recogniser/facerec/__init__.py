"""Nora face recogniser: YuNet finds, SFace measures, one still image per request.

OpenCV reads its decode limits once, when it is loaded, so they are set here: importing any
part of this package sets them before anything can import cv2. `engine.check_pixel_cap`
proves at start-up that they took effect.
"""

import os

#: Refused before decoding: OpenCV reads the header, checks this, and only then allocates.
#: A decompression bomb is a few KB that would otherwise inflate to gigabytes.
MAX_PIXELS = 50_000_000
os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = str(MAX_PIXELS)
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")

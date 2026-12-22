"""Drawn faces for tests and timing: ellipses and lines, nobody's likeness.

YuNet scores these about 0.92 at the service's 0.8 threshold, so they exercise the whole path
without a photograph of anyone. Not part of the image.
"""

from __future__ import annotations

import cv2
import numpy as np

SKINS = ((140, 170, 215), (90, 120, 170), (170, 200, 235))


def face(size: int, seed: int = 0) -> np.ndarray:
    """One drawn head and shoulders, `size` pixels square, BGR."""
    rng = np.random.default_rng(seed)
    skin = SKINS[seed % len(SKINS)]
    s = size
    yy, xx = np.mgrid[0:s, 0:s].astype(np.float32)
    image = np.full((s, s, 3), (90, 110, 120), np.float32) + (yy / s * 40)[..., None]
    cx, cy = s / 2, s * 0.52
    dark = (30, 35, 45)
    cv2.rectangle(image, (int(cx - s * .12), int(cy + s * .25)), (int(cx + s * .12), s),
                  [c * 0.85 for c in skin], -1)
    cv2.ellipse(image, (int(cx), int(cy - s * .05)), (int(s * .30), int(s * .36)), 0, 0, 360,
                dark, -1)
    mask = np.zeros((s, s), np.float32)
    cv2.ellipse(mask, (int(cx), int(cy)), (int(s * .24), int(s * .31)), 0, 0, 360, 1, -1)
    shade = 1 - 0.35 * ((xx - cx) / (s * .24)) ** 2 - 0.1 * ((yy - cy) / (s * .31))
    skin_layer = np.array(skin, np.float32)[None, None, :] * shade[..., None]
    image = image * (1 - mask[..., None]) + skin_layer * mask[..., None]
    cv2.ellipse(image, (int(cx), int(cy - s * .22)), (int(s * .25), int(s * .12)), 0, 180, 360,
                dark, -1)
    ey, ex = int(cy - s * .05), int(s * .095)
    for side in (-1, 1):
        x = int(cx + side * ex)
        cv2.ellipse(image, (x, ey - int(s * .045)), (int(s * .05), int(s * .012)), 0, 180, 360,
                    (40, 45, 60), -1)
        cv2.ellipse(image, (x, ey), (int(s * .045), int(s * .022)), 0, 0, 360, (235, 235, 240), -1)
        cv2.circle(image, (x, ey), int(s * .018), (60, 50, 40), -1)
        cv2.circle(image, (x, ey), int(s * .008), (10, 10, 10), -1)
    cv2.line(image, (int(cx), ey + int(s * .02)), (int(cx - s * .015), int(cy + s * .08)),
             [c * .75 for c in skin], max(1, s // 85))
    cv2.ellipse(image, (int(cx), int(cy + s * .17)), (int(s * .07), int(s * .022)), 0, 0, 360,
                (90, 90, 170), -1)
    image = image + rng.normal(0, 4, image.shape)
    return cv2.GaussianBlur(image.clip(0, 255).astype(np.uint8), (0, 0), s / 300)


def scene(width: int, height: int, faces: int, face_size: int = 256, seed: int = 0) -> np.ndarray:
    """A plain canvas with `faces` drawn faces on a grid, BGR."""
    rng = np.random.default_rng(seed)
    canvas = (rng.normal(150, 20, (height, width, 3))).clip(0, 255).astype(np.uint8)
    columns = max(1, width // face_size)
    for i in range(faces):
        row, column = divmod(i, columns)
        y, x = row * face_size, column * face_size
        if y + face_size > height:
            raise ValueError("canvas too small for that many faces")
        canvas[y:y + face_size, x:x + face_size] = face(face_size, seed + i)
    return canvas


def encode(image: np.ndarray, extension: str = ".jpg") -> bytes:
    ok, data = cv2.imencode(extension, image, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise ValueError(extension)
    return data.tobytes()

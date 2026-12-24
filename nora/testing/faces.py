"""A `FaceFinder` that answers like the face recogniser service, from scripted faces.

As the service does: bytes that are not a JPEG, PNG or WebP are undecodable, a picture with no
scripted faces is nothing found, and a stopped service is unreachable.
"""

from __future__ import annotations

from nora.domain.faces import FaceResult, FoundFace

_PICTURE_STARTS = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")


class FakeFaceFinder:
    fingerprint = "sha256:" + "f" * 64

    def __init__(
        self, faces: dict[bytes, tuple[FoundFace, ...]] | None = None, *,
        size: tuple[int, int] = (1000, 800),
    ) -> None:
        self.faces = dict(faces or {})
        #: How large each picture is, and `size` for the others.
        self.sizes: dict[bytes, tuple[int, int]] = {}
        self._size = size
        self.down = False
        self.calls: list[bytes] = []

    async def find_faces(self, data: bytes) -> FaceResult:
        self.calls.append(data)
        if self.down:
            return FaceResult("unavailable", reason="unreachable")
        if not (data.startswith(_PICTURE_STARTS) or (data[:4] == b"RIFF"
                                                      and data[8:12] == b"WEBP")):
            return FaceResult("unavailable", reason="undecodable")
        found = self.faces.get(data, ())
        width, height = self.sizes.get(data, self._size)
        return FaceResult("ok" if found else "nothing_found", faces=found,
                          fingerprint=self.fingerprint, width=width, height=height)

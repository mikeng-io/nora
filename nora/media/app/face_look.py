"""Find the faces of one held item: its pictures, and frames sampled across its videos."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from nora.domain.faces import FaceFinder, FaceResult, FoundFace
from nora.domain.ports import BlobStore
from nora.media.domain.faces import Face
from nora.media.domain.recognition import FrameSampler, HeldItem, HeldMedium

log = logging.getLogger("nora.media.recognition")

_RETRY_WAIT_SECONDS = 1.0
#: Answers a second try may change; the others say something lasting about the picture.
PASSING = frozenset({"unreachable", "timeout", "busy", "failed", "bad_response"})
#: Of those, the ones one picture can cause by itself; the others are the service's.
ONE_PICTURE = frozenset({"timeout", "failed"})
#: Pictures or items in a row that could not be measured before the service is taken to be down.
IN_A_ROW = 3


@dataclass(frozen=True, slots=True)
class Pictured:
    """One still that was measured, and every face in it."""

    key: str
    faces: tuple[FoundFace, ...]
    truncated: bool


@dataclass(frozen=True, slots=True)
class Seen:
    """What a look at one item measured. `complete` is false when any of it was not looked at,
    `outage` when the reason was the face service and not this item."""

    stills: tuple[Pictured, ...]
    fingerprint: str
    complete: bool
    outage: bool = False


class FaceLook:
    """Measures the faces of held media. Media it cannot look at makes a look incomplete."""

    def __init__(self, *, finder: FaceFinder, blobs: BlobStore, frames: FrameSampler) -> None:
        self._finder = finder
        self._blobs = blobs
        self._frames = frames

    async def picture(self, sha256: str) -> FaceResult | None:
        """One picture's faces, tried twice; None when its bytes are gone."""
        data = await self._blobs.get(key=sha256)
        return None if data is None else await self._find(data)

    async def item(self, item: HeldItem, *, seconds: float) -> Seen:
        """Every medium of the item that `seconds` allow, stopping at an outage of the service;
        what was measured by then is kept."""
        stills: list[Pictured] = []
        prints: set[str] = set()
        complete, outage = bool(item.media), False
        try:
            async with asyncio.timeout(seconds):
                for medium in item.media:
                    for key, still in await self._stills(medium):
                        result = None if still is None else await self._find(still)
                        if result is None or result.status == "unavailable":
                            complete = False
                            if result is not None and result.reason in PASSING - ONE_PICTURE:
                                return self._seen(stills, prints, complete=False, outage=True)
                            continue
                        prints.add(result.fingerprint)
                        stills.append(Pictured(key, result.faces, result.truncated))
        except Exception as exc:  # noqa: BLE001 - a picture that cannot be read is not looked at
            log.warning("recognition: a look stopped: %s", type(exc).__name__)
            # Out of time with some of it measured means the item is long, not the service down.
            complete, outage = False, not (isinstance(exc, TimeoutError) and stills)
        return self._seen(stills, prints, complete=complete, outage=outage)

    @staticmethod
    def _seen(
        stills: list[Pictured], prints: set[str], *, complete: bool, outage: bool,
    ) -> Seen:
        if len(prints) > 1:  # The matcher changed mid-look: its two halves never compare.
            return Seen((), "", complete=False, outage=True)
        return Seen(tuple(stills), next(iter(prints), ""), complete=complete, outage=outage)

    async def _stills(self, medium: HeldMedium) -> list[tuple[str, bytes | None]]:
        """The stills to look at, each under its own key; None stands for one that is missing."""
        if medium.kind not in ("image", "video"):
            return [(medium.sha256, None)]
        data = await self._blobs.get(key=medium.sha256)
        if data is None or medium.kind == "image":
            return [(medium.sha256, data)]
        frames = await self._frames.sample(data)
        if not frames:
            return [(medium.sha256, None)]
        return [(f"{medium.sha256}#{n}", frame) for n, frame in enumerate(frames)]

    async def _find(self, data: bytes) -> FaceResult:
        result = await self._finder.find_faces(data)
        if result.status == "unavailable" and result.reason in PASSING:
            await asyncio.sleep(_RETRY_WAIT_SECONDS)
            result = await self._finder.find_faces(data)
        return result


def measured(
    faces: tuple[FoundFace, ...], item: HeldItem, *, picture: str, matcher: str, poster: str,
    truncated: bool = False,
) -> list[Face]:
    """The found faces of one still with every fact learning and deciding weigh."""
    return [Face(
        vector=face.vector, matcher=matcher, picture=picture, index=index,
        occasion=item.occasion, at=item.taken_at, poster=poster,
        alone=len(faces) == 1 and not truncated, size_px=face.size,
        detector_score=face.score, sharpness=face.sharpness,
    ) for index, face in enumerate(faces)]

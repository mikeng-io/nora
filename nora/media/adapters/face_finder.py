"""The face recogniser service (deploy/face-recogniser) behind the `FaceFinder` port.

Every failure is an `unavailable` answer with a reason, never an exception and never nothing
found. Log lines carry the reason only: a picture, a vector or a box never reaches a log.
"""

from __future__ import annotations

import json
import logging
import math
from typing import Any

import aiohttp

from nora.domain.faces import FaceResult, FaceUnavailable, FoundFace

log = logging.getLogger(__name__)

#: The service's own most faces in one picture, and well over the bytes that many take.
_MAX_FACES = 64
_MAX_ANSWER_BYTES = 1024 * 1024


def _unavailable(reason: FaceUnavailable) -> FaceResult:
    log.info("face finder unavailable: %s", reason)
    return FaceResult("unavailable", reason=reason)


def _face(raw: dict[str, Any]) -> FoundFace:
    box = raw["box"]
    if not (isinstance(box, list) and len(box) == 4 and all(type(v) is int for v in box)):
        raise ValueError("box")
    face = FoundFace(
        box=(box[0], box[1], box[2], box[3]),
        score=float(raw["score"]),
        size=int(raw["size"]),
        sharpness=float(raw["sharpness"]),
        turn=float(raw["turn"]),
        vector=tuple(float(v) for v in raw["vector"]),
    )
    if not all(map(math.isfinite, (face.score, face.sharpness, face.turn, *face.vector))):
        raise ValueError("not finite")
    return face


async def _body(response: aiohttp.ClientResponse) -> Any:
    """The answer's JSON, or None when it is not JSON or is longer than any real answer."""
    data = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        data += chunk
        if len(data) > _MAX_ANSWER_BYTES:
            return None
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


def _answer(status: int, body: Any) -> FaceResult:
    if not isinstance(body, dict):
        return _unavailable("failed" if status >= 500 else "bad_response")
    kind, reason = body.get("status"), body.get("reason")
    if status in (413, 422) and kind == "undecodable":
        return _unavailable("too_large" if reason == "too_large" else "undecodable")
    if status == 503 and kind == "failed":
        return _unavailable("busy" if reason == "busy" else
                            "timeout" if reason == "timeout" else "failed")
    if status != 200 or kind not in ("ok", "nothing_found"):
        return _unavailable("failed" if status >= 500 else "bad_response")
    try:
        if len(body["faces"]) > _MAX_FACES:
            raise ValueError("faces")
        faces = tuple(_face(raw) for raw in body["faces"])
        fingerprint = body["version"]["fingerprint"]
        if not isinstance(fingerprint, str):
            raise TypeError("fingerprint")
        width, height = body["width"], body["height"]
        if type(width) is not int or type(height) is not int:
            raise TypeError("size")
        return FaceResult(kind, faces=faces, fingerprint=fingerprint, width=width, height=height,
                          truncated=body["truncated"] is True)
    except (KeyError, TypeError, ValueError, OverflowError):
        return _unavailable("bad_response")


class HttpFaceFinder:
    """POSTs the picture's bytes and maps the service's three answers onto the port's. It never
    follows a redirect: the service has no way out, and a picture must not leave through Nora."""

    def __init__(self, url: str, *, timeout_seconds: float) -> None:
        self._url = url.rstrip("/") + "/faces"
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def find_faces(self, data: bytes) -> FaceResult:
        try:
            async with aiohttp.ClientSession(timeout=self._timeout) as session, session.post(
                    self._url, data=data, allow_redirects=False,
                    headers={"Content-Type": "application/octet-stream"}) as response:
                return _answer(response.status, await _body(response))
        except TimeoutError:
            return _unavailable("timeout")
        except aiohttp.ClientError:
            return _unavailable("unreachable")

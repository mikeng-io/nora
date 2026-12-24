"""The gallery: the pictures and videos of the posts a unit holds, one row for each medium, as one
person may see them, and the keys they are asked for by."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from nora.domain.api import InvalidCursorError, decode_cursor, encode_cursor

#: Which bytes of a medium: its small copy, or the original.
Size = Literal["small", "full"]


@dataclass(frozen=True, slots=True)
class MediumKey:
    """One medium of one unit's copy of a post: the copy's own id, and its place in the post."""

    post: UUID
    position: int

    def encode(self) -> str:
        return encode_cursor({"v": 1, "m": str(self.post), "p": self.position})

    def blob(self, size: Size) -> str:
        """The opaque key of its bytes, which names the medium and never a hash."""
        return encode_cursor({"v": 1, "m": str(self.post), "p": self.position, "s": size})


def medium_in(data: Mapping[str, object], fields: set[str]) -> MediumKey | None:
    """The medium that a decoded token of exactly `fields` names, or None."""
    post, position = data.get("m"), data.get("p")
    if (set(data) != fields or type(data["v"]) is not int or data["v"] != 1
            or not isinstance(post, str) or type(position) is not int
            or not 1 <= position < 2**31):
        return None
    try:
        parsed = UUID(post)
    except ValueError:
        return None
    return MediumKey(parsed, position) if str(parsed) == post else None


def decode_medium(token: str) -> MediumKey | None:
    """The medium an id names, or None when it is not one."""
    try:
        return medium_in(decode_cursor(token), {"v", "m", "p"})
    except InvalidCursorError:
        return None


def decode_blob(token: str) -> tuple[MediumKey, Size] | None:
    """The medium and size a blob key names, or None when it is not a gallery key."""
    try:
        data = decode_cursor(token)
    except InvalidCursorError:
        return None
    medium, size = medium_in(data, {"v", "m", "p", "s"}), data.get("s")
    if medium is None or (size != "small" and size != "full"):
        return None
    return medium, "small" if size == "small" else "full"


@dataclass(frozen=True, slots=True)
class GalleryPlace:
    """The last row of a page, in `shared_at desc, id`, within one unit's walk."""

    unit: str
    shared_at: datetime
    medium: MediumKey

    def encode(self) -> str:
        return encode_cursor({
            "v": 1, "u": self.unit, "t": self.shared_at.astimezone(UTC).isoformat(),
            "m": str(self.medium.post), "p": self.medium.position,
        })

    @classmethod
    def parse(cls, token: str, unit: str) -> GalleryPlace:
        data = decode_cursor(token)
        medium, raw = medium_in(data, {"v", "u", "t", "m", "p"}), data.get("t")
        if medium is None or data["u"] != unit or not isinstance(raw, str):
            raise InvalidCursorError("invalid gallery cursor")
        try:
            at = datetime.fromisoformat(raw)
            if at.utcoffset() is None:
                raise InvalidCursorError("invalid gallery cursor")
            return cls(unit, at.astimezone(UTC), medium)
        except (ValueError, OverflowError) as exc:
            raise InvalidCursorError("invalid gallery cursor") from exc


@dataclass(frozen=True, slots=True)
class SmallCopy:
    sha256: str
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class PostMedium:
    """One held medium of a post shared at `shared_at` with `in_post` media taken in. The
    original's measures, upright, are known once it was looked at for a small copy, whether or not
    one could be made. `caption` and `reading` are as they are stored, and only where asked for."""

    key: MediumKey
    unit: str
    graph_id: str
    network: str
    poster: str
    shared_at: datetime
    sha256: str
    media_type: str
    size: int
    in_post: int
    small: SmallCopy | None
    width: int | None
    height: int | None
    seconds: float | None
    caption: str | None = None
    reading: str | None = None

    @property
    def place(self) -> GalleryPlace:
        return GalleryPlace(self.unit, self.shared_at, self.key)

    @property
    def is_video(self) -> bool:
        return self.media_type.startswith("video/")


@dataclass(frozen=True, slots=True)
class GalleryFilter:
    """What a list is narrowed by. `named` is every id of the one person it must show, and is empty
    for somebody nobody may name: they are looked for all the same, and found nowhere."""

    since: datetime | None = None
    until: datetime | None = None
    named: Collection[str] | None = None


class GalleryStore(Protocol):
    """The media of the posts that somebody in the unit may read."""

    async def page(
        self, unit: str, chosen: GalleryFilter, *, after: GalleryPlace | None, limit: int,
        texts: bool = False,
    ) -> tuple[tuple[PostMedium, ...], bool]:
        """At most `limit` rows after `after`, newest first, and whether that is all of them:
        posts whose poster nobody can answer for now are left out."""
        ...

    async def medium(self, key: MediumKey) -> PostMedium | None:
        """One medium with its caption and reading."""
        ...

    async def showing(
        self, unit: str, pictures: Collection[str],
    ) -> tuple[tuple[PostMedium, ...], bool]:
        """The unit's media whose bytes are one of `pictures`, newest first, and whether that is
        all of them, as in `page`."""
        ...

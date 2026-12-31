"""Read use cases for `files/media`: a unit's posts as one person may see them, one medium, and
its bytes. Memory says which posts they may see and who is named; what they may not see answers
like what does not exist. Nothing here logs a hash, a name, a caption or a word searched for."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, TypeVar

from nora.agent.egress import mask_coordinates
from nora.domain.api import (
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
)
from nora.domain.blobs import CheckedBlob, CheckedBlobs
from nora.domain.media import sniff_media_type
from nora.domain.sent import SentPicture
from nora.media.domain.gallery import (
    GalleryFilter,
    GalleryPlace,
    GalleryStore,
    PostMedium,
    decode_blob,
    decode_medium,
)

log = logging.getLogger("nora.media.gallery")

T = TypeVar("T")
T_co = TypeVar("T_co", covariant=True)

MEDIA_SOURCE = "files.media"
BLOBS_SOURCE = "files.media_blobs"
ORDER = "shared_at desc,id"
#: What a browser may be handed as the picture or video it is.
SERVED_TYPES = ("image/webp", "image/jpeg", "image/png", "image/gif", "video/mp4")

#: How many media one page of a search looks through, and how many before others get their turn.
_LOOKED_THROUGH = 300
AT_ONCE = 5


class Named(Protocol):
    """Somebody who may be named now."""

    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str: ...


class Nameable(Named, Protocol):
    @property
    def ids(self) -> tuple[str, ...]: ...

    @property
    def refused(self) -> frozenset[str]: ...


class SeenPost(Protocol):
    @property
    def poster(self) -> Named | None: ...

    @property
    def named(self) -> tuple[Nameable, ...]: ...


class Seen(Protocol[T_co]):
    @property
    def loaded(self) -> T_co: ...

    @property
    def posts(self) -> Mapping[str, SeenPost]: ...

    @property
    def named(self) -> bool: ...

    @property
    def complete(self) -> bool: ...

    @property
    def access(self) -> object: ...


class PostAuthority(Protocol):
    """Memory's answer to whom a unit's posts may be shown and whom they may name; every method
    raises when that could not be settled."""

    async def still(self, viewer: str, access: object) -> bool:
        """Whether the viewer may read exactly what they could when `read` gave that `access`."""
        ...

    async def nameable(self, unit: str, person_id: str) -> Nameable | None: ...

    async def read(
        self, viewer: str, unit: str, load: Callable[[], Awaitable[T]],
        posters: Callable[[T], Mapping[str, str]],
        *, naming: bool = True,
    ) -> Seen[T] | None: ...


@dataclass(frozen=True)
class ShownMedium:
    """One medium with the people this viewer may be told of; the texts are screened."""

    medium: PostMedium
    poster: Named | None
    people: tuple[Named, ...]
    caption: str | None = None
    reading: str | None = None


@dataclass(frozen=True)
class LookedPosts:
    """What a page may show of the posts, how far it looked, or None when there is no more, and
    whether everybody it rests on could be asked about."""

    items: tuple[ShownMedium, ...]
    through: GalleryPlace | None
    complete: bool


@dataclass(frozen=True)
class OpenedMedium:
    """Checked bytes and what they are, by their own signature."""

    media_type: str
    blob: CheckedBlob


class NotVisible(Exception):  # noqa: N818 — an answer ("nothing found"), not an error
    """The viewer may not see it, or it does not exist: one answer for both."""


class Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """What was read changed while it was being read, or could not be read."""


def now_utc() -> datetime:
    return datetime.now(UTC)


async def answered(
    source: str, at: datetime, work: Callable[[], Awaitable[tuple[T, bool]]],
) -> Read[T]:
    """Run one read: its payload, and whether everybody it rests on could be asked about."""
    scope = Scope(kind=ScopeKind.SELF)
    try:
        payload, complete = await work()
    except NotVisible:
        return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=at,
                    source=source, scope=scope)
    except Exception as exc:  # noqa: BLE001 — fail closed; the message may name what was read
        # Unsettled is an expected answer, also of a part that is switched off: no fault to report.
        level = logging.WARNING if isinstance(exc, Unsettled) else logging.ERROR
        log.log(level, "%s read failed: error=%s", source, type(exc).__name__)
        return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=at,
                    source=source, scope=scope, failed_sources=(source,), complete=False)
    return Read(outcome=ReadOutcome.OK, payload=payload, observed_at=at, source=source,
                scope=scope, complete=complete)


def released(raw: str | None, screen: Callable[[str], str | None]) -> str | None:
    """Coordinates are masked whatever the content checks say; screened text is left out."""
    masked = mask_coordinates(raw) if raw else None
    return None if not masked or screen(masked) else masked


def says(texts: Iterable[str | None], words: Collection[str]) -> bool:
    """Whether every word is in the texts exactly as they are released."""
    said = " ".join(filter(None, texts)).casefold()
    return all(word in said for word in words)


def posters(rows: Collection[PostMedium]) -> dict[str, str]:
    return {row.graph_id: row.poster for row in rows}


def named_on(post: SeenPost, medium: PostMedium) -> tuple[Nameable, ...]:
    """Whom one medium of a post may be said to show: a name belongs to the post, and a refusal to
    the picture it was said of."""
    return tuple(person for person in post.named if medium.sha256 not in person.refused)


class GalleryReads:
    def __init__(
        self, *, store: GalleryStore, posts: PostAuthority, screen: Callable[[str], str | None],
        blobs: CheckedBlobs | None = None, clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._store = store
        self._posts = posts
        self._screen = screen
        self._blobs = blobs
        self._clock = clock

    def for_outside(self) -> None:
        """An MCP client is shown pictures of group rooms alone, and of a post none."""
        return None

    async def sent_with(
        self, viewer: str, asked: Collection[tuple[str, str]],
    ) -> dict[tuple[str, str], SentPicture]:
        """Nothing: where no room's pictures are shown, none is shown beside a message."""
        return {}

    async def list_media(
        self, viewer: str, *, unit: str, limit: int, cursor: str | None = None,
        person: str | None = None, room: str | None = None, since: datetime | None = None,
        until: datetime | None = None, words: str = "",
    ) -> Read[Page[ShownMedium]]:
        """The unit's media, newest first, as `looked` finds them; no post is in a `room`."""
        after = GalleryPlace.parse(cursor, unit) if cursor is not None else None

        async def _work() -> tuple[Page[ShownMedium], bool]:
            if room is not None:
                raise NotVisible
            found = await self.looked(
                viewer, unit=unit, limit=limit, after=after, person=person, since=since,
                until=until, words=words)
            return Page(
                items=found.items, order=ORDER, complete=found.complete,
                next_cursor=found.through.encode() if found.through is not None else None,
            ), found.complete

        return await answered(MEDIA_SOURCE, self._clock(), _work)

    async def looked(
        self, viewer: str, *, unit: str, limit: int, after: GalleryPlace | None,
        person: str | None, since: datetime | None, until: datetime | None, words: str,
    ) -> LookedPosts:
        """The unit's media after `after`. `person` keeps those that name them now, and `words`
        those whose released texts hold every one. It looks through a bounded number: with either
        there may be few, or none, and more to come."""
        # Somebody who is off takes the same path as somebody in no picture, so that neither an
        # outage nor the time it takes tells them apart.
        wanted = tuple(word.casefold() for word in words.split())
        most = _LOOKED_THROUGH if wanted else limit
        named: tuple[str, ...] | None = None
        every = more = True
        passed: PostMedium | None = None  # Looked at last and not found.

        async def _rows() -> tuple[PostMedium, ...]:
            """What may go on the page; the next page follows the last."""
            nonlocal named, every, more, passed
            if person is not None:
                who = await self._posts.nameable(unit, person)
                named = who.ids if who is not None else ()
            rows, every = await self._store.page(
                unit, GalleryFilter(since, until, named), after=after, limit=most + 1,
                texts=bool(wanted))
            looked, more = rows[:most], len(rows) > most
            if not wanted:
                return looked
            found = []
            for at, row in enumerate(looked):
                if self._says(row, wanted):
                    found.append(row)
                    if len(found) == limit:
                        more = more or at + 1 < len(looked)
                        return tuple(found)
                if at % AT_ONCE == AT_ONCE - 1:
                    await asyncio.sleep(0)  # Others are answered meanwhile.
            if more and looked[-1] not in found:
                passed = looked[-1]
                found.append(passed)
            return tuple(found)

        seen = await self._posts.read(viewer, unit, _rows, posters)
        if seen is None:
            raise NotVisible
        if named is not None and not seen.named:
            raise Unsettled
        rows = seen.loaded
        # The cursor names the last row, and may only name one this answer releases.
        if more and rows[-1].graph_id not in seen.posts:
            raise Unsettled
        return LookedPosts(
            tuple(shown for row in rows if (shown := self._shown(seen, row)) is not None
                  and row is not passed
                  and (named is None or any(p.id in named for p in shown.people))),
            rows[-1].place if more else None,
            every and seen.complete)

    def _says(self, row: PostMedium, words: Collection[str]) -> bool:
        return says(map(self._text, (row.caption, row.reading)), words)

    def _shown(self, seen: Seen[T], row: PostMedium, *, texts: bool = False) -> ShownMedium | None:
        post = seen.posts.get(row.graph_id)
        if post is None:
            return None
        return ShownMedium(
            row, post.poster, named_on(post, row),
            caption=self._text(row.caption) if texts else None,
            reading=self._text(row.reading) if texts else None)

    def _text(self, raw: str | None) -> str | None:
        return released(raw, self._screen)

    async def get_medium(self, viewer: str, ref: str) -> Read[ShownMedium]:
        key = decode_medium(ref)

        async def _work() -> tuple[ShownMedium, bool]:
            if key is None:
                raise NotVisible
            asked = await self._store.medium(key)
            if asked is None:
                raise NotVisible

            async def _again() -> tuple[PostMedium, ...]:
                now = await self._store.medium(key)
                return () if now is None else (now,)

            seen = await self._posts.read(viewer, asked.unit, _again, posters)
            shown = (self._shown(seen, seen.loaded[0], texts=True)
                     if seen is not None and seen.loaded else None)
            if seen is None or shown is None:
                raise NotVisible
            return shown, seen.complete

        return await answered(MEDIA_SOURCE, self._clock(), _work)

    async def get_blob(self, viewer: str, token: str) -> Read[OpenedMedium]:
        """The bytes of a medium or of its small copy. Whether both may still be read is asked
        after the whole file was checked, which can take a while."""
        named = decode_blob(token)

        async def _work() -> tuple[OpenedMedium, bool]:
            blobs = self._blobs
            if blobs is None:
                raise Unsettled
            if named is None:
                raise NotVisible
            key, size = named
            asked = await self._store.medium(key)
            if asked is None:
                raise NotVisible

            def _sha256(row: PostMedium) -> str | None:
                return row.sha256 if size == "full" else row.small.sha256 if row.small else None

            async def _open() -> tuple[tuple[PostMedium, CheckedBlob], ...]:
                sha256 = _sha256(asked)
                blob = await blobs.open(key=sha256) if sha256 is not None else None
                now = await self._store.medium(key)
                if blob is None or now is None or _sha256(now) != blob.sha256:
                    return ()
                return ((now, blob),)

            seen = await self._posts.read(  # Bytes need nobody's name.
                viewer, asked.unit, _open, lambda found: posters([row for row, _ in found]),
                naming=False)
            if seen is None or not seen.loaded or not seen.posts:
                raise NotVisible
            ((_, blob),) = seen.loaded
            media_type = sniff_media_type(blob.head)
            if media_type not in SERVED_TYPES:
                raise NotVisible
            return OpenedMedium(media_type, blob), True

        return await answered(BLOBS_SOURCE, self._clock(), _work)

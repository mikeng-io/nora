"""Read use cases for `files/media` as a whole: a unit's posts, and beside them the pictures and
videos people sent, as far as a person's own clearance opens them. Whom Nora
recognised in one is told where it is opened. Nothing here logs a hash, a name, a room or a word
searched for."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from nora.domain.api import NamedRoom, Page, Read
from nora.domain.blobs import CheckedBlob, CheckedBlobs
from nora.domain.media import HANDLE_CHARS, sniff_media_type
from nora.domain.sent import SentPicture
from nora.domain.sightings import PictureFaces
from nora.media.app.gallery import (
    AT_ONCE,
    BLOBS_SOURCE,
    MEDIA_SOURCE,
    ORDER,
    SERVED_TYPES,
    GalleryReads,
    Named,
    NotVisible,
    OpenedMedium,
    ShownMedium,
    Unsettled,
    answered,
    now_utc,
    released,
    says,
)
from nora.media.app.room_access import Authority
from nora.media.domain.attachments import FileKey, FileScope, decode_file
from nora.media.domain.gallery import Size
from nora.media.domain.sent_media import (
    NOTE_BYTES,
    Looked,
    RoomMedium,
    SentMediaStore,
    WallPlace,
    blob_key,
    decode_blob,
    holds_notes,
    one_page,
)

log = logging.getLogger(__name__)

#: How many of the rooms' pictures one page of a search looks through, beside as many of the posts'.
_LOOKED_THROUGH = 300
#: The most pictures told of at once for the messages of a thread or of a page of rows.
_OF_MESSAGES = 1000


@dataclass(frozen=True)
class ShownRoomMedium:
    """One picture or video of a room, as whoever may view that room sees it; `room` is None for
    the viewer's own direct room, and `full` the key of its own bytes, or None when they are not
    given: `may_tell_where` when that is because they may say where it was taken."""

    medium: RoomMedium
    room: NamedRoom | None
    full: str | None
    reading: str | None = None
    may_tell_where: bool = False
    #: Whom Nora recognised in it, whether she looks for faces there and whether she could.
    people: tuple[Named, ...] = ()
    faces_sought: bool = False
    faces_seen: bool = False


ShownItem = ShownMedium | ShownRoomMedium


class RoomFaces(Protocol):
    async def of(self, message: int, sha256: str) -> PictureFaces | None:
        """Who is in the picture of one message; None where nobody looks for faces."""
        ...


async def _tells(blob: CheckedBlob, media_type: str) -> bool:
    """Whether a picture's bytes hold notes that may say where it was taken."""
    before = b""
    async with aclosing(blob.pieces(0, blob.size)) as pieces:
        async for piece in pieces:
            if holds_notes(media_type, before + piece):
                return True
            before = piece[-NOTE_BYTES:]
    return False


class WholeGallery:
    def __init__(
        self, *, posts: GalleryReads, store: SentMediaStore, authority: Authority,
        screen: Callable[[str], str | None], blobs: CheckedBlobs | None = None,
        clock: Callable[[], datetime] = now_utc, faces: RoomFaces | None = None,
        outside: bool = False,
    ) -> None:
        self._outside = outside
        self._faces = faces
        self._posts = posts
        self._store = store
        self._authority = authority
        self._screen = screen
        self._blobs = blobs
        self._clock = clock

    def for_outside(self) -> WholeGallery:
        """The same for an MCP client: what people sent in group rooms and no post, nobody named in
        it, and only Nora's own small copy, which says nothing of where it is from."""
        return WholeGallery(
            posts=self._posts, store=self._store, authority=self._authority.for_outside(),
            screen=self._screen, blobs=self._blobs, clock=self._clock, outside=True)

    async def list_media(
        self, viewer: str, *, unit: str, limit: int, cursor: str | None = None,
        person: str | None = None, room: str | None = None, since: datetime | None = None,
        until: datetime | None = None, words: str = "",
    ) -> Read[Page[ShownItem]]:
        """The unit's pictures and videos, newest first. With `person` no room's is among them,
        because nobody is named there, and with `room` only that room's."""
        after = WallPlace.parse(cursor, unit) if cursor is not None else None

        async def _of_posts() -> Looked[ShownItem]:
            found = await self._posts.looked(
                viewer, unit=unit, limit=limit, after=after.among_posts if after else None,
                person=person, since=since, until=until, words=words)
            return Looked(
                tuple((WallPlace(shown.medium.place), shown) for shown in found.items),
                WallPlace(found.through) if found.through is not None else None, found.complete)

        async def _of_rooms(scope: FileScope) -> Looked[ShownItem]:
            wanted = tuple(word.casefold() for word in words.split())
            most = _LOOKED_THROUGH if wanted else limit
            page = await self._store.page(
                scope, after=after.among_files if after else None, limit=most, since=since,
                until=until, texts=bool(wanted))
            shown = await self._shown(viewer, page.media)
            rows = []
            for at, one in enumerate(shown):
                if not wanted or says((released(one.medium.reading, self._screen),), wanted):
                    rows.append((WallPlace(one.medium.place), one))
                if wanted and at % AT_ONCE == AT_ONCE - 1:
                    await asyncio.sleep(0)  # Others are answered meanwhile.
            return Looked(tuple(rows), WallPlace(page.after) if page.after is not None else None,
                          page.complete and len(shown) == len(page.media))

        async def _load(scope: FileScope) -> tuple[Page[ShownItem], bool]:
            inside = self._authority.within(scope, unit, room)
            parts: list[Looked[ShownItem]] = []
            # This also refuses a unit the viewer does not read.
            if room is None and not self._outside:
                parts.append(await _of_posts())
            if person is None:
                parts.append(await _of_rooms(inside))
            items, end = one_page(parts, limit)
            complete = all(part.complete for part in parts)
            return Page(items=items, order=ORDER, complete=complete,
                        next_cursor=end.last.encode() if end is not None else None), complete

        return await answered(
            MEDIA_SOURCE, self._clock(), lambda: self._authority.twice(
                viewer, _load, unit=unit))

    async def _shown(
        self, viewer: str, media: Collection[RoomMedium], *, texts: bool = False,
    ) -> tuple[ShownRoomMedium, ...]:
        """Those of `media` the viewer is shown: of a direct room, what its line shows them."""
        direct = await self._authority.direct_keys(viewer, [medium.file for medium in media])
        found = []
        for medium in media:
            room, key = medium.file.room, medium.file.key
            if room is None and key not in direct:
                continue
            # A video keeps where it was filmed: whoever joined later never had that from the app.
            full = direct.get(key) if room is None else (
                None if medium.is_video else blob_key(key, "full"))
            found.append(ShownRoomMedium(
                medium, self._authority.named(room) if room is not None else None,
                full if medium.media_type in SERVED_TYPES else None,
                released(medium.reading, self._screen) if texts else None,
                may_tell_where=room is not None and medium.is_video))
        return tuple(found)

    async def sent_with(
        self, viewer: str, asked: Collection[tuple[str, str]],
    ) -> dict[tuple[str, str], SentPicture]:
        """`SentPictures`, under the same access as every other read here."""
        wanted = {(message.removeprefix("item:"), handle): (message, handle)
                  for message, handle in asked if message and handle}
        if not wanted:
            return {}

        async def _load(scope: FileScope) -> dict[tuple[str, str], SentPicture]:
            page = await self._store.of_messages(
                scope, {message for message, _ in wanted}, _OF_MESSAGES)
            if not page.complete:
                log.warning("some pictures of messages could not be told")
            found = {}
            for one in await self._shown(viewer, page.media):
                key, small = one.medium.file.key, one.medium.small
                named = wanted.get((key.message, one.medium.file.sha256[:HANDLE_CHARS]))
                if named is not None:
                    found[named] = SentPicture(
                        key.encode(), one.medium.is_video, one.medium.width, one.medium.height,
                        one.medium.seconds, None if small is None else (
                            blob_key(key, "small"), small.sha256, small.width, small.height))
            return found

        return await self._authority.twice(viewer, _load)

    async def _one(self, viewer: str, scope: FileScope, key: FileKey) -> ShownRoomMedium:
        medium = await self._store.medium(scope, key)
        shown = await self._shown(viewer, (medium,), texts=True) if medium is not None else ()
        if not shown:
            raise NotVisible
        return shown[0]

    async def get_medium(self, viewer: str, ref: str) -> Read[ShownItem]:
        key = decode_file(ref)
        if key is None and not self._outside:
            return await self._posts.get_medium(viewer, ref)

        async def _load(scope: FileScope) -> tuple[ShownItem, bool]:
            if key is None:
                raise NotVisible
            shown = await self._with_people(await self._one(viewer, scope, key))
            if shown.room is None or shown.full is None or self._blobs is None:
                return shown, True
            tells = await self._tells_where(self._blobs, shown.medium.file.sha256)
            # It, or a name in it, may have gone while that was read.
            shown = await self._with_people(await self._one(viewer, scope, key))
            return (replace(shown, full=None, may_tell_where=True) if tells else shown,
                    tells is not None)

        return await answered(
            MEDIA_SOURCE, self._clock(), lambda: self._authority.twice(viewer, _load))

    @staticmethod
    async def _tells_where(blobs: CheckedBlobs, sha256: str) -> bool | None:
        """Whether its bytes may say where it was taken; None when they cannot be read now."""
        try:
            blob = await blobs.open(key=sha256)
            return blob is not None and await _tells(blob, sniff_media_type(blob.head))
        except Exception as exc:  # noqa: BLE001 — what is known of the picture is still shown
            log.warning("a picture's notes were not looked for: error=%s", type(exc).__name__)
            return None

    async def _with_people(self, shown: ShownRoomMedium) -> ShownRoomMedium:
        if self._faces is None or shown.room is None or shown.medium.is_video:
            return shown
        try:
            found = await self._faces.of(shown.medium.file.row, shown.medium.file.sha256)
            named = {} if found is None else await self._authority.people(found.people)
        except Exception as exc:  # noqa: BLE001 - the picture is shown, and that names are missing
            log.warning("files.media: who is in a picture was not read: %s", type(exc).__name__)
            return replace(shown, faces_sought=True)
        if found is None:
            return shown
        people = {person.id: person for person in named.values()}
        return replace(shown, people=tuple(people[one] for one in sorted(people)),
                       faces_sought=True, faces_seen=found.looked)

    async def opened(self, viewer: str, ref: str) -> ShownRoomMedium | None:
        """The room's picture `ref` names, as the viewer may see it now; None when they may not,
        or when it names none."""
        key = decode_file(ref)
        if key is None:
            return None

        async def _load(scope: FileScope) -> ShownRoomMedium | None:
            try:
                return await self._with_people(await self._one(viewer, scope, key))
            except NotVisible:
                return None

        return await self._authority.twice(viewer, _load)

    async def get_blob(self, viewer: str, token: str) -> Read[OpenedMedium]:
        """The bytes of a medium or of its small copy. Whether both may still be read is asked
        after the whole file was checked, which can take a while."""
        named = decode_blob(token)
        if named is None and not self._outside:
            return await self._posts.get_blob(viewer, token)

        async def _load(scope: FileScope) -> tuple[OpenedMedium, bool]:
            if named is None or (self._outside and named[1] != "small"):
                raise NotVisible
            key, size = named
            if self._blobs is None:
                raise Unsettled
            sha256 = self._sha256(await self._one(viewer, scope, key), size)
            blob = await self._blobs.open(key=sha256)
            if blob is None:
                raise NotVisible
            media_type = sniff_media_type(blob.head)
            # A film that was sent as a picture tells too, whatever it holds.
            if media_type not in SERVED_TYPES or (
                    size == "full" and await _tells(blob, media_type)):
                raise NotVisible
            if self._sha256(await self._one(viewer, scope, key), size) != blob.sha256:
                raise NotVisible
            return OpenedMedium(media_type, blob), True

        return await answered(
            BLOBS_SOURCE, self._clock(), lambda: self._authority.twice(viewer, _load))

    @staticmethod
    def _sha256(shown: ShownRoomMedium, size: Size) -> str:
        """What the key names: a direct room's own bytes are opened by its line alone."""
        medium = shown.medium
        if size == "small" and medium.small is not None:
            return medium.small.sha256
        if size == "full" and shown.room is not None and shown.full is not None:
            return medium.file.sha256
        raise NotVisible

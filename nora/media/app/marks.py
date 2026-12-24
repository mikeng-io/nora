"""Read use cases for the marks on a picture and for a person's own references. A possible match is
worked out as the picture is opened, told to that person alone and kept nowhere: nothing here logs
a hash, a name, a place in a picture or how many faces it has."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from nora.domain.api import Page, Read, encode_cursor
from nora.domain.faces import FaceResult
from nora.media.app.face_look import measured
from nora.media.app.gallery import (
    Named,
    NotVisible,
    PostAuthority,
    Unsettled,
    answered,
    named_on,
    now_utc,
    posters,
)
from nora.media.app.one_look import OneLook
from nora.media.domain.face_references import FaceReference, as_reference
from nora.media.domain.faces import Face, Reference
from nora.media.domain.gallery import GalleryStore, PostMedium, SmallCopy, decode_medium
from nora.media.domain.marks import Box, MarkState, names_only, place
from nora.media.domain.recognition import HeldItem, PersonStanding

log = logging.getLogger("nora.media.gallery")

_MARKS_SOURCE = "files.media_marks"
_REFERENCES_SOURCE = "files.references"
_MARKS_ORDER = "face"
_REFERENCES_ORDER = "learned_from_at desc,id"


class UnitReferences(Protocol):
    """The references a unit holds, and what decides whether they may be used now."""

    async def held(self, unit: str) -> tuple[FaceReference, ...]: ...

    async def standings(
        self, unit: str, person_ids: set[str],
    ) -> Mapping[str, PersonStanding]: ...


class SentPicture(Protocol):
    @property
    def people(self) -> tuple[Named, ...]: ...

    @property
    def faces_seen(self) -> bool: ...


class SentPictures(Protocol):
    async def opened(self, viewer: str, ref: str) -> SentPicture | None:
        """The room's picture `ref` names; None when the viewer may not see it, or it names none."""
        ...


@dataclass(frozen=True)
class ShownMark:
    id: str
    state: MarkState
    person: Named | None
    box: Box | None


@dataclass(frozen=True)
class OwnReference:
    """One of the caller's own references; `picture` is the medium it came from and its small
    copy, while they may see it."""

    held: FaceReference
    picture: tuple[PostMedium, SmallCopy] | None


@dataclass(frozen=True)
class _Looked:
    """One medium before its names were read. `found` is None when it was not looked at, `viewer`
    when no possible match may be told, `settled` false when that is unknown. `told` is the face
    each person said is theirs, `poster` a canonical id."""

    medium: PostMedium
    found: FaceResult | None
    references: Mapping[str, Sequence[Reference]]
    told: Mapping[str, Face]
    poster: str
    viewer: Named | None
    settled: bool


class MarkReads:
    """`look` and `references` are None while recognition is off: the names already known, and no
    places, are all that is told. `rooms` says whether a viewer may see a picture sent in a room."""

    def __init__(
        self, *, store: GalleryStore, posts: PostAuthority, look: OneLook | None,
        references: UnitReferences | None, clock: Callable[[], datetime] = now_utc,
        rooms: SentPictures | None = None,
    ) -> None:
        self._rooms = rooms
        self._store = store
        self._posts = posts
        self._look = look
        self._references = references
        self._clock = clock

    async def marks(self, viewer: str | None, ref: str) -> Read[Page[ShownMark]]:
        """The faces of one picture as `viewer` may be told of them, then the people named in the
        post who were not found. Access is asked before the look and again after it. Without a
        viewer, who asks may read neither these nor references."""
        key = decode_medium(ref)

        async def _work() -> tuple[Page[ShownMark], bool]:
            if viewer is not None and key is None and self._rooms is not None and (
                    sent := await self._rooms.opened(viewer, ref)) is not None:
                # No face is looked for again, so nobody has a place, and without a look of her
                # own it never says that nobody is in it.
                return Page(items=tuple(
                    ShownMark(encode_cursor({"v": 1, "r": ref, "n": n}), "recognised", one, None)
                    for n, one in enumerate(sent.people)), order=_MARKS_ORDER,
                    complete=sent.faces_seen), sent.faces_seen
            asked = await self._store.medium(key) if key is not None else None
            if viewer is None or key is None or asked is None:
                raise NotVisible

            async def _held() -> tuple[PostMedium, ...]:
                return (asked,)

            # Asked before the look too: how long one takes would tell that the picture is held.
            first = await self._posts.read(viewer, asked.unit, _held, posters, naming=False)
            if first is None or asked.graph_id not in first.posts:
                raise NotVisible

            async def _looked() -> tuple[_Looked, ...]:
                looked = await self._looked(viewer, asked)
                now = await self._store.medium(key)
                return () if now is None or now.sha256 != asked.sha256 else (looked,)

            seen = await self._posts.read(
                viewer, asked.unit, _looked, lambda found: posters([row.medium for row in found]))
            if seen is None or not seen.loaded or asked.graph_id not in seen.posts:
                raise NotVisible
            [looked] = seen.loaded
            named: dict[str, Named] = {
                p.id: p for p in named_on(seen.posts[asked.graph_id], asked)}
            me = looked.viewer.id if looked.viewer else None
            if looked.found is None or not seen.named:
                marks, complete = names_only(
                    key, named, confirmed=me if me in looked.told else None), False
            else:
                marks, complete = place(
                    key, looked.found, faces_in(asked, looked.found, looked.poster),
                    named=named, viewer=me, references=looked.references,
                    alone=asked.in_post == 1, told=looked.told)
            people = {**({looked.viewer.id: looked.viewer} if looked.viewer else {}), **named}
            complete = complete and looked.settled and seen.complete
            return Page(items=tuple(
                ShownMark(m.id, m.state, people[m.person] if m.person else None, m.box)
                for m in marks), order=_MARKS_ORDER, complete=complete), complete

        return await answered(_MARKS_SOURCE, self._clock(), _work)

    async def _looked(self, viewer: str, medium: PostMedium) -> _Looked:
        nothing = _Looked(medium, None, {}, {}, medium.poster, None, False)
        if self._look is None or self._references is None:
            return nothing
        found = await looked_at(self._look, medium)
        try:
            references, told, poster = await by_person(self._references, medium)
        except Exception as exc:  # noqa: BLE001 - nothing to compare with is not looked at
            log.warning("files.media: references not read: %s", type(exc).__name__)
            return nothing
        try:
            me = await self._posts.nameable(medium.unit, viewer)
        except Exception as exc:  # noqa: BLE001 - no possible match is told on a doubt
            log.warning("files.media: a possible match not settled: %s", type(exc).__name__)
            return _Looked(medium, found, references, told, poster, None, False)
        return _Looked(medium, found, references, told, poster, me, True)

    async def references(self, viewer: str | None, unit: str) -> Read[Page[OwnReference]]:
        """The viewer's own references in `unit`, newest first; somebody off or gone has none."""

        async def _work() -> tuple[Page[OwnReference], bool]:
            references = self._references
            if viewer is None:
                raise NotVisible
            if references is None:
                raise Unsettled

            async def _own() -> tuple[list[FaceReference], tuple[PostMedium, ...], bool]:
                me = await self._posts.nameable(unit, viewer)
                mine = [] if me is None else [
                    ref for ref in await references.held(unit) if ref.person_id in me.ids]
                if not mine:
                    return [], (), True
                return mine, *await self._store.showing(
                    unit, {ref.face.picture_sha256 for ref in mine})

            seen = await self._posts.read(
                viewer, unit, _own, lambda found: posters(found[1]), naming=False)
            if seen is None:
                raise NotVisible
            mine, rows, every = seen.loaded
            pictures: dict[str, tuple[PostMedium, SmallCopy]] = {}
            for row in rows:
                if row.graph_id in seen.posts and row.small is not None:
                    pictures.setdefault(row.sha256, (row, row.small))
            mine.sort(key=lambda ref: str(ref.id))
            mine.sort(key=lambda ref: ref.face.source_at, reverse=True)
            return Page(items=tuple(
                OwnReference(ref, pictures.get(ref.face.picture_sha256)) for ref in mine),
                order=_REFERENCES_ORDER, complete=every), every

        return await answered(_REFERENCES_SOURCE, self._clock(), _work)


async def looked_at(look: OneLook, medium: PostMedium) -> FaceResult | None:
    """One look, or None when there was none, or when what it saw is turned another way than the
    picture is shown, so that its places mean nothing."""
    found = await look.at(medium)
    if found is None or (medium.width is not None and (
            medium.width, medium.height) != (found.width, found.height)):
        return None
    return found


async def by_person(
    references: UnitReferences, medium: PostMedium,
) -> tuple[dict[str, list[Reference]], dict[str, Face], str]:
    """The references of the medium's unit under each person's canonical id, the face in it that
    each person who said so said is theirs, and the canonical id of its poster."""
    # Who may be named now is asked with the names, and for whoever looks; no others are compared.
    held = await references.held(medium.unit)
    people = await references.standings(
        medium.unit, {medium.poster} | {ref.person_id for ref in held})
    found: dict[str, list[Reference]] = {}
    told: dict[str, Face] = {}
    for ref in held:
        canonical = people[ref.person_id].ids[0]
        own = as_reference(ref, canonical, refused=people[ref.person_id].refused)
        found.setdefault(canonical, []).append(own)
        if ref.face.confirmed and ref.face.picture_sha256 == medium.sha256:
            told[canonical] = own.face
    return found, told, people[medium.poster].ids[0]


def faces_in(medium: PostMedium, found: FaceResult, poster: str) -> list[Face]:
    """The faces of a medium as posted by `poster`, their canonical id."""
    item = HeldItem(network=medium.network, item_id=medium.graph_id, poster=medium.poster,
                    taken_at=medium.shared_at, media=(), copies={})
    return measured(found.faces, item, picture=medium.sha256, matcher=found.fingerprint,
                    poster=poster, truncated=found.truncated)

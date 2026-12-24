"""Name the members a held social item shows, in every unit that holds it, beside its reading."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass

from nora.domain.sightings import Sighting, SightingBook
from nora.media.app.face_look import FaceLook, Seen, measured
from nora.media.domain.face_decision import decide
from nora.media.domain.face_references import FaceReference, as_reference
from nora.media.domain.faces import Face, MatcherSettings
from nora.media.domain.recognition import (
    HeldItem,
    HeldItems,
    LookResult,
    PersonStanding,
    References,
)
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.media.recognition")

#: How long an item may wait for its faces before it is raised without all of them.
FIND_SECONDS = 60.0
WRITE_SECONDS = 15.0


@dataclass(frozen=True, slots=True)
class Named:
    """What naming one item came to; `outage` when a failure that may pass was the reason it is
    unavailable."""

    #: None when nobody looked, because no unit asked about knows anybody's face.
    result: LookResult | None
    outage: bool = False


def _standing_for(against: Sequence[tuple[FaceReference, PersonStanding]], ended: str) -> str:
    """One value that changes when a comparison may now add a name; empty for nobody."""
    if not against:
        return ""
    everything = sorted(
        (person.ids, sorted(person.refused), stored.face.picture_sha256, stored.face.matcher,
         str(stored.face.quality.get("index")), stored.face.learned)
        for stored, person in against)
    return hashlib.sha256(repr((everything, ended)).encode()).hexdigest()


class Turns:
    """Naming goes first: a learning run waits here while any item is being named."""

    def __init__(self) -> None:
        self._naming = 0
        self._free = asyncio.Event()
        self._free.set()

    @contextlib.contextmanager
    def naming(self) -> Iterator[None]:
        self._naming += 1
        self._free.clear()
        try:
            yield
        finally:
            self._naming -= 1
            if not self._naming:
                self._free.set()

    async def free(self) -> None:
        await self._free.wait()


class FaceNaming:
    """Looks at an item once and compares its faces with each unit's own references. It never
    raises and never outlasts its time: whatever it could not do is `unavailable`."""

    def __init__(
        self, *, look: FaceLook, items: HeldItems, references: References,
        sightings: SightingBook, metrics: Metrics, turns: Turns,
        find_seconds: float = FIND_SECONDS, write_seconds: float = WRITE_SECONDS,
    ) -> None:
        self._look = look
        self._items = items
        self._references = references
        self._sightings = sightings
        self._metrics = metrics
        self._turns = turns
        self._find_seconds = find_seconds
        self._write_seconds = write_seconds

    async def beside_reading(self, network: str, item_id: str) -> LookResult | None:
        """Name an arriving item ahead of any learning, before its perception is recorded. None
        when nobody looked: no unit holds the item, or knows anybody's face."""
        with self._turns.naming():
            try:
                async with asyncio.timeout(self._write_seconds):
                    item = await self._items.item(network, item_id)
            except Exception as exc:  # noqa: BLE001 - naming never fails a reading
                log.warning("recognition: an item could not be read: %s", type(exc).__name__)
                self._metrics.inc("nora_recognition_looks_total", outcome="unavailable")
                return "unavailable"
            return None if item is None else (await self.name(item)).result

    async def name(
        self, item: HeldItem, *, units: Collection[str] | None = None, seen: Seen | None = None,
    ) -> Named:
        """Name an item in `units`, or in every unit that holds it, from what was `seen` of it or
        else from a look."""
        looked = seen is None
        if seen is None:
            try:
                async with asyncio.timeout(self._write_seconds):
                    known = [await self.known(unit) for unit in item.copies
                             if units is None or unit in units]
            except Exception as exc:  # noqa: BLE001 - no face is measured on a doubt
                log.warning("recognition: who is known was not read: %s", type(exc).__name__)
                self._metrics.inc("nora_recognition_looks_total", outcome="unavailable")
                return Named("unavailable", outage=True)
            if not any(known):
                return Named(None)
            seen = await self._look.item(item, seconds=self._find_seconds)
        compared = True
        for unit, graph_id in item.copies.items():
            if units is None or unit in units:
                compared &= await self._in_unit(unit, graph_id, item, seen)
        found = sum(len(still.faces) for still in seen.stills)
        result: LookResult = (
            "unavailable" if not (seen.complete and compared)
            else "found" if found else "nothing_found")
        if looked:
            self._metrics.inc("nora_recognition_faces_total", found, answer="found")
            self._metrics.inc("nora_recognition_looks_total", outcome=result)
        return Named(result, seen.outage or not compared)

    async def known(self, unit: str) -> str:
        """What stands for all that a face in `unit` is compared with now, and for the names that
        were taken from its posts: a post that lost one is to be compared again."""
        return (await self._against(unit))[2]

    async def known_and_whole(self, unit: str) -> tuple[str, bool]:
        """`known`, and whether nobody whose face is held there had to be left out unread."""
        _, people, known = await self._against(unit)
        return known, all(person.standing != "unreadable" for person in people.values())

    async def _against(
        self, unit: str, *posters: str,
    ) -> tuple[list[tuple[FaceReference, PersonStanding]], Mapping[str, PersonStanding], str]:
        """The references a face may be compared with now, how everybody stands, and `known`."""
        # Read first, so that a name taken away while this is compared makes the post wait again.
        ended = await self._sightings.ended(unit)
        held = await self._references.held(unit)
        people = await self._references.standings(
            unit, {*posters, *(stored.person_id for stored in held)})
        against = [(stored, person) for stored in held
                   if (person := people[stored.person_id]).standing == "nameable"]
        if not against and any(people[stored.person_id].standing == "unreadable"
                               for stored in held):
            raise RuntimeError("nobody whose face is held can be read")
        return against, people, _standing_for(against, ended)

    async def _in_unit(self, unit: str, graph_id: str, item: HeldItem, seen: Seen) -> bool:
        """Compare with one unit's references and record its sure answers; False on a failure."""
        # `weighed` with "" keeps a post waiting, behind the others: it, or a service, failed.
        try:
            async with asyncio.timeout(self._write_seconds):
                if not any(still.faces for still in seen.stills):
                    await self._items.weighed(
                        unit, graph_id, None if seen.complete else "" if seen.outage
                        else await self.known(unit))
                    return True
                # Everybody by their canonical id: a claim reaches all of its person's posts.
                against, people, known = await self._against(unit, item.poster)
                references = [
                    as_reference(stored, person.ids[0], refused=person.refused)
                    for stored, person in against if stored.face.matcher == seen.fingerprint
                ]
                faces: list[Face] = [
                    face for still in seen.stills for face in measured(
                        still.faces, item, picture=still.key, matcher=seen.fingerprint,
                        poster=people[item.poster].ids[0], truncated=still.truncated)
                ]
                answers = decide(faces, references, MatcherSettings(matcher=seen.fingerprint))
                sure = [answer for answer in answers if answer.verdict == "sure"]
                await self._sightings.record(unit, [
                    Sighting(graph_id, answer.nearest.person, answer.nearest.face.picture,
                             seen.fingerprint, seen_in=tuple(sorted({
                                 face.medium for face in faces if face.key in answer.faces})))
                    for answer in sure if answer.nearest is not None
                ])
                await self._items.weighed(unit, graph_id, "" if seen.outage else known)
        except Exception as exc:  # noqa: BLE001 - one unit's failure is not another's
            log.warning("recognition: a unit's names were not recorded: %s", type(exc).__name__)
            with contextlib.suppress(Exception):
                await self._items.weighed(unit, graph_id, "")
            return False
        self._metrics.inc("nora_recognition_faces_total", len(sure), answer="sure")
        self._metrics.inc(
            "nora_recognition_faces_total", len(answers) - len(sure), answer="not_named")
        return True

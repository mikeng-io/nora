"""One learning run over a unit: gather the faces of its held pictures in memory, learn whose
they are, store what was learned and set right the sightings that rested on what was lost."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal

from nora.domain.sightings import SightingBook
from nora.media.app.face_look import (
    IN_A_ROW,
    ONE_PICTURE,
    PASSING,
    FaceLook,
    Pictured,
    Seen,
    measured,
)
from nora.media.app.face_naming import FIND_SECONDS, WRITE_SECONDS, FaceNaming, Turns
from nora.media.domain.face_decision import decide
from nora.media.domain.face_references import FaceReference, as_learned, as_reference
from nora.media.domain.faces import (
    Confirmation,
    Face,
    Learning,
    MatcherSettings,
    Reference,
    Refusal,
)
from nora.media.domain.recognition import (
    HeldItem,
    HeldItems,
    Learner,
    PersonStanding,
    References,
)
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.media.recognition")

RunOutcome = Literal["complete", "stopped_early", "unavailable", "failed"]


@dataclass(frozen=True, slots=True)
class RunLimits:
    """A picture takes about 0.3 s, so `pictures` take about half of `seconds`; the rest is for
    waiting while arriving items are named. Naming takes at most `naming_seconds` more."""

    pictures: int = 1500
    seconds: float = 900.0
    naming_seconds: float = 600.0


class _StoppedError(Exception):
    def __init__(self, outcome: RunOutcome) -> None:
        self.outcome = outcome


@dataclass(slots=True)
class _Gathered:
    """The faces of the pictures that could be read, in memory for this run only."""

    fingerprint: str = ""
    #: A listed picture had no bytes or could not be measured now, so what a person seems to
    #: lose may be only unseen.
    missing: bool = False
    pictures: dict[str, Pictured] = field(default_factory=dict)
    faces: list[tuple[HeldItem, Pictured]] = field(default_factory=list)

    def seen(self, item: HeldItem) -> Seen | None:
        """What a look at the item would measure, if every medium of it was measured here."""
        stills = [self.pictures.get(medium.sha256) for medium in item.media]
        if not stills or None in stills:
            return None
        return Seen(tuple(filter(None, stills)), self.fingerprint, complete=True)


class LearningRun:
    def __init__(
        self, *, look: FaceLook, items: HeldItems, references: References,
        sightings: SightingBook, naming: FaceNaming, learner: Learner, metrics: Metrics,
        turns: Turns, limits: RunLimits | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._look = look
        self._items = items
        self._references = references
        self._sightings = sightings
        self._naming = naming
        self._learner = learner
        self._metrics = metrics
        self._turns = turns
        self._limits = limits or RunLimits()
        self._clock = clock

    async def run(self, unit: str) -> RunOutcome:
        """Learn one unit. Only a complete run changes what the unit holds."""
        try:
            await self._learn(unit)
            outcome: RunOutcome = "complete"
        except _StoppedError as stopped:
            outcome = stopped.outcome
        except Exception as exc:  # noqa: BLE001 - the next run starts afresh
            log.error("recognition: a learning run failed: %s", type(exc).__name__)
            outcome = "failed"
        self._metrics.inc("nora_recognition_runs_total", outcome=outcome)
        if outcome != "complete":
            log.warning("recognition: a learning run ended early and changed nothing: %s", outcome)
        return outcome

    async def forget(self, unit: str) -> None:
        """Delete what may no longer be held in the unit: anything of someone who left it, or whose
        yes no longer stands, and a reference whose post may no longer be read. Where people are
        read from files nothing else notices a leave or a link."""
        held = await self._references.held(unit)
        people = {ref.person_id for ref in held} | await self._sightings.people(unit)
        standing = await self._references.standings(unit, people)
        for person_id, person in standing.items():
            if person.standing in ("left", "off"):
                await self._references.delete_person(person_id, unit=unit)
        learned, gone = await self._withdrawn(unit, held)
        losing = {standing[ref.person_id].ids for ref in learned if ref.face.source in gone
                  and standing[ref.person_id].standing == "nameable"}
        for ids in sorted(losing):
            faces = [ref.face for ref in held if ref.person_id in ids
                     and (ref.face.confirmed or ref.face.source not in gone)]
            still = {face.picture_sha256 for face in faces}
            # Ended before too, so a crash between the two leaves the next tick the same loss.
            for person_id in ids:
                await self._sightings.retire_unsupported(unit, person_id, still=still)
            await self._references.replace(unit, ids[0], faces)
            for person_id in ids:
                await self._sightings.retire_unsupported(unit, person_id, still=still)

    async def forget_withdrawn(self, unit: str) -> None:
        """`forget` in a unit that is off: nobody has left it, so only what rests on a post that may
        no longer be read goes, and the rest is there when the unit is put back."""
        learned, gone = await self._withdrawn(unit, await self._references.held(unit))
        await self._references.discard(unit, [ref for ref in learned if ref.face.source in gone])

    async def _withdrawn(
        self, unit: str, held: Collection[FaceReference],
    ) -> tuple[list[FaceReference], Collection[str]]:
        """The learned references, and which of their posts may no longer be read."""
        # What a person confirmed is theirs on their own word, not on the post's.
        learned = [ref for ref in held if not ref.face.confirmed]
        return learned, await self._items.withdrawn(unit, {ref.face.source for ref in learned})

    async def _learn(self, unit: str) -> None:
        posters = await self._items.posters(unit)
        people = await self._people(unit, posters)
        gathered = await self._gather(await self._items.pictures(
            unit, {poster for poster in posters if people[poster].standing == "nameable"},
            limit=self._limits.pictures))
        if gathered.fingerprint:  # Else no picture is held to say anyone's references are wrong.
            await self._weigh(unit, gathered)
        await self._apply(unit, gathered)

    async def _people(self, unit: str, person_ids: Collection[str]) -> Mapping[str, PersonStanding]:
        people = await self._references.standings(unit, person_ids)
        if any(person.standing == "unreadable" for person in people.values()):
            raise _StoppedError("unavailable")  # Without them another could get their face.
        return people

    async def _weigh(self, unit: str, gathered: _Gathered) -> None:
        """Learn from the gathered faces whose they are, and store it."""
        settings = MatcherSettings(matcher=gathered.fingerprint)
        stored = await self._references.held(unit)
        # Asked again: gathering takes minutes, and whoever said no meanwhile is no candidate.
        people = {person_id: person for person_id, person in (await self._people(
            unit, {item.poster for item, _ in gathered.faces} | {r.person_id for r in stored},
        )).items() if person.standing == "nameable"}
        faces = [
            face for item, still in gathered.faces if item.poster in people
            for face in measured(still.faces, item, picture=still.key,
                                 matcher=gathered.fingerprint, poster=people[item.poster].ids[0],
                                 truncated=still.truncated)
        ]
        held = [(ref, as_reference(ref, people[ref.person_id].ids[0])) for ref in stored
                if ref.person_id in people]
        same = [(ref, own) for ref, own in held if ref.face.matcher == gathered.fingerprint]
        faces += [own.face for ref, own in same
                  if ref.face.picture_sha256 not in gathered.pictures]
        learned = await self._learner(
            faces, settings,
            confirmed=[Confirmation(
                own.person, own.face.picture, own.face.index,
                poster_known=own.face.picture in gathered.pictures or ref.face.own_post,
            ) for ref, own in same if ref.face.confirmed],
            refused=[
                Refusal(person.ids[0], picture) for person in people.values()
                for picture in person.refused
            ],
        )
        await self._store(unit, learned, held, people, settings, unsure=gathered.missing)
        self._count(learned)

    async def _gather(self, items: Sequence[HeldItem]) -> _Gathered:
        """Every picture's faces, each picture measured once, or stop the run."""
        until = self._clock() + self._limits.seconds
        out = _Gathered()
        unmeasured: set[str] = set()
        in_a_row = 0
        for item in items:
            for medium in item.media:
                if medium.sha256 in unmeasured:
                    continue
                if medium.sha256 not in out.pictures:
                    await self._turns.free()
                    if self._clock() >= until:
                        raise _StoppedError("stopped_early")
                    result = await self._look.picture(medium.sha256)
                    if result is None:
                        out.missing = True
                        continue
                    if result.status == "unavailable":
                        unmeasured.add(medium.sha256)
                        if result.reason in PASSING:
                            in_a_row += 1
                            if result.reason not in ONE_PICTURE or in_a_row >= IN_A_ROW:
                                raise _StoppedError("unavailable")
                            out.missing = True
                        continue
                    in_a_row = 0
                    if out.fingerprint not in ("", result.fingerprint):
                        raise _StoppedError("unavailable")
                    out.fingerprint = result.fingerprint
                    out.pictures[medium.sha256] = Pictured(
                        medium.sha256, result.faces, result.truncated)
                out.faces.append((item, out.pictures[medium.sha256]))
        return out

    async def _store(
        self, unit: str, learned: Learning, held: Sequence[tuple[FaceReference, Reference]],
        people: Mapping[str, PersonStanding], settings: MatcherSettings, *, unsure: bool,
    ) -> None:
        """Replace everyone's references and end the sightings that rested on a lost one."""
        confirmed = [own for ref, own in held if ref.face.confirmed]
        given = {(person, ref.face.key): ref for person, refs in learned.references.items()
                 for ref in refs}
        claims = {(own.person, own.face.key) for own in confirmed}
        new = [ref for which, ref in given.items() if which not in claims]
        for person in sorted({p.ids[0] for p in people.values()}):
            # Each face they confirmed, and whether this run, if it could weigh it, bears it out.
            own_word = [(own, (person, own.face.key) in given
                         if own.face.matcher == settings.matcher else own.learned)
                        for own in confirmed if own.person == person]
            kept = {own.face.picture for own, _ in own_word}
            fallen = {own.face.picture for own, borne_out in own_word
                      if own.learned and not borne_out}
            # Without what others confirmed: their claims take no reference and no name from them.
            known = [*new, *(own for own, _ in own_word if own.face.matcher == settings.matcher)]
            faces = [as_learned(own.face, confirmed=True, learned=borne_out)
                     for own, borne_out in own_word]
            faces += [as_learned(ref.face) for ref in new
                      if ref.person == person and ref.face.picture not in kept]
            before = [own for _, own in held
                      if own.person == person and own.face.matcher == settings.matcher]
            still = {own.face.picture for own in before if own.face.picture not in fallen
                     and (own.face.picture in kept
                          or self._names(own.face, known, settings) == person)}
            lost = len(still) < len({own.face.picture for own in before})
            if lost and unsure:
                continue  # Something was not seen, so whoever would lose one stays as they were.
            still |= {face.picture_sha256 for face in faces} - fallen
            if lost:
                # Ended before too, so a crash between the two leaves the next run the same loss.
                await self._sightings.retire_unsupported(unit, person, still=still)
            if faces or any(own.person == person for _, own in held):
                await self._references.replace(unit, person, faces)
            if lost:
                await self._sightings.retire_unsupported(unit, person, still=still)

    @staticmethod
    def _names(face: Face, known: Sequence[Reference], settings: MatcherSettings) -> str | None:
        [answer] = decide([face], known, settings)
        return answer.person

    def _count(self, learned: Learning) -> None:
        self._metrics.inc(
            "nora_recognition_people_total", len(learned.references), outcome="learned")
        for reason, count in learned.not_learned.items():
            self._metrics.inc("nora_recognition_people_total", count, outcome=reason)

    async def _apply(self, unit: str, gathered: _Gathered) -> None:
        """Name the unit's held items not yet compared with what is known of its faces now."""
        # The last item may take this long, and still ends within the limit.
        until = self._clock() + self._limits.naming_seconds - (FIND_SECONDS + WRITE_SECONDS)
        known = await self._naming.known(unit)
        if not known:
            return  # There is nobody to compare a face with.
        in_a_row = 0
        for item in await self._items.waiting(unit, known, limit=self._limits.pictures):
            await self._turns.free()
            if self._clock() >= until:
                break
            named = await self._naming.name(item, units=(unit,), seen=gathered.seen(item))
            in_a_row = in_a_row + 1 if named.outage else 0
            if in_a_row >= IN_A_ROW:
                break  # It is not these posts: the face service or the database is down.
            if named.result not in (None, "unavailable"):
                await self._items.record_look(item, named.result)
        if waiting := await self._items.count_waiting(unit, await self._naming.known(unit)):
            log.info("recognition: held posts still waiting to be compared: %d", waiting)

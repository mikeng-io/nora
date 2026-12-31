"""The shared per-area dependencies every tool area builds from."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from typing import Any

from nora.agent.catalog.groups import TRANSCRIPT_READ_MAX
from nora.agent.clearance import Readers
from nora.agent.computer_ctx import build_computer_ctx
from nora.agent.links import LinkCarry
from nora.agent.tool_bundles import (
    ComputerDeps,
    ConversationDeps,
    LocationDeps,
    MediaDeps,
    MemoryDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
    TurnDeps,
)
from nora.agent.toolkit.clock import utc_now
from nora.agent.toolkit.files import (
    _FILE_LOOK_NOTES,
    _FILE_STATUS_NOTES,
    _LOOKABLE,
    _TEXT_KINDS,
    _file_note,
)
from nora.agent.toolkit.results import _record_media
from nora.agent.toolkit.rooms import _known_names
from nora.domain.clearance import Clearance, people_of
from nora.domain.computer_events import COGNITION_ADAPTOR, DREAMER_ACTOR_PREFIX
from nora.domain.external_files import (
    NOT_ACCEPTED,
    ExternalFileError,
    ExternalFileRef,
    FileBytes,
    resolve_file_code,
)
from nora.domain.lineage import LineageEntry, RenderRoom
from nora.domain.managed import AccessUnreadError
from nora.domain.media import HANDLE_CHARS, GifCandidate, MediaObject, born_in_room
from nora.domain.mobility_place_forecast import place_words
from nora.domain.models import PersonRef, TranscriptRow
from nora.domain.rollup import LOCAL_TZ
from nora.infra.social.readings import READ_CONCURRENCY as _INSTAGRAM_READ_CONCURRENCY

__all__ = [
    "ComputerDeps",
    "ConversationDeps",
    "LocationDeps",
    "MediaDeps",
    "MemoryDeps",
    "RuntimeDeps",
    "SocialWebDeps",
    "ToolCollaborators",
    "ToolDeps",
    "TurnDeps",
]

log = logging.getLogger("nora.tools")


@dataclass(frozen=True, slots=True)
class WhoseIsOpen:
    """The people of one unit, as they are named here, of whom whoever is here may be told."""

    unit: str
    people: tuple[PersonRef, ...]
    clearance: Clearance


@dataclass(frozen=True)
class ToolDeps:
    """Turn-bound tool collaborators composed from per-area bundles."""

    turn: TurnDeps
    collaborators: ToolCollaborators = field(default_factory=ToolCollaborators)
    now_fn: Any = field(init=False, default=None)
    link_carry: Any = field(init=False, default=None)
    bound_conversation_id: Any = field(init=False, default=None)
    bound_window: Any = field(init=False, default=None)
    lookup_rows: Any = field(init=False, default=None)
    _obs_off: Any = field(init=False, default=None)
    by_id: Any = field(init=False, default=None)
    _route_person_names: Any = field(init=False, default=None)
    _disclosed_live_addresses: Any = field(init=False, default=None)
    _bound_places: Any = field(init=False, default=None)
    _been_day_ms: Any = field(init=False, default=None)
    _been_max_days: Any = field(init=False, default=None)
    _been_tz_name: Any = field(init=False, default=None)
    _been_arms: Any = field(init=False, default=None)
    _been_everyone: Any = field(init=False, default=None)
    _been_anomaly_min_samples: Any = field(init=False, default=None)
    _been_anomaly_z: Any = field(init=False, default=None)
    _been_novelty_radius_m: Any = field(init=False, default=None)
    _routine_ladder: Any = field(init=False, default=None)
    _place_words: Any = field(init=False, default=None)
    _routine_rough: Any = field(init=False, default=None)
    _routine_days: Any = field(init=False, default=None)
    _routine_live_max_age_ms: Any = field(init=False, default=None)
    _routine_match_m: Any = field(init=False, default=None)
    _routine_day: Any = field(init=False, default=None)
    _media_window: Any = field(init=False, default=None)
    video_on_tag: Any = field(init=False, default=None)
    _search_person_names: Any = field(init=False, default=None)
    unwired_owners: Any = field(init=False, default=None)
    _instagram_slots: Any = field(init=False, default=None)
    _instagram_story_frames: Any = field(init=False, default=None)
    _instagram_pages: Any = field(init=False, default=None)
    reaction_asked: Any = field(init=False, default=None)
    gif_candidates: Any = field(init=False, default=None)
    gif_query: Any = field(init=False, default=None)
    relay_requester: Any = field(init=False, default=None)
    relay_platform: Any = field(init=False, default=None)
    document_actor: Any = field(init=False, default=None)
    document_asked: Any = field(init=False, default=None)
    subagent_on_tag: Any = field(init=False, default=None)
    subagent_read_notes: Any = field(init=False, default=None)
    computer_ctx: Any = field(init=False, default=None)

    @classmethod
    def declared_field_names(cls) -> frozenset[str]:
        """All input collaborator names exposed across turn and per-area bundles."""
        sample = ToolCollaborators()
        names = {f.name for f in fields(TurnDeps)}
        for group_field in fields(sample):
            names.update(f.name for f in fields(getattr(sample, group_field.name)))
        return frozenset(names)

    def __post_init__(self) -> None:
        self._publish_flat_attrs()
        self._init_scope()
        self._init_location_constants()
        self._init_derived()

    def _publish_flat_attrs(self) -> None:
        """Expose bundled fields in `__dict__` so area adapters and `vars(deps)` read them."""
        for f in fields(self.turn):
            object.__setattr__(self, f.name, getattr(self.turn, f.name))
        for group_field in fields(self.collaborators):
            group = getattr(self.collaborators, group_field.name)
            for f in fields(group):
                object.__setattr__(self, f.name, getattr(group, f.name))

    def _init_scope(self) -> None:
        """Bind clock, historical wrappers, audience-scoped media and room windows."""
        turn, collabs = self.turn, self.collaborators
        now_fn = collabs.runtime.clock or utc_now
        object.__setattr__(self, "now_fn", now_fn)
        if collabs.runtime.historical and collabs.conversation.observations is not None:
            from nora.agent.toolkit.observations_as_of import ObservationsAsOf

            wrapped = ObservationsAsOf(
                collabs.conversation.observations, lambda: int(now_fn().timestamp() * 1000)
            )
            collabs = replace(
                collabs, conversation=replace(collabs.conversation, observations=wrapped)
            )
            object.__setattr__(self, "observations", wrapped)
        link_carry = turn.links if turn.links is not None else LinkCarry()
        object.__setattr__(self, "link_carry", link_carry)
        if collabs.conversation.documents is not None:
            link_carry.claim_documents(getattr(collabs.conversation.documents, "link_base", ""))
        object.__setattr__(self, "bound_conversation_id", turn.conversation_id)
        scope_media = getattr(collabs.media.media_store, "for_audience", None)
        if scope_media is not None and (unit := self._unit()) is not None:
            scoped_media = scope_media(unit)
            collabs = replace(
                collabs, media=replace(collabs.media, media_store=scoped_media)
            )
            object.__setattr__(self, "media_store", scoped_media)
        if collabs is not self.collaborators:
            object.__setattr__(self, "collaborators", collabs)
        bound_window: tuple[TranscriptRow, ...] = tuple(turn.transcript or ())
        object.__setattr__(self, "bound_window", bound_window)
        lookup_rows: tuple[TranscriptRow, ...] = tuple(turn.lookup_window or bound_window)
        object.__setattr__(self, "lookup_rows", lookup_rows)
        object.__setattr__(
            self, "_obs_off", "I can't read what the source recorded right now. Say so."
        )
        object.__setattr__(self, "by_id", turn.dream_adaptor == COGNITION_ADAPTOR)
        route_names = _known_names(turn.persons, getattr(turn.room, "access", None))
        object.__setattr__(self, "_route_person_names", route_names)
        object.__setattr__(self, "_search_person_names", route_names)
        object.__setattr__(self, "_disclosed_live_addresses", set())
        object.__setattr__(self, "_bound_places", {})

    def _init_location_constants(self) -> None:
        """Populate mobility, routine and media scratch defaults for turn tools."""
        turn, media = self.turn, self.collaborators.media
        object.__setattr__(self, "_been_day_ms", 24 * 60 * 60 * 1000)
        object.__setattr__(self, "_been_max_days", 90)
        # The zone the location store reads in; no store means no read to count in one.
        object.__setattr__(
            self, "_been_tz_name",
            getattr(self.collaborators.location.mobility, "tz_name", LOCAL_TZ),
        )
        object.__setattr__(self, "_been_arms", ("day", "places", "rhythm", "routes"))
        object.__setattr__(self, "_been_everyone", frozenset({"everyone", "大家"}))
        object.__setattr__(self, "_been_anomaly_min_samples", 5)
        object.__setattr__(self, "_been_anomaly_z", 3.0)
        object.__setattr__(self, "_been_novelty_radius_m", 100.0)
        object.__setattr__(self, "_routine_ladder", ((85, 3), (60, 2), (35, 1)))
        object.__setattr__(self, "_place_words", place_words)
        object.__setattr__(self, "_routine_rough", ("nearby_hours", "day_type", "overall"))
        object.__setattr__(
            self,
            "_routine_days",
            ("Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"),
        )
        object.__setattr__(self, "_routine_live_max_age_ms", 30 * 60000)
        object.__setattr__(self, "_routine_match_m", 150.0)
        object.__setattr__(
            self,
            "_routine_day",
            ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
        )
        object.__setattr__(self, "_media_window", turn.context_window + TRANSCRIPT_READ_MAX)
        object.__setattr__(
            self, "video_on_tag", not (turn.fire_turn or turn.dream_adaptor or turn.subagent_job)
        )
        object.__setattr__(
            self,
            "unwired_owners",
            frozenset() if media.external_files is not None else frozenset({"file_fetch"}),
        )
        object.__setattr__(self, "_instagram_slots", asyncio.Semaphore(_INSTAGRAM_READ_CONCURRENCY))
        object.__setattr__(self, "_instagram_story_frames", {})
        object.__setattr__(self, "_instagram_pages", {})

    def _init_derived(self) -> None:
        """Derived state shared by the tool bodies: off-notes, scratch maps, actor labels."""
        turn = self.turn
        reaction_asked = [False]
        object.__setattr__(self, "reaction_asked", reaction_asked)
        gif_candidates: dict[str, GifCandidate] = {}
        object.__setattr__(self, "gif_candidates", gif_candidates)
        gif_query = [""]
        object.__setattr__(self, "gif_query", gif_query)
        relay_requester = turn.room.tagger if turn.room is not None else None
        object.__setattr__(self, "relay_requester", relay_requester)
        relay_platform = turn.room.platform if turn.room is not None else ""
        object.__setattr__(self, "relay_platform", relay_platform)
        document_actor = (
            "subagent"
            if turn.subagent_job
            else (f"{DREAMER_ACTOR_PREFIX}{turn.dream_adaptor}")
            if turn.dream_adaptor
            else "fire"
            if turn.fire_turn
            else "tag"
        )
        object.__setattr__(self, "document_actor", document_actor)
        document_asked = frozenset({"tag", "subagent"})
        object.__setattr__(self, "document_asked", document_asked)
        subagent_on_tag = not (turn.fire_turn or turn.dream_adaptor or turn.subagent_job)
        object.__setattr__(self, "subagent_on_tag", subagent_on_tag)
        subagent_read_notes = {
            "running": (
                "It is still running. Say so, with its age if asked; do "
                "not guess when it will finish. A `checkpoint` is the worker's own unchecked "
                "account "
                "of where it is; only its Outputs are recorded by code."
            ),
            "finishing": "It has ended and its result is on its way to the room as a message. Say "
            "it "
            "is about to arrive.",
            "done": "It finished. Say only what its `report` "
            "says. The room already got the result message.",
            "failed": "It did not finish. Say why in plain words from `failure`.",
            "cancelled": "It was cancelled. Say so.",
        }
        object.__setattr__(self, "subagent_read_notes", subagent_read_notes)
        object.__setattr__(self, "computer_ctx", build_computer_ctx(self))

    def _now_ms(self) -> int:
        """Epoch milliseconds off the SAME clock every other tool here reads."""
        return int(self.now_fn().timestamp() * 1000)

    async def clearance(self) -> Clearance | None:
        """What whoever is here now may be shown, asked anew; None where nothing can tell it."""
        found = await self._cleared()
        return None if found is None else found[1]

    async def _cleared(self) -> tuple[RenderRoom, Clearance] | None:
        lineage = self.collaborators.memory.lineage
        if lineage is None:
            return None
        live = (await self.turn.room.scope()).live()
        return await Readers(self._identities, lineage).clearance_for(
            self.turn.room.platform, self.bound_conversation_id, live)

    async def whose_is_open(self, kind: str) -> WhoseIsOpen | None:
        """Whose own things of `kind`, their play or their posts, whoever is here may be told of;
        None where nothing can tell it."""
        found = await self._cleared()
        if found is None:
            return None
        target, clearance = found
        unit = target.room.unit if target.room is not None else ""
        # Who asks for themselves alone may be in none of its groups.
        asked = people_of(target, unit) | {
            person for person in (clearance.oneself,) if person is not None}
        open_ = {person for person in asked if clearance.permits(
            [LineageEntry(kind, person).to_json()], origin=None, source="")}
        access = self._identities
        if access is None:
            people = tuple(ref for person, ref in self.turn.persons.by_person.items()
                           if person in open_)
        else:
            scope = self.turn.room.room_scope
            people = tuple([
                await access.person_ref(ref.person_id, scope=scope) or ref
                for ref in await access.person_refs() if ref.person_id in open_])
        return WhoseIsOpen(unit, people, clearance)

    async def unit_is_open(self, unit: str) -> bool:
        """Whether whoever is here may know what is `unit`'s. Raises when nobody can tell."""
        found = await self._cleared()
        if found is None or (found[1].unread and not found[1].unit):
            raise AccessUnreadError("who is here could not be read")
        room = found[0].room
        return room is not None and room.unit == unit and found[1].unit

    @property
    def _identities(self) -> Any:
        """Who tells who somebody is; None only where nothing here does."""
        return (
            getattr(self.turn.room, "access", None)
            or getattr(self.collaborators.memory.lineage, "_access", None)
        )

    async def closed_lines(self) -> frozenset[int]:
        """The ids of recorded messages that are closed to somebody here, whatever room they are
        from: they were said of them before they joined. Raises when nobody could look."""
        # Without identities nobody is known here, so nobody can be linked to an acquaintance.
        cleared = None if self._identities is None else await self.clearance()
        return frozenset() if cleared is None else cleared.before.closed_lines()

    def _in_library(self, obj: MediaObject, clearance: Clearance) -> bool:
        """The library's guard: Clearance, asked again of each row its store found."""
        # The other rooms its making pass had read are this row's lineage, once that is recorded.
        return clearance.permits(None, origin=obj.room, source="media_objects", record=obj.sha256)

    async def _keep_fetched_media(self, url: str, data: bytes, media_type: str) -> str | None:
        """Put a looked-at web medium into custody as a `fetched` row born in this room."""
        media = self.collaborators.media
        if media.blob_store is None or media.media_store is None:
            return None
        try:
            key = await media.blob_store.put(data=data)
            await media.media_store.save(
                obj=MediaObject(
                    sha256=key,
                    media_type=media_type,
                    size=len(data),
                    source=("fetched"),
                    description="",
                    provenance={
                        "url": url,
                        "platform": self.turn.room.platform,
                        "conversation_id": self.bound_conversation_id,
                    },
                    created_at_ms=int(datetime.now(UTC).timestamp() * 1000),
                )
            )
            row = await media.media_store.get(sha256=key)
        except Exception:
            log.exception("media_fetch could not keep a fetched medium")
            return None
        if row is None or not born_in_room(
            row, platform=self.turn.room.platform, conversation_id=self.bound_conversation_id
        ):
            return None
        return key[:HANDLE_CHARS]

    async def _shared_file_bytes(self, ref: ExternalFileRef) -> FileBytes | dict:
        """A shared file's bytes for `media_fetch` to look at, fetched afresh."""
        media, metrics = self.collaborators.media, self.turn.metrics
        if media.external_files is None:
            _record_media(metrics, "unavailable", reason="files_unwired")
            return {
                "status": "unavailable",
                "code": ref.handle,
                "note": _FILE_LOOK_NOTES[("unavailable")],
            }
        try:
            return await media.external_files.fetch_bytes(ref=ref, accept=_LOOKABLE)
        except ExternalFileError as err:
            if err.reason == NOT_ACCEPTED:
                _record_media(metrics, "not_an_image", reason="shared_file")
                return {
                    "status": "not_an_image",
                    "code": ref.handle,
                    "note": self._not_lookable_note(ref.handle, err.kind),
                }
            _record_media(metrics, err.status, reason=f"file_{err.reason[:40]}")
            return {
                "status": err.status,
                "code": ref.handle,
                "note": _FILE_LOOK_NOTES.get(err.reason)
                or _file_note(err.reason, media.google_account)
                or _FILE_LOOK_NOTES.get(err.status)
                or _FILE_STATUS_NOTES[err.status],
            }
        except Exception:
            log.exception("media_fetch: a shared file could not be fetched")
            _record_media(metrics, "unavailable", reason="files_error")
            return {
                "status": "unavailable",
                "code": ref.handle,
                "note": _FILE_LOOK_NOTES[("unavailable")],
            }

    def _not_lookable_note(self, handle: str, kind: str | None) -> str:
        """What `media_fetch` says of a shared file that is not a picture or video."""
        if kind in _TEXT_KINDS:
            return (
                f"That shared file is not a picture or a video. To read what it says, use "
                f"file_fetch with code {handle}."
            )
        note = (
            "That shared file is not a picture or a video, and it is not something I can look "
            "at or read here. Say so; don't guess what is in it."
        )
        if self.computer_ctx.computer_ready and self.collaborators.computer.computer is not None:
            note += f" You can copy it onto your computer with computer_import and code {handle}."
        return note

    async def _shared_file_by_code(self, hex_code: str) -> ExternalFileRef | dict:
        """The one shared file a handle's code names among this room's own links."""
        found = await resolve_file_code(
            self.turn.store,
            code=hex_code,
            platform=self.turn.room.platform,
            conversation_id=self.bound_conversation_id,
            now_ms=self._now_ms(),
            closed=self.closed_lines,
        )
        if found.status == "unavailable" or (found.status == "nothing_found" and found.truncated):
            _record_media(self.turn.metrics, "unavailable", reason="files_lookup")
            return {
                "status": "unavailable",
                "code": hex_code,
                "note": (
                    "I couldn't look up that file just now. Say so; don't guess what it shows."
                ),
            }
        if found.status == "ambiguous":
            _record_media(self.turn.metrics, "ambiguous", candidates=len(found.refs))
            return {
                "status": "ambiguous",
                "code": hex_code,
                "note": (
                    "That code matches more than "
                    "one shared file's link here. Ask which one they mean, or for the link."
                ),
            }
        if found.status == "nothing_found":
            _record_media(self.turn.metrics, "nothing_found", reason="files_code")
            return {
                "status": "nothing_found",
                "code": hex_code,
                "note": (
                    "No shared file link "
                    "with that code was sent in this chat recently. Say you can't find it; don't "
                    "guess."
                ),
            }
        return found.refs[0]

    def _unit(self) -> str | None:
        """This turn's unit, or `None` when it cannot be named."""
        if self.turn.supplied_unit:
            return self.turn.supplied_unit
        resolver = self.collaborators.runtime.unit_for
        if resolver is None:
            return None
        try:
            return resolver(self.turn.room.platform, self.bound_conversation_id)
        except Exception:
            log.exception("tool unit resolution failed")
            return None

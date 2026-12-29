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
    COLLABORATOR_FIELD_ROUTES,
    COLLABORATOR_GROUPS,
    FIELD_ROUTES,
    GROUP_KWARG_NAMES,
    TURN_FIELDS,
    ComputerDeps,
    ConversationDeps,
    LocationDeps,
    MediaDeps,
    MemoryDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
    TurnDeps,
    collaborators_from_kwargs,
    split_turn_and_collaborators,
)
from nora.agent.toolkit.clock import utc_now
from nora.agent.toolkit.files import (
    _FILE_LOOK_NOTES,
    _FILE_STATUS_NOTES,
    _LOOKABLE,
    _TEXT_KINDS,
    _file_note,
)
from nora.agent.toolkit.results import _record, _record_media
from nora.agent.toolkit.rooms import _known_names
from nora.domain.clearance import Clearance
from nora.domain.computer_events import COGNITION_ADAPTOR, DREAMER_ACTOR_PREFIX
from nora.domain.external_files import (
    NOT_ACCEPTED,
    ExternalFileError,
    ExternalFileRef,
    FileBytes,
    resolve_file_code,
)
from nora.domain.lineage import RenderRoom, RoomFacts
from nora.domain.media import HANDLE_CHARS, GifCandidate, MediaObject, born_in_room
from nora.domain.mobility_place_forecast import place_words
from nora.domain.models import TranscriptRow
from nora.infra.social.readings import READ_CONCURRENCY as _INSTAGRAM_READ_CONCURRENCY

__all__ = [
    "COLLABORATOR_FIELD_ROUTES",
    "COLLABORATOR_GROUPS",
    "GROUP_KWARG_NAMES",
    "TURN_FIELDS",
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
    "collaborators_from_kwargs",
    "split_turn_and_collaborators",
]

log = logging.getLogger("nora.tools")


@dataclass(frozen=True, init=False)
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

    def __init__(
        self,
        turn: TurnDeps | None = None,
        collaborators: ToolCollaborators | None = None,
        *,
        media: MediaDeps | None = None,
        computer_deps: ComputerDeps | None = None,
        location: LocationDeps | None = None,
        memory: MemoryDeps | None = None,
        social_web: SocialWebDeps | None = None,
        conversation: ConversationDeps | None = None,
        runtime: RuntimeDeps | None = None,
        **flat: Any,
    ) -> None:
        # Support `dataclasses.replace(deps, <field>=...)` alongside grouped/flat construction.
        built_turn, built_collabs = split_turn_and_collaborators(
            turn=turn,
            collaborators=collaborators,
            media=media,
            computer_deps=computer_deps,
            location=location,
            memory=memory,
            social_web=social_web,
            conversation=conversation,
            runtime=runtime,
            allow_override=turn is not None and collaborators is not None,
            **flat,
        )
        object.__setattr__(self, "turn", built_turn)
        object.__setattr__(self, "collaborators", built_collabs)
        self.__post_init__()

    @classmethod
    def declared_field_names(cls) -> frozenset[str]:
        """All input collaborator names exposed across turn and per-area bundles."""
        return frozenset(FIELD_ROUTES)

    @classmethod
    def from_kwargs(
        cls,
        *,
        turn: TurnDeps | None = None,
        collaborators: ToolCollaborators | None = None,
        media: MediaDeps | None = None,
        computer_deps: ComputerDeps | None = None,
        location: LocationDeps | None = None,
        memory: MemoryDeps | None = None,
        social_web: SocialWebDeps | None = None,
        conversation: ConversationDeps | None = None,
        runtime: RuntimeDeps | None = None,
        **flat: Any,
    ) -> ToolDeps:
        """Build `ToolDeps` from grouped bundles and/or flat keywords."""
        built_turn, built_collabs = split_turn_and_collaborators(
            turn=turn,
            collaborators=collaborators,
            media=media,
            computer_deps=computer_deps,
            location=location,
            memory=memory,
            social_web=social_web,
            conversation=conversation,
            runtime=runtime,
            **flat,
        )
        return cls(turn=built_turn, collaborators=built_collabs)

    def __getattr__(self, name: str) -> Any:
        route = FIELD_ROUTES.get(name)
        if route is None:
            raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}")
        obj: Any = self.__dict__.get(route[0])
        if obj is None:
            raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}")
        for part in route[1:]:
            obj = getattr(obj, part)
        return obj

    def __post_init__(self) -> None:
        self._publish_flat_attrs()
        self._init_scope()
        self._init_location_constants()
        self._init_derived()

    def _publish_flat_attrs(self) -> None:
        """Expose bundled fields directly in `__dict__` so `vars(deps)` sees every attribute."""
        for f in fields(self.turn):
            object.__setattr__(self, f.name, getattr(self.turn, f.name))
        for group_name, group_type in COLLABORATOR_GROUPS.items():
            group = getattr(self.collaborators, group_name)
            for f in fields(group_type):
                object.__setattr__(self, f.name, getattr(group, f.name))

    def _init_scope(self) -> None:
        """Bind clock, historical wrappers, audience-scoped media and room windows."""
        now_fn = self.clock or utc_now
        object.__setattr__(self, "now_fn", now_fn)
        collabs = self.collaborators
        if self.historical and collabs.conversation.observations is not None:
            from nora.agent.toolkit.observations_as_of import ObservationsAsOf

            wrapped = ObservationsAsOf(
                collabs.conversation.observations, lambda: int(now_fn().timestamp() * 1000)
            )
            collabs = replace(
                collabs, conversation=replace(collabs.conversation, observations=wrapped)
            )
            object.__setattr__(self, "observations", wrapped)
        link_carry = self.links if self.links is not None else LinkCarry()
        object.__setattr__(self, "link_carry", link_carry)
        if collabs.conversation.documents is not None:
            link_carry.claim_documents(getattr(collabs.conversation.documents, "link_base", ""))
        object.__setattr__(self, "bound_conversation_id", self.conversation_id)
        scope_media = getattr(collabs.media.media_store, "for_audience", None)
        if scope_media is not None and (unit := self._unit()) is not None:
            scoped_media = scope_media(unit)
            collabs = replace(
                collabs, media=replace(collabs.media, media_store=scoped_media)
            )
            object.__setattr__(self, "media_store", scoped_media)
        if collabs is not self.collaborators:
            object.__setattr__(self, "collaborators", collabs)
        bound_window: tuple[TranscriptRow, ...] = tuple(self.transcript or ())
        object.__setattr__(self, "bound_window", bound_window)
        lookup_rows: tuple[TranscriptRow, ...] = tuple(self.lookup_window or bound_window)
        object.__setattr__(self, "lookup_rows", lookup_rows)
        object.__setattr__(
            self, "_obs_off", "I can't read what the source recorded right now. Say so."
        )
        object.__setattr__(self, "by_id", self.dream_adaptor == COGNITION_ADAPTOR)
        route_names = _known_names(self.persons, getattr(self.room, "access", None))
        object.__setattr__(self, "_route_person_names", route_names)
        object.__setattr__(self, "_search_person_names", route_names)
        object.__setattr__(self, "_disclosed_live_addresses", set())
        object.__setattr__(self, "_bound_places", {})

    def _init_location_constants(self) -> None:
        """Populate mobility, routine and media scratch defaults for turn tools."""
        object.__setattr__(self, "_been_day_ms", 24 * 60 * 60 * 1000)
        object.__setattr__(self, "_been_max_days", 90)
        object.__setattr__(self, "_been_tz_name", "Asia/Hong_Kong")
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
        object.__setattr__(self, "_media_window", self.context_window + TRANSCRIPT_READ_MAX)
        object.__setattr__(
            self, "video_on_tag", not (self.fire_turn or self.dream_adaptor or self.subagent_job)
        )
        object.__setattr__(
            self,
            "unwired_owners",
            frozenset() if self.external_files is not None else frozenset({"file_fetch"}),
        )
        object.__setattr__(self, "_instagram_slots", asyncio.Semaphore(_INSTAGRAM_READ_CONCURRENCY))
        object.__setattr__(self, "_instagram_story_frames", {})
        object.__setattr__(self, "_instagram_pages", {})

    def _init_derived(self) -> None:
        """Derived state shared by the tool bodies: off-notes, scratch maps, actor labels."""
        reaction_asked = [False]
        object.__setattr__(self, "reaction_asked", reaction_asked)
        gif_candidates: dict[str, GifCandidate] = {}
        object.__setattr__(self, "gif_candidates", gif_candidates)
        gif_query = [""]
        object.__setattr__(self, "gif_query", gif_query)
        relay_requester = self.room.tagger if self.room is not None else None
        object.__setattr__(self, "relay_requester", relay_requester)
        relay_platform = self.room.platform if self.room is not None else ""
        object.__setattr__(self, "relay_platform", relay_platform)
        document_actor = (
            "subagent"
            if self.subagent_job
            else (f"{DREAMER_ACTOR_PREFIX}{self.dream_adaptor}")
            if self.dream_adaptor
            else "fire"
            if self.fire_turn
            else "tag"
        )
        object.__setattr__(self, "document_actor", document_actor)
        document_asked = frozenset({"tag", "subagent"})
        object.__setattr__(self, "document_asked", document_asked)
        subagent_on_tag = not (self.fire_turn or self.dream_adaptor or self.subagent_job)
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
        if self.lineage is None:
            return None
        live = (await self.room.scope()).live()
        _, cleared = await Readers(self._identities, self.lineage).clearance_for(
            self.room.platform, self.bound_conversation_id, live)
        return cleared

    @property
    def _identities(self) -> Any:
        """Who tells who somebody is; None only where nothing here does."""
        return getattr(self.room, "access", None) or getattr(self.lineage, "_access", None)

    async def closed_lines(self) -> frozenset[int]:
        """The ids of recorded messages that are closed to somebody here, whatever room they are
        from: they were said of them before they joined. Raises when nobody could look."""
        # Without identities nobody is known here, so nobody can be linked to an acquaintance.
        cleared = None if self._identities is None else await self.clearance()
        return frozenset() if cleared is None else cleared.before.closed_lines()

    async def _lineage_target(
        self, tool: str, *, always: bool = False,
    ) -> tuple[RenderRoom, RoomFacts, Any] | None:
        """This room's `RenderRoom` with its live roster read and room facts."""
        if self.lineage is None:
            _record(self.metrics, tool, "unavailable", reason="unwired")
            return None
        # `always`: the people of the rooms are read whatever `[lineage] mode` renders by.
        lineage = replace(self.lineage, mode="on") if always else self.lineage
        target = await lineage.read_room(
            platform=self.room.platform, conversation_id=self.bound_conversation_id
        )
        if target.room is None:
            _record(self.metrics, tool, "unavailable", reason="room")
            return None
        view = await self.room.scope()
        return (
            target.with_live(view.live()),
            target.room,
            view,
        )

    def _in_library(self, obj: MediaObject) -> bool:
        """Whether the library (`media_search`, `media_send`) may show this row."""
        if obj.source == "generated":
            return True
        return obj.source == "fetched" and born_in_room(
            obj, platform=self.room.platform, conversation_id=self.bound_conversation_id
        )

    async def _keep_fetched_media(self, url: str, data: bytes, media_type: str) -> str | None:
        """Put a looked-at web medium into custody as a `fetched` row born in this room."""
        if self.blob_store is None or self.media_store is None:
            return None
        try:
            key = await self.blob_store.put(data=data)
            await self.media_store.save(
                obj=MediaObject(
                    sha256=key,
                    media_type=media_type,
                    size=len(data),
                    source=("fetched"),
                    description="",
                    provenance={
                        "url": url,
                        "platform": self.room.platform,
                        "conversation_id": self.bound_conversation_id,
                    },
                    created_at_ms=int(datetime.now(UTC).timestamp() * 1000),
                )
            )
            row = await self.media_store.get(sha256=key)
        except Exception:
            log.exception("media_fetch could not keep a fetched medium")
            return None
        if row is None or not born_in_room(
            row, platform=self.room.platform, conversation_id=self.bound_conversation_id
        ):
            return None
        return key[:HANDLE_CHARS]

    async def _shared_file_bytes(self, ref: ExternalFileRef) -> FileBytes | dict:
        """A shared file's bytes for `media_fetch` to look at, fetched afresh."""
        if self.external_files is None:
            _record_media(self.metrics, "unavailable", reason="files_unwired")
            return {
                "status": "unavailable",
                "code": ref.handle,
                "note": _FILE_LOOK_NOTES[("unavailable")],
            }
        try:
            return await self.external_files.fetch_bytes(ref=ref, accept=_LOOKABLE)
        except ExternalFileError as err:
            if err.reason == NOT_ACCEPTED:
                _record_media(self.metrics, "not_an_image", reason="shared_file")
                return {
                    "status": "not_an_image",
                    "code": ref.handle,
                    "note": self._not_lookable_note(ref.handle, err.kind),
                }
            _record_media(self.metrics, err.status, reason=f"file_{err.reason[:40]}")
            return {
                "status": err.status,
                "code": ref.handle,
                "note": _FILE_LOOK_NOTES.get(err.reason)
                or _file_note(err.reason, self.google_account)
                or _FILE_LOOK_NOTES.get(err.status)
                or _FILE_STATUS_NOTES[err.status],
            }
        except Exception:
            log.exception("media_fetch: a shared file could not be fetched")
            _record_media(self.metrics, "unavailable", reason="files_error")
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
        if self.computer_ctx.computer_ready and self.computer is not None:
            note += f" You can copy it onto your computer with computer_import and code {handle}."
        return note

    async def _shared_file_by_code(self, hex_code: str) -> ExternalFileRef | dict:
        """The one shared file a handle's code names among this room's own links."""
        found = await resolve_file_code(
            self.store,
            code=hex_code,
            platform=self.room.platform,
            conversation_id=self.bound_conversation_id,
            now_ms=self._now_ms(),
            closed=self.closed_lines,
        )
        if found.status == "unavailable" or (found.status == "nothing_found" and found.truncated):
            _record_media(self.metrics, "unavailable", reason="files_lookup")
            return {
                "status": "unavailable",
                "code": hex_code,
                "note": (
                    "I couldn't look up that file just now. Say so; don't guess what it shows."
                ),
            }
        if found.status == "ambiguous":
            _record_media(self.metrics, "ambiguous", candidates=len(found.refs))
            return {
                "status": "ambiguous",
                "code": hex_code,
                "note": (
                    "That code matches more than "
                    "one shared file's link here. Ask which one they mean, or for the link."
                ),
            }
        if found.status == "nothing_found":
            _record_media(self.metrics, "nothing_found", reason="files_code")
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
        if self.supplied_unit:
            return self.supplied_unit
        resolver = self.unit_for
        if resolver is None:
            return None
        try:
            return resolver(self.room.platform, self.bound_conversation_id)
        except Exception:
            log.exception("tool unit resolution failed")
            return None

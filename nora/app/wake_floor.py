"""Read the wake floor through the room that owns the claimed set."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from html import escape
from typing import Protocol, TypeVar

from sqlalchemy.exc import SQLAlchemyError

import nora.memory as memory
from nora.access import IdentityAccess
from nora.agent.egress import mask_coordinates
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room, RoomView
from nora.domain.activity import clean_title
from nora.domain.blocks import ContextBlock, render_elements, render_group
from nora.domain.composed import compose_body
from nora.domain.context_data import MembersView, RoomLine, TranscriptLine
from nora.domain.documents import DocumentAuthority, RoomKey
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.identity import room_handle
from nora.domain.lineage import PORTAL, room_key, split_room
from nora.domain.managed import AccessUnreadError, Verdict
from nora.domain.management import Scope, ScopeKind
from nora.domain.media_join import MediaJoin
from nora.domain.models import DeliveryStatus
from nora.domain.ports import Roster
from nora.domain.presence import PresenceFix, recent_fix
from nora.domain.presence_circles import CircleUnavailableError
from nora.domain.prompt import evidence_time
from nora.domain.self_presence import KnownRoom, UnitRooms
from nora.domain.transcript_history import RecordQuery
from nora.engagement.documents_context import DocumentsContextReader
from nora.engagement.portal_records import as_heard
from nora.engagement.self_presence import PresenceReader
from nora.engagement.slot_keys import resolve_room
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.language.context_render import (
    render_clock,
    render_members,
    render_reads,
    render_rooms,
    render_rosters,
    render_transcript,
)
from nora.language.documents_render import DOCUMENT_LEGEND, render_documents
from nora.language.presence_render import render_presence, render_unit_presence
from nora.memory import (
    PassScope,
    ReadingRoom,
    WakeClaim,
    graph_handles,
    note_sources,
    seed_pass_shown,
)
from nora.people import one_question
from nora.policy import Conversation, Policy

log = logging.getLogger(__name__)

_T = TypeVar("_T")
# lines, rows left out of the window, rows withheld, older rows exist
TranscriptRead = tuple[tuple[TranscriptLine, ...], int, int, bool]


class LanguageRead(Protocol):
    """What a unit, or one direct room of it, writes in."""

    async def __call__(
        self, unit: str, room: str | None = None, *, now: datetime,
    ) -> str: ...


class WakeRoomFloor:
    def __init__(
        self, policy: Policy, access: IdentityAccess, room_for: Callable[[str, str], Room],
        records: SqlTranscriptHistory, record_store: SqlRecordStore, presence: PresenceReader,
        documents: DocumentsContextReader | None, screen: Callable[[str], str | None], *,
        display_name: str, language: LanguageRead, record_chars: int, prompt_window: int,
        media_join: MediaJoin | None = None,
        room_at: Callable[[str, str, datetime], Room] | None = None,
        presence_unavailable_cause: str | None = None,
        positions: PresenceStore | None = None,
    ) -> None:
        self._policy = policy
        self._access = access
        self._authority = memory.wire.RetrievalAccess(
            access, LineagePolicy.from_policy(policy, access=access),
        )
        self._room_for = room_for
        self._room_at = room_at
        self._records = records
        self._record_store = record_store
        self._presence = presence
        self._positions = positions
        self._presence_unavailable_cause = presence_unavailable_cause
        self._documents = documents
        self._screen = screen
        self._display_name = display_name
        self._language = language
        self._record_chars = record_chars
        self._prompt_window = prompt_window
        self._media_join = media_join

    async def scope(self, claim: WakeClaim) -> tuple[PassScope, bool]:
        scope, direct = await _rights(self._scope(claim))
        room = scope.room
        language = await self._language(
            scope.unit, None if room.whole_unit else room_key(room.platform, room.conversation_id),
            now=claim.claimed)
        return replace(scope, language=language), direct

    async def _scope(self, claim: WakeClaim) -> tuple[PassScope, bool]:
        scope, direct = await self.scope_for(claim.group.unit, claim.group.room)
        if claim.group.room is not None and not direct:
            raise LookupError("Direct wake room unavailable")
        # A wake reads a portal room only while its holder is allowed `direct`.
        if scope.room.platform == PORTAL and (await self._direct_room(scope))[0] is None:
            raise LookupError("Direct wake room not allowed")
        return scope, direct

    async def room_keys(self, unit: str) -> tuple[dict[str, str], frozenset[str]]:
        """Return the canonical room for each known alias, and the direct aliases."""
        await _rights(self._policy.refresh())  # a room that moved away is read no more for it
        _, keys, direct = await _rights(self._authority.unit_room_index(unit))
        return keys, direct

    async def shared_rooms(self, unit: str) -> dict[str, Conversation]:
        """Return the unit's shared rooms by stable platform ID."""
        keys, direct = await self.room_keys(unit)
        rooms = {}
        for key in sorted({key for ref, key in keys.items() if ref not in direct}):
            platform, id_ = split_room(key)
            room = self._policy.conversation(platform, id_) if platform is not None else None
            if room is not None and room.unit == unit and room.absorbed:
                rooms[room_handle(key)] = room
        return rooms

    async def _named(self, rooms: Mapping[str, Conversation]) -> dict[str, frozenset[str]] | None:
        """The people each room is for by name today, nobody where anyone may look; None untold."""
        # Told as None, because a pass that fails here could park its messages for good.
        try:
            people = await self._access.audiences(
                [(r.platform, r.primary_id) for r in rooms.values()])
        except (OSError, LookupError, RuntimeError, SQLAlchemyError) as exc:
            log.warning("the people of a unit's rooms are unread: %s", type(exc).__name__)
            return None
        return {key: named or frozenset() for key, named in zip(rooms, people, strict=True)}

    async def _direct_room(self, scope: PassScope) -> tuple[Conversation | None, str]:
        """The direct room and its holder, while the holder is allowed it."""
        platform, id_ = scope.room.platform, scope.room.conversation_id
        room = self._policy.conversation(platform, id_)
        if room is None or room.unit != scope.unit or not room.absorbed:
            return None, ""
        if not (room.ids & await self._access.direct_addresses(platform)):
            return None, ""
        holder = await self._access.direct_holder(platform, id_)
        if holder is None:
            return None, ""
        room_verdict = await self._access.permitted(
            platform=platform, conversation_id=id_, person_id=holder,
        )
        # The room's own list is not the grant: `direct` on the primary unit decides.
        direct_verdict = await self._access.check(
            scope=Scope(ScopeKind.UNIT, scope.unit), person_id=holder, permit="direct",
        )
        if Verdict.UNAVAILABLE in (room_verdict.verdict, direct_verdict.verdict):
            raise AccessUnreadError("Private room access could not be checked")
        if not (room_verdict.allowed and direct_verdict.allowed):
            return None, ""
        return room, holder

    async def direct_rooms(
        self, scope: PassScope,
    ) -> tuple[Conversation | None, dict[str, Conversation]]:
        """Return the direct room and the unit rooms whose documents its person may read today;
        only the direct room when nobody can say who the others are for."""
        room, holder = await self._direct_room(scope)
        if room is None:
            return None, {}
        readable = {room_handle(room_key(room.platform, room.primary_id)): room}
        shared = await self.shared_rooms(scope.unit)
        named = await self._named(shared) or {}
        readable |= {label: shared[label] for label, people in named.items() if holder in people}
        return room, dict(sorted(readable.items()))

    async def may_read(self, scope: PassScope, label: str | None) -> bool:
        """Whether the direct room's holder still has it and, with a label, may read that room.
        Raises when that cannot be told."""
        room, holder = await self._direct_room(scope)
        if room is None:
            return False
        if label in (None, room_handle(room_key(room.platform, room.primary_id))):
            return True
        shared = (await self.shared_rooms(scope.unit)).get(label)
        if shared is None:
            return False
        (people,) = await self._access.audiences([(shared.platform, shared.primary_id)])
        return holder in (people or ())

    async def scope_for(self, unit: str, reading_room: str | None) -> tuple[PassScope, bool]:
        if reading_room is None:
            return PassScope(
                ReadingRoom("", "", expected_unit=unit, whole_unit=True), unit,
                nora_name=self._display_name,
            ), False
        room = resolve_room(self._policy, reading_room, unit=unit)
        if room is None or not room.absorbed:
            raise LookupError("Wake reading room unavailable in claim unit")
        platform, id_ = room.platform, room.primary_id
        view = await self._room_for(platform, id_).scope()
        live = view.live()
        if not view.available and (not self._access.is_file_backend or (
                await self._access.audiences([(platform, id_)]))[0] is None):
            raise AccessUnreadError("Wake reading-room membership unavailable")
        direct = bool(room.ids & await self._access.direct_addresses(platform))
        return PassScope(
            ReadingRoom(platform, id_, live), unit, nora_name=self._display_name,
        ), direct

    async def floor(
        self, claim: WakeClaim, scope: PassScope, now: datetime,
    ) -> tuple[tuple[ContextBlock, ...], frozenset[str]]:
        if scope.room.whole_unit:
            with one_question():  # who each room is for is asked once, not again for each room
                return await self._unit_floor(claim, scope, now)
        platform, id_ = scope.room.platform, scope.room.conversation_id
        room = self._conversation(platform, id_, scope.unit)
        key = room_key(platform, room.primary_id or id_)
        since = min((s.eligible_at for s in claim.stimuli), default=now)
        now_ms, since_ms = int(now.timestamp() * 1000), int(since.timestamp() * 1000)
        direct = bool(room.ids & await _rights(self._access.direct_addresses(platform)))
        if not direct:
            raise LookupError("Direct wake room unavailable")
        async with asyncio.TaskGroup() as reads:
            members = reads.create_task(self._room(platform, id_, now).scope())
            presence = (
                None if self._presence_unavailable_cause is not None
                else reads.create_task(
                    self._presence.read(platform=platform, conversation_id=id_, direct=direct),
                )
            )
            directory = reads.create_task(
                self._presence.rooms(platform=platform, conversation_id=id_, direct=direct),
            )
            documents = reads.create_task(self._document_index(
                room, id_, scope.unit, now_ms, chat=(platform, id_)))
            conversation = reads.create_task(self._direct_transcript(
                room, id_, scope.unit, since_ms, now_ms, claim, now))
        view = members.result()
        room_index = directory.result()
        rooms = []
        for entry in room_index.rooms or ():
            if self._screen(entry.label):
                continue
            activity = await self._record_store.room_activity(
                conversation_id=entry.conversation_id, since_ts=since_ms,
                platform=entry.platform, as_of_ms=now_ms,
            )
            rooms.append(RoomLine(entry, activity.last_ts))
        transcript, shown = conversation.result()
        return (
            render_clock(now=now, last_session_ms=None, report_first_look=False),
            render_members(MembersView(key, view.people, not view.available or view.degraded,
                                       view.unnamed)),
            (
                _unavailable("presence", cause=self._presence_unavailable_cause)
                if presence is None
                else await self._digital(
                    render_presence(presence.result()), scope.unit, (view,), now,
                    await _rights(self._access.direct_holder(platform, id_)) or "",
                )
            ),
            transcript,
            (render_rooms(rooms, now=now, language=scope.language)
             if room_index.rooms is not None else _unavailable("rooms")),
            render_reads((key,)),
            documents.result(),
        ), shown

    async def _digital(
        self, block: ContextBlock, unit: str, views: Iterable[RoomView] | None, now: datetime,
        holder: str | None = None,
    ) -> ContextBlock:
        """What the people in view are doing; no views at all is an activity nobody can tell."""
        activity = getattr(self._presence, "activity", None)
        if not activity or self._room_at is not None:
            return block
        people = {p.person_id: p.name for view in views or ()
                  if view.available and not view.degraded
                  for p in view.people if holder is None or p.person_id == holder}
        if not people and views is not None:
            return block
        try:
            rows = await activity.live(unit, people, now) if people else []
        except Exception:  # noqa: BLE001 - retain the rest of the floor on a failed read
            rows = []
        lines = [] if rows else ["Digital activity unavailable."]
        for row in rows:
            state = row["visibility"]
            if state == "not_linked":
                continue
            if state == "observed":
                parts = []
                for a in row["activities"]:
                    if a["kind"] == "custom":
                        continue
                    title = mask_coordinates(clean_title(str(a.get("title") or "")))
                    if title and not self._screen(title):
                        parts.append(f"{a['kind']} {title}")
                state = f"{row['availability']} {', '.join(parts)}".rstrip()
            elif state == "private_hidden":
                state = "profile hidden"
            seen = row.get("observed_at")
            stamp = f" at {evidence_time(datetime.fromisoformat(seen), now)}" if seen else ""
            lines.append(escape(mask_coordinates(
                f"{row['person']} on {row['source']}{stamp}: {state}"
            )))
        return replace(block, body=compose_body("\n".join([str(block.body), *lines])))

    async def _direct_transcript(
        self, room: Conversation, id_: str, unit: str, since_ms: int, now_ms: int,
        claim: WakeClaim, now: datetime,
    ) -> tuple[ContextBlock, frozenset[str]]:
        """The direct conversation's own recent exchange, read only from its own rooms."""
        keys, direct = await self.room_keys(unit)
        own = frozenset(ref for ref in direct if keys[ref] == room_key(room.platform, id_))
        claims = {s.graph_id for s in claim.stimuli
                  if s.source == "messages" and s.kind in ("new_item", "strong_cue")}
        try:
            lines, more, withheld, older = await self._transcript(
                room, id_, unit, since_ms, now_ms, claims, wake_rooms=own, direct=True,
            )
        except (OSError, LookupError, RuntimeError, SQLAlchemyError):
            return _unavailable("transcript"), frozenset()
        return self._cited(lines, now, not_listed=more, withheld=withheld,
                           read_limited=older)

    def _cited(
        self, lines: Iterable[TranscriptLine], now: datetime, *,
        not_listed: int, withheld: int, read_limited: int, notices: str = "",
    ) -> tuple[ContextBlock, frozenset[str]]:
        """Render transcript lines with graph handles and return the claimed items it shows."""
        lines = list(lines)
        shown: set[str] = set()
        delivered: set[str] = set()
        for line in lines:
            if line.item is not None:
                (delivered if line.row.is_nora else shown).add(line.item)
        handles = graph_handles(shown | delivered)
        lines = [replace(line, item=handles[line.item]) if line.item is not None else line
                 for line in lines]
        # Her sends are never claimed, so the floor is what makes them citable.
        seed_pass_shown(delivered)
        transcript = render_transcript(
            lines, display_name=self._display_name, now=now, not_listed=not_listed,
            withheld=withheld, read_limited=read_limited,
        )
        text = "\n".join(filter(None, (transcript.body.text, notices)))
        return replace(transcript, body=compose_body(text)), frozenset(shown)

    async def _unit_floor(
        self, claim: WakeClaim, scope: PassScope, now: datetime,
    ) -> tuple[tuple[ContextBlock, ...], frozenset[str]]:
        keys, direct = await self.room_keys(scope.unit)
        allowed = frozenset(key for ref, key in keys.items() if ref not in direct)
        by_room: dict[str, list[GraphStimulus]] = {}
        for stimulus in claim.stimuli:
            key = keys.get(stimulus.room) if stimulus.room is not None else None
            if key is not None and key in allowed:
                by_room.setdefault(key, []).append(stimulus)
        rooms: dict[str, Conversation] = {}
        for key in sorted(allowed):
            platform, id_ = split_room(key)
            room = self._policy.conversation(platform, id_) if platform is not None else None
            if room is not None and room.unit == scope.unit and room.absorbed:
                rooms[key] = room

        aliases = frozenset(keys) - direct
        # Each room's members are read once: the unit's presence and directory reuse them.
        readers = {key: self._room(room.platform, room.primary_id, now)
                   for key, room in rooms.items()}
        # First and together, so that no room's documents wait behind the questions of the others.
        named = await self._named(rooms)
        async with asyncio.TaskGroup() as tasks:
            seen = {key: tasks.create_task(room.scope()) for key, room in readers.items()}
        async with asyncio.TaskGroup() as tasks:
            views = {
                key: tasks.create_task(self._unit_room(
                    room, now, by_room[key], aliases))
                for key, room in rooms.items() if key in by_room
            }
            unit = tasks.create_task(self._unit_reads(
                allowed, claim, now, {key: room.roster for key, room in readers.items()},
                scope.language))
        presence, directory = unit.result()
        documents = []
        lines: list[TranscriptLine] = []
        unavailable: list[str] = []
        more = withheld = older = 0
        for key, task in views.items():
            block, read = task.result()
            documents.append(str(block.body) or render_group(
                "rm", (("id", room_handle(key)), ("status", "unavailable")), "",
            ))
            if read is None:
                unavailable.append(key)
                continue
            rows, extra, hidden, earlier_cut = read
            older += earlier_cut
            lines.extend(rows)
            more += extra
            withheld += hidden
        members = render_rosters(
            tuple(MembersView(key, view.people, not view.available or view.degraded, view.unnamed)
                  for key, task in seen.items() for view in (task.result(),)),
            now=now, last_seen=await self._last_seen(tuple(lines), int(now.timestamp() * 1000)),
        )
        notices = render_elements(unavailable, tag="rm", attrs=lambda room, _: (
            ("id", room_handle(room)), ("status", "unavailable"),
        ), body=lambda _: "")
        transcript, shown = self._cited(lines, now, not_listed=more,
                                        withheld=withheld, read_limited=older, notices=notices)
        return (
            render_clock(now=now, last_session_ms=None, report_first_look=False),
            members,
            ContextBlock("documents", compose_body("\n".join(documents)),
                         attrs=(("legend", DOCUMENT_LEGEND),), when_empty="self_close"),
            await self._digital(presence, scope.unit, None if named is None else [
                replace(task.result(), people=tuple(
                    p for p in task.result().people if p.person_id in named[key]
                )) for key, task in seen.items()
            ], now),
            transcript,
            directory,
            render_reads(tuple(rooms), whole_unit=True),
        ), shown

    async def _unit_room(
        self, room: Conversation, now: datetime, stimuli: list[GraphStimulus],
        aliases: frozenset[str],
    ) -> tuple[ContextBlock, TranscriptRead | None]:
        id_ = room.primary_id
        now_ms = int(now.timestamp() * 1000)
        documents = await self._document_index(room, id_, room.unit, now_ms)
        message_claims = {
            s.graph_id for s in stimuli
            if s.source == "messages" and s.kind in ("new_item", "strong_cue")
        }
        read: TranscriptRead | None = ((), 0, 0, False)
        if message_claims:
            since_ms = min(int(s.eligible_at.timestamp() * 1000) for s in stimuli)
            try:
                read = await self._transcript(
                    room, id_, room.unit, since_ms, now_ms, message_claims, wake_rooms=aliases,
                )
            except (OSError, LookupError, RuntimeError, SQLAlchemyError):
                read = None
        return documents, read

    async def _last_seen(
        self, lines: tuple[TranscriptLine, ...], as_of_ms: int,
    ) -> tuple[tuple[str, PresenceFix], ...] | None:
        authors = {line.row.person_id for line in lines if line.item and line.row.person_id}
        if self._positions is None or not authors:
            return ()
        latest: dict[str, PresenceFix] = {}
        try:
            for member in await self._access.life360_memberships():
                person_id, circle_id = member.person_id, member.circle_id
                if person_id not in authors or circle_id is None:
                    continue
                fix = await self._positions.latest_fix(
                    circle_id=circle_id, person_id=person_id, as_of_ms=as_of_ms,
                )
                if fix is not None and recent_fix(fix, as_of_ms) and (
                    person_id not in latest or fix.ts > latest[person_id].ts
                ):
                    address = mask_coordinates(fix.address or "")
                    latest[person_id] = replace(
                        fix, address=address if address and not self._screen(address) else None,
                    )
        except (CircleUnavailableError, OSError, SQLAlchemyError):
            return None
        return tuple(sorted(latest.items()))

    async def _unit_reads(
        self, allowed: frozenset[str], claim: WakeClaim, now: datetime,
        known: dict[str, Roster], language: str,
    ) -> tuple[ContextBlock, ContextBlock]:
        """The unit's presence and room directory, from one read of each."""
        platform, id_ = split_room(min(allowed, default=""))
        if platform is None:
            return (_unavailable("presence", cause=self._presence_unavailable_cause),
                    render_rooms((), now=now, language=language)
                    if not allowed else _unavailable("rooms"))
        presence, directory = await self._presence.unit(
            platform=platform, conversation_id=id_, allowed_rooms=allowed, known=known,
        )
        return (
            _unavailable("presence", cause=self._presence_unavailable_cause)
            if self._presence_unavailable_cause is not None
            else render_unit_presence(presence),
            await self._directory(directory, claim, now, presence.directory, language),
        )

    async def _directory(
        self, directory: UnitRooms, claim: WakeClaim, now: datetime, rooms: tuple[KnownRoom, ...],
        language: str,
    ) -> ContextBlock:
        if directory.rooms is None:
            return _unavailable("rooms")
        since_ms = int(min((s.eligible_at for s in claim.stimuli), default=now).timestamp() * 1000)
        lines = [RoomLine(r) for r in rooms if r.kind == "server"
                 and not self._screen(r.label)]
        for entry in directory.rooms:
            if self._screen(entry.label):
                continue
            room = self._policy.conversation(entry.platform, entry.conversation_id)
            if room is None or not room.absorbed:  # list only the rooms she can read
                continue
            try:
                activity = await self._record_store.room_activity(
                    conversation_id=entry.conversation_id, since_ts=since_ms,
                    platform=entry.platform, as_of_ms=int(now.timestamp() * 1000),
                )
            except (OSError, SQLAlchemyError):
                lines.append(RoomLine(entry, activity_unavailable=True))
            else:
                lines.append(RoomLine(entry, activity.last_ts))
        return render_rooms(lines, now=now, language=language)

    def _room(self, platform: str, id_: str, now: datetime) -> Room:
        return self._room_at(platform, id_, now) if self._room_at is not None else self._room_for(
            platform, id_,
        )

    def _conversation(self, platform: str, id_: str, unit: str) -> Conversation:
        room = self._policy.conversation(platform, id_)
        if room is None or room.unit != unit or not room.absorbed:
            raise LookupError("Wake reading room unavailable in claim unit")
        return room

    async def _transcript(
        self, room: Conversation, id_: str, unit: str,
        since_ms: int, now_ms: int, message_claims: set[str], *, wake_rooms: frozenset[str],
        direct: bool = False,
    ) -> TranscriptRead:
        keys = tuple((room.platform, id_) for id_ in sorted(room.ids | {id_}))
        earlier, earlier_cut, _ = await self._records.context_rows(
            RecordQuery(keys, -(2**63), since_ms, limit=self._prompt_window),
            as_of_ms=now_ms, unit=unit, wake_rooms=wake_rooms, direct=direct,
        )
        window, more, _ = await self._records.context_rows(
            RecordQuery(keys, since_ms, now_ms + 1, limit=self._record_chars),
            as_of_ms=now_ms, unit=unit, wake_rooms=wake_rooms, direct=direct,
        )
        hits = (*earlier, *window)
        rows = []
        for hit in hits:
            if hit.deleted or hit.row.body is None:
                continue
            if self._screen(hit.row.body) or (
                hit.row.edit and self._screen(hit.row.edit.was or "")
            ):
                continue
            rows.append(hit)
        named = await self._access.name_transcript(
            [hit.row for hit in rows], platform=room.platform,
            scope=self._room_for(room.platform, id_).room_scope,
        )
        if self._media_join is not None:
            named = await self._media_join.enrich(named, path="wake")
        visible = [
            (row, hit) for row, hit in zip(named, rows, strict=True)
            if not self._screen(row.body or "")
        ]
        seed_pass_shown(hit.graph_id for row, hit in visible if hit.graph_id and not row.is_nora)
        lines = tuple(
            TranscriptLine(
                as_heard(row), room_key(room.platform, id_),
                item=hit.graph_id if (
                    row.delivery_status is DeliveryStatus.SENT if row.is_nora
                    else hit.graph_id in message_claims
                ) else None,
                platform=hit.platform, conversation_id=hit.conversation_id,
            )
            for row, hit in visible
        )
        return lines, int(more), len(hits) - len(lines), earlier_cut

    async def _document_index(
        self, room: Conversation, id_: str, unit: str, now_ms: int, *,
        chat: RoomKey | None = None,
    ) -> ContextBlock:
        if self._documents is None:
            return _unavailable("documents")
        authority = DocumentAuthority(
            unit, frozenset((room.platform, alias) for alias in room.ids | {id_}),
            0, as_of_ms=now_ms, read_only=True, alone=True, chat=chat,
        )
        view = await self._documents.read(
            platform=room.platform, conversation_id=id_, person_id=authority,
        )
        note_sources(*(view.sources if view is not None else ()))
        return render_documents(view) or _unavailable("documents")


async def _rights(read: Awaitable[_T]) -> _T:
    """What `read` tells of rights or membership; a store that is down is unread, not a refusal."""
    try:
        return await read
    except (OSError, SQLAlchemyError) as exc:
        raise AccessUnreadError(type(exc).__name__) from exc


def _unavailable(name: str, *, cause: str | None = None) -> ContextBlock:
    attrs: tuple[tuple[str, str], ...] = (("status", "unavailable"),)
    if cause:
        attrs += (("cause", cause),)
    return ContextBlock(name, compose_body(""), attrs=attrs, when_empty="self_close")

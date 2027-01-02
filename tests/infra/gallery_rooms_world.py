"""The gallery's world with what people sent in its rooms: messages recorded by the store that
ingest writes through, and each member's own direct room. Every picture is generated."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.agent.own_pages import OwnPages
from nora.app.blobs_api import _files_blobs
from nora.conversation import LineFileReads, line_files_blob_route
from nora.domain.lineage import PORTAL
from nora.domain.managed import CheckResult, Verdict, check_denied
from nora.domain.media import MediaBlob
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.media import is_media_blob_key
from nora.media import wire as media_wire
from nora.memory import ReleaseGuard, wire
from nora.policy import Conversation, Policy
from tests.builders import HONG_KONG
from tests.infra.gallery_world import FRIENDS, GalleryWorld, still
from tests.infra.recognition_world import MEMBERS, _Revisions

ROOM = ("signal", f"room-{FRIENDS}")
#: Each member's own direct room.
DIRECT = {person: (PORTAL, person) for person in ("ada", "bea", "cy")}
#: The beginning of a generated film, which no browser could play.
FILM = b"\x00\x00\x00\x18ftypmp42" + b"generated film" * 8


def _policy(policy: Policy) -> Policy:
    """The unit has a room on each of these platforms, all of one id."""
    rooms = policy.conversations + tuple(
        Conversation(platform, frozenset({ROOM[1]}), frozenset(MEMBERS[FRIENDS]), unit=FRIENDS,
                     primary_id=ROOM[1]) for platform in ("discord", "whatsapp", "instagram"))
    return Policy(rooms, _by_id={(room.platform, room.primary_id): room for room in rooms},
                  _primary=FRIENDS)


class RoomsWorld(GalleryWorld):
    def __init__(self, world: Any) -> None:
        super().__init__(world)
        wire.tell_acquaintances(self.engine, self.access)
        holders = {room: person for person, room in DIRECT.items()}

        async def owner(platform: str, address: str) -> str | None:
            return holders.get((platform, address))

        self.records = SqlRecordStore(
            self.engine, direct_owner=owner,
            registration=SqlItemRegistration(
                RegistrationScope(_policy(world.policy), world.persons), _Revisions()))
        for person in DIRECT:
            self.scopes[person] = replace(
                self.scopes[person], direct_units=frozenset({FRIENDS}))
        self.pages = OwnPages(self.access, LineagePolicy.from_policy(
            _policy(world.policy), access=self.access))
        self.lines = LineFileReads(
            access=self, primary_unit=lambda: FRIENDS, rows=SqlTranscriptHistory(self.engine),
            screen=lambda text: "refused" if "unsayable" in text else None, blobs=self.blobs)
        self.rooms = media_wire.room_authority(
            clearances=self.own, line_keys=self.lines.keys,
            people=ReleaseGuard(source="files.media", bindings=self.bindings,
                                screen=lambda text: None).active_people,
            primary_room=lambda platform, room: room,
            room_label=lambda platform, room: f"Name of {room}")

    async def own(self, viewer: str, unit: str | None = None) -> Any:
        """What the viewer's own pages may show them, by `scopes`."""
        await self.ask(viewer)
        return await self.pages(viewer, unit)

    def blob_routes(self, media: Any) -> tuple[Any, ...]:
        return (_files_blobs(line_files_blob_route(self.lines), (is_media_blob_key, media)),)

    # -- who holds a direct room --------------------------------------------------------------

    async def check(self, *, scope: Any, person_id: str, permit: str) -> CheckResult:
        assert permit == "direct"
        allowed = scope.id in self.scopes[person_id].direct_units
        return CheckResult(verdict=Verdict.ALLOWED) if allowed else check_denied()

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        return tuple(p for p in await self.access.identity_ids(person_id) or () if p != person_id)

    # -- what is sent -------------------------------------------------------------------------

    async def send(
        self, data: bytes | None = None, *, by: str = "bea", room: tuple[str, str] = ROOM,
        kind: str = "image/jpeg", ago: float = 1, raw: dict[str, Any] | None = None,
        body: str = "[image]", role: str = "", nora: bool = False, reading: str | None = None,
        more: tuple[MediaBlob, ...] = (), name: str | None = None,
    ) -> int:
        """Record a message that carries one picture, sent `ago` hours before now; its id."""
        self._posts += 1
        data = still(colour=(self._posts * 9 % 256, 10, 200)) if data is None else data
        sha, dm = await self.blobs.put(data=data), room[0] == PORTAL
        if reading is not None:
            async with self.engine.begin() as conn:
                await conn.execute(sa.insert(MEDIA_OBJECTS).values(
                    sha256=sha, media_type=kind, size=len(data), source="inbound",
                    description=reading, created_at_ms=0))
        at = self.world.now - timedelta(hours=ago)
        return await self.records.append(
            message=NormalizedMessage(
                *room, "dm" if dm else "group", room[1] if dm else f"sender-{by}", None,
                int(at.timestamp() * 1000), body.replace("{handle}", sha[:6]), raw or {},
                admitted_unit=FRIENDS if dm else None,
                media_blobs=(MediaBlob(sha, kind, len(data), name, role=role), *more)),
            person_id=None if nora else by, is_nora=nora, delivery_status=DeliveryStatus.SENT)

    async def edit(self, message: int, raw: dict[str, Any], room: tuple[str, str]) -> None:
        await self.records.append_edit(message_id=message, message=NormalizedMessage(
            *room, "group", "sender-bea", None, int(self.world.now.timestamp() * 1000),
            "new words", raw))

    async def removed(self, message: int) -> None:
        await self.records.append_delete(
            message_id=message, person_id="bea", message=NormalizedMessage(
                *ROOM, "group", "sender-bea", None, int(self.world.now.timestamp() * 1000), "", {}))

    async def hidden(self, message: int) -> None:
        assert await self.records.hide_message(
            message_id=message, now_ms=int(self.world.now.timestamp() * 1000))

    async def forgotten(self, message: int) -> None:
        async with self.engine.connect() as conn:
            graph_id = await conn.scalar(
                sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == message))
        await wire.memory_intake(self.engine, zone=HONG_KONG).forget(
            unit=FRIENDS, author="bea", targets=(graph_id,), at=await self.world.clock())

    async def expired(self, message: int) -> None:
        async with self.engine.begin() as conn:
            assert len(await tombstone_items(conn, MESSAGES, MESSAGES.c.id == message)) == 1

    async def revoked(self, message: int) -> None:
        """The picture itself was revoked in the unit, not its message."""
        async with self.engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id) "
                "SELECT unit, media_json::jsonb -> 0 ->> 'sha256', 'hide', '1' FROM messages "
                "WHERE id = :id"), {"id": message})

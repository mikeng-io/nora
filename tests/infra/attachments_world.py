"""A unit's rooms and the files people sent in them, on real Postgres and behind the door."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.agent.own_pages import OwnPages
from nora.app.api import build_public_door
from nora.app.blobs_api import _files_blobs
from nora.app.documents_service import primary_room, room_label
from nora.conversation import LineFileReads, line_files_blob_route
from nora.domain.api import NamedRoom, decode_cursor, encode_cursor
from nora.domain.authentication import PersonSession
from nora.domain.lineage import PORTAL
from nora.domain.managed import (
    CheckResult,
    Verdict,
    check_denied,
)
from nora.domain.media import MediaBlob
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.media import (
    attachment_blob_route,
    attachments_route,
    is_attachment_blob_key,
)
from nora.media import wire as media_wire
from nora.memory import ReleaseGuard
from nora.memory.wire import tell_acquaintances
from nora.obs.metrics import Metrics
from nora.people import ViewerScopes
from nora.testing import FakeBlobStore
from nora.testing.session_authority import FakeSessionAuthority
from tests.infra.managed_member_access import ScopeViews, managed_member_access
from tests.infra.test_direct_transcript import file_world, record_store
from tests.infra.test_gallery_names import heard as heard

PDF = b"%PDF-1.7\n" + b"generated " * 9
HTML = b"<!doctype html><script>alert('generated')</script>"
SVG = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
JPEG = b"\xff\xd8\xff\xe1" + b"generated" * 5
OPAQUE = "application/octet-stream"
#: One id on two platforms, and a room with a second address.
SIGNAL, TELEGRAM = ("signal", "SAME"), ("telegram", "SAME")
MOVED, MOVED_NOW = ("telegram", "-100"), ("telegram", "-200")
ELSEWHERE = ("signal", "ELSEWHERE")
DISCORD, WHATSAPP, INSTAGRAM = (("discord", "7/8"), ("whatsapp", "8@g.us"), ("instagram", "9"))
ADA_DIRECT, BEN_DIRECT = (PORTAL, "p1"), (PORTAL, "p2")

POLICY = """
default = "deny"
[dm]
persons = ["p1", "p2"]
[units.u1]
primary = true
[units.u2]
""" + "".join(f"""
[[conversations]]
platform = "{platform}"
id = "{room}"
also_ids = {json.dumps(also)}
label = "{label}"
persons = ["p1", "p2"]
unit = "{unit}"
""" for (platform, room), also, label, unit in (
    (SIGNAL, [], "On Signal", "u1"), (TELEGRAM, [], "On Telegram", "u1"),
    (MOVED, [MOVED_NOW[1]], "Moved", "u1"), (ELSEWHERE, [], "Elsewhere", "u2"),
    (DISCORD, [], "On Discord", "u1"), (WHATSAPP, [], "On WhatsApp", "u1"),
    (INSTAGRAM, [], "On Instagram", "u1"),
))
IDENTITY = """
[persons.p1]
name = "Ada"
[[persons.p1.signal]]
phone = "+85200000001"
[persons.p2]
name = "Ben"
[[persons.p2.signal]]
phone = "+85200000002"
"""


def scopes(*rooms: tuple[str, str], direct: tuple[str, ...] = ("u1",)) -> ViewerScopes:
    units = {room: "u2" if room == ELSEWHERE else "u1" for room in rooms}
    return ViewerScopes(
        units=frozenset({*units.values(), *direct}), rooms=frozenset(rooms),
        direct_units=frozenset(direct), room_units=MappingProxyType(units))


@dataclass
class World:
    engine: Any
    records: Any
    access: Any
    bindings: Any
    rooms: Callable[[str, str], str]
    unowned: Any = None
    pages: Any = None
    blobs: FakeBlobStore = field(default_factory=FakeBlobStore)
    scopes: dict[str, Any] = field(default_factory=dict)
    #: Run at each question about access, given how many were asked before it.
    on_ask: Any = None
    asked: int = 0
    http: Any = None
    now: datetime = field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))

    async def ask(self, viewer: str, unit: str | None = None) -> Any:
        """What the viewer's own pages may show them, by `scopes`."""
        if self.on_ask is not None:
            await self.on_ask(self.asked)
        self.asked += 1
        return await self.pages(viewer, unit)

    async def send(
        self, room: tuple[str, str], data: bytes = PDF, *, name: str | None = "plan.pdf",
        kind: str = "application/pdf", by: str | None = "p2", ago: float = 60,
        dm: bool = False, records: Any = None, nora: bool = False, more: tuple[Any, ...] = (),
        raw: dict[str, Any] | None = None, held: bool = True,
    ) -> int:
        """Record a message that carries a file, as ingest does; its id."""
        sha = await self.blobs.put(data=data)
        at = self.now - timedelta(seconds=ago)
        return await (records or self.records).append(
            message=NormalizedMessage(
                room[0], room[1], "dm" if dm else "group", room[1] if dm else f"sender-{by}",
                None, int(at.timestamp() * 1000), "[document]", raw or {},
                admitted_unit="u1" if dm else None,  # Admission places a direct line.
                media_blobs=(MediaBlob(sha, kind, len(data), name), *more) if held else ()),
            person_id=by, is_nora=nora, delivery_status=DeliveryStatus.SENT)

    async def edit(
        self, message: int, raw: dict[str, Any], room: tuple[str, str] = SIGNAL,
    ) -> None:
        await self.records.append_edit(message_id=message, message=NormalizedMessage(
            *room, "group", "sender-p2", None, int(self.now.timestamp() * 1000), "new words",
            raw))

    async def store(self, message: int, **columns: Any) -> None:
        """What an older version, or a fault, may have left in a row."""
        async with self.engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == message).values(columns))

    async def get(self, path: str, viewer: str) -> Any:
        return await self.http.get(path, headers={"Authorization": f"Bearer token-{viewer}"})

    async def list(self, viewer: str = "p1", unit: str = "u1", **query: Any) -> Any:
        response = await self.http.get(
            "/v1/files/attachments", params={"unit": unit, **query},
            headers={"Authorization": f"Bearer token-{viewer}"})
        return await response.json()

    async def items(self, viewer: str = "p1", unit: str = "u1", **query: Any) -> list[Any]:
        body = await self.list(viewer, unit, **query)
        assert body["outcome"] == "ok", body
        return body["payload"]["items"]

    async def one(self, key: str, viewer: str = "p1") -> Any:
        return await (await self.get(f"/v1/files/attachments/{key}", viewer)).json()

    async def bytes(self, key: str, viewer: str = "p1") -> tuple[int, bytes, Any]:
        response = await self.get(f"/v1/files/blobs/{key}", viewer)
        return response.status, await response.read(), response.headers

    async def keys(self, viewer: str = "p1", **query: Any) -> tuple[str, str]:
        """The id and the blob key of the one file the viewer is shown, which can be read."""
        [item] = await self.items(viewer, **query)
        assert (await self.one(item["id"], viewer))["payload"] == item
        assert (await self.bytes(item["blob"]["key"], viewer))[0] == 200
        return item["id"], item["blob"]["key"]

    async def nowhere(self, keys: tuple[str, str], viewer: str = "p1") -> None:
        """The item and its bytes answer exactly as those of a file nobody ever sent."""
        never = [encode_cursor({**decode_cursor(key), "a": "0" * 64}) for key in keys]
        found, none = await self.one(keys[0], viewer), await self.one(never[0], viewer)
        assert told(found) == told(none) and found["outcome"] == "nothing_found"
        (status, body, _), (missing, other, _) = [
            await self.bytes(key, viewer) for key in (keys[1], never[1])]
        assert status == missing == 404
        assert told(json.loads(body)) == told(json.loads(other))


@dataclass
class Direct:
    """Who holds `direct` on the unit, by what a test says each person may see."""

    world: World
    ids: Any

    async def check(self, *, scope: Any, person_id: str, permit: str) -> CheckResult:
        found = self.world.scopes[person_id]
        if isinstance(found, CheckResult):
            return found
        assert permit == "direct"
        allowed = scope.id in found.direct_units
        return CheckResult(verdict=Verdict.ALLOWED) if allowed else check_denied()

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        return tuple(one for one in await self.ids(person_id) or () if one != person_id)


def told(body: Any) -> str:
    """The whole answer but when it was given and its trace."""
    return json.dumps({k: v for k, v in body.items() if k not in ("when", "trace")})


@pytest.fixture
async def world(clean_pg_url: str, tmp_path: Path, aiohttp_client: Any) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    policy, access = file_world(tmp_path, POLICY, IDENTITY)
    bindings, managed = managed_member_access(access.persons_view(), policy=policy)
    tell_acquaintances(engine, managed)
    for person, name in (("p1", "Ada"), ("p2", "Ben")):
        bindings.people[person] = replace(bindings.people[person], display_name=name)
    found = World(engine, record_store(engine, (policy, access)), managed, bindings,
                  lambda *room: NamedRoom.of(room, None, partial(primary_room, policy)).id)
    found.unowned = record_store(engine, (policy, access), owned=False)
    found.scopes = {person: scopes(SIGNAL, TELEGRAM, MOVED, MOVED_NOW) for person in ("p1", "p2")}
    managed._authority = ScopeViews(found.scopes)
    found.pages = OwnPages(managed, LineagePolicy.from_policy(policy, access=managed))

    def screen(text: str) -> str | None:
        return "refused" if "unsayable" in text else None

    lines = LineFileReads(
        access=Direct(found, managed.identity_ids), primary_unit=lambda: "u1",
        rows=SqlTranscriptHistory(engine), screen=screen, blobs=found.blobs)
    reads = media_wire.attachments(
        engine, line_keys=lines.keys, clearances=found.ask, blobs=found.blobs,
        people=ReleaseGuard(source="files.attachments", bindings=bindings,
                            screen=lambda text: None).active_people,
        primary_room=partial(primary_room, policy), room_label=partial(room_label, policy),
        screen=screen)
    sessions = FakeSessionAuthority()
    now = datetime.now(UTC)
    for person in ("p1", "p2"):
        sessions.mint(f"token-{person}", PersonSession(
            session_id=f"sess-{person}", external_id=person, authenticated_at=now,
            expires_at=now + timedelta(days=1), methods=("code",)))
    found.http = await aiohttp_client(build_public_door(
        routes=(attachments_route(reads),), blobs=(_files_blobs(
            line_files_blob_route(lines), (is_attachment_blob_key, attachment_blob_route(reads))),),
        metrics=Metrics(), bindings=bindings, sessions=sessions))
    try:
        yield found
    finally:
        await engine.dispose()

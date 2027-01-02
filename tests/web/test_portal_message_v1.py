"""`POST /v1/intake/operations` `message` through the real door on real Postgres: the signed-in
person's line in their portal room, recorded once per operation with the turn it is owed, only
while they are allowed `direct`, beside memory's kinds on one path
(`docs/design/web/chat.md#one-conversation`). Generated placeholders."""

# ruff: noqa: F811 - pytest resolves the imported engine fixture.

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.api import build_public_door, public_operations, public_routes
from nora.app.bridge_obligations import enqueue_portal_turn
from nora.conversation import SqlPortalLines, message_operations_route
from nora.conversation.adapters.portal_message import SendMessageOperation
from nora.conversation.app.portal_message import PortalMessages
from nora.domain.api import Caller, CallerKind, OperationOutcome, OperationRequest
from nora.domain.lineage import PORTAL
from nora.domain.models import PersonRef
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import BRIDGE_WORK, MEMORY_OPERATION, MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory.wire import memory_intake, thread_stops
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.persons import Persons
from nora.platform.bridge.rehydrate import message_from_dict
from nora.policy import Conversation, Policy
from nora.testing.grant_store import fake_access
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import _UNIT as UNIT
from tests.infra.test_item_registration import (
    _registration,
    engine,  # noqa: F401
)
from tests.web.test_intake_operations_v1 import SCOPE_A, VIEW_A, _person, claims_reader

PERSON, OTHER, FORMER = "fixture-portal-ada", "fixture-portal-bob", "fixture-portal-ada-before"
TOKENS = {who: f"synthetic-portal-token-{n}" for n, who in enumerate((PERSON, OTHER, FORMER))}
TEXT = "Generated portal words"
PATH = "/v1/intake/operations"


def headers(who: str = PERSON) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[who]}"}


def _persons(*, merged: bool) -> Persons:
    people = (PERSON, OTHER) if merged else (PERSON, OTHER, FORMER)
    return Persons({p: PersonRef(p, p) for p in people}, {},
                   _subject_aliases={FORMER: PERSON} if merged else {})


def _policy(direct: frozenset[str] = frozenset()) -> Policy:
    """A group room in the primary unit, where `direct` may talk with Nora."""
    room = Conversation("signal", frozenset({"fixture-room"}), frozenset({PERSON, OTHER}),
                        primary_id="fixture-room", unit=UNIT)
    return Policy((room,), dm_persons=direct, _primary=UNIT,
                  _by_id={("signal", "fixture-room"): room})


class Access:
    """The file backend's identity access, rebuilt to take `direct` away or merge an id;
    `down` makes the access question unanswerable, `holder_unread` who holds a room."""

    def __init__(self) -> None:
        self.down = self.holder_unread = False
        self.set(direct=frozenset({PERSON, OTHER, FORMER}), merged=False)

    def set(self, *, direct: frozenset[str], merged: bool) -> None:
        self.now = IdentityAccess.for_files(_persons(merged=merged), _policy(direct))

    async def check(self, **asked: Any) -> Any:
        if self.down:
            raise ConnectionError("access unreachable")
        return await self.now.check(**asked)

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        return await self.now.former_persons(person_id)

    async def direct_owner(self, platform: str, address: str) -> str | None:
        if self.holder_unread:
            raise ConnectionError("holder unreachable")
        return await self.now.direct_owner(platform, address)


@dataclass
class World:
    client: Any
    engine: Any
    access: Access
    lines: SqlPortalLines
    metrics: Metrics
    persons: Persons
    unit: list[str | None] = field(default_factory=lambda: [UNIT])
    turn_fails: list[bool] = field(default_factory=lambda: [False])


async def make_world(engine: Any, aiohttp_client: Any, *, answered: bool = True) -> World:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    for who, token in TOKENS.items():
        await _person(bindings, sessions, who, token)
    statements, grants = fake_access()
    topology = FakeTopologySource(rooms={SCOPE_A.id: (UNIT, False)}, units={UNIT})
    authority = AuthorityService(bindings, statements, grants, topology)
    await statements.change(add=VIEW_A, operation_id="op-seed")
    access, metrics = Access(), Metrics()
    persons = _persons(merged=False)
    policy = _policy()
    records = SqlRecordStore(
        engine, metrics=metrics, direct_owner=access.direct_owner,
        registration=SqlItemRegistration(RegistrationScope(policy, persons),
                                         RuntimeRevisions({}, policy, persons)),
    )
    bridge = SqlBridgeStore(engine)
    world_box: list[World] = []

    async def owe_turn(conn: Any, message: Any, row_id: int) -> None:
        if world_box[0].turn_fails[0]:
            raise RuntimeError("turn row write failed")
        await enqueue_portal_turn(conn, message, row_id, store=bridge)

    lines = SqlPortalLines(records=records, owe_turn=owe_turn)
    common = {"bindings": bindings, "sessions": sessions, "topology": topology,
              "authority": authority}
    reader = claims_reader(engine, bindings=bindings, authority=authority, topology=topology)
    app = build_public_door(
        routes=public_routes(
            **common, screen=lambda _text: None, direct_access=access,
            primary_unit=lambda: UNIT, transcript=SqlTranscriptHistory(engine),
        ),
        operations=public_operations(
            **common, statements=statements, fresh_proof_seconds=300,
            memory_operations=memory_intake(
                engine, _registration(), zone=HONG_KONG), claims=reader,
            thread_stops=thread_stops(engine, _registration()), thread_graph=lambda _access: None,
            portal_lines=lines, direct_access=access,
            primary_unit=lambda: world_box[0].unit[0], portal_answered=answered,
        ),
        metrics=metrics, bindings=bindings, sessions=sessions,
    )
    world = World(await aiohttp_client(app), engine, access, lines, metrics, persons)
    world_box.append(world)
    return world


@pytest.fixture
async def world(engine: Any, aiohttp_client: Any) -> World:
    return await make_world(engine, aiohttp_client)


async def send(world: World, *, op_id: str | None = None, text: str = TEXT,
               who: str = PERSON, **extra: Any) -> tuple[int, dict[str, Any]]:
    body = {"id": op_id or str(uuid4()), "kind": "message", "text": text, **extra}
    resp = await world.client.post(PATH, data=json.dumps(body, ensure_ascii=False).encode(),
                                   headers={**headers(who), "Content-Type": "application/json"})
    return resp.status, await resp.json()


async def read_back(world: World, op_id: str, who: str = PERSON) -> dict[str, Any]:
    resp = await world.client.get(f"{PATH}/{op_id}", headers=headers(who))
    assert resp.status == 200
    return dict(await resp.json())


async def portal_lines(world: World, who: str = PERSON) -> list[dict[str, Any]]:
    resp = await world.client.get("/v1/graph/messages?room=portal", headers=headers(who))
    body = await resp.json()
    assert resp.status == 200, body
    return list(body["payload"]["items"])


async def count(world: World, table: sa.Table, *where: Any) -> int:
    async with world.engine.connect() as conn:
        return int(await conn.scalar(
            sa.select(sa.func.count()).select_from(table).where(*where)))


async def recorded(world: World) -> tuple[int, int, int]:
    """Lines, their graph rows and turn rows: everything a message write leaves."""
    return (await count(world, MESSAGES),
            await count(world, REGISTRY, REGISTRY.c.table_name == "messages"),
            await count(world, BRIDGE_WORK))


# --- done when 1 -------------------------------------------------------------


async def test_a_person_sends_and_their_portal_room_holds_one_owned_line_with_its_turn(
    world: World,
) -> None:
    op_id = str(uuid4())
    status, body = await send(world, op_id=op_id, text=f"  {TEXT}  ")

    assert status == 200 and body["outcome"] == "complete", body
    payload = body["payload"]
    assert set(payload) == {"id", "kind", "subject", "outcome", "recorded_at"}
    assert (payload["id"], payload["kind"]) == (op_id, "message")
    shown = await portal_lines(world)
    assert [(m["id"], m["text"], m["author"]) for m in shown] == [
        (payload["subject"], TEXT, "person")]
    assert await portal_lines(world, OTHER) == []
    async with world.engine.connect() as conn:
        line = (await conn.execute(sa.select(MESSAGES))).one()
        work = (await conn.execute(sa.select(BRIDGE_WORK))).mappings().one()
    assert (line.platform, line.conversation_id, line.conversation_type, line.sender_id,
            line.person_id, line.direct_owner, line.platform_message_id) == (
        PORTAL, PERSON, "dm", PERSON, PERSON, PERSON, op_id)
    assert line.graph_id and await recorded(world) == (1, 1, 1)
    assert (work["kind"], work["event_id"], work["ordinal"], work["platform"],
            work["account_key"], work["conversation_id"], work["state"]) == (
        "turn", None, 1, PORTAL, PORTAL, PERSON, "pending")
    turn = work["payload"]
    message = message_from_dict(turn["message"])
    assert (message.platform, message.conversation_id, message.conversation_type,
            message.sender_id, message.body, message.message_id, message.timestamp) == (
        PORTAL, PERSON, "dm", PERSON, TEXT, op_id, line.ts)
    assert turn["message_row_id"] == line.id == int(payload["subject"])
    assert turn["decision"]["engage"] is True and turn["occasion"] == "tag"
    assert turn["admission"] is None and turn["stream"] is None and turn["tag_id"]
    assert (await read_back(world, op_id))["payload"] == payload


# --- done when 2 -------------------------------------------------------------


async def test_the_same_id_twice_and_at_once_is_one_line_and_another_text_is_rejected(
    world: World,
) -> None:
    op_id = str(uuid4())
    together = await asyncio.gather(*(send(world, op_id=op_id) for _ in range(3)))
    first, again = together[0], await send(world, op_id=op_id)
    other = await send(world, op_id=op_id, text="Generated other words")

    assert {(s, b["outcome"], json.dumps(b["payload"], sort_keys=True))
            for s, b in (first, again, *together)} == {
        (200, "complete", json.dumps(first[1]["payload"], sort_keys=True))}
    assert other[0] == 200 and other[1]["outcome"] == "rejected" and other[1]["payload"] is None
    assert await recorded(world) == (1, 1, 1)


@pytest.mark.parametrize("client", [None, "generated-sign-in"])
async def test_a_line_and_its_turn_say_which_client_sign_in_sent_it(
    world: World, client: str | None,
) -> None:
    route = message_operations_route(
        lines=world.lines, access=world.access, primary_unit=lambda: UNIT, answered=True)
    answer = await route.submit_handler(OperationRequest(
        Caller(CallerKind.PERSON, person_id=PERSON, client_sign_in_id=client),
        SendMessageOperation(id=uuid4(), kind="message", text=TEXT)))
    assert answer.outcome is OperationOutcome.COMPLETE
    async with world.engine.connect() as conn:
        kept = json.loads(await conn.scalar(sa.select(MESSAGES.c.raw_json)))
        turn = await conn.scalar(sa.select(BRIDGE_WORK.c.payload))
    assert kept.get("client_sign_in") == client
    assert message_from_dict(turn["message"]).raw.get("client_sign_in") == client


async def test_a_race_past_the_door_hits_the_index_and_answers_the_first_record(
    world: World,
) -> None:
    messages = PortalMessages(lines=world.lines, access=world.access,
                              primary_unit=lambda: UNIT, answered=True)
    op_id = uuid4()

    answers = await asyncio.gather(*(
        messages.take(actor=PERSON, operation_id=op_id, text=TEXT) for _ in range(4)))

    assert {a.outcome for a in answers} == {OperationOutcome.COMPLETE}
    assert len({a.payload for a in answers}) == 1
    assert await recorded(world) == (1, 1, 1)


# --- done when 3 -------------------------------------------------------------


async def dispute(world: World, op_id: str) -> dict[str, Any]:
    body = {"id": op_id, "kind": "dispute", "unit": UNIT, "subject": "claim-none"}
    resp = await world.client.post(PATH, json=body, headers=headers())
    return dict(await resp.json())


async def test_an_id_the_other_owner_holds_is_rejected_both_ways(world: World) -> None:
    memorys = str(uuid4())
    assert (await dispute(world, memorys))["outcome"] == "rejected"  # memory records it
    held = await count(world, MEMORY_OPERATION)

    status, body = await send(world, op_id=memorys)
    assert status == 200 and body["outcome"] == "rejected" and body["payload"] is None
    assert await recorded(world) == (0, 0, 0)

    mine = str(uuid4())
    assert (await send(world, op_id=mine))[1]["outcome"] == "complete"
    world.access.set(direct=frozenset({OTHER}), merged=False)
    answer = await dispute(world, mine)
    assert answer["outcome"] == "rejected" and answer["payload"] is None
    assert await count(world, MEMORY_OPERATION) == held
    assert await recorded(world) == (1, 1, 1)


# --- done when 4 -------------------------------------------------------------


async def test_a_person_not_allowed_direct_is_denied_and_nothing_is_recorded(
    world: World,
) -> None:
    world.access.set(direct=frozenset({OTHER}), merged=False)

    status, body = await send(world)

    assert status == 200 and body["outcome"] == "denied" and body["payload"] is None
    assert await recorded(world) == (0, 0, 0)


def _access_down(world: World) -> None:
    world.access.down = True


def _no_primary_unit(world: World) -> None:
    world.unit[0] = None


def _holder_unread(world: World) -> None:
    world.access.holder_unread = True


def _person_unlinked(world: World) -> None:
    world.persons.by_person.pop(PERSON)


def _turn_row_fails(world: World) -> None:
    world.turn_fails[0] = True


@pytest.mark.parametrize(
    "fault", [_access_down, _no_primary_unit, _holder_unread, _person_unlinked, _turn_row_fails])
async def test_what_cannot_be_asked_or_written_is_unavailable_and_leaves_nothing(
    world: World, fault: Callable[[World], None],
) -> None:
    fault(world)

    status, body = await send(world)

    assert status == 503 and body["outcome"] == "unavailable", body
    assert await recorded(world) == (0, 0, 0)


async def test_with_no_runner_answering_portal_turns_a_message_is_unavailable(
    engine: Any, aiohttp_client: Any,
) -> None:
    world = await make_world(engine, aiohttp_client, answered=False)

    status, body = await send(world)

    assert status == 503 and body["outcome"] == "unavailable"
    assert await recorded(world) == (0, 0, 0)


# --- done when 5 -------------------------------------------------------------


async def test_a_merged_person_reads_back_what_the_former_id_sent_and_a_resend_adds_nothing(
    world: World,
) -> None:
    op_id = str(uuid4())
    sent = await send(world, op_id=op_id, who=FORMER)
    assert sent[1]["outcome"] == "complete"
    world.access.set(direct=frozenset({PERSON, OTHER}), merged=True)

    back = await read_back(world, op_id)
    status, again = await send(world, op_id=op_id)

    assert back["outcome"] == "ok" and back["payload"] == sent[1]["payload"]
    assert status == 200 and again["payload"] == sent[1]["payload"]
    assert await recorded(world) == (1, 1, 1)
    assert [m["text"] for m in await portal_lines(world)] == [TEXT]


# --- done when 6 -------------------------------------------------------------


async def test_four_thousand_four_byte_characters_pass(world: World) -> None:
    status, body = await send(world, text="\U0001f600" * 4000)

    assert status == 200 and body["outcome"] == "complete", body


async def test_ten_files_with_the_longest_names_and_words_are_not_too_large(world: World) -> None:
    status, body = await send(
        world, text="\U0001f600" * 4000, attachments=_files(10, name="\U0001f600" * 255))

    assert (status, body["outcome"]) == (503, "unavailable"), body  # this door takes no files


def _files(count: int, name: str = "a.jpg") -> list[dict[str, Any]]:
    return [{"key": str(uuid4()), "name": name} for _ in range(count)]


@pytest.mark.parametrize("extra", [
    {"text": "\U0001f600" * 4001}, {"text": "   "}, {"text": "a\x00b"},
    {"sender": OTHER}, {"room": "portal:fixture-room"}, {"platform": "signal"},
    {"unit": UNIT}, {"time": "2026-12-22T00:00:00Z"},
    {"text": "", "attachments": []}, {"attachments": _files(11)}, {"attachments": _files(1) * 2},
    {"attachments": [{"key": "../secret", "name": "a.jpg"}]},
    {"attachments": [{"key": str(uuid4()), "name": "a" * 256}]},
    {"attachments": [{"key": str(uuid4()), "name": "a.jpg", "media_type": "image/png"}]},
])
async def test_too_long_blank_or_an_unknown_field_is_refused(
    world: World, extra: dict[str, Any],
) -> None:
    status, _ = await send(world, **extra)

    assert status == 400
    assert await recorded(world) == (0, 0, 0)


async def test_only_the_intake_path_takes_the_larger_body(world: World) -> None:
    big = {"id": str(uuid4()), "kind": "noop", "pad": "x" * 5000}
    other = await world.client.post("/v1/management/operations", json=big, headers=headers())
    huge = await world.client.post(
        PATH, json={**big, "kind": "message", "pad": "x" * 58_000}, headers=headers())

    assert other.status == 413 and huge.status == 413


# --- done when 7 -------------------------------------------------------------


async def test_another_persons_operation_id_is_nothing_found_and_theirs_when_they_send_it(
    world: World,
) -> None:
    op_id = str(uuid4())
    mine = await send(world, op_id=op_id)

    back = await read_back(world, op_id, OTHER)
    status, theirs = await send(world, op_id=op_id, who=OTHER, text="Generated other words")

    assert back["outcome"] == "nothing_found" and back["payload"] is None
    assert status == 200 and theirs["outcome"] == "complete"
    assert theirs["payload"]["subject"] != mine[1]["payload"]["subject"]
    assert [m["text"] for m in await portal_lines(world, OTHER)] == ["Generated other words"]
    assert [m["text"] for m in await portal_lines(world)] == [TEXT]


# --- done when 9 -------------------------------------------------------------


async def test_no_person_room_id_or_text_reaches_logs_metrics_or_spans(
    world: World, caplog: pytest.LogCaptureFixture, exported_spans: Any,
) -> None:
    caplog.set_level(logging.DEBUG)
    ids = [str(uuid4()) for _ in range(3)]
    flows: list[Awaitable[Any]] = [
        send(world, op_id=ids[0]), send(world, op_id=ids[0]),
        send(world, op_id=ids[0], text="Generated other words"),
        send(world, op_id=ids[1], who=FORMER), read_back(world, ids[1]),
        read_back(world, ids[0], OTHER), dispute(world, ids[0]),
    ]
    for flow in flows:
        await flow
    _turn_row_fails(world)
    await send(world, op_id=ids[2])
    world.access.down = True
    await send(world)

    # The test server's access log is left out: Nora serves the door with `access_log=None`.
    held = [r.getMessage() for r in caplog.records if not r.name.startswith("aiohttp.access")]
    held += [str(span.attributes) + span.name for span in exported_spans.get_finished_spans()]
    held.append(world.metrics.render())
    assert "kind=\"message\"" in held[-1]  # counted by contract, kind and outcome only
    for secret in (PERSON, OTHER, FORMER, TEXT, "Generated other words", *ids):
        assert not any(secret in line for line in held), secret

"""A portal message that answers one of her lines, whole or in part, on real Postgres through the
real door and a real portal turn with a scripted model (docs/design/web/chat.md «Asking about what
is on screen»): the reference is the caller's, the words are always her own record, and an id that
is not theirs looks like one that does not exist. Generated placeholders."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.agent.prefill import engagement_floor
from nora.app.api import build_public_door, public_operations, public_routes
from nora.app.bridge_obligations import enqueue_portal_turn
from nora.conversation import SqlOwedTurns, SqlPortalLines
from nora.domain.blocks import engagement_order
from nora.domain.external_files import render_file_links
from nora.domain.framing import TAG_HEADER
from nora.domain.lineage import PORTAL
from nora.domain.models import DeliveryStatus, NormalizedMessage, PersonRef
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.domain.prompt import escape
from nora.domain.spoken import spoken_envelope
from nora.engagement.context import TranscriptInjection
from nora.engagement.graph_context import EngagementGraph
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory import AssembledPass
from nora.memory import wire as memory_wire
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.platform.bridge.rehydrate import message_from_dict
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from tests.builders import HONG_KONG
from tests.integration.portal_world import (
    FORMER,
    GROUP,
    OTHER,
    PERSON,
    UNIT,
    Echo,
    World,
    build_world,
    leaks,
    owe_on,
    process,
)
from tests.web.test_intake_operations_v1 import _person

pytestmark = pytest.mark.integration

MS = 1_760_000_000_000  # in the past: every line here was said before the message
PATH = "/v1/intake/operations"
TOKENS = {who: f"synthetic-reply-token-{n}" for n, who in enumerate((PERSON, OTHER))}
#: Row ids no log line could hold by accident, so a leak of one is found.
FIRST_ROW = 7_340_001
SAID = "Fixture the ferry leaves at nine from pier five"
PART = "at nine from pier"


def _screen(text: str) -> str | None:
    return "screened" if "Screened" in text else None


@dataclass
class Door:
    world: World
    client: Any
    transcript: Any
    turns: Any

    async def send(self, text: str = "Fixture why?", *, who: str = PERSON,
                   op_id: str | None = None, **reply: Any) -> tuple[int, dict[str, Any]]:
        body: dict[str, Any] = {"id": op_id or str(uuid4()), "kind": "message", "text": text}
        if reply:
            body["reply_to"] = reply
        resp = await self.client.post(
            PATH, data=json.dumps(body, ensure_ascii=False).encode(),
            headers={"Authorization": f"Bearer {TOKENS[who]}",
                     "Content-Type": "application/json"})
        return resp.status, dict(await resp.json())

    async def read(self, who: str = PERSON, query: str = "") -> dict[str, Any]:
        """The whole answer to a read of the person's portal room."""
        resp = await self.client.get(f"/v1/graph/messages?room=portal{query}",
                                     headers={"Authorization": f"Bearer {TOKENS[who]}"})
        body = await resp.json()
        assert resp.status == 200, body
        return dict(body)

    async def lines(self, who: str = PERSON, query: str = "") -> list[dict[str, Any]]:
        return list((await self.read(who, query))["payload"]["items"])


class _Lines(SqlTranscriptHistory):
    """The real reader; `down` makes its read by ids fail with words that name the person."""

    down = False

    async def direct_lines(self, owners, ids, *, as_of_ms):
        if self.down:
            raise ConnectionError(f"read failed for {sorted(owners)} at {sorted(ids)}")
        return await super().direct_lines(owners, ids, as_of_ms=as_of_ms)


class _Turns(SqlOwedTurns):
    """The real reader; `down` makes it fail with words that name the person."""

    down = False

    async def newest(self, owners, line_ids):
        if self.down:
            raise ConnectionError(f"read failed for {sorted(owners)} at {sorted(line_ids)}")
        return await super().newest(owners, line_ids)


@pytest.fixture
async def world(clean_pg_url, tmp_path, monkeypatch) -> AsyncIterator[World]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built = await build_world(clean_pg_url, tmp_path)
    async with built.engine.begin() as conn:
        await conn.execute(sa.text(f"ALTER SEQUENCE messages_id_seq RESTART WITH {FIRST_ROW}"))
    try:
        yield built
    finally:
        await built.engine.dispose()


@pytest.fixture
async def door(world, aiohttp_client) -> Door:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    for who, token in TOKENS.items():
        await _person(bindings, sessions, who, token)
    metrics, access, transcript = Metrics(), world.access(), _Lines(world.engine)
    turns = _Turns(world.engine)
    world.metrics.append(metrics)

    async def owe_turn(conn: Any, message: Any, row_id: int) -> None:
        world.operations.append(message.message_id)
        await enqueue_portal_turn(conn, message, row_id, store=world.bridge)

    lines = SqlPortalLines(records=world.record_store(), owe_turn=owe_turn)
    app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions, screen=_screen,
                             direct_access=access, primary_unit=lambda: UNIT,
                             transcript=transcript, owed_turns=turns),
        operations=public_operations(portal_lines=lines, direct_access=access,
                                     primary_unit=lambda: UNIT, portal_answered=True,
                                     transcript=transcript, screen=_screen),
        metrics=metrics, bindings=bindings, sessions=sessions,
    )
    return Door(world, await aiohttp_client(app), transcript, turns)


@pytest.fixture(autouse=True)
async def stays_private(world, caplog, exported_spans) -> AsyncIterator[None]:
    """Over every flow here: no log, metric label or span names the person, a row, a part or a
    text, also when a read fails."""
    caplog.set_level(logging.DEBUG)
    yield
    spans = exported_spans.get_finished_spans()
    logs = "\n".join(logging.Formatter("%(name)s %(message)s").format(r)
                     for r in caplog.get_records("call") if not r.name.startswith("aiohttp"))
    async with world.engine.connect() as conn:
        rows = (await conn.execute(sa.select(MESSAGES.c.id))).scalars().all()
    said = [logs, *(str(s.attributes) + s.name + str([e.attributes for e in s.events])
                    for s in spans),
            *(str(labels) for m in world.metrics for _, labels in m.snapshot())]
    assert leaks(world, logs, spans) == []
    for secret in (*map(str, rows), PART, "pier"):
        assert not any(secret in text for text in said), secret


def _store(world: World, owner: str | None) -> SqlRecordStore:
    """The record store with the line's holder fixed: `owner`, as it was when it was written."""
    persons = Persons({p: PersonRef(p, f"Fixture {p}") for p in (PERSON, OTHER, FORMER)}, {})

    async def holder(_platform: str, _address: str) -> str | None:
        return owner

    return SqlRecordStore(world.engine, direct_owner=holder, registration=SqlItemRegistration(
        RegistrationScope(world.policy, persons), RuntimeRevisions({}, world.policy, persons)))


async def her_line(world: World, body: str = SAID, *, at_ms: int = MS, room: str = PERSON,
                   platform: str = PORTAL, kind: str = "dm", owner: str | None = None,
                   status: DeliveryStatus = DeliveryStatus.SENT) -> int:
    """One of her lines, written as a turn writes it, held by `owner` (a direct room's own id by
    default); its row id."""
    line = NormalizedMessage(platform, room, kind, "fixture-nora", None, at_ms, body, {},
                             message_id=f"turn:{uuid4()}:0", admitted_unit=UNIT)
    owner = owner or (room if kind == "dm" else None)
    return await _store(world, owner).append(
        message=line, is_nora=True, delivery_status=status, owner_required=owner is not None)


async def hide(world: World, row_id: int) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row_id).values(
            hidden_at=MS + 100))


async def counts(world: World) -> tuple[int, int]:
    async with world.engine.connect() as conn:
        lines = await conn.scalar(sa.select(sa.func.count()).select_from(MESSAGES))
        turns = await conn.scalar(sa.select(sa.func.count()).select_from(BRIDGE_WORK))
    return int(lines), int(turns)


async def asked_line(world: World, message_id: str) -> dict[str, Any]:
    async with world.engine.connect() as conn:
        return dict((await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.id == int(message_id)))).mappings().one())


async def turn(world: World) -> str:
    """Run the one owed turn with a scripted model; the prompt it was shown."""
    nora = process(world, Echo())
    try:
        assert await nora.run_next() is not None
    finally:
        await nora.close()
    assert nora.model.invocations == 1
    return str(nora.model.shown[0]["prompt"])


def _quoted(prompt: str) -> str:
    start = prompt.index("<quoted_message ")
    end = prompt.find("</quoted_message>", start)
    return prompt[start:end if end >= 0 else prompt.index("/>", start) + 2]


def _apart(part: str, whole: str) -> str:
    return (f"<part_they_picked>\n{part}\n</part_they_picked>\n"
            f"<whole_message>\n{whole}\n</whole_message>")


class _Capture:
    """The pass assembler, keeping what it was asked to anchor."""

    def __init__(self) -> None:
        self.data: Any = None

    async def assemble(self, pass_name, data, floor, scope, now) -> AssembledPass:
        self.data = data
        return AssembledPass(engagement_order(tuple(floor)), "ok", None)


async def pass_inputs(world: World, *, quote: bool = True,
                      as_of: datetime | None = None, asked_about: Any = None) -> tuple[Any, Any]:
    """The owed turn's message through the real assembler and anchor read; its context and the
    pass input. Without `quote`, the same message answering nothing; with `as_of`, a replay."""
    async with world.engine.connect() as conn:
        payload = (await conn.execute(sa.select(BRIDGE_WORK.c.payload).order_by(
            BRIDGE_WORK.c.id.desc()).limit(1))).scalar_one()
    message = message_from_dict(payload["message"])
    if not quote:
        message = replace(message, quote=None)
    access = world.access()
    assembler = TranscriptInjection(
        record_store=world.record_store(), persons=world.persons, metrics=Metrics(),
        context_window=world.cfg.store.context_window,
        prompt_window=world.cfg.store.effective_prompt_window, policy=world.policy,
        access=access, portal_lines=SqlTranscriptHistory(world.engine), asked_about=asked_about,
        as_of=None if as_of is None else lambda: as_of, zone=HONG_KONG)
    ctx = await assembler.assemble(request=EngagementRequest(
        message=message, decision=EngageDecision(engage=True, reason="portal"), tag_id="t-1"))
    capture = _Capture()
    lineage = LineagePolicy.from_policy(world.policy, access=access)
    graph = EngagementGraph(access, memory_wire.message_graph_ids(world.engine, access, lineage,
                                                                  zone=HONG_KONG),
                            capture)
    now = datetime.now(UTC)
    floor = engagement_floor(ctx, display_name="Nora", tagger_name="", context_window=40,
                             now=now, catalogue="")
    await graph.prompt("called", ctx, floor=floor, unit=UNIT, display_name="Nora", now=now,
                       header=TAG_HEADER, row_id=payload["message_row_id"])
    return ctx, capture.data


async def graph_id(world: World, row_id: int) -> str:
    async with world.engine.connect() as conn:
        found = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == row_id))
    assert found
    return str(found)


# --- done when 1 -------------------------------------------------------------


async def test_a_message_answering_her_line_quotes_it_with_author_and_time_and_reads_back(
    world, door,
):
    hers = await her_line(world)

    status, body = await door.send(message_id=str(hers))
    prompt = await turn(world)

    assert status == 200 and body["outcome"] == "complete", body
    assert set(body["payload"]) == {"id", "kind", "subject", "outcome", "recorded_at"}
    quoted = _quoted(prompt)
    assert quoted.startswith('<quoted_message author="nora" at="') and SAID in quoted
    assert "<part_they_picked>" not in quoted
    mine, = [m for m in await door.lines() if m["author"] == "person"]
    assert mine["reply_to"] == {"message_id": str(hers), "part": None}
    assert all(m["reply_to"] is None for m in await door.lines() if m["author"] == "nora")


async def test_a_quoted_line_of_a_call_says_how_it_was_said(world, door):
    hers = await her_line(world)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == hers).values(
            raw_json=json.dumps(spoken_envelope("generated", 1, camera=True))))

    await door.send(message_id=str(hers))

    assert f"[live call, camera on] {SAID}" in _quoted(await turn(world))


# --- done when 2 -------------------------------------------------------------


async def test_a_part_her_line_says_is_shown_apart_from_the_whole(world, door):
    hers = await her_line(world)

    _, body = await door.send(message_id=str(hers), part=PART)
    prompt = await turn(world)

    quoted = _quoted(prompt)
    assert _apart(PART, SAID) in quoted
    raw = json.loads((await asked_line(world, body["payload"]["subject"]))["raw_json"])
    assert raw["reply_to"] == {"row_id": hers, "part": PART}
    mine, = [m for m in await door.lines() if m["author"] == "person"]
    assert mine["reply_to"] == {"message_id": str(hers), "part": PART}


async def test_a_picked_file_link_is_its_handle_in_the_prompt_as_in_the_whole(world, door):
    link = "https://docs.google.com/document/d/1FixtureFixtureFixtureFixtureFixtureFixture/edit"
    hers = await her_line(world, f"Fixture see {link} first")

    await door.send(message_id=str(hers), part=link)
    quoted = _quoted(await turn(world))

    handle = escape(render_file_links(link))
    assert link not in quoted and handle != link
    assert _apart(handle, f"Fixture see {handle} first") in quoted


async def test_a_part_her_line_does_not_say_is_dropped_and_the_message_is_taken(world, door):
    hers = await her_line(world)
    unsaid = "Fixture words she never wrote"

    status, body = await door.send(message_id=str(hers), part=unsaid)
    prompt = await turn(world)

    assert status == 200 and body["outcome"] == "complete"
    raw = json.loads((await asked_line(world, body["payload"]["subject"]))["raw_json"])
    assert raw["reply_to"] == {"row_id": hers, "part": None} and unsaid not in json.dumps(raw)
    assert unsaid not in prompt and "<part_they_picked>" not in prompt and SAID in _quoted(prompt)
    mine, = [m for m in await door.lines() if m["author"] == "person"]
    assert mine["reply_to"] == {"message_id": str(hers), "part": None}


# --- done when 3 and 4 -------------------------------------------------------


@pytest.mark.parametrize("case", ["older than the window", "two in one millisecond",
                                  "said under a former id"])
async def test_the_line_is_quoted_and_anchors_the_pass_whatever_its_place(world, door, case):
    if case == "said under a former id":
        hers = await her_line(world, room=FORMER)  # held by the id Ada had then
    else:
        if case == "two in one millisecond":
            await her_line(world, "Fixture the first line of that millisecond")
        hers = await her_line(world)
    for n in range(1, 26):  # newer lines, past the prompt's window
        await her_line(world, f"Fixture later line {n}", at_ms=MS + n)

    await door.send(message_id=str(hers))
    prompt = await turn(world)
    ctx, data = await pass_inputs(world)
    plain, _ = await pass_inputs(world, quote=False)

    assert SAID in _quoted(prompt) and "the first line of that" not in _quoted(prompt)
    assert ctx.quoted is not None and ctx.quoted.id == hers
    assert "reply_to_number" not in prompt
    assert [r.id for r in ctx.transcript] == [r.id for r in plain.transcript]
    assert hers not in {r.id for r in ctx.transcript}
    if case != "said under a former id":  # the portal room's audience admits no former id's line
        assert data.quotes == await graph_id(world, hers)


async def test_a_line_in_the_window_is_pointed_at_by_its_own_number(world, door):
    await her_line(world, "Fixture the first line of that millisecond")
    hers = await her_line(world)

    await door.send(message_id=str(hers))
    prompt = await turn(world)

    tag = prompt[prompt.index("<message_to_consider "):]
    assert 'reply_to_number="2"' in tag[:tag.index(">")]


async def test_a_replay_quotes_the_line_as_it_was_when_the_turn_ran(world, door):
    hers = await her_line(world)
    await door.send(message_id=str(hers))
    then = datetime.now(UTC)
    await asyncio.sleep(0.01)
    await world.record_store().append_edit(message_id=hers, message=NormalizedMessage(
        PORTAL, PERSON, "dm", "fixture-nora", None, int(datetime.now(UTC).timestamp() * 1000),
        "Fixture the ferry is cancelled", {}))

    replayed, _ = await pass_inputs(world, as_of=then)
    today, _ = await pass_inputs(world)

    assert replayed.quoted.body == SAID
    assert today.quoted.body == "Fixture the ferry is cancelled"


async def test_the_prompt_masks_the_line_as_the_person_sees_it(world, door):
    hers = await her_line(world, "Fixture meet at 22.3193, 114.1694 tonight")
    shown, = [m for m in await door.lines() if m["author"] == "nora"]

    await door.send(message_id=str(hers), part=shown["text"])
    quoted = _quoted(await turn(world))

    assert "114.1694" not in quoted and quoted.count(shown["text"]) == 2


# --- done when 5 -------------------------------------------------------------


def _timeless(answer: Any) -> Any:
    """An answer without the instants it was given at and its request's trace."""
    if isinstance(answer, dict):
        own = ("observed_at", "when", "trace")
        return {k: _timeless(v) for k, v in answer.items() if k not in own}
    return [_timeless(v) for v in answer] if isinstance(answer, list) else answer


async def _rejected_id(world: World, door: Door, case: str) -> str:
    if case == "her own line":
        _, sent = await door.send("Fixture a line of Ada's")
        await turn(world)
        return str(sent["payload"]["subject"])
    places = {"Ben's room": {"room": OTHER},
              "an account": {"room": "fixture-account", "platform": "signal", "owner": PERSON},
              "a group": {"room": GROUP, "platform": "signal", "kind": "group"},
              "unsent": {"status": DeliveryStatus.PENDING},
              "screened": {"body": "Fixture Screened words"}}
    if case in places:
        return str(await her_line(world, **places[case]))
    if case == "hidden":
        hers = await her_line(world)
        await hide(world, hers)
        return str(hers)
    return {"absent": str(FIRST_ROW + 900), "no number": "fixture",
            "over any row id": str(2**31), "over 64 bits": str(2**63)}[case]


@pytest.mark.parametrize("case", [
    "her own line", "Ben's room", "an account", "a group", "hidden", "screened", "unsent",
    "absent", "no number", "over any row id", "over 64 bits"])
async def test_a_reference_that_is_not_her_shown_line_in_the_room_is_rejected_alike(
    world, door, case,
):
    target = await _rejected_id(world, door, case)
    before = await counts(world)

    status, body = await door.send(message_id=target, part=PART)

    assert status == 200 and (body["outcome"], body["payload"]) == ("rejected", None)
    absent = (await door.send(message_id=str(FIRST_ROW + 999)))[1]
    assert _timeless(body) == _timeless(absent)
    assert await counts(world) == before


@pytest.mark.parametrize("reply", [{"part": "   "}, {"part": "\U0001f600" * 4001},
                                   {"part": "a\x00b"}, {"message_id": "1" * 21},
                                   {"part": "x", "author": "nora"}])
async def test_a_blank_or_oversized_part_or_an_unknown_field_is_a_bad_request(
    world, door, reply,
):
    before = await counts(world)

    status, _ = await door.send(**{"message_id": "7340001", **reply})

    assert status == 400 and await counts(world) == before


async def test_a_full_text_with_a_full_part_of_four_byte_characters_passes(world, door):
    full = "\U0001f600" * 4000
    hers = await her_line(world, full)

    status, body = await door.send(full, message_id=str(hers), part=full)

    assert status == 200 and body["outcome"] == "complete", body
    mine, = [m for m in await door.lines() if m["author"] == "person"]
    assert mine["reply_to"] == {"message_id": str(hers), "part": full}


# --- done when 6 -------------------------------------------------------------


async def test_a_line_hidden_before_the_turn_is_unavailable_and_names_nothing(world, door):
    hers = await her_line(world)
    await door.send(message_id=str(hers), part=PART)

    await hide(world, hers)
    prompt = await turn(world)

    assert _quoted(prompt).startswith('<quoted_message status="unavailable"')
    assert _quoted(prompt).endswith("/>") and SAID not in prompt and str(hers) not in prompt
    mine, = [m for m in await door.lines() if m["author"] == "person"]
    assert mine["reply_to"] == {"message_id": str(hers), "part": None}


async def test_a_line_that_no_longer_says_the_part_keeps_the_line_and_loses_the_part(
    world, door,
):
    hers = await her_line(world)
    await door.send(message_id=str(hers), part=PART)
    changed = "Fixture the ferry is cancelled"

    await world.record_store().append_edit(message_id=hers, message=NormalizedMessage(
        PORTAL, PERSON, "dm", "fixture-nora", None, MS + 5, changed, {}))
    prompt = await turn(world)

    assert changed in _quoted(prompt) and "<part_they_picked>" not in prompt
    mine, = [m for m in await door.lines() if m["author"] == "person"]
    assert mine["reply_to"] == {"message_id": str(hers), "part": None}


# --- done when 7 -------------------------------------------------------------


async def test_the_same_operation_again_is_the_same_record_also_after_its_line_was_hidden(
    world, door,
):
    hers = await her_line(world)
    dropped, kept = str(uuid4()), str(uuid4())
    first = await door.send(op_id=dropped, message_id=str(hers), part="Fixture never said")
    second = await door.send(op_id=kept, message_id=str(hers), part=PART)
    after = await counts(world)

    await hide(world, hers)
    again = [await door.send(op_id=dropped, message_id=str(hers), part="Fixture never said"),
             await door.send(op_id=kept, message_id=str(hers), part=PART)]

    assert [a[1]["payload"] for a in again] == [first[1]["payload"], second[1]["payload"]]
    assert await counts(world) == after == (3, 2)


@pytest.mark.parametrize("other", [{"message_id": str(FIRST_ROW + 900)},
                                   {"part": "Fixture another unsaid part"}, None])
async def test_the_same_operation_with_another_reference_or_none_is_rejected(
    world, door, other,
):
    hers = await her_line(world)
    op_id = str(uuid4())
    await door.send(op_id=op_id, message_id=str(hers), part="Fixture never said")
    after = await counts(world)

    reply = None if other is None else {"message_id": str(hers), "part": None, **other}
    status, body = await door.send(op_id=op_id, **(reply or {}))

    assert status == 200 and (body["outcome"], body["payload"]) == ("rejected", None)
    assert await counts(world) == after


async def test_a_line_recorded_before_digests_compares_its_text_and_takes_no_reference(
    world, door,
):
    hers = await her_line(world)
    op_id = str(uuid4())
    world.operations.append(op_id)
    await owe_on(world.record_store(), world.bridge, "Fixture before", person=PERSON,
                 at_ms=MS + 1, operation=op_id, unit=UNIT)
    after = await counts(world)

    same = await door.send("Fixture before", op_id=op_id)
    replying = await door.send("Fixture before", op_id=op_id, message_id=str(hers))

    assert same[1]["outcome"] == "complete" and replying[1]["outcome"] == "rejected"
    assert await counts(world) == after


# --- done when 9: a read that fails ------------------------------------------


async def test_a_read_that_fails_is_unavailable_and_names_nothing(world, door):
    hers = await her_line(world)
    await door.send(message_id=str(hers), part=PART)

    door.transcript.down = True
    status, body = await door.send(message_id=str(hers))
    resp = await door.client.get("/v1/graph/messages?room=portal",
                                 headers={"Authorization": f"Bearer {TOKENS[PERSON]}"})
    nora = process(world, Echo(), lines=door.transcript)
    try:
        await nora.run_next()
    finally:
        await nora.close()

    assert status == 503 and body["outcome"] == "unavailable"
    assert resp.status == 503
    assert _quoted(nora.model.shown[0]["prompt"]).startswith(
        '<quoted_message status="unavailable"')

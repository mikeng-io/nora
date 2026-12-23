"""Integration tests: `nora public-door` beside a running Nora, sharing only the database and Ory.
The door records; Nora sends and answers. Generated placeholders throughout."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import OTP_ATTEMPT, OTP_CHALLENGE, OTP_CLAIM
from tests.integration.door_beside_nora_world import (
    ROOMS,
    UNIT,
    Beside,
    Person,
    Signal,
    answers_on_signal,
    seed_person,
    set_secrets,
    until,
    write_config,
)
from tests.integration.portal_world import Echo
from tests.integration.public_door_world import ory

pytestmark = pytest.mark.integration

__all__ = ["ory"]

#: Both units hold rooms and neither is primary, so the policy makes no portal room.
NO_PRIMARY_UNIT = f"""default = "deny"
[units.{UNIT}]
workspace = "default"
[units.friends]
workspace = "default"
{ROOMS}"""


@pytest.fixture
async def beside(
    example_config_path: Path, tmp_path: Path, ory: Any, aiohttp_server: Any,
    monkeypatch: pytest.MonkeyPatch, clean_pg_url: str,
) -> Callable[..., Beside]:
    """Write the one configuration file, changed as asked, for both processes to start from."""
    signal = Signal()
    server = await aiohttp_server(signal.app())
    set_secrets(monkeypatch)

    def _written(**changes: Any) -> Beside:
        config = write_config(example_config_path, tmp_path, ory,
                              str(server.make_url("")).rstrip("/"), **changes)
        return Beside(config, signal, clean_pg_url)

    return _written


async def _answered_once(world: Beside, text: str) -> None:
    """The person's line, her one line answering it and the one turn it was owed, ended; the
    door's line is held and placed in the graph as hers is."""
    lines, turns = await world.portal_rows()
    assert [line["body"] for line in lines] == [text, f"reply-to-{text}"]
    assert [turn["state"] for turn in turns] == ["done"]
    placed = {tuple(row[name] for name in (
        "unit", "origin_room", "direct_owner", "state", "rev_config", "rev_policy"))
        for row in lines}
    assert len(placed) == 1 and all(next(iter(placed)))


async def test_a_person_signs_in_at_the_door_and_is_answered_there_by_nora(
    beside: Any, ory: Any,
) -> None:
    world, thinking = beside(), asyncio.Event()
    async with world.nora(Echo(hold=thinking)) as nora, world.door() as door:
        person = await seed_person(nora.app.deps.managed_services, ory.kratos_admin)
        token = await world.sign_in(door, person)

        async with door.changes(token) as told:
            status, sent = await door.say(token, "Fixture?")
            assert (status, sent["outcome"]) == (200, "complete")
            await told("messages")  # the person's own line
            thinking.set()
            await told("messages")  # hers, written after the first notice came

        await world.answered(door, token)
        said = [(m["said_by"], m["text"]) for m in await door.portal(token)]
        assert said == [("person", "Fixture?"), ("nora", "reply-to-Fixture?")]
        assert nora.model.invocations == 1
    await _answered_once(world, "Fixture?")


@pytest.mark.parametrize("stops", ["the door", "nora"])
async def test_a_message_is_answered_once_though_one_of_them_stops_once_it_is_recorded(
    beside: Any, ory: Any, stops: str,
) -> None:
    world, operation = beside(), str(uuid.uuid4())
    async with world.nora(Echo(hold=asyncio.Event())) as nora, world.door() as door:
        person = await seed_person(nora.app.deps.managed_services, ory.kratos_admin)
        token = await world.sign_in(door, person)
        if stops == "nora":  # with the turn claimed and nothing said
            status, first = await door.say(token, "Fixture?", operation=operation)
            await nora.model.entered.wait()
            assert await door.answer(token) == "working"
    if stops == "the door":  # with no Nora to have claimed it
        async with world.door() as door:
            status, first = await door.say(token, "Fixture?", operation=operation)
    assert (status, first["outcome"]) == (200, "complete")

    async with world.door() as door:
        assert await door.answer(token) == "waiting"  # what is told while she is stopped
        async with world.nora() as nora:
            await world.answered(door, token)
            # Sent again by a client that never saw the answer, it is the same message.
            status, again = await door.say(token, "Fixture?", operation=operation)
            assert (status, again["payload"]) == (200, first["payload"])
            assert await nora.app.deps.bridge_runtime.runner._claim_next(
                frozenset({"turn"})) is None
            assert nora.model.invocations == 1
    await _answered_once(world, "Fixture?")


async def test_where_the_policy_makes_no_portal_room_a_message_is_unavailable_and_unwritten(
    beside: Any, ory: Any,
) -> None:
    world = beside(policy=NO_PRIMARY_UNIT)
    async with world.nora() as nora, world.door() as door:
        person = await seed_person(nora.app.deps.managed_services, ory.kratos_admin)
        token = await world.sign_in(door, person)
        status, answer = await door.say(token, "Fixture?")
    assert (status, answer["outcome"]) == (503, "unavailable")
    assert await world.portal_rows() == ([], [])


async def _door_person(door: Any, ory: Any) -> Person:
    """A person seeded through the door's own identity services, with no Nora running."""
    return await seed_person(door.process.parts.shared.managed, ory.kratos_admin)


async def test_with_codes_off_both_sign_in_steps_are_unavailable_and_write_nothing(
    beside: Any, ory: Any,
) -> None:
    world = beside(otp={"enabled": False})  # its secret is still set
    async with world.door() as door:
        person = await _door_person(door, ory)
        asked, _ = await door.ask_code(person.signal_uuid)
        redeemed, token = await door.redeem(str(uuid.uuid4()), "123456")
    assert (asked, redeemed, token) == (503, 503, "")
    for table in (OTP_CHALLENGE, OTP_CLAIM, OTP_ATTEMPT):
        assert await world.rows(table) == []


class _Kept(logging.Handler):
    """Every record any logger makes, formatted with its fields and its exception."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.said: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.said.append(f"{logging.Formatter().format(record)} {record.__dict__}")


async def test_the_door_makes_no_code_and_the_one_nora_sends_is_in_no_row_log_span_or_answer(
    beside: Any, ory: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    world, kept, root = beside(), _Kept(), logging.getLogger()
    level = root.level
    try:
        async with world.door() as door:
            root.addHandler(kept)
            root.setLevel(logging.DEBUG)
            person = await _door_person(door, ory)
            status, asked = await door.ask_code(person.signal_uuid)
            assert status == 202

            async def _recorded() -> bool:
                return bool(await world.rows(OTP_CHALLENGE))

            await until(_recorded)
            # The door recorded the request; no code exists until a Nora makes it.
            assert [row["code_hash"] for row in await world.rows(OTP_CHALLENGE)] == [None]
            assert await world.rows(OTP_CLAIM) == [] and world.signal.sends == []

            async with world.nora():
                root.addHandler(kept)  # her start sets the process's logging up again
                root.setLevel(logging.DEBUG)

                async def _sent() -> bool:
                    return bool(world.signal.said("sign-in code"))

                await until(_sent)
                text, = world.signal.said("sign-in code")
                code = text.split()[0]
                wrong, _ = await door.redeem(
                    asked["challenge_id"], f"{(int(code) + 1) % 10**6:06d}")
                status, token = await door.redeem(asked["challenge_id"], code)
                assert (wrong, status) == (401, 200) and token
            rows = await world.every_row()
    finally:
        root.removeHandler(kept)
        root.setLevel(level)

    # The code itself, and not the same digits inside a hash, an id or a time.
    shown = re.compile(rf"(?<![\w.]){code}(?!\w)")
    assert shown.search(text)
    spans = [f"{span.name} {span.attributes} {[(e.name, e.attributes) for e in span.events]}"
             for span in exporter.get_finished_spans()]
    provider.shutdown()
    for held in (rows, kept.said, spans, door.answers):
        assert held and [entry for entry in held if shown.search(entry)] == []


async def test_known_unknown_and_capped_accounts_are_answered_alike_before_they_are_looked_up(
    beside: Any, ory: Any,
) -> None:
    world = beside(otp={"max_per_hour": 1}, statement_timeout_seconds=60)
    async with world.door() as door:
        known, capped = await _door_person(door, ory), await _door_person(door, ory)
        metrics = door.process.parts.shared.metrics

        def _outcomes() -> dict[str, int]:
            return {o: int(metrics.get("nora_otp_requests_total", platform="signal", outcome=o))
                    for o in ("recorded", "unknown", "rate_limited", "unavailable")}

        async def _capped() -> bool:
            return _outcomes()["recorded"] == 1

        await door.ask_code(capped.signal_uuid)
        await until(_capped)

        engine = create_sql_engine(world.database_url)
        answers = []
        try:
            async with engine.connect() as writer:
                await writer.execute(sa.text(
                    "LOCK TABLE managed_identifier IN ACCESS EXCLUSIVE MODE"))
                for account in (known.signal_uuid, str(uuid.uuid4()), capped.signal_uuid):
                    status, body, resp = await door.call(
                        "POST", "/v1/sign-in/code",
                        json={"platform": "signal", "account": account})
                    headers = {k: v for k, v in resp.headers.items() if k != "Date"}
                    answers.append((status, headers, set(body), len(body["challenge_id"])))
                # Each was answered while no account could be looked up.
                assert _outcomes() == {
                    "recorded": 1, "unknown": 0, "rate_limited": 0, "unavailable": 0}
        finally:
            await engine.dispose()

        async def _told_apart() -> bool:
            return _outcomes() == {
                "recorded": 2, "unknown": 1, "rate_limited": 1, "unavailable": 0}

        await until(_told_apart)
    assert answers[0][0] == 202
    assert answers[1:] == [answers[0]] * 2
    assert len(await world.rows(OTP_CHALLENGE)) == 2


async def test_a_flooded_door_and_a_stopped_one_change_nothing_for_a_turn_on_signal(
    beside: Any, ory: Any,
) -> None:
    world = beside(statement_timeout_seconds=60)
    engine = create_sql_engine(world.database_url)
    try:
        async with world.nora() as nora:
            async with world.door() as door, engine.connect() as watch:
                person = await seed_person(nora.app.deps.managed_services, ory.kratos_admin)
                _, asked = await door.ask_code(person.signal_uuid)

                async def _claimed() -> bool:
                    return bool(await world.rows(OTP_CLAIM))

                await until(_claimed)
                most = int(await watch.scalar(sa.text("SHOW max_connections")))
                async with engine.connect() as writer:
                    # Everyone who is not signed in may redeem, and each redeem waits here.
                    await writer.execute(sa.select(OTP_CHALLENGE.c.challenge_id).with_for_update())
                    flood = [asyncio.ensure_future(door.redeem(asked["challenge_id"], f"{n:06d}"))
                             for n in range(most + 20)]

                    async def _full() -> bool:
                        await watch.rollback()  # the activity view is read once per transaction
                        waiting = await watch.scalar(sa.text(
                            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                            "AND application_name = 'nora_public_door'"))
                        return bool(waiting >= door.process.settings.pool_size)

                    await until(_full)
                    await answers_on_signal(world, nora, person, "nora fixture flooded")
                    assert not any(redeem.done() for redeem in flood)
                assert {status for status, _ in await asyncio.gather(*flood)} == {401}
            await answers_on_signal(world, nora, person, "nora fixture stopped")
    finally:
        await engine.dispose()

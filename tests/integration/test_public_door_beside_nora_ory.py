"""Integration tests: `nora public-door` beside a running Nora, sharing only the database and Ory.
The door records; Nora sends and answers. Generated placeholders throughout."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import sys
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
from nora.infra.sql.schema import (
    BRIDGE_WORK,
    MEDIA_OBJECTS,
    OTP_ATTEMPT,
    OTP_CHALLENGE,
    OTP_CLAIM,
    ROOM_HOLD,
)
from tests.conftest import RUSTFS_TEST_PASSWORD, RUSTFS_TEST_USER
from tests.integration.door_beside_nora_world import (
    ROOMS,
    ROOT,
    UNIT,
    Beside,
    Person,
    Signal,
    seed_person,
    set_secrets,
    until,
    write_config,
)
from tests.integration.portal_world import Echo
from tests.integration.public_door_world import ory
from tests.integration.test_portal_files import CAMERA, photo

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
    """The line and her one answer, placed alike in the graph, and the one turn, ended."""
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
        said = [(m["author"], m["text"]) for m in await door.portal(token)]
        assert said == [("person", "Fixture?"), ("nora", "reply-to-Fixture?")]
        assert nora.model.invocations == 1
    await _answered_once(world, "Fixture?")


async def test_a_picture_goes_from_the_door_to_nora_through_the_one_store(
    beside: Any, ory: Any, rustfs_container: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in {"MEDIA_ENCRYPTION_KEY": base64.b64encode(bytes(range(32))).decode(),
                        "RUSTFS_KEY_TEST": RUSTFS_TEST_USER,
                        "RUSTFS_SECRET_TEST": RUSTFS_TEST_PASSWORD}.items():
        monkeypatch.setenv(name, value)
    world = beside(rustfs={
        "enabled": True, "bucket": f"beside-{uuid.uuid4().hex[:8]}",
        "endpoint": f"http://{rustfs_container.get_container_host_ip()}:"
                    f"{rustfs_container.get_exposed_port(9000)}",
        "access_key_env": "RUSTFS_KEY_TEST", "secret_key_env": "RUSTFS_SECRET_TEST"})
    data = photo()
    sha256, key = hashlib.sha256(data), str(uuid.uuid4())
    async with world.nora() as nora, world.door() as door:
        person = await seed_person(nora.app.deps.managed_services, ory.kratos_admin)
        token = await world.sign_in(door, person)
        async with door.http.put(f"{door.base}/v1/files/blobs/{key}", data=data, headers={
                "Authorization": f"Bearer {token}",
                "Content-Digest": f"sha-256=:{base64.b64encode(sha256.digest()).decode()}:",
        }) as resp:
            assert resp.status == 200, await resp.text()
        status, sent = await door.say(
            token, "Fixture look", attachments=[{"key": key, "name": "fixture.jpg"}])
        assert (status, sent["outcome"]) == (200, "complete"), sent
        await world.answered(door, token)
        [(copy, source)] = [
            (row["sha256"], row["source"]) for row in await world.rows(MEDIA_OBJECTS)]
        assert f"[image {copy[:6]}" in nora.model.shown[0]["prompt"]
        hers = await nora.app.deps.blobs.get(key=copy)
        [shown] = (await door.portal(token))[0]["attachments"]
        async with door.http.get(f"{door.base}/v1/files/blobs/{shown['blob']['key']}", headers={
                "Authorization": f"Bearer {token}"}) as resp:
            assert (resp.status, await resp.read()) == (200, data)
        assert CAMERA in data and hers and CAMERA not in hers
        assert source == "inbound" and copy != sha256.hexdigest()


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
    """Every record any logger makes: its line, its exception and the fields it was given. A
    record's own numbers, such as its time and thread, may hold any six digits."""

    _OWN = frozenset(logging.makeLogRecord({}).__dict__)

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.said: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.said.append(f"{logging.Formatter().format(record)} {record.args} "
                         f"{ {k: v for k, v in record.__dict__.items() if k not in self._OWN} }")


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


async def test_a_nora_killed_between_her_line_and_her_turns_end_answers_once(
    beside: Any, ory: Any, tmp_path: Path,
) -> None:
    world, mark = beside(), tmp_path / "mark"
    async with world.door() as door:
        async with world.nora() as nora:
            person = await seed_person(nora.app.deps.managed_services, ory.kratos_admin)
            token = await world.sign_in(door, person)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "tests.integration.nora_until_killed", world.config, mark,
            cwd=ROOT)
        try:
            assert (await door.say(token, "Fixture?"))[0] == 200

            async def _stopped() -> bool:
                assert process.returncode is None, "she ended before she was killed"
                return mark.exists()

            await until(_stopped)
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()
        # Nothing told of her end, so the answer reads as being made until the lease is over;
        # her hold on the room ends the same way.
        assert await door.answer(token) == "working"
        engine = create_sql_engine(world.database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(sa.update(BRIDGE_WORK).values(leased_until=sa.func.now()))
                held = await conn.execute(sa.update(ROOM_HOLD).values(held_until=sa.func.now()))
                assert held.rowcount == 1, "she was killed holding the room"
        finally:
            await engine.dispose()
        async with world.nora():
            await world.answered(door, token)
    await _answered_once(world, "Fixture?")

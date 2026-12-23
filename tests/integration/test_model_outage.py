"""Her model stops answering, and everyone signed in is told so (nora-work#117): the real worker,
pipeline, runner and client against a gateway that fails, over what is recorded in Postgres."""

from __future__ import annotations

import dataclasses
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp import web

from nora.agent import factory
from nora.app.agent_runner import LiveAgentRunner
from nora.app.source_health import AdapterHealthRecorder, record_model
from nora.domain.model_answers import ModelAnswers
from nora.domain.source_health import STATUS_SCOPE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.obs.metrics import Metrics
from tests.infra.test_recorded_health_door import HEALTH
from tests.infra.test_recorded_health_door import door as door
from tests.integration.portal_world import OTHER, PERSON, due, owe, portal_lines, process, turn_row
from tests.integration.test_portal_turn import MS
from tests.integration.test_portal_turn import world as world

pytestmark = pytest.mark.integration

MODEL, ERROR = "generated-model", "generated gateway error"


def _chunk(delta: dict[str, Any], finish: str | None = None) -> bytes:
    return b"data: " + json.dumps({
        "id": "generated", "object": "chat.completion.chunk", "created": 1, "model": MODEL,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }).encode() + b"\n\n"


class Nora:
    """Her process, `behind` seconds before the door's clock."""

    def __init__(self, world: Any, door: Any, engine: Any) -> None:
        self.behind, self.answering, self.asked = 0.0, True, 0
        self._world, self._door, self._engine = world, door, engine
        self.answers = ModelAnswers(self.clock)
        self._recorder = AdapterHealthRecorder(
            log=SqlSourceHealthLog(engine), metrics=Metrics(), clock=self.clock)
        self.process: Any = None
        self._said = 0

    def clock(self) -> float:
        return time.time() - self.behind

    async def respond(self, request: web.Request) -> web.StreamResponse:
        """The gateway: `message_send`, then a closing word; or 503 to everything."""
        self.asked += 1
        body = await request.json()
        if not self.answering:
            return web.json_response({"error": {"message": ERROR}}, status=503)
        response = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await response.prepare(request)
        if body["messages"][-1]["role"] == "tool":
            await response.write(_chunk({"role": "assistant", "content": "done"}))
            await response.write(_chunk({}, "stop"))
        else:
            await response.write(_chunk({"role": "assistant", "tool_calls": [{
                "index": 0, "id": "call-1", "type": "function", "function": {
                    "name": "message_send", "arguments": '{"text": "generated reply"}'}}]}))
            await response.write(_chunk({}, "tool_calls"))
        await response.write(b"data: [DONE]\n\n")
        return response

    async def writes(self, person: str = PERSON) -> int:
        self._said += 1
        return await owe(self._world, f"Fixture {self._said}", person=person, at_ms=MS + self._said)

    async def tries(self, *owed: int) -> str:
        """She works once on whichever of these turns is first; the state that leaves it in."""
        for turn in owed:
            await due(self._world, turn)
        worked = (await self.process.run_next()).id
        assert worked in owed
        return str((await turn_row(self._world, worked))["state"])

    async def records(self) -> None:
        await record_model(self.answers, self._recorder)

    async def page(self) -> dict[str, dict[str, Any]]:
        """What everyone signed in is told, her work and platform being well."""
        await self._door.write("messages", STATUS_SCOPE, "up", 0)
        await self._door.write("signal", "", "up", 0)
        status, body = await self._door.get(HEALTH, "viewer")
        assert status == 200
        assert [word for word in (ERROR, MODEL, PERSON, OTHER) if word in body] == []
        return {item["id"]: item for item in json.loads(body)["payload"]["items"]}

    async def rows(self) -> list[Any]:
        async with self._engine.connect() as conn:
            return list(await conn.execute(sa.select(SOURCE_HEALTH).where(
                SOURCE_HEALTH.c.source == "model").order_by(SOURCE_HEALTH.c.id)))


@pytest.fixture
async def nora(world: Any, door: Any, clean_pg_url: str, aiohttp_server: Any,
               ) -> AsyncIterator[Nora]:
    engine = create_sql_engine(clean_pg_url)
    made = Nora(world, door, engine)
    app = web.Application()
    app.router.add_post("/v1/chat/completions", made.respond)
    gateway = await aiohttp_server(app)
    client = factory.connect(
        address=str(gateway.make_url("/v1")), api_key="generated", timeout_seconds=30)
    # The fixture's direct tool is a name only; the real loop would try to load it.
    world.policy = dataclasses.replace(world.policy, _direct_tools=frozenset())
    made.process = process(world, LiveAgentRunner(
        models=factory.ModelSource(client=client, spec=factory.ModelSpec(
            model=MODEL, max_tokens=100, temperature=0)),
        retry=factory.build_retry_policy(timeout_seconds=30), answers=made.answers))
    try:
        yield made
    finally:
        await made.process.close()
        await client.close()
        await engine.dispose()


async def test_a_model_that_fails_for_every_message_is_told_until_its_first_answer(nora, world):
    nora.behind = 240
    assert await nora.tries(await nora.writes()) == "done"
    await nora.records()
    assert (await nora.page())["model"]["state"] == "ok"

    nora.answering, began = False, nora.clock()
    owed = [await nora.writes(person) for person in (PERSON, OTHER)]
    for _ in range(4):
        assert await nora.tries(*owed) == "retryable_failure"
    nora.behind = 0
    await nora.records()
    told = await nora.page()
    assert {part: item["state"] for part, item in told.items() if item["state"] != "ok"} == {
        "model": "unavailable", "positions": "unknown"}
    assert told["model"]["reason"] is None and told["model"]["since"].endswith(":00Z"), told
    (down,) = [row for row in await nora.rows() if row.outcome == "down"]
    assert 0 <= down.at_ms / 1000 - began < 60 + 30

    nora.answering, asked = True, nora.asked
    assert await nora.tries(*owed) == "done"
    await nora.records()
    assert (await nora.page())["model"]["state"] == "ok", "at the first answer"
    assert nora.asked > asked and {row.detail for row in await nora.rows()} == {""}
    said = [line["body"] for who in (PERSON, OTHER) for line in await portal_lines(world, who)]
    assert said.count("generated reply") == 2, "the one before, and the first after"


async def test_one_failure_that_she_makes_good_herself_is_never_told(nora):
    nora.behind = 240
    assert await nora.tries(await nora.writes()) == "done"
    await nora.records()
    nora.answering, turn = False, await nora.writes()
    assert await nora.tries(turn) == "retryable_failure"
    for later in (239, 180, 62):  # she is asked again only after almost three minutes
        nora.behind = later
        await nora.records()
        assert (await nora.page())["model"]["state"] == "ok"
    nora.answering = True
    assert await nora.tries(turn) == "done"
    nora.behind = 0
    await nora.records()
    assert (await nora.page())["model"]["state"] == "ok"
    assert {row.outcome for row in await nora.rows()} == {"up"}


@pytest.mark.parametrize(("answering", "state"), [(True, "ok"), (False, "unavailable")])
async def test_a_quiet_hour_leaves_what_was_last_known_and_asks_nothing(nora, answering, state):
    nora.behind, nora.answering = 3_900, answering
    assert await nora.tries(await nora.writes()) == ("done" if answering else "retryable_failure")
    asked = nora.asked
    while nora.behind > 0:
        nora.behind -= 60
        await nora.records()
    told = (await nora.page())["model"]
    assert (told["state"], nora.asked) == (state, asked)
    assert len(await nora.rows()) >= 60


async def test_before_her_first_question_nobody_can_say(nora):
    await nora.records()
    told = (await nora.page())["model"]
    assert (told["state"], told["since"], await nora.rows()) == ("unknown", None, [])

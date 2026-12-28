"""Her model stops answering, and everyone signed in is told so (nora-work#117): the real worker,
pipeline, runner and client against a gateway that fails, over what is recorded in Postgres. She
and the door read one clock that only a test moves, so nothing depends on how long a step takes."""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp import web

from nora.agent import factory
from nora.app import status_api
from nora.app.agent_runner import LiveAgentRunner
from nora.app.source_health import AdapterHealthRecorder, record_model
from nora.domain.model_answers import PATIENCE_SECONDS, ModelAnswers
from nora.domain.source_health import STATUS_SCOPE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_WORK, SOURCE_HEALTH
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.obs.metrics import Metrics
from tests.fakes import FakeClock
from tests.infra.test_recorded_health_door import HEALTH
from tests.infra.test_recorded_health_door import door as door
from tests.integration.portal_world import OTHER, PERSON, due, owe, portal_lines, process, turn_row
from tests.integration.test_portal_turn import MS
from tests.integration.test_portal_turn import world as world

pytestmark = pytest.mark.integration

MODEL, ERROR = "generated-model", "generated gateway error"
START = 1_790_000_060.0


def _at(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _chunk(delta: dict[str, Any], finish: str | None = None) -> bytes:
    return b"data: " + json.dumps({
        "id": "generated", "object": "chat.completion.chunk", "created": 1, "model": MODEL,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }).encode() + b"\n\n"


class Nora:
    def __init__(self, world: Any, door: Any, engine: Any, clock: FakeClock) -> None:
        self.clock, self.answering, self.asked = clock, True, 0
        self._world, self._door, self._engine = world, door, engine
        self.refusal, self.key = 503, "first"
        self.answers = ModelAnswers(clock, key=lambda: self.key)
        self._recorder = AdapterHealthRecorder(
            log=SqlSourceHealthLog(engine), metrics=Metrics(), clock=clock)
        self.process: Any = None
        self.key: str | None
        self._said = 0

    async def respond(self, request: web.Request) -> web.StreamResponse:
        """The gateway: `message_send`, then a closing word; or `refusal` to everything."""
        self.asked += 1
        body = await request.json()
        if not self.answering:
            return web.json_response({"error": {"message": ERROR}}, status=self.refusal)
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

    async def records(self, seconds: int = 0) -> None:
        """A reading now, and one each ten seconds for so long."""
        await record_model(self.answers, self._recorder)
        for _ in range(seconds // 10):
            self.clock.advance(10)
            await record_model(self.answers, self._recorder)

    async def page(self) -> dict[str, dict[str, Any]]:
        """What everyone signed in is told, her work and platform being well."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH), [
                {"source": source, "scope": scope, "event": "poll", "outcome": "up", "detail": "",
                 "at_ms": int(self.clock() * 1000)}
                for source, scope in (("messages", STATUS_SCOPE), ("signal", ""))])
        status, body = await self._door.get(HEALTH, "viewer")
        assert status == 200
        assert [word for word in (ERROR, MODEL, PERSON, OTHER) if word in body] == []
        return {item["id"]: item for item in json.loads(body)["payload"]["items"]}

    async def model(self) -> dict[str, tuple[str, str | None]]:
        """How her model is and why, as a member and as a manager are told."""
        await self.records(60)  # a change is dated at the full minute after it
        told = {}
        for who, person in (("member", "viewer"), ("manager", "spaceadmin")):
            _, body = await self._door.get(HEALTH, person)
            told[who] = next((item["state"], item["reason"])
                             for item in json.loads(body)["payload"]["items"]
                             if item["id"] == "model")
        return told

    async def past(self) -> list[tuple[str, str]]:
        """The interruptions that whoever may manage is told of: the state and its beginning."""
        _, body = await self._door.get(f"{HEALTH}/model/interruptions", "spaceadmin")
        return [(item["state"], item["since"]) for item in json.loads(body)["payload"]["items"]]

    async def rows(self) -> list[Any]:
        async with self._engine.connect() as conn:
            return list(await conn.execute(sa.select(SOURCE_HEALTH).where(
                SOURCE_HEALTH.c.source == "model").order_by(SOURCE_HEALTH.c.id)))


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    """20 seconds into a minute. Asked for before `door`, whose route takes it as its own."""
    made = FakeClock(START)
    monkeypatch.setitem(status_api.recorded_health_route.__kwdefaults__, "clock",
                        lambda: datetime.fromtimestamp(made(), UTC))
    return made


@pytest.fixture
async def nora(world: Any, clock: FakeClock, door: Any, clean_pg_url: str, aiohttp_server: Any,
               ) -> AsyncIterator[Nora]:
    engine = create_sql_engine(clean_pg_url)
    made = Nora(world, door, engine, clock)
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
    assert await nora.tries(await nora.writes()) == "done"
    await nora.records()
    assert (await nora.page())["model"]["state"] == "ok"

    nora.answering, began = False, nora.clock()
    owed = [await nora.writes(person) for person in (PERSON, OTHER)]
    for _ in range(4):
        assert await nora.tries(*owed) == "retryable_failure"
    await nora.records(int(PATIENCE_SECONDS))
    told = await nora.page()
    assert {part: item["state"] for part, item in told.items() if item["state"] != "ok"} == {
        "model": "unavailable", "positions": "unknown"}
    assert (told["model"]["reason"], told["model"]["since"]) == (None, _at(began + 40))

    nora.answering, asked = True, nora.asked
    assert await nora.tries(*owed) == "done"
    await nora.records()
    assert (await nora.page())["model"]["state"] == "ok", "at the first answer"
    assert nora.asked > asked and {row.detail for row in await nora.rows()} == {""}
    said = [line["body"] for who in (PERSON, OTHER) for line in await portal_lines(world, who)]
    assert said.count("generated reply") == 2, "the one before, and the first after"


async def test_one_failure_that_she_makes_good_herself_is_never_told(nora):
    assert await nora.tries(await nora.writes()) == "done"
    await nora.records(50)
    nora.answering, turn = False, await nora.writes()
    assert await nora.tries(turn) == "retryable_failure"
    for _ in range(int(PATIENCE_SECONDS) // 10 - 1):
        await nora.records(10)
        assert (await nora.page())["model"]["state"] == "ok"
    nora.answering = True
    assert await nora.tries(turn) == "done"
    await nora.records(600)
    assert (await nora.page())["model"]["state"] == "ok"
    assert {row.outcome for row in await nora.rows()} == {"up"} and await nora.past() == []


async def test_a_turn_that_ran_on_after_its_first_failed_call_is_dated_after_what_is_saved(nora):
    """Else the page tells a time to the second, and the history an interruption that was none."""
    nora.answers.answered()
    await nora.records(120)
    failed_at = nora.clock()
    await nora.records(200)  # that she answers goes on being recorded while the turn runs
    nora.answers.failed(failed_at)
    saved = max(row.at_ms for row in await nora.rows()) / 1000
    for _ in range(12):  # two minutes at the most; what is told then is asserted below
        if (told := (await nora.page())["model"])["state"] != "ok":
            break
        await nora.records(10)
    first = _at(math.ceil(saved / 60) * 60)
    for _ in range(12):
        assert (told["state"], told["since"]) == ("unavailable", first)
        assert await nora.past() == [("unavailable", first)]
        await nora.records(10)
        told = (await nora.page())["model"]


async def test_an_answer_before_an_outage_could_be_dated_leaves_no_trace_of_it(nora):
    """Written ahead, it would come after the answer and stand against it."""
    nora.answers.answered()
    await nora.records(120)
    failed_at = nora.clock()
    await nora.records(190)
    nora.answers.failed(failed_at)
    await nora.records()
    assert nora.answers.known() == ("down", failed_at) and nora.clock() % 60 != 0
    nora.answers.answered()
    for _ in range(12):
        await nora.records(10)
        assert (await nora.page())["model"]["state"] == "ok"
    assert await nora.past() == []


@pytest.mark.parametrize(("answering", "state"), [(True, "ok"), (False, "unavailable")])
async def test_a_quiet_hour_leaves_what_was_last_known_and_asks_nothing(nora, answering, state):
    nora.answering = answering
    assert await nora.tries(await nora.writes()) == ("done" if answering else "retryable_failure")
    asked = nora.asked
    await nora.records(3_900)
    assert ((await nora.page())["model"]["state"], nora.asked) == (state, asked)
    assert len(await nora.rows()) >= 60


async def test_after_a_start_everybody_is_told_that_nothing_was_asked_until_a_call_fails(nora):
    started = nora.clock()
    await nora.records(1_200)
    told = (await nora.page())["model"]
    assert (told["state"], told["reason"], told["since"]) == ("unknown", "not_asked", _at(started))

    nora.answering, began = False, nora.clock()
    owed = await nora.writes()
    assert await nora.tries(owed) == "retryable_failure"
    await nora.records()
    told = (await nora.page())["model"]
    assert (told["state"], told["reason"]) == ("unknown", None)
    await nora.records(int(PATIENCE_SECONDS))
    assert (await nora.page())["model"]["state"] == "unavailable"
    assert await nora.past() == [
        ("unavailable", _at(began + 40)), ("unknown", _at(began)), ("unknown", _at(started))]

    nora.answering = True
    assert await nora.tries(owed) == "done"
    await nora.records()
    told = (await nora.page())["model"]
    assert (told["state"], told["reason"]) == ("ok", None)


async def test_without_a_model_everybody_is_told_so_from_the_start_on_and_nobody_need_write(nora):
    started = nora.clock()
    nora.answers = ModelAnswers(nora.clock, has_model=False)
    for _ in range(3):
        await nora.records()
        told = (await nora.page())["model"]
        assert (told["state"], told["reason"], told["since"]) == (
            "unavailable", "no_model", _at(started))
        await nora.records(600)


@pytest.mark.parametrize("refusal", [401, 402], ids=["wrong_key", "no_money"])
async def test_a_key_that_is_turned_away_is_told_to_managers_until_there_is_another(nora, refusal):
    nora.answering, nora.refusal = False, refusal
    owed = await nora.writes()
    assert await nora.tries(owed) == "retryable_failure"
    refused = {"member": ("unavailable", None), "manager": ("unavailable", "refused")}
    assert await nora.model() == refused
    await nora.records(3_600)
    assert await nora.model() == refused, "however long nobody asks"

    nora.key = "second"
    assert await nora.model() == dict.fromkeys(refused, ("unknown", "not_asked"))
    nora.answering = True
    assert await nora.tries(owed) == "done"
    assert await nora.model() == dict.fromkeys(refused, ("ok", None))


async def test_a_bare_403_is_the_key_only_when_a_second_message_meets_it_too(nora, world):
    nora.answering, nora.refusal = False, 403
    owed = await nora.writes()
    for _ in range(3):  # it is one message, however often it is tried
        assert await nora.tries(owed) == "retryable_failure"
    await nora.records(int(PATIENCE_SECONDS))
    down = ("unavailable", None)
    assert await nora.model() == {"member": down, "manager": down}
    async with world.engine.begin() as conn:  # the first waits while the second is tried
        await conn.execute(sa.update(BRIDGE_WORK).where(BRIDGE_WORK.c.id == owed).values(
            due_at=sa.func.now() + sa.text("interval '1 hour'")))
    assert await nora.tries(await nora.writes(OTHER)) == "retryable_failure"
    assert await nora.model() == {"member": down, "manager": ("unavailable", "refused")}


async def test_without_a_key_everybody_is_told_that_she_is_down_and_nobody_need_write(nora):
    nora.key = None
    assert await nora.model() == {
        "member": ("unavailable", None), "manager": ("unavailable", None)}
    nora.key = "first"
    assert (await nora.model())["member"] == ("unknown", "not_asked")
